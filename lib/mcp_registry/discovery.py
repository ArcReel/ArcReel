"""Read-only discovery of MCP servers configured in local agent CLIs (never mutates external files)."""

from __future__ import annotations

import json
import logging
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from lib.mcp_registry.credentials import protect_launch_credentials
from lib.mcp_registry.models import (
    MCP_SERVER_NAME_RE,
    RESERVED_MCP_SERVER_NAMES,
    McpTransport,
    is_blocked_third_party_env_var,
    looks_like_hardcoded_secret,
)

logger = logging.getLogger(__name__)

CliDiscoverySource = Literal["claude_code", "codex", "antigravity"]


@dataclass(frozen=True, slots=True)
class DiscoveredMcpServer:
    """Sanitized MCP server candidate discovered read-only from an external CLI config."""

    source_cli: CliDiscoverySource
    source_path: str
    name: str
    transport: McpTransport
    enabled: bool = True
    command: str | None = None
    args: tuple[str, ...] = ()
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    stripped_secret_keys: tuple[str, ...] = ()
    launch_secret_keys: tuple[str, ...] = ()
    oauth_enabled: bool = False
    oauth_client_id: str | None = None
    oauth_authorization_url: str | None = None
    oauth_token_url: str | None = None
    oauth_scopes: tuple[str, ...] = ()


def _sanitize_key_values(
    raw: Any,
    *,
    kind: Literal["env", "header"],
) -> tuple[dict[str, str], list[str]]:
    if not isinstance(raw, dict):
        return {}, []
    clean: dict[str, str] = {}
    stripped: list[str] = []
    for raw_k, raw_v in raw.items():
        key = str(raw_k).strip()
        if not key:
            continue
        if kind == "env" and is_blocked_third_party_env_var(key):
            stripped.append(key)
            continue
        val = "" if raw_v is None else str(raw_v)
        if looks_like_hardcoded_secret(key, val, kind=kind):
            stripped.append(key)
        else:
            clean[key] = val
    return clean, stripped


def _extract_server_entry(
    *,
    source_cli: CliDiscoverySource,
    source_path: Path,
    raw_name: str,
    raw_cfg: Any,
) -> DiscoveredMcpServer | None:
    if not isinstance(raw_cfg, dict):
        return None
    name = raw_name.strip()
    if not name or not MCP_SERVER_NAME_RE.fullmatch(name):
        return None
    if name.lower() in RESERVED_MCP_SERVER_NAMES:
        return None

    raw_url = raw_cfg.get("url") or raw_cfg.get("serverUrl") or raw_cfg.get("httpUrl")
    raw_cmd = raw_cfg.get("command")
    raw_type = str(raw_cfg.get("type") or raw_cfg.get("transport") or "").strip().lower()

    if raw_type == "sse":
        return None
    transport: McpTransport
    if raw_type in {"http", "streamable-http", "streamable_http"} or (
        isinstance(raw_url, str) and raw_url.strip() and not raw_cmd
    ):
        transport = "http"
    elif isinstance(raw_cmd, str) and raw_cmd.strip():
        transport = "stdio"
    else:
        return None

    stripped_keys: list[str] = []
    env_clean, env_stripped = _sanitize_key_values(raw_cfg.get("env"), kind="env")
    stripped_keys.extend(env_stripped)

    headers_clean, hdr_stripped = _sanitize_key_values(
        raw_cfg.get("headers") or raw_cfg.get("http_headers"), kind="header"
    )
    stripped_keys.extend(hdr_stripped)

    raw_env_http_headers = raw_cfg.get("env_http_headers")
    if isinstance(raw_env_http_headers, dict):
        for hdr_name, env_var_name in raw_env_http_headers.items():
            h = str(hdr_name).strip()
            e = str(env_var_name).strip()
            if h and e and not is_blocked_third_party_env_var(e):
                headers_clean[h] = f"${{{e}}}"

    bearer_env_var = raw_cfg.get("bearer_token_env_var")
    if isinstance(bearer_env_var, str) and bearer_env_var.strip():
        ev = bearer_env_var.strip()
        if not is_blocked_third_party_env_var(ev):
            headers_clean.setdefault("Authorization", f"Bearer ${{{ev}}}")

    raw_oauth = raw_cfg.get("oauth")
    oauth_enabled = False
    oauth_client_id: str | None = None
    oauth_auth_url: str | None = None
    oauth_token_url: str | None = None
    oauth_scopes: list[str] = []
    if isinstance(raw_oauth, dict):
        oauth_enabled = True
        if isinstance(raw_oauth.get("clientId") or raw_oauth.get("client_id"), str):
            oauth_client_id = str(raw_oauth.get("clientId") or raw_oauth.get("client_id")).strip() or None
        if raw_oauth.get("clientSecret") or raw_oauth.get("client_secret"):
            stripped_keys.append("oauth_client_secret")
        if isinstance(raw_oauth.get("authorizationUrl") or raw_oauth.get("authorization_url"), str):
            oauth_auth_url = (
                str(raw_oauth.get("authorizationUrl") or raw_oauth.get("authorization_url")).strip() or None
            )
        if isinstance(raw_oauth.get("tokenUrl") or raw_oauth.get("token_url"), str):
            oauth_token_url = str(raw_oauth.get("tokenUrl") or raw_oauth.get("token_url")).strip() or None
        raw_scopes = raw_oauth.get("scopes")
        if isinstance(raw_scopes, list):
            oauth_scopes = [str(s).strip() for s in raw_scopes if str(s).strip()]

    if transport == "http":
        url_str = str(raw_url or "").strip()
        if not url_str:
            return None
        try:
            parsed = urlsplit(url_str)
        except ValueError:
            return None
        if "@" in parsed.netloc:
            url_str = parsed._replace(netloc=parsed.netloc.rsplit("@", 1)[-1]).geturl()
        _, url_str, launch_secrets = protect_launch_credentials((), url_str, reserved=(*headers_clean, *stripped_keys))
        stripped_keys.extend(launch_secrets)
        return DiscoveredMcpServer(
            source_cli=source_cli,
            source_path=str(source_path),
            name=name,
            transport="http",
            enabled=raw_cfg.get("enabled") is not False,
            url=url_str,
            headers=headers_clean,
            stripped_secret_keys=tuple(dict.fromkeys(stripped_keys)),
            launch_secret_keys=tuple(launch_secrets),
            oauth_enabled=oauth_enabled,
            oauth_client_id=oauth_client_id,
            oauth_authorization_url=oauth_auth_url,
            oauth_token_url=oauth_token_url,
            oauth_scopes=tuple(oauth_scopes),
        )

    raw_args = raw_cfg.get("args")
    args = tuple(str(a) for a in raw_args) if isinstance(raw_args, list) else ()
    protected_args, _, launch_secrets = protect_launch_credentials(args, None, reserved=(*env_clean, *stripped_keys))
    stripped_keys.extend(launch_secrets)
    raw_cwd = raw_cfg.get("cwd")
    cwd = str(raw_cwd).strip() if isinstance(raw_cwd, str) and raw_cwd.strip() else None
    return DiscoveredMcpServer(
        source_cli=source_cli,
        source_path=str(source_path),
        name=name,
        transport="stdio",
        command=str(raw_cmd).strip(),
        args=tuple(protected_args),
        enabled=raw_cfg.get("enabled") is not False,
        cwd=cwd,
        env=env_clean,
        stripped_secret_keys=tuple(dict.fromkeys(stripped_keys)),
        launch_secret_keys=tuple(launch_secrets),
    )


