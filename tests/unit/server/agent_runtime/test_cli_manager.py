import asyncio
import os
import signal
import threading

import pytest

from lib.agent.cli_lifecycle import CliActiveSessionConflictError, CliJobConflictError, CliLifecycleError
from server.agent_runtime.cli_manager import CliLifecycleManager
from tests.unit.server.agent_runtime.cli_process_support import stub_cli_spawn


async def test_pi_install_reuses_the_same_release_with_or_without_tag_prefix(tmp_path):
    async def offline(engine_kind, version):
        raise CliLifecycleError("offline")

    manager = CliLifecycleManager(data_root=tmp_path, manifest_fetcher=offline)
    job = await manager.start_managed_install("pi", version="v1.2.3")
    try:
        for version in ("1.2.3", "v1.2.3", None):
            assert (await manager.start_managed_install("pi", version=version)).job_id == job.job_id
        with pytest.raises(CliJobConflictError):
            await manager.start_managed_install("pi", version="1.2.4")
    finally:
        await asyncio.gather(*manager._tasks)


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
@pytest.mark.parametrize("stop", ["timeout", "cancel", "complete"])
async def test_update_excludes_leases_and_settles_process_group(tmp_path, monkeypatch, stop):
    manager = CliLifecycleManager(data_root=tmp_path / "data")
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
            await asyncio.gather(*manager._tasks)
    if stop != "complete":
        assert spawn_options.get("start_new_session")
        assert (Updater.pid, signal.SIGKILL) in signals
        assert reaped
        assert job.status == "failed"
    else:
        assert job.status == "completed"
    lease = manager.leases.acquire(engine_kind="claude_code", executable_path=str(binary), session_id="after")
    manager.leases.release(lease.lease_id)


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
async def test_update_completion_keeps_event_loop_free_while_lease_lock_is_held(tmp_path, monkeypatch):
    manager = CliLifecycleManager(data_root=tmp_path / "data")
    binary = tmp_path / ".local/share/claude/versions/1"
    binary.parent.mkdir(parents=True)
    binary.touch()
    entered, finish = asyncio.Event(), asyncio.Event()

    class Updater:
        pid = 123
        returncode = 0

        async def communicate(self):
            entered.set()
            await finish.wait()
            return b"", None

        async def wait(self):
            return 0

    async def spawn(*args, **kwargs):
        return Updater()

    stub_cli_spawn(monkeypatch, spawn)
    job = await manager.start_controlled_update("claude_code", explicit_path=str(binary))
    (task,) = manager._tasks
    locked, unlock = threading.Event(), threading.Event()

    def hold_lease_lock():
        with manager.leases.transaction():
            locked.set()
            unlock.wait()

    release_started = threading.Event()
    finish_update = manager.leases.finish_update

    def observed_finish_update(paths):
        release_started.set()
        finish_update(paths)

    monkeypatch.setattr(manager.leases, "finish_update", observed_finish_update)
    holder = None
    watchdog = threading.Timer(10, unlock.set)
    watchdog.start()
    try:
        async with asyncio.timeout(5):
            await entered.wait()
            holder = asyncio.create_task(asyncio.to_thread(hold_lease_lock))
            await asyncio.to_thread(locked.wait)
            finish.set()
            await task
            assert await asyncio.to_thread(release_started.wait, 5)
        assert not holder.done()
    finally:
        watchdog.cancel()
        unlock.set()
        if not task.done():
            task.cancel()
        if holder is not None:
            await holder
        await asyncio.gather(*manager._tasks, return_exceptions=True)
    assert job.status == "completed"
    lease = manager.leases.acquire(engine_kind="claude_code", executable_path=str(binary), session_id="after")
    manager.leases.release(lease.lease_id)


async def test_version_timeout_reaps_process_ignoring_terminate(tmp_path, monkeypatch):
    binary = tmp_path / "claude"
    binary.touch()
    signals = []
    reaped = False

    class HungProbe:
        async def communicate(self):
            raise TimeoutError

        def terminate(self):
            signals.append("terminate")

        def kill(self):
            signals.append("kill")

        async def wait(self):
            nonlocal reaped
            if "kill" not in signals:
                await asyncio.Event().wait()
            reaped = True
            return -9

    async def spawn(*args, **kwargs):
        return HungProbe()

    stub_cli_spawn(monkeypatch, spawn)
    manager = CliLifecycleManager(data_root=tmp_path / "data")
    async with asyncio.timeout(2):
        status = await manager.get_engine_status("claude_code", explicit_path=str(binary))
    assert status.installed
    assert status.version is None
    assert signals == ["terminate", "kill"]
    assert reaped


@pytest.mark.asyncio
@pytest.mark.parametrize("requested", [None, "1.5.16", "1.4.0"])
async def test_antigravity_manifest_only_installs_the_version_it_describes(
    monkeypatch: pytest.MonkeyPatch, requested: str | None
) -> None:
    """Antigravity 清单只描述最新一版：指定其他版本时拒绝，而不是把最新制品登记成请求的版本。"""
    import httpx2

    from server.agent_runtime import cli_manager

    plat = cli_manager._current_antigravity_platform_key()
    manifest = {
        "version": "1.5.16",
        "platforms": {plat: {"url": "https://example.invalid/agy", "sha256": "a" * 64}},
    }
    real_client = httpx2.AsyncClient

    def _client(**kwargs):
        kwargs.pop("transport", None)
        return real_client(transport=httpx2.MockTransport(lambda _req: httpx2.Response(200, json=manifest)), **kwargs)

    monkeypatch.setattr(cli_manager.httpx2, "AsyncClient", _client)
    if requested == "1.4.0":
        with pytest.raises(cli_manager.CliLifecycleError):
            await cli_manager.fetch_official_managed_artifact("acp", version=requested)
        return
    artifact = await cli_manager.fetch_official_managed_artifact("acp", version=requested)
    assert artifact.version == "1.5.16"
