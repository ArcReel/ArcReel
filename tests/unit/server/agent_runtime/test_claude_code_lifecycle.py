import asyncio
import sys
import threading
from pathlib import Path

import pytest

from lib.db.models.agent import Agent
from server.agent_runtime.driver import EngineSessionSpec
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver, ClaudeCodeSessionHandle
from tests.unit.server.agent_runtime.cli_process_support import (
    CliProcess,
    oauth_cli_process,
    set_effective_uid,
    stub_cli_spawn,
)


class WaitingProcess:
    def __init__(self):
        self.entered = asyncio.Event()
        self.exited = asyncio.Event()
        self.reaped = asyncio.Event()
        self.returncode = None
        self.stdin = None
        self.stdout = asyncio.StreamReader()

    async def communicate(self):
        self.entered.set()
        await self.exited.wait()
        return b"", b""

    def terminate(self):
        self.returncode = -15
        self.exited.set()

    async def wait(self):
        await self.exited.wait()
        self.reaped.set()
        return self.returncode


async def test_auth_probe_cancellation_reaps_process(monkeypatch):
    proc = WaitingProcess()

    async def spawn(*args, **kwargs):
        return proc

    stub_cli_spawn(monkeypatch, spawn)
    task = asyncio.create_task(ClaudeCodeDriver(default_cli_path=sys.executable).probe_auth())
    async with asyncio.timeout(3):
        await proc.entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert proc.reaped.is_set()


async def test_expired_login_reaped_and_removed_without_polling(monkeypatch):
    proc = WaitingProcess()
    proc.stdout.feed_data(b"https://example.test/authorize\n")

    async def spawn(*args, **kwargs):
        return proc

    stub_cli_spawn(monkeypatch, spawn)
    driver = ClaudeCodeDriver(default_cli_path=sys.executable, oauth_timeout=0, oauth_retention=0)
    login = await driver.start_oauth_login()
    async with asyncio.timeout(3):
        await proc.reaped.wait()
        await asyncio.sleep(0)
    with pytest.raises(KeyError):
        await driver.poll_oauth_login(login.login_id)


async def test_account_limit_cache_is_scoped_to_requested_identity(monkeypatch, tmp_path):
    driver = ClaudeCodeDriver(default_cli_path=sys.executable)
    email = "b@example.test"
    proc = CliProcess((), account_email=email)

    async def fake_cli(_cli, *args, **kwargs):
        if "--input-format" in args:
            return proc
        return oauth_cli_process(args, email=email)

    stub_cli_spawn(monkeypatch, fake_cli)
    account = (await driver.probe_auth()).account_ref
    assert account
    handle = await driver.open_session(
        EngineSessionSpec(
            session_id="s",
            project_name="p",
            data_root=tmp_path,
            project_cwd=tmp_path,
            user_id="u",
            connection=Agent(source_kind="oauth", account_ref=account),
        )
    )
    try:
        await handle.start()
        proc.emit(type="rate_limit_event", rate_limit_info={"rateLimitType": "5h", "status": "allowed"})
        proc.emit(type="system", subtype="session_state_changed", state="idle")
        async with asyncio.timeout(3):
            await anext(handle.events())
        assert await driver.get_account_limits(account_ref="A") == []
        (window,) = await driver.get_account_limits()
        assert (window.account_ref, window.window_id) == (account, "5h")
    finally:
        await handle.close()


