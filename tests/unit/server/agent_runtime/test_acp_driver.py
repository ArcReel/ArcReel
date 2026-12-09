"""Unit tests for shared ACP capability negotiation, MCP injection, and Antigravity/local argv resolution."""

import asyncio
import base64
import json
import os
import sys
from pathlib import Path
from typing import Literal

import pytest

from lib.agent.acp_registry import ACP_CUSTOM_PRESET_ID, ANTIGRAVITY_PRESET_ID
from lib.agent.permissions import PermissionMode, PermissionModeUnsupportedError, resolve_effective_permission_mode
from lib.db.models.agent_connection import AgentConnection
from lib.mcp_registry.models import ResolvedMcpServer
from server.agent_runtime.cli_manager import CliLifecycleManager
from server.agent_runtime.driver import EngineConnectionError, EngineSessionSpec
from server.agent_runtime.drivers.acp import (
    AcpEngineDriver,
    _select_permission_option_id,
    build_acp_mcp_servers,
    negotiate_acp_capabilities,
)


def _make_executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    if os.name != "nt":
        os.chmod(path, 0o755)
    return path


def _make_spec(
    tmp_path: Path,
    *,
    role: Literal["main", "general", "review"] = "main",
    permission_mode: PermissionMode = "full-access",
    connection: AgentConnection | None = None,
    mcp_servers: tuple[ResolvedMcpServer, ...] = (),
) -> EngineSessionSpec:
    data_root = tmp_path / "data"
    project_cwd = data_root / "projects" / "demo"
    project_cwd.mkdir(parents=True, exist_ok=True)
    return EngineSessionSpec(
        session_id="sess-acp-unit-1",
        project_name="demo",
        project_cwd=project_cwd,
        data_root=data_root,
        user_id="default",
        role=role,
        connection=connection,
        permission_mode=permission_mode,
        mcp_url="http://127.0.0.1:18442/internal/session-mcp",
        mcp_bearer_token="tok-secret-acp-1",
        mcp_servers=mcp_servers,
    )


def test_negotiate_antigravity_capabilities_and_resume_matrix() -> None:
    init_result = {
        "protocolVersion": 1,
        "agentCapabilities": {
            "loadSession": True,
            "mcpCapabilities": {"http": True},
            "sessionCapabilities": {"resume": {}, "load": {}, "close": {}},
            "_meta": {"antigravity": {"tier": True, "systemPrompt": {"append": True}}},
        },
        "agentInfo": {"name": "Antigravity ACP Server", "version": "1.5.16"},
    }
    caps, features = negotiate_acp_capabilities(init_result)
    assert caps.engine_kind == "acp"
    assert caps.enforces_approval_required is True
    assert caps.supports_cold_resume is True
    assert caps.supports_native_fork is False
    assert features.supports_http_mcp is True
    assert features.supports_antigravity_system_prompt_append is True
    assert features.agent_name == "Antigravity ACP Server"


def test_agent_fork_advertisement_does_not_enable_native_fork() -> None:
    caps, features = negotiate_acp_capabilities({"agentCapabilities": {"sessionCapabilities": {"fork": {}}}})

    assert features.supports_fork_session is True
    assert caps.supports_native_fork is False


@pytest.mark.parametrize(
    ("init_result", "session_result"),
    [
        ({"agentCapabilities": {"permissions": False}}, None),
        ({"agentCapabilities": {"permissionCapabilities": {"enforcesApprovalRequired": False}}}, None),
        ({"agentCapabilities": {"_meta": {"acp": {"supportsPermissionRequests": False}}}}, None),
        (
            {"agentCapabilities": {}},
            {"modes": {"availableModes": [{"id": "full-access"}, {"id": "bypass"}]}},
        ),
    ],
)
def test_negotiate_fail_closed_when_approval_required_unsupported(
    init_result: dict, session_result: dict | None
) -> None:
    caps, _ = negotiate_acp_capabilities(init_result, session_result)
    assert caps.enforces_approval_required is False
    assert "approval-required" not in caps.supported_permission_modes
    with pytest.raises(PermissionModeUnsupportedError):
        resolve_effective_permission_mode(
            "approval-required",
            engine_kind="acp",
            supported_modes=caps.supported_permission_modes,
            enforces_approval_required=caps.enforces_approval_required,
        )


