import asyncio
import os

import pytest

from lib.agent.cli_lifecycle import resolve_cli_executable, validate_literal_argv
from lib.infra.data_root_layout import DataRootLayout
from server.agent_runtime import cli_installer
from server.agent_runtime.cli_manager import CliLifecycleManager
from server.agent_runtime.oauth_callback import OAuthCallbackForwardError, forward_callback

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX native installers")


@pytest.mark.parametrize(("engine", "name"), [("claude_code", "claude"), ("codex", "codex"), ("acp", "agy")])
async def test_install_update_and_failed_verification_keep_last_good_release(tmp_path, monkeypatch, engine, name):
    alias = tmp_path / "alias"
    await asyncio.to_thread(alias.symlink_to, tmp_path, target_is_directory=True)
    root = alias / "data with spaces; literal"
    manager = CliLifecycleManager(data_root=root)
    monkeypatch.delenv(cli_installer.get_engine_cli_spec(engine).env_path_var, raising=False)
    original = cli_installer._run
    version = "1.0"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "never-inherit")

    async def download(home, *argv, **kwargs):
        if argv[0] != "curl":
            return await original(home, *argv, **kwargs)
        assert argv[-1] == cli_installer._INSTALLERS[engine]
        await asyncio.to_thread(
            (home / "install.sh").write_text,
            f"""set -eu
test -z "${{ANTHROPIC_API_KEY:-}}"
mkdir -p "$HOME/.local/bin"
printf '#!/bin/sh\\necho {version}\\n' > "$HOME/tool"
chmod +x "$HOME/tool"
ln -s "$HOME/tool" "$HOME/.local/bin/{name}"
""",
        )
        return True

    monkeypatch.setattr(cli_installer, "_run", download)
    entry = DataRootLayout(root).cli_bin_dir / name
    for action, version in [("install", "1.0"), ("update", "2.0"), ("update", "")]:
        job = cli_installer.CliJob(action)
        await cli_installer.install_cli(DataRootLayout(root), engine, job)
        assert job.phase == ("completed" if version else "failed")
        assert job.error == (None if version else "verify")
        status = await manager.get_engine_status(engine)
        assert status.resolved_path == str(entry)
        assert status.resolved_source == "managed"
        assert status.version == (version or "2.0")
    moved = await asyncio.to_thread(root.rename, tmp_path / "moved")
    resolved = await asyncio.to_thread(resolve_cli_executable, engine, data_root=moved, env={})
    assert resolved.executable_path == str(DataRootLayout(moved).cli_bin_dir / name)
    assert (await asyncio.to_thread(validate_literal_argv, [name], data_root=moved))[0] == resolved.executable_path


async def test_timeout_and_download_error(tmp_path, monkeypatch):
    async def slow(*args):
        await asyncio.Event().wait()

    monkeypatch.setattr(cli_installer, "_run", slow)
    monkeypatch.setattr(cli_installer, "INSTALL_TIMEOUT", 0.01)
    job = cli_installer.CliJob("install")
    await cli_installer.install_cli(DataRootLayout(tmp_path), "acp", job)
    assert (job.phase, job.error) == ("failed", "timeout")

    async def failed(*args):
        return False

    monkeypatch.setattr(cli_installer, "_run", failed)
    job = cli_installer.CliJob("update")
    await cli_installer.install_cli(DataRootLayout(tmp_path), "acp", job)
    assert (job.phase, job.error) == ("failed", "download")


async def test_engine_mutex_cross_worker_cancellation_and_shutdown(tmp_path, monkeypatch):
    entered = asyncio.Event()

    async def slow(*args):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(cli_installer, "_run", slow)
    manager = CliLifecycleManager(data_root=tmp_path)
    job = manager.start_job("codex", "install")
    assert job
    await asyncio.wait_for(entered.wait(), 3)
    assert manager.start_job("codex", "update") is None
    other = cli_installer.CliJob("update")
    await cli_installer.install_cli(DataRootLayout(tmp_path), "codex", other)
    assert other.error == "busy"
    parallel = manager.start_job("acp", "install")
    assert parallel
    assert await manager.cancel_job("codex", "stale") is None
    assert await manager.cancel_job("codex", job.id) == job
    assert job.phase == "cancelled"
    replacement = manager.start_job("codex", "update")
    assert replacement
    await manager.shutdown()
    assert replacement.phase == parallel.phase == "cancelled"
    with pytest.raises(ValueError, match="pi"):
        manager.start_job("pi", "install")


@pytest.mark.parametrize(
    "callback",
    [
        "http://localhost:3333/login?state=x",
        "http://localhost:1234/login?state=y",
        "https://example.com:1234/login?state=x",
    ],
)
async def test_loopback_is_bound_to_current_authorization(callback):
    with pytest.raises(ValueError, match="callback_url"):
        await forward_callback("https://auth.example/login?redirect_uri=http://localhost:1234/login&state=x", callback)


async def test_cancelling_running_installer_reaps_its_process_group(tmp_path, monkeypatch):
    started = asyncio.Event()
    real_spawn = asyncio.create_subprocess_exec
    processes = []

    async def spawn(*args, **options):
        assert options["start_new_session"]
        proc = await real_spawn(*args, **options)
        processes.append(proc)
        started.set()
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    task = asyncio.create_task(cli_installer._run(tmp_path, "/bin/sh", "-c", "sleep 60 & wait"))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 3)
    assert processes[0].returncode == -9


@pytest.mark.parametrize("status", [400, 500])
async def test_loopback_rejection_keeps_status_without_callback_secrets(http_mock, status):
    callback = "http://127.0.0.1:1234/login?state=x&code=secret"
    http_mock.get(callback).respond(status, text="secret")
    with pytest.raises(OAuthCallbackForwardError, match=f"HTTP {status}") as caught:
        await forward_callback("https://auth.example/login?redirect_uri=http://localhost:1234/login&state=x", callback)
    assert caught.value.status_code == status
    assert "secret" not in caught.value.reason
