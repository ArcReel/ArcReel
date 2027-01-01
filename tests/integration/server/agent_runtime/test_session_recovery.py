import asyncio
import re
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.util import await_only

from lib.db.models.mcp_server import McpServer
from lib.db.repositories.agent_repo import AgentRepository
from lib.db.repositories.wakeup_delivery_repo import WakeupDeliveryRepository
from server.agent_runtime.driver import DriverRegistry, EngineCLINotFoundError
from server.agent_runtime.event_log import EventLogStore
from server.agent_runtime.fake_driver import FakeEngineDriver
from server.agent_runtime.keyed_locks import KeyedLocks
from server.agent_runtime.models import LiveMessage
from server.agent_runtime.service import AssistantService
from server.agent_runtime.session_manager import (
    AgentStartupError,
    SessionBusyError,
    SessionConfigSwitchError,
    SessionTranscriptTransferError,
)
from server.agent_runtime.session_store import SessionMetaStore
from server.mcp.session_mcp import SessionMCPTokenRegistry
from tests.unit.server.agent_runtime.cli_process_support import database_event


class ObservedLocks(KeyedLocks):
    def __init__(self):
        super().__init__()
        self.attempts: dict[str, asyncio.Event] = {}

    def lock_for(self, key):
        lock = super().lock_for(key)
        task = asyncio.current_task()
        if task and lock.locked() and (signal := self.attempts.get(task.get_name())):
            signal.set()
        return lock


@pytest.fixture
def admission_locks():
    return ObservedLocks()


@pytest.fixture
def driver(request):
    return getattr(request, "param", FakeEngineDriver)()


@pytest.fixture
async def runtime(tmp_path, file_db_factory, admission_locks, driver):
    project_dir = tmp_path / "projects" / "demo"
    project_dir.mkdir(parents=True)
    (project_dir / "project.json").write_text('{"name":"demo","title":"Demo"}')
    service = AssistantService(
        project_root=tmp_path,
        data_root=tmp_path,
        drivers=DriverRegistry({"claude_code": driver}),
        meta_store=SessionMetaStore(session_factory=file_db_factory),
        event_log_store=EventLogStore(session_factory=file_db_factory),
        admission_locks=admission_locks,
    )
    try:
        yield driver, file_db_factory, service, tmp_path
    finally:
        await service.shutdown()


async def _completed_session(service, *, agent_id=None):
    sid = str(uuid4())
    await service.meta_store.create("demo", sid, agent_id=agent_id)
    async with service.session_manager.stream_messages(sid) as stream, asyncio.timeout(5):
        await service.send_or_create("demo", "first", session_id=sid)
        async for event in stream:
            if (
                isinstance(event, LiveMessage)
                and event.message.get("type") == "runtime_status"
                and event.message["status"] == "completed"
            ):
                return sid
    pytest.fail("Session stream closed before the first turn completed")


