"""Stage official installers in private homes and atomically switch the verified executable."""

import asyncio
import contextlib
import getpass
import hashlib
import logging
import ntpath
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import portalocker

from lib.agent.cli_lifecycle import get_engine_cli_spec, managed_windows_pi
from lib.infra.async_thread import run_noninterruptible_sync, run_sync_transaction
from lib.infra.data_root_layout import DataRootLayout
from lib.infra.json_io import atomic_write_bytes
from lib.infra.logging_utils import redact_diagnostic_text
from lib.telemetry.client import FailureFacts, telemetry
from server.agent_runtime.cli_proxy import resolve_cli_proxy_env

logger = logging.getLogger(__name__)
INSTALL_TIMEOUT = 300
_OUTPUT_BYTES = 8192
_PI_PREVIOUS = ".arcreel-previous"


@dataclass(frozen=True, slots=True)
class _Installer:
    strategy: Literal["shell", "pi_archive"]
    url: str


_INSTALLERS: dict[str, _Installer] = {
    "claude_code": _Installer("shell", "https://claude.ai/install.sh"),
    "codex": _Installer("shell", "https://chatgpt.com/codex/install.sh"),
    "acp": _Installer("shell", "https://antigravity.google/cli/install.sh"),
    "pi": _Installer("pi_archive", "https://github.com/earendil-works/pi/releases/latest/download"),
}


def _pi_asset_name() -> str | None:
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x64", "amd64": "x64"}.get(platform.machine().lower())
    if sys.platform == "win32" and arch:
        return f"pi-windows-{arch}.zip"
    if sys.platform not in {"darwin", "linux"} or not arch:
        return None
    return f"pi-{sys.platform}-{arch}.tar.gz"


def supports_install(engine: str) -> bool:
    installer = _INSTALLERS.get(engine)
    if not installer:
        return False
    if installer.strategy == "pi_archive":
        return _pi_asset_name() is not None
    return sys.platform in {"darwin", "linux"}


@dataclass
class CliJob:
    action: Literal["install", "update"]
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    phase: Literal["download", "install", "verify", "publish", "completed", "cancelled", "failed"] = "download"
    error: Literal["download", "install", "verify", "storage", "timeout", "busy", "tools"] | None = None
    detail: str | None = None


def _prepare(directory: Path) -> portalocker.Lock:
    if sys.platform == "win32" and directory.resolve() != directory.parent.resolve() / directory.name:
        raise ValueError("managed CLI directory escapes its root")
    directory.mkdir(parents=True, exist_ok=True)
    lock = portalocker.Lock(directory / ".install.lock", timeout=0)
    lock.acquire()
    return lock


def _prepare_home(home: Path) -> None:
    home.mkdir(mode=0o700)
    # Also retry transient failures in downloads made by the vendor script.
    (home / ".curlrc").write_text(
        "retry = 3\nretry-all-errors\nconnect-timeout = 15\nspeed-limit = 1\nspeed-time = 30\n",
        encoding="ascii",
    )


def _candidate(home: Path, name: str) -> Path:
    # Resolve installer-created absolute symlinks before making a relocatable entry.
    target = (home / "pkg" / "pi.exe" if sys.platform == "win32" else home / ".local" / "bin" / name).resolve()
    if (
        not target.is_relative_to(home.resolve())
        or not target.is_file()
        or (sys.platform != "win32" and not os.access(target, os.X_OK))
    ):
        raise ValueError("installer did not produce an executable")
    return target


def _publish(layout: DataRootLayout, home: Path, name: str, target: Path) -> None:
    if sys.platform == "win32":
        # Record the actual predecessor before switching. Never prune during publication.
        previous = managed_windows_pi(layout)
        (home / _PI_PREVIOUS).write_text(previous.parents[1].name if previous else "", encoding="ascii")
        atomic_write_bytes(home.parent / "current", home.name.encode("ascii"), journal=False)
        return

    layout.cli_bin_dir.mkdir(parents=True, exist_ok=True)
    entry = layout.cli_bin_dir / name
    previous = entry.resolve()
    link = home / "entry"
    link.symlink_to(os.path.relpath(target, entry.parent.resolve()))
    link.replace(entry)
    # Keep the preceding release available to sessions still using its supporting files.
    with contextlib.suppress(OSError):
        for old in home.parent.glob("release-*"):
            if old != home and not previous.is_relative_to(old.resolve()):
                shutil.rmtree(old, ignore_errors=True)


