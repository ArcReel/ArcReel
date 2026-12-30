"""ArcReel Agent unified model catalog, typed source resolution, capability evaluation, and defaults."""

from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal, cast

from sqlalchemy.ext.asyncio import AsyncSession

from arcreel_catalog_core import REASONING_EFFORTS, ReasoningEffort, TextFacts
from lib.agent.acp_registry import ANTIGRAVITY_PRESET_ID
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
from lib.db.base import DEFAULT_USER_ID
from lib.db.models.agent import Agent
from lib.db.models.credential import ProviderCredential
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from lib.db.repositories.agent_repo import AgentRepository
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.i18n import DEFAULT_LOCALE, translate_or

DEFAULT_PERMISSION_MODE_SETTING_KEY = "agent_default_permission_mode"
DEFAULT_MODEL_SETTING_KEY = "agent_default_model"
DEFAULT_REASONING_EFFORT_SETTING_KEY = "agent_default_reasoning_effort"

AgentEffortArg = Literal["low", "medium", "high", "xhigh", "max"]


class MissingAgentError(RuntimeError):
    """Session references a direct connection, builtin credential, or custom provider that was deleted."""

    def __init__(
        self,
        agent_id: int | str | None = None,
        *,
        provider_id: str | None = None,
        credential_type: str | None = None,
        credential_id: int | None = None,
    ) -> None:
        self.agent_id = agent_id
        self.provider_id = provider_id
        self.credential_type = credential_type
        self.credential_id = credential_id
        if provider_id is not None:
            detail = f"agent provider source {provider_id} ({credential_type}:{credential_id}) not found"
        else:
            detail = f"agent connection {agent_id} not found"
        super().__init__(detail)


class InvalidAgentSelectionError(ValueError):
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
class AgentOption:
    agent: Agent
    health_status: Literal[
        "ready", "provider_deleted", "credential_missing", "no_eligible_models", "engine_unavailable"
    ]
    eligible_models: tuple[str, ...] = ()
    provider_display_name: str | None = None


@dataclass(frozen=True, slots=True)
class AgentModelOptions:
    agents: tuple[AgentOption, ...]
    provider_groups: tuple[AgentProviderGroup, ...]
    direct_model_labels: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentModelCapability:
    """Reasoning effort capability evaluation for an agent's main model."""

    effective_model: str | None
    entry_display_name: str | None
    reasoning_efforts_known: bool
    allowed_reasoning_efforts: tuple[ReasoningEffort, ...]

    @property
    def default_effort(self) -> ReasoningEffort | None:
        if "medium" in self.allowed_reasoning_efforts:
            return "medium"
        return next(iter(self.allowed_reasoning_efforts), None)

    @property
    def hide_reasoning_effort(self) -> bool:
        return self.reasoning_efforts_known and len(self.allowed_reasoning_efforts) == 0


@dataclass(frozen=True)
class AgentSessionConfig:
    """Typed runtime source & configuration tuple for an agent session."""

    source_kind: AgentSourceKind = "direct"
    agent_id: int | None = None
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
            self.agent_id is None and self.provider_id is None and self.model is None and self.reasoning_effort is None
        )


@dataclass(frozen=True)
class ResolvedRuntimeSource:
    """Resolved executable source (either unified API provider binding or direct connection)."""

    source_kind: AgentSourceKind
    engine_kind: str
    model: str | None
    billing_mode: BillingMode
    pricing: AgentPricing
    agent_id: int | None = None
    connection: Agent | None = None
    api_binding: UpstreamApiBinding | None = None


@dataclass(frozen=True)
class ResolvedAgentSwitch:
    """Validated target configuration for a session switch or new session."""

    config: AgentSessionConfig
    capability: AgentModelCapability
    connection: Agent | None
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


