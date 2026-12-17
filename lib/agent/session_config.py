"""ArcReel Agent unified model catalog, typed source resolution, capability evaluation, and defaults."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from typing import Literal, cast

from sqlalchemy.ext.asyncio import AsyncSession

from arcreel_catalog_core import REASONING_EFFORTS, ReasoningEffort, TextFacts
from lib.agent.permissions import (
    DEFAULT_PERMISSION_MODE,
    PermissionMode,
    normalize_permission_mode,
)
from lib.agent.pricing import AgentPricing, UpstreamApiBinding
from lib.agent.protocols import (
    AgentCredentialType,
    AgentSourceKind,
    BillingMode,
    EngineKind,
    WireProtocol,
    available_engines_for_protocol,
    normalize_wire_protocol,
    state_namespace_for_credential,
)
from lib.billing.multipliers import get_provider_multiplier
from lib.catalog import query as catalog
from lib.catalog.builtin_models import disabled_builtin_models
from lib.config.registry import (
    PROVIDER_REGISTRY,
    VENDOR_REGISTRY,
    effective_builtin_agent_protocols,
    endpoint_to_wire_protocol,
    resolve_builtin_protocol_base_url,
)
from lib.config.repository import SystemSettingRepository
from lib.config.url_utils import normalize_anthropic_base_url
from lib.custom_provider import is_custom_provider, make_provider_id, parse_provider_id
from lib.custom_provider.default_models import model_lifecycle
from lib.custom_provider.endpoint_resolution import resolve_endpoint_spec
from lib.db.base import DEFAULT_USER_ID
from lib.db.models.agent_connection import AgentConnection
from lib.db.models.credential import ProviderCredential
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from lib.db.repositories.agent_connection_repo import AgentConnectionRepository
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.i18n import DEFAULT_LOCALE, translate_or

DEFAULT_SOURCE_KIND_SETTING_KEY = "agent_default_source_kind"
DEFAULT_CONNECTION_SETTING_KEY = "agent_default_connection_id"
DEFAULT_PROVIDER_SETTING_KEY = "agent_default_provider_id"
DEFAULT_MODEL_SETTING_KEY = "agent_default_model"
DEFAULT_WIRE_PROTOCOL_SETTING_KEY = "agent_default_wire_protocol"
DEFAULT_ENGINE_KIND_SETTING_KEY = "agent_default_engine_kind"
DEFAULT_REASONING_EFFORT_SETTING_KEY = "agent_default_reasoning_effort"
DEFAULT_PERMISSION_MODE_SETTING_KEY = "agent_default_permission_mode"

AgentEffortArg = Literal["low", "medium", "high", "xhigh", "max"]


class MissingAgentConnectionError(RuntimeError):
    """Session references a direct connection, builtin credential, or custom provider that was deleted."""

    def __init__(
        self,
        connection_id: int | str | None = None,
        *,
        provider_id: str | None = None,
        credential_type: str | None = None,
        credential_id: int | None = None,
    ) -> None:
        self.connection_id = connection_id
        self.provider_id = provider_id
        self.credential_type = credential_type
        self.credential_id = credential_id
        if provider_id is not None:
            detail = f"agent provider source {provider_id} ({credential_type}:{credential_id}) not found"
        else:
            detail = f"agent connection {connection_id} not found"
        super().__init__(detail)


class InvalidAgentConnectionSelectionError(ValueError):
    """Requested agent source or model selection is invalid or unsupported."""


class CrossEngineSwitchUnsupportedError(ValueError):
    """In-session switching across different engine kinds is not supported."""

    def __init__(self, *, current_engine: str, target_engine: str) -> None:
        self.current_engine = current_engine
        self.target_engine = target_engine
        super().__init__(
            f"cannot switch an active session from engine {current_engine!r} to {target_engine!r}; "
            "start a new session for another engine"
        )


class InvalidAgentReasoningEffortError(ValueError):
    """Reasoning effort value is not one of the canonical levels."""

    def __init__(self, value: str) -> None:
        self.value = value
        super().__init__(f"invalid reasoning effort: {value!r}")


class UnsupportedAgentReasoningEffortError(ValueError):
    """Known model does not support the requested explicit reasoning effort."""

    def __init__(self, *, effort: str, model: str, allowed: tuple[ReasoningEffort, ...]) -> None:
        self.effort = effort
        self.model = model
        self.allowed = allowed
        super().__init__(f"model {model!r} does not support reasoning effort {effort!r}")


@dataclass(frozen=True, slots=True)
class AgentEngineRouteOption:
    """One supported ``(engine_kind, wire_protocol)`` option for an API provider model."""

    engine_kind: EngineKind
    wire_protocol: WireProtocol


@dataclass(frozen=True, slots=True)
class AgentModelOption:
    """One selectable text model exposed under a unified API provider channel."""

    model_id: str
    display_name: str
    default_wire_protocol: WireProtocol
    default_engine_kind: EngineKind
    engine_options: tuple[AgentEngineRouteOption, ...]
    all_routes: tuple[AgentEngineRouteOption, ...]
    entry_binding: str | None = None


@dataclass(frozen=True, slots=True)
class AgentProviderGroup:
    """One configured unified API provider channel and its Agent-eligible text models."""

    vendor_id: str
    vendor_name: str
    provider_id: str
    provider_name: str
    plan_label: str | None
    credential_type: AgentCredentialType
    credential_id: int
    credential_label: str | None
    billing_mode: BillingMode
    models: tuple[AgentModelOption, ...]


@dataclass(frozen=True, slots=True)
class AgentDirectConnectionOption:
    """One configured ``oauth`` or ``local_acp`` direct connection."""

    id: int
    display_name: str
    auth_mode: str
    engine_kind: str
    billing_mode: BillingMode
    preset_id: str | None
    account_label: str | None
    plan_tier: str | None
    model: str | None
    cli_path: str | None
    is_active: bool
    models: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class AgentModelOptions:
    """All selectable Agent targets across direct connections and unified API providers."""

    direct_connections: tuple[AgentDirectConnectionOption, ...]
    provider_groups: tuple[AgentProviderGroup, ...]


@dataclass(frozen=True)
class AgentModelCapability:
    """Reasoning effort capability evaluation for an agent's main model."""

    effective_model: str | None
    entry_display_name: str | None
    reasoning_efforts_known: bool
    allowed_reasoning_efforts: tuple[ReasoningEffort, ...]

    @property
    def hide_reasoning_effort(self) -> bool:
        return self.reasoning_efforts_known and len(self.allowed_reasoning_efforts) == 0