def prune_pi_releases(layout: DataRootLayout, configured: Iterable[str]) -> None:
    """Run only after shutdown has drained all jobs and sessions in the single-server runtime."""
    root = DataRootLayout(layout.root.resolve()).managed_cli_dir / "pi"
    if root.resolve() != root or not root.is_dir() or any((layout.runtime_dir / "agent-processes").glob("*.json")):
        return
    with contextlib.suppress(portalocker.exceptions.LockException), portalocker.Lock(root / ".install.lock", timeout=0):
        current = managed_windows_pi(layout)
        if not current:
            return
        active = current.parents[1]
        if active.parent != root or not (active / _PI_PREVIOUS).is_file():
            return
        previous = (active / _PI_PREVIOUS).read_text(encoding="ascii")
        if not re.fullmatch(r"release-[0-9a-f]{32}", previous) or not (root / previous / "pkg/pi.exe").is_file():
            return
        pins = [Path(path.strip()).expanduser().resolve() for path in configured if path.strip()]
        for release in root.glob("release-*"):
            if release.name in (active.name, previous) or not re.fullmatch(r"release-[0-9a-f]{32}", release.name):
                continue
            executable = release / "pkg/pi.exe"
            if not (release / _PI_PREVIOUS).is_file() or executable.resolve() != executable:
                continue
            if any(path.is_relative_to(release) for path in pins):
                continue
            # A running Windows image can deny deletion. Leave its supporting files intact.
            try:
                executable.unlink()
                shutil.rmtree(release)
            except OSError:
                logger.warning("Could not retire Pi release %s", release.name, exc_info=True)


_PROXY_ENV_VARS = frozenset({"http_proxy", "https_proxy", "all_proxy"})


def _redact_proxy_env_values(text: str, env: Mapping[str, str] | None) -> str:
    if not env:
        return text
    for key, raw in env.items():
        if key.lower() not in _PROXY_ENV_VARS or not raw:
            continue
        value = raw.strip()
        if "@" not in value:
            continue
        scrubbed = re.sub(r"(?i)^([a-z][a-z0-9+.-]*://).*@", r"\1", value)
        if scrubbed == value:
            scrubbed = value.rsplit("@", 1)[1]
        text = text.replace(value, scrubbed)
        without_scheme = value.split("://", 1)[1] if "://" in value else value
        userinfo = without_scheme.rsplit("@", 1)[0]
        if userinfo:
            text = text.replace(f"{userinfo}@", "")
    return text


def _diagnostic(tail: bytes, home: Path, env: Mapping[str, str] | None = None) -> str:
    text = tail.decode("utf-8", errors="replace").replace(str(home), "~")
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = "".join(c for c in text if c.isprintable() or c.isspace())
    text = _redact_proxy_env_values(text, env)
    # Proxy credentials and arbitrary query strings may appear in curl diagnostics.
    text = re.sub(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s]+@", r"\1", text)
    text = re.sub(r"(?i)(https?://[^\s?]+)\?\S+", r"\1", text)
    lines = (" ".join(line.split()) for line in redact_diagnostic_text(text).splitlines())
    return "\n".join(line for line in lines if line)[-1024:]


