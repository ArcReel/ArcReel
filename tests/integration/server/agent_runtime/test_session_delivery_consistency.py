import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from lib.db.base import DEFAULT_USER_ID
from lib.db.repositories.task_repo import TaskRepository
from lib.db.repositories.wakeup_delivery_repo import WakeupDeliveryRepository
from server.agent_runtime.attachments import MediaAttachmentRef
from server.agent_runtime.driver import ApprovalRequest, ApprovalResolution, EngineInputNotSentError
from server.agent_runtime.fake_driver import FakeEngineDriver, FakeTurnContext
from server.agent_runtime.models import LiveMessage
from server.agent_runtime.session_manager import QueuedMessageNotFoundError, UnrecordedMessageError
from server.agent_runtime.wakeup_delivery import wakeup_client_key
from tests.integration.server.agent_runtime.test_multi_engine_runtime import _make_runtime
from tests.invariant_profiles import io_property_settings


@pytest.fixture
async def conversation(tmp_path, example_database):
    async with _conversation(tmp_path, example_database) as state:
        yield state


@asynccontextmanager
async def _conversation(tmp_path, example_database):
    turns: asyncio.Queue[FakeTurnContext] = asyncio.Queue()

    async def manual_turn(ctx: FakeTurnContext) -> None:
        turns.put_nowait(ctx)

    driver = FakeEngineDriver(turn_handler=manual_turn)
    async with example_database(tmp_path / "runtime.db") as factory:
        service, _, _ = _make_runtime(tmp_path, driver, factory)
        try:
            sid = (await service.send_or_create("demo", "first"))["session_id"]
            async with asyncio.timeout(5):
                first = await turns.get()
            yield sid, first, service, driver, factory
        finally:
            await service.shutdown()


async def wait_message(stream, kind, **fields):
    async with asyncio.timeout(5):
        async for event in stream:
            if (
                isinstance(event, LiveMessage)
                and event.message.get("type") == kind
                and all(event.message.get(key) == value for key, value in fields.items())
            ):
                return event.message
    raise AssertionError(f"stream closed before {kind}")


def finish_turn(ctx: FakeTurnContext) -> None:
    for state in ("running", "idle"):
        ctx.emit({"type": "system", "subtype": "session_state_changed", "state": state})


async def change_db(factory, statement):
    async with factory() as db, db.begin():
        await db.execute(text(statement))


async def reject_user_writes(factory):
    await change_db(
        factory,
        "CREATE TRIGGER fail_user BEFORE INSERT ON agent_session_event_log WHEN NEW.entry_type = 'user' "
        "BEGIN SELECT RAISE(ABORT, 'rejected user entry'); END",
    )


@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError, EngineInputNotSentError])
async def test_media_follows_persisted_message_after_send_failure(conversation, monkeypatch, failure):
    sid, first, service, _, _ = conversation
    async with service.session_manager.stream_messages(sid) as stream:
        finish_turn(first)
        await wait_message(stream, "runtime_status", status="completed")

    async def chunks():
        yield b"clip"

    async def fail_send(*args, **kwargs):
        raise failure()

    store = await service.attachment_store("demo")
    upload = await store.upload("clip.wav", "audio/wav", None, chunks())
    ref = MediaAttachmentRef(attachment_id=upload["attachment_id"])
    folder = store.root / ref.attachment_id
    os.utime(folder / "pending", (1, 1))
    monkeypatch.setattr(first.handle, "send_message", fail_send)
    with pytest.raises(failure):
        await service.send_or_create("demo", "listen", session_id=sid, attachments=[ref], client_key="clip")

    if failure is EngineInputNotSentError:
        assert await service.event_log_store.find_by_client_key(sid, "clip") is None
        assert (folder / "pending").exists()
        return
    assert (folder / "attached").exists()
    assert json.loads((folder / "metadata.json").read_text())["session_id"] == sid
    # Replay repairs pending or interrupted uploads using only the stored message.
    marker = "pending" if failure is RuntimeError else "reserved"
    (folder / "attached").rename(folder / marker)
    replay = await service.send_or_create("demo", "listen", session_id=sid, client_key="clip")
    assert replay["entry"]["content"][0]["attachment_id"] == ref.attachment_id
    await store.upload("next.wav", "audio/wav", sid, chunks())
    assert (folder / "attached").exists()
    assert (store.project / upload["relative_path"]).read_bytes() == b"clip"