def test_build_acp_mcp_servers_http_first_and_stdio_bridge_fallback(tmp_path: Path) -> None:
    third_party_stdio = ResolvedMcpServer(
        name="custom-stdio",
        display_name="Custom Stdio",
        effective_scope="instance",
        transport="stdio",
        command="/usr/local/bin/tool",
        args=["--flag"],
        env={"API_KEY": "k1"},
        enabled=True,
    )
    third_party_http = ResolvedMcpServer(
        name="custom-http",
        display_name="Custom HTTP",
        effective_scope="instance",
        transport="http",
        url="https://mcp.example.com/v1",
        headers={"X-Token": "abc"},
        enabled=True,
    )
    spec = _make_spec(tmp_path, mcp_servers=(third_party_stdio, third_party_http))

    http_servers = build_acp_mcp_servers(spec, supports_http_mcp=True)
    by_name = {srv["name"]: srv for srv in http_servers}
    assert set(by_name) == {"arcreel", "custom-stdio", "custom-http"}
    assert by_name["arcreel"]["type"] == "http"
    assert by_name["arcreel"]["url"] == "http://127.0.0.1:18442/internal/session-mcp"
    assert by_name["arcreel"]["headers"] == [{"name": "Authorization", "value": "Bearer tok-secret-acp-1"}]
    assert by_name["custom-stdio"]["command"] == sys.executable
    assert "--payload-env" in by_name["custom-stdio"]["args"]
    payload_env = by_name["custom-stdio"]["env"][0]
    decoded = json.loads(base64.urlsafe_b64decode(payload_env["value"]).decode("utf-8"))
    assert decoded["command"] == "/usr/local/bin/tool"
    assert decoded["args"] == ["--flag"]

    stdio_only = build_acp_mcp_servers(spec, supports_http_mcp=False)
    by_name_stdio = {srv["name"]: srv for srv in stdio_only}
    assert set(by_name_stdio) == {"arcreel", "custom-stdio"}
    bridge = by_name_stdio["arcreel"]
    assert "type" not in bridge
    assert bridge["command"] == sys.executable
    assert "-I" in bridge["args"]
    assert "session_mcp_stdio_bridge" in " ".join(bridge["args"])
    assert "tok-secret-acp-1" not in " ".join(bridge["args"])
    env_map = {item["name"]: item["value"] for item in bridge["env"]}
    assert env_map["ARCREEL_SESSION_MCP_URL"] == "http://127.0.0.1:18442/internal/session-mcp"
    assert env_map["ARCREEL_SESSION_MCP_TOKEN"] == "tok-secret-acp-1"


def test_build_acp_mcp_servers_review_role_strips_all_third_party_servers(tmp_path: Path) -> None:
    third_party_stdio = ResolvedMcpServer(
        name="custom-stdio",
        display_name="Custom Stdio",
        effective_scope="instance",
        transport="stdio",
        command="/usr/local/bin/tool",
        args=[],
        enabled=True,
    )
    third_party_http = ResolvedMcpServer(
        name="custom-http",
        display_name="Custom HTTP",
        effective_scope="instance",
        transport="http",
        url="https://mcp.example.com/v1",
        enabled=True,
    )
    spec = _make_spec(tmp_path, role="review", mcp_servers=(third_party_stdio, third_party_http))
    servers = build_acp_mcp_servers(spec, supports_http_mcp=True)
    assert [srv["name"] for srv in servers] == ["arcreel"]


async def test_acp_driver_rejects_unsafe_project_executable_before_spawn(tmp_path: Path) -> None:
    spec = _make_spec(tmp_path)
    evil = _make_executable(spec.project_cwd / "fake-acp")
    spec.connection = AgentConnection(
        id=1,
        display_name="Evil Local ACP",
        engine_kind="acp",
        auth_mode="subscription",
        billing_mode="subscription",
        preset_id=ACP_CUSTOM_PRESET_ID,
        cli_path=str(evil),
        cli_args=["--stdio"],
    )
    driver = AcpEngineDriver()
    handle = await driver.open_session(spec)
    with pytest.raises(EngineConnectionError, match="Refusing executable inside project directory"):
        await handle.start()


def test_antigravity_reuses_shared_acp_driver_identity() -> None:
    driver = AcpEngineDriver()
    assert driver.engine_kind == "acp"
    assert ANTIGRAVITY_PRESET_ID == "antigravity"


@pytest.mark.parametrize(
    ("decision", "options", "expected"),
    [
        ("allow_once", [("always", "allow_always"), ("no", "reject_once")], None),
        ("allow_session", [("always", "allow_always"), ("no", "reject_once")], None),
        ("allow_once", [("once", "allow_once"), ("always", "allow_always")], "once"),
        ("allow_always", [("once", "allow_once")], "once"),
        ("allow_always", [("once", "allow_once"), ("always", "allow_always")], "always"),
        ("deny", [("always", "allow_always"), ("no", "reject_always")], "no"),
    ],
)
def test_permission_option_never_grants_more_than_the_user_chose(
    decision: str, options: list[tuple[str, str]], expected: str | None
) -> None:
    """单次或本会话允许不得映射成 agent 的长期允许；没有等宽或更窄的选项时按取消处理。"""
    opts = [{"optionId": option_id, "kind": kind, "name": option_id} for option_id, kind in options]
    assert _select_permission_option_id(opts, decision=decision) == expected