@dataclass(frozen=True)
class AgentSessionConfig:
    """Typed runtime source & configuration tuple for an agent session."""

    source_kind: AgentSourceKind = "direct"
    connection_id: int | None = None
    provider_id: str | None = None
    credential_type: AgentCredentialType | None = None
    credential_id: int | None = None
    wire_protocol: WireProtocol | None = None
    engine_kind: str | None = None
    state_namespace: str | None = None
    model: str | None = None
    reasoning_effort: ReasoningEffort | None = None
    permission_mode: PermissionMode = DEFAULT_PERMISSION_MODE

    @property
    def is_uninitialized(self) -> bool:
        return (
            self.connection_id is None
            and self.provider_id is None
            and self.model is None
            and self.reasoning_effort is None
        )


@dataclass(frozen=True)
class ResolvedRuntimeSource:
    """Resolved executable source (either unified API provider binding or direct connection)."""

    source_kind: AgentSourceKind
    engine_kind: str
    model: str | None
    billing_mode: BillingMode
    pricing: AgentPricing
    connection: AgentConnection | None = None
    api_binding: UpstreamApiBinding | None = None


@dataclass(frozen=True)
class ResolvedAgentSwitch:
    """Validated target configuration for a session switch or new session."""

    config: AgentSessionConfig
    capability: AgentModelCapability
    connection: AgentConnection | None
    api_binding: UpstreamApiBinding | None = None
    pricing: AgentPricing = field(default_factory=AgentPricing)
    reasoning_effort_reset: bool = False
    reasoning_effort_reset_from: ReasoningEffort | None = None


def normalize_agent_reasoning_effort(raw: str | None) -> ReasoningEffort | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if cleaned not in REASONING_EFFORTS:
        raise InvalidAgentReasoningEffortError(cleaned)
    return cast(ReasoningEffort, cleaned)


def claude_reasoning_cli_args(
    effort: ReasoningEffort | None,
) -> tuple[dict[str, str] | None, AgentEffortArg | None]:
    """Map canonical reasoning effort to Claude CLI ``(thinking, effort)`` parameters."""
    if effort is None:
        return None, None
    if effort == "off":
        return {"type": "disabled"}, None
    return None, cast(AgentEffortArg, effort)


def _normalize_billing(raw: str | None, *, default: BillingMode = "metered") -> BillingMode:
    if raw in ("metered", "subscription"):
        return cast(BillingMode, raw)
    return default


def _ordered_protocols(routes: tuple[str, ...], default_proto: str | None) -> list[WireProtocol]:
    ordered: list[WireProtocol] = []
    if default_proto and default_proto in routes:
        ordered.append(normalize_wire_protocol(default_proto))
    for proto in routes:
        normalized = normalize_wire_protocol(proto)
        if normalized not in ordered:
            ordered.append(normalized)
    return ordered


def _build_route_options(
    protocols: Sequence[WireProtocol],
    *,
    enabled_drivers: Collection[str] | None,
) -> tuple[tuple[AgentEngineRouteOption, ...], tuple[AgentEngineRouteOption, ...]]:
    all_routes: list[AgentEngineRouteOption] = []
    by_engine: dict[EngineKind, AgentEngineRouteOption] = {}
    for proto in protocols:
        for engine in available_engines_for_protocol(proto, enabled_drivers):
            opt = AgentEngineRouteOption(engine_kind=engine, wire_protocol=proto)
            if opt not in all_routes:
                all_routes.append(opt)
            if engine not in by_engine:
                by_engine[engine] = opt
    return tuple(by_engine.values()), tuple(all_routes)


def _normalize_custom_protocol_base_url(base_url: str, protocol: WireProtocol) -> str:
    cleaned = base_url.strip().rstrip("/")
    if protocol == "anthropic":
        return normalize_anthropic_base_url(cleaned)
    return cleaned


def _builtin_credential_api_key(cred: ProviderCredential) -> str:
    return (cred.api_key or "").strip()


async def _builtin_model_options_for_channel(
    provider_id: str,
    cred: ProviderCredential,
    disabled_models: frozenset[str],
    *,
    enabled_drivers: Collection[str] | None,
    locale: str,
) -> AgentProviderGroup | None:
    meta = PROVIDER_REGISTRY.get(provider_id)
    if meta is None or not meta.agent_protocols:
        return None
    if "api_key" not in meta.secret_keys:
        return None
    if not _builtin_credential_api_key(cred):
        return None

    models: list[AgentModelOption] = []
    for view in catalog.provider_models(provider_id):
        if view.model.media_type != "text":
            continue
        if view.model_id in disabled_models or view.lifecycle.discontinued:
            continue
        raw_routes, raw_default = effective_builtin_agent_protocols(
            provider_id,
            media_type="text",
            model_protocols=view.model.agent_protocols,
            model_default=view.model.default_agent_protocol,
        )
        if not raw_routes:
            continue
        valid_protocols: list[WireProtocol] = [
            proto
            for proto in _ordered_protocols(raw_routes, raw_default)
            if resolve_builtin_protocol_base_url(provider_id, proto, cred.base_url)
        ]
        if not valid_protocols:
            continue
        engine_options, all_routes = _build_route_options(valid_protocols, enabled_drivers=enabled_drivers)
        if not engine_options:
            continue
        default_route = engine_options[0]
        entry = catalog.provider_model_entry(provider_id, view.model_id, "text")
        models.append(
            AgentModelOption(
                model_id=view.model_id,
                display_name=view.model.display_name,
                default_wire_protocol=default_route.wire_protocol,
                default_engine_kind=default_route.engine_kind,
                engine_options=engine_options,
                all_routes=all_routes,
                entry_binding=entry.key.ref if entry is not None else None,
            )
        )

    if not models:
        return None

    vendor_meta = VENDOR_REGISTRY.get(meta.vendor_id)
    vendor_name = (
        translate_or(f"provider_vendor_{meta.vendor_id}", vendor_meta.display_name, locale)
        if vendor_meta is not None
        else meta.display_name
    )
    provider_name = translate_or(f"provider_name_{provider_id}", meta.display_name, locale)
    plan_label = translate_or(meta.plan_label_key, meta.plan_label_key, locale) if meta.plan_label_key else None
    return AgentProviderGroup(
        vendor_id=meta.vendor_id,
        vendor_name=vendor_name,
        provider_id=provider_id,
        provider_name=provider_name,
        plan_label=plan_label,
        credential_type="builtin",
        credential_id=cred.id,
        credential_label=cred.name,
        billing_mode=_normalize_billing(cred.billing_mode, default=meta.default_billing_mode),
        models=tuple(models),
    )


