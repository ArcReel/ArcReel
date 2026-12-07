"""Preserve launch argument and query boundaries while moving literal credentials to service secrets."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from urllib.parse import unquote_plus

from lib.db.models.mcp_server import McpServer
from lib.mcp_registry.models import (
    ENV_VAR_TOKEN_RE,
    is_blocked_third_party_env_var,
    is_env_var_reference,
    is_sensitive_env_key,
    looks_like_hardcoded_secret,
)


def _credential(key: str, value: str) -> bool:
    return (
        bool(value.strip())
        and not is_env_var_reference(value)
        and (is_sensitive_env_key(key.replace("-", "_")) or looks_like_hardcoded_secret("", value, kind="env"))
    )


def protect_launch_credentials(
    args: Sequence[str], url: str | None, *, reserved: Iterable[str]
) -> tuple[list[str], str | None, dict[str, str]]:
    """Return public templates and the corresponding secret values. Discovery retains only their names."""
    taken = set(reserved)
    for value in (*args, url or ""):
        taken.update(match[1] for match in ENV_VAR_TOKEN_RE.finditer(value))
    secrets: dict[str, str] = {}

    def placeholder(key: str, value: str) -> str:
        words = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key)
        base = re.sub(r"[^A-Z0-9]+", "_", words.upper()).strip("_") or "VALUE"
        if base[0].isdigit() or is_blocked_third_party_env_var(base):
            base = "MCP_" + base
        name = base
        index = 1
        while name in taken:
            index += 1
            name = f"{base}_{index}"
        taken.add(name)
        secrets[name] = value
        return "${" + name + "}"

    protected = list(args)
    index = 0
    while index < len(args):
        arg = args[index]
        flag, equals, value = arg.partition("=")
        if flag.startswith("-") and equals and _credential(flag, value):
            protected[index] = flag + "=" + placeholder(flag, value)
        elif flag.startswith("-") and not equals and index + 1 < len(args) and _credential(flag, args[index + 1]):
            index += 1
            protected[index] = placeholder(flag, args[index])
        elif not arg.startswith("-") and looks_like_hardcoded_secret("", arg, kind="env"):
            protected[index] = placeholder(f"ARG_{index}", arg)
        index += 1

    if url:
        before_fragment, hash_mark, fragment = url.partition("#")
        base, question_mark, query = before_fragment.partition("?")
        parameters = query.split("&")
        for pos, parameter in enumerate(parameters):
            raw_key, equals, raw_value = parameter.partition("=")
            key, value = unquote_plus(raw_key), unquote_plus(raw_value)
            if equals and _credential(key, value):
                parameters[pos] = raw_key + "=" + placeholder(key, value)
        url = base + question_mark + "&".join(parameters) + hash_mark + fragment
    return protected, url, secrets


def protect_stored_launch_credentials(row: McpServer) -> tuple[list[str], str | None, dict[str, str]]:
    return protect_launch_credentials(
        row.args_json or (),
        row.url,
        reserved=(
            *(row.env_json or {}),
            *(row.secret_env_json or {}),
            *(row.headers_json or {}),
            *(row.secret_headers_json or {}),
            *(row.missing_secret_keys_json or ()),
        ),
    )