def builtin_model_options_for_channel(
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


def custom_model_options_for_provider(
    provider: CustomProvider,
    provider_models: list[CustomProviderModel],
    *,
    enabled_drivers: Collection[str] | None,
) -> AgentProviderGroup | None:
    if not (provider.base_url or "").strip() or not provider.api_key.strip():
        return None
    models: list[AgentModelOption] = []
    for row in provider_models:
        if not row.is_enabled:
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


_ACP_CACHED_MODELS: dict[str, tuple[str, ...]] = {}


def set_cached_acp_models(preset_id: str, models: Sequence[str]) -> None:
    """Replace the models advertised by a preset, or clear them to resume catalog fallback."""
    if models:
        _ACP_CACHED_MODELS[preset_id] = tuple(dict.fromkeys(models))
    else:
        _ACP_CACHED_MODELS.pop(preset_id, None)


def get_cached_acp_models(preset_id: str) -> tuple[str, ...]:
    return _ACP_CACHED_MODELS.get(preset_id, ())


def direct_builtin_models(
    engine_kind: str, preset_id: str | None = None, *, source_kind: str = "oauth"
) -> tuple[tuple[str, str], ...]:
    if source_kind != "oauth":
        return ()
    provider = {"claude_code": "anthropic", "codex": "openai", "acp": "gemini-aistudio"}.get(engine_kind)
    if not provider:
        return ()
    if engine_kind == "acp" and (discovered := get_cached_acp_models(preset_id or ANTIGRAVITY_PRESET_ID)):
        return tuple(
            (model, evaluate_agent_model_capability(model=model).entry_display_name or model) for model in discovered
        )
    return tuple(
        (view.model_id, view.model.display_name)
        for view in catalog.provider_models(provider)
        if view.model.media_type == "text"
        and not view.lifecycle.discontinued
        and not (engine_kind == "codex" and "-healthcare" in view.model_id)
        and not (engine_kind == "acp" and view.model_id.startswith("gemma-"))
    )


async def list_agent_model_options(
    session: AsyncSession,
    *,
    enabled_drivers: Collection[str] | None = None,
    locale: str = DEFAULT_LOCALE,
    user_id: str = DEFAULT_USER_ID,
) -> AgentModelOptions:
    active_creds = await CredentialRepository(session).get_active_credentials_bulk()
    disabled_map = await disabled_builtin_models(session)
    groups: list[AgentProviderGroup] = []
    for provider_id in PROVIDER_REGISTRY:
        cred = active_creds.get(provider_id)
        if cred is None:
            continue
        group = builtin_model_options_for_channel(
            provider_id,
            cred,
            disabled_map.get(provider_id, frozenset()),
            enabled_drivers=enabled_drivers,
            locale=locale,
        )
        if group is not None:
            groups.append(group)

    custom = await CustomProviderRepository(session).list_providers_with_models()
    for provider, provider_models in custom:
        group = custom_model_options_for_provider(
            provider,
            provider_models,
            enabled_drivers=enabled_drivers,
        )
        if group is not None:
            groups.append(group)

    known = {p.provider_id: p for p, _ in custom}
    by_provider = {g.provider_id: g for g in groups}
    options: list[AgentOption] = []
    direct_labels: dict[str, str] = {}
    for agent in await AgentRepository(session).list_for_user(user_id):
        pid = agent.provider_id
        unavailable = enabled_drivers is not None and agent.engine_kind not in enabled_drivers
        if not pid:
            models = tuple(agent.models or ())
            if agent.source_kind == "oauth":
                builtins = dict(direct_builtin_models(agent.engine_kind, agent.preset_id))
                direct_labels.update(builtins)
                models = tuple(dict.fromkeys((*builtins, *models)))
            option = AgentOption(agent, "engine_unavailable" if unavailable else "ready", models)
        elif pid not in PROVIDER_REGISTRY and pid not in known:
            option = AgentOption(agent, "provider_deleted")
        elif (pid in known and not known[pid].api_key.strip()) or (
            pid not in known and (pid not in active_creds or not _builtin_credential_api_key(active_creds[pid]))
        ):
            option = AgentOption(agent, "credential_missing")
        elif unavailable:
            option = AgentOption(agent, "engine_unavailable")
        else:
            models = eligible_models(agent, by_provider.get(pid))
            option = AgentOption(agent, "ready" if models else "no_eligible_models", models)
        if pid:
            if pid in known:
                name = known[pid].display_name
            elif pid in PROVIDER_REGISTRY:
                name = translate_or(f"provider_name_{pid}", PROVIDER_REGISTRY[pid].display_name, locale)
            else:
                name = translate_or("deleted_provider_display_name", "Deleted provider", locale)
            option = replace(option, provider_display_name=name)
        options.append(option)
    return AgentModelOptions(tuple(options), tuple(groups), direct_labels)


def eligible_models(agent: Agent, group: AgentProviderGroup | None) -> tuple[str, ...]:
    if not group:
        return ()
    return tuple(
        m.model_id
        for m in group.models
        if (agent.models is None or m.model_id in agent.models)
        and any(
            r.engine_kind == agent.engine_kind and (not agent.wire_protocol or r.wire_protocol == agent.wire_protocol)
            for r in m.all_routes
        )
    )


def preferred_engine_for_provider_group(group: AgentProviderGroup) -> EngineKind:
    """Keep the first model's default when it can serve the entire provider."""
    coverage: Counter[EngineKind] = Counter()
    for model in group.models:
        # Multiple protocols on one model still count as a single compatible model.
        coverage.update({route.engine_kind for route in model.all_routes})
    default = group.models[0].default_engine_kind
    if coverage[default] == len(group.models):
        return default
    return max(coverage, key=lambda kind: (coverage[kind], kind == "pi", kind == "claude_code", kind == "codex"))


async def seed_starter_agent(session: AsyncSession, provider_id: str) -> None:
    repo = AgentRepository(session)
    if await repo.list_for_user():
        return
    options = await list_agent_model_options(session)
    group = next((g for g in options.provider_groups if g.provider_id == provider_id), None)
    if group:
        agent = await repo.create(
            display_name=group.provider_name,
            provider_id=provider_id,
            source_kind="provider",
            billing_mode=group.billing_mode,
            engine_kind=preferred_engine_for_provider_group(group),
        )
        await repo.set_default(agent.id)
        await clear_agent_session_model_defaults(session)


async def has_any_agent_source(
    session: AsyncSession,
    *,
    enabled_drivers: Collection[str] | None = None,
    user_id: str = DEFAULT_USER_ID,
) -> bool:
    """Return True when at least one direct connection or unified API text model can drive Agent."""
    options = await list_agent_model_options(session, enabled_drivers=enabled_drivers, user_id=user_id)
    return any(item.health_status == "ready" for item in options.agents)


DEFAULT_AGENT_REASONING_EFFORTS: tuple[ReasoningEffort, ...] = ("low", "medium", "high")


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
            allowed_reasoning_efforts=DEFAULT_AGENT_REASONING_EFFORTS,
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
            allowed_reasoning_efforts=DEFAULT_AGENT_REASONING_EFFORTS,
        )
    allowed = cast(
        tuple[ReasoningEffort, ...],
        tuple(level for level in entry.facts.reasoning_efforts if level in REASONING_EFFORTS and level != "off"),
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
        raise InvalidAgentSelectionError(f"provider {provider_id!r} does not support Agent API sessions")
    api_key = _builtin_credential_api_key(cred)
    if not api_key:
        raise InvalidAgentSelectionError(f"provider {provider_id!r} credential {cred.id} has no api_key")
    base_url = resolve_builtin_protocol_base_url(provider_id, wire_protocol, cred.base_url)
    if not base_url:
        raise InvalidAgentSelectionError(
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
        raise InvalidAgentSelectionError(f"custom provider {pid!r} has no base_url")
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
    user_id: str = DEFAULT_USER_ID,
    agent_id: int | None = None,
    provider_id: str | None = None,
    credential_type: str | None = None,
    credential_id: int | None = None,
    wire_protocol: str | None = None,
    engine_kind: str | None = None,
    state_namespace: str | None = None,
    model: str | None = None,
) -> ResolvedRuntimeSource:
    """Resolve an existing session's exact bound source by primary key (strict isolation on cred switches/deletes)."""
    if source_kind == "provider" or (provider_id is not None and agent_id is None):
        if not provider_id or credential_id is None or credential_type not in ("builtin", "custom"):
            raise MissingAgentError(
                provider_id=provider_id,
                credential_type=credential_type,
                credential_id=credential_id,
            )
        proto = normalize_wire_protocol(wire_protocol, default="anthropic")
        resolved_engine = engine_kind or available_engines_for_protocol(proto)[0]

        if credential_type == "builtin":
            cred = await CredentialRepository(session).get_by_id(credential_id)
            if cred is None or cred.provider != provider_id:
                raise MissingAgentError(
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
                agent_id=agent_id,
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
            raise MissingAgentError(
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
            agent_id=agent_id,
            source_kind="provider",
            engine_kind=resolved_engine,
            model=model,
            billing_mode=binding.billing_mode,
            pricing=pricing,
            connection=None,
            api_binding=binding,
        )

    conn: Agent | None = None
    if agent_id is not None:
        conn = await AgentRepository(session).get(agent_id, user_id)
        if conn is None:
            raise MissingAgentError(agent_id)
    resolved_engine = conn.engine_kind if conn is not None else (engine_kind or "claude_code")
    billing_mode = _normalize_billing(conn.billing_mode, default="subscription") if conn is not None else "metered"
    pricing = AgentPricing(
        provider_id=None,
        source_kind="direct",
        model=model,
        multiplier=1.0,
        model_multiplier=1.0,
        entry_binding=None,
        billing_mode=billing_mode,
    )
    return ResolvedRuntimeSource(
        agent_id=agent_id,
        source_kind="direct",
        engine_kind=resolved_engine,
        model=model,
        billing_mode=billing_mode,
        pricing=pricing,
        connection=conn,
        api_binding=None,
    )


async def is_session_source_missing(
    session: AsyncSession,
    *,
    source_kind: str,
    agent_id: int | None,
    provider_id: str | None,
    credential_type: str | None,
    credential_id: int | None,
) -> bool:
    """Return True if the session's bound direct connection or unified credential no longer exists."""
    if source_kind == "provider" or (provider_id is not None and agent_id is None):
        if credential_id is None or credential_type not in ("builtin", "custom"):
            return True
        if credential_type == "builtin":
            cred = await CredentialRepository(session).get_by_id(credential_id)
            return cred is None or (provider_id is not None and cred.provider != provider_id)
        cp = await CustomProviderRepository(session).get_provider(credential_id)
        return cp is None
    if agent_id is None:
        return False
    conn = await AgentRepository(session).get(agent_id)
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
            raise MissingAgentError(provider_id=provider_id, credential_type="custom", credential_id=db_id)
        models = await cp_repo.list_models(db_id)
        group = custom_model_options_for_provider(cp, models, enabled_drivers=enabled_drivers)
        if group is None or not group.models:
            raise InvalidAgentSelectionError(f"custom provider {provider_id!r} has no Agent-eligible models")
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
            agent_id=None,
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
        raise InvalidAgentSelectionError(f"unknown provider_id: {provider_id!r}")

    cred_repo = CredentialRepository(session)
    cred: ProviderCredential | None = None
    if preserve_credential_type == "builtin" and preserve_credential_id is not None:
        candidate = await cred_repo.get_by_id(preserve_credential_id)
        if candidate is not None and candidate.provider == provider_id:
            cred = candidate
        elif strict_preserve_credential:
            raise MissingAgentError(
                provider_id=provider_id, credential_type="builtin", credential_id=preserve_credential_id
            )
    if cred is None:
        cred = await cred_repo.get_active(provider_id)
    if cred is None:
        raise MissingAgentError(
            provider_id=provider_id,
            credential_type="builtin",
            credential_id=preserve_credential_id,
        )

    disabled = (await disabled_builtin_models(session)).get(provider_id, frozenset())
    group = builtin_model_options_for_channel(
        provider_id,
        cred,
        disabled,
        enabled_drivers=enabled_drivers,
        locale=DEFAULT_LOCALE,
    )
    if group is None or not group.models:
        raise InvalidAgentSelectionError(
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
        agent_id=None,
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
    raise InvalidAgentSelectionError(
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

    raise InvalidAgentSelectionError(
        f"model {model_option.model_id!r} does not support route (protocol={req_proto!r}, engine={req_engine!r})"
    )


def _safe_permission_mode(raw: str) -> PermissionMode:
    try:
        return normalize_permission_mode(raw, default=DEFAULT_PERMISSION_MODE)
    except ValueError:
        return DEFAULT_PERMISSION_MODE


async def resolve_agent_session_defaults(
    session: AsyncSession,
    *,
    enabled_drivers: Collection[str] | None = None,
) -> tuple[AgentSessionConfig, AgentModelCapability, Agent | None]:
    settings = await SystemSettingRepository(session).get_prefixed("agent_default_")
    permission = _safe_permission_mode(settings.get(DEFAULT_PERMISSION_MODE_SETTING_KEY, ""))
    saved_model = settings.get(DEFAULT_MODEL_SETTING_KEY, "").strip() or None
    saved_effort = settings.get(DEFAULT_REASONING_EFFORT_SETTING_KEY, "").strip()
    empty = AgentSessionConfig(permission_mode=permission)
    options = await list_agent_model_options(session, enabled_drivers=enabled_drivers)
    for option in sorted(options.agents, key=lambda o: not o.agent.is_default):
        if option.health_status != "ready":
            continue
        agent = option.agent
        model = saved_model if agent.is_default else None
        if agent.provider_id and model not in option.eligible_models:
            model = option.eligible_models[0]
        resolved = await resolve_switch_target(
            session,
            empty,
            enabled_drivers=enabled_drivers,
            agent_id_provided=True,
            agent_id=agent.id,
            model_provided=True,
            model=model,
            reasoning_effort_provided=True,
            reasoning_effort=saved_effort if agent.is_default and saved_effort in REASONING_EFFORTS else None,
        )
        return resolved.config, resolved.capability, agent
    return empty, evaluate_agent_model_capability(model=None), None


async def clear_agent_session_model_defaults(session: AsyncSession) -> None:
    settings = SystemSettingRepository(session)
    await settings.delete(DEFAULT_MODEL_SETTING_KEY)
    await settings.delete(DEFAULT_REASONING_EFFORT_SETTING_KEY)


async def save_agent_session_defaults(
    session: AsyncSession,
    config: AgentSessionConfig,
    *,
    save_agent: bool = True,
    save_model: bool = True,
    save_reasoning_effort: bool = True,
) -> None:
    settings = SystemSettingRepository(session)
    await settings.upsert(DEFAULT_PERMISSION_MODE_SETTING_KEY, config.permission_mode)
    agent_changed = False
    if save_agent and config.agent_id is not None:
        repo = AgentRepository(session)
        agent = await repo.get(config.agent_id)
        if not agent or config.provider_id != agent.provider_id or agent.engine_kind != config.engine_kind:
            return
        # The resolved Agent can be a healthy fallback, distinct from the stored default.
        agent_changed = not agent.is_default
        await repo.set_default(config.agent_id)
    if save_model or agent_changed:
        await settings.upsert(DEFAULT_MODEL_SETTING_KEY, (config.model or "") if save_model else "")
    if save_reasoning_effort or agent_changed:
        await settings.upsert(
            DEFAULT_REASONING_EFFORT_SETTING_KEY, (config.reasoning_effort or "") if save_reasoning_effort else ""
        )


async def resolve_switch_target(
    session: AsyncSession,
    current: AgentSessionConfig,
    *,
    current_engine_kind: str | None = None,
    native_efforts: Collection[ReasoningEffort] | None = None,
    from_defaults: bool = False,
    enabled_drivers: Collection[str] | None = None,
    agent_id_provided: bool = False,
    agent_id: int | None = None,
    model_provided: bool = False,
    model: str | None = None,
    reasoning_effort_provided: bool = False,
    reasoning_effort: str | None = None,
    permission_mode_provided: bool = False,
    permission_mode: str | None = None,
) -> ResolvedAgentSwitch:
    """Explicit selection reads the Agent, otherwise keep the session's pinned route and credential."""
    target_id = agent_id if agent_id_provided else current.agent_id
    agent = await AgentRepository(session).get(target_id) if target_id is not None else None
    if target_id is not None and not agent and (agent_id_provided or current.source_kind != "provider"):
        raise MissingAgentError(target_id)
    if (
        agent_id_provided
        and agent_id is None
        and (current.agent_id or await has_any_agent_source(session, enabled_drivers=enabled_drivers))
    ):
        raise InvalidAgentSelectionError("agent_id is required")
    changed = target_id != current.agent_id
    # Before a session exists only the Agent's explicit protocol is pinned.
    # An existing session keeps its actual route, even if its Agent was edited.
    selecting = agent if agent_id_provided or (from_defaults and model_provided) else None
    if selecting and enabled_drivers is not None and selecting.engine_kind not in enabled_drivers:
        raise InvalidAgentSelectionError("engine unavailable")
    requested = (model or "").strip() or None
    target_model = requested if changed or model_provided else current.model
    provider_id = selecting.provider_id if selecting else current.provider_id
    binding = None
    if provider_id:
        if agent and agent.provider_id == provider_id and (agent_id_provided or model_provided):
            if not target_model:
                options = await list_agent_model_options(session, enabled_drivers=enabled_drivers)
                choices = next((o.eligible_models for o in options.agents if o.agent.id == agent.id), None)
                if choices is None:
                    raise MissingAgentError(agent.id)
                if not choices:
                    raise InvalidAgentSelectionError("no eligible models")
                target_model = choices[0]
            elif agent.models is not None and target_model not in agent.models:
                raise InvalidAgentSelectionError("model outside selected Agent")
        same = not changed and current.provider_id == provider_id
        cfg, binding, pricing, cap = await _resolve_provider_target_for_channel(
            session,
            provider_id=provider_id,
            model=target_model,
            wire_protocol=selecting.wire_protocol if selecting else current.wire_protocol,
            engine_kind=selecting.engine_kind if selecting else current.engine_kind,
            enabled_drivers=enabled_drivers,
            preserve_credential_id=current.credential_id if same else None,
            preserve_credential_type=current.credential_type if same else None,
            preserve_state_namespace=current.state_namespace if same else None,
            strict_preserve_credential=same and not agent_id_provided,
        )
    else:
        cfg = AgentSessionConfig(engine_kind=agent.engine_kind if agent else current_engine_kind, model=target_model)
        cap = evaluate_agent_model_capability(model=target_model)
        if not changed and target_model == current.model and native_efforts is not None:
            cap = replace(cap, reasoning_efforts_known=True, allowed_reasoning_efforts=tuple(native_efforts))
        pricing = AgentPricing(
            provider_id=None,
            source_kind="direct",
            model=target_model,
            multiplier=1.0,
            model_multiplier=1.0,
            entry_binding=None,
            billing_mode=_normalize_billing(agent.billing_mode, default="subscription") if agent else "metered",
        )
    if (
        current_engine_kind
        and current_engine_kind != "legacy_sdk"
        and cfg.engine_kind
        and cfg.engine_kind != current_engine_kind
    ):
        raise CrossEngineSwitchUnsupportedError(current_engine=current_engine_kind, target_engine=cfg.engine_kind)
    effort = current.reasoning_effort
    if reasoning_effort_provided:
        effort = normalize_agent_reasoning_effort(reasoning_effort)
    elif changed:
        effort = None
    touching_effort = from_defaults or agent_id_provided or model_provided or reasoning_effort_provided
    reset_from = None
    if (
        touching_effort
        and effort is not None
        and cap.reasoning_efforts_known
        and effort not in cap.allowed_reasoning_efforts
    ):
        if not changed and cfg.model == current.model and reasoning_effort_provided:
            raise UnsupportedAgentReasoningEffortError(
                effort=effort, model=cap.effective_model or "", allowed=cap.allowed_reasoning_efforts
            )
        reset_from, effort = effort, None
    if effort is None and (target_id is not None or cfg.model) and (touching_effort or reset_from is not None):
        effort = cap.default_effort
    permission = (
        normalize_permission_mode(permission_mode, default=current.permission_mode)
        if permission_mode_provided
        else current.permission_mode
    )
    return ResolvedAgentSwitch(
        config=replace(cfg, agent_id=target_id, reasoning_effort=effort, permission_mode=permission),
        capability=cap,
        connection=None if provider_id else agent,
        api_binding=binding,
        pricing=pricing,
        reasoning_effort_reset=reset_from is not None,
        reasoning_effort_reset_from=reset_from,
    )
