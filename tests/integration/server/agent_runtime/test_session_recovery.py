from __future__ import annotations

import asyncio
import re
from pathlib import Path
from uuid import uuid4

import pytest

from lib.db.repositories.agent_connection_repo import AgentConnectionRepository
from lib.db.repositories.wakeup_delivery_repo import WakeupDeliveryRepository
from server.agent_runtime.driver import EngineCLINotFoundError
from server.agent_runtime.fake_driver import FakeEngineDriver
from server.agent_runtime.models import LiveMessage
from server.agent_runtime.session_manager import AgentStartupError, SessionConfigSwitchError
from server.session_mcp import SessionMCPTokenRegistry
from tests.integration.server.agent_runtime.test_multi_engine_runtime import _make_env, _wait_idle


@pytest.fixture
async def runtime(tmp_path):
    driver = FakeEngineDriver()
    engine, factory, service, _, root = await _make_env(tmp_path, driver)
    try:
        yield driver, factory, service, root
    finally:
        await service.shutdown()
        await engine.dispose()


@pytest.mark.parametrize("resident", [True, False])
@pytest.mark.parametrize("target", ["managed", "host", "missing"])
async def test_switch_requires_readable_history_in_managed_target(runtime, monkeypatch, resident, target):
    driver, factory, service, root = runtime
    host = root / "home"
    monkeypatch.setenv("HOME", str(host))
    async with factory() as db:
        repo = AgentConnectionRepository(db)
        old = await repo.create(
            display_name="From",
            auth_mode="api_key",
            billing_mode="metered",
            protocol="anthropic",
            engine_kind="claude_code",
            api_key="fixture",
        )
        new = await repo.create(
            display_name="To",
            auth_mode="subscription" if target == "host" else "api_key",
            billing_mode="metered",
            protocol="anthropic",
            engine_kind="claude_code",
            api_key="fixture" if target != "host" else None,
        )
        await db.commit()
    sid = (await service.send_or_create("demo", "first", connection_id_provided=True, connection_id=old.id))[
        "session_id"
    ]
    await _wait_idle(service, sid)
    manager = service.session_manager
    meta = await service.meta_store.get(sid)
    native = str(uuid4())
    await service.meta_store.update_engine_binding(
        sid, engine_thread_id=native, account_ref=None, engine_kind="claude_code"
    )
    meta = await service.meta_store.get(sid)
    if not resident:
        await manager.close_session(sid)
    relative = Path("projects") / re.sub(r"[^A-Za-z0-9]", "-", str((root / "projects" / "demo").resolve()))
    base = root / "runtime" / "claude-api-state"
    src = base / str(old.id) / relative
    dst = base / str(new.id) / relative
    if target != "missing":
        src.mkdir(parents=True)
        (src / f"{native}.jsonl").write_text("fixture transcript")
        (src / native).mkdir()
        (src / native / "subagent.jsonl").write_text("child")
    switch = manager.switch_session_config(
        sid,
        meta,
        target_connection_id=new.id,
        target_model=meta.model,
        target_reasoning_effort=meta.reasoning_effort,
        target_permission_mode=meta.permission_mode,
    )
    if target != "managed":
        with pytest.raises(SessionConfigSwitchError):
            await switch
        assert (await service.meta_store.get(sid)).connection_id == old.id
        assert not (host / ".claude").exists()
        return
    await switch
    assert (dst / f"{native}.jsonl").read_text() == "fixture transcript"
    assert (dst / native / "subagent.jsonl").read_text() == "child"
    await service.send_or_create("demo", "continue", session_id=sid)
    assert driver.opened_specs[-1].resume_thread_id == native


async def test_open_failure_revokes_issued_token(runtime, monkeypatch):
    driver, _, service, _ = runtime
    registry = SessionMCPTokenRegistry()
    service.session_manager.configure_session_mcp(registry, lambda: "http://127.0.0.1/mcp")
    issued = []

    async def missing(spec):
        issued.append(spec.mcp_bearer_token)
        raise EngineCLINotFoundError("missing")

    monkeypatch.setattr(driver, "open_session", missing)
    with pytest.raises(AgentStartupError):
        await service.session_manager.send_new_session("demo", "first")
    assert registry.resolve(issued[0]) is None