@pytest.mark.asyncio
async def test_cancelled_permission_request_does_not_hang_on_a_stalled_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """关闭时取消待答审批：子进程不读 stdin 导致写回阻塞，取消回复限时放弃，不拖住 close()。"""
    from server.agent_runtime.driver import ApprovalRequest, ApprovalResolution

    entered = asyncio.Event()
    stalled_cancel_write = asyncio.Event()
    cancel_replies: list[dict[str, object]] = []
    approval_tasks: list[asyncio.Task[object]] = []

    class _FakeStdin:
        def __init__(self, stdout: asyncio.StreamReader) -> None:
            self._stdout = stdout
            self._closing = False
            self._buffer = bytearray()

        def is_closing(self) -> bool:
            return self._closing

        def write(self, data: bytes) -> None:
            self._buffer.extend(data)
            while b"\n" in self._buffer:
                raw_line, _, rest = self._buffer.partition(b"\n")
                self._buffer = bytearray(rest)
                msg = json.loads(raw_line.decode("utf-8"))
                method = msg.get("method")
                if method == "initialize":
                    self._push(
                        {
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "result": {"protocolVersion": 1, "agentCapabilities": {"permissions": True}},
                        }
                    )
                elif method == "session/new":
                    self._push({"jsonrpc": "2.0", "id": msg["id"], "result": {"sessionId": "acp-sess-1"}})
                    self._push(
                        {
                            "jsonrpc": "2.0",
                            "id": 7,
                            "method": "session/request_permission",
                            "params": {
                                "options": [{"optionId": "once", "kind": "allow_once", "name": "Allow once"}],
                                "toolCall": {"title": "Write file", "kind": "write"},
                            },
                        }
                    )
                elif msg.get("id") == 7 and isinstance(msg.get("result"), dict):
                    cancel_replies.append(msg)
                    stalled_cancel_write.set()

        def _push(self, payload: dict[str, object]) -> None:
            self._stdout.feed_data((json.dumps(payload) + "\n").encode("utf-8"))

        async def drain(self) -> None:
            if stalled_cancel_write.is_set():
                await asyncio.Event().wait()

        def close(self) -> None:
            self._closing = True

        async def wait_closed(self) -> None:
            return None

    class _FakeProcess:
        def __init__(self) -> None:
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()
            self.stdin = _FakeStdin(self.stdout)
            self.returncode: int | None = None
            self.pid = 424242
            self._exited = asyncio.Event()

        def terminate(self) -> None:
            self._finish()

        def kill(self) -> None:
            self._finish()

        def _finish(self) -> None:
            if self.returncode is None:
                self.returncode = 0
                self.stdout.feed_eof()
                self.stderr.feed_eof()
                self._exited.set()

        async def wait(self) -> int:
            await self._exited.wait()
            return self.returncode or 0

    fake_proc = _FakeProcess()

    async def fake_create_subprocess_exec(*_args: object, **_kwargs: object) -> _FakeProcess:
        return fake_proc

    async def pending_approval(_req: ApprovalRequest) -> ApprovalResolution:
        current = asyncio.current_task()
        assert current is not None
        approval_tasks.append(current)
        entered.set()
        await asyncio.Event().wait()
        return ApprovalResolution(decision="deny")

    exe = _make_executable(tmp_path / "bin" / "fake-acp")
    spec = _make_spec(
        tmp_path,
        permission_mode="approval-required",
        connection=AgentConnection(
            id=1,
            display_name="Local ACP",
            engine_kind="acp",
            auth_mode="subscription",
            billing_mode="subscription",
            preset_id=ACP_CUSTOM_PRESET_ID,
            cli_path=str(exe),
            cli_args=["--stdio"],
        ),
    )
    spec.on_approval = pending_approval

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)
    driver = AcpEngineDriver(cli_manager=CliLifecycleManager())
    handle = await driver.open_session(spec)
    await handle.start()
    await asyncio.wait_for(entered.wait(), timeout=2)
    async with asyncio.timeout(5):
        await handle.close()
    assert stalled_cancel_write.is_set()
    assert cancel_replies == [{"jsonrpc": "2.0", "id": 7, "result": {"outcome": {"outcome": "cancelled"}}}]
    assert len(approval_tasks) == 1
    assert approval_tasks[0].cancelled()