def _read_json_mcp_servers(path: Path, source_cli: CliDiscoverySource) -> list[DiscoveredMcpServer]:
    if not path.is_file():
        return []
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        logger.debug("Skipping unreadable JSON MCP config: %s", path)
        return []
    if not isinstance(data, dict):
        return []

    found: list[DiscoveredMcpServer] = []
    seen_names: set[str] = set()

    def _collect(mapping: Any) -> None:
        if not isinstance(mapping, dict):
            return
        for name, cfg in mapping.items():
            key = str(name).strip()
            if key in seen_names:
                continue
            item = _extract_server_entry(source_cli=source_cli, source_path=path, raw_name=key, raw_cfg=cfg)
            if item is not None:
                seen_names.add(key)
                found.append(item)

    _collect(data.get("mcpServers"))
    return found


def _read_codex_toml_mcp_servers(path: Path) -> list[DiscoveredMcpServer]:
    if not path.is_file():
        return []
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except Exception:
        logger.debug("Skipping unreadable Codex TOML config: %s", path)
        return []
    raw_servers = data.get("mcp_servers")
    if not isinstance(raw_servers, dict):
        return []

    found: list[DiscoveredMcpServer] = []
    for name, cfg in raw_servers.items():
        item = _extract_server_entry(source_cli="codex", source_path=path, raw_name=str(name), raw_cfg=cfg)
        if item is not None:
            found.append(item)
    return found


def discover_local_cli_mcp_servers(*, home_dir: Path | None = None) -> list[DiscoveredMcpServer]:
    """Read-only discovery of MCP server configs across Claude Code, Codex, and Antigravity."""
    home = (home_dir or Path.home()).expanduser()
    candidates: list[DiscoveredMcpServer] = []
    seen_per_cli: set[tuple[str, str]] = set()

    def _extend(items: list[DiscoveredMcpServer]) -> None:
        for item in items:
            key = (item.source_cli, item.name)
            if key in seen_per_cli:
                continue
            seen_per_cli.add(key)
            candidates.append(item)

    _extend(_read_json_mcp_servers(home / ".claude.json", "claude_code"))
    _extend(_read_json_mcp_servers(home / ".claude" / "settings.json", "claude_code"))
    _extend(_read_codex_toml_mcp_servers(home / ".codex" / "config.toml"))
    _extend(_read_json_mcp_servers(home / ".gemini" / "antigravity" / "mcp_config.json", "antigravity"))
    _extend(_read_json_mcp_servers(home / ".config" / "antigravity" / "mcp_config.json", "antigravity"))
    _extend(_read_json_mcp_servers(home / ".gemini" / "settings.json", "antigravity"))

    return sorted(candidates, key=lambda item: (item.source_cli, item.name))


__all__ = [
    "CliDiscoverySource",
    "DiscoveredMcpServer",
    "discover_local_cli_mcp_servers",
]
