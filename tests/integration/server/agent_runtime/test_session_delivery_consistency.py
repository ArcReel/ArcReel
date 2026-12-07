from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.util import await_only

from lib.db.repositories.wakeup_delivery_repo import WakeupDeliveryRepository
from server.agent_runtime.driver import ApprovalRequest, ApprovalResolution, EngineInputNotSentError
from server.agent_runtime.fake_driver import FakeEngineDriver, FakeTurnContext
from server.agent_runtime.models import LiveMessage
from server.agent_runtime.session_manager import QueuedMessageNotFoundError, UnrecordedMessageError
from server.agent_runtime.wakeup_delivery import wakeup_client_key
from tests.integration.server.agent_runtime.test_multi_engine_runtime import _make_env
from tests.unit.server.agent_runtime.cli_process_support import database_event


@pytest.fixture
async def conversation(tmp_path):
    turns: asyncio.Queue[FakeTurnContext] = asyncio.Queue()

    async def manual_turn(ctx: FakeTurnContext) -> None:
        turns.put_nowait(ctx)

    driver = FakeEngineDriver(turn_handler=manual_turn)
    engine, factory, service, _, _ = await _make_env(tmp_path, driver)
    try:
        sid = (await service.send_or_create("demo", "first"))["session_id"]
        async with asyncio.timeout(5):
            first = await turns.get()
        yield sid, first, service, driver, factory
    finally:
        await service.shutdown()
        await engine.dispose()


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


async def test_failed_permanent_approval_reaches_submitter_and_engine_and_prompts_again(conversation):
    sid, first, service, _, factory = conversation
    await change_db(
        factory,
        "CREATE TRIGGER fail_rule BEFORE INSERT ON system_setting WHEN NEW.key = 'agent_approval_always_rules' "
        "BEGIN SELECT RAISE(ABORT, 'rejected rule'); END",
    )
    request = ApprovalRequest(approval_id="one", session_id=sid, category="command", tool_name="Bash")
    async with service.session_manager.stream_messages(sid) as stream:
        first_request = asyncio.create_task(first.request_approval(request))
        await wait_message(stream, "approval")
        with pytest.raises(IntegrityError, match="rejected rule"):
            await service.respond_approval(sid, "one", ApprovalResolution(decision="allow_always"))
        with pytest.raises(IntegrityError, match="rejected rule"):
            await first_request
        await wait_message(stream, "approval_resolved", decision="cancelled")
        second = asyncio.create_task(first.request_approval(request.model_copy(update={"approval_id": "two"})))
        assert (await wait_message(stream, "approval"))["approval"]["approval_id"] == "two"
        await service.respond_approval(sid, "two", ApprovalResolution(decision="deny"))
        assert (await second).decision == "deny"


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
    assert manager.get_context_usage_snapshot(sid) is None
    assert (await service.meta_store.get(sid)).context_usage is None


async def test_accepted_queue_item_with_failed_log_rejects_retry_after_eviction(conversation):
    sid, first, service, _, factory = conversation
    key = "original-key"
    queued = (await service.send_or_create("demo", "queued", session_id=sid, client_key=key))["queued_message"]
    await reject_user_writes(factory)
    manager = service.session_manager
    async with manager.stream_messages(sid) as stream:
        first.emit(
            {
                "type": "command_lifecycle",
                "state": "started",
                "command_uuid": first.handle.sent_messages[-1]["message_uuid"],
            }
        )
        await wait_message(stream, "queued_message", op="remove", id=queued["id"])
    await change_db(factory, "DROP TRIGGER fail_user")
    assert await service.event_log_store.find_by_client_key(sid, key) is None
    for _ in range(2):
        with pytest.raises(UnrecordedMessageError):
            await service.send_or_create("demo", "queued", session_id=sid, client_key=key)
        await manager.close_session(sid)
    assert len(first.handle.sent_messages) == 2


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


async def test_stream_exit_without_execution_confirmation_blocks_redelivery(conversation):
    sid, first, service, driver, _ = conversation
    response = await service.send_or_create("demo", "may have run", session_id=sid, client_key="unknown")
    queued_id = response["queued_message"]["id"]
    manager = service.session_manager
    async with manager.stream_messages(sid) as stream:
        await first.handle.close()
        await wait_message(stream, "queued_message", op="remove", id=queued_id)
    assert manager.get_queued_messages_snapshot(sid) == []
    with pytest.raises(QueuedMessageNotFoundError):
        await service.resend_queued_message("demo", sid, queued_id)
    with pytest.raises(UnrecordedMessageError):
        await service.send_or_create("demo", "may have run", session_id=sid, client_key="unknown")
    await service.send_or_create("demo", "next", session_id=sid, client_key="new")
    assert [message["content"] for handle in driver.handles for message in handle.sent_messages] == [
        "first",
        "may have run",
        "next",
    ]


