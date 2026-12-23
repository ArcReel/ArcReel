"""Stage official installers in private homes and atomically switch the verified executable."""

import asyncio
import contextlib
import hashlib
import logging
import os
import platform
import shutil
import signal
import sys
import tarfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import portalocker

from lib.agent.cli_lifecycle import get_engine_cli_spec
from lib.infra.async_thread import run_noninterruptible_sync, run_sync_transaction
from lib.infra.data_root_layout import DataRootLayout
from lib.telemetry.client import telemetry

logger = logging.getLogger(__name__)
INSTALL_TIMEOUT = 300


@dataclass(frozen=True, slots=True)
class _Installer:
    strategy: Literal["shell", "pi_tarball"]
    url: str


_INSTALLERS: dict[str, _Installer] = {
    "claude_code": _Installer("shell", "https://claude.ai/install.sh"),
    "codex": _Installer("shell", "https://chatgpt.com/codex/install.sh"),
    "acp": _Installer("shell", "https://antigravity.google/cli/install.sh"),
    "pi": _Installer("pi_tarball", "https://github.com/earendil-works/pi/releases/latest/download"),
}


def _pi_asset_name() -> str | None:
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x64", "amd64": "x64"}.get(platform.machine().lower())
    if sys.platform not in {"darwin", "linux"} or not arch:
        return None
    return f"pi-{sys.platform}-{arch}.tar.gz"


def supports_install(engine: str) -> bool:
    installer = _INSTALLERS.get(engine)
    if not installer or sys.platform not in {"darwin", "linux"}:
        return False
    return installer.strategy == "shell" or _pi_asset_name() is not None


@dataclass
class CliJob:
    action: Literal["install", "update"]
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    phase: Literal["download", "install", "verify", "publish", "completed", "cancelled", "failed"] = "download"
    error: Literal["download", "install", "verify", "storage", "timeout", "busy", "tools"] | None = None


def _prepare(directory: Path) -> portalocker.Lock:
    directory.mkdir(parents=True, exist_ok=True)
    lock = portalocker.Lock(directory / ".install.lock", timeout=0)
    lock.acquire()
    return lock


def _prepare_home(home: Path) -> None:
    home.mkdir(mode=0o700)
    # Also retry transient failures in downloads made by the vendor script.
    (home / ".curlrc").write_text("retry = 3\nretry-all-errors\nconnect-timeout = 15\n", encoding="ascii")


def _candidate(home: Path, name: str) -> Path:
    # Resolve installer-created absolute symlinks before making a relocatable entry.
    target = (home / ".local" / "bin" / name).resolve()
    if not target.is_relative_to(home.resolve()) or not target.is_file() or not os.access(target, os.X_OK):
        raise ValueError("installer did not produce an executable")
    return target


def _publish(layout: DataRootLayout, home: Path, name: str, target: Path) -> None:
    layout.cli_bin_dir.mkdir(parents=True, exist_ok=True)
    entry = layout.cli_bin_dir / name
    previous = entry.resolve()
    link = home / "entry"
    link.symlink_to(os.path.relpath(target, entry.parent.resolve()))
    link.replace(entry)
    # Keep the preceding release available to sessions still using its supporting files.
    for old in home.parent.glob("release-*"):
        if old != home and not previous.is_relative_to(old.resolve()):
            shutil.rmtree(old, ignore_errors=True)


async def _run(home: Path, *argv: str, capture: bool = False) -> bool:
    env = {
        key: value
        for key, value in os.environ.items()
        if key.lower()
        in {
            "http_proxy",
            "https_proxy",
            "no_proxy",
            "all_proxy",
            "ssl_cert_file",
            "curl_ca_bundle",
            "lang",
        }
    }
    env.update(
        HOME=str(home),
        PATH="/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin",
        SHELL="/bin/bash",
        CODEX_NON_INTERACTIVE="1",
        CI="1",
    )
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=home,
        env=env,
        start_new_session=True,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE if capture else asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.STDOUT if capture else asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await proc.communicate()
    except asyncio.CancelledError:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        await proc.wait()
        raise
    if proc.returncode:
        logger.warning("CLI installer step %s exited with %s", Path(argv[0]).name, proc.returncode)
        return False
    return not capture or bool(out and out.strip())


