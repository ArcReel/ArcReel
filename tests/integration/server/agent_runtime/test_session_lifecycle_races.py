import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from sqlalchemy.util import await_only

from lib.config.repository import SystemSettingRepository
from lib.db.repositories.agent_repo import AgentRepository
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver, resolve_claude_cli_path
from server.agent_runtime.fake_driver import FakeEngineDriver, FakeTurnContext
from server.agent_runtime.models import LiveMessage
from server.agent_runtime.session_manager import SessionBusyError, SessionCapacityError
from tests.integration.server.agent_runtime.test_multi_engine_runtime import _make_env
from tests.integration.server.agent_runtime.test_session_delivery_consistency import wait_message
from tests.invariant_profiles import io_property_settings
from tests.unit.server.agent_runtime.cli_process_support import (
    CliProcess,
    database_event,
    oauth_cli_process,
    stub_cli_spawn,
)


@pytest.mark.parametrize("source", ["explicit", "explicit-name", "env", "path"])
def test_relative_cli_is_resolved_in_service_working_directory(tmp_path, monkeypatch, source):
    monkeypatch.chdir(tmp_path)
    name = "claude.exe" if os.name == "nt" else "claude"
    relative = f"bin/{name}"
    binary = tmp_path / relative
    binary.parent.mkdir()
    binary.touch(mode=0o755)
    monkeypatch.setenv("PATH", "bin")
    monkeypatch.setenv("ARCREEL_CLAUDE_CLI_PATH", relative if source == "env" else "")
    explicit = {"explicit": relative, "explicit-name": name}.get(source)
    assert resolve_claude_cli_path(explicit) == str(binary)


@pytest.mark.parametrize(
    ("probe_email", "init_email"),
    [
        (None, None),
        (None, "b@example.test"),
        (None, "a@example.test"),
        ("b@example.test", None),
        ("a@example.test", "b@example.test"),
        ("a@example.test", None),
    ],
)
async def test_subscription_recovery_continues_with_warning_on_account_change(
    tmp_path, monkeypatch, probe_email, init_email
):
    monkeypatch.setenv("HOME", str(tmp_path))
    probed = initialized = "a@example.test"
    processes: list[CliProcess] = []

    async def spawn(cli, *args, **kwargs):
        if "--input-format" in args:
            process = CliProcess((cli, *args), account_email=initialized)
            processes.append(process)
            return process
        if args == ("auth", "status", "--json") and probed is None:
            raise TimeoutError("auth status unavailable")
        return oauth_cli_process(args, email=probed or "")

    stub_cli_spawn(monkeypatch, spawn)
    driver = ClaudeCodeDriver(default_cli_path=sys.executable)
    engine, factory, service, _, _ = await _make_env(tmp_path, driver)
    try:
        account = (await driver.probe_auth()).account_ref
        assert account
        async with factory() as db:
            connection = await AgentRepository(db).create(
                display_name="Subscription",
                source_kind="oauth",
                billing_mode="subscription",
                engine_kind="claude_code",
                account_ref=account,
            )
            await db.commit()
        sid = (await service.send_or_create("demo", "first", agent_id_provided=True, agent_id=connection.id))[
            "session_id"
        ]
        await service.session_manager.close_session(sid)
        binding = (await service.meta_store.get(sid)).engine_thread_id
        assert binding
        probed, initialized = probe_email, init_email

        await service.update_session_config("demo", sid, model_provided=True, model="claude-sonnet-4-6")
        assert (await service.meta_store.get(sid)).model == "claude-sonnet-4-6"
        assert len(processes) == 1

        result = await service.send_or_create("demo", "continue", session_id=sid)
        assert result["session_id"] == sid
        assert f"--resume={binding}" in processes[-1].argv
        assert any(frame.get("type") == "user" for frame in processes[-1].written)
        if probe_email == "a@example.test" and init_email is None:
            assert service.session_manager.sessions[sid].handle.account_ref is None
            async with service.session_manager.stream_messages(sid) as stream, asyncio.timeout(3):
                processes[-1].emit(
                    type="rate_limit_event", rate_limit_info={"rateLimitType": "5h", "status": "allowed"}
                )
                processes[-1].emit(type="system", subtype="session_state_changed", state="running")
                processes[-1].emit(type="system", subtype="session_state_changed", state="idle")
                await wait_message(stream, "runtime_status", status="completed")
            (window,) = await driver.get_account_limits(account_ref=account)
            assert (window.account_ref, window.window_id) == (account, "5h")
    finally:
        await service.shutdown()
        await engine.dispose()


