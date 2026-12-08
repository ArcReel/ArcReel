"""Agent upstream API binding, subprocess Anthropic env synthesis, and turn pricing snapshot."""

from dataclasses import dataclass
from typing import Literal

from arcreel_catalog_core import normalize_model_name
from lib.agent.protocols import AgentCredentialType, BillingMode, WireProtocol, validate_state_namespace
from lib.backends.providers import PROVIDER_ANTHROPIC
from lib.catalog import query as catalog
from lib.config.url_utils import OFFICIAL_ANTHROPIC_BASE_URL


@dataclass(frozen=True, slots=True)
class UpstreamApiBinding:
    """Resolved unified API provider credential snapshot handed to an engine driver."""

    provider_id: str
    credential_type: AgentCredentialType
    credential_id: int
    wire_protocol: WireProtocol
    base_url: str
    api_key: str
    billing_mode: BillingMode
    state_namespace: str

    def __post_init__(self) -> None:
        validate_state_namespace(self.state_namespace)

    @property
    def is_official_anthropic(self) -> bool:
        """Official builtin Anthropic channel without custom proxy override uses Claude's native sub-model routing."""
        if self.credential_type != "builtin" or self.provider_id != PROVIDER_ANTHROPIC:
            return False
        normalized = self.base_url.strip().rstrip("/")
        return not normalized or normalized == OFFICIAL_ANTHROPIC_BASE_URL


@dataclass(frozen=True, slots=True)
class AgentPricing:
    """Turn-level pricing snapshot frozen on session start / switch."""

    provider_id: str | None = None
    source_kind: Literal["builtin", "custom", "direct"] = "direct"
    model: str | None = None
    multiplier: float = 1.0
    model_multiplier: float = 1.0
    entry_binding: str | None = None
    billing_mode: BillingMode = "metered"

    def matches_model(self, model: str | None) -> bool:
        if model is None or self.model is None:
            return True
        if normalize_model_name(model) == normalize_model_name(self.model):
            return True
        reported_entry = catalog.find_entry(model, media_type="text")
        if reported_entry is None:
            return False
        primary_entry = catalog.find_entry(
            self.model,
            media_type="text",
            binding=catalog.binding_key(self.entry_binding, "text"),
        )
        return primary_entry is not None and reported_entry.key == primary_entry.key

    def entry_binding_for(self, model: str | None = None) -> str | None:
        if self.entry_binding is None:
            return None
        return self.entry_binding if self.matches_model(model) else None

    def model_multiplier_for(self, model: str | None = None) -> float:
        return self.model_multiplier if self.matches_model(model) else 1.0


def build_anthropic_env(binding: UpstreamApiBinding, model: str | None) -> dict[str, str]:
    """Build Anthropic CLI subprocess env for a unified provider binding.

    Third-party Claude-compatible routes automatically align ``ANTHROPIC_DEFAULT_{HAIKU,SONNET,OPUS}_MODEL``
    and ``CLAUDE_CODE_SUBAGENT_MODEL`` to the session's main model so sub-calls never hit unmapped Anthropic IDs.
    Official builtin ``anthropic`` leaves those sub-slots unset to use engine default routing.
    """
    env: dict[str, str] = {}
    api_key = binding.api_key.strip()
    if api_key:
        env["ANTHROPIC_API_KEY"] = api_key
    base_url = binding.base_url.strip()
    if base_url:
        env["ANTHROPIC_BASE_URL"] = base_url
    cleaned_model = (model or "").strip()
    if cleaned_model:
        env["ANTHROPIC_MODEL"] = cleaned_model
        if not binding.is_official_anthropic:
            env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = cleaned_model
            env["ANTHROPIC_DEFAULT_SONNET_MODEL"] = cleaned_model
            env["ANTHROPIC_DEFAULT_OPUS_MODEL"] = cleaned_model
            env["CLAUDE_CODE_SUBAGENT_MODEL"] = cleaned_model
    return env


__all__ = [
    "AgentPricing",
    "UpstreamApiBinding",
    "build_anthropic_env",
]