@pytest.mark.parametrize("resident", [True, False], ids=["resident", "offline"])
@pytest.mark.parametrize(
    ("target", "source_deleted"),
    [
        ("managed", False),
        ("managed", True),
        ("host", False),
        ("missing", False),
        pytest.param(
            "escape",
            False,
            marks=pytest.mark.skipif(sys.platform == "win32", reason="symlinks require admin on Windows"),
        ),
        ("unwritable", False),
    ],
)
async def test_switch_requires_readable_history_in_managed_target(
    runtime, monkeypatch, resident, target, source_deleted
):
    from lib.db.repositories.credential_repository import CredentialRepository

    driver, factory, service, root = runtime
    host = root / "home"
    monkeypatch.setenv("HOME", str(host))
    new_oauth_id: int | None = None
    async with factory() as db:
        cred_repo = CredentialRepository(db)
        old_cred = await cred_repo.create(provider="anthropic", name="From", api_key="sk-from")
        new_cred = await cred_repo.create(provider="deepseek", name="To", api_key="sk-to")
        anthropic = await AgentRepository(db).create(
            display_name="From", source_kind="provider", provider_id="anthropic"
        )
        deepseek = await AgentRepository(db).create(display_name="To", source_kind="provider", provider_id="deepseek")
        if target == "host":
            new_oauth = await AgentRepository(db).create(
                display_name="To Host",
                source_kind="oauth",
                billing_mode="subscription",
                engine_kind="claude_code",
            )
            new_oauth_id = new_oauth.id
        await db.commit()
        old_cred_id = old_cred.id
        new_cred_id = new_cred.id
    res = await service.send_or_create(
        "demo",
        "start",
        agent_id_provided=True,
        agent_id=anthropic.id,
        model_provided=True,
        model="claude-sonnet-4-6",
    )
    sid = res["session_id"]
    async with service.session_manager.stream_messages(sid) as stream, asyncio.timeout(5):
        if await service.session_manager.get_status(sid) != "completed":
            async for event in stream:
                if (
                    isinstance(event, LiveMessage)
                    and event.message.get("type") == "runtime_status"
                    and event.message["status"] == "completed"
                ):
                    break
    native = str(uuid4())
    await service.meta_store.update_engine_binding(
        sid, engine_thread_id=native, account_ref=None, engine_kind="claude_code"
    )
    if not resident:
        await service.session_manager.close_session(sid)
    original = service.session_manager.sessions.get(sid)
    opened = len(driver.opened_specs)
    relative = Path("projects") / re.sub(r"[^A-Za-z0-9]", "-", str((root / "projects" / "demo").resolve()))
    base = root / "runtime" / "claude-api-state"
    old_ns = f"cred-b-{old_cred_id}"
    new_ns = f"cred-b-{new_cred_id}"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(base / old_ns))
    src = base / old_ns / relative
    dst = base / new_ns / relative
    if target != "missing":
        src.mkdir(parents=True)
        if target == "escape":
            outside = root / "outside.jsonl"
            outside.write_text("outside transcript")
            (src / f"{native}.jsonl").symlink_to(outside)
        else:
            (src / f"{native}.jsonl").write_text("fixture transcript")
        (src / native).mkdir()
        (src / native / "subagent.jsonl").write_text("child")
    if target == "unwritable":
        base.joinpath(new_ns).write_text("not a directory")
    if source_deleted:
        async with factory() as db:
            await CredentialRepository(db).delete(old_cred_id)
            await db.commit()
    if target == "host":
        switch = service.update_session_config(
            "demo",
            sid,
            agent_id_provided=True,
            agent_id=new_oauth_id,
        )
    else:
        switch = service.update_session_config(
            "demo",
            sid,
            agent_id_provided=True,
            agent_id=deepseek.id,
            model_provided=True,
            model="deepseek-v4-pro",
        )
    if target != "managed":
        with pytest.raises(SessionConfigSwitchError) as raised:
            await switch
        assert isinstance(raised.value, SessionTranscriptTransferError) is (target != "unwritable")
        assert (await service.meta_store.get(sid)).credential_id == old_cred_id
        assert service.session_manager.sessions.get(sid) is original
        assert len(driver.opened_specs) == opened
        assert not (host / ".claude").exists()
        assert not (dst / f"{native}.jsonl").exists()
        return
    await switch
    assert (dst / f"{native}.jsonl").read_text() == "fixture transcript"
    assert (dst / native / "subagent.jsonl").read_text() == "child"
    await service.send_or_create("demo", "continue", session_id=sid)
    assert driver.opened_specs[-1].resume_thread_id == native


class MissingEngine(FakeEngineDriver):
    async def open_session(self, spec):
        self.opened_specs.append(spec)
        raise EngineCLINotFoundError("missing")


