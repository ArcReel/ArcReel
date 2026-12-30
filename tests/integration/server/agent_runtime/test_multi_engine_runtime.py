"""High-value FakeEngineDriver top-level integration tests for Spec #4302 / Issue #4304."""

import asyncio
from datetime import UTC
from pathlib import Path

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from lib.agent.session_config import CrossEngineSwitchUnsupportedError, MissingAgentError
from lib.billing.usage_summary import UsageFilterOptions, build_summary
from lib.db.base import DEFAULT_USER_ID, Base
from lib.db.models.api_call import ApiCall
from lib.db.repositories.agent_repo import AgentRepository
from lib.db.repositories.usage_repo import UsageRepository
from lib.db.repositories.wakeup_delivery_repo import WakeupDeliveryRepository
from lib.generation.generation_batch import GenerationBatchRequestedItem, GenerationBatchRequestSnapshot
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_result import GenerationSelectionMode
from server.agent_runtime.driver import (
    AgentEngineDriver,
    DriverRegistry,
    EngineCapabilities,
)
from server.agent_runtime.event_log import EventLogStore
from server.agent_runtime.fake_driver import FakeEngineDriver, FakeTurnContext
from server.agent_runtime.keyed_locks import KeyedLocks
from server.agent_runtime.models import LiveMessage
from server.agent_runtime.service import AssistantService, RewriteAnchorError
from server.agent_runtime.session_manager import (
    SessionBusyError,
    SessionConfigSwitchError,
)
from server.agent_runtime.session_store import SessionMetaStore
from server.agent_runtime.wakeup_delivery import (
    ENTRY_SUBTYPE_WAKEUP_TERMINAL_RESULT,
    WakeupDeliveryCoordinator,
)
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.agent import assistant
from server.services.auxiliary_text import AuxiliaryTextService
from tests.fakes import bind_session_factory


async def _make_env(tmp_path: Path, driver: AgentEngineDriver, *, admission_locks: KeyedLocks | None = None):
    db_path = tmp_path / "runtime.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    data_root = tmp_path / "data"
    project_dir = data_root / "projects" / "demo"
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "project.json").write_text('{"name":"demo","title":"Demo"}', encoding="utf-8")

    registry = DriverRegistry({"claude_code": driver})
    meta_store = SessionMetaStore(session_factory=factory)
    event_log_store = EventLogStore(session_factory=factory)
    service = AssistantService(
        project_root=tmp_path,
        data_root=data_root,
        drivers=registry,
        admission_locks=admission_locks,
        meta_store=meta_store,
        event_log_store=event_log_store,
    )
    queue = GenerationQueue(session_factory=factory)
    service.wakeup_coordinator = WakeupDeliveryCoordinator(
        queue=queue,
        meta_store=meta_store,
        session_locks=service._admission_locks,
        event_log_store=event_log_store,
        dispatcher=service._DriverWakeupDispatcher(service),
        session_factory=factory,
        projects=service.pm,
        on_presented=service.session_manager.broadcast_external_entry,
        receipt_checker=service.session_manager,
        held_by_engine=service.session_manager.holds_queued_message,
    )
    service.session_manager.set_wakeup_reconcile_listener(service.wakeup_coordinator.schedule_session_reconcile)
    return engine, factory, service, queue, data_root


async def _wait_idle(service: AssistantService, session_id: str) -> None:
    async with asyncio.timeout(5.0):
        while True:
            status = await service.session_manager.get_status(session_id)
            if status in {"completed", "idle", "error", "interrupted"}:
                return
            await asyncio.sleep(0.02)