async def test_uncommitted_reconnect_revokes_candidate_preserves_original(runtime, monkeypatch):
    driver, _, service, _ = runtime
    manager = service.session_manager
    registry = SessionMCPTokenRegistry()
    manager.configure_session_mcp(registry, lambda: "http://127.0.0.1/mcp")
    sid = (await service.send_or_create("demo", "first"))["session_id"]
    await _wait_idle(service, sid)
    meta = await service.meta_store.get(sid)

    async def failed(*args, **kwargs):
        raise RuntimeError("commit failed")

    monkeypatch.setattr(service.meta_store, "update_config", failed)
    with pytest.raises(RuntimeError, match="commit failed"):
        await manager.switch_session_config(
            sid,
            meta,
            target_connection_id=meta.connection_id,
            target_model=meta.model,
            target_permission_mode=meta.permission_mode,
            target_reasoning_effort="high",
        )
    assert registry.resolve(driver.opened_specs[-1].mcp_bearer_token) is None
    assert registry.resolve(driver.opened_specs[0].mcp_bearer_token) is not None
    assert await anext(driver.handles[-1].events(), None) is None


async def test_eviction_preserves_live_subscription(runtime):
    _, _, service, _ = runtime
    manager = service.session_manager
    sid = (await service.send_or_create("demo", "first"))["session_id"]
    await _wait_idle(service, sid)
    async with manager.stream_messages(sid) as stream, asyncio.timeout(4):
        await manager.close_session(sid, reason="idle timeout")
        await service.send_or_create("demo", "continued", session_id=sid)
        async for event in stream:
            if isinstance(event, LiveMessage) and event.message.get("type") == "log_entry":
                assert event.message["entry"]["content"][0]["text"] == "continued"
                break


async def test_cold_wakeup_serializes_with_send_and_switch(runtime, monkeypatch):
    driver, factory, service, _ = runtime
    manager = service.session_manager
    sid = (await service.send_or_create("demo", "first"))["session_id"]
    await _wait_idle(service, sid)
    await manager.close_session(sid)
    async with factory() as db:
        delivery = await WakeupDeliveryRepository(db).create(
            origin_session_id=sid,
            project_name="demo",
            operation="delegate_task",
            source_kind="delegated_task",
            delegated_session_id="child",
            user_id="default",
        )
    entered, release = asyncio.Event(), asyncio.Event()
    original = driver.open_session

    async def gated(spec):
        entered.set()
        await release.wait()
        return await original(spec)

    monkeypatch.setattr(driver, "open_session", gated)
    async with asyncio.timeout(6):
        wakeup = asyncio.create_task(
            service.wakeup_coordinator.on_delegated_task_terminal(delivery.delivery_id, {"status": "completed"})
        )
        await entered.wait()
        assert service._admission_locks.lock_for(sid).locked()
        attempted = {"user-send": asyncio.Event(), "config-switch": asyncio.Event()}
        lock_for = service._admission_locks.lock_for

        def observe_admission(key):
            task = asyncio.current_task()
            if task and task.get_name() in attempted:
                attempted[task.get_name()].set()
            return lock_for(key)

        monkeypatch.setattr(service._admission_locks, "lock_for", observe_admission)
        send = asyncio.create_task(service.send_or_create("demo", "next", session_id=sid), name="user-send")
        switch = asyncio.create_task(
            service.update_session_config("demo", sid, model_provided=True, model="claude-sonnet-4-6"),
            name="config-switch",
        )
        await asyncio.gather(*(event.wait() for event in attempted.values()))
        assert not send.done()
        assert not switch.done()
        release.set()
        results = await asyncio.gather(wakeup, send, switch, return_exceptions=True)
        assert results[0] == "acknowledged"
        assert isinstance(results[1], dict)
        assert len(driver.handles) == 2