@pytest.mark.parametrize("driver", [MissingEngine], indirect=True)
async def test_open_failure_revokes_issued_token(runtime):
    driver, _, service, _ = runtime
    registry = SessionMCPTokenRegistry()
    service.session_manager.configure_session_mcp(registry, lambda: "http://127.0.0.1/mcp")
    with pytest.raises(AgentStartupError):
        await service.session_manager.send_new_session("demo", "first")
    assert registry.resolve(driver.opened_specs[0].mcp_bearer_token) is None


async def test_uncommitted_reconnect_revokes_candidate_preserves_original(runtime):
    driver, factory, service, _ = runtime
    manager = service.session_manager
    registry = SessionMCPTokenRegistry()
    manager.configure_session_mcp(registry, lambda: "http://127.0.0.1/mcp")
    sid = await _completed_session(service)
    meta = await service.meta_store.get(sid)

    transactions = sessionmaker()
    factory.configure(sync_session_class=transactions)

    def fail_commit(session):
        raise RuntimeError("config commit failed")

    with (
        database_event(transactions, "before_commit", fail_commit),
        pytest.raises(RuntimeError, match="config commit failed"),
    ):
        await manager.switch_session_config(
            sid,
            meta,
            target_agent_id=meta.agent_id,
            target_model=meta.model,
            target_permission_mode=meta.permission_mode,
            target_reasoning_effort="high",
        )
    assert (await service.meta_store.get(sid)).reasoning_effort == meta.reasoning_effort
    assert registry.resolve(driver.opened_specs[-1].mcp_bearer_token) is None
    assert registry.resolve(driver.opened_specs[0].mcp_bearer_token) is not None
    assert await anext(driver.handles[-1].events(), None) is None


async def test_eviction_preserves_live_subscription(runtime):
    _, _, service, _ = runtime
    manager = service.session_manager
    sid = await _completed_session(service)
    async with manager.stream_messages(sid) as stream, asyncio.timeout(4):
        await manager.close_session(sid, reason="idle timeout")
        await service.send_or_create("demo", "continued", session_id=sid)
        async for event in stream:
            if isinstance(event, LiveMessage) and event.message.get("type") == "log_entry":
                assert event.message["entry"]["content"][0]["text"] == "continued"
                break
        else:
            pytest.fail("Subscription ended before the continued message arrived")


async def _create_child_delivery(repo: WakeupDeliveryRepository, sid: str):
    return await repo.create(
        origin_session_id=sid,
        project_name="demo",
        operation="delegate_task",
        source_kind="delegated_task",
        delegated_session_id="child",
        user_id="default",
    )


async def test_cold_wakeup_serializes_with_send_and_switch(runtime, admission_locks):
    driver, factory, service, _ = runtime
    manager = service.session_manager
    sid = await _completed_session(service)
    await manager.close_session(sid)
    async with factory() as db:
        delivery = await _create_child_delivery(WakeupDeliveryRepository(db), sid)
    entered, release = asyncio.Event(), asyncio.Event()

    async def gated(handle):
        entered.set()
        await release.wait()

    driver.before_start = gated
    async with asyncio.timeout(6):
        wakeup = asyncio.create_task(
            service.wakeup_coordinator.on_delegated_task_terminal(delivery.delivery_id, {"status": "completed"})
        )
        await entered.wait()
        attempted = {"user-send": asyncio.Event(), "config-switch": asyncio.Event()}
        admission_locks.attempts.update(attempted)
        send = asyncio.create_task(service.send_or_create("demo", "next", session_id=sid), name="user-send")
        switch = asyncio.create_task(
            service.update_session_config("demo", sid, model_provided=True, model="claude-sonnet-4-6"),
            name="config-switch",
        )
        try:
            await asyncio.gather(*(event.wait() for event in attempted.values()))
            assert not send.done()
            assert not switch.done()
        finally:
            release.set()
        results = await asyncio.gather(wakeup, send, switch, return_exceptions=True)
        assert results[0] == "acknowledged"
        assert isinstance(results[1], dict)
        if not isinstance(results[2], SessionBusyError):
            assert isinstance(results[2], dict), results[2]
            assert results[2]["session"]["model"] == "claude-sonnet-4-6"
        assert len(driver.handles) == 2