@pytest.mark.asyncio
async def test_atomic_config_switch_preserves_state_on_failure(tmp_path: Path) -> None:
    driver = FakeEngineDriver()
    engine, factory, service, _queue, _data_root = await _make_env(tmp_path, driver)
    try:
        async with factory() as db:
            conn = await AgentRepository(db).create(
                display_name="Primary OAuth",
                source_kind="oauth",
                billing_mode="subscription",
                engine_kind="claude_code",
            )
            await AgentRepository(db).set_default(conn.id)
            await db.commit()
            conn_id = conn.id

        res = await service.send_or_create(
            "demo", "hello", agent_id_provided=True, agent_id=conn_id, model_provided=True, model="claude-sonnet-4-6"
        )
        session_id = res["session_id"]
        await _wait_idle(service, session_id)

        driver.fail_next_set_model = RuntimeError("model rejected by upstream")
        with pytest.raises(SessionConfigSwitchError):
            await service.update_session_config(
                "demo",
                session_id,
                model_provided=True,
                model="claude-opus-4-6",
            )

        meta_after_fail = await service.meta_store.get(session_id)
        assert meta_after_fail is not None
        assert meta_after_fail.model == "claude-sonnet-4-6"
        assert driver.handles[-1].active_model == "claude-sonnet-4-6"

        switched = await service.update_session_config(
            "demo",
            session_id,
            model_provided=True,
            model="claude-opus-4-6",
            permission_mode_provided=True,
            permission_mode="auto-accept-edits",
        )
        assert switched["switch_mode"] == "hot"
        meta_after_ok = await service.meta_store.get(session_id)
        assert meta_after_ok is not None
        assert meta_after_ok.model == "claude-opus-4-6"
        assert meta_after_ok.permission_mode == "auto-accept-edits"
    finally:
        await service.shutdown()
        await engine.dispose()


@pytest.mark.asyncio
async def test_new_turn_during_idle_settle_suppresses_stale_terminal_status(tmp_path: Path) -> None:
    settle_entered, release_settle = asyncio.Event(), asyncio.Event()
    finish_next = asyncio.Event()

    async def gated_context_usage() -> None:
        settle_entered.set()
        await release_settle.wait()

    async def turn(ctx: FakeTurnContext) -> None:
        ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "running"})
        if ctx.content == "next":
            ctx.emit({"type": "assistant", "content": [{"type": "text", "text": "next turn entered"}]})
            await finish_next.wait()
        ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "idle"})

    driver = FakeEngineDriver(turn_handler=turn, context_usage=gated_context_usage)
    engine, _, service, _, _ = await _make_env(tmp_path, driver)
    manager = service.session_manager
    try:
        session_id = (await service.send_or_create("demo", "first"))["session_id"]
        async with manager.stream_messages(session_id) as stream, asyncio.timeout(5):
            await settle_entered.wait()
            await service.send_or_create("demo", "next", session_id=session_id)
            release_settle.set()
            async for item in stream:
                if isinstance(item, LiveMessage):
                    assert item.message.get("type") != "runtime_status" or item.message["status"] != "completed"
                    if item.message.get("entry", {}).get("content") == [{"type": "text", "text": "next turn entered"}]:
                        break
            else:
                pytest.fail("session stream closed before the next turn")
            assert await manager.get_status(session_id) == "running"
            finish_next.set()
            async for item in stream:
                if isinstance(item, LiveMessage) and item.message.get("status") == "completed":
                    break
            else:
                pytest.fail("session stream closed before completion")
    finally:
        release_settle.set()
        finish_next.set()
        await service.shutdown()
        await engine.dispose()


@pytest.mark.asyncio
async def test_summary_branch_retry_with_same_client_key_replays_accepted_session(tmp_path: Path) -> None:
    """摘要分支按 client_key 去重：重试（含进程内映射丢失后）重放已受理的分支，不再建第二个会话。"""
    pi = FakeEngineDriver(
        engine_kind="pi",
        capabilities=EngineCapabilities(engine_kind="pi", supports_cold_resume=True, supports_native_fork=False),
        current_account_ref=None,
    )
    engine, factory, service, _queue, _data_root = await _make_env(tmp_path, pi)
    service.session_manager.drivers.register(pi)
    try:
        from lib.db.repositories.custom_provider_repo import CustomProviderRepository

        async with factory() as db:
            cp = await CustomProviderRepository(db).create_provider(
                display_name="Chat Gateway",
                discovery_format="openai",
                base_url="https://gateway.example/v1",
                api_key="sk-chat",
                models=[
                    {
                        "model_id": "gpt-4o-mini",
                        "display_name": "GPT-4o Mini",
                        "endpoint": "openai-chat",
                        "is_default": True,
                        "is_enabled": True,
                    }
                ],
            )
            gateway = await AgentRepository(db).create(
                display_name="Gateway", source_kind="provider", provider_id=cp.provider_id, engine_kind="pi"
            )
            await db.commit()

        res = await service.send_or_create(
            "demo",
            "start",
            agent_id_provided=True,
            agent_id=gateway.id,
            model_provided=True,
            model="gpt-4o-mini",
        )
        origin_id = res["session_id"]
        await _wait_idle(service, origin_id)
        opened_before = len(pi.opened_specs)

        first = await service.branch_session_from_summary("demo", origin_id, content="go on", client_key="ck-branch")
        retry = await service.branch_session_from_summary("demo", origin_id, content="go on", client_key="ck-branch")
        service._new_session_client_keys.clear()
        recovered = await service.branch_session_from_summary(
            "demo", origin_id, content="go on", client_key="ck-branch"
        )

        assert first["session_id"] != origin_id
        assert retry["session_id"] == first["session_id"]
        assert recovered["session_id"] == first["session_id"]
        assert retry["branch_mode"] == recovered["branch_mode"] == "summary"
        assert retry["origin_session_id"] == origin_id
        assert len(pi.opened_specs) == opened_before + 1
    finally:
        await service.shutdown()
        await engine.dispose()