async def test_closing_old_handle_preserves_new_running_state(tmp_path):
    started, closing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def turn(ctx: FakeTurnContext):
        if ctx.content == "first":
            started.set()
            try:
                await asyncio.Future()
            finally:
                closing.set()
                await release.wait()

    driver = FakeEngineDriver(turn_handler=turn)
    engine, _, service, _, _ = await _make_env(tmp_path, driver)
    manager = service.session_manager
    try:
        async with asyncio.timeout(5):
            sid = (await service.send_or_create("demo", "first"))["session_id"]
            await started.wait()
            async with manager.stream_messages(sid) as stream:
                close = asyncio.create_task(manager.close_session(sid))
                try:
                    await closing.wait()
                    await service.send_or_create("demo", "second", session_id=sid)
                    entry = (await wait_message(stream, "log_entry"))["entry"]
                    assert entry["content"][0]["text"] == "second"
                    release.set()
                    await close
                    assert (await service.meta_store.get(sid)).status == "running"
                    driver.handles[-1].push_event(
                        {"type": "assistant", "content": [{"type": "text", "text": "still running"}]}
                    )
                    async for item in stream:
                        if isinstance(item, LiveMessage):
                            assert item.message.get("type") != "runtime_status" or item.message["status"] == "running"
                            if item.message.get("entry", {}).get("type") == "assistant":
                                break
                    else:
                        pytest.fail("new handle stream closed before its assistant entry")
                finally:
                    release.set()
                    await close
    finally:
        await service.shutdown()
        await engine.dispose()


@pytest.mark.parametrize("eviction", ["capacity", "idle"])
async def test_eviction_rechecks_session_after_inflight_send(tmp_path, eviction):
    async def hold_turn(ctx):
        if ctx.content == "first":
            ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "running"})
            ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "idle"})

    driver = FakeEngineDriver(turn_handler=hold_turn)
    engine, factory, service, _, _ = await _make_env(tmp_path, driver)
    manager = service.session_manager
    manager.max_sessions = 1
    manager.idle_timeout_seconds = 0
    entered, release, attempted = asyncio.Event(), asyncio.Event(), asyncio.Event()

    def hold_insert(conn, cursor, statement, parameters, context, executemany):
        if "INSERT INTO agent_session_event_log" in statement and not entered.is_set():
            entered.set()
            await_only(release.wait())

    async def evict():
        attempted.set()
        if eviction == "capacity":
            with pytest.raises(SessionCapacityError):
                await manager.send_new_session("demo", "another session")
        else:
            await manager.evict_idle_sessions()

    try:
        async with asyncio.timeout(5), manager.stream_messages("existing") as stream:
            await service.meta_store.create("demo", "existing")
            await service.send_or_create("demo", "first", session_id="existing")
            await wait_message(stream, "runtime_status", status="completed")
            with database_event(factory.kw["bind"].sync_engine, "before_cursor_execute", hold_insert):
                send = asyncio.create_task(service.send_or_create("demo", "second", session_id="existing"))
                try:
                    await entered.wait()
                    patrol = asyncio.create_task(evict())
                    await attempted.wait()
                finally:
                    release.set()
                await asyncio.gather(send, patrol)
            assert await manager.get_status("existing") == "running"
            assert manager.sessions["existing"].handle is driver.handles[0]
    finally:
        await service.shutdown()
        await engine.dispose()