async def _queue_wakeup(driver, factory, service):
    sid = await _completed_session(service)
    driver.accept_inputs = False
    async with factory() as db:
        record = await _create_child_delivery(WakeupDeliveryRepository(db), sid)
    outcome = await service.wakeup_coordinator.on_delegated_task_terminal(record.delivery_id, {"status": "completed"})
    assert outcome == "dispatched"
    return sid, record.delivery_id, driver.handles[-1].sent_messages[-1]["message_uuid"]


async def test_receipt_committed_after_reconcile_read_wins(runtime):
    driver, factory, service, _ = runtime
    sid, delivery_id, message_uuid = await _queue_wakeup(driver, factory, service)
    manager = service.session_manager
    coordinator = service.wakeup_coordinator
    entered, release = asyncio.Event(), asyncio.Event()

    def delay_after_read(conn, cursor, statement, parameters, context, executemany):
        if (
            not entered.is_set()
            and asyncio.current_task() is reconcile
            and "FROM agent_session_event_log " in statement
        ):
            entered.set()
            await_only(release.wait())

    async with manager.stream_messages(sid) as stream, asyncio.timeout(4):
        with database_event(factory.kw["bind"].sync_engine, "after_cursor_execute", delay_after_read):
            reconcile = asyncio.create_task(coordinator.reconcile_session(sid))
            try:
                await entered.wait()
                driver.handles[-1].push_event(
                    {"type": "command_lifecycle", "state": "accepted", "command_uuid": message_uuid}
                )
                async for event in stream:
                    if isinstance(event, LiveMessage) and event.message.get("op") == "remove":
                        break
            finally:
                release.set()
            counts = await reconcile
            assert counts["acknowledged"] == 1
    async with factory() as db:
        assert (await WakeupDeliveryRepository(db).get(delivery_id)).status == "acknowledged"


async def test_unknown_delivery_remains_visible_without_blocking_later_turns(runtime):
    driver, _, service, _ = runtime
    turns = asyncio.Queue()
    driver.turn_handler = turns.put
    manager = service.session_manager
    async with asyncio.timeout(5):
        sid = (await service.send_or_create("demo", "first"))["session_id"]
        await turns.get()
        driver.accept_inputs = False
        queued = await service.send_or_create("demo", "uncertain", session_id=sid)
        await service.send_queued_message_now("demo", sid, queued["queued_message"]["id"])
        await manager.close_session(sid)
        driver.accept_inputs = True
        [unknown] = await manager.get_queued_messages_snapshot(sid)
        assert unknown["state"] == "unknown"
        await service.update_session_config("demo", sid, model_provided=True, model="claude-opus-4-6")
        assert (await service.send_or_create("demo", "follow", session_id=sid))["status"] == "accepted"
        follow = await turns.get()
        assert (await service.send_or_create("demo", "next", session_id=sid))["status"] == "queued"
        for state in ("running", "idle"):
            follow.emit({"type": "system", "subtype": "session_state_changed", "state": state})
        assert (await turns.get()).content == "next"
        assert [msg["content"] for msg in follow.handle.sent_messages] == ["follow", "next"]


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
        else:
            pytest.fail("Stream closed before wakeup_terminal_result")
    await service.wakeup_coordinator.drain()
    assert not await manager.get_queued_messages_snapshot(sid)