def _text_of(content: object) -> str:
    if isinstance(content, str):
        return content
    assert isinstance(content, list)
    return "\n".join(str(block.get("text") or "") for block in content if isinstance(block, dict))


@pytest.mark.asyncio
async def test_summary_branch_keeps_last_text_entries_localizes_and_rejects_unknown_anchor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """摘要取最后 20 条有文字的消息（工具噪声不挤占窗口），系统文字按 locale 输出；锚点不存在时不建会话。"""
    pi = FakeEngineDriver(
        engine_kind="pi",
        capabilities=EngineCapabilities(engine_kind="pi", supports_cold_resume=True, supports_native_fork=False),
        current_account_ref=None,
    )
    engine, factory, service, _queue, _data_root = await _make_env(tmp_path, pi)
    service.session_manager.drivers.register(pi)
    try:
        from lib.db.repositories.custom_provider_repo import CustomProviderRepository

        async with factory() as db:
            cp = await CustomProviderRepository(db).create_provider(
                display_name="Chat Gateway",
                discovery_format="openai",
                base_url="https://gateway.example/v1",
                api_key="sk-chat",
                models=[
                    {
                        "model_id": "gpt-4o-mini",
                        "display_name": "GPT-4o Mini",
                        "endpoint": "openai-chat",
                        "is_default": True,
                        "is_enabled": True,
                    }
                ],
            )
            gateway = await AgentRepository(db).create(
                display_name="Gateway", source_kind="provider", provider_id=cp.provider_id, engine_kind="pi"
            )
            await db.commit()
        res = await service.send_or_create(
            "demo",
            "start",
            agent_id_provided=True,
            agent_id=gateway.id,
            model_provided=True,
            model="gpt-4o-mini",
        )
        origin_id = res["session_id"]
        await _wait_idle(service, origin_id)

        crafted: list[dict[str, object]] = [
            {"uuid": f"u{i}", "type": "user", "content": [{"type": "text", "text": f"msg-{i}"}]} for i in range(25)
        ]
        crafted += [
            {"uuid": f"t{i}", "type": "assistant", "content": [{"type": "tool_use", "id": f"x{i}"}]} for i in range(30)
        ]
        audio_path = ".arcreel/attachments/" + "a" * 32 + "/media.wav"
        video_path = ".arcreel/attachments/" + "b" * 32 + "/media.mp4"
        crafted[24] = {
            "type": "user",
            "content": [
                {"type": "text", "text": "msg-24 " + "x" * 390},
                {"type": "audio", "relative_path": audio_path, "media_type": "audio/wav", "size_bytes": 5},
                {"type": "video", "relative_path": video_path, "media_type": "video/mp4", "size_bytes": 8},
            ],
        }
        crafted.append({"uuid": "anchor", "type": "user", "content": [{"type": "text", "text": "after-anchor"}]})

        async def fake_entries(_session_id: str) -> list[dict[str, object]]:
            return crafted

        monkeypatch.setattr(service.event_log, "list_entries", fake_entries)
        opened_before = len(pi.opened_specs)

        with pytest.raises(RewriteAnchorError):
            await service.branch_session_from_summary("demo", origin_id, content="", anchor_entry_uuid="missing")
        assert len(pi.opened_specs) == opened_before

        await service.branch_session_from_summary(
            "demo", origin_id, content="", anchor_entry_uuid="anchor", locale="en"
        )
        sent = _text_of(pi.handles[-1].sent_messages[0]["content"])
        assert "msg-4\n" not in sent
        assert "- User: msg-5" in sent
        assert "- User: msg-24" in sent
        assert (
            f'Attached audio file: {{"relative_path": "{audio_path}", "media_type": "audio/wav", "size_bytes": 5}}'
            in sent
        )
        assert (
            f'Attached video file: {{"relative_path": "{video_path}", "media_type": "video/mp4", "size_bytes": 8}}'
            in sent
        )
        assert "after-anchor" not in sent
        assert "Continue from this summary." in sent
    finally:
        await service.shutdown()
        await engine.dispose()