async def _custom_model_options_for_provider(
    session: AsyncSession,
    provider: CustomProvider,
    provider_models: list[CustomProviderModel],
    *,
    enabled_drivers: Collection[str] | None,
) -> AgentProviderGroup | None:
    if not (provider.base_url or "").strip():
        return None
    endpoint_repo = CustomEndpointRepository(session)
    models: list[AgentModelOption] = []
    for row in provider_models:
        if not row.is_enabled:
            continue
        try:
            spec = await resolve_endpoint_spec(row.endpoint, endpoint_repo.get)
        except ValueError:
            continue
        if spec.media_type != "text":
            continue
        if model_lifecycle(row, "text").discontinued:
            continue
        proto_raw = endpoint_to_wire_protocol(row.endpoint)
        if proto_raw is None:
            continue
        proto = normalize_wire_protocol(proto_raw)
        engine_options, all_routes = _build_route_options([proto], enabled_drivers=enabled_drivers)
        if not engine_options:
            continue
        default_route = engine_options[0]
        models.append(
            AgentModelOption(
                model_id=row.model_id,
                display_name=row.display_name or row.model_id,
                default_wire_protocol=default_route.wire_protocol,
                default_engine_kind=default_route.engine_kind,
                engine_options=engine_options,
                all_routes=all_routes,
                entry_binding=row.entry_binding,
            )
        )

    if not models:
        return None

    pid = make_provider_id(provider.id)
    return AgentProviderGroup(
        vendor_id=pid,
        vendor_name=provider.display_name,
        provider_id=pid,
        provider_name=provider.display_name,
        plan_label=None,
        credential_type="custom",
        credential_id=provider.id,
        credential_label=None,
        billing_mode=_normalize_billing(provider.billing_mode, default="metered"),
        models=tuple(models),
    )


async def list_agent_model_options(
    session: AsyncSession,
    *,
    enabled_drivers: Collection[str] | None = None,
    locale: str = DEFAULT_LOCALE,
    user_id: str = DEFAULT_USER_ID,
) -> AgentModelOptions:
    """Enumerate all direct connections and unified API provider text models eligible for Agent sessions."""
    conns = await AgentConnectionRepository(session).list_for_user(user_id=user_id)
    direct = tuple(
        AgentDirectConnectionOption(
            id=conn.id,
            display_name=conn.display_name,
            auth_mode=conn.auth_mode,
            engine_kind=conn.engine_kind,
            billing_mode=_normalize_billing(conn.billing_mode, default="subscription"),
            preset_id=conn.preset_id,
            account_label=conn.account_label,
            plan_tier=conn.plan_tier,
            model=conn.model,
            models=tuple(conn.models) if conn.models else None,
            cli_path=conn.cli_path,
            is_active=bool(conn.is_active),
        )
        for conn in conns
        if enabled_drivers is None or conn.engine_kind in enabled_drivers
    )

    active_creds = await CredentialRepository(session).get_active_credentials_bulk()
    disabled_map = await disabled_builtin_models(session)
    groups: list[AgentProviderGroup] = []
    for provider_id in PROVIDER_REGISTRY:
        cred = active_creds.get(provider_id)
        if cred is None:
            continue
        group = await _builtin_model_options_for_channel(
            provider_id,
            cred,
            disabled_map.get(provider_id, frozenset()),
            enabled_drivers=enabled_drivers,
            locale=locale,
        )
        if group is not None:
            groups.append(group)

    for provider, provider_models in await CustomProviderRepository(session).list_providers_with_models():
        group = await _custom_model_options_for_provider(
            session,
            provider,
            provider_models,
            enabled_drivers=enabled_drivers,
        )
        if group is not None:
            groups.append(group)

    return AgentModelOptions(direct_connections=direct, provider_groups=tuple(groups))


async def has_any_agent_source(
    session: AsyncSession,
    *,
    enabled_drivers: Collection[str] | None = None,
    user_id: str = DEFAULT_USER_ID,
) -> bool:
    """Return True when at least one direct connection or unified API text model can drive Agent."""
    options = await list_agent_model_options(session, enabled_drivers=enabled_drivers, user_id=user_id)
    return bool(options.direct_connections or options.provider_groups)


def evaluate_agent_model_capability(
    *,
    provider_id: str | None = None,
    model: str | None = None,
    entry_binding: str | None = None,
) -> AgentModelCapability:
    effective = (model or "").strip() or None
    if not effective:
        return AgentModelCapability(
            effective_model=None,
            entry_display_name=None,
            reasoning_efforts_known=False,
            allowed_reasoning_efforts=REASONING_EFFORTS,
        )

    entry = None
    if provider_id and provider_id in PROVIDER_REGISTRY:
        entry = catalog.provider_model_entry(provider_id, effective, "text")
    if entry is None:
        entry = catalog.find_entry(
            effective,
            media_type="text",
            binding=catalog.binding_key(entry_binding, "text") if entry_binding else None,
        )

    if entry is None or not isinstance(entry.facts, TextFacts) or entry.facts.reasoning_efforts is None:
        return AgentModelCapability(
            effective_model=effective,
            entry_display_name=entry.display_name if entry is not None else None,
            reasoning_efforts_known=False,
            allowed_reasoning_efforts=REASONING_EFFORTS,
        )
    allowed = cast(
        tuple[ReasoningEffort, ...],
        tuple(level for level in entry.facts.reasoning_efforts if level in REASONING_EFFORTS),
    )
    return AgentModelCapability(
        effective_model=effective,
        entry_display_name=entry.display_name,
        reasoning_efforts_known=True,
        allowed_reasoning_efforts=allowed,
    )


