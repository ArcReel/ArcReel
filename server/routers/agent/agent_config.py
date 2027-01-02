"""Agent management, model options, OAuth, Limits, and Session Defaults API.

Route prefix: /api/v1/agent
"""

import asyncio
import json
import logging
import os
import re
import tempfile
import time
import uuid
from collections.abc import AsyncGenerator, Generator
from contextlib import aclosing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, NoReturn

import httpx2
from anyio import CancelScope
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from arcreel_catalog_core import ReasoningEffort
from lib.agent.acp_registry import (
    ACP_CUSTOM_PRESET_ID,
    ANTIGRAVITY_PRESET_ID,
    AcpDistributionKind,
    AcpDistributionPolicy,
    AcpRegistrySource,
    assert_acp_registry_install_allowed,
    fetch_acp_registry_entries,
    get_acp_registry_entry,
)
from lib.agent.cli_lifecycle import (
    CliLifecycleError,
    CliPathInvalidError,
    resolve_cli_executable,
    validate_literal_argv,
)
from lib.agent.permissions import (
    InvalidPermissionModeError,
    PermissionMode,
    permission_fallback_reason,
)
from lib.agent.protocols import (
    PROTOCOL_ROUTES,
    AgentCredentialType,
    AgentSourceKind,
    AuthMode,
    BillingMode,
    EngineKind,
    WireProtocol,
    normalize_auth_mode,
    normalize_billing_mode,
    resolve_engine_for_direct_connection,
)
from lib.agent.session_config import (
    AgentModelCapability,
    AgentOption,
    AgentSessionConfig,
    InvalidAgentReasoningEffortError,
    InvalidAgentSelectionError,
    MissingAgentError,
    ResolvedAgentSwitch,
    UnsupportedAgentReasoningEffortError,
    clear_agent_session_model_defaults,
    eligible_models,
    evaluate_agent_model_capability,
    list_agent_model_options,
    preferred_engine_for_provider_group,
    resolve_agent_session_defaults,
    resolve_switch_target,
    save_agent_session_defaults,
)
from lib.backends.connectivity import safe_error_summary
from lib.backends.http_status_errors import TextWaitTimeout
from lib.config.repository import SystemSettingRepository
from lib.db import async_session_factory, get_async_session
from lib.db.base import dt_to_iso
from lib.db.models.agent import Agent
from lib.db.repositories.agent_repo import AgentRepository
from lib.infra.api_errors import BadRequestError, NotFoundError, UnprocessableError
from lib.infra.async_thread import settle_transaction
from lib.infra.data_root_layout import DataRootLayout
from lib.infra.logging_utils import redact_diagnostic_text
from lib.telemetry.client import telemetry
from lib.video_runtime.model_test import classify_model_test_exception
from server.agent_runtime.auth_probe_cache import (
    get_driver_account_limits,
    invalidate_driver_auth_probe,
    probe_driver_auth,
)
from server.agent_runtime.cli_manager import get_explicit_cli_paths_from_settings
from server.agent_runtime.driver import (
    AccountLimitWindow,
    AgentEngineDriver,
    DriverRegistry,
    EngineAuthProbe,
    EngineCapabilities,
    EngineCLINotFoundError,
    EngineError,
    EngineSessionHandle,
    EngineSessionSpec,
    OAuthLoginStart,
)
from server.agent_runtime.drivers.acp import AcpEngineDriver
from server.agent_runtime.image_adapters import invalidate_agent_image_adapters, seed_agent_image_default_if_empty
from server.agent_runtime.oauth_callback import OAuthCallbackForwardError
from server.agent_runtime.session_models import build_process_env_overrides, content_text
from server.http.auth import reject_embedded_agent
from server.http.i18n import Locale, Translator
from server.services.tasks.generation_context import invalidate_backend_cache
from server.services.tasks.worker_runtime import get_active_generation_worker

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/agent", tags=["Agent 配置"])


def get_driver_registry() -> DriverRegistry:
    from server.routers.agent.assistant import get_assistant_service

    return get_assistant_service().session_manager.drivers


RegistryDep = Annotated[DriverRegistry, Depends(get_driver_registry)]


async def _instance_cli_paths(session: AsyncSession = Depends(get_async_session)) -> dict[str, str]:
    settings = await SystemSettingRepository(session).get_prefixed("agent_cli_path_")
    return get_explicit_cli_paths_from_settings(settings)


InstanceCliPaths = Annotated[dict[str, str], Depends(_instance_cli_paths)]


class ProtocolRouteResponse(BaseModel):
    protocol: WireProtocol
    default_engine_kind: str
    supported_engine_kinds: list[str]
    available_engine_kinds: list[str]


class ProtocolsResponse(BaseModel):
    protocols: list[ProtocolRouteResponse]


@router.get("/protocols", response_model=ProtocolsResponse)
async def list_protocols(registry: RegistryDep) -> ProtocolsResponse:
    available = {cap.engine_kind for cap in registry.list_capabilities()}
    return ProtocolsResponse(
        protocols=[
            ProtocolRouteResponse(
                protocol=spec.protocol,
                default_engine_kind=spec.default_engine_kind,
                supported_engine_kinds=list(spec.supported_engine_kinds),
                available_engine_kinds=[ek for ek in spec.supported_engine_kinds if ek in available],
            )
            for spec in PROTOCOL_ROUTES.values()
        ]
    )


class EnginesResponse(BaseModel):
    engines: list[EngineCapabilities]


@router.get("/engines", response_model=EnginesResponse)
async def list_engines(registry: RegistryDep) -> EnginesResponse:
    return EnginesResponse(engines=registry.list_capabilities())


class AgentEngineRouteOptionResponse(BaseModel):
    engine_kind: str
    wire_protocol: WireProtocol


class AgentModelOptionResponse(BaseModel):
    model_id: str
    display_name: str
    default_wire_protocol: WireProtocol
    default_engine_kind: str
    engine_options: list[AgentEngineRouteOptionResponse]
    allowed_reasoning_efforts: list[ReasoningEffort]


class AgentProviderGroupResponse(BaseModel):
    vendor_id: str
    vendor_name: str
    provider_id: str
    provider_name: str
    plan_label: str | None = None
    credential_type: AgentCredentialType
    credential_id: int
    credential_label: str | None = None
    billing_mode: BillingMode
    models: list[AgentModelOptionResponse]


class AgentResponse(BaseModel):
    id: int
    display_name: str
    source_kind: Literal["provider", "oauth", "local_acp"]
    provider_id: str | None
    provider_display_name: str | None
    wire_protocol: str | None
    health_status: str
    eligible_models: list[str]
    billing_mode: BillingMode
    engine_kind: str
    preset_id: str | None
    icon_key: str | None
    account_ref: str | None
    account_label: str | None
    plan_tier: str | None
    cli_path: str | None
    cli_args: list[str] | None = None
    state_dir: str | None
    models: list[str] | None
    is_default: bool
    created_at: str | None


class AgentListResponse(BaseModel):
    agents: list[AgentResponse]


class AgentModelOptionsResponse(BaseModel):
    agents: list[AgentResponse]
    direct_model_efforts: dict[str, list[ReasoningEffort]]
    direct_model_labels: dict[str, str] = Field(default_factory=dict)
    provider_groups: list[AgentProviderGroupResponse]
    favorites: list[str] = Field(default_factory=list)


MODEL_FAVORITES_SETTING_KEY = "agent_model_favorites"
ModelFavoriteKey = Annotated[str, Field(min_length=1, max_length=300, pattern=r"^agent:[1-9][0-9]*(:.+)?$")]