async def test_resume_rejects_connection_whose_engine_changed_after_binding(tmp_path: Path) -> None:
    codex = FakeEngineDriver(
        engine_kind="codex",
        capabilities=EngineCapabilities(engine_kind="codex", supports_cold_resume=True),
        current_account_ref=None,
    )
    pi = FakeEngineDriver(
        engine_kind="pi",
        capabilities=EngineCapabilities(engine_kind="pi", supports_cold_resume=True),
        current_account_ref=None,
    )
    engine, factory, service, _queue, _data_root = await _make_env(tmp_path, codex)
    service.session_manager.drivers.register(codex)
    service.session_manager.drivers.register(pi)
    try:
        async with factory() as db:
            conn = await AgentRepository(db).create(
                display_name="Codex OAuth",
                source_kind="oauth",
                billing_mode="subscription",
                engine_kind="codex",
            )
            await db.commit()
            conn_id = conn.id

        res = await service.send_or_create("demo", "start", agent_id_provided=True, agent_id=conn_id)
        session_id = res["session_id"]
        await _wait_idle(service, session_id)
        await service.session_manager.close_session(session_id, reason="force cold resume")

        async with factory() as db:
            await AgentRepository(db).update(conn_id, engine_kind="pi")
            await db.commit()

        with pytest.raises(CrossEngineSwitchUnsupportedError):
            await service.send_or_create("demo", "continue", session_id=session_id)

        async with factory() as db:
            delivery = await WakeupDeliveryRepository(db).create(
                origin_session_id=session_id,
                project_name="demo",
                operation="delegate_task:review",
                source_kind="delegated_task",
                delegated_session_id="sub-engine",
                user_id=DEFAULT_USER_ID,
            )
        outcome = await service.wakeup_coordinator.on_delegated_task_terminal(
            delivery.delivery_id,
            {"kind": "delegated_task", "status": "completed", "summary": "review ok"},
        )
        assert outcome == "suppressed"
        entries = await service.event_log.list_entries(session_id)
        wakeup_entries = [e for e in entries if e.get("subtype") == ENTRY_SUBTYPE_WAKEUP_TERMINAL_RESULT]
        assert wakeup_entries[-1]["reason"] == "engine_changed"
        assert pi.opened_specs == []
    finally:
        await service.shutdown()
        await engine.dispose()


@pytest.mark.asyncio
async def test_deleted_connection_and_account_change_block_resume_and_wakeup(tmp_path: Path) -> None:
    driver = FakeEngineDriver(current_account_ref="claude.ai:org-1:acct-a")
    engine, factory, service, _queue, _data_root = await _make_env(tmp_path, driver)
    try:
        async with factory() as db:
            repo = AgentRepository(db)
            c1 = await repo.create(
                display_name="Sub 1",
                source_kind="oauth",
                billing_mode="subscription",
                engine_kind="claude_code",
                account_ref="claude.ai:org-1:acct-a",
                account_label="user-a@example.com",
            )
            c2 = await repo.create(
                display_name="Backup Sub",
                source_kind="oauth",
                billing_mode="subscription",
                engine_kind="claude_code",
                account_ref="claude.ai:org-9:acct-z",
            )
            await repo.set_default(c2.id)
            await db.commit()
            c1_id = c1.id

        res = await service.send_or_create("demo", "start", agent_id_provided=True, agent_id=c1_id)
        session_id = res["session_id"]
        await _wait_idle(service, session_id)
        await service.session_manager.close_session(session_id, reason="force cold resume")

        driver.current_account_ref = "claude.ai:org-2:acct-b"
        continued = await service.send_or_create("demo", "continue", session_id=session_id)
        assert continued["session_id"] == session_id
        await _wait_idle(service, session_id)
        assert (await service.meta_store.get(session_id)).account_ref == "claude.ai:org-2:acct-b"
        await service.session_manager.close_session(session_id, reason="force cold resume")

        driver.current_account_ref = "claude.ai:org-1:acct-a"
        async with factory() as db:
            await AgentRepository(db).delete(c1_id)
            await db.commit()

        with pytest.raises(MissingAgentError):
            await service.send_or_create("demo", "after delete", session_id=session_id)

        async with factory() as db:
            delivery2 = await WakeupDeliveryRepository(db).create(
                origin_session_id=session_id,
                project_name="demo",
                operation="delegate_task:general",
                source_kind="delegated_task",
                delegated_session_id="sub-2",
                user_id=DEFAULT_USER_ID,
            )
        outcome2 = await service.wakeup_coordinator.on_delegated_task_terminal(
            delivery2.delivery_id,
            {"kind": "delegated_task", "status": "completed", "summary": "prep ok"},
        )
        assert outcome2 == "suppressed"
        entries2 = await service.event_log.list_entries(session_id)
        wakeup_entries2 = [e for e in entries2 if e.get("subtype") == ENTRY_SUBTYPE_WAKEUP_TERMINAL_RESULT]
        assert wakeup_entries2[-1]["reason"] == "connection_deleted"
    finally:
        await service.shutdown()
        await engine.dispose()