async def test_legacy_saved_limits_are_ignored(tmp_path):
    started, release = asyncio.Event(), asyncio.Event()

    async def turn(ctx: FakeTurnContext):
        ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "running"})
        if ctx.content == "hold":
            started.set()
            await release.wait()
        ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "idle"})

    driver = FakeEngineDriver(turn_handler=turn)
    engine, factory, service, _, _ = await _make_env(tmp_path, driver)
    manager = service.session_manager
    try:
        async with factory() as db:
            repo = SystemSettingRepository(db)
            await repo.upsert("agent_max_concurrent_sessions", "1")
            await repo.upsert("agent_session_cleanup_delay_seconds", "10")
            await db.commit()

        async with asyncio.timeout(5):
            first = (await service.send_or_create("demo", "hold"))["session_id"]
            await started.wait()
            second = (await service.send_or_create("demo", "quick"))["session_id"]
            release.set()
            async with manager.stream_messages(first) as stream:
                if await manager.get_status(first) == "running":
                    await wait_message(stream, "runtime_status", status="completed")

            manager.sessions[first].last_activity = time.monotonic() - 60.0
            manager.sessions[second].last_activity = time.monotonic()
            await manager.evict_idle_sessions()
            assert first in manager.sessions
            assert second in manager.sessions
    finally:
        release.set()
        await service.shutdown()
        await engine.dispose()


async def test_malformed_overflow_context_usage_does_not_fail_completed_session(tmp_path):
    async def turn(ctx: FakeTurnContext):
        ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "running"})
        ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "idle"})

    class _OverflowContextDriver(FakeEngineDriver):
        async def open_session(self, spec):
            handle = await super().open_session(spec)

            async def _overflow_usage():
                return {"totalTokens": 10**400, "maxTokens": 200000, "percentage": 50.0}

            handle.get_context_usage = _overflow_usage
            return handle

    driver = _OverflowContextDriver(turn_handler=turn)
    engine, _factory, service, _, _ = await _make_env(tmp_path, driver)
    manager = service.session_manager
    try:
        async with asyncio.timeout(5), manager.stream_messages("overflow-usage") as stream:
            await service.meta_store.create("demo", "overflow-usage")
            await service.send_or_create("demo", "hello", session_id="overflow-usage")
            status_msg = await wait_message(stream, "runtime_status", status="completed")
            assert status_msg["status"] == "completed"
            assert await manager.get_status("overflow-usage") == "completed"
            assert "overflow-usage" in manager.sessions
    finally:
        await service.shutdown()
        await engine.dispose()


async def test_reconnect_config_switch_preserves_original_when_engine_starts_running_during_startup(tmp_path):
    first_done = asyncio.Event()
    candidate_opening = asyncio.Event()
    release_candidate = asyncio.Event()
    opened_handles: list[object] = []
    closed_handles: list[object] = []

    async def turn(ctx: FakeTurnContext):
        ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "running"})
        ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "idle"})
        first_done.set()

    class _SlowReconnectDriver(FakeEngineDriver):
        async def open_session(self, spec):
            if len(opened_handles) >= 1:
                candidate_opening.set()
                await release_candidate.wait()
            handle = await super().open_session(spec)
            orig_close = handle.close

            async def _tracked_close(*, interrupt_first: bool = False) -> None:
                closed_handles.append(handle)
                await orig_close(interrupt_first=interrupt_first)

            handle.close = _tracked_close
            opened_handles.append(handle)
            return handle

    driver = _SlowReconnectDriver(turn_handler=turn)
    engine, _factory, service, _, _ = await _make_env(tmp_path, driver)
    manager = service.session_manager
    try:
        async with asyncio.timeout(5), manager.stream_messages("reconnect-race") as stream:
            await service.meta_store.create("demo", "reconnect-race")
            await service.send_or_create("demo", "first", session_id="reconnect-race")
            await first_done.wait()
            await wait_message(stream, "runtime_status", status="completed")

            original_handle = driver.handles[0]
            autonomous_running = asyncio.Event()
            manager.set_activity_listener(lambda _project, activity: activity["resumed"] and autonomous_running.set())
            switch_task = asyncio.create_task(
                service.update_session_config(
                    "demo",
                    "reconnect-race",
                    reasoning_effort_provided=True,
                    reasoning_effort="high",
                )
            )
            await candidate_opening.wait()
            # Simulate the original engine starting a turn while the candidate driver is opening.
            original_handle.push_event({"type": "system", "subtype": "session_state_changed", "state": "running"})
            await autonomous_running.wait()
            release_candidate.set()

            with pytest.raises(SessionBusyError):
                await switch_task

            assert manager.sessions["reconnect-race"].handle is original_handle
            assert await manager.get_status("reconnect-race") == "running"
            assert len(driver.handles) == 2
            assert driver.handles[1] in closed_handles
            assert original_handle not in closed_handles
    finally:
        release_candidate.set()
        await service.shutdown()
        await engine.dispose()


