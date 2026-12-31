import asyncio
from contextlib import aclosing

import pytest

from lib.agent.session_config import AgentSessionConfig, save_agent_session_defaults
from lib.db.base import DEFAULT_USER_ID
from lib.db.repositories.agent_repo import AgentRepository
from lib.db.repositories.project_records import retire_project_records
from server.agent_runtime.driver import ApprovalRequest, ApprovalResolution, DriverRegistry
from server.agent_runtime.event_log import EventLogStore
from server.agent_runtime.fake_driver import FakeEngineDriver, FakeTurnContext
from server.agent_runtime.service import AssistantService
from server.agent_runtime.session_store import SessionMetaStore
from tests.unit.server.agent_runtime.cli_process_support import database_event


@pytest.fixture
async def runtime(tmp_path, file_db_factory):
    await asyncio.to_thread((tmp_path / "projects" / "demo").mkdir, parents=True)
    driver = FakeEngineDriver()
    service = AssistantService(
        project_root=tmp_path,
        data_root=tmp_path,
        drivers=DriverRegistry({"claude_code": driver}),
        meta_store=SessionMetaStore(session_factory=file_db_factory),
        event_log_store=EventLogStore(session_factory=file_db_factory),
    )
    try:
        yield service, driver
    finally:
        await service.shutdown()


async def test_explicit_references_reach_agent_but_not_session_title(runtime):
    from lib.project.focus import AssetTarget, ShotTarget

    service, driver = runtime
    result = await service.send_or_create(
        "demo",
        "Make it rain",
        references=[ShotTarget(episode_id=2, shot_id="B02"), AssetTarget(asset_type="prop", asset_id="Umbrella")],
    )
    assert (await service.meta_store.get(result["session_id"])).title == "Make it rain"
    expected = "Make it rain\n@episode/2/shot/B02\n@prop/Umbrella"
    assert result["entry"]["content"][0]["text"] == expected
    assert driver.handles[-1].sent_messages[-1]["content"] == expected


async def test_compact_ignores_draft_references(runtime):
    from lib.project.focus import EpisodeTarget

    service, _ = runtime
    result = await service.send_or_create("demo", "/compact keep notes", references=[EpisodeTarget(episode_id=2)])
    assert result["entry"]["content"][0]["text"] == "/compact keep notes"


async def test_new_session_uses_global_permission_when_omitted(runtime, file_db_factory):
    service, driver = runtime
    async with file_db_factory() as db:
        await save_agent_session_defaults(db, AgentSessionConfig(permission_mode="approval-required"))
        await db.commit()
    result = await service.send_or_create("demo", "Start")
    assert driver.opened_specs[-1].permission_mode == "approval-required"
    assert (await service.meta_store.get(result["session_id"])).permission_mode == "approval-required"


@pytest.mark.parametrize(("model", "effort"), [(None, None), ("custom:typed", "high")])
async def test_first_send_retains_session_permission_when_inheriting_new_connection(
    runtime, file_db_factory, model, effort
):
    service, driver = runtime
    meta = await service.meta_store.create("demo", "existing", permission_mode="approval-required")
    async with file_db_factory() as db:
        repo = AgentRepository(db)
        conn = await repo.create(display_name="New connection", source_kind="oauth", engine_kind="claude_code")
        await save_agent_session_defaults(
            db,
            AgentSessionConfig(
                agent_id=conn.id,
                engine_kind=conn.engine_kind,
                model=model,
                reasoning_effort=effort,
                permission_mode="full-access",
            ),
        )
        await db.commit()

    result = await service.send_or_create("demo", "Continue", session_id=meta.id)
    assert result["status"] == "accepted"
    assert driver.opened_specs[-1].permission_mode == "approval-required"
    persisted = await service.meta_store.get(meta.id)
    assert persisted.agent_id == conn.id
    assert persisted.model == driver.opened_specs[-1].model == model
    assert persisted.reasoning_effort == (effort or "medium")
    assert persisted.permission_mode == "approval-required"