@pytest.mark.parametrize("queued", [False, True])
async def test_cancelled_media_send_recovers_persisted_owner_without_client_key(conversation, monkeypatch, queued):
    sid, _, service, driver, _ = conversation
    store = await service.attachment_store("demo")

    async def chunks():
        yield b"clip"

    upload = await store.upload("clip.wav", "audio/wav", None, chunks())
    ref = MediaAttachmentRef(attachment_id=upload["attachment_id"])
    if queued:
        inputs = service.session_manager.inputs
        enqueue = inputs.enqueue

        async def cancel_after_commit(*args):
            await enqueue(*args)
            raise asyncio.CancelledError

        monkeypatch.setattr(inputs, "enqueue", cancel_after_commit)
    else:
        driver.fail_next_send = asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await service.send_or_create("demo", "listen", session_id=sid if queued else None, attachments=[ref])
    owner = sid if queued else driver.opened_specs[-1].session_id
    folder = store.root / ref.attachment_id
    assert (folder / "attached").exists()
    assert json.loads((folder / "metadata.json").read_text())["session_id"] == owner


async def test_interrupted_turn_withdraws_outstanding_engine_approval(conversation):
    sid, first, service, _, _ = conversation
    manager = service.session_manager
    request = ApprovalRequest(approval_id="old", session_id=sid, category="edit", tool_name="Edit")
    async with manager.stream_messages(sid) as stream, asyncio.TaskGroup() as requests:
        first.emit({"type": "system", "subtype": "session_state_changed", "state": "running"})
        # Native requests run independently of the turn and can outlive the interrupt RPC.
        requests.create_task(first.request_approval(request))
        await wait_message(stream, "approval")
        await service.interrupt_session(sid)
        assert await manager.get_pending_approvals_snapshot(sid)
        first.emit({"type": "result", "subtype": "interrupted"})
        first.emit({"type": "system", "subtype": "session_state_changed", "state": "idle"})
        await wait_message(stream, "approval_resolved", approval_id="old", decision="cancelled")
        await wait_message(stream, "runtime_status", status="interrupted")
    with pytest.raises(FileNotFoundError):
        await service.respond_approval(sid, "old", ApprovalResolution(decision="allow_session"))


async def test_hot_switch_during_idle_usage_read_discards_old_snapshot(conversation):
    sid, first, service, driver, _ = conversation
    manager = service.session_manager
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed_usage():
        entered.set()
        await release.wait()
        return {"model": "old-model", "totalTokens": 123, "maxTokens": 200, "percentage": 61.5}

    driver.context_usage = delayed_usage
    async with manager.stream_messages(sid) as stream, asyncio.timeout(5):
        finish_turn(first)
        await entered.wait()
        try:
            await service.update_session_config("demo", sid, model_provided=True, model="claude-opus-4-6")
            await wait_message(stream, "context_usage", context_usage=None)
        finally:
            release.set()
        async for event in stream:
            if isinstance(event, LiveMessage):
                assert event.message.get("type") != "context_usage"
                if event.message.get("type") == "runtime_status":
                    assert event.message["status"] == "completed"
                    break
        else:
            pytest.fail("Stream closed before the completed status")
    assert manager.get_context_usage_snapshot(sid) is None
    assert (await service.meta_store.get(sid)).context_usage is None


