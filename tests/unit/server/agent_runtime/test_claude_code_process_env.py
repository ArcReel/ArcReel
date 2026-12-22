"""ClaudeCodeDriver 子进程环境白名单、QA-06 订阅隔离与统一 MCP 注入契约测试。"""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Literal

import pytest

from lib.agent.pricing import UpstreamApiBinding
from lib.db.models.agent import Agent
from lib.db.models.mcp_server import McpServer
from lib.mcp_registry.models import ResolvedMcpServer, resolve_effective_mcp_servers
from server.agent_runtime.driver import EngineCLINotFoundError, EngineSessionSpec
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver, ClaudeCodeSessionHandle
from tests.unit.server.agent_runtime.cli_process_support import oauth_cli_process, stub_cli_spawn


async def _spawned_call(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    connection: Agent | None,
    env_overrides: dict[str, str],
    *,
    api_binding: UpstreamApiBinding | None = None,
    role: Literal["main", "general", "probe"] = "main",
    mcp_url: str | None = None,
    mcp_bearer_token: str | None = None,
    mcp_servers: tuple[ResolvedMcpServer, ...] = (),
) -> tuple[list[str], dict[str, str], dict[str, Any] | None]:
    captured_cmd: list[str] = []
    captured_env: dict[str, str] = {}
    captured_mcp_json: dict[str, Any] | None = None

    async def _fake_exec(*cmd: str, env: dict[str, str], **_kwargs: Any) -> None:
        nonlocal captured_mcp_json
        captured_cmd.extend(cmd)
        captured_env.update(env)
        if "--mcp-config" in cmd:
            cfg_path = Path(cmd[cmd.index("--mcp-config") + 1])
            captured_mcp_json = json.loads(await asyncio.to_thread(cfg_path.read_text, encoding="utf-8"))
        raise FileNotFoundError("claude")

    stub_cli_spawn(monkeypatch, _fake_exec)
    spec = EngineSessionSpec(
        session_id="sess-env",
        project_name="demo",
        project_cwd=tmp_path,
        data_root=tmp_path / "data",
        user_id="default",
        role=role,
        connection=connection,
        api_binding=api_binding,
        mcp_url=mcp_url,
        mcp_bearer_token=mcp_bearer_token,
        mcp_servers=mcp_servers,
        env_overrides=env_overrides,
    )
    handle = ClaudeCodeSessionHandle(spec=spec, cli_path=sys.executable, limits_cache={})
    with pytest.raises(EngineCLINotFoundError):
        await handle.start()
    assert captured_cmd
    return captured_cmd, captured_env, captured_mcp_json


async def test_api_key_connection_uses_allowlist_and_managed_state_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    host_claude = tmp_path / "host-home" / ".claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(host_claude))
    monkeypatch.setenv("AUTH_PASSWORD", "super-secret-admin-pass")
    monkeypatch.setenv("Auth_Password", "mixed-case-admin-pass")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://user:pass@db/arcreel")
    monkeypatch.setenv("Database_Url", "postgresql+asyncpg://mixed:pass@db/arcreel")
    monkeypatch.setenv("Postgres_Password", "mixed-pg-pass")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "jwt-signing-secret")
    monkeypatch.setenv("SOME_SERVICE_ACCESS_TOKEN", "svc-token")
    monkeypatch.setenv("ARK_API_KEY", "media-ark-secret")
    monkeypatch.setenv("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "studio-vertex-proj")
    monkeypatch.setenv("LANG", "zh_CN.UTF-8")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
    binding = UpstreamApiBinding(
        provider_id="anthropic",
        credential_type="builtin",
        credential_id=7,
        wire_protocol="anthropic",
        base_url="",
        api_key="sk-upstream",
        billing_mode="metered",
        state_namespace="cred-b-7",
    )

    _, env, _ = await _spawned_call(
        monkeypatch,
        tmp_path,
        None,
        {
            "ANTHROPIC_API_KEY": "sk-upstream",
            "ARCREEL_API_TOKEN": "embedded-jwt",
            "CLAUDE_CONFIG_DIR": str(host_claude),
        },
        api_binding=binding,
    )

    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "data" / "runtime" / "claude-api-state" / "cred-b-7")
    assert "AUTH_PASSWORD" not in env
    assert "Auth_Password" not in env
    assert "DATABASE_URL" not in env
    assert "Database_Url" not in env
    assert "Postgres_Password" not in env
    assert "AUTH_TOKEN_SECRET" not in env
    assert "SOME_SERVICE_ACCESS_TOKEN" not in env
    assert "ARK_API_KEY" not in env
    assert env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"
    assert env["GOOGLE_CLOUD_PROJECT"] == "studio-vertex-proj"
    assert env["LANG"] == "zh_CN.UTF-8"
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:7890"
    assert env["ANTHROPIC_API_KEY"] == "sk-upstream"
    assert env["ARCREEL_API_TOKEN"] == "embedded-jwt"


