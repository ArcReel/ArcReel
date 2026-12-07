"""Unified MCP service registry models, secret classification, variable expansion, and 3-layer merging."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from lib.config.env_keys import (
    ANTHROPIC_ENV_KEYS,
    OTHER_PROVIDER_ENV_KEYS,
    PROVIDER_SECRET_KEYS,
    is_secret_env_name,
)
from lib.db.models.mcp_server import McpServer
from lib.infra.secret_store import SECRET_ENCRYPTION_KEY_ENV, SecretStore

McpScope = Literal["instance", "project", "session"]
McpTransport = Literal["stdio", "http"]
McpOverrideMode = Literal["define", "toggle"]
McpOAuthRelayMode = Literal["direct", "reverse_relay"]

VALID_MCP_SCOPES: frozenset[str] = frozenset({"instance", "project", "session"})
VALID_MCP_TRANSPORTS: frozenset[str] = frozenset({"stdio", "http"})
VALID_MCP_OVERRIDE_MODES: frozenset[str] = frozenset({"define", "toggle"})
VALID_MCP_OAUTH_RELAY_MODES: frozenset[str] = frozenset({"direct", "reverse_relay"})

RESERVED_MCP_SERVER_NAMES: frozenset[str] = frozenset({"arcreel"})
MCP_SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
ENV_VAR_TOKEN_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^{}]*))?\}")
PURE_ENV_VAR_REF_RE = re.compile(r"^\$\{[A-Za-z_][A-Za-z0-9_]*\}$")

ARCREEL_INTERNAL_BLOCKED_ENV_VARS: frozenset[str] = frozenset(
    {
        "ARCREEL_API_TOKEN",
        "ARCREEL_EMBEDDED_AGENT",
        "ARCREEL_API_BASE",
        "ARCREEL_SESSION_MCP_TOKEN",
        "ARCREEL_UPSTREAM_API_KEY",
        "ARCREEL_UPSTREAM_BASE_URL",
        "ARCREEL_DATA_DIR",
        SECRET_ENCRYPTION_KEY_ENV,
        "AUTH_PASSWORD",
        "AUTH_USERNAME",
        "AUTH_TOKEN_SECRET",
        "AUTH_ENABLED",
        "DATABASE_URL",
        "POSTGRES_PASSWORD",
        "CLAUDE_CONFIG_DIR",
        "CLAUDECODE",
        "CLAUDE_CODE_ENTRYPOINT",
    }
)

BLOCKED_THIRD_PARTY_MCP_ENV_VARS: frozenset[str] = (
    ARCREEL_INTERNAL_BLOCKED_ENV_VARS
    | PROVIDER_SECRET_KEYS
    | frozenset(ANTHROPIC_ENV_KEYS)
    | frozenset(OTHER_PROVIDER_ENV_KEYS)
)

_SENSITIVE_HEADER_NAMES: frozenset[str] = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-api-key",
        "api-key",
        "x-auth-token",
        "x-access-token",
        "cookie",
        "set-cookie",
    }
)

_SENSITIVE_KEY_SUBSTRINGS: tuple[str, ...] = (
    "SECRET",
    "TOKEN",
    "PASSWORD",
    "PASSWD",
    "PRIVATE_KEY",
    "API_KEY",
    "APIKEY",
    "AUTH",
    "CREDENTIAL",
    "BEARER",
)

_SECRET_VALUE_PREFIXES: tuple[str, ...] = (
    "Bearer ",
    "bearer ",
    "Basic ",
    "basic ",
    "sk-",
    "ghp_",
    "gho_",
    "ghu_",
    "ghs_",
    "github_pat_",
    "xoxb-",
    "xoxp-",
    "xoxa-",
    "AIza",
    "AKIA",
    "ASIA",
    "eyJ",
    "arc-",
    "arcreel-sess-",
)


class McpRegistryValidationError(ValueError):
    """Raised when an MCP server configuration violates registry validation rules."""


def normalize_mcp_server_name(raw: str) -> str:
    name = raw.strip()
    if not name or not MCP_SERVER_NAME_RE.fullmatch(name):
        raise McpRegistryValidationError(f"invalid MCP server name: {raw!r}")
    if name.lower() in RESERVED_MCP_SERVER_NAMES:
        raise McpRegistryValidationError(f"MCP server name {name!r} is reserved")
    return name


def normalize_scope(scope: str, scope_id: str | None) -> tuple[McpScope, str]:
    cleaned_scope = scope.strip().lower()
    if cleaned_scope not in VALID_MCP_SCOPES:
        raise McpRegistryValidationError(f"invalid scope: {scope!r}")
    cleaned_id = (scope_id or "").strip()
    if cleaned_scope == "instance":
        return "instance", ""
    if not cleaned_id:
        raise McpRegistryValidationError(f"scope_id is required for scope {cleaned_scope!r}")
    if cleaned_scope == "project":
        return "project", cleaned_id
    return "session", cleaned_id


def normalize_transport(transport: str) -> McpTransport:
    cleaned = transport.strip().lower()
    if cleaned in {"streamable-http", "streamable_http", "sse"}:
        cleaned = "http"
    if cleaned not in VALID_MCP_TRANSPORTS:
        raise McpRegistryValidationError(f"invalid transport: {transport!r}")
    return "stdio" if cleaned == "stdio" else "http"


def normalize_override_mode(mode: str | None) -> McpOverrideMode:
    cleaned = (mode or "define").strip().lower()
    if cleaned not in VALID_MCP_OVERRIDE_MODES:
        raise McpRegistryValidationError(f"invalid override_mode: {mode!r}")
    return "toggle" if cleaned == "toggle" else "define"


def normalize_oauth_relay_mode(mode: str | None) -> McpOAuthRelayMode:
    cleaned = (mode or "direct").strip().lower()
    if cleaned not in VALID_MCP_OAUTH_RELAY_MODES:
        raise McpRegistryValidationError(f"invalid oauth_relay_mode: {mode!r}")
    return "reverse_relay" if cleaned == "reverse_relay" else "direct"


def validate_http_url(url: str) -> str:
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise McpRegistryValidationError(f"invalid HTTP MCP URL: {url!r}")
    return cleaned


def is_env_var_reference(value: str) -> bool:
    stripped = value.strip()
    if not stripped:
        return False
    if PURE_ENV_VAR_REF_RE.fullmatch(stripped):
        return True
    if stripped.lower().startswith("bearer "):
        rest = stripped[7:].strip()
        return bool(PURE_ENV_VAR_REF_RE.fullmatch(rest))
    return False


def is_sensitive_env_key(key: str) -> bool:
    upper = key.strip().upper()
    if not upper:
        return False
    if is_secret_env_name(upper):
        return True
    return any(sub in upper for sub in _SENSITIVE_KEY_SUBSTRINGS)


def is_sensitive_header_name(name: str) -> bool:
    lower = name.strip().lower()
    if not lower:
        return False
    if lower in _SENSITIVE_HEADER_NAMES:
        return True
    upper = lower.upper().replace("-", "_")
    return any(sub in upper for sub in _SENSITIVE_KEY_SUBSTRINGS)


def looks_like_hardcoded_secret(key: str, value: str, *, kind: Literal["env", "header"]) -> bool:
    stripped = value.strip()
    if not stripped or is_env_var_reference(stripped):
        return False
    if kind == "header" and is_sensitive_header_name(key):
        return True
    if kind == "env" and is_sensitive_env_key(key):
        return True
    return any(stripped.startswith(prefix) for prefix in _SECRET_VALUE_PREFIXES)


def partition_plain_and_secret_mapping(
    plain_input: Mapping[str, str] | None,
    secret_input: Mapping[str, str] | None,
    *,
    kind: Literal["env", "header"],
) -> tuple[dict[str, str], dict[str, str]]:
    """Split user-provided key-value pairs so no hardcoded secret lands in plain config."""
    plain: dict[str, str] = {}
    secrets_map: dict[str, str] = {}
    for raw_k, raw_v in (plain_input or {}).items():
        k = str(raw_k).strip()
        if not k:
            continue
        v = str(raw_v)
        if looks_like_hardcoded_secret(k, v, kind=kind):
            secrets_map[k] = v
        else:
            plain[k] = v
    for raw_k, raw_v in (secret_input or {}).items():
        k = str(raw_k).strip()
        if not k:
            continue
        v = str(raw_v)
        if v == "":
            continue
        plain.pop(k, None)
        secrets_map[k] = v
    return plain, secrets_map


def is_blocked_third_party_env_var(name: str) -> bool:
    upper = name.strip().upper()
    if not upper:
        return True
    if upper in BLOCKED_THIRD_PARTY_MCP_ENV_VARS:
        return True
    return upper.startswith("ARCREEL_")


def expand_env_references(
    value: str,
    *,
    host_env: Mapping[str, str] | None = None,
) -> str:
    """Expand ``${ENV_VAR}`` placeholders while refusing ArcReel internal and media provider secrets."""
    source = host_env if host_env is not None else os.environ

    def _replace(match: re.Match[str]) -> str:
        var_name = match.group(1)
        if is_blocked_third_party_env_var(var_name):
            return ""
        return source.get(var_name, match.group(2) or "")

    return ENV_VAR_TOKEN_RE.sub(_replace, value)


@dataclass(frozen=True, slots=True)
class McpOAuthMetadata:
    """Phase-2 aligned OAuth client metadata for HTTP MCP services."""

    enabled: bool = False
    relay_mode: McpOAuthRelayMode = "direct"
    client_id: str | None = None
    client_secret: str | None = None
    authorization_url: str | None = None
    token_url: str | None = None
    scopes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ResolvedMcpServer:
    """Effective merged MCP server configuration ready for engine injection."""

    name: str
    display_name: str | None
    transport: McpTransport
    enabled: bool
    effective_scope: McpScope
    inherited_from_scope: McpScope | None = None
    source_server_id: int | None = None
    command: str | None = None
    args: tuple[str, ...] = ()
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    oauth: McpOAuthMetadata = field(default_factory=McpOAuthMetadata)
    needs_secrets: bool = False
    missing_secret_keys: tuple[str, ...] = ()
    secret_env_keys: tuple[str, ...] = ()
    secret_header_keys: tuple[str, ...] = ()
    has_oauth_client_secret: bool = False


def build_relay_mcp_url(session_mcp_url: str, server_name: str) -> str:
    """Reserved Phase-2 loopback URL helper for selective per-server HTTP OAuth reverse relay."""
    base = session_mcp_url.rstrip("/")
    return f"{base}/relay/{normalize_mcp_server_name(server_name)}"


def _resolve_mapping(
    plain: Mapping[str, str] | None,
    encrypted: Mapping[str, str] | None,
    *,
    secret_store: SecretStore,
    host_env: Mapping[str, str] | None,
    decrypt_secrets: bool,
) -> dict[str, str]:
    merged: dict[str, str] = {}
    for k, v in (plain or {}).items():
        if not str(k).strip():
            continue
        merged[str(k)] = expand_env_references(str(v), host_env=host_env) if decrypt_secrets else str(v)
    if decrypt_secrets and encrypted:
        decrypted = secret_store.decrypt_mapping(dict(encrypted))
        for k, v in decrypted.items():
            merged[str(k)] = v
    return merged


@dataclass
class _MergeState:
    name: str
    display_name: str | None
    transport: McpTransport
    enabled: bool
    effective_scope: McpScope
    inherited_from_scope: McpScope | None
    source_server_id: int | None
    command: str | None
    args: list[str]
    cwd: str | None
    plain_env: dict[str, str]
    secret_env: dict[str, str]
    url: str | None
    plain_headers: dict[str, str]
    secret_headers: dict[str, str]
    oauth_enabled: bool
    oauth_relay_mode: McpOAuthRelayMode
    oauth_client_id: str | None
    oauth_client_secret_enc: str | None
    oauth_authorization_url: str | None
    oauth_token_url: str | None
    oauth_scopes: list[str]
    needs_secrets: bool
    missing_secret_keys: list[str]


def resolve_effective_mcp_servers(
    *,
    instance_rows: Sequence[McpServer],
    project_rows: Sequence[McpServer] = (),
    session_rows: Sequence[McpServer] = (),
    data_root: Path | None = None,
    secret_store: SecretStore | None = None,
    host_env: Mapping[str, str] | None = None,
    include_disabled: bool = False,
    decrypt_secrets: bool = True,
) -> list[ResolvedMcpServer]:
    """Merge instance -> project -> session MCP servers with strict 3-layer override precedence."""
    store = secret_store or SecretStore(data_root=data_root)
    merged_by_name: dict[str, _MergeState] = {}

    layers: tuple[tuple[McpScope, Sequence[McpServer]], ...] = (
        ("instance", instance_rows),
        ("project", project_rows),
        ("session", session_rows),
    )

    for scope_name, rows in layers:
        for row in rows:
            name = row.name
            existing = merged_by_name.get(name)
            row_plain_env = dict(row.env_json or {})
            row_secret_env = dict(row.secret_env_json or {})
            row_plain_headers = dict(row.headers_json or {})
            row_secret_headers = dict(row.secret_headers_json or {})

            if existing is None:
                if row.override_mode == "toggle" and not row.command and not row.url:
                    continue
                merged_by_name[name] = _MergeState(
                    name=name,
                    display_name=row.display_name,
                    transport=normalize_transport(row.transport),
                    enabled=bool(row.enabled),
                    effective_scope=scope_name,
                    inherited_from_scope=None,
                    source_server_id=row.id,
                    command=row.command,
                    args=list(row.args_json or []),
                    cwd=row.cwd,
                    plain_env=row_plain_env,
                    secret_env=row_secret_env,
                    url=row.url,
                    plain_headers=row_plain_headers,
                    secret_headers=row_secret_headers,
                    oauth_enabled=bool(row.oauth_enabled),
                    oauth_relay_mode=normalize_oauth_relay_mode(row.oauth_relay_mode),
                    oauth_client_id=row.oauth_client_id,
                    oauth_client_secret_enc=row.oauth_client_secret_enc,
                    oauth_authorization_url=row.oauth_authorization_url,
                    oauth_token_url=row.oauth_token_url,
                    oauth_scopes=list(row.oauth_scopes_json or []),
                    needs_secrets=bool(row.needs_secrets),
                    missing_secret_keys=list(row.missing_secret_keys_json or []),
                )
                continue

            existing.inherited_from_scope = existing.inherited_from_scope or existing.effective_scope
            existing.effective_scope = scope_name
            existing.source_server_id = row.id
            existing.enabled = bool(row.enabled)

            if row.display_name is not None:
                existing.display_name = row.display_name

            if row.override_mode == "define":
                existing.transport = normalize_transport(row.transport)
                if row.command is not None:
                    existing.command = row.command
                if row.args_json is not None:
                    existing.args = list(row.args_json)
                if row.cwd is not None:
                    existing.cwd = row.cwd
                if row.url is not None:
                    existing.url = row.url
                existing.oauth_enabled = bool(row.oauth_enabled)
                existing.oauth_relay_mode = normalize_oauth_relay_mode(row.oauth_relay_mode)
                if row.oauth_client_id is not None:
                    existing.oauth_client_id = row.oauth_client_id
                if row.oauth_client_secret_enc is not None:
                    existing.oauth_client_secret_enc = row.oauth_client_secret_enc
                if row.oauth_authorization_url is not None:
                    existing.oauth_authorization_url = row.oauth_authorization_url
                if row.oauth_token_url is not None:
                    existing.oauth_token_url = row.oauth_token_url
                if row.oauth_scopes_json is not None:
                    existing.oauth_scopes = list(row.oauth_scopes_json)

            existing.plain_env.update(row_plain_env)
            existing.secret_env.update(row_secret_env)
            existing.plain_headers.update(row_plain_headers)
            existing.secret_headers.update(row_secret_headers)

            remaining_missing = [
                key
                for key in existing.missing_secret_keys
                if key not in existing.secret_env
                and key not in existing.secret_headers
                and key not in existing.plain_env
                and key not in existing.plain_headers
            ]
            if row.missing_secret_keys_json:
                for key in row.missing_secret_keys_json:
                    if (
                        key not in remaining_missing
                        and key not in existing.secret_env
                        and key not in existing.secret_headers
                    ):
                        remaining_missing.append(key)
            existing.missing_secret_keys = remaining_missing
            existing.needs_secrets = bool(remaining_missing)

    def launch_value(value: str) -> str:
        return expand_env_references(value, host_env=host_env) if decrypt_secrets else value

    resolved: list[ResolvedMcpServer] = []
    for name in sorted(merged_by_name):
        entry = merged_by_name[name]
        if not include_disabled and not entry.enabled:
            continue

        oauth_secret_plain: str | None = None
        if decrypt_secrets and entry.oauth_client_secret_enc:
            oauth_secret_plain = store.decrypt(entry.oauth_client_secret_enc)

        resolved_env = _resolve_mapping(
            entry.plain_env,
            entry.secret_env,
            secret_store=store,
            host_env=host_env,
            decrypt_secrets=decrypt_secrets,
        )
        resolved_env = {k: v for k, v in resolved_env.items() if not is_blocked_third_party_env_var(k)}
        resolved_headers = _resolve_mapping(
            entry.plain_headers,
            entry.secret_headers,
            secret_store=store,
            host_env=host_env,
            decrypt_secrets=decrypt_secrets,
        )

        resolved.append(
            ResolvedMcpServer(
                name=name,
                display_name=entry.display_name,
                transport=entry.transport,
                enabled=entry.enabled,
                effective_scope=entry.effective_scope,
                inherited_from_scope=entry.inherited_from_scope,
                source_server_id=entry.source_server_id,
                command=launch_value(entry.command) if entry.command else entry.command,
                args=tuple(map(launch_value, entry.args)),
                cwd=launch_value(entry.cwd) if entry.cwd else entry.cwd,
                env=resolved_env,
                url=launch_value(entry.url) if entry.url else entry.url,
                headers=resolved_headers,
                oauth=McpOAuthMetadata(
                    enabled=entry.oauth_enabled,
                    relay_mode=entry.oauth_relay_mode,
                    client_id=entry.oauth_client_id,
                    client_secret=oauth_secret_plain,
                    authorization_url=entry.oauth_authorization_url,
                    token_url=entry.oauth_token_url,
                    scopes=tuple(entry.oauth_scopes),
                ),
                needs_secrets=entry.needs_secrets,
                missing_secret_keys=tuple(entry.missing_secret_keys),
                secret_env_keys=tuple(sorted(entry.secret_env.keys())),
                secret_header_keys=tuple(sorted(entry.secret_headers.keys())),
                has_oauth_client_secret=bool(entry.oauth_client_secret_enc),
            )
        )
    return resolved


__all__ = [
    "ARCREEL_INTERNAL_BLOCKED_ENV_VARS",
    "BLOCKED_THIRD_PARTY_MCP_ENV_VARS",
    "ENV_VAR_TOKEN_RE",
    "MCP_SERVER_NAME_RE",
    "RESERVED_MCP_SERVER_NAMES",
    "VALID_MCP_OAUTH_RELAY_MODES",
    "VALID_MCP_OVERRIDE_MODES",
    "VALID_MCP_SCOPES",
    "VALID_MCP_TRANSPORTS",
    "McpOAuthMetadata",
    "McpOAuthRelayMode",
    "McpOverrideMode",
    "McpRegistryValidationError",
    "McpScope",
    "McpTransport",
    "ResolvedMcpServer",
    "build_relay_mcp_url",
    "expand_env_references",
    "is_blocked_third_party_env_var",
    "is_env_var_reference",
    "is_sensitive_env_key",
    "is_sensitive_header_name",
    "looks_like_hardcoded_secret",
    "normalize_mcp_server_name",
    "normalize_oauth_relay_mode",
    "normalize_override_mode",
    "normalize_scope",
    "normalize_transport",
    "partition_plain_and_secret_mapping",
    "resolve_effective_mcp_servers",
    "validate_http_url",
]
