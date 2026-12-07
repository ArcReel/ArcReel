"""Unit tests for SecretStore, 3-layer MCP override merging, env isolation, and read-only local CLI discovery."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from lib.db.models.mcp_server import McpServer
from lib.infra.secret_store import SecretStore, SecretStoreDecryptionError
from lib.mcp_registry.discovery import discover_local_cli_mcp_servers
from lib.mcp_registry.models import (
    McpRegistryValidationError,
    expand_env_references,
    normalize_mcp_server_name,
    partition_plain_and_secret_mapping,
    resolve_effective_mcp_servers,
)
from server.agent_runtime.process_env import build_allowlisted_base_env, build_third_party_mcp_env


def test_secret_store_roundtrip_and_tamper_rejection(tmp_path: Path) -> None:
    store = SecretStore(data_root=tmp_path)
    ciphertext = store.encrypt("super-secret-value")

    assert ciphertext.startswith("enc:v1:")
    assert "super-secret-value" not in ciphertext
    assert store.decrypt(ciphertext) == "super-secret-value"

    key_file = tmp_path / "runtime" / "secret-store.key"
    assert key_file.is_file()
    if os.name != "nt":
        assert (key_file.stat().st_mode & 0o777) == 0o600

    with pytest.raises(SecretStoreDecryptionError):
        store.decrypt("enc:v1:tampered-token")


def test_secret_store_encrypts_plaintext_that_mimics_ciphertext_prefix(tmp_path: Path) -> None:
    store = SecretStore(data_root=tmp_path)
    ciphertext = store.encrypt("enc:v1:user-literal-secret")

    assert ciphertext != "enc:v1:user-literal-secret"
    assert store.decrypt(ciphertext) == "enc:v1:user-literal-secret"


def test_management_view_keeps_env_references_unexpanded(tmp_path: Path) -> None:
    row = McpServer(
        id=1,
        scope="instance",
        scope_id="",
        name="gh",
        transport="stdio",
        enabled=True,
        override_mode="define",
        command="npx",
        env_json={"GITHUB_TOKEN": "${GITHUB_PAT}"},
        headers_json={},
    )
    host_env = {"GITHUB_PAT": "ghp_host_value"}

    management = resolve_effective_mcp_servers(
        instance_rows=[row], data_root=tmp_path, host_env=host_env, decrypt_secrets=False
    )
    launch = resolve_effective_mcp_servers(instance_rows=[row], data_root=tmp_path, host_env=host_env)

    assert management[0].env == {"GITHUB_TOKEN": "${GITHUB_PAT}"}
    assert launch[0].env == {"GITHUB_TOKEN": "ghp_host_value"}


def test_reserved_arcreel_name_rejected() -> None:
    with pytest.raises(McpRegistryValidationError):
        normalize_mcp_server_name("arcreel")
    with pytest.raises(McpRegistryValidationError):
        normalize_mcp_server_name("ArcReel")
    assert normalize_mcp_server_name("context7-docs") == "context7-docs"


def test_env_expansion_and_third_party_env_strictly_block_arcreel_and_media_secrets() -> None:
    host_env = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/tmp/home",
        "LANG": "en_US.UTF-8",
        "LC_ALL": "en_US.UTF-8",
        "AUTH_PASSWORD": "host-admin-password",
        "AUTH_TOKEN_SECRET": "host-jwt-secret",
        "DATABASE_URL": "postgresql://arcreel:pw@db/arcreel",
        "ARCREEL_API_TOKEN": "short-lived-embedded-jwt",
        "ARCREEL_SESSION_MCP_TOKEN": "arcreel-sess-abc",
        "ARK_API_KEY": "volc-secret",
        "GEMINI_API_KEY": "gemini-secret",
        "OPENAI_API_KEY": "openai-secret",
        "ANTHROPIC_API_KEY": "anthropic-secret",
        "GITHUB_PAT": "ghp_external_user_token",
    }

    assert expand_env_references("Bearer ${ARCREEL_API_TOKEN}", host_env=host_env) == "Bearer "
    assert expand_env_references("${ARK_API_KEY}-${DATABASE_URL}-${AUTH_PASSWORD}", host_env=host_env) == "--"
    assert expand_env_references("Bearer ${GITHUB_PAT}", host_env=host_env) == "Bearer ghp_external_user_token"

    base_env = build_allowlisted_base_env(host_env)
    assert base_env["PATH"] == "/usr/bin:/bin"
    assert base_env["LANG"] == "en_US.UTF-8"
    assert base_env["LC_ALL"] == "en_US.UTF-8"
    for forbidden in (
        "AUTH_PASSWORD",
        "AUTH_TOKEN_SECRET",
        "DATABASE_URL",
        "ARCREEL_API_TOKEN",
        "ARCREEL_SESSION_MCP_TOKEN",
        "ARK_API_KEY",
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GITHUB_PAT",
    ):
        assert forbidden not in base_env

    mcp_env = build_third_party_mcp_env(
        {
            "ARCREEL_API_TOKEN": "should-never-pass",
            "ARK_API_KEY": "should-never-pass",
            "ANTHROPIC_API_KEY": "should-never-pass",
            "GITHUB_PAT": "ghp_external_user_token",
            "LOG_LEVEL": "info",
        },
        host_env=host_env,
    )
    assert "ARCREEL_API_TOKEN" not in mcp_env
    assert "ARK_API_KEY" not in mcp_env
    assert "ANTHROPIC_API_KEY" not in mcp_env
    assert "AUTH_PASSWORD" not in mcp_env
    assert "DATABASE_URL" not in mcp_env
    assert mcp_env["GITHUB_PAT"] == "ghp_external_user_token"
    assert mcp_env["LOG_LEVEL"] == "info"


def test_partition_plain_and_secret_auto_moves_hardcoded_secrets_to_encrypted_bucket() -> None:
    plain, secrets_map = partition_plain_and_secret_mapping(
        {
            "MODE": "readonly",
            "GITHUB_TOKEN": "${GITHUB_TOKEN}",
            "BRAVE_API_KEY": "sk-raw-secret-value",
        },
        {"CUSTOM_SECRET": "explicit-secret"},
        kind="env",
    )
    assert plain == {"MODE": "readonly", "GITHUB_TOKEN": "${GITHUB_TOKEN}"}
    assert secrets_map == {"BRAVE_API_KEY": "sk-raw-secret-value", "CUSTOM_SECRET": "explicit-secret"}


def test_three_layer_override_instance_project_session(tmp_path: Path) -> None:
    store = SecretStore(data_root=tmp_path)
    instance_rows = [
        McpServer(
            id=1,
            scope="instance",
            scope_id="",
            name="docs",
            transport="http",
            enabled=True,
            override_mode="define",
            url="https://docs.example.com/mcp",
            headers_json={"X-Env": "instance"},
            secret_headers_json={"Authorization": store.encrypt("Bearer inst-secret")},
        ),
        McpServer(
            id=2,
            scope="instance",
            scope_id="",
            name="fs",
            transport="stdio",
            enabled=True,
            override_mode="define",
            command="npx",
            args_json=["-y", "fs-mcp"],
            env_json={"ROOT": "/instance"},
        ),
    ]
    project_rows = [
        McpServer(
            id=3,
            scope="project",
            scope_id="proj-a",
            name="fs",
            transport="stdio",
            enabled=False,
            override_mode="toggle",
        ),
        McpServer(
            id=4,
            scope="project",
            scope_id="proj-a",
            name="docs",
            transport="http",
            enabled=True,
            override_mode="toggle",
            headers_json={"X-Env": "project"},
        ),
        McpServer(
            id=5,
            scope="project",
            scope_id="proj-a",
            name="proj-only",
            transport="stdio",
            enabled=True,
            override_mode="define",
            command="python",
            args_json=["-m", "custom_mcp"],
        ),
    ]
    session_rows = [
        McpServer(
            id=6,
            scope="session",
            scope_id="sess-1",
            name="fs",
            transport="stdio",
            enabled=True,
            override_mode="toggle",
            env_json={"ROOT": "/session"},
        ),
    ]

    proj_effective = resolve_effective_mcp_servers(
        instance_rows=instance_rows,
        project_rows=project_rows,
        secret_store=store,
    )
    assert [s.name for s in proj_effective] == ["docs", "proj-only"]
    assert proj_effective[0].headers["X-Env"] == "project"
    assert proj_effective[0].headers["Authorization"] == "Bearer inst-secret"
    assert proj_effective[0].effective_scope == "project"
    assert proj_effective[0].inherited_from_scope == "instance"

    sess_effective = resolve_effective_mcp_servers(
        instance_rows=instance_rows,
        project_rows=project_rows,
        session_rows=session_rows,
        secret_store=store,
    )
    assert [s.name for s in sess_effective] == ["docs", "fs", "proj-only"]
    fs_srv = next(s for s in sess_effective if s.name == "fs")
    assert fs_srv.enabled is True
    assert fs_srv.command == "npx"
    assert fs_srv.env["ROOT"] == "/session"
    assert fs_srv.effective_scope == "session"
    assert fs_srv.inherited_from_scope == "instance"


def test_readonly_discovery_strips_hardcoded_secrets_and_never_modifies_external_files(tmp_path: Path) -> None:
    claude_cfg = tmp_path / ".claude.json"
    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir()
    codex_cfg = codex_dir / "config.toml"
    ag_dir = tmp_path / ".gemini" / "antigravity"
    ag_dir.mkdir(parents=True)
    ag_cfg = ag_dir / "mcp_config.json"

    claude_raw = json.dumps(
        {
            "mcpServers": {
                "arcreel": {"type": "http", "url": "http://127.0.0.1:9999/mcp"},
                "context7": {
                    "type": "http",
                    "url": "https://mcp.context7.com/mcp",
                    "headers": {
                        "CONTEXT7_API_KEY": "ctx7sk-hardcoded-live-key",
                        "X-Safe": "plain-val",
                    },
                    "oauth": {
                        "clientId": "cid-123",
                        "clientSecret": "raw-oauth-client-secret",
                    },
                },
            }
        }
    )
    codex_raw = (
        "[mcp_servers.node_repl]\n"
        'command = "npx"\n'
        'args = ["-y", "node-repl-mcp"]\n'
        "[mcp_servers.node_repl.env]\n"
        'NODE_ENV = "production"\n'
        'GITHUB_TOKEN = "ghp_hardcoded_token_999"\n'
        'REF_TOKEN = "${SAFE_EXTERNAL_TOKEN}"\n'
    )
    ag_raw = json.dumps(
        {
            "mcpServers": {
                "linear": {
                    "serverUrl": "https://mcp.linear.app/mcp",
                    "headers": {"Authorization": "Bearer ${LINEAR_TOKEN}"},
                }
            }
        }
    )

    claude_cfg.write_text(claude_raw, encoding="utf-8")
    codex_cfg.write_text(codex_raw, encoding="utf-8")
    ag_cfg.write_text(ag_raw, encoding="utf-8")

    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in (claude_cfg, codex_cfg, ag_cfg)}

    discovered = discover_local_cli_mcp_servers(home_dir=tmp_path)

    for p, (orig_bytes, orig_mtime) in before.items():
        assert p.read_bytes() == orig_bytes
        assert p.stat().st_mtime_ns == orig_mtime

    by_key = {(d.source_cli, d.name): d for d in discovered}
    assert ("claude_code", "arcreel") not in by_key
    assert set(by_key.keys()) == {
        ("claude_code", "context7"),
        ("codex", "node_repl"),
        ("antigravity", "linear"),
    }

    ctx7 = by_key[("claude_code", "context7")]
    assert ctx7.transport == "http"
    assert ctx7.headers == {"X-Safe": "plain-val"}
    assert "CONTEXT7_API_KEY" in ctx7.stripped_secret_keys
    assert "oauth_client_secret" in ctx7.stripped_secret_keys
    assert "ctx7sk-hardcoded-live-key" not in repr(ctx7)
    assert "raw-oauth-client-secret" not in repr(ctx7)

    repl = by_key[("codex", "node_repl")]
    assert repl.env == {"NODE_ENV": "production", "REF_TOKEN": "${SAFE_EXTERNAL_TOKEN}"}
    assert repl.stripped_secret_keys == ("GITHUB_TOKEN",)
    assert "ghp_hardcoded_token_999" not in repr(repl)

    linear = by_key[("antigravity", "linear")]
    assert linear.headers == {"Authorization": "Bearer ${LINEAR_TOKEN}"}
    assert linear.stripped_secret_keys == ()


def test_discovery_strips_credentials_from_args_and_query_parameters(tmp_path: Path) -> None:
    config = tmp_path / ".claude.json"
    servers = {
        "cli": {
            "command": "npx",
            "args": [
                "-y",
                "@upstash/context7-mcp",
                "--api-key",
                "ctx7sk-example",
                "--token=inline-example",
                "ghp_positional_example",
                "--label",
                "a=b",
                "--password",
                "${PASS}",
                "--auth=${AUTH}",
            ],
        },
        "http": {
            "url": (
                "https://mcp.example/mcp?tag=a%20b&exaApiKey=example&tag=%2f&api%5Fkey=example2"
                "&token=example3&token=${TOKEN}&empty=&switch#guide"
            ),
        },
    }
    original = json.dumps({"mcpServers": servers})
    config.write_text(original, encoding="utf-8")

    cli, http = discover_local_cli_mcp_servers(home_dir=tmp_path)

    assert cli.args == (
        "-y",
        "@upstash/context7-mcp",
        "--api-key",
        "${API_KEY}",
        "--token=${TOKEN}",
        "${ARG_5}",
        "--label",
        "a=b",
        "--password",
        "${PASS}",
        "--auth=${AUTH}",
    )
    assert set(cli.stripped_secret_keys) == {"API_KEY", "TOKEN", "ARG_5"}
    assert (
        http.url
        == "https://mcp.example/mcp?tag=a%20b&exaApiKey=${EXA_API_KEY}&tag=%2f&api%5Fkey=${API_KEY}&token=${TOKEN_2}&token=${TOKEN}&empty=&switch#guide"
    )
    assert set(http.stripped_secret_keys) == {"EXA_API_KEY", "API_KEY", "TOKEN_2"}
    assert config.read_text(encoding="utf-8") == original


def test_discovery_skips_sse(tmp_path):
    (tmp_path / ".claude.json").write_text(
        json.dumps({"mcpServers": {"legacy": {"transport": "sse", "url": "https://legacy.invalid"}}})
    )
    assert not discover_local_cli_mcp_servers(home_dir=tmp_path)


@pytest.mark.parametrize("suffix", ["", "?tag=ok"])
def test_discovery_removes_url_userinfo(tmp_path, suffix):
    (tmp_path / ".claude.json").write_text(
        json.dumps({"mcpServers": {"docs": {"url": "https://example-user:example-pw@docs.invalid/mcp" + suffix}}})
    )
    [docs] = discover_local_cli_mcp_servers(home_dir=tmp_path)
    assert docs.url == "https://docs.invalid/mcp" + suffix


def test_discovery_retains_disabled_codex(tmp_path):
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex/config.toml").write_text('[mcp_servers.docs]\ncommand="example"\nenabled=false\n')
    [docs] = discover_local_cli_mcp_servers(home_dir=tmp_path)
    assert docs.enabled is False


def test_safe_empty_default_uses_host_env():
    plain, secret = partition_plain_and_secret_mapping(
        {"Authorization": "Bearer ${TOKEN:-}", "X-Token": "${TOKEN:-sk-private-default}"}, {}, kind="header"
    )
    assert expand_env_references(plain["Authorization"], host_env={"TOKEN": "external"}) == "Bearer external"
    assert set(secret) == {"X-Token"}


@pytest.mark.parametrize(("host_env", "expected"), [({}, "Bearer m7NZ4v2Q9w"), ({"DOCS_TOKEN": "live"}, "Bearer live")])
def test_sensitive_default_is_encrypted_and_still_expands_at_launch(tmp_path, host_env, expected):
    template = "Bearer ${DOCS_TOKEN:-m7NZ4v2Q9w}"
    plain, secret = partition_plain_and_secret_mapping({"Authorization": template}, {}, kind="header")
    assert plain == {}
    store = SecretStore(data_root=tmp_path)
    row = McpServer(
        name="docs",
        transport="http",
        url="https://docs.invalid",
        enabled=True,
        override_mode="define",
        secret_headers_json=store.encrypt_mapping(secret),
    )
    [item] = resolve_effective_mcp_servers(instance_rows=[row], secret_store=store, host_env=host_env)
    assert item.headers == {"Authorization": expected}


def test_literal_secret_values_are_not_expanded_at_launch(tmp_path):
    literal = "Bearer literal-${NOT_SET}-suffix"
    plain, secret = partition_plain_and_secret_mapping({}, {"Authorization": literal}, kind="header")
    store = SecretStore(data_root=tmp_path)
    row = McpServer(
        name="docs",
        transport="http",
        url="https://docs.invalid/?token=${TOKEN}",
        enabled=True,
        override_mode="define",
        headers_json=plain,
        secret_headers_json=store.encrypt_mapping(secret),
        secret_env_json=store.encrypt_mapping({"TOKEN": "literal-${NOT_SET}-&+"}),
    )
    [item] = resolve_effective_mcp_servers(instance_rows=[row], secret_store=store, host_env={})
    assert item.headers == {"Authorization": literal}
    assert item.url == "https://docs.invalid/?token=literal-%24%7BNOT_SET%7D-%26%2B"


@pytest.mark.parametrize(
    ("url", "headers"),
    [
        ("https://docs.invalid:443/new", {"authorization": "Bearer new", "X-Extra": "info"}),
        ("https://other.invalid/new", {"authorization": "Bearer new"}),
    ],
)
def test_override_origin_and_logical_header_precedence(tmp_path, url, headers):
    store = SecretStore(data_root=tmp_path)
    common = {"name": "docs", "transport": "http", "enabled": True, "override_mode": "define"}
    base = McpServer(
        **common,
        url="https://docs.invalid",
        secret_headers_json={"Authorization": store.encrypt("old")},
        headers_json={"X-Extra": "info"},
        oauth_client_secret_enc=store.encrypt("old-oauth"),
    )
    project = McpServer(**common, url=url, headers_json={"authorization": "Bearer ${TOKEN}"})
    [item] = resolve_effective_mcp_servers(
        instance_rows=[base], project_rows=[project], secret_store=store, host_env={"TOKEN": "new"}
    )
    assert item.headers == headers
    assert item.oauth.client_secret == ("old-oauth" if "X-Extra" in headers else None)


def test_one_invalid_ciphertext_skips_only_affected_service(tmp_path, caplog):
    common = {"transport": "http", "url": "https://sample.invalid", "enabled": True, "override_mode": "define"}
    rows = [
        McpServer(name="bad", **common, secret_headers_json={"Authorization": "fixture-bad-value"}),
        McpServer(name="good", **common),
    ]
    assert [r.name for r in resolve_effective_mcp_servers(instance_rows=rows, data_root=tmp_path)] == ["good"]
    assert "bad" in caplog.text
    assert "fixture-bad-value" not in caplog.text
    assert len(resolve_effective_mcp_servers(instance_rows=rows, data_root=tmp_path, decrypt_secrets=False)) == 2


@pytest.mark.parametrize(
    ("mode", "command", "args", "inherited"),
    [
        ("define", "other", ["docs"], False),
        ("define", "tool", ["search"], False),
        ("define", "tool", ["docs"], True),
        ("toggle", None, [], True),
    ],
)
def test_stdio_target_controls_credential_inheritance(mode, command, args, inherited):
    store = SecretStore(master_key="registry-test")
    base = McpServer(
        name="docs",
        transport="stdio",
        enabled=True,
        override_mode="define",
        command="tool",
        args_json=["docs"],
        secret_env_json=store.encrypt_mapping({"BASE_TOKEN": "base"}),
    )
    project = McpServer(
        name="docs",
        transport="stdio",
        enabled=True,
        override_mode=mode,
        command=command,
        args_json=args,
        secret_env_json=store.encrypt_mapping({"PROJECT_TOKEN": "project"}) if mode == "define" else {},
    )
    [effective] = resolve_effective_mcp_servers(
        instance_rows=[base],
        project_rows=[project],
        secret_store=store,
    )
    expected = {"BASE_TOKEN": "base"} if inherited else {}
    if mode == "define":
        expected["PROJECT_TOKEN"] = "project"
    assert effective.env == expected


def test_third_party_mcp_omits_host_ssh_agent():
    host = {"SSH_AUTH_SOCK": "/tmp/fixture-agent", "PATH": "/service"}
    assert build_allowlisted_base_env(host)["SSH_AUTH_SOCK"] == host["SSH_AUTH_SOCK"]
    assert build_third_party_mcp_env(host_env=host) == {"PATH": "/service"}


@pytest.mark.parametrize(
    ("template", "empty_value"),
    [
        ("prefix-${MODE:-offline}-suffix", "prefix-offline-suffix"),
        ("prefix-${MODE-offline}-suffix", "prefix--suffix"),
    ],
)
def test_discovery_classifies_embedded_defaults(tmp_path, template, empty_value):
    headers = {
        "X-Mode": template,
        "Authorization": "Bearer " + template,
        "X-Private": "${MODE:-sk-fixture-value}",
        "X-Literal": "Bearer fixture-value mode=${MODE:-offline}",
    }
    (tmp_path / ".claude.json").write_text(
        json.dumps({"mcpServers": {"docs": {"url": "https://docs.invalid", "headers": headers}}})
    )
    [candidate] = discover_local_cli_mcp_servers(home_dir=tmp_path)
    assert candidate.headers == {"X-Mode": template}
    assert set(candidate.stripped_secret_keys) == {"Authorization", "X-Private", "X-Literal"}
    assert expand_env_references(template, host_env={}) == "prefix-offline-suffix"
    assert expand_env_references(template, host_env={"MODE": ""}) == empty_value