class AgentModelFavorites(BaseModel):
    """模型选择器的收藏，键为 agent:<ID>[:<模型>]，按收藏顺序保存。"""

    model_config = ConfigDict(extra="forbid")
    favorites: list[ModelFavoriteKey] = Field(default_factory=list, max_length=100)


async def _load_model_favorites(session: AsyncSession) -> list[str]:
    raw = await SystemSettingRepository(session).get(MODEL_FAVORITES_SETTING_KEY)
    try:
        return AgentModelFavorites.model_validate_json(raw).favorites if raw else []
    except ValueError:
        return []


@router.get("/model-options", response_model=AgentModelOptionsResponse)
async def get_agent_model_options(
    registry: RegistryDep,
    locale: Locale,
    session: AsyncSession = Depends(get_async_session),
) -> AgentModelOptionsResponse:
    """Return Agent-eligible direct connections and unified API provider text models."""
    options = await list_agent_model_options(
        session,
        enabled_drivers=registry.engine_kinds,
        locale=locale,
    )
    direct_models = {
        model for item in options.agents if not item.agent.provider_id for model in item.eligible_models if model
    }
    capabilities = {model: evaluate_agent_model_capability(model=model) for model in sorted(direct_models)}
    return AgentModelOptionsResponse(
        direct_model_efforts={model: list(cap.allowed_reasoning_efforts) for model, cap in capabilities.items()},
        direct_model_labels={
            model: options.direct_model_labels.get(model) or cap.entry_display_name or model
            for model, cap in capabilities.items()
        },
        agents=[_agent_response(item) for item in options.agents],
        provider_groups=[
            AgentProviderGroupResponse(
                vendor_id=group.vendor_id,
                vendor_name=group.vendor_name,
                provider_id=group.provider_id,
                provider_name=group.provider_name,
                plan_label=group.plan_label,
                credential_type=group.credential_type,
                credential_id=group.credential_id,
                credential_label=group.credential_label,
                billing_mode=group.billing_mode,
                models=[
                    AgentModelOptionResponse(
                        model_id=model.model_id,
                        display_name=model.display_name,
                        allowed_reasoning_efforts=list(
                            evaluate_agent_model_capability(
                                provider_id=group.provider_id,
                                model=model.model_id,
                                entry_binding=model.entry_binding,
                            ).allowed_reasoning_efforts
                        ),
                        default_wire_protocol=model.default_wire_protocol,
                        default_engine_kind=model.default_engine_kind,
                        engine_options=[
                            AgentEngineRouteOptionResponse(
                                engine_kind=opt.engine_kind,
                                wire_protocol=opt.wire_protocol,
                            )
                            for opt in model.all_routes
                        ],
                    )
                    for model in group.models
                ],
            )
            for group in options.provider_groups
        ],
        favorites=await _load_model_favorites(session),
    )


@router.put("/model-favorites", response_model=AgentModelFavorites, dependencies=[Depends(reject_embedded_agent)])
async def update_agent_model_favorites(
    body: AgentModelFavorites,
    session: AsyncSession = Depends(get_async_session),
) -> AgentModelFavorites:
    favorites = AgentModelFavorites(favorites=list(dict.fromkeys(body.favorites)))
    await SystemSettingRepository(session).upsert(MODEL_FAVORITES_SETTING_KEY, favorites.model_dump_json())
    await session.commit()
    return favorites


class AcpRegistryEntryResponse(BaseModel):
    entry_id: str
    display_name: str
    description: str
    icon_key: str | None = None
    command: str
    args: list[str] = Field(default_factory=list)
    supports_google_oauth: bool = False
    distribution_policy: AcpDistributionPolicy
    has_verified_checksum: bool = False
    locks_transitive_deps: bool = False
    allow_silent_auto_update: bool = False
    requires_explicit_confirmation: bool = True
    install_hint: str = ""
    homepage_url: str | None = None
    version: str | None = None
    distribution_kind: AcpDistributionKind = "builtin"
    installed: bool = False
    resolved_path: str | None = None


class AcpRegistryResponse(BaseModel):
    entries: list[AcpRegistryEntryResponse]
    source: AcpRegistrySource = "builtin"


class AcpRegistryInstallRequest(BaseModel):
    confirmed: bool = False


class AcpRegistryInstallResponse(BaseModel):
    entry_id: str
    status: Literal["queued", "manual_confirmed"]
    job_id: str | None = None
    install_hint: str = ""
    allow_silent_auto_update: bool = False


def _probe_acp_registry_entry(
    entry_id: str,
    command: str,
    *,
    distribution_kind: AcpDistributionKind = "builtin",
    explicit_acp_path: str | None,
    data_root: Path,
) -> tuple[bool, str | None]:
    try:
        if entry_id == ANTIGRAVITY_PRESET_ID:
            resolved = resolve_cli_executable("acp", explicit_path=explicit_acp_path, data_root=data_root)
            return resolved.executable_path is not None, resolved.executable_path
        exe, _ = validate_literal_argv([command], data_root=data_root, require_exists=True)
        # npx/uvx distributions run packages on demand; runner presence does not mean the agent is pre-installed.
        if distribution_kind in {"npx", "uvx"} or Path(command).name.lower() in {"npx", "npx.cmd", "uvx", "uvx.exe"}:
            return False, exe
        return True, exe
    except CliPathInvalidError:
        return False, None


@router.get("/acp/registry", response_model=AcpRegistryResponse, dependencies=[Depends(reject_embedded_agent)])
async def list_acp_registry(cli_paths: InstanceCliPaths, refresh: bool = False) -> AcpRegistryResponse:
    data_root = (await asyncio.to_thread(DataRootLayout.current)).root
    explicit_acp = cli_paths.get("acp")
    entries, source = await fetch_acp_registry_entries(data_root=data_root, force_refresh=refresh)
    probes = await asyncio.gather(
        *(
            asyncio.to_thread(
                _probe_acp_registry_entry,
                entry.entry_id,
                entry.command,
                distribution_kind=entry.distribution_kind,
                explicit_acp_path=explicit_acp,
                data_root=data_root,
            )
            for entry in entries
        )
    )
    return AcpRegistryResponse(
        source=source,
        entries=[
            AcpRegistryEntryResponse(
                entry_id=entry.entry_id,
                display_name=entry.display_name,
                description=entry.description,
                icon_key=entry.icon_key,
                command=entry.command,
                args=list(entry.args),
                supports_google_oauth=entry.supports_google_oauth,
                distribution_policy=entry.distribution_policy,
                has_verified_checksum=entry.has_verified_checksum,
                locks_transitive_deps=entry.locks_transitive_deps,
                allow_silent_auto_update=entry.allow_silent_auto_update,
                requires_explicit_confirmation=entry.requires_explicit_confirmation,
                install_hint=entry.install_hint,
                homepage_url=entry.homepage_url,
                version=entry.version,
                distribution_kind=entry.distribution_kind,
                installed=installed,
                resolved_path=resolved_path,
            )
            for entry, (installed, resolved_path) in zip(entries, probes, strict=True)
        ],
    )