async def _resolve_builtin_binding_from_credential(
    session: AsyncSession,
    *,
    provider_id: str,
    cred: ProviderCredential,
    model: str | None,
    wire_protocol: WireProtocol,
    state_namespace: str | None = None,
) -> tuple[UpstreamApiBinding, AgentPricing]:
    meta = PROVIDER_REGISTRY.get(provider_id)
    if meta is None or not meta.agent_protocols or "api_key" not in meta.secret_keys:
        raise InvalidAgentConnectionSelectionError(f"provider {provider_id!r} does not support Agent API sessions")
    api_key = _builtin_credential_api_key(cred)
    if not api_key:
        raise InvalidAgentConnectionSelectionError(f"provider {provider_id!r} credential {cred.id} has no api_key")
    base_url = resolve_builtin_protocol_base_url(provider_id, wire_protocol, cred.base_url)
    if not base_url:
        raise InvalidAgentConnectionSelectionError(
            f"provider {provider_id!r} does not support protocol {wire_protocol!r} with configured base_url"
        )
    billing_mode = _normalize_billing(cred.billing_mode, default=meta.default_billing_mode)
    multiplier = await get_provider_multiplier(session, provider_id)
    entry = catalog.provider_model_entry(provider_id, model, "text") if model else None
    target = catalog.provider_model_price(provider_id, model, "text") if model else None
    binding = UpstreamApiBinding(
        provider_id=provider_id,
        credential_type="builtin",
        credential_id=cred.id,
        wire_protocol=wire_protocol,
        base_url=base_url,
        api_key=api_key,
        billing_mode=billing_mode,
        state_namespace=state_namespace or state_namespace_for_credential("builtin", cred.id),
    )
    pricing = AgentPricing(
        provider_id=provider_id,
        source_kind="builtin",
        model=model,
        multiplier=multiplier,
        model_multiplier=target.multiplier if target is not None else 1.0,
        entry_binding=entry.key.ref if entry is not None else None,
        billing_mode=billing_mode,
    )
    return binding, pricing


async def _resolve_custom_binding_from_provider(
    session: AsyncSession,
    *,
    provider: CustomProvider,
    model_row: CustomProviderModel | None,
    wire_protocol: WireProtocol,
    state_namespace: str | None = None,
) -> tuple[UpstreamApiBinding, AgentPricing]:
    pid = make_provider_id(provider.id)
    base_url = _normalize_custom_protocol_base_url(provider.base_url or "", wire_protocol)
    if not base_url:
        raise InvalidAgentConnectionSelectionError(f"custom provider {pid!r} has no base_url")
    billing_mode = _normalize_billing(provider.billing_mode, default="metered")
    provider_multiplier = await get_provider_multiplier(session, pid)
    model_multiplier = float(model_row.multiplier) if model_row is not None else 1.0
    entry_binding = model_row.entry_binding if model_row is not None else None
    binding = UpstreamApiBinding(
        provider_id=pid,
        credential_type="custom",
        credential_id=provider.id,
        wire_protocol=wire_protocol,
        base_url=base_url,
        api_key=(provider.api_key or "").strip(),
        billing_mode=billing_mode,
        state_namespace=state_namespace or state_namespace_for_credential("custom", provider.id),
    )
    pricing = AgentPricing(
        provider_id=pid,
        source_kind="custom",
        model=model_row.model_id if model_row is not None else None,
        multiplier=provider_multiplier,
        model_multiplier=model_multiplier,
        entry_binding=entry_binding,
        billing_mode=billing_mode,
    )
    return binding, pricing


async def resolve_session_runtime_source(
    session: AsyncSession,
    *,
    source_kind: str,
    connection_id: int | None = None,
    provider_id: str | None = None,
    credential_type: str | None = None,
    credential_id: int | None = None,
    wire_protocol: str | None = None,
    engine_kind: str | None = None,
    state_namespace: str | None = None,
    model: str | None = None,
) -> ResolvedRuntimeSource:
    """Resolve an existing session's exact bound source by primary key (strict isolation on cred switches/deletes)."""
    if source_kind == "provider" or (provider_id is not None and connection_id is None):
        if not provider_id or credential_id is None or credential_type not in ("builtin", "custom"):
            raise MissingAgentConnectionError(
                provider_id=provider_id,
                credential_type=credential_type,
                credential_id=credential_id,
            )
        proto = normalize_wire_protocol(wire_protocol, default="anthropic")
        resolved_engine = engine_kind or available_engines_for_protocol(proto)[0]

        if credential_type == "builtin":
            cred = await CredentialRepository(session).get_by_id(credential_id)
            if cred is None or cred.provider != provider_id:
                raise MissingAgentConnectionError(
                    provider_id=provider_id,
                    credential_type="builtin",
                    credential_id=credential_id,
                )
            binding, pricing = await _resolve_builtin_binding_from_credential(
                session,
                provider_id=provider_id,
                cred=cred,
                model=model,
                wire_protocol=proto,
                state_namespace=state_namespace,
            )
            return ResolvedRuntimeSource(
                source_kind="provider",
                engine_kind=resolved_engine,
                model=model,
                billing_mode=binding.billing_mode,
                pricing=pricing,
                connection=None,
                api_binding=binding,
            )

        cp_repo = CustomProviderRepository(session)
        cp = await cp_repo.get_provider(credential_id)
        if cp is None:
            raise MissingAgentConnectionError(
                provider_id=provider_id,
                credential_type="custom",
                credential_id=credential_id,
            )
        model_row = await cp_repo.get_model_by_ids(cp.id, model, media_type="text") if model else None
        binding, pricing = await _resolve_custom_binding_from_provider(
            session,
            provider=cp,
            model_row=model_row,
            wire_protocol=proto,
            state_namespace=state_namespace,
        )
        return ResolvedRuntimeSource(
            source_kind="provider",
            engine_kind=resolved_engine,
            model=model,
            billing_mode=binding.billing_mode,
            pricing=pricing,
            connection=None,
            api_binding=binding,
        )

    conn: AgentConnection | None = None
    if connection_id is not None:
        conn = await AgentConnectionRepository(session).get(connection_id)
        if conn is None:
            raise MissingAgentConnectionError(connection_id)
    resolved_engine = conn.engine_kind if conn is not None else (engine_kind or "claude_code")
    billing_mode = _normalize_billing(conn.billing_mode, default="subscription") if conn is not None else "metered"
    resolved_model = model or (conn.model if conn is not None else None)
    pricing = AgentPricing(
        provider_id=None,
        source_kind="direct",
        model=resolved_model,
        multiplier=1.0,
        model_multiplier=1.0,
        entry_binding=None,
        billing_mode=billing_mode,
    )
    return ResolvedRuntimeSource(
        source_kind="direct",
        engine_kind=resolved_engine,
        model=resolved_model,
        billing_mode=billing_mode,
        pricing=pricing,
        connection=conn,
        api_binding=None,
    )