@pytest.mark.invariant
@io_property_settings()
@given(
    completed_before_commit=st.booleans(),
    extra_turns=st.integers(min_value=1, max_value=2),
)
def test_reconnect_epoch_gate_invariant_blocks_stale_commit(
    completed_before_commit: bool,
    extra_turns: int,
) -> None:
    """并发重连期间只要原会话推进过 running epoch，即使提交前已回到 idle 也必须拒绝替换。"""

    async def _run() -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp_dir = Path(raw_tmp)
            first_done = asyncio.Event()
            candidate_opening = asyncio.Event()
            release_candidate = asyncio.Event()
            opened_handles: list[object] = []
            closed_handles: list[object] = []

            async def turn(ctx: FakeTurnContext):
                ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "running"})
                ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "idle"})
                first_done.set()

            class _SlowReconnectDriver(FakeEngineDriver):
                async def open_session(self, spec):
                    if len(opened_handles) >= 1:
                        candidate_opening.set()
                        await release_candidate.wait()
                    handle = await super().open_session(spec)
                    orig_close = handle.close

                    async def _tracked_close(*, interrupt_first: bool = False) -> None:
                        closed_handles.append(handle)
                        await orig_close(interrupt_first=interrupt_first)

                    handle.close = _tracked_close
                    opened_handles.append(handle)
                    return handle

            driver = _SlowReconnectDriver(turn_handler=turn)
            engine, _factory, service, _, _ = await _make_env(tmp_dir, driver)
            manager = service.session_manager
            switch_task: asyncio.Task[object] | None = None
            try:
                async with asyncio.timeout(5), manager.stream_messages("epoch-inv") as stream:
                    await service.meta_store.create("demo", "epoch-inv")
                    await service.send_or_create("demo", "first", session_id="epoch-inv")
                    await first_done.wait()
                    await wait_message(stream, "runtime_status", status="completed")

                    original_handle = driver.handles[0]
                    initial_meta = await service.meta_store.get("epoch-inv")
                    assert initial_meta is not None
                    turn_started = asyncio.Event()
                    manager.set_activity_listener(lambda _project, activity: activity["resumed"] and turn_started.set())

                    switch_task = asyncio.create_task(
                        service.update_session_config(
                            "demo",
                            "epoch-inv",
                            reasoning_effort_provided=True,
                            reasoning_effort="high",
                        )
                    )
                    await candidate_opening.wait()
                    for idx in range(extra_turns):
                        turn_started.clear()
                        original_handle.push_event(
                            {"type": "system", "subtype": "session_state_changed", "state": "running"}
                        )
                        await turn_started.wait()
                        if completed_before_commit or idx < extra_turns - 1:
                            original_handle.push_event(
                                {"type": "system", "subtype": "session_state_changed", "state": "idle"}
                            )
                            await wait_message(stream, "runtime_status", status="completed")
                    if completed_before_commit:
                        assert manager.sessions["epoch-inv"].can_evict()
                    release_candidate.set()

                    with pytest.raises(SessionBusyError):
                        await switch_task
                    switch_task = None

                    assert manager.sessions["epoch-inv"].handle is original_handle
                    assert len(driver.handles) == 2
                    assert driver.handles[1] in closed_handles
                    assert original_handle not in closed_handles
                    after_meta = await service.meta_store.get("epoch-inv")
                    assert after_meta is not None
                    assert after_meta.reasoning_effort == initial_meta.reasoning_effort
            finally:
                release_candidate.set()
                if switch_task is not None:
                    if not switch_task.done():
                        switch_task.cancel()
                    await asyncio.gather(switch_task, return_exceptions=True)
                await service.shutdown()
                await engine.dispose()

    asyncio.run(_run())


