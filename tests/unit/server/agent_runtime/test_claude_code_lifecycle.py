from __future__ import annotations

import asyncio
import sys
import threading
from pathlib import Path

import pytest

from server.agent_runtime.driver import AccountLimitWindow, EngineAuthProbe, EngineSessionSpec
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver, ClaudeCodeSessionHandle
from tests.unit.server.agent_runtime.cli_process_support import stub_cli_spawn


class WaitingProcess:
    def __init__(self):
        self.entered = asyncio.Event()
        self.exited = asyncio.Event()
        self.reaped = asyncio.Event()
        self.returncode = None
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


async def test_account_limit_cache_is_scoped_to_requested_identity(monkeypatch):
    driver = ClaudeCodeDriver()
    driver._limits_cache["B"] = [AccountLimitWindow(window_id="5h", label="5h")]

    async def probe(**kwargs):
        return EngineAuthProbe(engine_kind="claude_code", cli_installed=True, logged_in=True, account_ref="B")

    monkeypatch.setattr(driver, "probe_auth", probe)
    assert await driver.get_account_limits(account_ref="A") == []
    (window,) = await driver.get_account_limits()
    assert window.account_ref == "B"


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
    handle = ClaudeCodeSessionHandle(spec=spec, cli_path="unused", limits_cache={})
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
        release.wait(3)
        path = tmp_path / "config"
        path.mkdir()
        return str(path)

    monkeypatch.setattr(tempfile, "mkdtemp", create)
    task = asyncio.create_task(handle.start())
    async with asyncio.timeout(4):
        await entered.wait()
        task.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await writer_finished.wait()
    assert not (tmp_path / "config").exists()


async def test_fake_withdraws_only_messages_still_waiting(tmp_path):
    from server.agent_runtime.fake_driver import FakeEngineDriver

    entered, release = asyncio.Event(), asyncio.Event()

    async def run(ctx):
        entered.set()
        await release.wait()

    driver = FakeEngineDriver(turn_handler=run)
    spec = EngineSessionSpec(session_id="s", project_name="p", data_root=tmp_path, project_cwd=tmp_path, user_id="u")
    handle = await driver.open_session(spec)
    try:
        await handle.send_message("first", message_uuid="started")
        await asyncio.wait_for(entered.wait(), 2)
        assert not await handle.cancel_queued_message("started")
        driver.accept_inputs = False
        await handle.send_message("next", message_uuid="pending")
        assert await handle.cancel_queued_message("pending")
        assert not await handle.cancel_queued_message("pending")
        assert not await handle.cancel_queued_message("unknown")
    finally:
        release.set()
        await handle.close()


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
