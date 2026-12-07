from __future__ import annotations

import asyncio
import sys
import threading
from pathlib import Path

import pytest

from lib.db.models.agent_connection import AgentConnection
from server.agent_runtime.driver import EngineSessionSpec
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver, ClaudeCodeSessionHandle
from server.agent_toolset.toolset import AGENT_TOOLSET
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
            connection=AgentConnection(auth_mode="subscription", account_ref=account),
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
            connection=AgentConnection(auth_mode="subscription", account_ref="acct-a"),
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


async def test_cancelled_start_releases_registered_cli_lease(monkeypatch, tmp_path):
    from server.agent_runtime.cli_manager import CliLifecycleManager

    manager = CliLifecycleManager(data_root=tmp_path)
    driver = ClaudeCodeDriver(default_cli_path=sys.executable, cli_manager=manager)
    handle = await driver.open_session(
        EngineSessionSpec(session_id="s", project_name="p", data_root=tmp_path, project_cwd=tmp_path, user_id="u")
    )
    acquired, resume = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    acquire = manager.leases.acquire

    def gated_acquire(**kwargs):
        lease = acquire(**kwargs)
        loop.call_soon_threadsafe(acquired.set)
        assert resume.wait(5)
        return lease

    monkeypatch.setattr(manager.leases, "acquire", gated_acquire)
    task = asyncio.create_task(handle.start())
    try:
        async with asyncio.timeout(5):
            await acquired.wait()
            task.cancel()
            resume.set()
            with pytest.raises(asyncio.CancelledError):
                await task
    finally:
        resume.set()
    assert manager.leases.active_count("claude_code") == 0


async def test_start_uses_current_binary_after_previous_version_was_pruned(monkeypatch, tmp_path):
    from server.agent_runtime.cli_manager import CliLifecycleManager
    from tests.unit.lib.agent.test_cli_lifecycle import _install_fake_managed

    data_root = tmp_path / "data"
    project_cwd = data_root / "projects" / "p"
    project_cwd.mkdir(parents=True)
    manager = CliLifecycleManager(data_root=data_root)
    monkeypatch.delenv("ARCREEL_CLAUDE_CLI_PATH", raising=False)
    _install_fake_managed(data_root, "A", b"first", leases=manager.leases)
    handle = await ClaudeCodeDriver(cli_manager=manager).open_session(
        EngineSessionSpec(session_id="s", project_name="p", data_root=data_root, project_cwd=project_cwd, user_id="u")
    )
    latest = _install_fake_managed(data_root, "B", b"second", leases=manager.leases)
    commands = []

    async def spawn(path, *args, **kwargs):
        commands.append(path)
        return CliProcess(args)

    stub_cli_spawn(monkeypatch, spawn)
    try:
        await handle.start()
        assert commands == [str(latest)]
        assert manager.leases.active_versions("claude_code") == {"B"}
    finally:
        await handle.close()


@pytest.mark.parametrize("uid", [0, 1000, None], ids=["root", "nonroot", "no-geteuid"])
async def test_permission_modes_follow_process_identity(monkeypatch, tmp_path, uid):
    set_effective_uid(monkeypatch, uid)
    driver = ClaudeCodeDriver(default_cli_path=sys.executable)
    modes = ["approval-required", "auto-accept-edits"]
    if uid != 0:
        modes.extend(["auto", "full-access"])
    assert driver.capabilities.supported_permission_modes == modes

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
        assert request == {"subtype": "set_permission_mode", "mode": "acceptEdits" if uid == 0 else "bypassPermissions"}
        proc.emit(type="control_request", request_id="edit", request={"subtype": "can_use_tool", "tool_name": "Edit"})
        await asyncio.wait_for(proc.response_written.wait(), 3)
        response = proc.written[-1]["response"]
        assert response["request_id"] == "edit"
        assert response["response"]["behavior"] == ("deny" if uid == 0 else "allow")
    finally:
        await handle.close()


_UNATTENDED_TOOL_CASES = [
    ("mcp__arcreel__inspect_images", True),
    ("mcp__arcreel__get_project_overview", True),
    ("Bash", False),
    ("Write", False),
    ("mcp__thirdparty__search", False),
    ("mcp__arcreel__x__inspect_images", False),
    ("mcp__arcreel___inspect_images", False),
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


@pytest.mark.parametrize("role", ["general", "review"])
async def test_root_delegated_child_allows_only_arcreel_loopback_tools(monkeypatch, tmp_path, role):
    set_effective_uid(monkeypatch, 0)
    behaviors = await _can_use_tool_behaviors(monkeypatch, tmp_path, role=role, permission_mode="full-access")
    assert behaviors == {name: "allow" if allowed else "deny" for name, allowed in _UNATTENDED_TOOL_CASES}


@pytest.mark.parametrize("uid", [1000, None], ids=["nonroot", "no-geteuid"])
@pytest.mark.parametrize("role", ["general", "review"])
async def test_nonroot_delegated_child_keeps_full_access(monkeypatch, tmp_path, uid, role):
    set_effective_uid(monkeypatch, uid)
    behaviors = await _can_use_tool_behaviors(monkeypatch, tmp_path, role=role, permission_mode="full-access")
    assert set(behaviors.values()) == {"allow"}


@pytest.mark.parametrize(
    ("role", "permission_mode"),
    [("main", "full-access"), ("general", "auto-accept-edits"), ("review", "auto-accept-edits")],
)
async def test_root_unattended_allowance_requires_delegated_full_access_request(
    monkeypatch, tmp_path, role, permission_mode
):
    set_effective_uid(monkeypatch, 0)
    behaviors = await _can_use_tool_behaviors(monkeypatch, tmp_path, role=role, permission_mode=permission_mode)
    assert set(behaviors.values()) == {"deny"}


async def test_root_delegated_child_allows_every_declared_arcreel_tool(monkeypatch, tmp_path):
    set_effective_uid(monkeypatch, 0)
    tool_names = [f"mcp__arcreel__{declaration.name}" for declaration in AGENT_TOOLSET]
    behaviors = await _can_use_tool_behaviors(
        monkeypatch, tmp_path, role="general", permission_mode="full-access", tool_names=tool_names
    )
    assert behaviors == dict.fromkeys(tool_names, "allow")