@pytest.mark.parametrize("close", [False, True])
@pytest.mark.parametrize("failure", ["accept", "log"])
async def test_failed_write_is_repaired_without_resending_accepted_input(conversation, close, failure):
    sid, first, service, driver, factory = conversation
    key = "original-key"
    queued = (await service.send_or_create("demo", "queued", session_id=sid, client_key=key))["queued_message"]
    if failure == "accept":
        await change_db(
            factory,
            "CREATE TRIGGER fail_user BEFORE UPDATE OF state ON agent_session_inputs "
            "WHEN OLD.state = 'delivering' AND NEW.state = 'accepted' AND OLD.client_key = 'original-key' "
            "BEGIN SELECT RAISE(ABORT, 'rejected acceptance'); END",
        )
    else:
        await reject_user_writes(factory)
    manager = service.session_manager
    # Exercise an immediate receipt before close and a lifecycle receipt before idle.
    driver.accept_inputs = close
    async with manager.stream_messages(sid) as stream:
        if close:
            await service.send_queued_message_now("demo", sid, queued["id"])
        else:
            finish_turn(first)
            await wait_message(stream, "runtime_status", status="running")
            command = first.handle.sent_messages[-1]["message_uuid"]
            first.emit({"type": "command_lifecycle", "state": "accepted", "command_uuid": command})
            first.emit({"type": "command_lifecycle", "state": "dropped", "command_uuid": command})
        if failure == "log":
            await wait_message(stream, "queued_message", op="reorder", messages=[{**queued, "state": "accepted"}])
            with pytest.raises(UnrecordedMessageError):
                await service.send_or_create("demo", "queued", session_id=sid, client_key=key)
            await change_db(factory, "DROP TRIGGER fail_user")
        if close:
            await manager.close_session(sid)
        else:
            first.emit({"type": "assistant", "content": [{"type": "text", "text": "done queued"}]})
        entry = (await wait_message(stream, "log_entry"))["entry"]
        assert entry["uuid"] == queued["id"]
        update = await wait_message(stream, "queued_message")
        assert update.get("messages") == [] or (update["op"] == "remove" and update["id"] == queued["id"])
        if failure == "accept":
            await change_db(factory, "DROP TRIGGER fail_user")
        if not close:
            reply = (await wait_message(stream, "log_entry"))["entry"]
            assert reply["type"] == "assistant"
            assert await service.event_log_store.list_after(sid, 0) == [entry, reply]
            finish_turn(first)
            await wait_message(stream, "runtime_status", status="completed")
    assert await manager.get_queued_messages_snapshot(sid) == []
    replay = await service.send_or_create("demo", "queued", session_id=sid, client_key=key)
    assert replay["entry"] == entry
    assert entry["content"] == queued["content"]
    assert len(first.handle.sent_messages) == 2


@pytest.mark.parametrize("recover_at", ["idle", "close", "after_close"])
async def test_reconciliation_keeps_receipt_order_before_any_output(conversation, recover_at):
    sid, first, service, _, factory = conversation
    manager = service.session_manager
    a, b = [
        (await service.send_or_create("demo", key, session_id=sid, client_key=key))["queued_message"]
        for key in ("A", "B")
    ]
    await reject_user_writes(factory)
    for message in (b, a):
        await service.send_queued_message_now("demo", sid, message["id"])
    if recover_at == "after_close":
        await manager.close_session(sid)
        assert await service.event_log_store.list_after(sid, 0) == []
    await change_db(factory, "DROP TRIGGER fail_user")
    if recover_at == "after_close":
        await manager.reconcile_inputs()
    elif recover_at == "close":
        await manager.close_session(sid)
    else:
        async with manager.stream_messages(sid) as stream:
            finish_turn(first)
            await wait_message(stream, "runtime_status", status="completed")
    assert [e["uuid"] for e in await service.event_log_store.list_after(sid, 0)] == [b["id"], a["id"]]


