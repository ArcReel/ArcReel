import asyncio
import os

import pytest

from lib.infra.data_root_layout import DataRootLayout
from server.agent_runtime import cli_installer
from server.agent_runtime.cli_manager import CliLifecycleManager
from server.agent_runtime.oauth_callback import OAuthCallbackForwardError, forward_callback

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX native installers")


@pytest.mark.parametrize(
    ("system", "machine", "asset"),
    [
        ("darwin", "arm64", "pi-darwin-arm64.tar.gz"),
        ("linux", "aarch64", "pi-linux-arm64.tar.gz"),
        ("darwin", "x86_64", "pi-darwin-x64.tar.gz"),
        ("linux", "amd64", "pi-linux-x64.tar.gz"),
        ("linux", "riscv64", None),
    ],
)
def test_pi_platform_support(monkeypatch, system, machine, asset):
    monkeypatch.setattr(cli_installer.sys, "platform", system)
    monkeypatch.setattr(cli_installer.platform, "machine", lambda: machine)
    assert cli_installer._pi_asset_name() == asset
    assert cli_installer.supports_install("pi") is (asset is not None)


async def test_timeout_and_download_error(tmp_path, monkeypatch):
    async def slow(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(cli_installer, "_run", slow)
    monkeypatch.setattr(cli_installer, "INSTALL_TIMEOUT", 0.01)
    job = cli_installer.CliJob("install")
    await cli_installer.install_cli(DataRootLayout(tmp_path), "acp", job)
    assert (job.phase, job.error) == ("failed", "timeout")

    async def failed(*args, **kwargs):
        return False

    monkeypatch.setattr(cli_installer, "_run", failed)
    job = cli_installer.CliJob("update")
    await cli_installer.install_cli(DataRootLayout(tmp_path), "acp", job)
    assert (job.phase, job.error) == ("failed", "download")


async def test_engine_mutex_cross_worker_cancellation_and_shutdown(tmp_path, monkeypatch):
    entered = asyncio.Event()

    async def slow(*args, **kwargs):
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
    with pytest.raises(ValueError, match="unknown_engine"):
        manager.start_job("unknown_engine", "install")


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


@pytest.mark.parametrize("status", [400, 500])
async def test_loopback_rejection_keeps_status_without_callback_secrets(http_mock, status):
    callback = "http://127.0.0.1:1234/login?state=x&code=secret"
    http_mock.get(callback).respond(status, text="secret")
    with pytest.raises(OAuthCallbackForwardError, match=f"HTTP {status}") as caught:
        await forward_callback("https://auth.example/login?redirect_uri=http://localhost:1234/login&state=x", callback)
    assert caught.value.status_code == status
    assert "secret" not in caught.value.reason