async def is_session_source_missing(
    session: AsyncSession,
    *,
    source_kind: str,
    connection_id: int | None,
    provider_id: str | None,
    credential_type: str | None,
    credential_id: int | None,
) -> bool:
    """Return True if the session's bound direct connection or unified credential no longer exists."""
    if source_kind == "provider" or (provider_id is not None and connection_id is None):
        if credential_id is None or credential_type not in ("builtin", "custom"):
            return True
        if credential_type == "builtin":
            cred = await CredentialRepository(session).get_by_id(credential_id)
            return cred is None or (provider_id is not None and cred.provider != provider_id)
        cp = await CustomProviderRepository(session).get_provider(credential_id)
        return cp is None
    if connection_id is None:
        return False
    conn = await AgentConnectionRepository(session).get(connection_id)
    return conn is None


async def _resolve_provider_target_for_channel(
    session: AsyncSession,
    *,
    provider_id: str,
    model: str | None,
    wire_protocol: str | None,
    engine_kind: str | None,
    enabled_drivers: Collection[str] | None,
    preserve_credential_id: int | None = None,
    preserve_credential_type: AgentCredentialType | None = None,
    preserve_state_namespace: str | None = None,
    strict_preserve_credential: bool = False,
) -> tuple[AgentSessionConfig, UpstreamApiBinding, AgentPricing, AgentModelCapability]:
    """Validate and resolve a unified API provider ``(provider_id, model, wire_protocol, engine_kind)`` target."""
    if is_custom_provider(provider_id):
        db_id = parse_provider_id(provider_id)
        cp_repo = CustomProviderRepository(session)
        cp = await cp_repo.get_provider(db_id)
        if cp is None:
            raise MissingAgentConnectionError(provider_id=provider_id, credential_type="custom", credential_id=db_id)
        models = await cp_repo.list_models(db_id)
        group = await _custom_model_options_for_provider(session, cp, models, enabled_drivers=enabled_drivers)
        if group is None or not group.models:
            raise InvalidAgentConnectionSelectionError(f"custom provider {provider_id!r} has no Agent-eligible models")
        chosen_model = _pick_model_option(group, model)
        route = _pick_route_option(chosen_model, wire_protocol=wire_protocol, engine_kind=engine_kind)
        model_row = next((m for m in models if m.model_id == chosen_model.model_id), None)
        ns = (
            preserve_state_namespace
            if preserve_credential_type == "custom" and preserve_credential_id == cp.id and preserve_state_namespace
            else state_namespace_for_credential("custom", cp.id)
        )
        binding, pricing = await _resolve_custom_binding_from_provider(
            session,
            provider=cp,
            model_row=model_row,
            wire_protocol=route.wire_protocol,
            state_namespace=ns,
        )
        cap = evaluate_agent_model_capability(
            provider_id=provider_id,
            model=chosen_model.model_id,
            entry_binding=chosen_model.entry_binding,
        )
        cfg = AgentSessionConfig(
            source_kind="provider",
            connection_id=None,
            provider_id=provider_id,
            credential_type="custom",
            credential_id=cp.id,
            wire_protocol=route.wire_protocol,
            engine_kind=route.engine_kind,
            state_namespace=binding.state_namespace,
            model=chosen_model.model_id,
        )
        return cfg, binding, pricing, cap

    if provider_id not in PROVIDER_REGISTRY:
        raise InvalidAgentConnectionSelectionError(f"unknown provider_id: {provider_id!r}")

    cred_repo = CredentialRepository(session)
    cred: ProviderCredential | None = None
    if preserve_credential_type == "builtin" and preserve_credential_id is not None:
        candidate = await cred_repo.get_by_id(preserve_credential_id)
        if candidate is not None and candidate.provider == provider_id:
            cred = candidate
        elif strict_preserve_credential:
            raise MissingAgentConnectionError(
                provider_id=provider_id, credential_type="builtin", credential_id=preserve_credential_id
            )
    if cred is None:
        cred = await cred_repo.get_active(provider_id)
    if cred is None:
        raise MissingAgentConnectionError(
            provider_id=provider_id,
            credential_type="builtin",
            credential_id=preserve_credential_id,
        )

    disabled = (await disabled_builtin_models(session)).get(provider_id, frozenset())
    group = await _builtin_model_options_for_channel(
        provider_id,
        cred,
        disabled,
        enabled_drivers=enabled_drivers,
        locale=DEFAULT_LOCALE,
    )
    if group is None or not group.models:
        raise InvalidAgentConnectionSelectionError(
            f"provider {provider_id!r} has no Agent-eligible text models (e.g. Vertex AI is excluded)"
        )
    chosen_model = _pick_model_option(group, model)
    route = _pick_route_option(chosen_model, wire_protocol=wire_protocol, engine_kind=engine_kind)
    ns = (
        preserve_state_namespace
        if preserve_credential_type == "builtin" and preserve_credential_id == cred.id and preserve_state_namespace
        else state_namespace_for_credential("builtin", cred.id)
    )
    binding, pricing = await _resolve_builtin_binding_from_credential(
        session,
        provider_id=provider_id,
        cred=cred,
        model=chosen_model.model_id,
        wire_protocol=route.wire_protocol,
        state_namespace=ns,
    )
    cap = evaluate_agent_model_capability(
        provider_id=provider_id,
        model=chosen_model.model_id,
        entry_binding=chosen_model.entry_binding,
    )
    cfg = AgentSessionConfig(
        source_kind="provider",
        connection_id=None,
        provider_id=provider_id,
        credential_type="builtin",
        credential_id=cred.id,
        wire_protocol=route.wire_protocol,
        engine_kind=route.engine_kind,
        state_namespace=binding.state_namespace,
        model=chosen_model.model_id,
    )
    return cfg, binding, pricing, cap


