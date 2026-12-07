"""Explicit allowlist subprocess environment builders for agent CLIs and third-party MCP servers."""

from __future__ import annotations

import os
from collections.abc import Mapping

from lib.agent.cli_lifecycle import cli_search_path
from lib.config.env_keys import is_secret_env_name
from lib.mcp_registry.models import BLOCKED_THIRD_PARTY_MCP_ENV_VARS, is_blocked_third_party_env_var

CLI_ENV_ALLOWLIST: frozenset[str] = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "TERM",
        "COLORTERM",
        "TMPDIR",
        "TEMP",
        "TMP",
        "TZ",
        "PWD",
        "SHLVL",
        "LANG",
        "LANGUAGE",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "XDG_STATE_HOME",
        "XDG_RUNTIME_DIR",
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "DBUS_SESSION_BUS_ADDRESS",
        "SSH_AUTH_SOCK",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "SYSTEMROOT",
        "COMSPEC",
        "PATHEXT",
        "WINDIR",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "NODE_EXTRA_CA_CERTS",
        "NODE_OPTIONS",
        "NO_COLOR",
        "FORCE_COLOR",
        "HOMEBREW_PREFIX",
        "PNPM_HOME",
        "BUN_INSTALL",
        "NVM_DIR",
        "VOLTA_HOME",
    }
)

CLI_ENV_ALLOWLIST_PREFIXES: tuple[str, ...] = ("LC_",)


def _is_allowlisted_host_env(key: str) -> bool:
    if key in BLOCKED_THIRD_PARTY_MCP_ENV_VARS or is_secret_env_name(key):
        return False
    if key in CLI_ENV_ALLOWLIST:
        return True
    return any(key.startswith(prefix) for prefix in CLI_ENV_ALLOWLIST_PREFIXES)


def build_allowlisted_base_env(host_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Build a minimal subprocess base env using strict allowlist inheritance."""
    source = host_env if host_env is not None else os.environ
    return {k: v for k, v in source.items() if _is_allowlisted_host_env(k)}


def build_claude_cli_env() -> dict[str, str]:
    env = build_allowlisted_base_env()
    if path := cli_search_path():
        env["PATH"] = path
    key = "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"
    if key in os.environ:
        env[key] = os.environ[key]
    return env


def build_acp_cli_env() -> dict[str, str]:
    """Build an allowlisted subprocess environment for ACP / Antigravity agents."""
    env = build_allowlisted_base_env()
    if path := cli_search_path():
        env["PATH"] = path
    return env


def build_codex_cli_env() -> dict[str, str]:
    env = build_allowlisted_base_env()
    if path := cli_search_path():
        env["PATH"] = path
    return env


def build_pi_cli_env() -> dict[str, str]:
    env = build_allowlisted_base_env()
    if path := cli_search_path():
        env["PATH"] = path
    return env


def build_third_party_mcp_env(
    configured_env: Mapping[str, str] | None = None,
    *,
    host_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build an isolated subprocess env for a user-configured third-party stdio MCP server.

    Strictly excludes ``ARCREEL_API_TOKEN``, internal ``ARCREEL_*`` tokens, host DB/auth secrets,
    and all media provider secrets.
    """
    env = build_allowlisted_base_env(host_env)
    env.pop("SSH_AUTH_SOCK", None)
    for raw_k, raw_v in (configured_env or {}).items():
        key = str(raw_k).strip()
        if not key or is_blocked_third_party_env_var(key):
            continue
        env[key] = str(raw_v)
    return env


__all__ = [
    "CLI_ENV_ALLOWLIST",
    "CLI_ENV_ALLOWLIST_PREFIXES",
    "build_acp_cli_env",
    "build_allowlisted_base_env",
    "build_claude_cli_env",
    "build_codex_cli_env",
    "build_pi_cli_env",
    "build_third_party_mcp_env",
]
