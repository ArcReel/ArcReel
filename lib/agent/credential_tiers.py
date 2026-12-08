"""Model tier routing and pricing snapshot for agent connections."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast

from arcreel_catalog_core import normalize_model_name
from lib.catalog import query as catalog

if TYPE_CHECKING:
    from lib.agent.protocols import BillingMode
    from lib.db.models.agent_connection import AgentConnection

Tier = Literal["model", "haiku", "sonnet", "opus", "subagent"]

TIERS: tuple[Tier, ...] = ("model", "haiku", "sonnet", "opus", "subagent")

OFFICIAL_PRESET_ID = "anthropic-official"

_CONNECTION_FIELDS: Mapping[Tier, str] = {
    "model": "model",
    "haiku": "haiku_model",
    "sonnet": "sonnet_model",
    "opus": "opus_model",
    "subagent": "subagent_model",
}

TIER_SETTING_KEYS: Mapping[Tier, str] = {
    "model": "anthropic_model",
    "haiku": "anthropic_default_haiku_model",
    "sonnet": "anthropic_default_sonnet_model",
    "opus": "anthropic_default_opus_model",
    "subagent": "claude_code_subagent_model",
}


def tier_models(connection: AgentConnection, settings: Mapping[str, str]) -> dict[Tier, str]:
    """Effective model name for each routing tier; empty string defers to the engine default.

    Subscription connections and official Anthropic presets leave blank tiers for the CLI to route.
    Third-party API key connections fill blank routing tiers with the main model so the CLI does
    not fall back to default Claude model names.
    """
    is_subscription = connection.auth_mode == "subscription"
    names: dict[Tier, str] = {
        tier: (
            getattr(connection, field) or ("" if is_subscription else settings.get(TIER_SETTING_KEYS[tier], "").strip())
        )
        for tier, field in _CONNECTION_FIELDS.items()
    }
    main_model = names["model"]
    if main_model and not is_subscription and connection.preset_id != OFFICIAL_PRESET_ID:
        for tier in TIERS[1:]:
            if not names[tier]:
                names[tier] = main_model
    return names


_TIER_ENV_KEYS: Mapping[Tier, str] = {
    "model": "ANTHROPIC_MODEL",
    "haiku": "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "sonnet": "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "opus": "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "subagent": "CLAUDE_CODE_SUBAGENT_MODEL",
}


def build_anthropic_env(connection: AgentConnection, settings: Mapping[str, str]) -> dict[str, str]:
    """Build Anthropic API environment variables for an ``api_key`` connection."""
    env: dict[str, str] = {}
    if connection.api_key:
        env["ANTHROPIC_API_KEY"] = connection.api_key
    if connection.base_url:
        env["ANTHROPIC_BASE_URL"] = connection.base_url
    for tier, model_name in tier_models(connection, settings).items():
        if model_name:
            env[_TIER_ENV_KEYS[tier]] = model_name
    return env


@dataclass(frozen=True)
class AgentPricing:
    """Billing basis captured when a session connects to an agent connection."""

    connection_id: int | None = None
    billing_mode: BillingMode = "metered"
    multiplier: float = 1.0
    tier_bindings: tuple[tuple[str, str], ...] = ()

    def entry_binding_for(self, model: str) -> str | None:
        target = normalize_model_name(model)
        return next((ref for name, ref in self.tier_bindings if normalize_model_name(name) == target), None)


def agent_pricing(connection: AgentConnection, settings: Mapping[str, str]) -> AgentPricing:
    """Capture pricing and billing-mode snapshot from an agent connection."""
    bindings = connection.tier_bindings or {}
    names = tier_models(connection, settings)
    billing_mode: BillingMode = (
        cast("BillingMode", connection.billing_mode)
        if connection.billing_mode in ("metered", "subscription")
        else "metered"
    )
    return AgentPricing(
        connection_id=connection.id,
        billing_mode=billing_mode,
        multiplier=connection.multiplier,
        tier_bindings=tuple((names[tier], ref) for tier in TIERS if (ref := bindings.get(tier)) and names[tier]),
    )


@dataclass(frozen=True)
class TierStatus:
    """Live catalog pricing resolution status for one routing tier."""

    tier: Tier
    model_name: str | None
    entry_display_name: str | None
    manually_bound: bool
    binding_stale: bool
    priced: bool


def tier_statuses(connection: AgentConnection, settings: Mapping[str, str]) -> list[TierStatus]:
    bindings = connection.tier_bindings or {}
    statuses: list[TierStatus] = []
    for tier, name in tier_models(connection, settings).items():
        ref = bindings.get(tier)
        bound = catalog.find_bound_entry(ref, "text") if ref else None
        stale = bool(ref) and bound is None
        if not name:
            statuses.append(
                TierStatus(tier, None, None, manually_bound=bound is not None, binding_stale=stale, priced=False)
            )
            continue
        entry = bound or catalog.find_entry(name, media_type="text")
        statuses.append(
            TierStatus(
                tier,
                name,
                entry.display_name if entry is not None else None,
                manually_bound=bound is not None,
                binding_stale=stale,
                priced=entry is not None and entry.price is not None and entry.price.is_priceable,
            )
        )
    return statuses