async def test_main_session_injects_arcreel_and_third_party_mcp_without_plaintext_secrets_on_disk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    connection = Agent(id=9, display_name="Claude", source_kind="oauth")
    third_party = (
        ResolvedMcpServer(
            name="docs-http",
            display_name="Docs",
            transport="http",
            enabled=True,
            effective_scope="instance",
            url="https://mcp.example.com/mcp",
            headers={"Authorization": "Bearer super-secret-hdr", "X-Client": "arcreel"},
            secret_header_keys=("Authorization",),
        ),
        ResolvedMcpServer(
            name="local-tools",
            display_name="Local Tools",
            transport="stdio",
            enabled=True,
            effective_scope="project",
            command="npx",
            args=("-y", "some-mcp"),
            cwd="/tools",
            env={"TOOL_SECRET": "stdio-secret-123"},
            secret_env_keys=("TOOL_SECRET",),
        ),
    )

    cmd, env, mcp_cfg = await _spawned_call(
        monkeypatch,
        tmp_path,
        connection,
        {},
        role="main",
        mcp_url="http://127.0.0.1:19999/mcp",
        mcp_bearer_token="arcreel-sess-live-token-xyz",
        mcp_servers=third_party,
    )

    assert "--strict-mcp-config" in cmd
    assert mcp_cfg is not None
    raw_dump = json.dumps(mcp_cfg)
    assert "arcreel-sess-live-token-xyz" not in raw_dump
    assert "super-secret-hdr" not in raw_dump
    assert "stdio-secret-123" not in raw_dump

    servers = mcp_cfg["mcpServers"]
    assert set(servers.keys()) == {"arcreel", "docs-http", "local-tools"}
    assert servers["arcreel"]["headers"]["Authorization"] == "Bearer ${ARCREEL_SESSION_MCP_TOKEN}"
    assert env["ARCREEL_SESSION_MCP_TOKEN"] == "arcreel-sess-live-token-xyz"

    assert env[servers["docs-http"]["url"][2:-1]] == "https://mcp.example.com/mcp"
    assert env[servers["docs-http"]["headers"]["X-Client"][2:-1]] == "arcreel"
    assert servers["docs-http"]["headers"]["Authorization"].startswith("${ARCREEL_MCP_HDR_")
    hdr_var = servers["docs-http"]["headers"]["Authorization"][2:-1]
    assert env[hdr_var] == "Bearer super-secret-hdr"

    assert servers["local-tools"]["command"] == "npx"
    assert servers["local-tools"]["args"] == ["-y", "some-mcp"]
    assert servers["local-tools"]["cwd"] == "/tools"
    assert servers["local-tools"]["env"]["TOOL_SECRET"].startswith("${ARCREEL_MCP_ENV_")
    env_var = servers["local-tools"]["env"]["TOOL_SECRET"][2:-1]
    assert env[env_var] == "stdio-secret-123"


@pytest.mark.parametrize("configured", ["~/.claude", "relative", "absolute"])
async def test_oauth_login_and_status_use_the_same_selected_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, configured: str
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "parent-config"))
    config_dirs = {}

    async def fake_cli(_cli: str, *args: str, env: dict[str, str], **kwargs: Any):
        if args[0] == "auth":
            config_dirs[args[1]] = env.get("CLAUDE_CONFIG_DIR")
        return oauth_cli_process(args)

    stub_cli_spawn(monkeypatch, fake_cli)
    monkeypatch.chdir(tmp_path)
    state_dir = str(tmp_path / "oauth") if configured == "absolute" else configured
    driver = ClaudeCodeDriver(default_cli_path=sys.executable)
    login = await driver.start_oauth_login(state_dir=state_dir)

    assert login.status == "completed"
    expected = None if configured == "~/.claude" else str(tmp_path / state_dir)
    connection = Agent(id=8, source_kind="oauth", state_dir=state_dir)
    project = tmp_path / "project"
    project.mkdir()
    _, session_env, _ = await _spawned_call(monkeypatch, project, connection, {})
    assert config_dirs == {"login": expected, "status": expected}
    assert session_env.get("CLAUDE_CONFIG_DIR") == expected


def test_launch_fields_expand_only_in_the_registry_launch_view(tmp_path: Path) -> None:
    cli = McpServer(
        name="local",
        transport="stdio",
        enabled=True,
        command="${TOOL}",
        cwd="${DIR}",
        args_json=["${MODE}", "${ARCREEL_API_TOKEN}", "${UNSET:-public}", "${ARCREEL_API_TOKEN:-default}"],
    )
    http = McpServer(name="remote", transport="http", enabled=True, url="https://${SITE}/mcp")
    options = {"TOOL": "runner", "DIR": "/work", "MODE": "read", "SITE": "docs.example"}
    launch, remote = resolve_effective_mcp_servers(instance_rows=[cli, http], host_env=options, data_root=tmp_path)
    assert (launch.command, launch.cwd, launch.args, remote.url) == (
        "runner",
        "/work",
        ("read", "", "public", ""),
        "https://docs.example/mcp",
    )
    view, remote_view = resolve_effective_mcp_servers(
        instance_rows=[cli, http], host_env=options, data_root=tmp_path, decrypt_secrets=False
    )
    assert (view.command, view.cwd, view.args, remote_view.url) == (
        cli.command,
        cli.cwd,
        tuple(cli.args_json or []),
        http.url,
    )


@pytest.mark.parametrize("field", ["url", "header"])
async def test_http_service_with_unresolved_template_is_skipped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, field: str
) -> None:
    template = "${TEST_FIELD:-fallback}"
    server = ResolvedMcpServer(
        name="remote",
        display_name=None,
        transport="http",
        enabled=True,
        effective_scope="instance",
        url="https://example.invalid/" + (template if field == "url" else ""),
        headers={"X-Client": template if field == "header" else "test"},
    )
    cmd, _, config = await _spawned_call(
        monkeypatch,
        tmp_path,
        Agent(id=9, source_kind="oauth"),
        {},
        mcp_servers=(server,),
    )
    assert config is not None
    assert "--strict-mcp-config" in cmd
    assert config["mcpServers"] == {}


@pytest.mark.parametrize(
    ("role", "sources"), [("main", "user,project"), ("general", "user,project"), ("probe", "project")]
)
async def test_skill_setting_sources(monkeypatch, tmp_path, role, sources):
    cmd, _, _ = await _spawned_call(monkeypatch, tmp_path, None, {}, role=role)
    assert f"--setting-sources={sources}" in cmd
