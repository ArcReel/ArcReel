"""Multi-engine Agent Connection, Protocol, OAuth, Limits, and Session Defaults API.

Route prefix: /api/v1/agent
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal, NoReturn
from urllib.parse import urlparse

import httpx2
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from arcreel_catalog_core import ReasoningEffort
from lib.agent.acp_registry import (
    ACP_CUSTOM_PRESET_ID,
    ANTIGRAVITY_PRESET_ID,
    AcpDistributionPolicy,
    assert_acp_registry_install_allowed,
    get_acp_registry_entry,
    list_acp_registry_entries,
)
from lib.agent.agent_provider_catalog import CUSTOM_SENTINEL_ID, get_preset, list_presets
from lib.agent.cli_lifecycle import (
    CliLifecycleError,
    CliManualUpdateRequiredError,
    CliPathInvalidError,
    CliPathUnsafeError,
    resolve_cli_executable,
    validate_literal_argv,
)
from lib.agent.credential_tiers import Tier, tier_statuses
from lib.agent.permissions import (
    InvalidPermissionModeError,
    PermissionMode,
)
from lib.agent.protocols import (
    PROTOCOL_ROUTES,
    AuthMode,
    BillingMode,
    EngineKind,
    WireProtocol,
    normalize_auth_mode,
    normalize_billing_mode,
    resolve_engine_for_connection,
)
from lib.agent.session_config import (
    InvalidAgentConnectionSelectionError,
    InvalidAgentReasoningEffortError,
    MissingAgentConnectionError,
    UnsupportedAgentReasoningEffortError,
    clear_agent_session_defaults,
    evaluate_agent_model_capability,
    resolve_agent_session_defaults,
    resolve_switch_target,
    save_agent_session_defaults,
)
from lib.backends.artifact_download_guard import ArtifactDestinationRejectedError, artifact_http_client
from lib.catalog import query as catalog
from lib.config.anthropic_probe import DiagnosisCode, run_test
from lib.config.anthropic_probe import ProbeResult as ProbeResultDC
from lib.config.anthropic_probe import TestConnectionResponse as TestConnectionResponseDC
from lib.config.repository import SystemSettingRepository, mask_secret
from lib.config.url_utils import InvalidAnthropicBaseUrlError, validate_anthropic_base_url
from lib.db import get_async_session
from lib.db.base import dt_to_iso
from lib.db.models.agent_connection import AgentConnection
from lib.db.repositories.agent_connection_repo import AgentConnectionRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.infra.api_errors import ApiError, BadRequestError, NotFoundError, UnprocessableError
from lib.infra.data_root_layout import DataRootLayout
from lib.infra.logging_utils import redact_diagnostic_text
from server.agent_runtime.cli_manager import get_cli_lifecycle_manager, get_explicit_cli_paths_from_settings
from server.agent_runtime.driver import (
    AccountLimitWindow,
    DriverRegistry,
    EngineAuthProbe,
    EngineCapabilities,
    EngineError,
    OAuthLoginStart,
)
from server.agent_runtime.drivers.acp import AcpEngineDriver
from server.auth import reject_embedded_agent
from server.i18n import Translator

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/agent", tags=["Agent 配置"])


def get_driver_registry() -> DriverRegistry:
    from server.routers.assistant import get_assistant_service

    return get_assistant_service().session_manager.drivers


RegistryDep = Annotated[DriverRegistry, Depends(get_driver_registry)]


async def _instance_cli_paths(session: AsyncSession = Depends(get_async_session)) -> dict[str, str]:
    settings = await SystemSettingRepository(session).get_prefixed("agent_cli_path_")
    return get_explicit_cli_paths_from_settings(settings)


InstanceCliPaths = Annotated[dict[str, str], Depends(_instance_cli_paths)]


class PresetProviderResponse(BaseModel):
    id: str
    display_name: str
    icon_key: str
    messages_url: str
    discovery_url: str | None
    default_model: str
    suggested_models: list[str]
    docs_url: str | None
    api_key_url: str | None
    notes: str | None
    api_key_pattern: str | None
    is_recommended: bool


class PresetProvidersResponse(BaseModel):
    providers: list[PresetProviderResponse]
    custom_sentinel_id: str


@router.get("/preset-providers", response_model=PresetProvidersResponse)
async def list_preset_providers(_t: Translator) -> PresetProvidersResponse:
    return PresetProvidersResponse(
        providers=[
            PresetProviderResponse(
                id=p.id,
                display_name=p.display_name,
                icon_key=p.icon_key,
                messages_url=p.messages_url,
                discovery_url=p.discovery_url,
                default_model=p.default_model,
                suggested_models=list(p.suggested_models),
                docs_url=p.docs_url,
                api_key_url=p.api_key_url,
                notes=_t(p.notes_i18n_key) if p.notes_i18n_key else None,
                api_key_pattern=p.api_key_pattern,
                is_recommended=p.is_recommended,
            )
            for p in list_presets()
        ],
        custom_sentinel_id=CUSTOM_SENTINEL_ID,
    )


class ProtocolRouteResponse(BaseModel):
    protocol: WireProtocol
    default_engine_kind: str
    supported_engine_kinds: list[str]
    available_engine_kinds: list[str]
    supports_presets: bool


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
                supports_presets=spec.supports_presets,
            )
            for spec in PROTOCOL_ROUTES.values()
        ]
    )


class EnginesResponse(BaseModel):
    engines: list[EngineCapabilities]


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
    installed: bool = False
    resolved_path: str | None = None


class AcpRegistryResponse(BaseModel):
    entries: list[AcpRegistryEntryResponse]


class AcpRegistryInstallRequest(BaseModel):
    confirmed: bool = False
    version: str | None = None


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
    explicit_acp_path: str | None,
    data_root: Path,
) -> tuple[bool, str | None]:
    try:
        if entry_id == ANTIGRAVITY_PRESET_ID:
            resolved = resolve_cli_executable("acp", explicit_path=explicit_acp_path, data_root=data_root)
            return resolved.executable_path is not None, resolved.executable_path
        exe, _ = validate_literal_argv([command], data_root=data_root, require_exists=True)
        return True, exe
    except (CliPathInvalidError, CliPathUnsafeError):
        return False, None


@router.get("/acp/registry", response_model=AcpRegistryResponse, dependencies=[Depends(reject_embedded_agent)])
async def list_acp_registry(cli_paths: InstanceCliPaths) -> AcpRegistryResponse:
    data_root = DataRootLayout.current().root
    explicit_acp = cli_paths.get("acp")
    entries = list_acp_registry_entries()
    probes = await asyncio.gather(
        *(
            asyncio.to_thread(
                _probe_acp_registry_entry,
                entry.entry_id,
                entry.command,
                explicit_acp_path=explicit_acp,
                data_root=data_root,
            )
            for entry in entries
        )
    )
    return AcpRegistryResponse(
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
                installed=installed,
                resolved_path=resolved_path,
            )
            for entry, (installed, resolved_path) in zip(entries, probes, strict=True)
        ]
    )


@router.post(
    "/acp/registry/{entry_id}/install",
    response_model=AcpRegistryInstallResponse,
    dependencies=[Depends(reject_embedded_agent)],
)
async def install_acp_registry_entry(
    entry_id: str,
    body: AcpRegistryInstallRequest,
    _t: Translator,
) -> AcpRegistryInstallResponse:
    entry = get_acp_registry_entry(entry_id)
    if entry is None:
        raise NotFoundError("acp_registry_unknown", entry_id=entry_id)
    try:
        assert_acp_registry_install_allowed(entry, confirmed=body.confirmed, auto_update=False)
    except CliManualUpdateRequiredError as exc:
        raise UnprocessableError("acp_registry_confirm_required") from exc

    if entry.distribution_policy == "managed_verified":
        manager = get_cli_lifecycle_manager()
        try:
            job = await manager.start_managed_install("acp", version=body.version)
        except CliLifecycleError as exc:
            raise ApiError(exc.message_key, status_code=exc.status_code).with_diagnostic(
                {"message": redact_diagnostic_text(exc)}
            ) from exc
        return AcpRegistryInstallResponse(
            entry_id=entry.entry_id,
            status="queued",
            job_id=job.job_id,
            install_hint=entry.install_hint,
            allow_silent_auto_update=entry.allow_silent_auto_update,
        )

    return AcpRegistryInstallResponse(
        entry_id=entry.entry_id,
        status="manual_confirmed",
        job_id=None,
        install_hint=entry.install_hint,
        allow_silent_auto_update=False,
    )


@router.get("/engines", response_model=EnginesResponse)
async def list_engines(registry: RegistryDep) -> EnginesResponse:
    return EnginesResponse(engines=registry.list_capabilities())


class TierStatusResponse(BaseModel):
    tier: Tier
    model_name: str | None
    entry_display_name: str | None
    manually_bound: bool
    binding_stale: bool
    priced: bool


class ConnectionResponse(BaseModel):
    id: int
    display_name: str
    auth_mode: AuthMode
    billing_mode: BillingMode
    protocol: str | None
    engine_kind: str
    engine_override: bool
    preset_id: str | None
    icon_key: str | None
    base_url: str | None
    api_key_masked: str | None
    account_ref: str | None
    account_label: str | None
    plan_tier: str | None
    cli_path: str | None
    cli_args: list[str] | None = None
    state_dir: str | None
    model: str | None
    haiku_model: str | None
    sonnet_model: str | None
    opus_model: str | None
    subagent_model: str | None
    multiplier: float
    tiers: list[TierStatusResponse]
    is_active: bool
    created_at: str | None


class ConnectionListResponse(BaseModel):
    connections: list[ConnectionResponse]


class CreateConnectionRequest(BaseModel):
    display_name: str | None = None
    auth_mode: AuthMode = "api_key"
    billing_mode: BillingMode | None = None
    protocol: WireProtocol | None = None
    engine_kind: str | None = None
    preset_id: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    from_custom_provider_id: int | None = None
    account_ref: str | None = None
    account_label: str | None = None
    plan_tier: str | None = None
    cli_path: str | None = None
    cli_args: list[str] | None = None
    state_dir: str | None = None
    model: str | None = None
    haiku_model: str | None = None
    sonnet_model: str | None = None
    opus_model: str | None = None
    subagent_model: str | None = None
    multiplier: float = Field(default=1.0, ge=0, allow_inf_nan=False)
    tier_bindings: dict[Tier, str | None] | None = None
    activate: bool | None = None


class UpdateConnectionRequest(BaseModel):
    display_name: str | None = None
    billing_mode: BillingMode | None = None
    engine_kind: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    account_ref: str | None = None
    account_label: str | None = None
    plan_tier: str | None = None
    cli_path: str | None = None
    cli_args: list[str] | None = None
    state_dir: str | None = None
    model: str | None = None
    haiku_model: str | None = None
    sonnet_model: str | None = None
    opus_model: str | None = None
    subagent_model: str | None = None
    multiplier: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    tier_bindings: dict[Tier, str | None] | None = None


class TierBindingRequest(BaseModel):
    entry_binding: str


_ENGINE_ICON_KEYS: dict[str, str] = {
    "claude_code": "claude",
    "codex": "OpenAI",
    "pi": "Pi",
}

_ENGINE_SUBSCRIPTION_LABELS: dict[str, str] = {
    "claude_code": "Claude",
    "codex": "Codex",
    "pi": "Pi",
}


def _connection_icon_key(conn: AgentConnection, preset_icon: str | None) -> str | None:
    if preset_icon:
        return preset_icon
    if conn.engine_kind == "acp":
        entry = get_acp_registry_entry(conn.preset_id)
        if entry is not None:
            return entry.icon_key
        if conn.preset_id != ACP_CUSTOM_PRESET_ID:
            return "Google"
        return None
    return _ENGINE_ICON_KEYS.get(conn.engine_kind)


def _conn_to_response(conn: AgentConnection, settings: dict[str, str]) -> ConnectionResponse:
    preset = get_preset(conn.preset_id) if conn.preset_id and conn.preset_id != CUSTOM_SENTINEL_ID else None
    return ConnectionResponse(
        id=conn.id,
        display_name=conn.display_name,
        auth_mode=conn.auth_mode,  # type: ignore[arg-type]  # validated against AuthMode on write
        billing_mode=conn.billing_mode,  # type: ignore[arg-type]  # validated against BillingMode on write
        protocol=conn.protocol,
        engine_kind=conn.engine_kind,
        engine_override=bool(conn.engine_override),
        preset_id=conn.preset_id,
        icon_key=_connection_icon_key(conn, preset.icon_key if preset else None),
        base_url=conn.base_url,
        api_key_masked=mask_secret(conn.api_key) if conn.api_key else None,
        account_ref=conn.account_ref,
        account_label=conn.account_label,
        plan_tier=conn.plan_tier,
        cli_path=conn.cli_path,
        cli_args=list(conn.cli_args) if conn.cli_args is not None else None,
        state_dir=conn.state_dir,
        model=conn.model,
        haiku_model=conn.haiku_model,
        sonnet_model=conn.sonnet_model,
        opus_model=conn.opus_model,
        subagent_model=conn.subagent_model,
        multiplier=conn.multiplier,
        tiers=[
            TierStatusResponse(
                tier=status.tier,
                model_name=status.model_name,
                entry_display_name=status.entry_display_name,
                manually_bound=status.manually_bound,
                binding_stale=status.binding_stale,
                priced=status.priced,
            )
            for status in tier_statuses(conn, settings)
        ],
        is_active=conn.is_active,
        created_at=dt_to_iso(conn.created_at),
    )


def _validated_tier_bindings(bindings: dict[Tier, str | None] | None, _t: Translator) -> dict[Tier, str | None]:
    validated: dict[Tier, str | None] = {}
    for tier, ref in (bindings or {}).items():
        ref = (ref or "").strip() or None
        if ref is not None and catalog.find_bound_entry(ref, "text") is None:
            raise HTTPException(status_code=422, detail=_t("agent_tier_binding_invalid"))
        validated[tier] = ref
    return validated


def _normalized_base_url(raw: str, _t: Translator) -> str:
    try:
        return validate_anthropic_base_url(raw)
    except InvalidAnthropicBaseUrlError as exc:
        raise HTTPException(status_code=422, detail=_t("agent_base_url_invalid")) from exc


def _validated_http_base_url(raw: str, _t: Translator) -> str:
    cleaned = raw.strip().rstrip("/")
    try:
        parsed = urlparse(cleaned)
        port = parsed.port
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=_t("agent_base_url_invalid")) from exc
    if parsed.scheme not in ("http", "https") or not parsed.hostname or port == 0 or parsed.username or parsed.password:
        raise HTTPException(status_code=422, detail=_t("agent_base_url_invalid"))
    return cleaned


_GEMINI_API_VERSION_SEGMENT = re.compile(r"^v\d+(?:(?:alpha|beta)\d*)?$")


def _gemini_versioned_root(base_url: str) -> str:
    """Gemini SDK 在根地址后追加 ``/v1beta``；探测与之对齐，已带版本段的地址不重复追加。"""
    last_segment = urlparse(base_url).path.rstrip("/").rsplit("/", 1)[-1]
    if _GEMINI_API_VERSION_SEGMENT.match(last_segment):
        return base_url
    return f"{base_url}/v1beta"


def _connection_engine(
    auth_mode: str, protocol: str | None, engine_kind: str | None, _t: Translator, registry: DriverRegistry
) -> tuple[EngineKind, bool]:
    try:
        chosen, override = resolve_engine_for_connection(
            auth_mode=normalize_auth_mode(auth_mode),
            protocol=protocol,
            engine_kind=engine_kind,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=_t("agent_engine_incompatible")) from exc
    if registry.get(chosen) is None:
        raise HTTPException(status_code=422, detail=_t("agent_engine_unavailable", engine=chosen))
    return chosen, override


def _validate_stored_engine(conn: AgentConnection, _t: Translator, registry: DriverRegistry) -> None:
    engine, _ = _connection_engine(conn.auth_mode, conn.protocol, conn.engine_kind, _t, registry)
    if engine != conn.engine_kind:
        raise HTTPException(status_code=422, detail=_t("agent_engine_incompatible"))


def _validated_state_dir(state_dir: str | None, _t: Translator) -> str | None:
    path = (state_dir or "").strip()
    if path:
        try:
            if Path(path).expanduser().is_absolute():
                return path
        except RuntimeError:
            pass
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
    data_root: Path,
) -> None:
    if not allow_bare_command and not Path(cleaned).expanduser().is_absolute():
        raise CliPathInvalidError(f"CLI path must be absolute: {cleaned!r}", message_key="cli_path_absolute")
    validate_literal_argv(
        [cleaned, *(cli_args or [])],
        data_root=data_root,
        require_exists=False,
    )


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
            data_root=DataRootLayout.current().root,
        )
    return cleaned


@contextmanager
def _cli_path_errors_as_422(_t: Translator, *, fallback_path: str | None = None) -> Generator[None]:
    """保存入口与各探测入口共用：CLI 路径不安全或不合法一律 422，不落成 500。"""
    try:
        yield
    except CliPathUnsafeError as exc:
        raise HTTPException(status_code=422, detail=_t("cli_path_unsafe")) from exc
    except CliPathInvalidError as exc:
        if exc.message_key == "cli_path_missing":
            path = exc.path or fallback_path or ""
            raise HTTPException(status_code=422, detail=_t("cli_path_missing", path=path)) from exc
        raise HTTPException(status_code=422, detail=_t(exc.message_key)) from exc


async def _resolve_api_key_source(
    body: CreateConnectionRequest, _t: Translator, session: AsyncSession
) -> tuple[str, str | None]:
    if body.from_custom_provider_id is None:
        if not body.api_key:
            raise HTTPException(status_code=422, detail=_t("agent_api_key_required"))
        return body.api_key, body.base_url
    if body.api_key is not None:
        raise HTTPException(status_code=422, detail=_t("agent_api_key_source_conflict"))
    provider = await CustomProviderRepository(session).get_provider(body.from_custom_provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail=_t("provider_not_found"))
    if not provider.api_key:
        raise HTTPException(status_code=422, detail=_t("agent_import_provider_no_key"))
    return provider.api_key, body.base_url or provider.base_url


@router.get("/connections", response_model=ConnectionListResponse)
async def list_connections(
    session: AsyncSession = Depends(get_async_session),
) -> ConnectionListResponse:
    repo = AgentConnectionRepository(session)
    conns = await repo.list_for_user()
    settings = await SystemSettingRepository(session).get_all()
    return ConnectionListResponse(connections=[_conn_to_response(c, settings) for c in conns])


@router.post(
    "/connections", response_model=ConnectionResponse, status_code=201, dependencies=[Depends(reject_embedded_agent)]
)
async def create_connection(
    registry: RegistryDep,
    cli_paths: InstanceCliPaths,
    body: CreateConnectionRequest,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> ConnectionResponse:
    try:
        auth_mode = normalize_auth_mode(body.auth_mode)
        billing_mode = normalize_billing_mode(body.billing_mode, auth_mode=auth_mode)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    state_dir = _validated_state_dir(body.state_dir, _t)
    cli_args = _validated_cli_args(body.cli_args, _t)
    protocol: WireProtocol | None = None
    preset_id: str | None = body.preset_id
    base_url: str | None = None
    api_key: str | None = None
    account_ref: str | None = body.account_ref
    account_label: str | None = body.account_label
    plan_tier: str | None = body.plan_tier
    model: str | None = body.model

    if auth_mode == "api_key":
        protocol = body.protocol or "anthropic"
    engine_kind, engine_override = _connection_engine(auth_mode, protocol, body.engine_kind, _t, registry)
    requested_cli_path = body.cli_path
    if auth_mode == "subscription" and engine_kind == "acp":
        registry_entry = get_acp_registry_entry(preset_id)
        if registry_entry is not None and registry_entry.entry_id != ANTIGRAVITY_PRESET_ID:
            if not (requested_cli_path or "").strip():
                requested_cli_path = registry_entry.command
            if cli_args is None:
                cli_args = list(registry_entry.args)
    cli_path = await _validated_connection_cli_path(
        requested_cli_path,
        _t,
        cli_args=cli_args,
        allow_bare_command=(engine_kind == "acp"),
    )
    if auth_mode == "subscription":
        if engine_kind == "acp":
            if preset_id == ACP_CUSTOM_PRESET_ID and not cli_path:
                raise HTTPException(status_code=422, detail=_t("acp_command_required"))
            if preset_id is None and cli_path is None:
                preset_id = ANTIGRAVITY_PRESET_ID

        is_custom_acp = engine_kind == "acp" and (
            preset_id == ACP_CUSTOM_PRESET_ID
            or (
                preset_id is not None
                and preset_id != ANTIGRAVITY_PRESET_ID
                and get_acp_registry_entry(preset_id) is not None
            )
        )
        if (not account_ref or not account_label) and not is_custom_acp:
            driver = registry.get(engine_kind)
            if driver is not None:
                with _cli_path_errors_as_422(_t):
                    probe = await driver.probe_auth(
                        cli_path=cli_path or cli_paths.get(engine_kind), state_dir=state_dir
                    )
                account_ref = account_ref or probe.account_ref
                account_label = account_label or probe.account_label
                plan_tier = plan_tier or probe.plan_tier

        if (body.display_name or "").strip():
            display_name = (body.display_name or "").strip()
        elif engine_kind == "acp":
            registry_entry = get_acp_registry_entry(preset_id)
            if registry_entry is not None:
                display_name = (
                    f"{registry_entry.display_name} ({account_label})" if account_label else registry_entry.display_name
                )
            elif cli_path:
                display_name = f"ACP ({Path(cli_path).name})"
            else:
                display_name = f"Antigravity ({account_label})" if account_label else "Antigravity"
        else:
            engine_label = _ENGINE_SUBSCRIPTION_LABELS.get(engine_kind, engine_kind)
            display_name = f"{engine_label} ({account_label})" if account_label else f"{engine_label} Subscription"
    else:
        api_key, requested_base_url = await _resolve_api_key_source(body, _t, session)
        if protocol == "anthropic":
            preset_id = body.preset_id or CUSTOM_SENTINEL_ID
            if preset_id != CUSTOM_SENTINEL_ID:
                preset = get_preset(preset_id)
                if preset is None:
                    raise HTTPException(status_code=422, detail=_t("agent_preset_unknown", preset_id=preset_id))
                base_url = _normalized_base_url(requested_base_url, _t) if requested_base_url else preset.messages_url
                display_name = (body.display_name or "").strip() or preset.display_name
                model = body.model or preset.default_model
            else:
                if not requested_base_url:
                    raise HTTPException(status_code=422, detail=_t("agent_base_url_required_custom"))
                base_url = _normalized_base_url(requested_base_url, _t)
                display_name = (body.display_name or "").strip() or "Anthropic Custom"
        else:
            if not requested_base_url:
                raise HTTPException(status_code=422, detail=_t("agent_base_url_required_custom"))
            base_url = _validated_http_base_url(requested_base_url, _t)
            display_name = (body.display_name or "").strip() or f"{protocol} Custom"

    bindings = _validated_tier_bindings(body.tier_bindings, _t)
    repo = AgentConnectionRepository(session)
    conn = await repo.create(
        display_name=display_name,
        auth_mode=auth_mode,
        billing_mode=billing_mode,
        protocol=protocol,
        engine_kind=engine_kind,
        engine_override=engine_override,
        preset_id=preset_id,
        base_url=base_url,
        api_key=api_key,
        account_ref=account_ref,
        account_label=account_label,
        plan_tier=plan_tier,
        cli_path=cli_path,
        cli_args=cli_args,
        state_dir=state_dir,
        model=model,
        haiku_model=body.haiku_model,
        sonnet_model=body.sonnet_model,
        opus_model=body.opus_model,
        subagent_model=body.subagent_model,
        multiplier=body.multiplier,
        tier_bindings={tier: ref for tier, ref in bindings.items() if ref is not None},
    )
    should_activate = body.activate is True or (body.activate is None and await repo.get_active() is None)
    if should_activate:
        await repo.set_active(conn.id)
        await clear_agent_session_defaults(session)
    await session.commit()
    await session.refresh(conn)
    return _conn_to_response(conn, await SystemSettingRepository(session).get_all())


@router.patch(
    "/connections/{conn_id}", response_model=ConnectionResponse, dependencies=[Depends(reject_embedded_agent)]
)
async def update_connection(
    registry: RegistryDep,
    conn_id: int,
    body: UpdateConnectionRequest,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> ConnectionResponse:
    repo = AgentConnectionRepository(session)
    existing = await repo.get(conn_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=_t("agent_connection_not_found"))

    fields = body.model_dump(exclude_unset=True)
    if "state_dir" in fields:
        fields["state_dir"] = _validated_state_dir(body.state_dir, _t)
    if "cli_args" in fields:
        fields["cli_args"] = _validated_cli_args(body.cli_args, _t)
    if "cli_path" in fields:
        target_engine = fields.get("engine_kind") or existing.engine_kind
        fields["cli_path"] = await _validated_connection_cli_path(
            body.cli_path,
            _t,
            cli_args=fields.get("cli_args", existing.cli_args),
            allow_bare_command=(target_engine == "acp"),
        )
        if existing.preset_id == ACP_CUSTOM_PRESET_ID and not fields["cli_path"]:
            raise HTTPException(status_code=422, detail=_t("acp_command_required"))
    for required in ("display_name", "multiplier", "billing_mode"):
        if fields.get(required) is None:
            fields.pop(required, None)
    if fields.get("api_key") is None:
        fields.pop("api_key", None)
    binding_changes = _validated_tier_bindings(fields.pop("tier_bindings", None), _t)
    if existing.auth_mode == "api_key" and "base_url" in fields and not (fields["base_url"] or "").strip():
        raise HTTPException(status_code=422, detail=_t("agent_base_url_required_custom"))
    if "base_url" in fields and fields["base_url"] is not None:
        if existing.protocol == "anthropic":
            fields["base_url"] = _normalized_base_url(fields["base_url"], _t)
        else:
            fields["base_url"] = _validated_http_base_url(str(fields["base_url"]), _t)
    if "engine_kind" in fields:
        fields["engine_kind"], fields["engine_override"] = _connection_engine(
            existing.auth_mode, existing.protocol, fields["engine_kind"], _t, registry
        )
    else:
        _validate_stored_engine(existing, _t, registry)
    if not fields and not binding_changes:
        raise HTTPException(status_code=400, detail=_t("agent_no_fields_to_update"))
    conn = await repo.update(conn_id, **fields)
    if conn is not None and binding_changes:
        conn = await repo.merge_tier_bindings(conn_id, binding_changes)
    if conn is None:
        raise HTTPException(status_code=404, detail=_t("agent_connection_not_found"))
    await session.commit()
    return _conn_to_response(conn, await SystemSettingRepository(session).get_all())


@router.put(
    "/connections/{conn_id}/tiers/{tier}/binding",
    response_model=ConnectionResponse,
    dependencies=[Depends(reject_embedded_agent)],
)
async def bind_tier(
    conn_id: int,
    tier: Tier,
    body: TierBindingRequest,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> ConnectionResponse:
    changes = _validated_tier_bindings({tier: body.entry_binding}, _t)
    if changes[tier] is None:
        raise HTTPException(status_code=422, detail=_t("agent_tier_binding_invalid"))
    conn = await AgentConnectionRepository(session).merge_tier_bindings(conn_id, changes)
    if conn is None:
        raise HTTPException(status_code=404, detail=_t("agent_connection_not_found"))
    await session.commit()
    return _conn_to_response(conn, await SystemSettingRepository(session).get_all())


@router.delete(
    "/connections/{conn_id}/tiers/{tier}/binding",
    response_model=ConnectionResponse,
    dependencies=[Depends(reject_embedded_agent)],
)
async def unbind_tier(
    conn_id: int,
    tier: Tier,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> ConnectionResponse:
    conn = await AgentConnectionRepository(session).merge_tier_bindings(conn_id, {tier: None})
    if conn is None:
        raise HTTPException(status_code=404, detail=_t("agent_connection_not_found"))
    await session.commit()
    return _conn_to_response(conn, await SystemSettingRepository(session).get_all())


@router.delete("/connections/{conn_id}", status_code=204, dependencies=[Depends(reject_embedded_agent)])
async def delete_connection(
    conn_id: int,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> None:
    repo = AgentConnectionRepository(session)
    try:
        deleted = await repo.delete(conn_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=_t("agent_cannot_delete_active")) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail=_t("agent_connection_not_found"))
    await session.commit()


class ActivateResponse(BaseModel):
    active_id: int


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
    "/connections/{conn_id}/activate", response_model=ActivateResponse, dependencies=[Depends(reject_embedded_agent)]
)
async def activate_connection(
    registry: RegistryDep,
    conn_id: int,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> ActivateResponse:
    repo = AgentConnectionRepository(session)
    conn = await repo.get(conn_id)
    if conn is None:
        raise HTTPException(status_code=404, detail=_t("agent_connection_not_found"))
    _validate_stored_engine(conn, _t, registry)
    prev_active = await repo.get_active()
    try:
        await repo.set_active(conn_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=_t("agent_connection_not_found")) from exc
    if prev_active is None or prev_active.id != conn_id:
        await clear_agent_session_defaults(session)
    await session.commit()
    return ActivateResponse(active_id=conn_id)


class StartOAuthLoginRequest(BaseModel):
    engine_kind: str = "claude_code"
    mode: Literal["browser", "remote_callback"] = "browser"
    cli_path: str | None = None
    cli_args: list[str] | None = None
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
        return await driver.probe_auth(cli_path=validated_cli_path or cli_paths.get(engine_kind), state_dir=state_dir)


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
        with _cli_path_errors_as_422(_t):
            return await driver.start_oauth_login(
                mode=body.mode,
                cli_path=validated_cli_path or cli_paths.get(body.engine_kind),
                state_dir=state_dir,
            )
    except EngineError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/oauth/login/{login_id}", response_model=OAuthLoginStart)
async def poll_oauth_login(
    registry: RegistryDep,
    login_id: str,
    engine_kind: str = Query("claude_code"),
) -> OAuthLoginStart:
    try:
        driver = registry.require(engine_kind)
        return await driver.poll_oauth_login(login_id)
    except EngineError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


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
        return await driver.complete_oauth_callback(
            login_id,
            callback_url=body.callback_url,
            code=body.code,
        )
    except EngineError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class ConnectionLimitsEntry(BaseModel):
    connection_id: int
    display_name: str
    engine_kind: str
    account_ref: str | None = None
    account_label: str | None = None
    plan_tier: str | None = None
    windows: list[AccountLimitWindow] = Field(default_factory=list)


class AccountLimitsResponse(BaseModel):
    accounts: list[ConnectionLimitsEntry]


async def _connection_account_limits(
    conn: AgentConnection, registry: DriverRegistry, cli_paths: dict[str, str]
) -> list[AccountLimitWindow]:
    if conn.auth_mode != "subscription" and not conn.account_ref:
        return []
    driver = registry.get(conn.engine_kind)
    if driver is None:
        return []
    return await driver.get_account_limits(
        account_ref=conn.account_ref,
        cli_path=conn.cli_path or cli_paths.get(conn.engine_kind),
        state_dir=conn.state_dir,
    )


@router.get("/limits", response_model=AccountLimitsResponse, dependencies=[Depends(reject_embedded_agent)])
async def get_all_account_limits(
    registry: RegistryDep,
    cli_paths: InstanceCliPaths,
    session: AsyncSession = Depends(get_async_session),
) -> AccountLimitsResponse:
    conns = await AgentConnectionRepository(session).list_for_user()
    accounts: list[ConnectionLimitsEntry] = []
    for conn in conns:
        if conn.auth_mode != "subscription" and conn.billing_mode != "subscription":
            continue
        try:
            windows = await _connection_account_limits(conn, registry, cli_paths)
        except Exception:
            logger.debug("获取账号额度窗口失败 connection_id=%s", conn.id, exc_info=True)
            windows = []
        accounts.append(
            ConnectionLimitsEntry(
                connection_id=conn.id,
                display_name=conn.display_name,
                engine_kind=conn.engine_kind,
                account_ref=conn.account_ref,
                account_label=conn.account_label,
                plan_tier=conn.plan_tier,
                windows=windows,
            )
        )
    return AccountLimitsResponse(accounts=accounts)


@router.get(
    "/connections/{conn_id}/limits", response_model=ConnectionLimitsEntry, dependencies=[Depends(reject_embedded_agent)]
)
async def get_connection_limits(
    registry: RegistryDep,
    cli_paths: InstanceCliPaths,
    conn_id: int,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> ConnectionLimitsEntry:
    conn = await AgentConnectionRepository(session).get(conn_id)
    if conn is None:
        raise HTTPException(status_code=404, detail=_t("agent_connection_not_found"))
    windows = await _connection_account_limits(conn, registry, cli_paths)
    return ConnectionLimitsEntry(
        connection_id=conn.id,
        display_name=conn.display_name,
        engine_kind=conn.engine_kind,
        account_ref=conn.account_ref,
        account_label=conn.account_label,
        plan_tier=conn.plan_tier,
        windows=windows,
    )


class AgentSessionDefaultsResponse(BaseModel):
    connection_id: int | None
    model: str | None
    reasoning_effort: ReasoningEffort | None
    permission_mode: PermissionMode
    engine_kind: str | None = None
    capabilities: EngineCapabilities | None = None
    reasoning_efforts_known: bool
    allowed_reasoning_efforts: list[ReasoningEffort]
    hide_reasoning_effort: bool
    reasoning_effort_reset: bool = False
    reasoning_effort_reset_from: ReasoningEffort | None = None


class UpdateAgentSessionDefaultsRequest(BaseModel):
    connection_id: int | None = None
    model: str | None = Field(default=None, max_length=128)
    reasoning_effort: str | None = Field(default=None, max_length=32)
    permission_mode: str | None = Field(default=None, max_length=32)


class AgentModelCapabilitiesResponse(BaseModel):
    connection_id: int | None
    model: str | None
    effective_model: str | None
    entry_display_name: str | None
    reasoning_efforts_known: bool
    allowed_reasoning_efforts: list[ReasoningEffort]
    hide_reasoning_effort: bool


@router.get("/session-defaults", response_model=AgentSessionDefaultsResponse)
async def get_agent_session_defaults(
    registry: RegistryDep,
    session: AsyncSession = Depends(get_async_session),
) -> AgentSessionDefaultsResponse:
    config, cap, conn = await resolve_agent_session_defaults(session)
    engine_kind = conn.engine_kind if conn is not None else "claude_code"
    driver = registry.get(engine_kind)
    capabilities = driver.capabilities if driver is not None else None
    return AgentSessionDefaultsResponse(
        connection_id=config.connection_id,
        model=config.model,
        reasoning_effort=config.reasoning_effort,
        permission_mode=capabilities.display_permission_mode(config.permission_mode)
        if capabilities
        else config.permission_mode,
        engine_kind=engine_kind,
        capabilities=capabilities,
        reasoning_efforts_known=cap.reasoning_efforts_known,
        allowed_reasoning_efforts=list(cap.allowed_reasoning_efforts),
        hide_reasoning_effort=cap.hide_reasoning_effort,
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
    current, _cap, _conn = await resolve_agent_session_defaults(session)
    try:
        resolved = await resolve_switch_target(
            session,
            current,
            connection_id_provided="connection_id" in body.model_fields_set,
            connection_id=body.connection_id,
            model_provided="model" in body.model_fields_set,
            model=body.model,
            reasoning_effort_provided="reasoning_effort" in body.model_fields_set,
            reasoning_effort=body.reasoning_effort,
            permission_mode_provided="permission_mode" in body.model_fields_set,
            permission_mode=body.permission_mode,
        )
    except MissingAgentConnectionError as exc:
        raise HTTPException(status_code=404, detail=_t("agent_connection_not_found")) from exc
    except InvalidAgentConnectionSelectionError as exc:
        raise BadRequestError("request_invalid") from exc
    except InvalidPermissionModeError as exc:
        raise UnprocessableError("agent_permission_mode_invalid", value=exc.value) from exc
    except InvalidAgentReasoningEffortError as exc:
        raise UnprocessableError("reasoning_effort_invalid", value=exc.value) from exc
    except UnsupportedAgentReasoningEffortError as exc:
        raise_unsupported_agent_effort(exc)

    await save_agent_session_defaults(session, resolved.config)
    await session.commit()
    engine_kind = resolved.connection.engine_kind if resolved.connection is not None else "claude_code"
    driver = registry.get(engine_kind)
    capabilities = driver.capabilities if driver is not None else None
    return AgentSessionDefaultsResponse(
        connection_id=resolved.config.connection_id,
        model=resolved.config.model,
        reasoning_effort=resolved.config.reasoning_effort,
        permission_mode=capabilities.display_permission_mode(resolved.config.permission_mode)
        if capabilities
        else resolved.config.permission_mode,
        engine_kind=engine_kind,
        capabilities=capabilities,
        reasoning_efforts_known=resolved.capability.reasoning_efforts_known,
        allowed_reasoning_efforts=list(resolved.capability.allowed_reasoning_efforts),
        hide_reasoning_effort=resolved.capability.hide_reasoning_effort,
        reasoning_effort_reset=resolved.reasoning_effort_reset,
        reasoning_effort_reset_from=resolved.reasoning_effort_reset_from,
    )


@router.get("/model-capabilities", response_model=AgentModelCapabilitiesResponse)
async def get_agent_model_capabilities(
    _t: Translator,
    connection_id: int | None = None,
    model: str | None = None,
    session: AsyncSession = Depends(get_async_session),
) -> AgentModelCapabilitiesResponse:
    conn = None
    if connection_id is not None:
        conn = await AgentConnectionRepository(session).get(connection_id)
        if conn is None:
            raise HTTPException(status_code=404, detail=_t("agent_connection_not_found"))
    settings = await SystemSettingRepository(session).get_all()
    cap = evaluate_agent_model_capability(conn, model, settings)
    return AgentModelCapabilitiesResponse(
        connection_id=connection_id,
        model=(model or "").strip() or None,
        effective_model=cap.effective_model,
        entry_display_name=cap.entry_display_name,
        reasoning_efforts_known=cap.reasoning_efforts_known,
        allowed_reasoning_efforts=list(cap.allowed_reasoning_efforts),
        hide_reasoning_effort=cap.hide_reasoning_effort,
    )


class ProbeResultModel(BaseModel):
    success: bool
    status_code: int | None
    latency_ms: int | None
    error: str | None


class SuggestionModel(BaseModel):
    kind: Literal["check_api_key", "run_discovery", "see_docs"]
    suggested_value: str | None = None


class TestConnectionResponseModel(BaseModel):
    overall: Literal["ok", "fail"]
    messages_probe: ProbeResultModel | None
    diagnosis: str | None
    suggestion: SuggestionModel | None
    messages_url: str


class TestConnectionRequest(BaseModel):
    protocol: WireProtocol | None = None
    preset_id: str | None = None
    base_url: str | None = None
    api_key: str
    model: str | None = None


def _serialize_probe(p: ProbeResultDC | None) -> ProbeResultModel | None:
    if p is None:
        return None
    return ProbeResultModel(success=p.success, status_code=p.status_code, latency_ms=p.latency_ms, error=p.error)


def _serialize_test_response(r: TestConnectionResponseDC) -> TestConnectionResponseModel:
    return TestConnectionResponseModel(
        overall=r.overall,
        messages_probe=_serialize_probe(r.messages_probe),
        diagnosis=r.diagnosis.value if isinstance(r.diagnosis, DiagnosisCode) else None,
        suggestion=SuggestionModel(kind=r.suggestion.kind, suggested_value=r.suggestion.suggested_value)
        if r.suggestion
        else None,
        messages_url=r.messages_url,
    )


async def _run_and_serialize(
    *,
    preset_id: str | None,
    base_url: str | None,
    api_key: str,
    model: str | None,
    _t: Translator,
) -> TestConnectionResponseModel:
    try:
        result = await run_test(preset_id=preset_id, base_url=base_url, api_key=api_key, model=model)
    except InvalidAnthropicBaseUrlError as exc:
        raise HTTPException(status_code=422, detail=_t("agent_base_url_invalid")) from exc
    except ValueError as exc:
        raise UnprocessableError("agent_test_validation_error").with_diagnostic(str(exc)) from exc
    return _serialize_test_response(result)


async def _probe_non_anthropic_connection(
    *,
    protocol: str,
    base_url: str | None,
    api_key: str,
    model: str | None,
    _t: Translator,
) -> TestConnectionResponseModel:
    if not base_url:
        raise HTTPException(status_code=422, detail=_t("agent_base_url_required_custom"))
    validated = _validated_http_base_url(base_url, _t)
    headers: dict[str, str] = {"content-type": "application/json"}
    if protocol == "gemini":
        probe_url = f"{_gemini_versioned_root(validated)}/models"
        headers["x-goog-api-key"] = api_key
        method = "GET"
        payload: dict[str, object] | None = None
    elif protocol == "openai_responses":
        probe_url = f"{validated}/responses" if not validated.endswith("/responses") else validated
        headers["Authorization"] = f"Bearer {api_key}"
        method = "POST"
        payload = {"model": (model or "gpt-5.4").strip(), "input": "ping", "max_output_tokens": 16}
    else:
        probe_url = f"{validated}/chat/completions" if not validated.endswith("/chat/completions") else validated
        headers["Authorization"] = f"Bearer {api_key}"
        method = "POST"
        payload = {
            "model": (model or "gpt-4o-mini").strip(),
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 1,
        }

    started = time.perf_counter()
    try:
        async with artifact_http_client(timeout=20.0) as client:
            if method == "GET":
                resp = await client.get(probe_url, headers=headers)
            else:
                resp = await client.post(probe_url, headers=headers, json=payload)
        elapsed = int((time.perf_counter() - started) * 1000)
        ok = 200 <= resp.status_code < 300
        diagnosis: str | None = None
        if not ok:
            if resp.status_code in (401, 403):
                diagnosis = DiagnosisCode.AUTH_FAILED.value
            elif resp.status_code == 404:
                diagnosis = DiagnosisCode.MODEL_NOT_FOUND.value
            elif resp.status_code == 429:
                diagnosis = DiagnosisCode.RATE_LIMITED.value
            else:
                diagnosis = DiagnosisCode.UNKNOWN.value
        return TestConnectionResponseModel(
            overall="ok" if ok else "fail",
            messages_probe=ProbeResultModel(
                success=ok,
                status_code=resp.status_code,
                latency_ms=elapsed,
                error=None if ok else f"HTTP {resp.status_code}",
            ),
            diagnosis=diagnosis,
            suggestion=SuggestionModel(kind="check_api_key") if diagnosis == DiagnosisCode.AUTH_FAILED.value else None,
            messages_url=probe_url,
        )
    except ArtifactDestinationRejectedError as exc:
        raise HTTPException(status_code=422, detail=_t("agent_base_url_invalid")) from exc
    except httpx2.TimeoutException:
        elapsed = int((time.perf_counter() - started) * 1000)
        return TestConnectionResponseModel(
            overall="fail",
            messages_probe=ProbeResultModel(success=False, status_code=None, latency_ms=elapsed, error="timeout"),
            diagnosis=DiagnosisCode.TIMEOUT.value,
            suggestion=None,
            messages_url=probe_url,
        )
    except httpx2.HTTPError as exc:
        elapsed = int((time.perf_counter() - started) * 1000)
        return TestConnectionResponseModel(
            overall="fail",
            messages_probe=ProbeResultModel(
                success=False, status_code=None, latency_ms=elapsed, error=redact_diagnostic_text(exc)[:200]
            ),
            diagnosis=DiagnosisCode.NETWORK.value,
            suggestion=None,
            messages_url=probe_url,
        )


@router.post(
    "/test-connection", response_model=TestConnectionResponseModel, dependencies=[Depends(reject_embedded_agent)]
)
async def run_draft_connection_test(
    body: TestConnectionRequest,
    _t: Translator,
) -> TestConnectionResponseModel:
    if body.protocol is not None and body.protocol != "anthropic":
        return await _probe_non_anthropic_connection(
            protocol=body.protocol,
            base_url=body.base_url,
            api_key=body.api_key,
            model=body.model,
            _t=_t,
        )
    return await _run_and_serialize(
        preset_id=body.preset_id,
        base_url=body.base_url,
        api_key=body.api_key,
        model=body.model,
        _t=_t,
    )


@router.post(
    "/connections/{conn_id}/test",
    response_model=TestConnectionResponseModel,
    dependencies=[Depends(reject_embedded_agent)],
)
async def run_connection_test(
    registry: RegistryDep,
    cli_paths: InstanceCliPaths,
    conn_id: int,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> TestConnectionResponseModel:
    conn = await AgentConnectionRepository(session).get(conn_id)
    if conn is None:
        raise HTTPException(status_code=404, detail=_t("agent_connection_not_found"))
    if conn.auth_mode == "subscription":
        driver = registry.get(conn.engine_kind)
        if driver is None:
            return TestConnectionResponseModel(
                overall="fail",
                messages_probe=ProbeResultModel(
                    success=False,
                    status_code=None,
                    latency_ms=None,
                    error=f"engine {conn.engine_kind!r} unavailable",
                ),
                diagnosis="cli_missing",
                suggestion=None,
                messages_url="",
            )
        effective_cli_path = conn.cli_path or cli_paths.get(conn.engine_kind)
        with _cli_path_errors_as_422(_t):
            if isinstance(driver, AcpEngineDriver) and conn.cli_args is not None:
                probe = await driver.probe_auth(
                    cli_path=effective_cli_path,
                    state_dir=conn.state_dir,
                    cli_args=conn.cli_args,
                )
            else:
                probe = await driver.probe_auth(cli_path=effective_cli_path, state_dir=conn.state_dir)
        ok = probe.cli_installed and probe.logged_in
        return TestConnectionResponseModel(
            overall="ok" if ok else "fail",
            messages_probe=ProbeResultModel(
                success=ok,
                status_code=200 if ok else None,
                latency_ms=None,
                error=None if ok else "CLI not logged in",
            ),
            diagnosis=None if ok else "oauth_not_logged_in",
            suggestion=None,
            messages_url=probe.cli_path or "",
        )
    if conn.protocol and conn.protocol != "anthropic":
        return await _probe_non_anthropic_connection(
            protocol=conn.protocol,
            base_url=conn.base_url,
            api_key=conn.api_key or "",
            model=conn.model,
            _t=_t,
        )
    return await _run_and_serialize(
        preset_id=conn.preset_id,
        base_url=conn.base_url,
        api_key=conn.api_key or "",
        model=conn.model,
        _t=_t,
    )
