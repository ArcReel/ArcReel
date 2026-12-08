"""Agent engine kinds, direct auth modes, unified source types, and wire-protocol routing."""

import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import Literal, cast

from arcreel_catalog_core import AGENT_WIRE_PROTOCOLS as VALID_WIRE_PROTOCOLS
from arcreel_catalog_core import AgentWireProtocol as WireProtocol

EngineKind = Literal["claude_code", "codex", "acp", "pi", "fake", "legacy_sdk"]
AuthMode = Literal["oauth", "local_acp"]
BillingMode = Literal["metered", "subscription"]
AgentSourceKind = Literal["provider", "direct"]
AgentCredentialType = Literal["builtin", "custom"]

VALID_AUTH_MODES: frozenset[str] = frozenset({"oauth", "local_acp"})
VALID_BILLING_MODES: frozenset[str] = frozenset({"metered", "subscription"})
VALID_SOURCE_KINDS: frozenset[str] = frozenset({"provider", "direct"})
VALID_CREDENTIAL_TYPES: frozenset[str] = frozenset({"builtin", "custom"})
VALID_OAUTH_ENGINE_KINDS: frozenset[str] = frozenset({"claude_code", "codex", "acp"})

_STATE_NAMESPACE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


@dataclass(frozen=True, slots=True)
class ProtocolRouteSpec:
    """Wire protocol routing metadata mapping protocols to supported agent engines."""

    protocol: WireProtocol
    default_engine_kind: EngineKind
    supported_engine_kinds: tuple[EngineKind, ...]


PROTOCOL_ROUTES: dict[WireProtocol, ProtocolRouteSpec] = {
    "anthropic": ProtocolRouteSpec(
        protocol="anthropic",
        default_engine_kind="claude_code",
        supported_engine_kinds=("claude_code", "pi"),
    ),
    "openai_responses": ProtocolRouteSpec(
        protocol="openai_responses",
        default_engine_kind="codex",
        supported_engine_kinds=("codex", "pi"),
    ),
    "openai_chat": ProtocolRouteSpec(
        protocol="openai_chat",
        default_engine_kind="pi",
        supported_engine_kinds=("pi",),
    ),
    "gemini": ProtocolRouteSpec(
        protocol="gemini",
        default_engine_kind="pi",
        supported_engine_kinds=("pi",),
    ),
}

DEFAULT_ENGINE_FOR_PROTOCOL: dict[WireProtocol, EngineKind] = {
    proto: spec.default_engine_kind for proto, spec in PROTOCOL_ROUTES.items()
}


def validate_state_namespace(namespace: str) -> str:
    """Validate an opaque native CLI state directory namespace (prevents traversal and cross-type collisions)."""
    cleaned = namespace.strip()
    if not _STATE_NAMESPACE_RE.fullmatch(cleaned):
        raise ValueError(f"invalid agent state namespace: {namespace!r}")
    return cleaned


def state_namespace_for_credential(credential_type: AgentCredentialType, credential_id: int) -> str:
    prefix = "cred-b" if credential_type == "builtin" else "cred-c"
    return validate_state_namespace(f"{prefix}-{credential_id}")


def normalize_auth_mode(raw: str | None, *, default: AuthMode = "oauth") -> AuthMode:
    if raw is None or not raw.strip():
        return default
    cleaned = raw.strip().lower()
    if cleaned not in VALID_AUTH_MODES:
        raise ValueError(f"invalid auth_mode: {raw!r}")
    return cast(AuthMode, cleaned)


def normalize_billing_mode(
    raw: str | None,
    *,
    auth_mode: AuthMode = "oauth",
) -> BillingMode:
    if raw is None or not raw.strip():
        return "subscription" if auth_mode in ("oauth", "local_acp") else "metered"
    cleaned = raw.strip().lower()
    if cleaned not in VALID_BILLING_MODES:
        raise ValueError(f"invalid billing_mode: {raw!r}")
    return cast(BillingMode, cleaned)


def normalize_wire_protocol(raw: str | None, *, default: WireProtocol = "anthropic") -> WireProtocol:
    if raw is None or not raw.strip():
        return default
    cleaned = raw.strip().lower()
    if cleaned not in PROTOCOL_ROUTES:
        raise ValueError(f"invalid protocol: {raw!r}")
    return cast(WireProtocol, cleaned)


def available_engines_for_protocol(
    protocol: WireProtocol,
    enabled_drivers: Collection[str] | None = None,
) -> tuple[EngineKind, ...]:
    spec = PROTOCOL_ROUTES[protocol]
    if enabled_drivers is None:
        return spec.supported_engine_kinds
    return tuple(ek for ek in spec.supported_engine_kinds if ek in enabled_drivers)


def resolve_engine_for_direct_connection(
    *,
    auth_mode: AuthMode,
    engine_kind: str | None = None,
) -> EngineKind:
    """Resolve the engine kind for an ``oauth`` or ``local_acp`` direct connection."""
    if auth_mode == "local_acp":
        chosen = (engine_kind or "acp").strip().lower()
        if chosen != "acp":
            raise ValueError(f"local_acp connections must use engine_kind='acp', got {engine_kind!r}")
        return "acp"

    chosen = (engine_kind or "claude_code").strip().lower()
    if chosen not in VALID_OAUTH_ENGINE_KINDS and chosen != "fake":
        raise ValueError(f"invalid oauth engine_kind: {engine_kind!r}")
    return cast(EngineKind, chosen)


def resolve_engine_for_protocol(
    *,
    protocol: str,
    engine_kind: str | None = None,
    enabled_drivers: Collection[str] | None = None,
) -> tuple[WireProtocol, EngineKind]:
    """Validate and resolve ``(wire_protocol, engine_kind)`` for an API provider route."""
    resolved_protocol = normalize_wire_protocol(protocol)
    supported = available_engines_for_protocol(resolved_protocol, enabled_drivers)
    if not supported:
        raise ValueError(f"no enabled engine supports protocol {resolved_protocol!r}")
    if not engine_kind or not engine_kind.strip():
        return resolved_protocol, supported[0]
    chosen = engine_kind.strip().lower()
    if chosen not in supported:
        raise ValueError(f"protocol {resolved_protocol!r} does not support engine {chosen!r}")
    return resolved_protocol, cast(EngineKind, chosen)


__all__ = [
    "DEFAULT_ENGINE_FOR_PROTOCOL",
    "PROTOCOL_ROUTES",
    "VALID_AUTH_MODES",
    "VALID_BILLING_MODES",
    "VALID_CREDENTIAL_TYPES",
    "VALID_OAUTH_ENGINE_KINDS",
    "VALID_SOURCE_KINDS",
    "VALID_WIRE_PROTOCOLS",
    "AgentCredentialType",
    "AgentSourceKind",
    "AuthMode",
    "BillingMode",
    "EngineKind",
    "ProtocolRouteSpec",
    "WireProtocol",
    "available_engines_for_protocol",
    "normalize_auth_mode",
    "normalize_billing_mode",
    "normalize_wire_protocol",
    "resolve_engine_for_direct_connection",
    "resolve_engine_for_protocol",
    "state_namespace_for_credential",
    "validate_state_namespace",
]