@pytest.mark.asyncio
async def test_dual_plane_billing_excludes_subscription_from_cash_totals(tmp_path: Path) -> None:
    driver = FakeEngineDriver(
        default_model="claude-sonnet-4-6",
        default_input_tokens=2000,
        default_output_tokens=500,
    )
    engine, factory, service, _queue, _data_root = await _make_env(tmp_path, driver)
    try:
        from lib.db.repositories.credential_repository import CredentialRepository

        async with factory() as db:
            repo = AgentRepository(db)
            sub_conn = await repo.create(
                display_name="Claude Sub",
                source_kind="oauth",
                billing_mode="subscription",
                engine_kind="claude_code",
                account_ref="claude.ai:org-test:acct1",
            )
            await CredentialRepository(db).create(
                provider="anthropic",
                name="Anthropic Metered",
                api_key="sk-ant-metered",
                billing_mode="metered",
            )
            anthropic = await repo.create(display_name="API", source_kind="provider", provider_id="anthropic")
            await db.commit()
            sub_id = sub_conn.id

        r1 = await service.send_or_create("demo", "sub turn", agent_id_provided=True, agent_id=sub_id)
        await _wait_idle(service, r1["session_id"])
        r2 = await service.send_or_create(
            "demo",
            "metered turn",
            agent_id_provided=True,
            agent_id=anthropic.id,
            model_provided=True,
            model="claude-sonnet-4-6",
        )
        await _wait_idle(service, r2["session_id"])

        async with factory() as db:
            rows = await UsageRepository(db).fetch_summary_rows()
        summary = build_summary(
            rows,
            tz=UTC,
            since=None,
            until=None,
            filter_options=UsageFilterOptions(projects=["demo"], providers=[], models=[]),
        )
        sub_rows = [r for r in rows if r.billing_mode == "subscription"]
        metered_rows = [r for r in rows if r.billing_mode == "metered"]
        assert len(sub_rows) == 1
        assert len(metered_rows) == 1
        assert sub_rows[0].cost_amount is None
        sub_summary = summary["subscription"]
        assert isinstance(sub_summary, dict)
        assert sub_summary["calls"] == 1
        assert sub_summary["input_tokens"] == 2000
        assert sub_summary["output_tokens"] == 500
        kpi = summary["kpi"]
        assert isinstance(kpi, dict)
        assert kpi["unpriced_calls"] == 0
        if metered_rows[0].cost_amount is not None:
            assert kpi["cost"] == {"USD": pytest.approx(metered_rows[0].cost_amount)}
    finally:
        await service.shutdown()
        await engine.dispose()


