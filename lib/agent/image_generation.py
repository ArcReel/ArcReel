"""Eligibility shared by the worker's capacity table and the CLI adapter."""

from lib.db.models.agent import Agent


def supports_codex_images(agent: Agent) -> bool:
    return (
        agent.engine_kind == "codex"
        and agent.source_kind == "oauth"
        and agent.billing_mode == "subscription"
        and (agent.plan_tier or "").strip().lower() != "free"
    )