@pytest.mark.parametrize("verified", [True, False])
async def test_limits_use_verified_account_when_initialize_omits_identity(monkeypatch, tmp_path, verified):
    driver = ClaudeCodeDriver(default_cli_path=sys.executable)
    proc = CliProcess((), account_email=None)

    async def fake_cli(_cli, *args, **kwargs):
        return proc

    stub_cli_spawn(monkeypatch, fake_cli)
    handle = await driver.open_session(
        EngineSessionSpec(
            session_id="s",
            project_name="p",
            data_root=tmp_path,
            project_cwd=tmp_path,
            user_id="u",
            connection=Agent(source_kind="oauth", account_ref="acct-a"),
            verified_account_ref="acct-a" if verified else None,
        )
    )
    try:
        await handle.start()
        assert handle.account_ref is None
        proc.emit(type="rate_limit_event", rate_limit_info={"rateLimitType": "5h", "status": "allowed"})
        proc.emit(type="system", subtype="session_state_changed", state="idle")
        async with asyncio.timeout(3):
            await anext(handle.events())
        windows = await driver.get_account_limits(account_ref="acct-a")
        assert [(w.account_ref, w.window_id) for w in windows] == ([("acct-a", "5h")] if verified else [])
    finally:
        await handle.close()


async def test_cancelled_mcp_creation_waits_for_writer_and_removes_artifact(tmp_path: Path, monkeypatch):
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    spec = EngineSessionSpec(
        session_id="s",
        project_name="p",
        data_root=tmp_path,
        project_cwd=tmp_path,
        user_id="u",
        mcp_url="http://localhost/mcp",
        mcp_bearer_token="fixture",
    )
    handle = ClaudeCodeSessionHandle(spec=spec, cli_path=sys.executable, limits_cache={})
    writer_finished = asyncio.Event()
    write_text = Path.write_text

    def write(path, *args, **kwargs):
        try:
            return write_text(path, *args, **kwargs)
        finally:
            loop.call_soon_threadsafe(writer_finished.set)

    monkeypatch.setattr(Path, "write_text", write)
    import tempfile

    def create(*args, **kwargs):
        loop.call_soon_threadsafe(entered.set)
        release.wait()
        path = tmp_path / "config"
        path.mkdir()
        return str(path)

    monkeypatch.setattr(tempfile, "mkdtemp", create)
    task = asyncio.create_task(handle.start())
    try:
        async with asyncio.timeout(4):
            await entered.wait()
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            await writer_finished.wait()
    finally:
        release.set()
    assert not (tmp_path / "config").exists()


async def test_both_timed_out_auth_commands_are_reaped(monkeypatch):
    processes = []

    class TimedOut(WaitingProcess):
        async def communicate(self):
            raise TimeoutError

    async def spawn(*args, **kwargs):
        proc = TimedOut()
        processes.append(proc)
        return proc

    stub_cli_spawn(monkeypatch, spawn)
    probe = await ClaudeCodeDriver(default_cli_path=sys.executable).probe_auth()
    assert probe.cli_installed
    assert not probe.logged_in
    assert len(processes) == 2
    assert all(proc.reaped.is_set() for proc in processes)


async def test_expired_login_stays_pollable_during_retention(monkeypatch):
    proc = WaitingProcess()

    async def spawn(*args, **kwargs):
        return proc

    stub_cli_spawn(monkeypatch, spawn)
    driver = ClaudeCodeDriver(default_cli_path=sys.executable, oauth_timeout=0)
    login = await driver.start_oauth_login()
    terminal = await driver.poll_oauth_login(login.login_id)
    assert terminal.status == "failed"
    assert terminal.error == "OAuth login expired"
    assert proc.reaped.is_set()


@pytest.mark.parametrize("uid", [0, 1000, None], ids=["root", "nonroot", "no-geteuid"])
async def test_permission_modes_follow_process_identity(monkeypatch, tmp_path, uid):
    set_effective_uid(monkeypatch, uid)
    driver = ClaudeCodeDriver(default_cli_path=sys.executable)
    modes = ["approval-required", "auto-accept-edits", "auto"]
    if uid != 0:
        modes.append("full-access")
    assert driver.capabilities.supported_permission_modes == modes
    assert driver.capabilities.root_prohibits_full_access is (uid == 0)

    async def spawn(*args, **kwargs):
        return proc

    proc = CliProcess(())
    stub_cli_spawn(monkeypatch, spawn)
    spec = EngineSessionSpec(session_id="s", project_name="p", data_root=tmp_path, project_cwd=tmp_path, user_id="u")
    handle = await driver.open_session(spec)
    assert handle.capabilities == driver.capabilities
    try:
        await handle.start()
        await handle.set_permission_mode("full-access")
        request = proc.written[-1]["request"]
        assert request == {"subtype": "set_permission_mode", "mode": "auto" if uid == 0 else "bypassPermissions"}
        proc.emit(type="control_request", request_id="edit", request={"subtype": "can_use_tool", "tool_name": "Edit"})
        await asyncio.wait_for(proc.response_written.wait(), 3)
        response = proc.written[-1]["response"]
        assert response["request_id"] == "edit"
        assert response["response"]["behavior"] == ("deny" if uid == 0 else "allow")
    finally:
        await handle.close()


