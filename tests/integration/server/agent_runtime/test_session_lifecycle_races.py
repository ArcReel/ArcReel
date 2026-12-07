from __future__ import annotations

import asyncio
import os
import sys

import pytest
from sqlalchemy.util import await_only

from lib.db.repositories.agent_connection_repo import AgentConnectionRepository
from server.agent_runtime.driver import EngineAccountMismatchError
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver, resolve_claude_cli_path
from server.agent_runtime.fake_driver import FakeEngineDriver, FakeTurnContext
from server.agent_runtime.models import LiveMessage
from server.agent_runtime.session_manager import SessionCapacityError
from tests.integration.server.agent_runtime.test_multi_engine_runtime import _make_env
from tests.integration.server.agent_runtime.test_session_delivery_consistency import wait_message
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
    ("probe_email", "init_email", "can_resume"),
    [
        (None, None, False),
        (None, "b@example.test", False),
        (None, "a@example.test", True),
        ("b@example.test", None, False),
        ("a@example.test", "b@example.test", False),
        ("a@example.test", None, True),
    ],
)
async def test_subscription_recovery_requires_live_identity(tmp_path, monkeypatch, probe_email, init_email, can_resume):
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
            connection = await AgentConnectionRepository(db).create(
                display_name="Subscription",
                auth_mode="subscription",
                billing_mode="subscription",
                engine_kind="claude_code",
                account_ref=account,
            )
            await db.commit()
        sid = (await service.send_or_create("demo", "first", connection_id_provided=True, connection_id=connection.id))[
            "session_id"
        ]
        await service.session_manager.close_session(sid)
        binding = (await service.meta_store.get(sid)).engine_thread_id
        assert binding
        probed, initialized = probe_email, init_email
        if can_resume:
            result = await service.send_or_create("demo", "continue", session_id=sid)
            assert result["session_id"] == sid
            assert f"--resume={binding}" in processes[-1].argv
            assert any(frame.get("type") == "user" for frame in processes[-1].written)
        else:
            with pytest.raises(EngineAccountMismatchError) as error:
                await service.send_or_create("demo", "continue", session_id=sid)
            assert (error.value.actual_account_ref is None) == (probe_email is None and init_email is None)
            assert all(frame.get("type") != "user" for proc in processes[1:] for frame in proc.written)
            if probe_email != "a@example.test":
                assert all(f"--resume={binding}" not in proc.argv for proc in processes[1:])
            assert (await service.meta_store.get(sid)).account_ref == account
            if probe_email is None and init_email is None:
                with pytest.raises(EngineAccountMismatchError):
                    await service.send_or_create(
                        "demo", "new conversation", connection_id_provided=True, connection_id=connection.id
                    )
                assert all(frame.get("type") != "user" for frame in processes[-1].written)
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