@pytest.mark.asyncio
async def test_wakeup_receipt_unconfirmed_not_acknowledged_and_stranded_batch_recovery(tmp_path: Path) -> None:
    driver = FakeEngineDriver()
    engine, factory, service, queue, _data_root = await _make_env(tmp_path, driver)
    try:
        async with factory() as db:
            conn = await AgentRepository(db).create(
                display_name="OAuth",
                source_kind="oauth",
                billing_mode="subscription",
                engine_kind="claude_code",
            )
            await AgentRepository(db).set_default(conn.id)
            await db.commit()
            conn_id = conn.id

        r = await service.send_or_create("demo", "init", agent_id_provided=True, agent_id=conn_id)
        session_id = r["session_id"]
        await _wait_idle(service, session_id)

        driver.accept_inputs = False
        async with factory() as db:
            delivery = await WakeupDeliveryRepository(db).create(
                origin_session_id=session_id,
                project_name="demo",
                operation="delegate_task:general",
                source_kind="delegated_task",
                delegated_session_id="sub-queued",
                user_id=DEFAULT_USER_ID,
            )
        outcome = await service.wakeup_coordinator.on_delegated_task_terminal(
            delivery.delivery_id,
            {"kind": "delegated_task", "status": "completed", "summary": "queued work"},
        )
        assert outcome == "dispatched"
        async with factory() as db:
            fresh = await WakeupDeliveryRepository(db).get(delivery.delivery_id)
        assert fresh is not None
        assert fresh.status == "dispatched"

        resumed = await service.wakeup_coordinator.reconcile_session(session_id)
        assert resumed["skipped"] == 1
        async with factory() as db:
            still = await WakeupDeliveryRepository(db).get(delivery.delivery_id)
        assert still is not None
        assert still.status == "dispatched"
        assert not any(
            e.get("subtype") == ENTRY_SUBTYPE_WAKEUP_TERMINAL_RESULT
            for e in await service.event_log.list_entries(session_id)
        )

        await service.wakeup_coordinator.stop()
        await service.session_manager.close_session(session_id, reason="simulated restart")
        counts = await service.wakeup_coordinator.reconcile_on_startup()
        assert counts["suppressed"] >= 1
        entries = await service.event_log.list_entries(session_id)
        assert any(
            e.get("subtype") == ENTRY_SUBTYPE_WAKEUP_TERMINAL_RESULT
            and e.get("reason") == "dispatch_unconfirmed_after_crash"
            for e in entries
        )

        driver.accept_inputs = True
        batch_id = await queue.create_generation_batch(
            project_name="demo",
            operation="generate_image",
            requested=GenerationBatchRequestSnapshot(
                selection=GenerationSelectionMode.EXPLICIT,
                requested=[GenerationBatchRequestedItem(unit_id="u1")],
            ),
            blocked=[],
            source="session_mcp",
            origin_session_id=session_id,
            submission_state="submitting",
        )
        enqueued = await queue.enqueue_task(
            project_name="demo",
            task_type="storyboard",
            media_type="image",
            resource_id="u1",
            source="session_mcp",
            batch_id=batch_id,
            batch_unit_id="u1",
        )
        claimed = await queue.claim_next_task("image")
        assert claimed is not None
        assert claimed["task_id"] == enqueued["task_id"]
        assert await queue.mark_task_succeeded(enqueued["task_id"], {"ok": True}, expected_project_name="demo") == 1
        async with factory() as db:
            batch_delivery = await WakeupDeliveryRepository(db).create(
                origin_session_id=session_id,
                project_name="demo",
                operation="generate_image",
                source_kind="generation_batch",
                batch_id=batch_id,
                user_id=DEFAULT_USER_ID,
            )
        queue._active_submitting_batches.discard(batch_id)
        await service.wakeup_coordinator.reconcile_on_startup()
        async with factory() as db:
            b_rec = await WakeupDeliveryRepository(db).get(batch_delivery.delivery_id)
        assert b_rec is not None
        assert b_rec.status == "acknowledged"
    finally:
        await service.shutdown()
        await engine.dispose()


@pytest.fixture
async def queued_run(tmp_path: Path):
    commands: asyncio.Queue[FakeTurnContext] = asyncio.Queue()

    async def manual_frames(ctx: FakeTurnContext) -> None:
        commands.put_nowait(ctx)

    driver = FakeEngineDriver(turn_handler=manual_frames)
    engine, factory, service, _queue, _data_root = await _make_env(tmp_path, driver)
    try:
        sid = (await service.send_or_create("demo", "first"))["session_id"]
        handle = driver.handles[0]
        first = (await asyncio.wait_for(commands.get(), 3)).message_uuid
        handle.push_event({"type": "system", "subtype": "session_state_changed", "state": "running"})
        handle.push_event({"type": "command_lifecycle", "command_uuid": first, "state": "queued"})
        handle.push_event({"type": "command_lifecycle", "command_uuid": first, "state": "started"})
        await service.send_or_create("demo", "second", session_id=sid)
        handle.push_event({"type": "user", "uuid": first, "content": "first"})
        handle.push_event(
            {"type": "result", "subtype": "success", "model_usage": {"claude-sonnet-4-6": {"outputTokens": 3}}}
        )
        handle.push_event({"type": "command_lifecycle", "command_uuid": first, "state": "completed"})
        handle.push_event({"type": "system", "subtype": "session_state_changed", "state": "idle"})
        second = (await asyncio.wait_for(commands.get(), 3)).message_uuid
        handle.push_event({"type": "system", "subtype": "session_state_changed", "state": "running"})
        handle.push_event({"type": "user", "uuid": second, "content": "second"})
        yield sid, second, handle, factory, service
    finally:
        await service.shutdown()
        await engine.dispose()