def _pick_model_option(group: AgentProviderGroup, requested_model: str | None) -> AgentModelOption:
    cleaned = (requested_model or "").strip()
    if not cleaned:
        return group.models[0]
    for item in group.models:
        if item.model_id == cleaned:
            return item
    raise InvalidAgentConnectionSelectionError(
        f"model {cleaned!r} is not an enabled Agent-eligible text model on provider {group.provider_id!r}"
    )


def _pick_route_option(
    model_option: AgentModelOption,
    *,
    wire_protocol: str | None,
    engine_kind: str | None,
) -> AgentEngineRouteOption:
    req_proto = normalize_wire_protocol(wire_protocol) if wire_protocol and wire_protocol.strip() else None
    req_engine = engine_kind.strip().lower() if engine_kind and engine_kind.strip() else None

    if req_proto is None and req_engine is None:
        return model_option.engine_options[0]

    for route in model_option.all_routes:
        if req_proto is not None and route.wire_protocol != req_proto:
            continue
        if req_engine is not None and route.engine_kind != req_engine:
            continue
        return route

    raise InvalidAgentConnectionSelectionError(
        f"model {model_option.model_id!r} does not support route (protocol={req_proto!r}, engine={req_engine!r})"
    )


def _parse_int_setting(raw: str) -> int | None:
    text = raw.strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _safe_reasoning_effort(raw: str) -> ReasoningEffort | None:
    text = raw.strip()
    if text in REASONING_EFFORTS:
        return cast(ReasoningEffort, text)
    return None


def _safe_permission_mode(raw: str) -> PermissionMode:
    try:
        return normalize_permission_mode(raw, default=DEFAULT_PERMISSION_MODE)
    except ValueError:
        return DEFAULT_PERMISSION_MODE


async def resolve_agent_session_defaults(
    session: AsyncSession,
    *,
    enabled_drivers: Collection[str] | None = None,
) -> tuple[AgentSessionConfig, AgentModelCapability, AgentConnection | None]:
    """Resolve new-session defaults across unified API providers and direct connections."""
    settings = await SystemSettingRepository(session).get_all()
    conn_repo = AgentConnectionRepository(session)

    saved_source_kind = settings.get(DEFAULT_SOURCE_KIND_SETTING_KEY, "").strip()
    saved_conn_id = _parse_int_setting(settings.get(DEFAULT_CONNECTION_SETTING_KEY, ""))
    saved_provider_id = settings.get(DEFAULT_PROVIDER_SETTING_KEY, "").strip() or None
    saved_model = settings.get(DEFAULT_MODEL_SETTING_KEY, "").strip() or None
    saved_proto = settings.get(DEFAULT_WIRE_PROTOCOL_SETTING_KEY, "").strip() or None
    saved_engine = settings.get(DEFAULT_ENGINE_KIND_SETTING_KEY, "").strip() or None
    saved_effort = _safe_reasoning_effort(settings.get(DEFAULT_REASONING_EFFORT_SETTING_KEY, ""))
    saved_permission = _safe_permission_mode(settings.get(DEFAULT_PERMISSION_MODE_SETTING_KEY, ""))

    if (saved_source_kind == "provider" or (saved_provider_id and saved_conn_id is None)) and saved_provider_id:
        try:
            cfg, _binding, _pricing, cap = await _resolve_provider_target_for_channel(
                session,
                provider_id=saved_provider_id,
                model=saved_model,
                wire_protocol=saved_proto,
                engine_kind=saved_engine,
                enabled_drivers=enabled_drivers,
            )
            effort = saved_effort
            if effort is not None and cap.reasoning_efforts_known and effort not in cap.allowed_reasoning_efforts:
                effort = None
            return (
                AgentSessionConfig(
                    source_kind="provider",
                    connection_id=None,
                    provider_id=cfg.provider_id,
                    credential_type=cfg.credential_type,
                    credential_id=cfg.credential_id,
                    wire_protocol=cfg.wire_protocol,
                    engine_kind=cfg.engine_kind,
                    state_namespace=cfg.state_namespace,
                    model=cfg.model,
                    reasoning_effort=effort,
                    permission_mode=saved_permission,
                ),
                cap,
                None,
            )
        except MissingAgentConnectionError, InvalidAgentConnectionSelectionError:
            pass

    conn: AgentConnection | None = None
    if saved_conn_id is not None:
        candidate = await conn_repo.get(saved_conn_id)
        if candidate is not None and (enabled_drivers is None or candidate.engine_kind in enabled_drivers):
            conn = candidate

    if conn is not None:
        model = saved_model or conn.model
        cap = evaluate_agent_model_capability(model=model)
        effort = saved_effort
        if effort is not None and cap.reasoning_efforts_known and effort not in cap.allowed_reasoning_efforts:
            effort = None
        return (
            AgentSessionConfig(
                source_kind="direct",
                connection_id=conn.id,
                engine_kind=conn.engine_kind,
                model=model,
                reasoning_effort=effort,
                permission_mode=saved_permission,
            ),
            cap,
            conn,
        )

    active = await conn_repo.get_active()
    if active is not None and (enabled_drivers is None or active.engine_kind in enabled_drivers):
        conn = active
    else:
        for item in await conn_repo.list_for_user():
            if enabled_drivers is None or item.engine_kind in enabled_drivers:
                conn = item
                break

    if conn is not None:
        model = conn.model
        cap = evaluate_agent_model_capability(model=model)
        effort = saved_effort
        if effort is not None and cap.reasoning_efforts_known and effort not in cap.allowed_reasoning_efforts:
            effort = None
        return (
            AgentSessionConfig(
                source_kind="direct",
                connection_id=conn.id,
                engine_kind=conn.engine_kind,
                model=model,
                reasoning_effort=effort,
                permission_mode=saved_permission,
            ),
            cap,
            conn,
        )

    options = await list_agent_model_options(session, enabled_drivers=enabled_drivers)
    if options.provider_groups:
        first_group = options.provider_groups[0]
        first_model = first_group.models[0]
        cfg, _binding, _pricing, cap = await _resolve_provider_target_for_channel(
            session,
            provider_id=first_group.provider_id,
            model=first_model.model_id,
            wire_protocol=first_model.default_wire_protocol,
            engine_kind=first_model.default_engine_kind,
            enabled_drivers=enabled_drivers,
        )
        effort = saved_effort
        if effort is not None and cap.reasoning_efforts_known and effort not in cap.allowed_reasoning_efforts:
            effort = None
        return (
            AgentSessionConfig(
                source_kind="provider",
                connection_id=None,
                provider_id=cfg.provider_id,
                credential_type=cfg.credential_type,
                credential_id=cfg.credential_id,
                wire_protocol=cfg.wire_protocol,
                engine_kind=cfg.engine_kind,
                state_namespace=cfg.state_namespace,
                model=cfg.model,
                reasoning_effort=effort,
                permission_mode=saved_permission,
            ),
            cap,
            None,
        )

    cap = evaluate_agent_model_capability(model=None)
    return (
        AgentSessionConfig(
            source_kind="direct",
            connection_id=None,
            model=None,
            reasoning_effort=None,
            permission_mode=saved_permission,
        ),
        cap,
        None,
    )