def _verify_pi_archive(archive: Path) -> bool:
    for line in archive.with_name("SHA256SUMS").read_text(encoding="utf-8").splitlines():
        digest, _, filename = line.partition(" ")
        if filename in (f" {archive.name}", f"*{archive.name}"):
            with archive.open("rb") as stream:
                return hashlib.file_digest(stream, "sha256").hexdigest() == digest.lower()
    return False


def _extract_pi(archive: Path) -> None:
    home = archive.parent
    pkg = home / "pkg"
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(pkg, filter="data")
    archive.unlink()
    target = pkg / "pi"
    if target.is_dir():
        target /= "pi"
    if not target.is_file() or not target.resolve().is_relative_to(pkg.resolve()):
        raise ValueError("missing Pi executable")
    target.chmod(0o755)
    entry = home / ".local" / "bin" / "pi"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.symlink_to(os.path.relpath(target, entry.parent))


async def _download(home: Path, filename: str, url: str) -> bool:
    return await _run(home, "curl", "--proto", "=https", "-fsSL", "-o", filename, url)


async def _stage(home: Path, installer: _Installer, job: CliJob) -> None:
    if installer.strategy == "shell":
        if not await _download(home, "install.sh", installer.url):
            job.error = "download"
            return
        job.phase = "install"
        if not await _run(home, "/bin/bash", "install.sh"):
            job.error = "install"
        return

    asset = _pi_asset_name()
    if not asset:
        job.error = "tools"
        return
    for filename in (asset, "SHA256SUMS"):
        if not await _download(home, filename, f"{installer.url}/{filename}"):
            job.error = "download"
            return
    archive = home / asset
    if not await asyncio.to_thread(_verify_pi_archive, archive):
        job.error = "verify"
        return
    job.phase = "install"
    try:
        await run_sync_transaction(_extract_pi, archive)
    except tarfile.TarError:
        job.error = "install"


async def install_cli(layout: DataRootLayout, engine: str, job: CliJob) -> None:
    started = time.monotonic()
    name = get_engine_cli_spec(engine).binary_names[0]
    home = layout.managed_cli_dir / engine / f"release-{job.id}"
    lock = None
    try:
        lock = await run_noninterruptible_sync(_prepare, home.parent)
        task = asyncio.current_task()
        if task and task.cancelling():
            raise asyncio.CancelledError
        await run_sync_transaction(_prepare_home, home)
        async with asyncio.timeout(INSTALL_TIMEOUT):
            await _stage(home, _INSTALLERS[engine], job)
            if job.error:
                return
            job.phase = "verify"
            target = await asyncio.to_thread(_candidate, home, name)
            if not await _run(home, str(target), "--version", capture=True):
                job.error = "verify"
                return
        job.phase = "publish"
        await run_noninterruptible_sync(_publish, layout, home, name, target)
        job.phase = "completed"
    except asyncio.CancelledError:
        job.phase = "cancelled"
    except TimeoutError:
        job.error = "timeout"
    except portalocker.exceptions.LockException:
        job.error = "busy"
    except FileNotFoundError:
        job.error = "tools"
    except ValueError:
        job.error = "verify"
    except Exception:
        logger.exception("Cannot install %s", engine)
        job.error = "storage"
    finally:
        if job.error:
            job.phase = "failed"
        telemetry.provider_tested(
            "cli_install",
            job.phase == "completed",
            job.error,
            round((time.monotonic() - started) * 1000),
            engine=engine,
        )
        if lock is not None:
            if job.phase != "completed":
                await run_noninterruptible_sync(shutil.rmtree, home, ignore_errors=True)
            await run_noninterruptible_sync(lock.release)
