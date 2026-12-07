"""Multi-engine Agent Connection, Protocol, OAuth, Limits, and Session Defaults API.

Route prefix: /api/v1/agent
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Annotated, Literal, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from arcreel_catalog_core import ReasoningEffort
from lib.agent.agent_provider_catalog import CUSTOM_SENTINEL_ID, get_preset, list_presets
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
from lib.infra.api_errors import BadRequestError, UnprocessableError
from server.agent_runtime.cli_manager import get_explicit_cli_paths_from_settings
from server.agent_runtime.driver import (
    AccountLimitWindow,
    DriverRegistry,
    EngineAuthProbe,
    EngineCapabilities,
    EngineError,
    OAuthLoginStart,
)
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
        icon_key=preset.icon_key if preset else ("claude" if conn.engine_kind == "claude_code" else None),
        base_url=conn.base_url,
        api_key_masked=mask_secret(conn.api_key) if conn.api_key else None,
        account_ref=conn.account_ref,
        account_label=conn.account_label,
        plan_tier=conn.plan_tier,
        cli_path=conn.cli_path,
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
    if auth_mode == "subscription":
        if not account_ref or not account_label:
            driver = registry.get(engine_kind)
            if driver is not None:
                probe = await driver.probe_auth(
                    cli_path=body.cli_path or cli_paths.get(engine_kind), state_dir=state_dir
                )
                account_ref = account_ref or probe.account_ref
                account_label = account_label or probe.account_label
                plan_tier = plan_tier or probe.plan_tier

        display_name = (body.display_name or "").strip() or (
            f"Claude ({account_label})" if account_label else "Claude Subscription"
        )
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
            base_url = requested_base_url.strip()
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
        cli_path=body.cli_path,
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
            fields["base_url"] = str(fields["base_url"]).strip()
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
    driver = registry.get(engine_kind)
    if driver is None:
        return EngineAuthProbe(engine_kind=engine_kind, cli_installed=False)
    return await driver.probe_auth(cli_path=cli_path or cli_paths.get(engine_kind), state_dir=state_dir)


@router.post("/oauth/login", response_model=OAuthLoginStart, dependencies=[Depends(reject_embedded_agent)])
async def start_oauth_login(
    registry: RegistryDep, cli_paths: InstanceCliPaths, body: StartOAuthLoginRequest, _t: Translator
) -> OAuthLoginStart:
    state_dir = _validated_state_dir(body.state_dir, _t)
    try:
        driver = registry.require(body.engine_kind)
        return await driver.start_oauth_login(
            mode=body.mode,
            cli_path=body.cli_path or cli_paths.get(body.engine_kind),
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
    return AgentSessionDefaultsResponse(
        connection_id=config.connection_id,
        model=config.model,
        reasoning_effort=config.reasoning_effort,
        permission_mode=config.permission_mode,
        engine_kind=engine_kind,
        capabilities=driver.capabilities if driver is not None else None,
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
    return AgentSessionDefaultsResponse(
        connection_id=resolved.config.connection_id,
        model=resolved.config.model,
        reasoning_effort=resolved.config.reasoning_effort,
        permission_mode=resolved.config.permission_mode,
        engine_kind=engine_kind,
        capabilities=driver.capabilities if driver is not None else None,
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


@router.post(
    "/test-connection", response_model=TestConnectionResponseModel, dependencies=[Depends(reject_embedded_agent)]
)
async def run_draft_connection_test(
    body: TestConnectionRequest,
    _t: Translator,
) -> TestConnectionResponseModel:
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
        probe = await driver.probe_auth(
            cli_path=conn.cli_path or cli_paths.get(conn.engine_kind), state_dir=conn.state_dir
        )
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
    return await _run_and_serialize(
        preset_id=conn.preset_id,
        base_url=conn.base_url,
        api_key=conn.api_key or "",
        model=conn.model,
        _t=_t,
    )