async def test_completed_config_switch_survives_snapshot_read_failure(runtime, file_db_factory):
    service, _driver = runtime
    meta = await service.meta_store.create("demo", "existing", model="old")
    committed = False
    failed = False

    def on_commit(conn):
        nonlocal committed
        committed = True

    def fail_snapshot(conn, cursor, statement, parameters, context, executemany):
        nonlocal failed
        if committed and statement.startswith("SELECT") and "FROM agent_sessions " in statement:
            failed = True
            raise OSError("snapshot unavailable")

    engine = file_db_factory.kw["bind"].sync_engine
    with (
        database_event(engine, "commit", on_commit),
        database_event(engine, "before_cursor_execute", fail_snapshot),
    ):
        result = await service.update_session_config("demo", meta.id, model="new", model_provided=True)
    assert failed
    assert result["session"]["model"] == "new"
    assert result["config_revision"] == 1
    assert (await service.meta_store.get(meta.id)).model == "new"


async def test_reconnect_resolves_approval_answered_during_snapshot_replay(runtime):
    service, driver = runtime

    start_approvals = asyncio.Event()

    async def ask(ctx: FakeTurnContext):
        await start_approvals.wait()
        await asyncio.gather(
            *(
                ctx.request_approval(
                    ApprovalRequest(
                        approval_id=key, session_id=ctx.spec.session_id, category="file_read", tool_name="Read"
                    )
                )
                for key in ("a", "b")
            )
        )

    driver.turn_handler = ask
    meta = await service.meta_store.create("demo", "approvals", model="model")
    await service.send_or_create("demo", "Read", session_id=meta.id)
    async with asyncio.timeout(5):
        async with aclosing(service.stream_entry_events(meta.id)) as original:
            registered = set()
            async for event in original:
                if event.event == "status":
                    start_approvals.set()
                if event.event == "approval":
                    registered.add(event.data["approval"]["approval_id"])
                    if registered == {"a", "b"}:
                        break
        async with aclosing(service.stream_entry_events(meta.id)) as stream:
            async for event in stream:
                if event.event == "approval":
                    first = event.data["approval"]["approval_id"]
                    break
            else:
                pytest.fail("reconnect stream closed before the first pending approval")
            other = "b" if first == "a" else "a"
            await service.respond_approval(meta.id, other, ApprovalResolution(decision="deny"))
            async for event in stream:
                if event.event == "approval_resolved" and event.data.get("approval_id") == other:
                    break
            else:
                pytest.fail("reconnect stream closed before resolving the answered approval")


async def test_closed_panel_reads_status_and_pending_approval_from_project_activity(runtime):
    """侧栏不订阅会话流：列表与项目活动事件要分出运行中、等你确认和结束。"""
    service, driver = runtime
    activity: list[tuple[str, dict]] = []
    waiting, completed = asyncio.Event(), asyncio.Event()

    def listen(project: str, payload: dict) -> None:
        activity.append((project, payload))
        if payload["attention"] == "approval":
            waiting.set()
        if payload["status"] == "completed":
            completed.set()

    service.session_manager.set_activity_listener(listen)
    approved = asyncio.Event()

    async def ask(ctx: FakeTurnContext):
        ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "running"})
        await ctx.request_approval(
            ApprovalRequest(approval_id="gen", session_id=ctx.spec.session_id, category="generate", tool_name="x")
        )
        approved.set()
        ctx.emit({"type": "result", "subtype": "success", "is_error": False, "result": "ok"})
        ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "idle"})

    driver.turn_handler = ask
    meta = await service.meta_store.create("demo", "approvals", model="model")
    await service.send_or_create("demo", "Generate", session_id=meta.id)
    async with asyncio.timeout(5):
        await waiting.wait()
    [listed] = await service.list_sessions("demo")
    assert (listed.status, listed.attention) == ("running", "approval")
    assert (listed.activity, listed.last_outcome, listed.process_status) == ("waiting", None, "resident")

    await service.respond_approval(meta.id, "gen", ApprovalResolution(decision="allow_once"))
    async with asyncio.timeout(5):
        await approved.wait()
        await completed.wait()
    [listed] = await service.list_sessions("demo")
    assert (listed.status, listed.attention) == ("completed", None)
    assert (listed.activity, listed.last_outcome, listed.process_status) == ("idle", "completed", "resident")
    await service.session_manager.close_session(meta.id)
    [listed] = await service.list_sessions("demo")
    assert (listed.activity, listed.last_outcome, listed.process_status) == ("idle", "completed", "detached")
    assert {project for project, _ in activity} == {"demo"}
    assert [(p["status"], p["attention"]) for _, p in activity if p["process_status"] == "resident"][-2:] == [
        ("running", None),
        ("completed", None),
    ]


