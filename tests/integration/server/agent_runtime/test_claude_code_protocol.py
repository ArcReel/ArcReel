from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from lib.db.models.api_call import ApiCall
from server.agent_runtime.driver import ApprovalResolution, DriverRegistry
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver
from server.agent_runtime.event_log import EventLogStore
from server.agent_runtime.models import LiveMessage
from server.agent_runtime.session_manager import SessionManager
from server.agent_runtime.session_store import SessionMetaStore


class CliProcess:
    def __init__(self, argv: tuple[str, ...]) -> None:
        self.argv = argv
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        self.stdin = Mock(spec=asyncio.StreamWriter)
        self.stdin.write.side_effect = self.receive
        self.stdin.close.side_effect = lambda: self.exit(0)
        self.stdin.is_closing.side_effect = lambda: self.returncode is not None
        self.written: list[dict[str, Any]] = []
        self.response_written = asyncio.Event()
        self.returncode: int | None = None
        self.exited = asyncio.Event()

    def receive(self, raw: bytes) -> None:
        frame = json.loads(raw)
        self.written.append(frame)
        if frame["type"] == "control_response":
            self.response_written.set()
        if frame["type"] == "control_request":
            self.emit(type="control_response", response={"subtype": "success", "request_id": frame["request_id"]})

    def emit(self, **frame: Any) -> None:
        self.stdout.feed_data((json.dumps(frame) + "\n").encode())

    def exit(self, code: int) -> None:
        self.returncode = code
        self.stdout.feed_eof()
        self.stderr.feed_eof()
        self.exited.set()

    async def wait(self) -> int | None:
        await self.exited.wait()
        return self.returncode


@pytest.fixture
async def cli_runtime(tmp_path: Path, db_factory, monkeypatch: pytest.MonkeyPatch):
    processes: list[CliProcess] = []

    async def spawn(*argv: str, **kwargs: Any) -> CliProcess:
        proc = CliProcess(argv)
        processes.append(proc)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    manager = SessionManager(
        tmp_path,
        SessionMetaStore(session_factory=db_factory),
        data_root=tmp_path,
        event_log_store=EventLogStore(session_factory=db_factory),
        drivers=DriverRegistry({"claude_code": ClaudeCodeDriver(default_cli_path=sys.executable)}),
    )
    try:
        yield manager, processes
    finally:
        await manager.shutdown_gracefully()


async def test_process_exit_settles_observed_usage_and_reopens_thread(cli_runtime, db_factory) -> None:
    manager, processes = cli_runtime
    sid = await manager.send_new_session("demo", "first")
    proc = processes[0]
    proc.emit(type="system", subtype="session_state_changed", state="running")
    proc.emit(
        type="assistant",
        message={"id": "request-1", "model": "claude-sonnet-4-6", "content": [], "usage": {"output_tokens": 7}},
    )
    async with manager.stream_messages(sid) as stream, asyncio.timeout(3):
        proc.exit(17)
        async for item in stream:
            if isinstance(item, LiveMessage) and item.message.get("type") == "runtime_status":
                assert item.message["status"] == "error"
                assert item.message["subtype"] == "engine_error"
                assert "17" in item.message["error"]
                break
    meta = await manager.meta_store.get(sid)
    assert meta.status == "error"
    async with db_factory() as db:
        row = (await db.scalars(select(ApiCall).where(ApiCall.session_id == sid))).one()
        assert (row.status, row.prompt, row.output_tokens) == ("failed", "first", 7)
    assert sid not in manager.sessions
    await manager.send_message(sid, "retry", meta=meta)
    assert f"--resume={meta.engine_thread_id}" in processes[1].argv
    assert processes[1].written[-1]["message"]["content"] == "retry"


async def test_native_fork_persists_cli_thread_for_cold_resume(cli_runtime) -> None:
    manager, processes = cli_runtime
    parent, sid, anchor = (str(uuid4()) for _ in range(3))
    meta = await manager.meta_store.create("demo", sid)
    await manager.send_message(sid, "rewrite", meta=meta, fork_from_thread_id=parent, fork_anchor_uuid=anchor)
    fork = processes[0]
    binding = await manager.meta_store.get(sid)
    assert binding.engine_thread_id
    thread_id = str(UUID(binding.engine_thread_id))
    assert thread_id not in (parent, sid)
    assert {
        f"--resume={parent}",
        "--fork-session",
        f"--resume-session-at={anchor}",
        f"--session-id={thread_id}",
    } <= set(fork.argv)
    assert fork.written[-1]["session_id"] == thread_id
    async with manager.stream_messages(sid) as stream, asyncio.timeout(3):
        fork.emit(type="system", subtype="session_state_changed", state="running")
        fork.emit(type="result", subtype="success")
        fork.emit(type="system", subtype="session_state_changed", state="idle")
        async for item in stream:
            if isinstance(item, LiveMessage) and item.message.get("status") == "completed":
                break
    await manager.close_session(sid)
    await manager.send_message(sid, "continue", meta=binding)
    assert f"--resume={thread_id}" in processes[1].argv


@pytest.mark.parametrize("cancel_question", [True, False], ids=["question", "approval"])
async def test_control_cancel_removes_only_matching_pending_interaction(cli_runtime, cancel_question: bool) -> None:
    manager, processes = cli_runtime
    sid = await manager.send_new_session("demo", "ask me", permission_mode="approval-required")
    proc = processes[0]
    async with manager.stream_messages(sid) as stream, asyncio.timeout(3):
        for request_id, tool in [("q", "AskUserQuestion"), ("a", "Edit")]:
            proc.emit(
                type="control_request", request_id=request_id, request={"subtype": "can_use_tool", "tool_name": tool}
            )
        received = set()
        async for item in stream:
            if isinstance(item, LiveMessage):
                received.add(item.message.get("type"))
            if {"ask_user_question", "approval"} <= received:
                break
        await manager.interrupt_session(sid)
        proc.emit(type="control_cancel_request", request_id="q" if cancel_question else "a")
        pending = manager.get_pending_questions_snapshot if cancel_question else manager.get_pending_approvals_snapshot
        await manager.sessions[sid].handle.get_context_usage()
        assert await pending(sid) == []
        if not cancel_question:
            async for item in stream:
                if isinstance(item, LiveMessage) and item.message.get("type") == "approval_resolved":
                    assert item.message["decision"] == "cancelled"
                    break
    if cancel_question:
        (approval,) = await manager.get_pending_approvals_snapshot(sid)
        await manager.respond_approval(sid, approval["approval_id"], ApprovalResolution(decision="allow_once"))
    else:
        (question,) = await manager.get_pending_questions_snapshot(sid)
        await manager.answer_user_question(sid, question["question_id"], {"answer": "yes"})
    await asyncio.wait_for(proc.response_written.wait(), 3)
    responses = [f["response"]["request_id"] for f in proc.written if f["type"] == "control_response"]
    assert responses == ["a" if cancel_question else "q"]