@router.post(
    "/acp/registry/{entry_id}/install",
    response_model=AcpRegistryInstallResponse,
    dependencies=[Depends(reject_embedded_agent)],
)
async def install_acp_registry_entry(
    entry_id: str,
    body: AcpRegistryInstallRequest,
) -> AcpRegistryInstallResponse:
    data_root = (await asyncio.to_thread(DataRootLayout.current)).root
    entry = await asyncio.to_thread(get_acp_registry_entry, entry_id, data_root=data_root, load_from_disk=True)
    if entry is None:
        raise NotFoundError("acp_registry_unknown", entry_id=entry_id)
    try:
        assert_acp_registry_install_allowed(entry, confirmed=body.confirmed, auto_update=False)
    except CliLifecycleError as exc:
        raise UnprocessableError("acp_registry_confirm_required") from exc

    return AcpRegistryInstallResponse(
        entry_id=entry.entry_id,
        status="manual_confirmed",
        job_id=None,
        install_hint=entry.install_hint,
        allow_silent_auto_update=False,
    )


_LEGACY_API_KEY_CONNECTION_FIELDS: frozenset[str] = frozenset(
    {
        "api_key",
        "base_url",
        "protocol",
        "from_custom_provider_id",
        "haiku_model",
        "sonnet_model",
        "opus_model",
        "subagent_model",
        "multiplier",
    }
)


class AgentModels(BaseModel):
    """Agent routing and optional model picker choices."""

    model_config = ConfigDict(extra="forbid")

    provider_id: str | None = None
    wire_protocol: WireProtocol | None = None
    engine_kind: str | None = None
    models: list[Annotated[str, Field(max_length=128)]] | None = None

    @field_validator("models")
    @classmethod
    def normalize_models(cls, models: list[str] | None) -> list[str] | None:
        return list(dict.fromkeys(item.strip() for item in models or () if item.strip())) or None


class CreateAgentRequest(AgentModels):
    display_name: str | None = None
    source_kind: Literal["provider", "oauth", "local_acp"] = "oauth"
    billing_mode: BillingMode | None = None
    preset_id: str | None = None
    account_ref: str | None = None
    account_label: str | None = None
    plan_tier: str | None = None
    cli_path: str | None = None
    cli_args: list[str] | None = None
    state_dir: str | None = None
    is_default: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def reject_legacy_credentials(cls, data: object) -> object:
        # Reject before extra-field validation, which would echo the API key in the error response.
        if isinstance(data, dict) and _LEGACY_API_KEY_CONNECTION_FIELDS.intersection(data):
            raise HTTPException(
                status_code=422,
                detail="Legacy API-key connection fields are no longer supported on /agent/agents. Configure unified API providers instead.",
            )
        return data


class UpdateAgentRequest(AgentModels):
    display_name: str | None = None
    billing_mode: BillingMode | None = None
    account_ref: str | None = None
    account_label: str | None = None
    plan_tier: str | None = None
    cli_path: str | None = None
    cli_args: list[str] | None = None
    state_dir: str | None = None


_ENGINE_ICON_KEYS: dict[str, str] = {
    "claude_code": "claude",
    "codex": "OpenAI",
    "pi": "Pi",
}

_ENGINE_SUBSCRIPTION_LABELS: dict[str, str] = {
    "claude_code": "Claude",
    "codex": "Codex",
}


def _connection_icon_key(conn: Agent) -> str | None:
    if conn.engine_kind == "acp":
        entry = get_acp_registry_entry(conn.preset_id)
        if entry is not None:
            return entry.icon_key
        if conn.source_kind == "oauth":
            return "Google"
        return None
    return _ENGINE_ICON_KEYS.get(conn.engine_kind)


def _agent_response(option: AgentOption) -> AgentResponse:
    conn = option.agent
    return AgentResponse(
        id=conn.id,
        display_name=conn.display_name,
        source_kind="provider" if conn.provider_id else normalize_auth_mode(conn.source_kind),
        provider_id=conn.provider_id,
        provider_display_name=option.provider_display_name,
        wire_protocol=conn.wire_protocol,
        health_status=option.health_status,
        eligible_models=list(option.eligible_models),
        billing_mode=normalize_billing_mode(conn.billing_mode),
        engine_kind=conn.engine_kind,
        preset_id=conn.preset_id,
        icon_key=_connection_icon_key(conn),
        account_ref=conn.account_ref,
        account_label=conn.account_label,
        plan_tier=conn.plan_tier,
        cli_path=conn.cli_path,
        cli_args=list(conn.cli_args) if conn.cli_args is not None else None,
        state_dir=conn.state_dir,
        models=conn.models,
        is_default=conn.is_default,
        created_at=dt_to_iso(conn.created_at),
    )


def _direct_engine(
    auth_mode: AuthMode, engine_kind: str | None, _t: Translator, registry: DriverRegistry
) -> EngineKind:
    try:
        chosen = resolve_engine_for_direct_connection(auth_mode=auth_mode, engine_kind=engine_kind)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=_t("agent_engine_incompatible")) from exc
    if registry.get(chosen) is None:
        raise HTTPException(status_code=422, detail=_t("agent_engine_unavailable", engine=chosen))
    return chosen


def _validated_state_dir(state_dir: str | None, _t: Translator) -> str | None:
    path = (state_dir or "").strip()
    if path:
        if "\0" not in path and (os.path.isabs(path) or path.startswith("~/")):
            return path
        raise HTTPException(status_code=422, detail=_t("agent_state_dir_absolute"))
    return None


def _validated_cli_args(cli_args: list[str] | None, _t: Translator) -> list[str] | None:
    if cli_args is None:
        return None
    if len(cli_args) > 128:
        raise HTTPException(status_code=422, detail=_t("acp_args_invalid"))
    cleaned: list[str] = []
    for item in cli_args:
        if "\x00" in item:
            raise HTTPException(status_code=422, detail=_t("acp_args_invalid"))
        cleaned.append(item)
    return cleaned


def _validate_cli_path_sync(
    cleaned: str,
    *,
    cli_args: list[str] | None,
    allow_bare_command: bool,
    data_root: Path | None = None,
) -> None:
    if not allow_bare_command and not (os.path.isabs(cleaned) or cleaned.startswith("~/")):
        raise CliPathInvalidError(f"CLI path must be absolute: {cleaned!r}", message_key="cli_path_absolute")
    resolved_root = data_root if data_root is not None else DataRootLayout.current().root
    validate_literal_argv(
        [cleaned, *(cli_args or [])],
        data_root=resolved_root,
        require_exists=False,
    )


@contextmanager
def _cli_path_errors_as_422(_t: Translator, *, fallback_path: str | None = None) -> Generator[None]:
    """保存入口与各探测入口共用：CLI 路径不安全或不合法一律 422，不落成 500。"""
    try:
        yield
    except CliPathInvalidError as exc:
        if exc.message_key == "cli_path_missing":
            path = exc.path or fallback_path or ""
            raise HTTPException(status_code=422, detail=_t("cli_path_missing", path=path)) from exc
        raise HTTPException(status_code=422, detail=_t(exc.message_key)) from exc


async def _validated_connection_cli_path(
    cli_path: str | None,
    _t: Translator,
    *,
    cli_args: list[str] | None = None,
    allow_bare_command: bool = False,
) -> str | None:
    cleaned = (cli_path or "").strip()
    if not cleaned:
        return None
    with _cli_path_errors_as_422(_t, fallback_path=cleaned):
        await asyncio.to_thread(
            _validate_cli_path_sync,
            cleaned,
            cli_args=cli_args,
            allow_bare_command=allow_bare_command,
        )
    return cleaned


async def _options(session: AsyncSession, registry: DriverRegistry) -> tuple[AgentOption, ...]:
    return (await list_agent_model_options(session, enabled_drivers=registry.engine_kinds)).agents