async def test_lobby_capsule_lists_live_running_or_waiting_sessions_across_projects(runtime, tmp_path, file_db_factory):
    """大厅胶囊：同名会话按所属项目各自列出；落库残留的 running、已结束和项目已删除的会话不算活跃。"""
    service, driver = runtime
    for name in ("demo", "other"):
        await asyncio.to_thread((tmp_path / "projects" / name).mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(
            (tmp_path / "projects" / name / "project.json").write_text, '{"episodes":[{"episode":2}]}'
        )
    release = asyncio.Event()

    async def turn(ctx: FakeTurnContext):
        ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "running"})
        if ctx.content == "ask":
            await ctx.request_approval(
                ApprovalRequest(approval_id="gen", session_id=ctx.spec.session_id, category="generate", tool_name="x")
            )
        elif ctx.content == "hold":
            await release.wait()
        ctx.emit({"type": "result", "subtype": "success", "is_error": False, "result": "ok"})
        ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "idle"})

    driver.turn_handler = turn
    waiting = await service.meta_store.create("demo", "waiting", title="同名会话", model="model")
    running = await service.meta_store.create("other", "running", title="同名会话", model="model")
    finished = await service.meta_store.create("demo", "finished", title="已结束", model="model")
    dormant = await service.meta_store.create("demo", "dormant", title="重启前残留", model="model")
    await service.meta_store.update_status(dormant.id, "running")
    approval, completed = asyncio.Event(), asyncio.Event()

    def on_activity(_project: str, payload: dict) -> None:
        if payload["session_id"] == waiting.id and payload["attention"] == "approval":
            approval.set()
        if payload["session_id"] == finished.id and payload["status"] == "completed":
            completed.set()

    service.session_manager.set_activity_listener(on_activity)
    for meta, content in ((waiting, "ask"), (running, "hold"), (finished, "done")):
        await service.send_or_create(meta.project_name, content, session_id=meta.id, episode_id=2)

    expected = {
        ("demo", waiting.id, "同名会话", "running", "approval"),
        ("other", running.id, "同名会话", "running", None),
    }

    async def active() -> set[tuple[str, str, str, str, str | None]]:
        return {
            (s.project_name, s.id, s.title, s.status, s.attention)
            for s in await service.list_active_sessions(DEFAULT_USER_ID)
        }

    async with asyncio.timeout(5):
        await asyncio.gather(approval.wait(), completed.wait())
    assert await active() == expected
    # 驻留进程上次出错或已完成，都不计入活跃会话。
    resident = service.session_manager.sessions[finished.id]
    resident.status = "error"
    assert await active() == expected
    assert (await service.get_session(finished.id)).last_outcome == "error"
    resident.status = "completed"
    assert await active() == expected

    await service.send_or_create("demo", "later", session_id=waiting.id, episode_id=3)
    assert {s.episode_id for s in await service.list_active_sessions(DEFAULT_USER_ID)} == {2}
    assert await service.list_active_sessions("another-user") == []
    await asyncio.to_thread((tmp_path / "projects" / "other" / "project.json").unlink)
    assert await active() == {("demo", waiting.id, "同名会话", "running", "approval")}
    async with file_db_factory() as db:
        await retire_project_records(db, "other")
        await db.commit()
    # 同名项目重新出现后，旧会话仍属于已删除项目。
    await asyncio.to_thread((tmp_path / "projects" / "other" / "project.json").write_text, "{}")
    assert await active() == {("demo", waiting.id, "同名会话", "running", "approval")}
    release.set()
