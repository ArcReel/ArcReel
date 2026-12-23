"""Stage official installers in private homes and atomically switch the verified executable."""

import asyncio
import contextlib
import logging
import os
import shutil
import signal
import sys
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
_INSTALLERS = {
    "claude_code": "https://claude.ai/install.sh",
    "codex": "https://chatgpt.com/codex/install.sh",
    "acp": "https://antigravity.google/cli/install.sh",
}


def supports_install(engine: str) -> bool:
    return engine in _INSTALLERS and sys.platform in {"darwin", "linux"}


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
            if not await _run(
                home,
                "curl",
                "--proto",
                "=https",
                "-fsSL",
                "-o",
                "install.sh",
                _INSTALLERS[engine],
            ):
                job.error = "download"
                return
            job.phase = "install"
            if not await _run(home, "/bin/bash", "install.sh"):
                job.error = "install"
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