@pytest.mark.parametrize("reattach", [False, True], ids=["send-now", "resend-after-detach"])
async def test_confirmed_unsent_item_can_be_redelivered(conversation, reattach):
    sid, _, service, driver, _ = conversation
    driver.accept_inputs = False
    queued = (await service.send_or_create("demo", "urgent", session_id=sid, client_key="urgent"))["queued_message"]
    driver.fail_next_send = OSError("closed stdin")
    with pytest.raises(EngineInputNotSentError):
        await service.send_queued_message_now("demo", sid, queued["id"])
    assert service.session_manager.get_queued_messages_snapshot(sid)[0]["state"] == "unsent"
    if reattach:
        await service.session_manager.close_session(sid)
        result = await service.resend_queued_message("demo", sid, queued["id"])
        assert result["queued_message"]["state"] == "queued"
    else:
        result = await service.send_queued_message_now("demo", sid, queued["id"])
        assert result["outcome"] == "sent"
    handle = driver.handles[-1]
    sent = handle.sent_messages[-1]
    assert (sent["content"], sent["priority"]) == ("urgent", None if reattach else "now")
    async with service.session_manager.stream_messages(sid) as stream:
        handle.push_event({"type": "command_lifecycle", "state": "started", "command_uuid": sent["message_uuid"]})
        await wait_message(stream, "queued_message", op="remove", id=queued["id"])
    assert (await service.event_log_store.find_by_client_key(sid, "urgent"))["uuid"] == queued["id"]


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


@pytest.mark.parametrize("confirmation", ["lifecycle", "control"])
async def test_confirmed_cancellation_at_disconnect_remains_available_for_resend(conversation, confirmation):
    sid, _, service, driver, _ = conversation
    manager = service.session_manager
    driver.accept_inputs = False
    queued = (await service.send_or_create("demo", "urgent", session_id=sid, client_key="urgent"))["queued_message"]
    disconnected = asyncio.Event()

    async def cancel_then_disconnect(handle, message_uuid):
        if confirmation == "lifecycle":
            handle.push_event({"type": "command_lifecycle", "state": "cancelled", "command_uuid": message_uuid})
        handle.end_event_stream()
        await disconnected.wait()
        if confirmation == "lifecycle":
            raise ConnectionError("control stream closed")

    driver.before_cancel_queued = cancel_then_disconnect
    async with manager.stream_messages(sid) as stream, asyncio.timeout(5):
        send_now = asyncio.create_task(service.send_queued_message_now("demo", sid, queued["id"]))
        try:
            await wait_message(stream, "runtime_status")
        finally:
            disconnected.set()
        error = ConnectionError if confirmation == "lifecycle" else EngineInputNotSentError
        with pytest.raises(error):
            await send_now
    pending = manager.get_queued_messages_snapshot(sid)
    assert [(item["id"], item["state"]) for item in pending] == [(queued["id"], "unsent")]
    resent = await service.resend_queued_message("demo", sid, queued["id"])
    assert resent["queued_message"]["state"] == "queued"
    assert [message["content"] for message in driver.handles[-1].sent_messages] == ["urgent"]


async def test_committed_permanent_rule_is_reported_when_engine_cancels(conversation):
    sid, first, service, _, factory = conversation
    request = ApprovalRequest(approval_id="one", session_id=sid, category="command", tool_name="Bash")
    entered, release = asyncio.Event(), asyncio.Event()

    def gate_commit(conn):
        entered.set()
        await_only(release.wait())

    async with service.session_manager.stream_messages(sid) as stream, asyncio.timeout(5):
        approval = asyncio.create_task(first.request_approval(request))
        await wait_message(stream, "approval")
        with database_event(factory.kw["bind"].sync_engine, "commit", gate_commit):
            response = asyncio.create_task(
                service.respond_approval(sid, "one", ApprovalResolution(decision="allow_always"))
            )
            try:
                await entered.wait()
                approval.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await approval
                await wait_message(stream, "approval_resolved", decision="cancelled")
            finally:
                release.set()
            assert (await response)["status"] == "rule_saved"
        following = await first.request_approval(request.model_copy(update={"approval_id": "two"}))
        assert following.decision == "allow_once"


async def test_fake_driver_cancel_returns_false_when_turn_starts_during_hook(tmp_path):
    started = asyncio.Event()

    async def turn(ctx):
        started.set()

    async def wait_for_start(_handle, _uuid):
        await started.wait()

    driver = FakeEngineDriver(turn_handler=turn)
    driver.before_cancel_queued = wait_for_start
    from server.agent_runtime.driver import EngineSessionSpec

    handle = await driver.open_session(
        EngineSessionSpec(
            session_id="s",
            project_name="demo",
            project_cwd=tmp_path,
            data_root=tmp_path,
            user_id="default",
        )
    )
    try:
        await handle.start()
        await handle.send_message("hello", message_uuid="msg-1")
        async with asyncio.timeout(3):
            assert await handle.cancel_queued_message("msg-1") is False
    finally:
        await handle.close()