async def test_repaired_user_entry_survives_queue_cleanup_failure_before_draft(conversation):
    sid, first, service, driver, factory = conversation
    manager = service.session_manager
    queued = (await service.send_or_create("demo", "queued", session_id=sid, client_key="once"))["queued_message"]
    await reject_user_writes(factory)
    async with manager.stream_messages(sid) as stream, asyncio.timeout(5):
        await service.send_queued_message_now("demo", sid, queued["id"])
        await wait_message(stream, "queued_message", messages=[{**queued, "state": "accepted"}])
        await change_db(factory, "DROP TRIGGER fail_user")
        await change_db(
            factory,
            "CREATE TRIGGER fail_cleanup BEFORE DELETE ON agent_session_inputs "
            "BEGIN SELECT RAISE(ABORT, 'rejected cleanup'); END",
        )
        first.emit({"type": "stream_event", "event": {"type": "message_start", "message": {"id": "reply"}}})
        first.emit({"type": "stream_event", "event": {"type": "content_block_start", "index": 0}})
        user = (await wait_message(stream, "log_entry"))["entry"]
        assert user["uuid"] == queued["id"]
        await wait_message(stream, "log_delta", message_id="reply")
        first.emit({"type": "assistant", "message_id": "reply", "content": [{"type": "text", "text": "done"}]})
        reply = (await wait_message(stream, "log_entry"))["entry"]
        assert reply["type"] == "assistant"
        finish_turn(first)
        assert (await wait_message(stream, "queued_message", op="reorder"))["messages"] == []
        assert (await wait_message(stream, "runtime_status"))["status"] == "completed"
        assert await manager.get_queued_messages_snapshot(sid) == []
        assert await service.event_log_store.list_after(sid, 0) == [user, reply]
        assert (await service.send_or_create("demo", "queued", session_id=sid, client_key="once"))["entry"] == user

        await service.send_or_create("demo", "after", session_id=sid)
        finish_turn(first)
        await wait_message(stream, "runtime_status", status="completed")

    await manager.close_session(sid)
    await service.send_or_create("demo", "reopen", session_id=sid)
    assert (await service.send_or_create("demo", "queued", session_id=sid, client_key="once"))["entry"] == user
    sent = [m["content"] for handle in driver.handles for m in handle.sent_messages]
    assert sent == ["first", "queued", "after", "reopen"]
    assert await manager.get_queued_messages_snapshot(sid) == []
    await change_db(factory, "DROP TRIGGER fail_cleanup")
    await manager.reconcile_inputs(sid)
    assert await manager.inputs.find(sid, "once") is None


@pytest.mark.parametrize("queued", [False, True])
async def test_wakeup_receipt_survives_log_failure_and_user_echo_repairs_entry(conversation, queued):
    sid, first, service, driver, factory = conversation
    manager = service.session_manager
    async with manager.stream_messages(sid) as stream:
        finish_turn(first)
        await wait_message(stream, "runtime_status", status="completed")
        driver.accept_inputs = not queued
        async with factory() as db:
            delivery = await WakeupDeliveryRepository(db).create(
                origin_session_id=sid,
                project_name="demo",
                operation="delegate_task",
                source_kind="delegated_task",
                delegated_session_id="child",
                user_id="default",
            )
        await reject_user_writes(factory)
        outcome = await service.wakeup_coordinator.on_delegated_task_terminal(
            delivery.delivery_id, {"status": "completed"}
        )
        sent = first.handle.sent_messages[-1]
        if queued:
            assert outcome == "dispatched"
            first.emit({"type": "command_lifecycle", "state": "accepted", "command_uuid": sent["message_uuid"]})
            await wait_message(stream, "queued_message", op="remove")
            await service.wakeup_coordinator.drain()
        else:
            assert outcome == "acknowledged"
        async with factory() as db:
            assert (await WakeupDeliveryRepository(db).get(delivery.delivery_id)).status == "acknowledged"
        assert await service.event_log_store.find_by_client_key(sid, wakeup_client_key(delivery.delivery_id)) is None
        await change_db(factory, "DROP TRIGGER fail_user")
        first.emit({"type": "user", "uuid": sent["message_uuid"], "content": sent["content"]})
        entry = (await wait_message(stream, "log_entry"))["entry"]
        assert (await service.event_log_store.find_by_client_key(sid, wakeup_client_key(delivery.delivery_id))) == entry
        assert entry["content"][0]["text"] == sent["content"]
    assert len(first.handle.sent_messages) == 2