async def save_agent_session_defaults(session: AsyncSession, config: AgentSessionConfig) -> None:
    repo = SystemSettingRepository(session)
    await repo.upsert(DEFAULT_SOURCE_KIND_SETTING_KEY, config.source_kind)
    await repo.upsert(
        DEFAULT_CONNECTION_SETTING_KEY,
        str(config.connection_id) if config.source_kind == "direct" and config.connection_id is not None else "",
    )
    await repo.upsert(
        DEFAULT_PROVIDER_SETTING_KEY,
        (config.provider_id or "").strip() if config.source_kind == "provider" else "",
    )
    await repo.upsert(DEFAULT_MODEL_SETTING_KEY, (config.model or "").strip())
    await repo.upsert(
        DEFAULT_WIRE_PROTOCOL_SETTING_KEY,
        (config.wire_protocol or "").strip() if config.source_kind == "provider" else "",
    )
    await repo.upsert(
        DEFAULT_ENGINE_KIND_SETTING_KEY,
        (config.engine_kind or "").strip() if config.source_kind == "provider" else "",
    )
    await repo.upsert(DEFAULT_REASONING_EFFORT_SETTING_KEY, config.reasoning_effort or "")
    await repo.upsert(DEFAULT_PERMISSION_MODE_SETTING_KEY, config.permission_mode)


async def clear_agent_session_defaults(session: AsyncSession) -> None:
    repo = SystemSettingRepository(session)
    await repo.upsert(DEFAULT_SOURCE_KIND_SETTING_KEY, "")
    await repo.upsert(DEFAULT_CONNECTION_SETTING_KEY, "")
    await repo.upsert(DEFAULT_PROVIDER_SETTING_KEY, "")
    await repo.upsert(DEFAULT_MODEL_SETTING_KEY, "")
    await repo.upsert(DEFAULT_WIRE_PROTOCOL_SETTING_KEY, "")
    await repo.upsert(DEFAULT_ENGINE_KIND_SETTING_KEY, "")
    await repo.upsert(DEFAULT_REASONING_EFFORT_SETTING_KEY, "")