async def _response(session: AsyncSession, registry: DriverRegistry, agent_id: int) -> AgentResponse:
    return _agent_response(next(o for o in await _options(session, registry) if o.agent.id == agent_id))


async def _refresh_agent_images() -> None:
    invalidate_agent_image_adapters()
    invalidate_backend_cache()
    if worker := get_active_generation_worker():
        await worker.reload_limits()


async def _commit_agent(session: AsyncSession, registry: DriverRegistry, agent_id: int) -> AgentResponse:
    await seed_agent_image_default_if_empty(session, agent_id)
    result = await _response(session, registry, agent_id)
    await session.commit()
    await _refresh_agent_images()
    return result


async def _provider_fields(
    session: AsyncSession, registry: DriverRegistry, body: AgentModels, existing: Agent | None = None
):
    def value(name):
        return getattr(body, name) if name in body.model_fields_set else getattr(existing, name, None)

    options = await list_agent_model_options(session, enabled_drivers=registry.engine_kinds)
    pid = value("provider_id")
    group = next((g for g in options.provider_groups if g.provider_id == pid), None)
    if not group:
        raise UnprocessableError("request_invalid")
    engine = value("engine_kind") or preferred_engine_for_provider_group(group)
    candidate = Agent(engine_kind=engine, wire_protocol=value("wire_protocol"), models=value("models"))
    choices = eligible_models(candidate, group)
    if not choices or set(candidate.models or ()) - set(choices):
        raise UnprocessableError("request_invalid")
    return {
        "provider_id": pid,
        "display_name": (value("display_name") or "").strip() or group.provider_name,
        "engine_kind": engine,
        "billing_mode": group.billing_mode,
        "models": candidate.models,
        "wire_protocol": candidate.wire_protocol,
    }


@router.get("/agents", response_model=AgentListResponse)
async def list_agents(registry: RegistryDep, session: AsyncSession = Depends(get_async_session)) -> AgentListResponse:
    if not await AgentRepository(session).list_for_user():
        return AgentListResponse(agents=[])
    return AgentListResponse(agents=[_agent_response(item) for item in await _options(session, registry)])