@pytest.mark.invariant
@io_property_settings()
@given(
    scenario=st.sampled_from(["busy_before_lock", "apply_fails_rollback_ok", "commit_fails_closes_resident"]),
)
def test_hot_switch_failure_keeps_handle_and_db_consistent(scenario: str) -> None:
    """热切换加锁前忙碌不触碰句柄；应用期失败回滚旧配置；提交期失败直接关闭驻留句柄防配置漂移。"""

    async def _run() -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp_dir = Path(raw_tmp)
            first_done = asyncio.Event()
            pre_lock_entered = asyncio.Event()
            release_pre_lock = asyncio.Event()

            async def turn(ctx: FakeTurnContext):
                ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "running"})
                ctx.emit({"type": "system", "subtype": "session_state_changed", "state": "idle"})
                first_done.set()

            driver = FakeEngineDriver(turn_handler=turn)
            engine, factory, service, _, _ = await _make_env(tmp_dir, driver)
            manager = service.session_manager
            switch_task: asyncio.Task[object] | None = None
            try:
                async with factory() as db:
                    conn = await AgentRepository(db).create(
                        display_name="Primary OAuth",
                        source_kind="oauth",
                        billing_mode="subscription",
                        engine_kind="claude_code",
                        model="claude-sonnet-4-6",
                    )
                    await AgentRepository(db).set_default(conn.id)
                    await db.commit()
                    conn_id = conn.id

                async with asyncio.timeout(5), manager.stream_messages("hot-race") as stream:
                    await service.meta_store.create("demo", "hot-race", agent_id=conn_id, model="claude-sonnet-4-6")
                    await service.send_or_create(
                        "demo", "first", session_id="hot-race", agent_id_provided=True, agent_id=conn_id
                    )
                    await first_done.wait()
                    await wait_message(stream, "runtime_status", status="completed")

                    handle = driver.handles[0]
                    orig_set_model = handle.set_model
                    set_model_calls: list[str | None] = []

                    async def _tracked_set_model(model: str | None) -> None:
                        set_model_calls.append(model)
                        await orig_set_model(model)

                    handle.set_model = _tracked_set_model

                    if scenario == "busy_before_lock":
                        orig_load = manager._lifecycle.load_runtime_source_and_settings

                        async def _slow_load(*args, **kwargs):
                            result = await orig_load(*args, **kwargs)
                            pre_lock_entered.set()
                            await release_pre_lock.wait()
                            return result

                        manager._lifecycle.load_runtime_source_and_settings = _slow_load
                        turn_started = asyncio.Event()
                        manager.set_activity_listener(
                            lambda _project, activity: activity["resumed"] and turn_started.set()
                        )

                        switch_task = asyncio.create_task(
                            service.update_session_config(
                                "demo",
                                "hot-race",
                                model_provided=True,
                                model="claude-opus-4-6",
                            )
                        )
                        await pre_lock_entered.wait()
                        handle.push_event({"type": "system", "subtype": "session_state_changed", "state": "running"})
                        await turn_started.wait()
                        release_pre_lock.set()

                        with pytest.raises(SessionBusyError):
                            await switch_task
                        switch_task = None

                        assert set_model_calls == []
                        assert handle.active_model == "claude-sonnet-4-6"
                        assert manager.sessions["hot-race"].handle is handle
                        assert manager.sessions["hot-race"].model == "claude-sonnet-4-6"
                    elif scenario == "apply_fails_rollback_ok":
                        from server.agent_runtime.session_manager import SessionConfigSwitchError

                        orig_set_perm = handle.set_permission_mode

                        async def _fail_permission(mode) -> None:
                            if mode == "auto-accept-edits":
                                raise RuntimeError("permission switch rejected")
                            await orig_set_perm(mode)

                        handle.set_permission_mode = _fail_permission
                        with pytest.raises(SessionConfigSwitchError):
                            await service.update_session_config(
                                "demo",
                                "hot-race",
                                model_provided=True,
                                model="claude-opus-4-6",
                                permission_mode_provided=True,
                                permission_mode="auto-accept-edits",
                            )
                        assert set_model_calls == ["claude-opus-4-6", "claude-sonnet-4-6"]
                        assert manager.sessions["hot-race"].handle is handle
                        assert handle.active_model == "claude-sonnet-4-6"
                        assert manager.sessions["hot-race"].model == "claude-sonnet-4-6"
                    else:
                        from sqlalchemy.orm import sessionmaker

                        transactions = sessionmaker()
                        factory.configure(sync_session_class=transactions)

                        def _fail_commit(_session):
                            raise RuntimeError("hot config commit failed")

                        with (
                            database_event(transactions, "before_commit", _fail_commit),
                            pytest.raises(RuntimeError, match="hot config commit failed"),
                        ):
                            await service.update_session_config(
                                "demo",
                                "hot-race",
                                model_provided=True,
                                model="claude-opus-4-6",
                            )

                        assert set_model_calls == ["claude-opus-4-6"]
                        assert "hot-race" not in manager.sessions

                    after_meta = await service.meta_store.get("hot-race")
                    assert after_meta is not None
                    assert after_meta.model == "claude-sonnet-4-6"
            finally:
                release_pre_lock.set()
                if switch_task is not None:
                    if not switch_task.done():
                        switch_task.cancel()
                    await asyncio.gather(switch_task, return_exceptions=True)
                await service.shutdown()
                await engine.dispose()

    asyncio.run(_run())