async def resolve_switch_target(
    session: AsyncSession,
    current: AgentSessionConfig,
    *,
    current_engine_kind: str | None = None,
    enabled_drivers: Collection[str] | None = None,
    source_kind_provided: bool = False,
    source_kind: str | None = None,
    connection_id_provided: bool = False,
    connection_id: int | None = None,
    provider_id_provided: bool = False,
    provider_id: str | None = None,
    wire_protocol_provided: bool = False,
    wire_protocol: str | None = None,
    engine_kind_provided: bool = False,
    engine_kind: str | None = None,
    model_provided: bool = False,
    model: str | None = None,
    reasoning_effort_provided: bool = False,
    reasoning_effort: str | None = None,
    permission_mode_provided: bool = False,
    permission_mode: str | None = None,
) -> ResolvedAgentSwitch:
    """Resolve and validate a session config switch (or new-session override) across direct & unified API sources."""
    conn_repo = AgentConnectionRepository(session)

    if provider_id_provided and provider_id:
        target_source_kind: AgentSourceKind = "provider"
    elif connection_id_provided and connection_id is not None:
        target_source_kind = "direct"
    elif source_kind_provided and source_kind in ("provider", "direct"):
        target_source_kind = cast(AgentSourceKind, source_kind)
    else:
        target_source_kind = current.source_kind

    if target_source_kind == "provider":
        target_provider_id = (provider_id or "").strip() or None if provider_id_provided else current.provider_id
        if not target_provider_id:
            raise InvalidAgentConnectionSelectionError("provider_id is required when source_kind='provider'")

        source_changed = current.source_kind != "provider" or target_provider_id != current.provider_id
        if model_provided:
            target_model_req = (model or "").strip() or None
        elif source_changed:
            target_model_req = None
        else:
            target_model_req = current.model

        req_proto = wire_protocol if wire_protocol_provided else (None if source_changed else current.wire_protocol)
        req_engine = engine_kind if engine_kind_provided else (None if source_changed else current.engine_kind)
        if model_provided and not wire_protocol_provided and not engine_kind_provided and not source_changed:
            req_proto = None

        preserve_cred_id = None if source_changed else current.credential_id
        preserve_cred_type = None if source_changed else current.credential_type
        preserve_ns = None if source_changed else current.state_namespace

        if (
            not source_changed
            and model_provided
            and not engine_kind_provided
            and not wire_protocol_provided
            and current.engine_kind
        ):
            try:
                resolved_cfg, binding, pricing, cap = await _resolve_provider_target_for_channel(
                    session,
                    provider_id=target_provider_id,
                    model=target_model_req,
                    wire_protocol=None,
                    engine_kind=current.engine_kind,
                    enabled_drivers=enabled_drivers,
                    preserve_credential_id=preserve_cred_id,
                    preserve_credential_type=preserve_cred_type,
                    preserve_state_namespace=preserve_ns,
                    strict_preserve_credential=not source_changed and not provider_id_provided,
                )
            except InvalidAgentConnectionSelectionError:
                resolved_cfg, binding, pricing, cap = await _resolve_provider_target_for_channel(
                    session,
                    provider_id=target_provider_id,
                    model=target_model_req,
                    wire_protocol=None,
                    engine_kind=None,
                    enabled_drivers=enabled_drivers,
                    preserve_credential_id=preserve_cred_id,
                    preserve_credential_type=preserve_cred_type,
                    preserve_state_namespace=preserve_ns,
                    strict_preserve_credential=not source_changed and not provider_id_provided,
                )
        else:
            resolved_cfg, binding, pricing, cap = await _resolve_provider_target_for_channel(
                session,
                provider_id=target_provider_id,
                model=target_model_req,
                wire_protocol=req_proto,
                engine_kind=req_engine,
                enabled_drivers=enabled_drivers,
                preserve_credential_id=preserve_cred_id,
                preserve_credential_type=preserve_cred_type,
                preserve_state_namespace=preserve_ns,
                strict_preserve_credential=not source_changed and not provider_id_provided,
            )

        target_engine = resolved_cfg.engine_kind
        if (
            current_engine_kind is not None
            and target_engine is not None
            and current_engine_kind != "legacy_sdk"
            and target_engine != current_engine_kind
        ):
            raise CrossEngineSwitchUnsupportedError(
                current_engine=current_engine_kind,
                target_engine=target_engine,
            )

        target_effort = (
            normalize_agent_reasoning_effort(reasoning_effort)
            if reasoning_effort_provided
            else current.reasoning_effort
        )
        target_permission = (
            normalize_permission_mode(permission_mode, default=current.permission_mode)
            if permission_mode_provided
            else current.permission_mode
        )
        model_changed = resolved_cfg.model != current.model
        reset = False
        reset_from: ReasoningEffort | None = None
        if (
            target_effort is not None
            and cap.reasoning_efforts_known
            and target_effort not in cap.allowed_reasoning_efforts
        ):
            if source_changed or model_changed or not reasoning_effort_provided:
                reset = True
                reset_from = target_effort
                target_effort = None
            else:
                raise UnsupportedAgentReasoningEffortError(
                    effort=target_effort,
                    model=cap.effective_model or "",
                    allowed=cap.allowed_reasoning_efforts,
                )

        return ResolvedAgentSwitch(
            config=AgentSessionConfig(
                source_kind="provider",
                connection_id=None,
                provider_id=resolved_cfg.provider_id,
                credential_type=resolved_cfg.credential_type,
                credential_id=resolved_cfg.credential_id,
                wire_protocol=resolved_cfg.wire_protocol,
                engine_kind=resolved_cfg.engine_kind,
                state_namespace=resolved_cfg.state_namespace,
                model=resolved_cfg.model,
                reasoning_effort=target_effort,
                permission_mode=target_permission,
            ),
            capability=cap,
            connection=None,
            api_binding=binding,
            pricing=pricing,
            reasoning_effort_reset=reset,
            reasoning_effort_reset_from=reset_from,
        )

    if connection_id_provided:
        if connection_id is None:
            if current.connection_id is not None or await has_any_agent_source(
                session, enabled_drivers=enabled_drivers
            ):
                raise InvalidAgentConnectionSelectionError("connection_id cannot be null when agent sources exist")
            target_conn_id = None
        else:
            target_conn_id = connection_id
    else:
        target_conn_id = current.connection_id
        if target_conn_id is None:
            active = await conn_repo.get_active()
            if active is not None:
                target_conn_id = active.id

    conn: AgentConnection | None = None
    if target_conn_id is not None:
        conn = await conn_repo.get(target_conn_id)
        if conn is None:
            raise MissingAgentConnectionError(target_conn_id)

    if (
        current_engine_kind is not None
        and conn is not None
        and current_engine_kind != "legacy_sdk"
        and conn.engine_kind != current_engine_kind
    ):
        raise CrossEngineSwitchUnsupportedError(
            current_engine=current_engine_kind,
            target_engine=conn.engine_kind,
        )

    conn_changed = current.source_kind != "direct" or target_conn_id != current.connection_id
    if model_provided:
        cleaned_model = (model or "").strip() or None
        target_model = cleaned_model if cleaned_model is not None else (conn.model if conn is not None else None)
    elif conn_changed:
        target_model = conn.model if conn is not None else None
    else:
        target_model = current.model

    model_changed = target_model != current.model
    target_effort = (
        normalize_agent_reasoning_effort(reasoning_effort) if reasoning_effort_provided else current.reasoning_effort
    )
    target_permission = (
        normalize_permission_mode(permission_mode, default=current.permission_mode)
        if permission_mode_provided
        else current.permission_mode
    )

    cap = evaluate_agent_model_capability(model=target_model)
    reset = False
    reset_from = None
    if target_effort is not None and cap.reasoning_efforts_known and target_effort not in cap.allowed_reasoning_efforts:
        if conn_changed or model_changed or not reasoning_effort_provided:
            reset = True
            reset_from = target_effort
            target_effort = None
        else:
            raise UnsupportedAgentReasoningEffortError(
                effort=target_effort,
                model=cap.effective_model or "",
                allowed=cap.allowed_reasoning_efforts,
            )

    billing_mode = _normalize_billing(conn.billing_mode, default="subscription") if conn is not None else "metered"
    pricing = AgentPricing(
        provider_id=None,
        source_kind="direct",
        model=target_model,
        multiplier=1.0,
        model_multiplier=1.0,
        entry_binding=None,
        billing_mode=billing_mode,
    )
    return ResolvedAgentSwitch(
        config=AgentSessionConfig(
            source_kind="direct",
            connection_id=target_conn_id,
            provider_id=None,
            credential_type=None,
            credential_id=None,
            wire_protocol=None,
            engine_kind=conn.engine_kind if conn is not None else current_engine_kind,
            state_namespace=None,
            model=target_model,
            reasoning_effort=target_effort,
            permission_mode=target_permission,
        ),
        capability=cap,
        connection=conn,
        api_binding=None,
        pricing=pricing,
        reasoning_effort_reset=reset,
        reasoning_effort_reset_from=reset_from,
    )