@pytest.mark.parametrize("change", [{"text": "replacement"}, {"delete": True}])
async def test_claim_and_mutation_have_one_winner(conversation, change):
    sid, first, service, _, _ = conversation
    queued = (await service.send_or_create("demo", "original", session_id=sid))["queued_message"]
    results = await asyncio.gather(
        service.send_queued_message_now("demo", sid, queued["id"], revision=queued["revision"]),
        service.change_queued_message("demo", sid, queued["id"], revision=queued["revision"], **change),
        return_exceptions=True,
    )
    assert sum(isinstance(result, QueuedMessageNotFoundError) for result in results) == 1
    assert sum(isinstance(result, dict) for result in results) == 1
    if isinstance(results[0], dict):
        assert first.handle.sent_messages[-1]["content"] == "original"
        assert first.handle.sent_messages[-1]["priority"] == "now"
    else:
        assert len(first.handle.sent_messages) == 1


@pytest.mark.parametrize(
    ("frame", "expected"),
    [
        ({"subtype": "success"}, "completed"),
        ({"subtype": "error_during_execution", "is_error": True}, "error"),
        ({"session_status": "interrupted"}, "interrupted"),
    ],
)
async def test_eof_preserves_received_result(conversation, frame, expected):
    sid, first, service, _, _ = conversation
    async with service.session_manager.stream_messages(sid) as stream:
        first.emit({"type": "result", **frame})
        first.handle.end_event_stream()
        terminal = await wait_message(stream, "runtime_status")
        assert terminal["status"] == expected
    assert (await service.meta_store.get(sid)).status == expected


async def test_pending_edits_survive_restart_and_only_the_claimed_revision_runs(conversation, tmp_path):
    sid, first, service, _, factory = conversation
    for text_body in ("later", "wrong"):
        await service.send_or_create("demo", text_body, session_id=sid, client_key=text_body)
    assert [m["content"] for m in first.handle.sent_messages] == ["first"]
    await service.shutdown()

    driver = FakeEngineDriver(accept_inputs=False)
    # 重启另开连接读取先前的排队记录，不能重新复制空库。
    engine = create_async_engine(factory.kw["bind"].url)
    restarted, _, _ = _make_runtime(tmp_path, driver, async_sessionmaker(engine, expire_on_commit=False))
    try:
        manager = restarted.session_manager
        later, wrong = await manager.get_queued_messages_snapshot(sid)
        await restarted.change_queued_message("demo", sid, wrong["id"], text="correct", position=0)
        await restarted.send_queued_message_now("demo", sid, wrong["id"])
        for change in ({"text": "stale"}, {"delete": True}):
            with pytest.raises(QueuedMessageNotFoundError):
                await restarted.change_queued_message("demo", sid, wrong["id"], **change)
        await manager.close_session(sid)
        unknown, remaining = await manager.get_queued_messages_snapshot(sid)
        assert unknown["state"] == "unknown"
        assert remaining["id"] == later["id"]
        replay = await restarted.send_or_create("demo", "wrong", session_id=sid, client_key="wrong")
        assert replay["queued_message"] == unknown
        assert await restarted.event_log_store.find_by_client_key(sid, "wrong") is None
        assert [m["content"] for handle in driver.handles for m in handle.sent_messages] == ["correct"]
    finally:
        await restarted.shutdown()
        await engine.dispose()