async def test_each_queued_result_records_its_own_usage_and_prompt(queued_run) -> None:
    sid, second, handle, factory, service = queued_run
    handle.push_event(
        {"type": "result", "subtype": "success", "model_usage": {"claude-sonnet-4-6": {"outputTokens": 8}}}
    )
    handle.push_event({"type": "command_lifecycle", "command_uuid": second, "state": "completed"})
    handle.push_event({"type": "system", "subtype": "session_state_changed", "state": "idle"})
    async with service.session_manager.stream_messages(sid) as stream, asyncio.timeout(3):
        async for item in stream:
            if isinstance(item, LiveMessage) and item.message.get("type") == "log_turn_complete":
                break
    await _wait_idle(service, sid)
    async with factory() as db:
        rows = (await db.scalars(select(ApiCall).where(ApiCall.session_id == sid).order_by(ApiCall.id))).all()
    assert [(row.prompt, row.output_tokens) for row in rows] == [("first", 3), ("second", 5)]


async def test_queued_run_blocks_reconfiguration_between_results(queued_run) -> None:
    sid, _second, _handle, _factory, service = queued_run
    with pytest.raises(SessionBusyError):
        await service.update_session_config("demo", sid, reasoning_effort_provided=True, reasoning_effort="high")


@pytest.fixture
async def title_client(tmp_path, monkeypatch):
    engine, factory, service, _, _ = await _make_env(tmp_path, FakeEngineDriver())
    try:
        async with factory() as db:
            agent = await AgentRepository(db).create(display_name="Primary", engine_kind="claude_code")
            await AgentRepository(db).set_default(agent.id)
            await db.commit()
        bind_session_factory(monkeypatch, factory)
        monkeypatch.setattr(assistant, "assistant_service", service)
        app = FastAPI()
        app.include_router(assistant.router, prefix="/{project_name}/assistant")
        app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="admin", role="admin")
        register_error_handlers(app)
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
            yield client, service
    finally:
        await service.shutdown()
        await engine.dispose()


async def test_preset_session_title_skips_generation_and_preserves_existing_title(title_client, monkeypatch):
    from unittest.mock import AsyncMock

    client, service = title_client
    generate = AsyncMock(return_value="不相关的剧情")
    monkeypatch.setattr(AuxiliaryTextService, "generate", generate)
    response = await client.post(
        "/demo/assistant/sessions/send", json={"content": "请按剧情切分", "title": "  切分  剩余原文  "}
    )
    assert response.status_code == 200, response.text
    sid = response.json()["session_id"]
    await _wait_idle(service, sid)
    assert (await service.meta_store.get(sid)).title == "切分 剩余原文"
    await service.send_or_create("demo", "继续", session_id=sid, title="其他操作")
    await _wait_idle(service, sid)
    assert (await service.meta_store.get(sid)).title == "切分 剩余原文"
    await service.meta_store.update_title(sid, "")
    await service.send_or_create("demo", "拆分镜头", session_id=sid, title=" 第 2 集拆分镜头 ")
    await _wait_idle(service, sid)
    assert (await service.meta_store.get(sid)).title == "第 2 集拆分镜头"
    generate.assert_not_awaited()


async def test_rename_rejects_blank_or_unowned_session(title_client):
    client, service = title_client
    await service.meta_store.create("demo", "one", title="原名")
    await asyncio.to_thread(service.pm.create_project, "other")
    for project, sid, title, status in [
        ("demo", "one", "", 400),
        ("demo", "one", "  ", 400),
        ("other", "one", "新名", 404),
        ("demo", "missing", "新名", 404),
        ("missing", "one", "新名", 404),
    ]:
        response = await client.patch(f"/{project}/assistant/sessions/{sid}/title", json={"title": title})
        assert response.status_code == status, response.text
    assert (await service.meta_store.get("one")).title == "原名"


