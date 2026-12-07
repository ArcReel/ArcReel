from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.util import await_only

from lib.db.models.api_call import ApiCall
from server.agent_runtime.driver import ApprovalResolution, DriverRegistry, EngineConnectionError
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver
from server.agent_runtime.event_log import EventLogService, EventLogStore
from server.agent_runtime.models import LiveMessage
from server.agent_runtime.session_branch import SessionBranchService
from server.agent_runtime.session_manager import SessionManager, UnrecordedMessageError
from server.agent_runtime.session_store import SessionMetaStore
from tests.unit.server.agent_runtime.cli_process_support import (
    CliProcess,
    database_event,
    set_effective_uid,
    stub_cli_spawn,
)


@pytest.fixture
async def cli_runtime(tmp_path: Path, db_factory, monkeypatch: pytest.MonkeyPatch):
    processes: list[CliProcess] = []

    async def spawn(*argv: str, **kwargs: Any) -> CliProcess:
        proc = CliProcess(argv)
        processes.append(proc)
        return proc

    stub_cli_spawn(monkeypatch, spawn)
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
    origin = await manager.send_new_session("demo", "first")
    original_meta = await manager.meta_store.get(origin)
    parent = original_meta.engine_thread_id
    anchor = str(uuid4())
    source = processes[0]
    async with manager.stream_messages(origin) as stream, asyncio.timeout(3):
        source.emit(type="system", subtype="session_state_changed", state="running")
        source.emit(type="assistant", uuid=anchor, message={"content": [{"type": "text", "text": "answer"}]})
        source.emit(type="system", subtype="session_state_changed", state="idle")
        async for item in stream:
            if isinstance(item, LiveMessage) and item.message.get("status") == "completed":
                break
    accepted = await manager.send_message(origin, "old second", meta=original_meta)
    branch = await SessionBranchService(
        meta_store=manager.meta_store, event_log=EventLogService(manager.event_log_store)
    ).branch(origin, accepted["entry"]["uuid"])
    sid = branch.session_id
    meta = await manager.meta_store.get(sid)
    await manager.send_message(
        sid,
        "rewrite",
        meta=meta,
        fork_from_thread_id=branch.fork_from_thread_id,
        fork_anchor_uuid=branch.fork_anchor_uuid,
    )
    fork = processes[1]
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
    assert f"--resume={thread_id}" in processes[2].argv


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


async def test_disconnect_removes_unconfirmed_write_and_continues_subscription(cli_runtime) -> None:
    manager, processes = cli_runtime
    sid = await manager.send_new_session("demo", "first")
    meta = await manager.meta_store.get(sid)
    queued = (await manager.send_message(sid, "second", meta=meta, client_key="second"))["queued_message"]
    async with manager.stream_messages(sid) as stream, asyncio.timeout(4):
        processes[0].exit(17)
        async for item in stream:
            if isinstance(item, LiveMessage) and item.message.get("op") == "remove":
                assert item.message["id"] == queued["id"]
                break
        assert not manager.get_queued_messages_snapshot(sid)
        with pytest.raises(UnrecordedMessageError):
            await manager.send_message(sid, "second", meta=meta, client_key="second")
        await manager.send_message(sid, "continue", meta=meta, client_key="next")
        assert f"--resume={meta.engine_thread_id}" in processes[1].argv
        assert [f["message"]["content"] for proc in processes for f in proc.written if f["type"] == "user"] == [
            "first",
            "second",
            "continue",
        ]
        async for item in stream:
            if isinstance(item, LiveMessage) and item.message.get("entry", {}).get("content") == [
                {"type": "text", "text": "continue"}
            ]:
                break
        else:
            pytest.fail("Original subscription ended before receiving the continuation")