@pytest.mark.parametrize("terminal", ["failed", "interrupted"])
async def test_delegated_partial_answer_preserves_terminal_status(runtime, terminal):
    from server.agent_runtime.delegation import DelegatedSessionSpec
    from server.agent_runtime.session_manager import DriverDelegatedSessionRunner

    driver, factory, service, root = runtime

    async def partial(ctx):
        ctx.emit({"type": "assistant", "content": [{"type": "text", "text": "partial report"}]})
        if terminal == "interrupted":
            ctx.emit({"type": "result", "subtype": "interrupted", "session_status": "interrupted", "is_error": False})
        ctx.handle.end_event_stream()

    async def consume(entry):
        pass

    driver.turn_handler = partial
    runner = DriverDelegatedSessionRunner(
        drivers=service.session_manager.drivers, meta_store=service.meta_store, session_factory=factory
    )
    await service.meta_store.create("demo", "parent", source_kind="direct", engine_kind="claude_code")
    outcome = await runner.run_delegated_session(
        DelegatedSessionSpec(
            delegated_session_id="child",
            parent_session_id="parent",
            parent_tool_call_id=None,
            project_name="demo",
            data_root=root,
            user_id="default",
            role="general",
            task="review",
            title=None,
            mcp_url="",
            mcp_bearer_token="",
            emit_event=consume,
        )
    )
    assert outcome.status == terminal
    assert outcome.summary == "partial report"


async def test_startup_wakeup_receives_ready_loopback_grant(
    runtime, app_lifespan_background_stubs, bound_db_factory, monkeypatch
):
    import server.app as app_module
    from tests.unit.server.app_lifespan_support import stub_lifespan_dependencies

    driver, factory, service, _ = runtime
    sid = await _completed_session(service)
    await service.session_manager.close_session(sid)
    await service.startup()
    await service.shutdown()
    async with factory() as db:
        repo = WakeupDeliveryRepository(db)
        record = await _create_child_delivery(repo, sid)
        await repo.save_terminal_payload(record.delivery_id, {"status": "completed"})

    stub_lifespan_dependencies(monkeypatch)
    monkeypatch.setattr(app_module.assistant, "assistant_service", service)
    async with app_module.lifespan(app_module.app):
        assert len(driver.opened_specs) == 2
        spec = driver.opened_specs[-1]
        assert spec.mcp_url == app_module.app.state.session_mcp_server.url
        assert app_module.session_mcp_registry.resolve(spec.mcp_bearer_token).session_id == sid


async def test_cancelling_candidate_start_revokes_its_grant(runtime):
    driver, _, service, _ = runtime
    manager = service.session_manager
    registry = SessionMCPTokenRegistry()
    manager.configure_session_mcp(registry, lambda: "http://127.0.0.1/mcp")
    entered = asyncio.Event()
    candidates = []

    async def wait_for_start(handle):
        candidates.append(handle)
        entered.set()
        await asyncio.Event().wait()

    driver.before_start = wait_for_start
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


async def test_registry_load_failure_revokes_issued_token(runtime, monkeypatch):
    _, factory, service, _ = runtime
    registry = SessionMCPTokenRegistry()
    manager = service.session_manager
    manager.configure_session_mcp(registry, lambda: "http://127.0.0.1/mcp")
    issued = []
    issue = registry.issue

    def issue_token(**kwargs):
        token = issue(**kwargs)
        issued.append(token.token)
        return token

    async with factory.kw["bind"].begin() as conn:
        await conn.run_sync(McpServer.__table__.drop)

    monkeypatch.setattr(registry, "issue", issue_token)
    with pytest.raises(AgentStartupError) as error:
        await manager.send_new_session("demo", "first")
    assert isinstance(error.value.__cause__, OperationalError)
    assert len(issued) == 1
    assert registry.resolve(issued[0]) is None


