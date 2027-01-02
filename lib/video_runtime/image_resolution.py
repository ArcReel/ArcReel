"""图片目标的配置读取、能力快照与通道装配（ADR 0015）。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from arcreel_catalog_core import CatalogEntry
from lib.backends.backend_assembly.assembler import load_builtin_config
from lib.backends.backend_assembly.specs import builtin_endpoint_supports_image_url, get_provider_spec
from lib.backends.builtin_endpoints import get_provider_endpoints
from lib.backends.image_capabilities import builtin_image_snapshot_from_view
from lib.backends.image_errors import AgentImageUnavailableError
from lib.backends.providers import is_agent_provider
from lib.capabilities.kernel import CapabilitySnapshot, bucket_fit
from lib.catalog import query as catalog
from lib.catalog.errors import ModelDiscontinuedError, ModelNotInCatalogError
from lib.config.resolver import ConfigResolver, ImageBucketCapabilityError, ProviderModel, project_resolution
from lib.custom_provider import is_custom_provider, parse_provider_id
from lib.custom_provider.capabilities import custom_image_snapshot_from_entry
from lib.custom_provider.default_models import resolve_default_model
from lib.custom_provider.endpoint_resolution import resolve_endpoint_spec
from lib.custom_provider.endpoints import EndpointSpec, ProviderConnectionSnapshot
from lib.custom_provider.model_facts import model_entry
from lib.custom_provider.path_overrides import effective_path_overrides
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from lib.db.repositories.builtin_provider_model_repo import BuiltinProviderModelRepository
from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.infra.runtime_context import get_agent_image_resolver
from lib.video_runtime.custom_models import automatic_model_spec, resolve_model_row
from lib.video_runtime.image_assembly import AgentImageSpec, BuiltinImageSpec, CustomImageSpec, ImageAssemblySpec

ImageGenerationType = Literal["t2i", "i2i"]
type AgentImageSpecResolver = Callable[[AsyncSession, ProviderModel, ImageGenerationType], Awaitable[AgentImageSpec]]


async def _agent_image_spec(
    resolver: ConfigResolver, selected: ProviderModel, bucket: ImageGenerationType
) -> AgentImageSpec:
    resolve_agent: AgentImageSpecResolver | None = get_agent_image_resolver()
    if resolve_agent is None:
        raise AgentImageUnavailableError(selected.provider_id)
    async with resolver._open_session() as (session, _):
        return await resolve_agent(session, selected, bucket)


@dataclass(frozen=True)
class ImageTarget:
    generation: int
    spec: ImageAssemblySpec = field(repr=False)

    @property
    def snapshot(self) -> CapabilitySnapshot:
        return self.spec.snapshot


def image_output_resolution(project: dict, snapshot: CapabilitySnapshot, *, asset: bool) -> str | None:
    if configured := project_resolution(project, snapshot.provider_id, snapshot.model_id):
        return configured
    if asset and "2K" in snapshot.effective.get("resolutions", ()):
        return "2K"
    return snapshot.default_resolution


class ImageRuntime:
    def __init__(
        self, resolver: ConfigResolver, *, capture_generation: Callable[[], int] = lambda: 0, rate_limiter: Any = None
    ):
        self.resolver = resolver
        self.capture_generation = capture_generation
        self.rate_limiter = rate_limiter

    async def resolve(self, project: dict | None, payload: dict | None, *, bucket: ImageGenerationType) -> ImageTarget:
        generation = self.capture_generation()
        async with self.resolver.session() as resolver:
            selected = await resolver.configured_image_identity(project, payload, bucket)
            if selected is None:
                async with resolver._open_session() as (session, _):
                    spec: ImageAssemblySpec = await automatic_image_spec(session, bucket)
            elif is_agent_provider(selected.provider_id):
                spec = await _agent_image_spec(resolver, selected, bucket)
            elif is_custom_provider(selected.provider_id):
                async with resolver._open_session() as (session, _):
                    spec = await _custom_image_spec(session, selected, bucket=bucket)
            else:
                spec = await builtin_image_spec(resolver, selected, rate_limiter=self.rate_limiter)
        return ImageTarget(generation, spec)

    async def read_bucket(
        self, project: dict | None, bucket: ImageGenerationType, *, payload: dict | None = None
    ) -> CapabilitySnapshot:
        async with self.resolver.session() as resolver:
            selected = await resolver.configured_image_identity(project, payload, bucket)
            if selected is None:
                async with resolver._open_session() as (session, _):
                    return (await automatic_image_spec(session, bucket)).snapshot
            if is_agent_provider(selected.provider_id):
                return (await _agent_image_spec(resolver, selected, bucket)).snapshot
            if is_custom_provider(selected.provider_id):
                async with resolver._open_session() as (session, _):
                    return (await _custom_image_spec(session, selected, bucket=bucket)).snapshot
            snapshot = _builtin_image_snapshot(selected)[0]
            if bucket in bucket_fit("image", snapshot):
                raise ImageBucketCapabilityError(
                    generation_type=bucket,
                    provider_id=selected.provider_id,
                    model_id=selected.model_id,
                )
            return snapshot

    async def read_identity(
        self, project: dict | None, bucket: ImageGenerationType, *, payload: dict | None = None
    ) -> tuple[ProviderModel, str | None]:
        """解析图片槽位的身份与自定义模型默认分辨率（不加载凭证、不因未收录型号抛错）。"""
        async with self.resolver.session() as resolver:
            selected = await resolver.configured_image_identity(project, payload, bucket)
            if selected is None:
                async with resolver._open_session() as (session, _):
                    spec = await automatic_image_spec(session, bucket)
                return ProviderModel(
                    spec.snapshot.provider_id, spec.snapshot.model_id
                ), spec.snapshot.default_resolution
            if is_agent_provider(selected.provider_id):
                snapshot = (await _agent_image_spec(resolver, selected, bucket)).snapshot
                return selected, snapshot.default_resolution
            if not is_custom_provider(selected.provider_id):
                return selected, None
            try:
                async with resolver._open_session() as (session, _):
                    snapshot = (await _custom_image_spec(session, selected, bucket=bucket)).snapshot
            except ImageBucketCapabilityError, ModelDiscontinuedError:
                raise
            except ValueError:
                return selected, None
            return ProviderModel(snapshot.provider_id, snapshot.model_id), snapshot.default_resolution


def _builtin_image_snapshot(selected: ProviderModel) -> tuple[CapabilitySnapshot, Any, str | None]:
    provider, model = selected.provider_id, selected.model_id
    get_provider_endpoints(provider, "image")
    view, endpoint = catalog.callable_model_view(provider, model, "image", submitted=False)
    builtin = get_provider_spec(provider, "image", endpoint)
    snapshot = builtin_image_snapshot_from_view(provider, model, view, endpoint=builtin.endpoint)
    return snapshot, builtin, view.model.api_model_name


async def builtin_image_spec(
    resolver: ConfigResolver,
    selected: ProviderModel,
    *,
    rate_limiter: Any = None,
) -> BuiltinImageSpec:
    snapshot, builtin, api_model_name = _builtin_image_snapshot(selected)
    config = await load_builtin_config(resolver, selected.provider_id, rate_limiter)
    prefer_image_url = False
    if hasattr(resolver, "_open_session") and builtin_endpoint_supports_image_url(
        selected.provider_id, "image", builtin.endpoint
    ):
        async with resolver._open_session() as (session, _):
            state_row = await BuiltinProviderModelRepository(session).get(selected.provider_id, selected.model_id)
            prefer_image_url = state_row is not None and state_row.image_input_mode == "url"
    return BuiltinImageSpec(
        snapshot,
        builtin.endpoint,
        builtin.registry_backend,
        config,
        api_model_name=api_model_name,
        prefer_image_url=prefer_image_url,
    )


def custom_image_spec(
    provider: CustomProvider | ProviderConnectionSnapshot,
    row: CustomProviderModel,
    endpoint: EndpointSpec,
    entry: CatalogEntry | None,
) -> CustomImageSpec:
    provider_id = provider.provider_id
    if endpoint.kind == "comfyui":
        entry = None
    snapshot = custom_image_snapshot_from_entry(
        endpoint,
        row.model_id,
        entry,
        row.capability_overrides,
        provider_id=provider_id,
        default_resolution=row.resolution or None,
    )
    connection = ProviderConnectionSnapshot(provider.id, provider_id, provider.base_url, provider.api_key)
    return CustomImageSpec(
        snapshot,
        endpoint.key,
        endpoint.definition,
        endpoint.build_backend,
        connection,
        effective_path_overrides(row.path_overrides, endpoint.requests),
        prefer_image_url=row.image_input_mode == "url" and endpoint.image_url_input_supported,
    )


async def _custom_image_spec(
    session: AsyncSession,
    selected: ProviderModel,
    *,
    bucket: ImageGenerationType,
) -> CustomImageSpec:
    provider_id = selected.provider_id
    db_id = parse_provider_id(provider_id)
    repo = CustomProviderRepository(session)
    provider = await repo.get_provider(db_id)
    if provider is None:
        raise ValueError(f"自定义供应商 {provider_id} 不存在")
    endpoint_repo = CustomEndpointRepository(session)
    if selected.model_id:
        row = await repo.get_model_by_ids(db_id, selected.model_id, media_type="image")
        if row is not None:
            try:
                endpoint = await resolve_endpoint_spec(row.endpoint, endpoint_repo.get)
            except ValueError:
                endpoint = None
            if endpoint is not None and endpoint.media_type == "image":
                entry = None if endpoint.kind == "comfyui" else model_entry(row.model_id, "image", row.entry_binding)
                if entry is not None:
                    catalog.reject_discontinued_entry(provider_id, row.model_id, "image", entry)
                if row.is_enabled:
                    spec = custom_image_spec(provider, row, endpoint, entry)
                    if bucket in bucket_fit("image", spec.snapshot):
                        raise ImageBucketCapabilityError(
                            generation_type=bucket,
                            provider_id=provider_id,
                            model_id=selected.model_id,
                        )
                    return spec
        # 只有未指定型号时才能用供应商默认值，失效的显式选择不能换模型计费。
        raise ModelNotInCatalogError(provider_id=provider_id, model_id=selected.model_id, media_type="image")
    default_row = await resolve_default_model(
        session,
        provider_id=provider_id,
        db_id=db_id,
        media_type="image",
        generation_type=bucket,
    )
    default_endpoint = await resolve_endpoint_spec(default_row.endpoint, endpoint_repo.get)
    default_entry = (
        None
        if default_endpoint.kind == "comfyui"
        else model_entry(default_row.model_id, "image", default_row.entry_binding)
    )
    return custom_image_spec(provider, default_row, default_endpoint, default_entry)


async def _row_image_spec(session: AsyncSession, provider_id: str, row: CustomProviderModel) -> CustomImageSpec | None:
    resolved = await resolve_model_row(session, provider_id, row, "image")
    if resolved is None:
        return None
    provider, endpoint, entry = resolved
    return custom_image_spec(provider, row, endpoint, entry)


async def automatic_image_spec(session: AsyncSession, bucket: ImageGenerationType) -> CustomImageSpec:
    return await automatic_model_spec(
        session, "image", _row_image_spec, lambda spec: bucket not in bucket_fit("image", spec.snapshot)
    )