async def _run(
    home: Path,
    *argv: str,
    job: CliJob,
    capture: bool = False,
    proxy_env: Mapping[str, str] | None = None,
) -> bool:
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
            "user",
            "logname",
            "tmpdir",
            "lc_all",
            "lc_ctype",
        }
    }
    if proxy_env is not None:
        for key in list(env):
            if key.lower() in {"http_proxy", "https_proxy", "no_proxy", "all_proxy"}:
                del env[key]
        env.update(proxy_env)
    # Minimal containers may start the service without login variables.
    if not env.get("USER"):
        with contextlib.suppress(OSError):
            env["USER"] = await asyncio.to_thread(getpass.getuser)
    env.update(
        TMPDIR=env.get("TMPDIR") or str(home),
        HOME=str(home),
        # Keep native installers and their caches under the staged release.
        XDG_CONFIG_HOME=str(home / ".config"),
        XDG_DATA_HOME=str(home / ".local/share"),
        XDG_CACHE_HOME=str(home / ".cache"),
        XDG_STATE_HOME=str(home / ".local/state"),
        CI="1",
    )
    if os.name == "nt":
        system = os.environ["SYSTEMROOT"]
        env.update(
            SYSTEMROOT=system,
            WINDIR=system,
            PATH=str(Path(system) / "System32"),
            USERPROFILE=str(home),
            APPDATA=str(home / "AppData/Roaming"),
            LOCALAPPDATA=str(home / "AppData/Local"),
            TEMP=str(home),
            TMP=str(home),
        )
    else:
        env.update(
            PATH="/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin",
            SHELL="/bin/bash",
            CODEX_NON_INTERACTIVE="1",
        )
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=home,
        env=env,
        start_new_session=os.name != "nt",
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    assert proc.stdout is not None
    tail = b""
    truncated = False
    has_output = False
    try:
        while chunk := await proc.stdout.read(_OUTPUT_BYTES):
            has_output |= bool(chunk.strip())
            tail += chunk
            if len(tail) > _OUTPUT_BYTES:
                truncated = True
                tail = tail[-_OUTPUT_BYTES:]
        await proc.wait()
    except asyncio.CancelledError:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            if os.name == "nt":
                proc.kill()
            else:
                os.killpg(proc.pid, signal.SIGKILL)
        await proc.communicate()
        raise
    if proc.returncode:
        # Drop any partial line whose credential label might have been cut off.
        detail = _diagnostic(tail.partition(b"\n")[2] if truncated else tail, home, env)
        step = Path(argv[0]).name
        job.detail = detail[-512:] or f"{step} (exit {proc.returncode})"
        logger.warning("CLI installer step %s exited with %s: %s", step, proc.returncode, detail)
        return False
    return not capture or has_output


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
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as zipped:
            for member in zipped.namelist():
                parts = member.removesuffix("/").split("/")
                if any(
                    not part or part in {".", ".."} or "\\" in part or ":" in part or ntpath.isreserved(part)
                    for part in parts
                ):
                    raise zipfile.BadZipFile("invalid Pi archive path")
            with tempfile.TemporaryDirectory(dir=home) as tmp:
                stage = Path(tmp) / "stage"
                zipped.extractall(stage)
                source = stage / "pi" if (stage / "pi/pi.exe").is_file() else stage
                source.rename(pkg)
        archive.unlink()
        return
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


def _unlink_if_exists(*paths: Path) -> None:
    for target in paths:
        with contextlib.suppress(OSError):
            target.unlink(missing_ok=True)


async def _download(
    home: Path,
    filename: str,
    url: str,
    job: CliJob,
    *,
    proxy_env: Mapping[str, str] | None = None,
    allow_direct_fallback: bool = False,
) -> bool:
    curl = str(Path(os.environ["SYSTEMROOT"]) / "System32" / "curl.exe") if os.name == "nt" else "curl"
    if await _run(home, curl, "--proto", "=https", "-fsSL", "-o", filename, url, job=job, proxy_env=proxy_env):
        return True
    if allow_direct_fallback and proxy_env:
        await asyncio.to_thread(_unlink_if_exists, home / filename)
        previous_detail = job.detail
        job.detail = None
        if await _run(home, curl, "--proto", "=https", "-fsSL", "-o", filename, url, job=job, proxy_env={}):
            return True
        if not job.detail:
            job.detail = previous_detail
    return False


def _candidate_base_urls(base_url: str, proxy_prefix: str) -> tuple[str, ...]:
    prefix = proxy_prefix.strip().rstrip("/")
    if prefix and base_url.startswith("https://github.com/"):
        return (f"{prefix}/{base_url}", base_url)
    return (base_url,)