async def _queue_wakeup(driver, factory, service):
    sid = (await service.send_or_create("demo", "first"))["session_id"]
    await _wait_idle(service, sid)
    driver.accept_inputs = False
    async with factory() as db:
        record = await WakeupDeliveryRepository(db).create(
            origin_session_id=sid,
            project_name="demo",
            operation="delegate_task",
            source_kind="delegated_task",
            delegated_session_id="child",
            user_id="default",
        )
    outcome = await service.wakeup_coordinator.on_delegated_task_terminal(record.delivery_id, {"status": "completed"})
    assert outcome == "dispatched"
    return sid, record.delivery_id, driver.handles[-1].sent_messages[-1]["message_uuid"]


async def test_receipt_committed_after_reconcile_read_wins(runtime):
    driver, factory, service, _ = runtime
    sid, delivery_id, message_uuid = await _queue_wakeup(driver, factory, service)
    manager = service.session_manager
    coordinator = service.wakeup_coordinator
    entered, release = asyncio.Event(), asyncio.Event()

    class DelayedReceipt:
        async def confirm_wakeup_received(self, record):
            entered.set()
            await release.wait()
            return False

    coordinator._receipt_checker = DelayedReceipt()
    async with manager.stream_messages(sid) as stream, asyncio.timeout(4):
        reconcile = asyncio.create_task(coordinator.reconcile_session(sid))
        await entered.wait()
        driver.handles[-1].push_event({"type": "command_lifecycle", "state": "accepted", "command_uuid": message_uuid})
        async for event in stream:
            if isinstance(event, LiveMessage) and event.message.get("op") == "remove":
                break
        release.set()
        counts = await reconcile
        assert counts["acknowledged"] == 1
    async with factory() as db:
        assert (await WakeupDeliveryRepository(db).get(delivery_id)).status == "acknowledged"


@pytest.mark.parametrize("lost", ["dropped", "exit"])
async def test_lost_wakeup_schedules_passive_presentation(runtime, lost):
    driver, factory, service, _ = runtime
    sid, _, message_uuid = await _queue_wakeup(driver, factory, service)
    manager = service.session_manager
    async with manager.stream_messages(sid) as stream, asyncio.timeout(4):
        if lost == "exit":
            await driver.handles[-1].close()
        else:
            driver.handles[-1].push_event(
                {"type": "command_lifecycle", "state": "dropped", "command_uuid": message_uuid}
            )
        async for event in stream:
            if (
                isinstance(event, LiveMessage)
                and event.message.get("entry", {}).get("subtype") == "wakeup_terminal_result"
            ):
                break
    await service.wakeup_coordinator.drain()
    assert not manager.get_queued_messages_snapshot(sid)


async def test_parallel_permanent_approvals_merge_in_database(runtime):
    _, _, service, _ = runtime
    manager = service.session_manager
    gate = asyncio.Barrier(2)

    async def approve(rule):
        await gate.wait()
        await manager._persist_always_allowed_rule(rule)

    await asyncio.gather(approve("command:bash"), approve("edit:write"))
    assert await manager._load_always_allowed_rules() == {"command:bash", "edit:write"}


async def test_delegated_eof_reports_partial_answer_as_failure(runtime):
    from server.agent_runtime.delegation import DelegatedSessionSpec
    from server.agent_runtime.session_manager import DriverDelegatedSessionRunner

    driver, factory, service, root = runtime

    async def partial(ctx):
        ctx.emit({"type": "assistant", "content": [{"type": "text", "text": "partial report"}]})
        ctx.handle._events.put_nowait(None)

    async def consume(entry):
        pass

    driver.turn_handler = partial
    runner = DriverDelegatedSessionRunner(
        drivers=service.session_manager.drivers, meta_store=service.meta_store, session_factory=factory
    )
    outcome = await runner.run_delegated_session(
        DelegatedSessionSpec(
            delegated_session_id="child",
            parent_session_id="parent",
            parent_tool_call_id=None,
            project_name="demo",
            data_root=root,
            user_id="default",
            role="review",
            task="review",
            title=None,
            connection_id=None,
            model=None,
            mcp_url="",
            mcp_bearer_token="",
            emit_event=consume,
        )
    )
    assert outcome.status == "failed"
    assert outcome.summary == "partial report"


