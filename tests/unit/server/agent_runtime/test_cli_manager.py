import asyncio
import os
import signal

import pytest

from lib.agent.cli_lifecycle import CliActiveSessionConflictError
from server.agent_runtime.cli_manager import CliLifecycleManager
from tests.unit.server.agent_runtime.cli_process_support import stub_cli_spawn


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
@pytest.mark.parametrize("stop", ["timeout", "cancel", "complete"])
async def test_update_excludes_leases_and_settles_process_group(tmp_path, monkeypatch, stop):
    manager = CliLifecycleManager(data_root=tmp_path)
    binary = tmp_path / ".local/share/claude/versions/1"
    binary.parent.mkdir(parents=True)
    binary.touch()
    entered, finish = asyncio.Event(), asyncio.Event()
    signals = []
    spawn_options = {}
    reaped = False

    class Updater:
        pid = 123
        returncode = None

        async def communicate(self):
            entered.set()
            await finish.wait()
            if stop == "timeout" and not signals:
                raise TimeoutError
            self.returncode = 0
            return b"", None

        async def wait(self):
            nonlocal reaped
            reaped = True
            return 0

    async def spawn(*args, **kwargs):
        spawn_options.update(kwargs)
        return Updater()

    def kill_group(pid, sig):
        signals.append((pid, sig))
        finish.set()

    stub_cli_spawn(monkeypatch, spawn)
    monkeypatch.setattr(os, "killpg", kill_group)
    job = await manager.start_controlled_update("claude_code", explicit_path=str(binary))
    (task,) = manager._tasks
    async with asyncio.timeout(5):
        await entered.wait()
        try:
            if stop == "complete":
                with pytest.raises(CliActiveSessionConflictError):
                    manager.leases.acquire(engine_kind="claude_code", executable_path=str(binary), session_id="new")
        finally:
            if stop == "cancel":
                task.cancel()
            finish.set()
            await asyncio.gather(task, return_exceptions=True)
    if stop != "complete":
        assert spawn_options.get("start_new_session")
        assert (Updater.pid, signal.SIGKILL) in signals
        assert reaped
        assert job.status == "failed"
    else:
        assert job.status == "completed"
    lease = manager.leases.acquire(engine_kind="claude_code", executable_path=str(binary), session_id="after")
    manager.leases.release(lease.lease_id)
