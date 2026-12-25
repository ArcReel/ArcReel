"""Unit tests for shared ACP capability negotiation, MCP injection, and Antigravity/local argv resolution."""

import asyncio
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Literal

import pytest

from lib.agent.acp_registry import ACP_CUSTOM_PRESET_ID
from lib.agent.permissions import PermissionMode, PermissionModeUnsupportedError, resolve_effective_permission_mode
from lib.db.models.agent import Agent
from lib.mcp_registry.models import ResolvedMcpServer
from server.agent_runtime.cli_manager import CliLifecycleManager
from server.agent_runtime.driver import EngineSessionSpec
from server.agent_runtime.drivers.acp import (
    AcpEngineDriver,
    _select_permission_option_id,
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
    role: Literal["main", "general", "probe"] = "main",
    permission_mode: PermissionMode = "full-access",
    connection: Agent | None = None,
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


@pytest.mark.parametrize("medium", ["medium", "default"])
def test_negotiate_parses_config_options_and_gracefully_handles_custom_modes(medium: str) -> None:
    caps, features = negotiate_acp_capabilities(
        {"agentCapabilities": {"sessionCapabilities": {"fork": {}}}},
        {
            "modes": {"availableModes": [{"id": "code"}, {"id": "architect"}]},
            "configOptions": [
                {"id": "model", "category": "model", "options": [{"value": "gemini-4-neon"}]},
                {
                    "id": "thought_level",
                    "category": "thought_level",
                    "options": [{"value": "low"}, {"value": medium}, {"value": "high"}],
                },
            ],
        },
    )
    assert caps.supports_native_fork is False
    assert features.supports_fork_session is True
    assert caps.supports_hot_effort_switch is True
    assert caps.supports_context_usage is True
    assert caps.supports_hot_model_switch is True
    assert "auto" in caps.supported_permission_modes
    assert features.reasoning_config_id == "thought_level"
    assert features.reasoning_option_values == ("low", medium, "high")
    assert caps.native_reasoning_efforts == {"low": "low", "medium": medium, "high": "high"}


@pytest.mark.parametrize(
    ("decision", "options", "expected"),
    [
        ("allow_once", [("always", "allow_always"), ("no", "reject_once")], None),
        ("allow_session", [("always", "allow_always"), ("no", "reject_once")], None),
        ("allow_once", [("once", "allow_once"), ("always", "allow_always")], "once"),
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
        def __init__(self, stdout: asyncio.StreamReader, on_close: Callable[[], None]) -> None:
            self._stdout = stdout
            self._on_close = on_close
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
            self._on_close()

        async def wait_closed(self) -> None:
            return None

    class _FakeProcess:
        def __init__(self) -> None:
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()
            self.stdin = _FakeStdin(self.stdout, self._finish)
            self.returncode: int | None = None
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
        connection=Agent(
            id=1,
            display_name="Local ACP",
            engine_kind="acp",
            source_kind="oauth",
            billing_mode="subscription",
            preset_id=ACP_CUSTOM_PRESET_ID,
            cli_path=str(exe),
            cli_args=["--stdio"],
        ),
    )
    spec.on_approval = pending_approval

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)
    monkeypatch.setattr("server.agent_runtime.drivers.acp._CANCEL_REPLY_TIMEOUT_S", 0.05)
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
