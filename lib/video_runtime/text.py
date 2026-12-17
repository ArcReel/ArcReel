"""文本目标的配置读取、纯能力内核快照与通道装配（ADR 0015）。"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import AsyncSession

from arcreel_catalog_core import ReasoningEffort
from lib.backends.backend_assembly.assembler import load_builtin_config
from lib.backends.backend_assembly.loaded_config import LoadedConfig
from lib.backends.backend_assembly.specs import get_provider_spec
from lib.backends.text_backends.base import (
    TEXT_TASK_TIERS,
    VISION_REQUIRED_TASKS,
    StreamingBodyCounter,
    TextBackend,
    TextCapability,
    TextGenerationRequest,
    TextGenerationResult,
    TextTaskType,
)
from lib.backends.text_backends.reasoning import text_endpoint_protocol, validate_reasoning_effort
from lib.capabilities.kernel import CapabilitySnapshot
from lib.catalog import query as catalog
from lib.catalog.errors import ModelDiscontinuedError
from lib.config.resolver import ConfigResolver, NoAvailableProviderError, ProviderModel, VisionCapabilityError
from lib.custom_provider import is_custom_provider, make_provider_id, parse_provider_id
from lib.custom_provider.backends import CustomTextBackend
from lib.custom_provider.endpoint_resolution import resolve_endpoint_spec
from lib.custom_provider.endpoints import BackendBuilder, ProviderConnectionSnapshot
from lib.custom_provider.model_facts import builtin_text_snapshot_from_view, model_entry, text_capability_snapshot
from lib.custom_provider.path_overrides import PathOverrides, effective_path_overrides
from lib.db.models.custom_provider import CustomProviderModel
from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.project.project_manager import get_project_manager
from lib.video_runtime.builtin import build_builtin_text

if TYPE_CHECKING:
    from lib.billing.ledger import Ledger


@dataclass(frozen=True)
class BuiltinTextSpec:
    snapshot: CapabilitySnapshot
    endpoint: str
    registry_backend: str
    config: LoadedConfig = field(repr=False)


@dataclass(frozen=True)
class CustomTextSpec:
    snapshot: CapabilitySnapshot
    endpoint: str
    build_backend: BackendBuilder = field(compare=False, repr=False)
    connection: ProviderConnectionSnapshot
    paths: PathOverrides


type TextAssemblySpec = BuiltinTextSpec | CustomTextSpec


@dataclass(frozen=True)
class TextTarget:
    snapshot: CapabilitySnapshot
    spec: TextAssemblySpec = field(repr=False)
    reasoning_effort: ReasoningEffort | None = None

    @property
    def provider_id(self) -> str:
        return self.snapshot.provider_id

    @property
    def model_id(self) -> str:
        return self.snapshot.model_id

    @property
    def max_output_tokens(self) -> int | None:
        value = self.snapshot.effective.get("max_output_tokens")
        return value if isinstance(value, int) else None

    @property
    def is_custom(self) -> bool:
        return isinstance(self.spec, CustomTextSpec)


@dataclass(frozen=True)
class TextModelCapabilities:
    """文本模型生效能力视图，供设置页、保存校验与试跑共用。"""

    provider_id: str
    model_id: str
    endpoint: str
    snapshot: CapabilitySnapshot
    expressible_efforts: tuple[ReasoningEffort, ...]
    reasoning_efforts_known: bool
    allowed_reasoning_efforts: tuple[str, ...]


@dataclass(frozen=True)
class TextModelTestOutcome:
    """文本模型试跑结果。"""

    provider_id: str
    model_id: str
    endpoint: str
    reasoning_effort: ReasoningEffort | None
    latency_ms: int
    response_preview: str
    truncated: bool = False
    output_tokens: int | None = None


class TextRuntime:
    def __init__(self, resolver: ConfigResolver):
        self.resolver = resolver

    async def for_task(self, task_type: TextTaskType, project_name: str | None = None) -> TextTarget:
        project = (
            await asyncio.to_thread(lambda: get_project_manager().load_project(project_name)) if project_name else None
        )
        tier = TEXT_TASK_TIERS[task_type].value
        async with self.resolver.session(snapshot_settings=True) as resolver:
            selected = await resolver.configured_text_identity(tier, project)
            effort = await resolver.configured_text_reasoning_effort(tier, project)
            if selected is None:
                async with resolver._open_session() as (session, _):
                    spec: TextAssemblySpec = await _automatic_text_spec(session)
            else:
                spec = await _resolve_text_spec_bound(resolver, selected, task_type=task_type)
        if task_type in VISION_REQUIRED_TASKS and spec.snapshot.effective.get("image_input") is False:
            raise VisionCapabilityError(
                task_type=task_type,
                provider_id=spec.snapshot.provider_id,
                model_id=spec.snapshot.model_id,
            )
        validated_effort = validate_reasoning_effort(
            effort,
            endpoint=spec.endpoint,
            snapshot=spec.snapshot,
            provider=spec.snapshot.provider_id,
            model=spec.snapshot.model_id,
        )
        return TextTarget(spec.snapshot, spec, reasoning_effort=validated_effort)


async def _resolve_text_spec_bound(
    bound: ConfigResolver,
    selected: ProviderModel,
    *,
    task_type: TextTaskType | None = None,
    allow_default_fallback: bool = True,
) -> TextAssemblySpec:
    if is_custom_provider(selected.provider_id):
        async with bound._open_session() as (session, _):
            return await _custom_text_spec(session, selected, allow_default_fallback=allow_default_fallback)
    return await _builtin_text_spec(bound, selected, task_type=task_type)


async def resolve_text_spec_for_model(
    resolver: ConfigResolver,
    selected: ProviderModel,
    *,
    task_type: TextTaskType | None = None,
    allow_default_fallback: bool = True,
) -> TextAssemblySpec:
    """按选定 ``provider/model`` 解析文本装配规格（正式生成与文本试跑共用）。"""
    async with resolver.session() as bound:
        return await _resolve_text_spec_bound(
            bound, selected, task_type=task_type, allow_default_fallback=allow_default_fallback
        )


async def inspect_text_model_capabilities(
    resolver: ConfigResolver,
    selected: ProviderModel | None,
    *,
    allow_default_fallback: bool = False,
) -> TextModelCapabilities:
    """求值文本模型的端点协议与生效推理强度能力（不加载凭据，设置页、保存校验与试跑同源）。"""
    if selected is None or is_custom_provider(selected.provider_id):
        async with resolver.session() as bound, bound._open_session() as (session, _):
            spec = (
                await _automatic_text_spec(session)
                if selected is None
                else await _custom_text_spec(session, selected, allow_default_fallback=allow_default_fallback)
            )
        snapshot = spec.snapshot
        endpoint = spec.endpoint
    else:
        provider, model = selected.provider_id, selected.model_id
        view, endpoint_key = catalog.callable_model_view(provider, model, "text", submitted=False)
        builtin = get_provider_spec(provider, "text", endpoint_key)
        snapshot = builtin_text_snapshot_from_view(provider, model, view, endpoint=builtin.endpoint)
        endpoint = builtin.endpoint
    protocol = text_endpoint_protocol(endpoint)
    return TextModelCapabilities(
        provider_id=snapshot.provider_id,
        model_id=snapshot.model_id,
        endpoint=endpoint,
        snapshot=snapshot,
        expressible_efforts=protocol.expressible_efforts,
        reasoning_efforts_known=snapshot.reasoning_efforts_known,
        allowed_reasoning_efforts=snapshot.allowed_reasoning_efforts,
    )


async def run_text_model_test(
    resolver: ConfigResolver,
    selected: ProviderModel,
    *,
    reasoning_effort: str | None = None,
    ledger: Ledger | None = None,
    prompt: str = "Reply with OK.",
    max_output_tokens: int = 16,
    on_body: Callable[[str], Awaitable[None]] | None = None,
) -> TextModelTestOutcome:
    """使用正式文本请求与费用记账路径对所选模型和推理强度执行一次短文本试跑（绝不修改已保存配置）。"""
    from lib.backends.providers import CallPurpose
    from lib.backends.text_generator import TextGenerator
    from lib.billing.ledger import Ledger as BillingLedger

    spec = await resolve_text_spec_for_model(resolver, selected, allow_default_fallback=False)
    validated_effort = validate_reasoning_effort(
        reasoning_effort,
        endpoint=spec.endpoint,
        snapshot=spec.snapshot,
        provider=spec.snapshot.provider_id,
        model=spec.snapshot.model_id,
    )
    backend = await assemble_text(spec)
    max_output = spec.snapshot.effective.get("max_output_tokens")
    registered_max = max_output if isinstance(max_output, int) else None
    effective_ledger = ledger or BillingLedger(session_factory=getattr(resolver, "_session_factory", None))
    generator = TextGenerator(
        backend,
        effective_ledger,
        spec.snapshot.provider_id,
        purpose=CallPurpose.ENDPOINT_TRIAL,
        registered_max_output_tokens=registered_max,
        custom_model=isinstance(spec, CustomTextSpec),
        reasoning_effort=validated_effort,
    )
    emitted = False

    async def emit(text: str) -> None:
        nonlocal emitted
        if on_body and text:
            emitted = True
            await on_body(text)

    started = time.monotonic()
    result = await generator.generate(
        TextGenerationRequest(
            prompt=prompt,
            max_output_tokens=max_output_tokens,
            on_body=emit if on_body else None,
            reasoning_effort=validated_effort,
            task_type="text_connection_test",
        ),
        require_complete=False,
    )
    latency_ms = max(1, int((time.monotonic() - started) * 1000))
    if on_body and not emitted:
        # Non-streaming adapters only return a final result. Never forward unfinished thinking as a reply.
        body, _ = StreamingBodyCounter().consume(result.text or "")
        await emit(body)
    preview = (result.text or "").strip()[:120]
    return TextModelTestOutcome(
        provider_id=spec.snapshot.provider_id,
        model_id=spec.snapshot.model_id,
        endpoint=spec.endpoint,
        reasoning_effort=validated_effort,
        latency_ms=latency_ms,
        response_preview=preview,
        truncated=result.truncated,
        output_tokens=result.output_tokens,
    )


async def _builtin_text_spec(
    resolver: ConfigResolver, selected: ProviderModel, *, task_type: TextTaskType | None
) -> BuiltinTextSpec:
    provider, model = selected.provider_id, selected.model_id
    view, endpoint = catalog.callable_model_view(provider, model, "text", submitted=False)
    builtin = get_provider_spec(provider, "text", endpoint)
    snapshot = builtin_text_snapshot_from_view(provider, model, view, endpoint=builtin.endpoint)
    if task_type is not None and task_type in VISION_REQUIRED_TASKS and snapshot.effective.get("image_input") is False:
        raise VisionCapabilityError(task_type=task_type, provider_id=provider, model_id=model)
    config = await load_builtin_config(resolver, provider, None)
    return BuiltinTextSpec(snapshot, builtin.endpoint, builtin.registry_backend, config)


async def _row_text_spec(session: AsyncSession, provider_id: str, row: CustomProviderModel) -> CustomTextSpec | None:
    try:
        endpoint = await resolve_endpoint_spec(row.endpoint, CustomEndpointRepository(session).get)
    except ValueError:
        return None
    if endpoint.media_type != "text":
        return None
    entry = model_entry(row.model_id, "text", row.entry_binding)
    if entry is not None:
        catalog.reject_discontinued_entry(provider_id, row.model_id, "text", entry)
    if not row.is_enabled:
        return None
    provider = await CustomProviderRepository(session).get_provider(row.provider_id)
    if provider is None:
        return None
    snapshot = text_capability_snapshot(
        row.model_id,
        row.capability_overrides,
        endpoint=endpoint.text_description(),
        entry=entry,
        provider_id=provider_id,
    )
    connection = ProviderConnectionSnapshot(provider.id, provider_id, provider.base_url, provider.api_key)
    return CustomTextSpec(
        snapshot,
        endpoint.key,
        endpoint.build_backend,
        connection,
        effective_path_overrides(row.path_overrides, endpoint.requests),
    )


async def _custom_text_spec(
    session: AsyncSession, selected: ProviderModel, *, allow_default_fallback: bool = True
) -> CustomTextSpec:
    provider_id = selected.provider_id
    db_id = parse_provider_id(provider_id)
    repo = CustomProviderRepository(session)
    row = await repo.get_model_by_ids(db_id, selected.model_id, media_type="text")
    spec = await _row_text_spec(session, provider_id, row) if row is not None and row.is_enabled else None
    if spec is not None:
        return spec
    if not allow_default_fallback:
        raise ValueError(f"custom text model not found or disabled: {provider_id}/{selected.model_id}")
    candidates: list[CustomTextSpec] = []
    for default_row in await repo.list_default_models(db_id, "text"):
        try:
            candidate = await _row_text_spec(session, provider_id, default_row)
        except ModelDiscontinuedError:
            continue
        if candidate is not None:
            candidates.append(candidate)
    if len(candidates) == 1:
        return candidates[0]
    raise ValueError(f"custom model not found: {provider_id}/{selected.model_id}")


async def _automatic_text_spec(session: AsyncSession) -> CustomTextSpec:
    for row in await CustomProviderRepository(session).list_enabled_models_by_media_type("text"):
        if not row.is_default:
            continue
        try:
            spec = await _row_text_spec(session, make_provider_id(row.provider_id), row)
        except ModelDiscontinuedError:
            continue
        if spec is not None:
            return spec
    raise NoAvailableProviderError(
        "没有设置 text 默认模型。请在「全局设置 → 默认模型」中选择，或先在「全局设置 → 供应商」配置供应商。",
        media_type="text",
    )


@dataclass(frozen=True)
class AssembledTextBackend:
    delegate: TextBackend
    snapshot: CapabilitySnapshot

    @property
    def name(self) -> str:
        return self.delegate.name

    @property
    def model(self) -> str:
        return self.delegate.model

    @property
    def capabilities(self) -> set[TextCapability]:
        return self.delegate.capabilities

    async def generate(self, request: TextGenerationRequest) -> TextGenerationResult:
        return await self.delegate.generate(replace(request, snapshot=self.snapshot))


def _build_text(spec: TextAssemblySpec) -> TextBackend:
    model = spec.snapshot.model_id
    if isinstance(spec, CustomTextSpec):
        backend = spec.build_backend(spec.connection, model, spec.paths)
        if not isinstance(backend, CustomTextBackend):
            raise ValueError(f"expected text endpoint: {spec.endpoint}")
    else:
        backend = build_builtin_text(
            spec.config, model, spec.snapshot.provider_id, spec.registry_backend, endpoint=spec.endpoint
        )
    return AssembledTextBackend(backend, spec.snapshot)


async def assemble_text(spec: TextAssemblySpec) -> TextBackend:
    return await asyncio.to_thread(_build_text, spec)


_provider_observer: ContextVar[Callable[[str], Awaitable[None]] | None] = ContextVar(
    "text_provider_observer", default=None
)


@contextmanager
def observe_text_provider(observer: Callable[[str], Awaitable[None]]) -> Generator[None]:
    token = _provider_observer.set(observer)
    try:
        yield
    finally:
        _provider_observer.reset(token)


async def resolve_and_assemble_text(
    task_type: TextTaskType, project_name: str | None = None
) -> tuple[TextBackend, TextTarget]:
    from lib.db import async_session_factory

    target = await TextRuntime(ConfigResolver(async_session_factory)).for_task(task_type, project_name)
    observer = _provider_observer.get()
    if observer is not None:
        await observer(target.provider_id)
    backend = await assemble_text(target.spec)
    return backend, target
