import asyncio
import hashlib
import os
import sys
import zipfile
from pathlib import Path

import pytest

from lib.agent.cli_lifecycle import resolve_cli_executable, validate_literal_argv
from lib.infra.data_root_layout import DataRootLayout
from server.agent_runtime import cli_installer
from server.agent_runtime.cli_manager import CliLifecycleManager


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr("platform.system", lambda: "Windows")
    monkeypatch.delenv("ARCREEL_PI_CLI_PATH", raising=False)


@pytest.mark.parametrize(("machine", "arch"), [("AMD64", "x64"), ("ARM64", "arm64"), ("x86", None)])
def test_only_native_pi_is_installable(windows, monkeypatch, machine, arch):
    monkeypatch.setattr("platform.machine", lambda: machine)
    assert cli_installer.supports_install("pi") is bool(arch)
    assert cli_installer._pi_asset_name() == (f"pi-windows-{arch}.zip" if arch else None)
    for engine in ("claude_code", "codex", "acp"):
        assert not cli_installer.supports_install(engine)


async def test_windows_pi_switches_only_after_verification(windows, tmp_path, monkeypatch):
    monkeypatch.setattr("platform.machine", lambda: "AMD64")
    layout = DataRootLayout(tmp_path / "Pi 目录")
    # A session or explicit override can still reference a release older than current.
    root = layout.managed_cli_dir / "pi"
    old = root / ("release-" + "a" * 32) / "pkg"
    active = root / ("release-" + "b" * 32) / "pkg"

    def seed_releases():
        for pkg in (old, active):
            (pkg / "theme").mkdir(parents=True)
            (pkg / "pi.exe").touch()
            (pkg / "theme/light.json").write_text("{}")
        (root / "current").write_text(active.parent.name, encoding="ascii")

    await asyncio.to_thread(seed_releases)
    bundle = tmp_path / "pi.exe"
    await asyncio.to_thread(bundle.touch)
    monkeypatch.setenv("ARCREEL_PI_BUNDLED_PATH", str(bundle))
    manager = CliLifecycleManager(data_root=layout.root)
    asset = "pi-windows-x64.zip"

    def download(home, filename):
        if filename == asset:
            with zipfile.ZipFile(home / asset, "w") as archive:
                prefix = "pi/" if case == "install" else ""
                archive.writestr(prefix + "pi.exe", case)
                archive.writestr(prefix + "theme/light.json", "{}")
                if case == "traversal":
                    archive.writestr(r"..\escape", "")
        else:
            digest = hashlib.sha256((home / asset).read_bytes()).hexdigest()
            if case == "mismatch":
                digest = "0" * 64
            (home / filename).write_text(f"{digest}  {asset}\n")

    async def run(home, *args, **kwargs):
        if args[-1] != "--version":
            assert args[-2] in (asset, "SHA256SUMS")
            assert args[-1] == f"https://github.com/earendil-works/pi/releases/latest/download/{args[-2]}"
            await asyncio.to_thread(download, home, args[-2])
            return True
        target = Path(args[0])
        assert target.name == "pi.exe"
        assert await asyncio.to_thread(target.read_text) == case
        if case == "cancel":
            raise asyncio.CancelledError
        return case != "broken"

    monkeypatch.setattr(cli_installer, "_run", run)
    explicit = str(old / "pi.exe")
    current = active / "pi.exe"
    assert (await asyncio.to_thread(manager.resolve, "pi")).executable_path == str(current)
    assert (await asyncio.to_thread(manager.resolve, "pi", explicit_path=explicit)).executable_path == explicit
    releases = [old / "pi.exe", current]
    for case, error in [
        ("install", None),
        ("update", None),
        ("update", None),
        ("mismatch", "verify"),
        ("traversal", "install"),
        ("broken", "verify"),
        ("cancel", None),
    ]:
        job = cli_installer.CliJob("install" if case == "install" else "update")
        await cli_installer.install_cli(layout, "pi", job)
        assert job.error == error
        resolved = await asyncio.to_thread(manager.resolve, "pi")
        assert resolved.source == "managed"
        if case in {"install", "update"}:
            assert job.phase == "completed"
            assert resolved.executable_path != str(current)
            assert await asyncio.to_thread(current.is_file)
            current = Path(resolved.executable_path)
            releases.append(current)
            for release in releases:
                assert await asyncio.to_thread(release.is_file)
                assert await asyncio.to_thread((release.parent / "theme/light.json").is_file)
        else:
            assert job.phase == ("cancelled" if case == "cancel" else "failed")
            assert resolved.executable_path == str(current)
            assert not await asyncio.to_thread((root / f"release-{job.id}").exists)

    assert (await asyncio.to_thread(manager.resolve, "pi", explicit_path=explicit)).executable_path == explicit
    assert (await asyncio.to_thread(manager.resolve, "pi", explicit_path=str(bundle))).source == "explicit"
    moved = await asyncio.to_thread(layout.root.rename, tmp_path / "moved")
    expected = moved / current.relative_to(layout.root)
    assert (await asyncio.to_thread(resolve_cli_executable, "pi", data_root=moved, env={})).executable_path == str(
        expected
    )
    command, args = await asyncio.to_thread(
        validate_literal_argv, ["pi", "--stdio"], data_root=moved, search_path=str(bundle.parent), require_exists=True
    )
    assert (command, args) == (str(bundle), ["--stdio"])


def test_windows_pi_pointer_cannot_leave_managed_directory(windows, tmp_path):
    layout = DataRootLayout(tmp_path)
    parent = layout.managed_cli_dir / "pi"
    parent.mkdir(parents=True)
    outside = tmp_path / "outside" / "pkg" / "pi.exe"
    outside.parent.mkdir(parents=True)
    outside.touch()
    (parent / "current").write_text(str(outside.parent.parent))
    bundle = tmp_path / "pi.exe"
    bundle.touch()
    assert (
        resolve_cli_executable("pi", data_root=tmp_path, env={"ARCREEL_PI_BUNDLED_PATH": str(bundle)}).source
        == "bundled"
    )


@pytest.mark.skipif(os.name != "nt", reason="native Windows subprocess")
async def test_windows_installer_runs_with_private_home_and_reaps_on_cancel(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "never-inherit")
    job = cli_installer.CliJob("install")
    script = """
import os
assert os.environ["SYSTEMROOT"]
assert os.environ["USERPROFILE"] == os.getcwd()
assert "ANTHROPIC_API_KEY" not in os.environ
"""
    assert await cli_installer._run(tmp_path, sys.executable, "-c", script, job=job)
    process = asyncio.get_running_loop().create_future()
    spawn = asyncio.create_subprocess_exec

    async def running(*args, **kwargs):
        proc = await spawn(*args, **kwargs)
        process.set_result(proc)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", running)
    task = asyncio.create_task(
        cli_installer._run(tmp_path, sys.executable, "-c", "import time; time.sleep(60)", job=job)
    )
    proc = await asyncio.wait_for(process, 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert proc.returncode is not None