async def test_resolve_live_account_ref_falls_back_on_probe_overflow_error(tmp_path) -> None:
    """probe_auth 遇到浮点溢出等异常时应回落返回 None，不中断后续 initialize 身份校验路径。"""

    class _OverflowProbeDriver(FakeEngineDriver):
        async def probe_auth(self, *, cli_path=None, state_dir=None):
            raise OverflowError("int too large to convert to float")

    driver = _OverflowProbeDriver()
    engine, factory, service, _, _ = await _make_env(tmp_path, driver)
    try:
        async with factory() as db:
            conn = await AgentRepository(db).create(
                display_name="Codex OAuth",
                source_kind="oauth",
                billing_mode="subscription",
                engine_kind="claude_code",
                account_ref="acct-1",
            )
            await db.commit()
        ref = await service.session_manager._lifecycle.resolve_live_account_ref(driver, conn, None)
        assert ref is None
    finally:
        await service.shutdown()
        await engine.dispose()


@pytest.mark.parametrize(("resumable", "seconds"), [(True, 120), (False, 1800)])
async def test_viewers_share_resident_and_last_disconnect_starts_grace(tmp_path, resumable, seconds):
    driver = FakeEngineDriver()
    driver.capabilities = driver.capabilities.model_copy(update={"supports_cold_resume": resumable})
    engine, _, service, _, _ = await _make_env(tmp_path, driver)
    manager = service.session_manager
    try:
        async with asyncio.timeout(5), manager.stream_messages("viewed") as stream:
            await service.meta_store.create("demo", "viewed")
            await service.send_or_create("demo", "hello", session_id="viewed")
            await wait_message(stream, "runtime_status", status="completed")
            managed = manager.sessions["viewed"]
            async with manager.stream_messages("viewed"):
                assert managed.channel.subscriber_count == 2
                managed.last_activity -= 3600
            assert managed.channel.subscriber_count == 1
            await manager.evict_idle_sessions()
            assert manager.sessions["viewed"] is managed
        assert managed.channel.subscriber_count == 0
        managed.last_activity -= seconds - 1
        await manager.evict_idle_sessions()
        assert manager.sessions["viewed"] is managed
        managed.last_activity -= 2
        await manager.evict_idle_sessions()
        assert "viewed" not in manager.sessions
    finally:
        await service.shutdown()
        await engine.dispose()