_UNATTENDED_TOOL_CASES = [
    ("mcp__arcreel__inspect_media", True),
    ("mcp__arcreel__get_project_context", True),
    ("mcp__arcreel__generate_assets", False),
    ("Bash", False),
    ("Write", False),
    ("mcp__thirdparty__search", False),
    ("mcp__arcreel__x__inspect_media", False),
    ("mcp__arcreel___inspect_media", False),
    ("mcp__arcreel__", False),
]


async def _can_use_tool_behaviors(monkeypatch, tmp_path, *, role, permission_mode, tool_names=None) -> dict[str, str]:
    async def spawn(*args, **kwargs):
        return proc

    proc = CliProcess(())
    stub_cli_spawn(monkeypatch, spawn)
    spec = EngineSessionSpec(
        session_id="child",
        project_name="p",
        data_root=tmp_path,
        project_cwd=tmp_path,
        user_id="u",
        role=role,
        permission_mode=permission_mode,
    )
    handle = await ClaudeCodeDriver(default_cli_path=sys.executable).open_session(spec)
    behaviors: dict[str, str] = {}
    try:
        await handle.start()
        names = tool_names if tool_names is not None else [name for name, _ in _UNATTENDED_TOOL_CASES]
        for index, tool_name in enumerate(names):
            proc.response_written.clear()
            proc.emit(
                type="control_request",
                request_id=f"r{index}",
                request={"subtype": "can_use_tool", "tool_name": tool_name, "input": {}},
            )
            await asyncio.wait_for(proc.response_written.wait(), 3)
            response = proc.written[-1]["response"]
            assert response["request_id"] == f"r{index}"
            behaviors[tool_name] = response["response"]["behavior"]
    finally:
        await handle.close()
    return behaviors


async def test_probe_without_tools_rejects_even_read_only_requests(monkeypatch, tmp_path):
    behaviors = await _can_use_tool_behaviors(
        monkeypatch,
        tmp_path,
        role="probe",
        permission_mode="approval-required",
        tool_names=["mcp__arcreel__inspect_media"],
    )
    assert behaviors == {"mcp__arcreel__inspect_media": "deny"}


async def test_probe_cli_version_reaps_process_on_cancellation_and_ignores_nonzero_exit(monkeypatch):
    from server.agent_runtime.drivers.base import probe_cli_version

    waiting = WaitingProcess()

    async def spawn_waiting(*_args, **_kwargs):
        return waiting

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn_waiting)
    task = asyncio.create_task(probe_cli_version(sys.executable, {}))
    async with asyncio.timeout(3):
        await waiting.entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert waiting.reaped.is_set()

    class _FailingVersionProc:
        returncode = 1

        async def communicate(self):
            return b"", b"Error: unknown option --version\n"

    async def spawn_failing(*_args, **_kwargs):
        return _FailingVersionProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn_failing)
    assert await probe_cli_version(sys.executable, {}) is None