@pytest.mark.invariant
@io_property_settings()
@given(receipts=st.lists(st.sampled_from(["a", "b", "other"]), unique=True))
@example(receipts=["a"])
@example(receipts=["other", "b"])
async def test_overlapping_batches_confirm_only_the_command_with_a_task_member(example_database, receipts):
    with TemporaryDirectory() as directory:
        async with _conversation(Path(directory), example_database) as state:
            await _replay_receipts(state, receipts)


async def _replay_receipts(state, receipts):
    sid, first, service, driver, factory = state
    manager = service.session_manager
    driver.accept_inputs = False
    await service.send_or_create("demo", "again", session_id=sid, client_key="again")
    async with manager.stream_messages(sid) as stream:
        finish_turn(first)
        await wait_message(stream, "runtime_status", status="running")
    command = first.handle.sent_messages[-1]["message_uuid"]

    async with factory() as db:
        repo = TaskRepository(db)

        async def batch(bid, owner):
            await repo.create_batch(
                batch_id=bid,
                project_name="demo",
                operation="generate_assets",
                requested={"requested": [{"unit_id": "hero"}]},
                blocked=[],
                source="session_mcp",
                user_id=DEFAULT_USER_ID,
                origin_session_id=sid,
                origin_input_command=owner,
            )

        async def submit(bid):
            return await repo.enqueue(
                project_name="demo",
                task_type="character",
                media_type="image",
                resource_id="hero",
                source="session_mcp",
                batch_id=bid,
                batch_unit_id="hero",
            )

        await batch("old", first.message_uuid)
        previous = await submit("old")
        await batch("a", command)
        await batch("b", command)
        await manager.close_session(sid)
        [pending] = await manager.get_queued_messages_snapshot(sid)
        assert pending["state"] == "unknown"

        confirmed = False
        for bid in receipts:
            if bid == "other":
                await batch(bid, first.message_uuid)
            reused = await submit(bid)
            assert reused["task_id"] == previous["task_id"]
            confirmed = confirmed or bid in ("a", "b")
            await manager.reconcile_inputs(sid)
            entry = await service.event_log_store.find_by_client_key(sid, "again")
            if confirmed:
                assert await manager.get_queued_messages_snapshot(sid) == []
                assert entry["uuid"] == pending["id"]
            else:
                assert await manager.get_queued_messages_snapshot(sid) == [pending]
                assert entry is None

    await manager.reconcile_inputs(sid)
    assert await manager.get_queued_messages_snapshot(sid) == ([] if confirmed else [pending])
    entries = await service.event_log_store.list_after(sid)
    assert sum(entry.get("uuid") == pending["id"] for entry in entries) == int(confirmed)
    assert [m["content"] for handle in driver.handles for m in handle.sent_messages] == ["first", "again"]


async def test_command_grant_covers_later_shell_requests(conversation):
    sid, first, service, _, _ = conversation
    request = ApprovalRequest(approval_id="first", session_id=sid, category="command", tool_name="bash")
    async with service.session_manager.stream_messages(sid) as stream, asyncio.TaskGroup() as requests:
        initial = requests.create_task(first.request_approval(request))
        await wait_message(stream, "approval")
        await service.respond_approval(sid, "first", ApprovalResolution(decision="allow_session"))
        assert (await initial).decision == "allow_session"
        async with asyncio.timeout(2):
            later = await first.request_approval(request.model_copy(update={"approval_id": "second"}))
        assert later.decision == "allow_once"