@router.post("/agents", response_model=AgentResponse, status_code=201, dependencies=[Depends(reject_embedded_agent)])
async def create_agent(
    registry: RegistryDep,
    cli_paths: InstanceCliPaths,
    body: CreateAgentRequest,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> AgentResponse:
    repo = AgentRepository(session)
    if body.source_kind == "provider":
        fields = await _provider_fields(session, registry, body)
        conn = await repo.create(source_kind="provider", **fields)
    else:
        if body.provider_id is not None or body.wire_protocol:
            raise UnprocessableError("request_invalid")
        try:
            auth_mode = normalize_auth_mode(body.source_kind)
            billing_mode = normalize_billing_mode(body.billing_mode, auth_mode=auth_mode)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        engine_kind = _direct_engine(auth_mode, body.engine_kind, _t, registry)
        state_dir = _validated_state_dir(body.state_dir, _t)
        cli_args = _validated_cli_args(body.cli_args, _t)
        preset_id: str | None = body.preset_id
        requested_cli_path = body.cli_path
        account_ref: str | None = body.account_ref
        account_label: str | None = body.account_label
        plan_tier: str | None = body.plan_tier

        if auth_mode == "local_acp":
            data_root = (await asyncio.to_thread(DataRootLayout.current)).root
            registry_entry = await asyncio.to_thread(
                get_acp_registry_entry,
                preset_id,
                data_root=data_root,
                load_from_disk=True,
            )
            if registry_entry is not None and registry_entry.entry_id != ANTIGRAVITY_PRESET_ID:
                if not (requested_cli_path or "").strip():
                    requested_cli_path = registry_entry.command
                if cli_args is None:
                    cli_args = list(registry_entry.args)
            elif not preset_id:
                preset_id = ACP_CUSTOM_PRESET_ID
            cli_path = await _validated_connection_cli_path(
                requested_cli_path,
                _t,
                cli_args=cli_args,
                allow_bare_command=True,
            )
            if not cli_path:
                raise HTTPException(status_code=422, detail=_t("acp_command_required"))
            if (body.display_name or "").strip():
                display_name = (body.display_name or "").strip()
            elif registry_entry is not None and registry_entry.entry_id != ANTIGRAVITY_PRESET_ID:
                display_name = registry_entry.display_name
            else:
                display_name = f"ACP ({Path(cli_path).name})"
        else:
            if engine_kind == "acp" and not preset_id:
                preset_id = ANTIGRAVITY_PRESET_ID
            cli_path = await _validated_connection_cli_path(
                requested_cli_path,
                _t,
                cli_args=cli_args,
                allow_bare_command=(engine_kind == "acp"),
            )
            if not account_ref or not account_label:
                driver = registry.get(engine_kind)
                if driver is not None:
                    with _cli_path_errors_as_422(_t):
                        probe = await probe_driver_auth(
                            registry,
                            driver,
                            cli_path=cli_path or cli_paths.get(engine_kind),
                            state_dir=state_dir,
                            require_metadata=True,
                            require_rate_limits=False,
                            require_version=False,
                        )
                    account_ref = account_ref or probe.account_ref
                    account_label = account_label or probe.account_label
                    plan_tier = plan_tier or probe.plan_tier

            if (body.display_name or "").strip():
                display_name = (body.display_name or "").strip()
            elif engine_kind == "acp":
                display_name = f"Antigravity ({account_label})" if account_label else "Antigravity"
            else:
                engine_label = _ENGINE_SUBSCRIPTION_LABELS.get(engine_kind, engine_kind)
                display_name = f"{engine_label} ({account_label})" if account_label else f"{engine_label} Subscription"

        conn = await repo.create(
            display_name=display_name,
            source_kind=auth_mode,
            billing_mode=billing_mode,
            engine_kind=engine_kind,
            preset_id=preset_id,
            account_ref=account_ref,
            account_label=account_label,
            plan_tier=plan_tier,
            cli_path=cli_path,
            cli_args=cli_args,
            state_dir=state_dir,
            models=body.models,
        )
    if body.is_default is True or (body.is_default is None and await repo.get_default() is None):
        await repo.set_default(conn.id)
        await clear_agent_session_model_defaults(session)
    return await _commit_agent(session, registry, conn.id)


@router.patch("/agents/{agent_id}", response_model=AgentResponse, dependencies=[Depends(reject_embedded_agent)])
async def update_agent(
    registry: RegistryDep,
    agent_id: int,
    body: UpdateAgentRequest,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> AgentResponse:
    repo = AgentRepository(session)
    existing = await repo.get(agent_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=_t("agent_connection_not_found"))

    fields = body.model_dump(exclude_unset=True)
    if not fields:
        raise BadRequestError("agent_no_fields_to_update")
    if "display_name" in fields and not (body.display_name or "").strip():
        raise UnprocessableError("request_invalid")
    if existing.provider_id:
        if fields.keys() == {"display_name"}:
            fields["display_name"] = fields["display_name"].strip()
        else:
            fields = await _provider_fields(session, registry, body, existing)
        await repo.update(agent_id, **fields)
        return await _commit_agent(session, registry, agent_id)
    if body.provider_id is not None or body.wire_protocol:
        raise UnprocessableError("request_invalid")
    # Direct sessions resume through this Agent's account and native thread.
    if "engine_kind" in fields and body.engine_kind != existing.engine_kind:
        raise BadRequestError("agent_direct_harness_fixed")
    if "state_dir" in fields:
        fields["state_dir"] = _validated_state_dir(body.state_dir, _t)
    if "cli_args" in fields:
        fields["cli_args"] = _validated_cli_args(body.cli_args, _t)
    if "cli_path" in fields:
        fields["cli_path"] = await _validated_connection_cli_path(
            body.cli_path,
            _t,
            cli_args=fields.get("cli_args", existing.cli_args),
            allow_bare_command=(existing.engine_kind == "acp"),
        )
        if existing.source_kind == "local_acp" and not fields["cli_path"]:
            raise HTTPException(status_code=422, detail=_t("acp_command_required"))
    if fields.get("billing_mode") is None:
        fields.pop("billing_mode", None)

    conn = await repo.update(agent_id, **fields)
    if conn is None:
        raise HTTPException(status_code=404, detail=_t("agent_connection_not_found"))
    result = await _commit_agent(session, registry, agent_id)
    invalidate_driver_auth_probe(registry, existing.engine_kind)
    return result


@router.post("/agents/{agent_id}/clone", status_code=201, dependencies=[Depends(reject_embedded_agent)])
async def clone_agent(
    registry: RegistryDep, agent_id: int, session: AsyncSession = Depends(get_async_session)
) -> AgentResponse:
    repo = AgentRepository(session)
    original = await repo.get(agent_id)
    if not original:
        raise NotFoundError("agent_connection_not_found")
    names = {a.display_name for a in await repo.list_for_user()}
    i = 2
    while f"{original.display_name} ({i})" in names:
        i += 1
    fields = {
        key: getattr(original, key)
        for key in (
            "source_kind",
            "provider_id",
            "wire_protocol",
            "models",
            "engine_kind",
            "billing_mode",
            "preset_id",
            "account_ref",
            "account_label",
            "plan_tier",
            "state_dir",
            "cli_path",
            "cli_args",
        )
    }
    copy = await repo.create(display_name=f"{original.display_name} ({i})", **fields)
    return await _commit_agent(session, registry, copy.id)


@router.delete("/agents/{agent_id}", status_code=204, dependencies=[Depends(reject_embedded_agent)])
async def delete_agent(
    registry: RegistryDep, agent_id: int, session: AsyncSession = Depends(get_async_session)
) -> None:
    repo = AgentRepository(session)
    agent = await repo.get(agent_id)
    if not agent:
        raise NotFoundError("agent_connection_not_found")
    was_default = agent.is_default
    await repo.delete(agent_id)
    favorites = await _load_model_favorites(session)
    kept = [key for key in favorites if key.split(":", 2)[1] != str(agent_id)]
    if len(kept) != len(favorites):
        await SystemSettingRepository(session).upsert(
            MODEL_FAVORITES_SETTING_KEY, AgentModelFavorites(favorites=kept).model_dump_json()
        )
    if was_default:
        await clear_agent_session_model_defaults(session)
        for option in await _options(session, registry):
            if option.health_status == "ready":
                await repo.set_default(option.agent.id)
                break
    await session.commit()
    invalidate_driver_auth_probe(registry, agent.engine_kind)
    await _refresh_agent_images()


class SetDefaultResponse(BaseModel):
    agent_id: int


def raise_unsupported_agent_effort(exc: UnsupportedAgentReasoningEffortError) -> NoReturn:
    if exc.allowed:
        raise UnprocessableError(
            "agent_reasoning_effort_unsupported_with_allowed",
            model=exc.model,
            effort=exc.effort,
            allowed=", ".join(exc.allowed),
        ) from exc
    raise UnprocessableError(
        "agent_reasoning_effort_unsupported_none",
        model=exc.model,
        effort=exc.effort,
    ) from exc


@router.post(
    "/agents/{agent_id}/default", response_model=SetDefaultResponse, dependencies=[Depends(reject_embedded_agent)]
)
async def set_default_agent(
    registry: RegistryDep,
    agent_id: int,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> SetDefaultResponse:
    repo = AgentRepository(session)
    conn = await repo.get(agent_id)
    if conn is None:
        raise HTTPException(status_code=404, detail=_t("agent_connection_not_found"))
    if (await _response(session, registry, agent_id)).health_status != "ready":
        raise UnprocessableError("request_invalid")
    if not conn.is_default:
        await repo.set_default(agent_id)
        await clear_agent_session_model_defaults(session)
    await session.commit()
    return SetDefaultResponse(agent_id=agent_id)


class StartOAuthLoginRequest(BaseModel):
    engine_kind: str = "claude_code"
    mode: Literal["browser", "remote_callback"] = "remote_callback"
    cli_path: str | None = None
    state_dir: str | None = None


class CompleteOAuthCallbackRequest(BaseModel):
    engine_kind: str = "claude_code"
    callback_url: str | None = None
    code: str | None = None


@router.get("/oauth/probe", response_model=EngineAuthProbe, dependencies=[Depends(reject_embedded_agent)])
async def probe_oauth(
    registry: RegistryDep,
    cli_paths: InstanceCliPaths,
    _t: Translator,
    engine_kind: str = Query("claude_code"),
    cli_path: str | None = Query(None),
    state_dir: str | None = Query(None),
) -> EngineAuthProbe:
    state_dir = _validated_state_dir(state_dir, _t)
    validated_cli_path = await _validated_connection_cli_path(cli_path, _t, allow_bare_command=(engine_kind == "acp"))
    driver = registry.get(engine_kind)
    if driver is None:
        return EngineAuthProbe(engine_kind=engine_kind, cli_installed=False)
    with _cli_path_errors_as_422(_t):
        return await probe_driver_auth(
            registry,
            driver,
            cli_path=validated_cli_path or cli_paths.get(engine_kind),
            state_dir=state_dir,
            fresh=True,
            require_metadata=True,
            require_rate_limits=True,
            require_version=True,
        )


@router.post("/oauth/login", response_model=OAuthLoginStart, dependencies=[Depends(reject_embedded_agent)])
async def start_oauth_login(
    registry: RegistryDep, cli_paths: InstanceCliPaths, body: StartOAuthLoginRequest, _t: Translator
) -> OAuthLoginStart:
    state_dir = _validated_state_dir(body.state_dir, _t)
    validated_cli_path = await _validated_connection_cli_path(
        body.cli_path, _t, allow_bare_command=(body.engine_kind == "acp")
    )
    try:
        driver = registry.require(body.engine_kind)
        invalidate_driver_auth_probe(registry, body.engine_kind)
        with _cli_path_errors_as_422(_t):
            login = await driver.start_oauth_login(
                # The web client owns navigation even on loopback (Docker can also look local).
                mode="remote_callback",
                cli_path=validated_cli_path or cli_paths.get(body.engine_kind),
                state_dir=state_dir,
            )
        if login.status == "completed":
            invalidate_driver_auth_probe(registry, body.engine_kind)
            await _refresh_agent_images()
        return login
    except EngineError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/oauth/login/{login_id}", response_model=OAuthLoginStart, dependencies=[Depends(reject_embedded_agent)])
async def poll_oauth_login(
    registry: RegistryDep,
    login_id: str,
    engine_kind: str = Query("claude_code"),
) -> OAuthLoginStart:
    try:
        driver = registry.require(engine_kind)
        login = await driver.poll_oauth_login(login_id)
        if login.status in ("completed", "failed"):
            invalidate_driver_auth_probe(registry, engine_kind)
        if login.status == "completed":
            await _refresh_agent_images()
        return login
    except (KeyError, EngineError) as exc:
        raise NotFoundError("agent_login_expired") from exc


@router.post(
    "/oauth/login/{login_id}/callback", response_model=OAuthLoginStart, dependencies=[Depends(reject_embedded_agent)]
)
async def complete_oauth_callback(
    registry: RegistryDep,
    login_id: str,
    body: CompleteOAuthCallbackRequest,
) -> OAuthLoginStart:
    try:
        driver = registry.require(body.engine_kind)
        login = await driver.complete_oauth_callback(
            login_id,
            callback_url=body.callback_url,
            code=body.code,
        )
        invalidate_driver_auth_probe(registry, body.engine_kind)
        if login.status == "completed":
            await _refresh_agent_images()
        return login
    except (KeyError, OAuthCallbackForwardError, httpx2.HTTPError, OSError, ValueError, EngineError) as exc:
        detail = redact_diagnostic_text(exc)
        # OAuth query parameters and pasted codes are outside the generic credential patterns.
        for value in (body.callback_url, body.code):
            if value and value.strip():
                detail = detail.replace(value.strip(), "<redacted>")
        detail = re.sub(r"(?i)([?&](?:code|state)=)[^&\s]+", r"\1<redacted>", detail)
        logger.warning("OAuth callback failed for %s (%s): %s", body.engine_kind, type(exc).__name__, detail)
        if isinstance(exc, KeyError):
            raise NotFoundError("agent_login_expired") from exc
        if isinstance(exc, (OAuthCallbackForwardError, httpx2.HTTPError, OSError)):
            raise UnprocessableError("agent_callback_forward_failed", detail=detail) from exc
        if isinstance(exc, ValueError):
            raise UnprocessableError("agent_callback_invalid") from exc
        raise HTTPException(status_code=422, detail=detail) from exc


class ConnectionLimitsEntry(BaseModel):
    agent_id: int
    display_name: str
    engine_kind: str
    account_ref: str | None = None
    account_label: str | None = None
    plan_tier: str | None = None
    windows: list[AccountLimitWindow] = Field(default_factory=list)


class AccountLimitsResponse(BaseModel):
    accounts: list[ConnectionLimitsEntry]


@dataclass(frozen=True, slots=True)
class _LimitsTarget:
    agent_id: int
    display_name: str
    source_kind: str
    engine_kind: str
    account_ref: str | None
    account_label: str | None
    plan_tier: str | None
    cli_path: str | None
    state_dir: str | None


def _limits_target(conn: Agent) -> _LimitsTarget:
    return _LimitsTarget(
        agent_id=conn.id,
        display_name=conn.display_name,
        source_kind=conn.source_kind,
        engine_kind=conn.engine_kind,
        account_ref=conn.account_ref,
        account_label=conn.account_label,
        plan_tier=conn.plan_tier,
        cli_path=conn.cli_path,
        state_dir=conn.state_dir,
    )


async def _connection_account_limits(
    target: _LimitsTarget, registry: DriverRegistry, cli_paths: dict[str, str]
) -> list[AccountLimitWindow]:
    if target.source_kind != "oauth" and not target.account_ref:
        return []
    driver = registry.get(target.engine_kind)
    if driver is None:
        return []
    return await get_driver_account_limits(
        registry,
        driver,
        account_ref=target.account_ref,
        cli_path=target.cli_path or cli_paths.get(target.engine_kind),
        state_dir=target.state_dir,
    )


@router.get("/limits", response_model=AccountLimitsResponse, dependencies=[Depends(reject_embedded_agent)])
async def get_all_account_limits(
    registry: RegistryDep,
    cli_paths: InstanceCliPaths,
    session: AsyncSession = Depends(get_async_session),
) -> AccountLimitsResponse:
    conns = await AgentRepository(session).list_for_user()
    # Materialize immutable scalar snapshots before fanning out so AsyncSession is never touched concurrently.
    targets = [_limits_target(conn) for conn in conns if conn.source_kind == "oauth"]

    async def _fetch_target(target: _LimitsTarget) -> ConnectionLimitsEntry:
        try:
            windows = await _connection_account_limits(target, registry, cli_paths)
        except Exception:
            logger.debug("获取账号额度窗口失败 agent_id=%s", target.agent_id, exc_info=True)
            windows = []
        return _limits_entry(target, windows)

    accounts = list(await asyncio.gather(*(_fetch_target(target) for target in targets)))
    return AccountLimitsResponse(accounts=accounts)


@router.get(
    "/agents/{agent_id}/limits", response_model=ConnectionLimitsEntry, dependencies=[Depends(reject_embedded_agent)]
)
async def get_connection_limits(
    registry: RegistryDep,
    cli_paths: InstanceCliPaths,
    agent_id: int,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> ConnectionLimitsEntry:
    conn = await AgentRepository(session).get(agent_id)
    if conn is None:
        raise HTTPException(status_code=404, detail=_t("agent_connection_not_found"))
    target = _limits_target(conn)
    windows = await _connection_account_limits(target, registry, cli_paths)
    return _limits_entry(target, windows)


def _limits_entry(target: _LimitsTarget, windows: list[AccountLimitWindow]) -> ConnectionLimitsEntry:
    return ConnectionLimitsEntry(
        agent_id=target.agent_id,
        display_name=target.display_name,
        engine_kind=target.engine_kind,
        account_ref=target.account_ref,
        account_label=target.account_label,
        plan_tier=target.plan_tier,
        windows=windows,
    )


class AgentSessionDefaultsResponse(BaseModel):
    source_kind: AgentSourceKind = "direct"
    agent_id: int | None = None
    provider_id: str | None = None
    credential_type: AgentCredentialType | None = None
    credential_id: int | None = None
    wire_protocol: WireProtocol | None = None
    model: str | None = None
    reasoning_effort: ReasoningEffort | None = None
    permission_mode: PermissionMode
    permission_fallback_reason: str | None = None
    engine_kind: str | None = None
    capabilities: EngineCapabilities | None = None
    reasoning_efforts_known: bool
    allowed_reasoning_efforts: list[ReasoningEffort]
    hide_reasoning_effort: bool
    reasoning_effort_reset: bool = False
    reasoning_effort_reset_from: ReasoningEffort | None = None


class UpdateAgentSessionDefaultsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_id: int | None = None
    model: str | None = Field(default=None, max_length=128)
    reasoning_effort: str | None = Field(default=None, max_length=32)
    permission_mode: str | None = Field(default=None, max_length=32)


@router.get("/session-defaults", response_model=AgentSessionDefaultsResponse)
async def get_agent_session_defaults(
    registry: RegistryDep,
    session: AsyncSession = Depends(get_async_session),
) -> AgentSessionDefaultsResponse:
    config, cap, conn = await resolve_agent_session_defaults(session, enabled_drivers=registry.engine_kinds)
    return _session_defaults_response(registry, config, cap, conn)


def _session_defaults_response(
    registry: DriverRegistry,
    config: AgentSessionConfig,
    cap: AgentModelCapability,
    conn: Agent | None,
    *,
    reasoning_effort_reset: bool = False,
    reasoning_effort_reset_from: ReasoningEffort | None = None,
) -> AgentSessionDefaultsResponse:
    engine_kind = config.engine_kind or (conn.engine_kind if conn is not None else "claude_code")
    driver = registry.get(engine_kind)
    capabilities = driver.capabilities if driver is not None else None
    mode = capabilities.display_permission_mode(config.permission_mode) if capabilities else config.permission_mode
    return AgentSessionDefaultsResponse(
        source_kind=config.source_kind,
        agent_id=config.agent_id,
        provider_id=config.provider_id,
        credential_type=config.credential_type,
        credential_id=config.credential_id,
        wire_protocol=config.wire_protocol,
        model=config.model,
        reasoning_effort=config.reasoning_effort,
        permission_mode=mode,
        permission_fallback_reason=capabilities.fallback_reason(config.permission_mode, mode)
        if capabilities
        else permission_fallback_reason(config.permission_mode, mode),
        engine_kind=engine_kind,
        capabilities=capabilities,
        reasoning_efforts_known=cap.reasoning_efforts_known,
        allowed_reasoning_efforts=list(cap.allowed_reasoning_efforts),
        hide_reasoning_effort=cap.hide_reasoning_effort,
        reasoning_effort_reset=reasoning_effort_reset,
        reasoning_effort_reset_from=reasoning_effort_reset_from,
    )


@router.put(
    "/session-defaults", response_model=AgentSessionDefaultsResponse, dependencies=[Depends(reject_embedded_agent)]
)
async def update_agent_session_defaults(
    registry: RegistryDep,
    body: UpdateAgentSessionDefaultsRequest,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> AgentSessionDefaultsResponse:
    current, _cap, _conn = await resolve_agent_session_defaults(session, enabled_drivers=registry.engine_kinds)
    try:
        resolved = await resolve_switch_target(
            session,
            current,
            enabled_drivers=registry.engine_kinds,
            from_defaults=True,
            agent_id_provided="agent_id" in body.model_fields_set,
            agent_id=body.agent_id,
            model_provided="model" in body.model_fields_set,
            model=body.model,
            reasoning_effort_provided="reasoning_effort" in body.model_fields_set,
            reasoning_effort=body.reasoning_effort,
            permission_mode_provided="permission_mode" in body.model_fields_set,
            permission_mode=body.permission_mode,
        )
    except MissingAgentError as exc:
        raise HTTPException(status_code=404, detail=_t("agent_connection_not_found")) from exc
    except InvalidAgentSelectionError as exc:
        raise BadRequestError("request_invalid") from exc
    except InvalidPermissionModeError as exc:
        raise UnprocessableError("agent_permission_mode_invalid", value=exc.value) from exc
    except InvalidAgentReasoningEffortError as exc:
        raise UnprocessableError("reasoning_effort_invalid", value=exc.value) from exc
    except UnsupportedAgentReasoningEffortError as exc:
        raise_unsupported_agent_effort(exc)

    await save_agent_session_defaults(
        session,
        resolved.config,
        save_agent=bool(body.model_fields_set & {"agent_id", "model", "reasoning_effort"}),
        save_model="model" in body.model_fields_set,
        save_reasoning_effort="reasoning_effort" in body.model_fields_set or resolved.reasoning_effort_reset,
    )
    await session.commit()
    return _session_defaults_response(
        registry,
        resolved.config,
        resolved.capability,
        resolved.connection,
        reasoning_effort_reset=resolved.reasoning_effort_reset,
        reasoning_effort_reset_from=resolved.reasoning_effort_reset_from,
    )


class ProbeResultModel(BaseModel):
    success: bool
    status_code: int | None
    latency_ms: int | None
    error: str | None


class TestAgentResponseModel(BaseModel):
    overall: Literal["ok", "fail"]
    messages_probe: ProbeResultModel | None
    diagnosis: str | None
    messages_url: str
    reply: str


_PROBE_TIMEOUT_SECONDS = 45
_PROBE_CLEANUP_SECONDS = 10
_TEST_MESSAGE = "Reply briefly to confirm the connection is working. Do not use tools."


class _ProbeFailure(Exception):
    def __init__(self, diagnosis: str, message: str):
        super().__init__(message)
        self.diagnosis = diagnosis


class _ProbeTurnError(EngineError):
    """测试消息这一轮失败；``status_code`` 是引擎报告的上游 HTTP 状态，供诊断归类。"""

    def __init__(self, message: str, status_code: object):
        super().__init__(message)
        self.status_code = status_code


class _ProbeDone(BaseModel):
    overall: Literal["ok", "fail"]
    reply: str
    latency_ms: int
    diagnosis: str | None
    error: str | None
    messages_url: str = Field(exclude=True)


type _ProbeEvent = tuple[str, dict[str, str]] | _ProbeDone


@dataclass(frozen=True)
class _ProbeTarget:
    connection: Agent
    source: ResolvedAgentSwitch
    registry: DriverRegistry
    driver: AgentEngineDriver
    cli_path: str | None


async def _resolve_probe(session: AsyncSession, registry: DriverRegistry, conn: Agent) -> _ProbeTarget | _ProbeFailure:
    model = None
    if conn.source_kind == "provider":
        agent = await _response(session, registry, conn.id)
        if agent.health_status != "ready":
            return _ProbeFailure(agent.health_status, agent.health_status)
        if not agent.provider_id or not agent.eligible_models:
            return _ProbeFailure("no_eligible_models", "No eligible text model")
        model = agent.eligible_models[0]

    # Select the Agent as Studio does for a new session, including its active credential and protocol.
    source = await resolve_switch_target(
        session,
        AgentSessionConfig(),
        agent_id_provided=True,
        agent_id=conn.id,
        model_provided=True,
        model=model,
        enabled_drivers=registry.engine_kinds if conn.source_kind == "provider" else None,
    )
    engine = source.config.engine_kind or conn.engine_kind
    driver = registry.get(engine)
    if driver is None:
        return _ProbeFailure("cli_missing", f"Engine {engine!r} unavailable")
    path = conn.cli_path or (await _instance_cli_paths(session)).get(engine)
    # Agent has only eagerly loaded scalar columns. Drivers receive a detached snapshot.
    session.expunge(conn)
    return _ProbeTarget(conn, source, registry, driver, path)


class _MessageProbe:
    def __init__(self) -> None:
        self.queue = asyncio.Queue[_ProbeEvent | None]()
        self.reply = ""
        self.messages_url = ""

    async def delta(self, text: str) -> None:
        if text:
            self.reply += text
            self.queue.put_nowait(("delta", {"text": text}))

    async def verify_login(self, target: _ProbeTarget) -> str | None:
        conn, driver, path = target.connection, target.driver, target.cli_path
        cli_args = conn.cli_args if isinstance(driver, AcpEngineDriver) and conn.cli_args is not None else None
        auth = await probe_driver_auth(
            target.registry,
            driver,
            cli_path=path,
            state_dir=conn.state_dir,
            cli_args=cli_args,
            fresh=True,
            require_metadata=True,
            require_rate_limits=False,
            require_version=False,
        )
        self.messages_url = auth.cli_path or ""
        if not auth.cli_installed:
            raise _ProbeFailure("cli_missing", "CLI executable not found")
        if auth.auth_status == "unchecked":
            logger.info("Agent login probe inconclusive for %s, verifying with live session", conn.engine_kind)
            return conn.account_ref
        if not auth.logged_in:
            if conn.source_kind == "local_acp":
                raise _ProbeFailure("acp_handshake_failed", "Local ACP session handshake failed")
            raise _ProbeFailure("oauth_not_logged_in", "CLI not logged in")
        if conn.account_ref and auth.account_ref and conn.account_ref != auth.account_ref:
            logger.warning(
                "Agent test subscription account changed (expected=%s actual=%s); continuing with current login",
                conn.account_ref,
                auth.account_ref,
            )
        return auth.account_ref or conn.account_ref

    async def send(self, target: _ProbeTarget) -> None:
        conn, source = target.connection, target.source
        tmp = handle = None
        finished = False
        try:
            async with asyncio.timeout(_PROBE_TIMEOUT_SECONDS):
                account = None if conn.source_kind == "provider" else await self.verify_login(target)
                model = source.config.model
                tmp = await asyncio.to_thread(tempfile.TemporaryDirectory, prefix="arcreel-probe-")
                spec = EngineSessionSpec(
                    session_id=str(uuid.uuid4()),
                    project_name="connection-test",
                    project_cwd=Path(str(tmp.name)),
                    data_root=(await asyncio.to_thread(DataRootLayout.current)).root,
                    user_id=conn.user_id,
                    role="probe",
                    permission_mode="approval-required",
                    max_turns=1,
                    connection=source.connection,
                    api_binding=source.api_binding,
                    model=model,
                    reasoning_effort=source.config.reasoning_effort,
                    explicit_cli_path=target.cli_path,
                    verified_account_ref=account,
                    pricing=source.pricing,
                    env_overrides=build_process_env_overrides(
                        api_binding=source.api_binding, model=model, role="probe"
                    ),
                )
                handle = await target.driver.open_session(spec)
                await handle.start()
                self.queue.put_nowait(("status", {"phase": "sending"}))
                await handle.send_message(_TEST_MESSAGE, message_uuid=str(uuid.uuid4()))
                async for frame in handle.events():
                    if frame.get("parent_tool_use_id"):
                        continue
                    match frame:
                        case {
                            "type": "stream_event",
                            "event": {
                                "type": "content_block_delta",
                                "delta": {"type": "text_delta", "text": str(text)},
                            },
                        }:
                            await self.delta(text)
                        case {"type": "assistant", "content": content} if not self.reply and not frame.get("error"):
                            await self.delta(content_text(content))
                        case {"type": "result"}:
                            finished = True
                            if frame.get("is_error") or frame.get("subtype", "success") != "success":
                                raise _ProbeTurnError(
                                    frame.get("result") or "Test message failed", frame.get("api_error_status")
                                )
                            if not self.reply and isinstance(frame.get("result"), str):
                                await self.delta(frame["result"])
                            return
                raise EngineError("Session ended before the test completed")
        finally:
            await settle_transaction(self.cleanup(handle, tmp, interrupt=not finished))

    @staticmethod
    async def cleanup(handle: EngineSessionHandle | None, tmp: tempfile.TemporaryDirectory | None, *, interrupt: bool):
        try:
            if handle is not None:
                async with asyncio.timeout(_PROBE_CLEANUP_SECONDS):
                    await handle.close(interrupt_first=interrupt)
        except TimeoutError:
            logger.warning("Agent 测试会话关闭超时")
        finally:
            if tmp is not None:
                try:
                    async with asyncio.timeout(_PROBE_CLEANUP_SECONDS):
                        await asyncio.to_thread(tmp.cleanup)
                except TimeoutError:
                    logger.warning("Agent 测试临时目录清理超时")

    async def run(self, target: _ProbeTarget | _ProbeFailure, _t: Translator) -> None:
        started = time.monotonic()
        diagnosis = error = None
        try:
            if isinstance(target, _ProbeFailure):
                raise target
            await self.send(target)
            if not self.reply.strip():
                raise _ProbeFailure("empty_reply", "No assistant text returned")
        except _ProbeFailure as exc:
            diagnosis, error = exc.diagnosis, str(exc)
        except TimeoutError, TextWaitTimeout:
            diagnosis, error = "timeout", _t("text_model_test_timeout")
        except (EngineCLINotFoundError, CliPathInvalidError) as exc:
            diagnosis, error = "cli_missing", safe_error_summary(exc)
        except Exception as exc:
            if isinstance(target, _ProbeTarget) and target.source.api_binding is not None:
                diagnosis, error = classify_model_test_exception(exc, _t=_t)
            else:
                diagnosis, error = "unknown", safe_error_summary(exc)
        self.queue.put_nowait(
            _ProbeDone(
                overall="fail" if diagnosis else "ok",
                reply=self.reply,
                latency_ms=round((time.monotonic() - started) * 1000),
                diagnosis=diagnosis,
                error=error,
                messages_url=self.messages_url,
            )
        )


async def _probe_events(
    target: _ProbeTarget | _ProbeFailure, _t: Translator, conn: Agent
) -> AsyncGenerator[_ProbeEvent]:
    yield "status", {"phase": "probing"}
    probe = _MessageProbe()
    task = asyncio.create_task(probe.run(target, _t))
    task.add_done_callback(lambda _: probe.queue.put_nowait(None))
    try:
        while (event := await probe.queue.get()) is not None:
            if isinstance(event, _ProbeDone):
                binding = target.source.api_binding if isinstance(target, _ProbeTarget) else None
                telemetry.provider_tested(
                    "test_msg",
                    event.overall == "ok",
                    event.diagnosis,
                    event.latency_ms,
                    provider=conn.provider_id,
                    engine=conn.engine_kind,
                    url=binding.base_url if binding else None,
                )
            yield event
        task.result()
    finally:
        # Starlette cancels the stream task on disconnect. Drain driver teardown under cancellation.
        with CancelScope(shield=True):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def _agent_probe(
    registry: RegistryDep, agent_id: int, _t: Translator
) -> AsyncGenerator[AsyncGenerator[_ProbeEvent]]:
    # End the read transaction before sending headers, probing the CLI or waiting for model output.
    async with async_session_factory() as session:
        conn = await AgentRepository(session).get(agent_id)
        if conn is None:
            raise HTTPException(status_code=404, detail=_t("agent_connection_not_found"))
        try:
            target = await _resolve_probe(session, registry, conn)
        except Exception as exc:
            target = _ProbeFailure("unknown", safe_error_summary(exc))

    # A disconnect can also occur during ASGI send, while the generator is suspended at yield.
    async with aclosing(_probe_events(target, _t, conn)) as events:
        yield events


ProbeEvents = Annotated[AsyncGenerator[_ProbeEvent], Depends(_agent_probe)]


@router.post("/agents/{agent_id}/test/stream", dependencies=[Depends(reject_embedded_agent)])
async def stream_connection_test(events: ProbeEvents) -> StreamingResponse:
    async def stream() -> AsyncGenerator[str]:
        async for event in events:
            if isinstance(event, _ProbeDone):
                yield f"event: done\ndata: {event.model_dump_json()}\n\n"
            else:
                name, payload = event
                yield f"event: {name}\ndata: {json.dumps(payload)}\n\n"

    return StreamingResponse(
        stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


@router.post(
    "/agents/{agent_id}/test",
    response_model=TestAgentResponseModel,
    dependencies=[Depends(reject_embedded_agent)],
)
async def run_connection_test(events: ProbeEvents) -> TestAgentResponseModel:
    async for event in events:
        if isinstance(event, _ProbeDone):
            ok = event.overall == "ok"
            return TestAgentResponseModel(
                overall=event.overall,
                reply=event.reply,
                messages_url=event.messages_url,
                diagnosis=event.diagnosis,
                messages_probe=ProbeResultModel(
                    success=ok, status_code=200 if ok else None, latency_ms=event.latency_ms, error=event.error
                ),
            )
    raise RuntimeError("Agent test ended without a result")
