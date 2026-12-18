"""Denylist subprocess environment builders for agent CLIs and third-party MCP servers."""

import os
from collections.abc import Mapping

from lib.agent.cli_lifecycle import cli_search_path
from lib.config.env_keys import is_secret_env_name
from lib.mcp_registry.models import is_blocked_third_party_env_var


def _is_blocked_host_env(key: str) -> bool:
    return is_blocked_third_party_env_var(key) or is_secret_env_name(key)


def build_sanitized_host_env(host_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Inherit the host environment while stripping ArcReel internal tokens and provider secrets."""
    source = host_env if host_env is not None else os.environ
    return {k: v for k, v in source.items() if not _is_blocked_host_env(k)}


def build_agent_cli_env() -> dict[str, str]:
    """Build the sanitized subprocess environment shared by every agent engine CLI."""
    env = build_sanitized_host_env()
    if path := cli_search_path():
        env["PATH"] = path
    return env


def build_claude_cli_env() -> dict[str, str]:
    return build_agent_cli_env()


def build_third_party_mcp_env(
    configured_env: Mapping[str, str] | None = None,
    *,
    host_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build a sanitized subprocess env for a user-configured third-party stdio MCP server.

    Strips ``ARCREEL_*`` internal tokens, host DB/auth secrets, and media provider secrets,
    then overlays explicit user-configured MCP server variables.
    """
    env = build_sanitized_host_env(host_env)
    env.pop("SSH_AUTH_SOCK", None)
    for raw_k, raw_v in (configured_env or {}).items():
        key = str(raw_k).strip()
        if not key or is_blocked_third_party_env_var(key):
            continue
        env[key] = str(raw_v)
    return env


__all__ = [
    "build_agent_cli_env",
    "build_claude_cli_env",
    "build_sanitized_host_env",
    "build_third_party_mcp_env",
]
