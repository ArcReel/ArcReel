"""Eligibility shared by the worker's capacity table and the CLI adapter."""

from lib.agent.acp_registry import is_antigravity_preset_id
from lib.db.models.agent import Agent


def supports_codex_images(agent: Agent) -> bool:
    return (
        agent.engine_kind == "codex"
        and agent.source_kind == "oauth"
        and agent.billing_mode == "subscription"
        and (agent.plan_tier or "").strip().lower() != "free"
    )


def supports_antigravity_images(agent: Agent) -> bool:
    return (
        agent.engine_kind == "acp"
        and agent.source_kind == "oauth"
        and agent.billing_mode == "subscription"
        and is_antigravity_preset_id(agent.preset_id)
    )


def supports_agent_images(agent: Agent) -> bool:
    return supports_codex_images(agent) or supports_antigravity_images(agent)