@pytest.mark.parametrize("pause_at", ["start", "binding"])
async def test_viewer_reconnect_during_startup_keeps_live_channel(tmp_path, monkeypatch, pause_at):
    driver = FakeEngineDriver()
    engine, _, service, _, _ = await _make_env(tmp_path, driver)
    manager = service.session_manager
    paused, resume = asyncio.Event(), asyncio.Event()

    async def pause(_handle):
        paused.set()
        await resume.wait()

    if pause_at == "start":
        driver.before_start = pause
    else:
        update_binding = service.meta_store.update_engine_binding

        async def delayed_binding(session_id, **kwargs):
            await pause(session_id)
            return await update_binding(session_id, **kwargs)

        monkeypatch.setattr(service.meta_store, "update_engine_binding", delayed_binding)

    sid = "reconnect"
    try:
        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            await service.meta_store.create("demo", sid)
            async with manager.stream_messages(sid):
                send = tasks.create_task(service.send_or_create("demo", "hello", session_id=sid))
                await paused.wait()
            async with manager.stream_messages(sid) as stream:
                resume.set()
                await send
                managed = manager.sessions[sid]
                assert managed.channel.subscriber_count == 1
                assert sid not in manager._pending_channels
                await wait_message(stream, "runtime_status", status="completed")
                managed.last_activity -= 3600
                await manager.evict_idle_sessions()
                assert manager.sessions[sid] is managed
            assert managed.channel.subscriber_count == 0
    finally:
        await service.shutdown()
        await engine.dispose()


async def test_viewer_safety_ceiling_and_starting_state(tmp_path):
    driver = FakeEngineDriver()
    engine, _, service, _, _ = await _make_env(tmp_path, driver)
    manager = service.session_manager

    async def observe_start(_handle):
        assert manager.session_state("seen", "idle").process_status == "starting"

    driver.before_start = observe_start
    try:
        async with asyncio.timeout(5), manager.stream_messages("seen") as stream:
            await service.meta_store.create("demo", "seen")
            await service.send_or_create("demo", "hello", session_id="seen")
            await wait_message(stream, "runtime_status", status="completed")
            managed = manager.sessions["seen"]
            managed.last_activity -= 12 * 3600 + 1
            await manager.evict_idle_sessions()
            assert "seen" not in manager.sessions
        assert "seen" not in manager._pending_channels
    finally:
        await service.shutdown()
        await engine.dispose()


@pytest.mark.parametrize("outcome", ["completed", "error", "interrupted"])
async def test_next_turn_keeps_previous_outcome(tmp_path, outcome):
    driver = FakeEngineDriver()
    engine, _, service, _, _ = await _make_env(tmp_path, driver)
    manager = service.session_manager
    try:
        async with asyncio.timeout(5), manager.stream_messages("turns") as stream:
            await service.meta_store.create("demo", "turns")
            await service.send_or_create("demo", "hello", session_id="turns")
            await wait_message(stream, "runtime_status", status="completed")
            managed = manager.sessions["turns"]
            managed.settle(outcome)
            assert managed.state().activity == "idle"
            managed.enter_running()
            state = managed.state()
            assert (state.activity, state.last_outcome, state.process_status) == ("running", outcome, "resident")
            managed.settle("completed")
            assert managed.state().last_outcome == "completed"
    finally:
        await service.shutdown()
        await engine.dispose()