@pytest.mark.parametrize(("rename", "detach"), [(False, False), (True, False), (False, True)])
async def test_first_turn_title_and_episode_survive_reload(title_client, monkeypatch, rename, detach):
    client, service = title_client

    waiting = asyncio.Event()
    release = asyncio.Event()
    tasks = []

    prompts = []

    async def title(self, project_name, prompt, *args, **kwargs):
        prompts.append(prompt)
        tasks.append(asyncio.current_task())
        waiting.set()
        await release.wait()
        return "“雨夜追逐。”"

    monkeypatch.setattr(AuxiliaryTextService, "generate", title)
    updates = []
    service.session_manager.set_activity_listener(lambda project, payload: updates.append(payload))
    try:
        async with asyncio.timeout(5):
            result = await service.send_or_create("demo", "写一段雨夜追逐戏", episode_id=2)
            sid = result["session_id"]
            await waiting.wait()
            assert "<message>\n写一段雨夜追逐戏\n</message>" in prompts[0]
            assert "never invent episode numbers, story titles, or names" in prompts[0].lower()
            store = service.meta_store
            meta = await store.get(sid)
            assert meta.episode_id == 2
            assert meta.title == "写一段雨夜追逐戏"
            await _wait_idle(service, sid)
            expected = "我的 标题" if rename else "雨夜追逐"
            async with service.session_manager.stream_messages(sid) as stream:
                if rename:
                    response = await client.patch(
                        f"/demo/assistant/sessions/{sid}/title", json={"title": " 我的  标题 "}
                    )
                    assert response.status_code == 200, response.text
                    assert response.json() == {"session_id": sid, "title": expected}
                if detach:
                    await service.session_manager.close_session(sid)
                release.set()
                await asyncio.gather(*tasks)
                async for item in stream:
                    if isinstance(item, LiveMessage) and item.message.get("type") == "session_title":
                        assert item.message["title"] == expected
                        break
                else:
                    pytest.fail("Missing title event")
            assert (await store.get(sid)).title == expected
            assert (await store.list("demo"))[0].episode_id == 2
            assert [event["title"] for event in updates if "title" in event] == [expected]
    finally:
        release.set()


async def test_cancel_delegated_task_checks_project_and_parent_before_stopping_child(tmp_path, monkeypatch):
    from server.agent_runtime.delegated_runner import DriverDelegatedSessionRunner
    from server.agent_runtime.delegation import DelegatedTaskOrchestrator, DelegateTaskRequest
    from server.mcp.session_mcp import SessionMCPTokenRegistry
    from server.services.runtime import CallerContext, ProjectScope

    starting = asyncio.Event()
    stopped = asyncio.Event()

    async def start(handle):
        starting.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    driver = FakeEngineDriver(before_start=start)
    engine, factory, service, _, root = await _make_env(tmp_path, driver)
    bind_session_factory(monkeypatch, factory)
    monkeypatch.setattr(assistant, "assistant_service", service)
    app = FastAPI()
    app.include_router(assistant.router, prefix="/api/v1/projects/{project_name}/assistant")
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="admin", role="admin")
    orchestrator = DelegatedTaskOrchestrator(
        token_registry=SessionMCPTokenRegistry(),
        mcp_url_provider=lambda: "http://127.0.0.1/mcp",
        runner=DriverDelegatedSessionRunner(drivers=service.session_manager.drivers, meta_store=service.meta_store),
        session_factory=factory,
        wakeup_coordinator=service.wakeup_coordinator,
    )
    app.state.delegation_orchestrator = orchestrator
    try:
        await service.meta_store.create("demo", "owner")
        await service.meta_store.create("demo", "other")
        child = await orchestrator.delegate(
            DelegateTaskRequest(task="review"),
            scope=ProjectScope(project_name="demo", data_root=root),
            caller=CallerContext(user_id=DEFAULT_USER_ID, source="session_mcp", session_id="owner"),
        )
        assert child.value
        task_id = child.value.task_id
        async with (
            asyncio.timeout(5),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client,
        ):
            await starting.wait()
            status = await orchestrator.task_status("owner", task_id)
            assert status.value
            assert status.value.status == "starting"
            url = f"/api/v1/projects/demo/assistant/sessions/owner/delegated-tasks/{task_id}/cancel"
            assert (await client.post(url.replace("demo", "wrong"))).status_code == 404
            assert (await client.post(url.replace("owner", "other"))).status_code == 404
            assert not stopped.is_set()
            response = await client.post(url)
            assert response.status_code == 200
            assert response.json()["status"] == "cancelled"
            assert stopped.is_set()
            assert (await client.post(url)).json() == response.json()
    finally:
        await orchestrator.stop()
        await service.shutdown()
        await engine.dispose()