async def test_session_close_cancellation_still_completes_teardown(monkeypatch, tmp_path):
    temp_dir = tmp_path / "session-temp"
    temp_dir.mkdir()

    wait_entered = asyncio.Event()
    allow_exit = asyncio.Event()

    class _SlowExitProc:
        def __init__(self):
            self.returncode = None
            self.stdin = None
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()

        def terminate(self):
            pass

        def kill(self):
            self.returncode = -9
            allow_exit.set()

        async def wait(self):
            wait_entered.set()
            await allow_exit.wait()
            self.returncode = 0
            return 0

    spec = EngineSessionSpec(
        session_id="s-cancel",
        project_name="p",
        data_root=tmp_path,
        project_cwd=tmp_path,
        user_id="u",
    )
    handle = ClaudeCodeSessionHandle(spec=spec, cli_path=sys.executable, limits_cache={})
    handle._process = _SlowExitProc()
    handle._temp_dir = temp_dir

    close_task = asyncio.create_task(handle.close())
    async with asyncio.timeout(3):
        await wait_entered.wait()
        close_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await close_task
        allow_exit.set()
        await handle.close()

    assert not temp_dir.exists()
    assert [event async for event in handle.events()] == []


async def test_overlong_stderr_line_and_done_failed_task_drain_cleanly(tmp_path):
    from server.agent_runtime.drivers.base import cancel_and_drain_tasks

    spec = EngineSessionSpec(
        session_id="s-stderr",
        project_name="p",
        data_root=tmp_path,
        project_cwd=tmp_path,
        user_id="u",
    )
    handle = ClaudeCodeSessionHandle(spec=spec, cli_path=sys.executable, limits_cache={})
    stderr = asyncio.StreamReader(limit=64)
    stderr.feed_data(b"x" * 256)
    stderr.feed_eof()

    class _StderrOnlyProc:
        def __init__(self, stream: asyncio.StreamReader):
            self.stderr = stream

    handle._process = _StderrOnlyProc(stderr)
    await handle._read_stderr()

    async def _fail() -> None:
        raise RuntimeError("background boom")

    failed_task = asyncio.create_task(_fail())
    await asyncio.sleep(0)
    assert failed_task.done()
    await cancel_and_drain_tasks([failed_task])


async def test_close_with_interrupt_value_error_still_shuts_down_subprocess(monkeypatch, tmp_path):
    class GracePeriodExpired(WaitingProcess):
        async def wait(self):
            if not self.exited.is_set():
                raise TimeoutError
            return await super().wait()

    proc = GracePeriodExpired()

    spec = EngineSessionSpec(
        session_id="s-interrupt-err",
        project_name="p",
        data_root=tmp_path,
        project_cwd=tmp_path,
        user_id="u",
    )
    handle = ClaudeCodeSessionHandle(spec=spec, cli_path=sys.executable, limits_cache={})
    handle._process = proc

    async def _overlong_interrupt() -> None:
        raise ValueError("Separator is not found, and chunk exceed the limit")

    monkeypatch.setattr(handle, "interrupt", _overlong_interrupt)
    await handle.close(interrupt_first=True)

    assert proc.reaped.is_set()


async def test_unknown_effort_flag_restarts_before_sending_user_input(monkeypatch, tmp_path):
    processes = []

    async def spawn(*args, **kwargs):
        proc = CliProcess(args)
        processes.append(proc)
        if "--effort" in args:

            def reject(raw):
                proc.stderr.feed_data(b"unknown option --effort\n")
                proc.exit(1)

            proc.stdin.write.side_effect = reject
        return proc

    stub_cli_spawn(monkeypatch, spawn)
    handle = await ClaudeCodeDriver(default_cli_path=sys.executable).open_session(
        EngineSessionSpec(
            session_id="s",
            project_name="p",
            data_root=tmp_path,
            project_cwd=tmp_path,
            user_id="u",
            reasoning_effort="high",
        )
    )
    try:
        await handle.start()
        await handle.send_message("hello", message_uuid="message")
        first, second = processes
        assert "--effort" in first.argv
        assert "--effort" not in second.argv
        assert second.written[-1]["message"]["content"] == "hello"
    finally:
        await handle.close()