async def test_startup_wakeup_receives_ready_loopback_grant(runtime, app_lifespan_stubs, bound_db_factory, monkeypatch):
    from contextlib import asynccontextmanager

    import server.app as app_module
    from tests.unit.server.app_lifespan_support import stub_lifespan_dependencies

    driver, factory, service, _ = runtime
    registry = SessionMCPTokenRegistry()
    sid = (await service.send_or_create("demo", "first"))["session_id"]
    await _wait_idle(service, sid)
    await service.session_manager.close_session(sid)
    async with factory() as db:
        repo = WakeupDeliveryRepository(db)
        record = await repo.create(
            origin_session_id=sid,
            project_name="demo",
            operation="delegate_task",
            source_kind="delegated_task",
            delegated_session_id="child",
            user_id="default",
        )
        await repo.save_terminal_payload(record.delivery_id, {"status": "completed"})

    @asynccontextmanager
    async def loopback(app):
        service.session_manager.configure_session_mcp(registry, lambda: "http://127.0.0.1:9/mcp")
        yield

    stub_lifespan_dependencies(monkeypatch)
    monkeypatch.setattr(app_module.assistant, "assistant_service", service)
    monkeypatch.setattr(app_module, "start_session_mcp_loopback", loopback)
    async with app_module.lifespan(app_module.app):
        assert len(driver.opened_specs) == 2
        spec = driver.opened_specs[-1]
        assert spec.mcp_url == "http://127.0.0.1:9/mcp"
        assert registry.resolve(spec.mcp_bearer_token).session_id == sid


async def test_cancelling_candidate_start_revokes_its_grant(runtime, monkeypatch):
    driver, _, service, _ = runtime
    manager = service.session_manager
    registry = SessionMCPTokenRegistry()
    manager.configure_session_mcp(registry, lambda: "http://127.0.0.1/mcp")
    entered = asyncio.Event()
    candidates = []
    open_handle = driver.open_session

    async def open_candidate(spec):
        handle = await open_handle(spec)
        candidates.append(handle)

        async def wait_for_start():
            entered.set()
            await asyncio.Event().wait()

        handle.start = wait_for_start
        return handle

    monkeypatch.setattr(driver, "open_session", open_candidate)
    async with asyncio.timeout(4):
        opening = asyncio.create_task(manager.send_new_session("demo", "new"))
        await entered.wait()
        opening.cancel()
        with pytest.raises(asyncio.CancelledError):
            await opening
        (candidate,) = candidates
        assert registry.resolve(candidate.spec.mcp_bearer_token) is None
        assert await anext(candidate.events(), None) is None


async def test_invalid_rewrite_preserves_running_parent_and_unmapped_first_entry_can_branch(runtime):
    from server.agent_runtime.service import RewriteAnchorError

    driver, _, service, _ = runtime
    entered = asyncio.Event()

    async def running(ctx):
        ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "running"})
        entered.set()
        await asyncio.Event().wait()

    driver.turn_handler = running
    async with asyncio.timeout(4):
        response = await service.send_or_create("demo", "first")
        sid = response["session_id"]
        await entered.wait()
        with pytest.raises(RewriteAnchorError):
            await service.rewrite_message("demo", sid, anchor_entry_uuid="absent", content="replacement")
        assert not driver.handles[0].interrupted
        assert await service.session_manager.get_status(sid) == "running"
        driver.turn_handler = None
        rewritten = await service.rewrite_message(
            "demo", sid, anchor_entry_uuid=response["entry"]["uuid"], content="replacement"
        )
        assert rewritten["session_id"] != sid
        assert driver.opened_specs[-1].fork_from_thread_id is None
        assert driver.opened_specs[-1].resume_thread_id is None