@pytest.mark.parametrize("connection_path", [None, "connection-cli"])
async def test_subscription_probe_uses_effective_cli_path(runtime, monkeypatch, connection_path):
    from lib.config.repository import SystemSettingRepository

    driver, factory, service, root = runtime
    async with factory() as db:
        conn = await AgentRepository(db).create(
            display_name="Subscription",
            source_kind="oauth",
            billing_mode="subscription",
            engine_kind="claude_code",
            cli_path=connection_path,
            account_ref=driver.current_account_ref,
        )
        await SystemSettingRepository(db).upsert("agent_cli_path_claude_code", str(root / "instance-cli"))
        await db.commit()
    paths = []
    probe = driver.probe_auth

    async def observe(**kwargs):
        paths.append(kwargs["cli_path"])
        return await probe(**kwargs)

    monkeypatch.setattr(driver, "probe_auth", observe)
    await _completed_session(service, agent_id=conn.id)
    assert paths == [connection_path or str(root / "instance-cli")]


async def test_nonresident_identity_initialize_receives_instance_cli(runtime):
    from lib.config.repository import SystemSettingRepository

    driver, factory, service, root = runtime
    instance_path = str(root / "instance-cli")
    async with factory() as db:
        conn = await AgentRepository(db).create(
            display_name="Subscription",
            source_kind="oauth",
            billing_mode="subscription",
            engine_kind="claude_code",
            account_ref=driver.current_account_ref,
        )
        await SystemSettingRepository(db).upsert("agent_cli_path_claude_code", instance_path)
        await db.commit()
    sid = await _completed_session(service, agent_id=conn.id)
    await service.session_manager.close_session(sid)
    driver.logged_in = False
    await service.update_session_config("demo", sid, reasoning_effort_provided=True, reasoning_effort="high")
    assert driver.opened_specs[-1].explicit_cli_path == instance_path


async def test_restarted_orchestrator_reports_interrupted_child_without_replaying(runtime):
    from server.agent_runtime.delegation import DelegatedTaskOrchestrator

    driver, factory, service, _ = runtime
    await service.meta_store.create("demo", "parent")
    async with factory() as db:
        await WakeupDeliveryRepository(db).create(
            origin_session_id="parent",
            project_name="demo",
            operation="delegate_task:general",
            source_kind="delegated_task",
            delegated_session_id="lost",
        )
    await service.wakeup_coordinator.reconcile_on_startup()
    restarted = DelegatedTaskOrchestrator(
        token_registry=SessionMCPTokenRegistry(),
        mcp_url_provider=lambda: "",
        session_factory=factory,
    )
    result = await restarted.task_status("parent", "lost")
    assert result.value
    assert result.value.status == "interrupted"
    assert result.value.summary
    assert result.value.work_state == "result_available"
    assert not driver.opened_specs


async def test_new_session_retry_skips_deleted_session_with_orphan_log(runtime):
    _, _, service, _ = runtime
    first = await service.send_or_create("demo", "old", client_key="retry")
    sid = first["session_id"]
    await service.session_manager.close_session(sid)
    assert await service.meta_store.delete(sid)
    assert await service.event_log_store.find_by_client_key(sid, "retry") == first["entry"]
    second = await service.send_or_create("demo", "new", client_key="retry")
    assert second["session_id"] != sid
    assert second["entry"]["content"][0]["text"] == "new"


async def test_retry_new_session_recovers_same_key_per_project_after_restart(runtime):
    driver, _, service, root = runtime
    await asyncio.to_thread(service.pm.create_project, "other")
    first = await service.send_or_create("demo", "one", client_key="shared")
    second = await service.send_or_create("other", "two", client_key="shared")
    assert first["session_id"] != second["session_id"]
    await service.shutdown()
    restarted = AssistantService(
        project_root=root,
        data_root=root,
        drivers=DriverRegistry({"claude_code": driver}),
        meta_store=service.meta_store,
        event_log_store=service.event_log_store,
    )
    try:
        for project, expected in [("demo", first), ("other", second)]:
            replay = await restarted.send_or_create(project, "retry", client_key="shared")
            assert replay["session_id"] == expected["session_id"]
            assert replay["entry"] == expected["entry"]
    finally:
        await restarted.shutdown()
