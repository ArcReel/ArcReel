"""High-value FakeEngineDriver top-level integration tests for Spec #4302 / Issue #4304."""

import asyncio
from datetime import UTC
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from lib.agent.permissions import PermissionModeUnsupportedError
from lib.agent.session_config import CrossEngineSwitchUnsupportedError, MissingAgentConnectionError
from lib.billing.usage_summary import UsageFilterOptions, build_summary
from lib.config.env_keys import PROVIDER_SECRET_KEYS
from lib.db.base import DEFAULT_USER_ID, Base
from lib.db.models.api_call import ApiCall
from lib.db.repositories.agent_connection_repo import AgentConnectionRepository
from lib.db.repositories.usage_repo import UsageRepository
from lib.db.repositories.wakeup_delivery_repo import WakeupDeliveryRepository
from lib.generation.generation_batch import GenerationBatchRequestedItem, GenerationBatchRequestSnapshot
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_result import GenerationSelectionMode
from server.agent_runtime.delegation import (
    DelegatedTaskOrchestrator,
    DelegateTaskRequest,
)
from server.agent_runtime.driver import (
    AgentEngineDriver,
    ApprovalRequest,
    ApprovalResolution,
    CapabilityUnsupportedError,
    DriverRegistry,
    EngineAccountMismatchError,
    EngineCapabilities,
)
from server.agent_runtime.event_log import EventLogStore, build_user_entry
from server.agent_runtime.fake_driver import FakeEngineDriver, FakeTurnContext
from server.agent_runtime.keyed_locks import KeyedLocks
from server.agent_runtime.models import LiveMessage
from server.agent_runtime.service import AssistantService, RewriteAnchorError
from server.agent_runtime.session_manager import (
    AgentStartupError,
    DriverDelegatedSessionRunner,
    SessionArchivedError,
    SessionBusyError,
    SessionConfigSwitchError,
)
from server.agent_runtime.session_store import SessionMetaStore
from server.agent_runtime.wakeup_delivery import (
    ENTRY_SUBTYPE_WAKEUP_TERMINAL_RESULT,
    WakeupDeliveryCoordinator,
)
from server.http.auth import EMBEDDED_AGENT_SUB, verify_token
from server.mcp.session_mcp import (
    REVIEW_ROLE_TOOL_IDS,
    SessionMCPHost,
    SessionMCPLoopbackServer,
    SessionMCPTokenRegistry,
)
from server.services.runtime import CallerContext, ProjectScope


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
            conn = await AgentConnectionRepository(db).create(
                display_name="Primary OAuth",
                auth_mode="oauth",
                billing_mode="subscription",
                engine_kind="claude_code",
                model="claude-sonnet-4-6",
            )
            await AgentConnectionRepository(db).set_active(conn.id)
            await db.commit()
            conn_id = conn.id

        res = await service.send_or_create("demo", "hello", connection_id_provided=True, connection_id=conn_id)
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
async def test_reconnect_switch_keeps_live_handle_mcp_token_valid(tmp_path: Path) -> None:
    driver = FakeEngineDriver()
    engine, factory, service, _queue, _data_root = await _make_env(tmp_path, driver)
    registry = SessionMCPTokenRegistry()
    service.session_manager.configure_session_mcp(registry, lambda: "http://127.0.0.1:9/mcp")
    try:
        async with factory() as db:
            conn = await AgentConnectionRepository(db).create(
                display_name="Primary OAuth",
                auth_mode="oauth",
                billing_mode="subscription",
                engine_kind="claude_code",
                model="claude-sonnet-4-6",
            )
            await AgentConnectionRepository(db).set_active(conn.id)
            await db.commit()
            conn_id = conn.id

        res = await service.send_or_create("demo", "hello", connection_id_provided=True, connection_id=conn_id)
        session_id = res["session_id"]
        await _wait_idle(service, session_id)

        switched = await service.update_session_config(
            "demo", session_id, reasoning_effort_provided=True, reasoning_effort="high"
        )
        assert switched["switch_mode"] == "reconnect"
        live_token = driver.opened_specs[-1].mcp_bearer_token
        assert live_token is not None
        assert registry.resolve(live_token) is not None

        driver.fail_next_start = RuntimeError("reconnect refused")
        with pytest.raises(AgentStartupError):
            await service.update_session_config(
                "demo", session_id, reasoning_effort_provided=True, reasoning_effort="low"
            )
        assert registry.resolve(live_token) is not None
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
            await db.commit()
            provider_id = f"custom-{cp.id}"

        res = await service.send_or_create(
            "demo",
            "start",
            source_kind_provided=True,
            source_kind="provider",
            provider_id_provided=True,
            provider_id=provider_id,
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
            await db.commit()
            provider_id = f"custom-{cp.id}"
        res = await service.send_or_create(
            "demo",
            "start",
            source_kind_provided=True,
            source_kind="provider",
            provider_id_provided=True,
            provider_id=provider_id,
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
        assert "after-anchor" not in sent
        assert "Continue from this summary." in sent
    finally:
        await service.shutdown()
        await engine.dispose()


async def test_negotiated_cold_resume_refusal_reaches_caller_as_capability_error(tmp_path: Path) -> None:
    """驱动在握手后才拒绝冷恢复时，启动包装层保留结构化能力错误，不改写成通用启动失败。"""
    acp = FakeEngineDriver(
        engine_kind="acp",
        capabilities=EngineCapabilities(engine_kind="acp", supports_cold_resume=True),
        current_account_ref=None,
    )
    engine, factory, service, _queue, _data_root = await _make_env(tmp_path, acp)
    service.session_manager.drivers.register(acp)
    try:
        async with factory() as db:
            conn = await AgentConnectionRepository(db).create(
                display_name="Local ACP",
                auth_mode="local_acp",
                billing_mode="subscription",
                engine_kind="acp",
            )
            await db.commit()
            conn_id = conn.id

        res = await service.send_or_create("demo", "start", connection_id_provided=True, connection_id=conn_id)
        session_id = res["session_id"]
        await _wait_idle(service, session_id)
        await service.session_manager.close_session(session_id, reason="force cold resume")

        acp.fail_next_start = CapabilityUnsupportedError("cold_resume", engine_kind="acp")
        with pytest.raises(CapabilityUnsupportedError):
            await service.send_or_create("demo", "continue", session_id=session_id)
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
            conn = await AgentConnectionRepository(db).create(
                display_name="Codex OAuth",
                auth_mode="oauth",
                billing_mode="subscription",
                engine_kind="codex",
            )
            await db.commit()
            conn_id = conn.id

        res = await service.send_or_create("demo", "start", connection_id_provided=True, connection_id=conn_id)
        session_id = res["session_id"]
        await _wait_idle(service, session_id)
        await service.session_manager.close_session(session_id, reason="force cold resume")

        async with factory() as db:
            await AgentConnectionRepository(db).update(conn_id, engine_kind="pi")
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
            repo = AgentConnectionRepository(db)
            c1 = await repo.create(
                display_name="Sub 1",
                auth_mode="oauth",
                billing_mode="subscription",
                engine_kind="claude_code",
                account_ref="claude.ai:org-1:acct-a",
                account_label="user-a@example.com",
            )
            c2 = await repo.create(
                display_name="Backup Sub",
                auth_mode="oauth",
                billing_mode="subscription",
                engine_kind="claude_code",
                account_ref="claude.ai:org-9:acct-z",
            )
            await repo.set_active(c2.id)
            await db.commit()
            c1_id = c1.id

        res = await service.send_or_create("demo", "start", connection_id_provided=True, connection_id=c1_id)
        session_id = res["session_id"]
        await _wait_idle(service, session_id)
        await service.session_manager.close_session(session_id, reason="force cold resume")

        driver.current_account_ref = "claude.ai:org-2:acct-b"
        with pytest.raises(EngineAccountMismatchError):
            await service.send_or_create("demo", "continue", session_id=session_id)

        async with factory() as db:
            delivery = await WakeupDeliveryRepository(db).create(
                origin_session_id=session_id,
                project_name="demo",
                operation="delegate_task:review",
                source_kind="delegated_task",
                delegated_session_id="sub-1",
                user_id=DEFAULT_USER_ID,
            )
        outcome = await service.wakeup_coordinator.on_delegated_task_terminal(
            delivery.delivery_id,
            {"kind": "delegated_task", "status": "completed", "summary": "review ok"},
        )
        assert outcome == "suppressed"
        entries = await service.event_log.list_entries(session_id)
        wakeup_entries = [e for e in entries if e.get("subtype") == ENTRY_SUBTYPE_WAKEUP_TERMINAL_RESULT]
        assert len(wakeup_entries) == 1
        assert wakeup_entries[0]["reason"] == "account_changed"

        driver.current_account_ref = "claude.ai:org-1:acct-a"
        async with factory() as db:
            await AgentConnectionRepository(db).delete(c1_id)
            await db.commit()

        with pytest.raises(MissingAgentConnectionError):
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
async def test_permission_mode_fail_closed_and_env_secret_isolation(tmp_path: Path) -> None:
    limited_caps = EngineCapabilities(
        engine_kind="claude_code",
        supported_permission_modes=["auto-accept-edits"],
        enforces_approval_required=False,
    )
    driver = FakeEngineDriver(capabilities=limited_caps)
    engine, factory, service, _queue, _data_root = await _make_env(tmp_path, driver)
    try:
        async with factory() as db:
            conn = await AgentConnectionRepository(db).create(
                display_name="Sub Conn",
                auth_mode="oauth",
                billing_mode="subscription",
                engine_kind="claude_code",
                account_ref="claude.ai:org-test:acct1",
            )
            await AgentConnectionRepository(db).set_active(conn.id)
            await db.commit()
            conn_id = conn.id

        with pytest.raises(PermissionModeUnsupportedError):
            await service.send_or_create(
                "demo",
                "must fail closed",
                connection_id_provided=True,
                connection_id=conn_id,
                permission_mode_provided=True,
                permission_mode="approval-required",
            )

        res = await service.send_or_create(
            "demo",
            "safe downgrade",
            connection_id_provided=True,
            connection_id=conn_id,
            permission_mode_provided=True,
            permission_mode="full-access",
        )
        await _wait_idle(service, res["session_id"])
        assert len(driver.opened_specs) == 1
        spec = driver.opened_specs[0]
        assert spec.permission_mode == "auto-accept-edits"

        for secret_key in PROVIDER_SECRET_KEYS:
            assert spec.env_overrides.get(secret_key, "") == ""
        assert verify_token(spec.env_overrides["ARCREEL_API_TOKEN"])["sub"] == EMBEDDED_AGENT_SUB
        assert spec.env_overrides["ARCREEL_EMBEDDED_AGENT"] == "1"
        assert spec.env_overrides["ARCREEL_API_BASE"]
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
            repo = AgentConnectionRepository(db)
            sub_conn = await repo.create(
                display_name="Claude Sub",
                auth_mode="oauth",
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
            await db.commit()
            sub_id = sub_conn.id

        r1 = await service.send_or_create("demo", "sub turn", connection_id_provided=True, connection_id=sub_id)
        await _wait_idle(service, r1["session_id"])
        r2 = await service.send_or_create(
            "demo",
            "metered turn",
            source_kind_provided=True,
            source_kind="provider",
            provider_id_provided=True,
            provider_id="anthropic",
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
            conn = await AgentConnectionRepository(db).create(
                display_name="OAuth",
                auth_mode="oauth",
                billing_mode="subscription",
                engine_kind="claude_code",
            )
            await AgentConnectionRepository(db).set_active(conn.id)
            await db.commit()
            conn_id = conn.id

        r = await service.send_or_create("demo", "init", connection_id_provided=True, connection_id=conn_id)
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


@pytest.mark.asyncio
async def test_delegated_review_session_mcp_and_archived_readonly_and_approvals(tmp_path: Path) -> None:

    async def _interactive_handler(ctx: FakeTurnContext) -> None:
        if ctx.spec.role == "main" and isinstance(ctx.content, str) and ctx.content == "need-approval":
            res1 = await ctx.request_approval(
                ApprovalRequest(
                    approval_id="appr-1",
                    session_id=ctx.spec.session_id,
                    category="command",
                    tool_name="Bash",
                    tool_input={"command": "echo hi"},
                )
            )
            assert res1.decision == "allow_session"
            res2 = await ctx.request_approval(
                ApprovalRequest(
                    approval_id="appr-2",
                    session_id=ctx.spec.session_id,
                    category="command",
                    tool_name="Bash",
                    tool_input={"command": "echo hi2"},
                )
            )
            assert res2.decision == "allow_once"
            ans = await ctx.ask_question(
                {
                    "question_id": "q-1",
                    "questions": [
                        {"question": "Proceed?", "options": [{"label": "Yes", "description": ""}], "multiSelect": False}
                    ],
                }
            )
            assert ans == {"Proceed?": "Yes"}
        await ctx.handle._default_turn_handler(ctx)

    driver = FakeEngineDriver(turn_handler=_interactive_handler)
    engine, factory, service, _queue, data_root = await _make_env(tmp_path, driver)
    token_registry = SessionMCPTokenRegistry()
    host = SessionMCPHost(registry=token_registry)
    loopback = SessionMCPLoopbackServer(host, bind_host="127.0.0.1", bind_port=0)

    try:
        from lib.db.repositories.credential_repository import CredentialRepository

        async with factory() as db:
            await CredentialRepository(db).create(
                provider="anthropic",
                name="Anthropic Metered",
                api_key="sk-ant-delegated-test",
                billing_mode="metered",
            )
            await db.commit()

        archived = await service.meta_store.create(
            "demo",
            "legacy-session-1",
            title="Legacy",
            engine_kind="legacy_sdk",
            archived_readonly=True,
        )
        with pytest.raises(SessionArchivedError):
            await service.send_or_create("demo", "cannot send", session_id=archived.id)
        with pytest.raises(SessionArchivedError):
            await service.update_session_config("demo", archived.id, model_provided=True, model="claude-opus-4-6")

        r = await service.send_or_create(
            "demo",
            "need-approval",
            source_kind_provided=True,
            source_kind="provider",
            provider_id_provided=True,
            provider_id="anthropic",
            model_provided=True,
            model="claude-sonnet-4-6",
            wire_protocol_provided=True,
            wire_protocol="anthropic",
            engine_kind_provided=True,
            engine_kind="claude_code",
        )
        session_id = r["session_id"]

        manager = service.session_manager
        async with manager.stream_messages(session_id) as stream, asyncio.timeout(5):
            approvals = await manager.get_pending_approvals_snapshot(session_id)
            if not approvals:
                async for item in stream:
                    if isinstance(item, LiveMessage) and item.message.get("type") == "approval":
                        break
                approvals = await manager.get_pending_approvals_snapshot(session_id)
            assert [request["approval_id"] for request in approvals] == ["appr-1"]
            await service.respond_approval(session_id, "appr-1", ApprovalResolution(decision="allow_session"))
            async for item in stream:
                if isinstance(item, LiveMessage) and item.message.get("type") == "ask_user_question":
                    break
            questions = await manager.get_pending_questions_snapshot(session_id)
            assert [question["question_id"] for question in questions] == ["q-1"]
            await service.answer_user_question(session_id, "q-1", {"Proceed?": "Yes"})
            assert await manager.get_pending_questions_snapshot(session_id) == []
        await _wait_idle(service, session_id)
        assert await service.session_manager.get_status(session_id) == "completed"

        runner = DriverDelegatedSessionRunner(
            drivers=service.session_manager.drivers,
            meta_store=service.meta_store,
            session_factory=factory,
        )
        orchestrator = DelegatedTaskOrchestrator(
            token_registry=token_registry,
            mcp_url_provider=lambda: loopback.url,
            runner=runner,
            wakeup_coordinator=service.wakeup_coordinator,
            event_log_store=service.event_log_store,
            session_factory=factory,
            on_subtimeline_entry=service.session_manager.broadcast_external_entry,
        )
        host.set_orchestrator(orchestrator)
        async with loopback.run():
            outcome = await orchestrator.delegate(
                DelegateTaskRequest(role="review", task="Review shot 1", mode="async", title="Visual review"),
                scope=ProjectScope(project_name="demo", data_root=data_root),
                caller=CallerContext(
                    user_id=DEFAULT_USER_ID,
                    source="session_mcp",
                    session_id=session_id,
                    tool_call_id="toolu_review_1",
                    role="main",
                ),
            )
            assert outcome.problem is None
            await orchestrator.drain()
            await service.wakeup_coordinator.drain()

        child_specs = [s for s in driver.opened_specs if s.role == "review"]
        assert len(child_specs) == 1
        async with factory() as db:
            child_calls = (
                (
                    await db.execute(
                        select(ApiCall).where(ApiCall.session_id == session_id, ApiCall.prompt == "Review shot 1")
                    )
                )
                .scalars()
                .all()
            )
        assert child_calls
        assert {c.billing_mode for c in child_calls} == {"metered"}
        assert child_specs[0].env_overrides.get("ARCREEL_API_TOKEN") == ""
        assert "inspect_images" in REVIEW_ROLE_TOOL_IDS
    finally:
        await service.shutdown()
        await engine.dispose()


@pytest.fixture
async def queued_run(tmp_path: Path, request):
    commands: asyncio.Queue[FakeTurnContext] = asyncio.Queue()

    async def manual_frames(ctx: FakeTurnContext) -> None:
        commands.put_nowait(ctx)

    driver = FakeEngineDriver(turn_handler=manual_frames)
    engine, factory, service, _queue, _data_root = await _make_env(tmp_path, driver)
    manager = service.session_manager
    try:
        sid = (await service.send_or_create("demo", "first"))["session_id"]
        handle = driver.handles[0]
        first = (await asyncio.wait_for(commands.get(), 3)).message_uuid
        handle.push_event({"type": "system", "subtype": "session_state_changed", "state": "running"})
        handle.push_event({"type": "command_lifecycle", "command_uuid": first, "state": "queued"})
        handle.push_event({"type": "command_lifecycle", "command_uuid": first, "state": "started"})
        if getattr(request, "param", None) == "wakeup":
            meta = await service.meta_store.get(sid)
            assert meta is not None
            await manager.send_wakeup_message(
                sid,
                "second",
                meta=meta,
                client_key="wakeup-2",
                user_entry=build_user_entry([{"type": "text", "text": "second"}]),
            )
        else:
            await service.send_or_create("demo", "second", session_id=sid)
        second = (await asyncio.wait_for(commands.get(), 3)).message_uuid
        handle.push_event({"type": "command_lifecycle", "command_uuid": second, "state": "queued"})
        handle.push_event({"type": "user", "uuid": first, "content": "first"})
        handle.push_event(
            {"type": "result", "subtype": "success", "model_usage": {"claude-sonnet-4-6": {"outputTokens": 3}}}
        )
        handle.push_event({"type": "command_lifecycle", "command_uuid": first, "state": "completed"})
        handle.push_event({"type": "command_lifecycle", "command_uuid": second, "state": "started"})
        handle.push_event({"type": "user", "uuid": second, "content": "second"})
        async with manager.stream_messages(sid) as stream, asyncio.timeout(3):
            async for item in stream:
                if isinstance(item, LiveMessage) and item.message.get("op") == "remove":
                    break
        yield sid, second, handle, factory, service
    finally:
        await service.shutdown()
        await engine.dispose()


@pytest.mark.parametrize("queued_run", ["user", "wakeup"], indirect=True)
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