async def _stage(home: Path, installer: _Installer, job: CliJob, *, proxy_prefix: str = "") -> None:
    proxy_env, from_system_proxy = await asyncio.to_thread(resolve_cli_proxy_env)
    effective_proxy: Mapping[str, str] | None = proxy_env or None
    if installer.strategy == "shell":
        if not await _download(
            home,
            "install.sh",
            installer.url,
            job,
            proxy_env=effective_proxy,
            allow_direct_fallback=from_system_proxy,
        ):
            job.error = "download"
            return
        job.phase = "install"
        if from_system_proxy and effective_proxy:
            script_ok = False
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(max(1, min(120, INSTALL_TIMEOUT // 2))):
                    script_ok = await _run(home, "/bin/bash", "install.sh", job=job, proxy_env=effective_proxy)
            if script_ok:
                return
            job.detail = None
            if not await _run(home, "/bin/bash", "install.sh", job=job, proxy_env={}):
                job.error = "install"
            return
        if not await _run(home, "/bin/bash", "install.sh", job=job, proxy_env=effective_proxy):
            job.error = "install"
        return

    asset = _pi_asset_name()
    if not asset:
        job.error = "tools"
        return
    archive = home / asset
    checksums = home / "SHA256SUMS"
    candidates = _candidate_base_urls(installer.url, proxy_prefix)
    verified = False
    checksums_downloaded = False
    last_failure: Literal["download", "verify"] = "download"
    for index, base_url in enumerate(candidates):
        is_last = index == len(candidates) - 1
        if index > 0:
            job.detail = None
            await asyncio.to_thread(_unlink_if_exists, archive)
        if not await _download(
            home,
            asset,
            f"{base_url}/{asset}",
            job,
            proxy_env=effective_proxy,
            allow_direct_fallback=from_system_proxy,
        ):
            last_failure = "download"
            if not is_last:
                continue
            job.error = last_failure
            return
        if not checksums_downloaded:
            if not await _download(
                home,
                checksums.name,
                f"{installer.url}/SHA256SUMS",
                job,
                proxy_env=effective_proxy,
                allow_direct_fallback=from_system_proxy,
            ):
                job.error = "download"
                return
            checksums_downloaded = True
        if await run_sync_transaction(_verify_pi_archive, archive):
            verified = True
            break
        last_failure = "verify"
        if is_last:
            job.error = "verify"
            return
    if not verified:
        job.error = last_failure
        return
    job.phase = "install"
    try:
        await run_sync_transaction(_extract_pi, archive)
    except tarfile.TarError, zipfile.BadZipFile:
        job.error = "install"


async def install_cli(layout: DataRootLayout, engine: str, job: CliJob, *, proxy_prefix: str = "") -> None:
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
            await _stage(home, _INSTALLERS[engine], job, proxy_prefix=proxy_prefix)
            if job.error:
                return
            job.phase = "verify"
            target = await asyncio.to_thread(_candidate, home, name)
            if not await _run(home, str(target), "--version", job=job, capture=True):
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
        job.error = "verify" if job.phase == "verify" else "tools"
    except ValueError:
        job.error = "verify"
    except Exception:
        logger.exception("Cannot install %s", engine)
        job.error = "storage"
    finally:
        failed_phase = job.phase
        if job.error:
            job.phase = "failed"
        check_kind = "cli_update" if job.action == "update" else "cli_install"
        failure = None
        if job.phase != "completed":
            code = job.error or ("cancelled" if job.phase == "cancelled" else "unknown")
            category = (
                "network_error"
                if job.error == "download"
                else (
                    "timeout"
                    if job.error == "timeout"
                    else ("cancelled" if job.phase == "cancelled" else "install_error")
                )
            )
            failure = FailureFacts(failure_code=code, failure_stage=failed_phase, failure_category=category)
        telemetry.provider_tested(
            check_kind,
            job.phase == "completed",
            job.error,
            round((time.monotonic() - started) * 1000),
            engine=engine,
            failure=failure,
        )
        if lock is not None:
            if job.phase != "completed":
                await run_noninterruptible_sync(shutil.rmtree, home, ignore_errors=True)
            await run_noninterruptible_sync(lock.release)
