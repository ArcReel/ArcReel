"""ClaudeCodeDriver 子进程环境：密钥隔离与 API 密钥接入的状态目录隔离。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import pytest

from lib.db.models.agent_connection import AgentConnection
from server.agent_runtime.driver import EngineCLINotFoundError, EngineSessionSpec
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver, ClaudeCodeSessionHandle
from tests.unit.server.agent_runtime.cli_process_support import stub_cli_spawn


async def _spawned_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, connection: AgentConnection, env_overrides: dict[str, str]
) -> dict[str, str]:
    captured: dict[str, Any] = {}

    async def _fake_exec(*_cmd: str, env: dict[str, str], **_kwargs: Any) -> None:
        captured.update(env)
        raise FileNotFoundError("claude")

    stub_cli_spawn(monkeypatch, _fake_exec)
    spec = EngineSessionSpec(
        session_id="sess-env",
        project_name="demo",
        project_cwd=tmp_path,
        data_root=tmp_path / "data",
        user_id="default",
        connection=connection,
        env_overrides=env_overrides,
    )
    handle = ClaudeCodeSessionHandle(spec=spec, cli_path="/nonexistent/claude", limits_cache={})
    with pytest.raises(EngineCLINotFoundError):
        await handle.start()
    return captured


async def test_api_key_connection_never_uses_host_state_dir_and_strips_host_secrets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    host_claude = tmp_path / "host-home" / ".claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(host_claude))
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "jwt-signing-secret")
    monkeypatch.setenv("SOME_SERVICE_ACCESS_TOKEN", "svc-token")
    monkeypatch.setenv("ARCREEL_HARMLESS_FLAG", "kept")
    connection = AgentConnection(
        id=7,
        display_name="Anthropic",
        auth_mode="api_key",
        protocol="anthropic",
        api_key="sk-upstream",
        state_dir=str(host_claude),
    )

    env = await _spawned_env(
        monkeypatch,
        tmp_path,
        connection,
        {
            "ANTHROPIC_API_KEY": "sk-upstream",
            "ARCREEL_API_TOKEN": "embedded-jwt",
            "CLAUDE_CONFIG_DIR": str(host_claude),
        },
    )

    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "data" / "runtime" / "claude-api-state" / "7")
    assert "AUTH_TOKEN_SECRET" not in env
    assert "SOME_SERVICE_ACCESS_TOKEN" not in env
    assert env["ARCREEL_HARMLESS_FLAG"] == "kept"
    assert env["ANTHROPIC_API_KEY"] == "sk-upstream"
    assert env["ARCREEL_API_TOKEN"] == "embedded-jwt"


@pytest.mark.parametrize("state_dir", [None, "~/.claude"])
async def test_default_subscription_uses_native_login(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state_dir: str | None
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "parent-config"))
    connection = AgentConnection(
        id=8, display_name="Claude subscription", auth_mode="subscription", state_dir=state_dir
    )

    env = await _spawned_env(monkeypatch, tmp_path, connection, {})

    assert "CLAUDE_CONFIG_DIR" not in env


async def test_subscription_connection_keeps_its_configured_state_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    connection = AgentConnection(
        id=8,
        display_name="Claude subscription",
        auth_mode="subscription",
        state_dir=str(tmp_path / "sub-state"),
    )

    env = await _spawned_env(monkeypatch, tmp_path, connection, {})

    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "sub-state")


@pytest.mark.parametrize("configured", ["~/.claude", "relative", "absolute"])
async def test_oauth_login_and_status_use_the_same_selected_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, configured: str
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "parent-config"))
    config_dirs = {}
    spawn = asyncio.create_subprocess_exec

    async def fake_cli(_cli: str, *args: str, env: dict[str, str], **kwargs: Any):
        if args[0] == "auth":
            config_dirs[args[1]] = env.get("CLAUDE_CONFIG_DIR")
        return await spawn(sys.executable, "-c", """print('{"loggedIn": true}')""", env=env, **kwargs)

    stub_cli_spawn(monkeypatch, fake_cli)
    monkeypatch.chdir(tmp_path)
    state_dir = str(tmp_path / "oauth") if configured == "absolute" else configured
    driver = ClaudeCodeDriver(default_cli_path=sys.executable)
    login = await driver.start_oauth_login(state_dir=state_dir)

    assert login.status == "completed"
    expected = None if configured == "~/.claude" else str(tmp_path / state_dir)
    connection = AgentConnection(id=8, auth_mode="subscription", state_dir=state_dir)
    project = tmp_path / "project"
    project.mkdir()
    session_env = await _spawned_env(monkeypatch, project, connection, {})
    assert config_dirs == {"login": expected, "status": expected}
    assert session_env.get("CLAUDE_CONFIG_DIR") == expected