@pytest.mark.parametrize("busy", [True, False])
async def test_closed_stdin_before_write_allows_same_client_key_retry(cli_runtime, busy) -> None:
    manager, processes = cli_runtime
    sid = await manager.send_new_session("demo", "first")
    proc = processes[0]
    meta = await manager.meta_store.get(sid)
    if not busy:
        async with manager.stream_messages(sid) as stream, asyncio.timeout(3):
            proc.emit(type="system", subtype="session_state_changed", state="running")
            proc.emit(type="system", subtype="session_state_changed", state="idle")
            async for item in stream:
                if isinstance(item, LiveMessage) and item.message.get("status") == "completed":
                    break
    status = await manager.get_status(sid)
    proc.stdin.is_closing.side_effect = lambda: True
    try:
        with pytest.raises(EngineConnectionError):
            await manager.send_message(sid, "retry me", meta=meta, client_key="same")
    finally:
        proc.stdin.is_closing.side_effect = lambda: False
    assert await manager.find_accepted_message(sid, "same") is None
    assert await manager.get_status(sid) == status
    await manager.send_message(sid, "retry me", meta=meta, client_key="same")
    assert proc.written[-1]["message"]["content"] == "retry me"


async def test_send_now_cancellation_event_precedes_control_reply(cli_runtime) -> None:
    manager, processes = cli_runtime
    sid = await manager.send_new_session("demo", "first")
    meta = await manager.meta_store.get(sid)
    item = (await manager.send_message(sid, "urgent", meta=meta, client_key="urgent"))["queued_message"]
    proc = processes[0]
    old_uuid = proc.written[-1]["uuid"]
    cancel_requested = asyncio.Event()

    def receive(raw):
        frame = json.loads(raw)
        if frame.get("request", {}).get("subtype") == "cancel_async_message":
            proc.written.append(frame)
            cancel_requested.set()
        else:
            proc.receive(raw)

    proc.stdin.write.side_effect = receive
    async with manager.stream_messages(sid) as stream, asyncio.timeout(4):
        task = asyncio.create_task(manager.send_queued_message_now(sid, item["id"]))
        await cancel_requested.wait()
        req_id = proc.written[-1]["request_id"]
        proc.emit(type="command_lifecycle", command_uuid=old_uuid, state="cancelled")
        proc.emit(type="assistant", message={"content": [{"type": "text", "text": "barrier"}]})
        async for event in stream:
            if isinstance(event, LiveMessage) and event.message.get("type") == "log_entry":
                break
        proc.emit(
            type="control_response",
            response={"subtype": "success", "request_id": req_id, "response": {"cancelled": True}},
        )
        assert await task == "sent"
        frame = proc.written[-1]
        assert frame["priority"] == "now"
        proc.emit(type="command_lifecycle", command_uuid=frame["uuid"], state="started")
        proc.emit(type="system", subtype="session_state_changed", state="running")
        proc.emit(type="system", subtype="session_state_changed", state="idle")
        async for event in stream:
            if isinstance(event, LiveMessage) and event.message.get("status") == "completed":
                break
        assert (await manager.event_log_store.find_by_client_key(sid, "urgent"))["uuid"] == item["id"]


async def test_resolved_approval_excluded_during_rule_commit_and_conflict_rejected(cli_runtime, db_factory) -> None:
    manager, processes = cli_runtime
    sid = await manager.send_new_session("demo", "first", permission_mode="approval-required")
    proc = processes[0]
    entered, release = asyncio.Event(), asyncio.Event()

    def gate_commit(conn):
        entered.set()
        await_only(release.wait())

    tool = {"subtype": "can_use_tool", "tool_name": "Edit"}
    async with manager.stream_messages(sid) as stream, asyncio.timeout(4):
        proc.emit(type="control_request", request_id="a", request=tool)
        async for event in stream:
            if isinstance(event, LiveMessage) and event.message.get("type") == "approval":
                break
        (request,) = await manager.get_pending_approvals_snapshot(sid)
        with database_event(db_factory.kw["bind"].sync_engine, "commit", gate_commit):
            decision = asyncio.create_task(
                manager.respond_approval(sid, request["approval_id"], ApprovalResolution(decision="allow_always"))
            )
            try:
                await entered.wait()
                assert not decision.done()
                assert await manager.get_pending_approvals_snapshot(sid) == []
                with pytest.raises(FileNotFoundError):
                    await manager.respond_approval(sid, request["approval_id"], ApprovalResolution(decision="deny"))
            finally:
                release.set()
                await decision
        await proc.response_written.wait()
        await manager.send_new_session("demo", "another session", permission_mode="approval-required")
        other = processes[-1]
        other.emit(type="control_request", request_id="b", request=tool)
        await other.response_written.wait()
        response = other.written[-1]["response"]
        assert response["request_id"] == "b"
        assert response["response"]["behavior"] == "allow"