async def test_retried_delegation_after_restart_returns_original_result_per_parent(conversation):
    from server.agent_runtime.delegated_runner import DriverDelegatedSessionRunner
    from server.agent_runtime.delegation import DelegatedTaskOrchestrator, DelegateTaskRequest
    from server.mcp.session_mcp import SessionMCPTokenRegistry
    from server.services.runtime import CallerContext, ProjectScope

    sid, first, service, driver, factory = conversation
    await service.meta_store.create("demo", "second")

    async def complete(ctx):
        ctx.emit({"type": "result", "result": "Ready"})

    driver.turn_handler = complete
    request = DelegateTaskRequest(task="Check continuity", client_request_id="continuity", mode="wait")

    async def submit(parent):
        orchestrator = DelegatedTaskOrchestrator(
            token_registry=SessionMCPTokenRegistry(),
            mcp_url_provider=lambda: "http://127.0.0.1/mcp",
            runner=DriverDelegatedSessionRunner(drivers=service.session_manager.drivers, meta_store=service.meta_store),
            session_factory=factory,
        )
        result = await orchestrator.delegate(
            request,
            scope=ProjectScope(project_name="demo", data_root=first.spec.data_root),
            caller=CallerContext(user_id=DEFAULT_USER_ID, source="session_mcp", session_id=parent),
        )
        assert result.value
        assert result.value.status == "completed"
        assert result.value.summary == "Ready"
        return result.value

    original = await submit(sid)
    assert await submit(sid) == original
    assert (await submit("second")).task_id != original.task_id
    assert len([s for s in driver.opened_specs if s.role == "general"]) == 2


async def test_context_usage_retries_persistence_without_rebroadcast(conversation):
    sid, first, service, _, factory = conversation
    await change_db(
        factory,
        "CREATE TRIGGER fail_usage BEFORE UPDATE OF context_usage_json ON agent_sessions "
        "BEGIN SELECT RAISE(ABORT, 'usage unavailable'); END",
    )
    frame = {"type": "assistant", "model": "demo-model", "usage": {"input_tokens": 42}}
    async with service.session_manager.stream_messages(sid) as stream:
        first.emit({**frame, "message_id": "one"})
        await wait_message(stream, "context_usage")
        await wait_message(stream, "log_entry")
        assert (await service.meta_store.get(sid)).context_usage is None
        await change_db(factory, "DROP TRIGGER fail_usage")
        first.emit({**frame, "message_id": "two", "content": [{"type": "text", "text": "second"}]})
        async with asyncio.timeout(5):
            async for event in stream:
                if isinstance(event, LiveMessage):
                    assert event.message.get("type") != "context_usage"
                    if event.message.get("type") == "log_entry":
                        break
            else:
                pytest.fail("Stream closed before the second log entry")
    snapshot = (await service.meta_store.get(sid)).context_usage
    assert snapshot is not None
    assert snapshot.used_tokens == 42


@pytest.mark.parametrize("queued", [True, False])
async def test_dispatched_wakeup_survives_status_write_failure(conversation, monkeypatch, queued):
    from sqlalchemy.exc import SQLAlchemyError

    sid, first, service, driver, factory = conversation
    manager = service.session_manager
    async with manager.stream_messages(sid) as stream:
        finish_turn(first)
        await wait_message(stream, "runtime_status", status="completed")
        driver.accept_inputs = not queued
        async with factory() as db:
            delivery = await WakeupDeliveryRepository(db).create(
                origin_session_id=sid,
                project_name="demo",
                operation="delegate_task",
                source_kind="delegated_task",
                delegated_session_id="child",
                user_id="default",
            )

        async def unavailable(*args, **kwargs):
            raise SQLAlchemyError("busy")

        with monkeypatch.context() as patch:
            patch.setattr(manager.meta_store, "update_status", unavailable)
            outcome = await service.wakeup_coordinator.on_delegated_task_terminal(
                delivery.delivery_id, {"status": "completed"}
            )
        assert outcome == ("dispatched" if queued else "acknowledged")
        if queued:
            sent = first.handle.sent_messages[-1]
            first.emit({"type": "command_lifecycle", "state": "accepted", "command_uuid": sent["message_uuid"]})
            await wait_message(stream, "queued_message", op="remove")
            await service.wakeup_coordinator.drain()
        async with factory() as db:
            assert (await WakeupDeliveryRepository(db).get(delivery.delivery_id)).status == "acknowledged"
