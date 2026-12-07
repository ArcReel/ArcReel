"""Agent engine kinds, auth/billing modes, and wire-protocol routing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, cast

EngineKind = Literal["claude_code", "codex", "acp", "pi", "fake", "legacy_sdk"]
AuthMode = Literal["subscription", "api_key"]
BillingMode = Literal["metered", "subscription"]
WireProtocol = Literal["anthropic", "openai_responses", "openai_chat", "gemini"]

VALID_AUTH_MODES: frozenset[str] = frozenset({"subscription", "api_key"})
VALID_BILLING_MODES: frozenset[str] = frozenset({"metered", "subscription"})
VALID_WIRE_PROTOCOLS: tuple[WireProtocol, ...] = (
    "anthropic",
    "openai_responses",
    "openai_chat",
    "gemini",
)


@dataclass(frozen=True, slots=True)
class ProtocolRouteSpec:
    """Wire protocol routing metadata exposed to the connection configuration UI."""

    protocol: WireProtocol
    default_engine_kind: EngineKind
    supported_engine_kinds: tuple[EngineKind, ...]
    supports_presets: bool


PROTOCOL_ROUTES: dict[WireProtocol, ProtocolRouteSpec] = {
    "anthropic": ProtocolRouteSpec(
        protocol="anthropic",
        default_engine_kind="claude_code",
        supported_engine_kinds=("claude_code",),
        supports_presets=True,
    ),
    "openai_responses": ProtocolRouteSpec(
        protocol="openai_responses",
        default_engine_kind="codex",
        supported_engine_kinds=("codex", "pi"),
        supports_presets=False,
    ),
    "openai_chat": ProtocolRouteSpec(
        protocol="openai_chat",
        default_engine_kind="pi",
        supported_engine_kinds=("pi",),
        supports_presets=False,
    ),
    "gemini": ProtocolRouteSpec(
        protocol="gemini",
        default_engine_kind="pi",
        supported_engine_kinds=("pi",),
        supports_presets=False,
    ),
}

DEFAULT_ENGINE_FOR_PROTOCOL: dict[WireProtocol, EngineKind] = {
    proto: spec.default_engine_kind for proto, spec in PROTOCOL_ROUTES.items()
}


def normalize_auth_mode(raw: str | None, *, default: AuthMode = "api_key") -> AuthMode:
    if raw is None:
        return default
    cleaned = raw.strip().lower()
    if cleaned not in VALID_AUTH_MODES:
        raise ValueError(f"invalid auth_mode: {raw!r}")
    return cast(AuthMode, cleaned)


def normalize_billing_mode(
    raw: str | None,
    *,
    auth_mode: AuthMode = "api_key",
) -> BillingMode:
    if raw is None or not raw.strip():
        return "subscription" if auth_mode == "subscription" else "metered"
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


def resolve_engine_for_connection(
    *,
    auth_mode: AuthMode,
    protocol: str | None = None,
    engine_kind: str | None = None,
) -> tuple[EngineKind, bool]:
    """Resolve ``(engine_kind, engine_override)`` from auth mode, wire protocol, and optional override."""
    if auth_mode == "subscription":
        chosen = (engine_kind or "claude_code").strip().lower()
        if chosen not in {"claude_code", "codex", "acp", "pi", "fake"}:
            raise ValueError(f"invalid engine_kind: {engine_kind!r}")
        return cast(EngineKind, chosen), False

    resolved_protocol = normalize_wire_protocol(protocol, default="anthropic")
    default_engine = DEFAULT_ENGINE_FOR_PROTOCOL[resolved_protocol]
    if not engine_kind or not engine_kind.strip():
        return default_engine, False
    chosen = engine_kind.strip().lower()
    if chosen not in PROTOCOL_ROUTES[resolved_protocol].supported_engine_kinds:
        raise ValueError(f"protocol {resolved_protocol!r} does not support engine {chosen!r}")
    return cast(EngineKind, chosen), chosen != default_engine


__all__ = [
    "DEFAULT_ENGINE_FOR_PROTOCOL",
    "PROTOCOL_ROUTES",
    "VALID_AUTH_MODES",
    "VALID_BILLING_MODES",
    "VALID_WIRE_PROTOCOLS",
    "AuthMode",
    "BillingMode",
    "EngineKind",
    "ProtocolRouteSpec",
    "WireProtocol",
    "normalize_auth_mode",
    "normalize_billing_mode",
    "normalize_wire_protocol",
    "resolve_engine_for_connection",
]