async def test_interrupt_rejection_preserves_engine_failure(cli_runtime) -> None:
    manager, processes = cli_runtime
    sid = await manager.send_new_session("demo", "first")
    proc = processes[0]

    def reject(raw):
        frame = json.loads(raw)
        if frame.get("request", {}).get("subtype") == "interrupt":
            proc.emit(
                type="control_response",
                response={"subtype": "error", "request_id": frame["request_id"], "error": "interrupt rejected"},
            )
        else:
            proc.receive(raw)

    proc.stdin.write.side_effect = reject
    with pytest.raises(EngineConnectionError, match="interrupt rejected"):
        await manager.interrupt_session(sid)
    async with manager.stream_messages(sid) as stream, asyncio.timeout(3):
        proc.emit(type="system", subtype="session_state_changed", state="running")
        proc.emit(type="result", subtype="error_during_execution", is_error=True)
        proc.emit(type="system", subtype="session_state_changed", state="idle")
        async for item in stream:
            if isinstance(item, LiveMessage) and item.message.get("type") == "runtime_status":
                assert item.message["status"] == "error"
                break


async def test_ambiguous_drain_failure_keeps_same_key(cli_runtime):
    manager, processes = cli_runtime
    sid = await manager.send_new_session("demo", "first")
    meta = await manager.meta_store.get(sid)
    proc = processes[0]
    proc.stdin.drain.side_effect = BrokenPipeError("drain failed")
    with pytest.raises(BrokenPipeError):
        await manager.send_message(sid, "uncertain", meta=meta, client_key="uncertain")
    proc.stdin.drain.side_effect = None
    accepted = await manager.send_message(sid, "uncertain", meta=meta, client_key="uncertain")
    assert accepted["queued_message"]["id"]
    assert len([f for f in proc.written if f.get("message", {}).get("content") == "uncertain"]) == 1


@pytest.mark.parametrize("recorded", [True, False])
async def test_unbound_cold_session_requires_empty_history_for_fresh_thread(cli_runtime, recorded):
    from server.agent_runtime.session_manager import AgentStartupError

    manager, processes = cli_runtime
    sid = str(uuid4())
    meta = await manager.meta_store.create("demo", sid)
    if recorded:
        await manager.event_log_store.append(sid, [{"type": "user", "uuid": "past", "content": []}])
        with pytest.raises(AgentStartupError, match="native thread binding"):
            await manager.send_message(sid, "continue", meta=meta)
        assert not processes
    else:
        await manager.send_message(sid, "first", meta=meta)
        assert not any(arg.startswith("--resume=") for arg in processes[0].argv)
        thread = (await manager.meta_store.get(sid)).engine_thread_id
        assert thread != sid
        assert f"--session-id={thread}" in processes[0].argv


@pytest.mark.parametrize("initial_uid", [0, 1000])
async def test_default_permission_tracks_identity_across_cold_resume(cli_runtime, monkeypatch, initial_uid):
    manager, processes = cli_runtime
    set_effective_uid(monkeypatch, initial_uid)
    sid = await manager.send_new_session("demo", "first")
    meta = await manager.meta_store.get(sid)
    argv = processes[0].argv
    if initial_uid == 0:
        assert meta.permission_mode == "auto-accept-edits"
        assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
        assert "--allow-dangerously-skip-permissions" not in argv
        assert "bypassPermissions" not in argv
    else:
        assert meta.permission_mode == "full-access"
        assert argv[argv.index("--permission-mode") + 1] == "bypassPermissions"
        assert "--allow-dangerously-skip-permissions" in argv

    await manager.close_session(sid)
    set_effective_uid(monkeypatch, 0)
    await manager.send_message(sid, "continue", meta=meta)
    resumed = processes[1].argv
    assert f"--resume={meta.engine_thread_id}" in resumed
    assert resumed[resumed.index("--permission-mode") + 1] == "acceptEdits"
    assert "--allow-dangerously-skip-permissions" not in resumed
    assert "bypassPermissions" not in resumed
    assert (await manager.meta_store.get(sid)).permission_mode == "auto-accept-edits"
