"""Runtime Agent CLI lifecycle manager: status probing, managed downloads, controlled updates, and leases."""

import asyncio
import contextlib
import logging
import os
import platform
import re
import secrets
import shutil
import signal
import subprocess
import sys
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol

import httpx2
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from lib.agent.cli_lifecycle import (
    CLI_ENGINE_SPECS,
    MANAGED_ENGINE_KINDS,
    CliChecksumVerificationError,
    CliEngineSpec,
    CliInstallChannel,
    CliJobConflictError,
    CliLease,
    CliLeaseManager,
    CliLifecycleError,
    CliManualUpdateRequiredError,
    CliPathUnsafeError,
    CliResolutionSource,
    CliUpdatePolicy,
    ManagedReleaseArtifact,
    ResolvedCli,
    get_engine_cli_spec,
    install_managed_artifact,
    list_managed_versions,
    managed_version_for_path,
    read_managed_current,
    resolve_cli_executable,
    validate_explicit_cli_path,
)
from lib.config.repository import SystemSettingRepository
from lib.db import async_session_factory
from lib.db.models.agent_connection import AgentConnection
from lib.infra.async_thread import EventLoopBridge, run_noninterruptible_async, run_sync_transaction
from lib.infra.data_root_layout import DataRootLayout
from lib.infra.httpx_shared import default_ssl_context
from lib.infra.logging_utils import redact_diagnostic_text
from server.agent_runtime.process_env import build_agent_cli_env, build_allowlisted_base_env, build_claude_cli_env

logger = logging.getLogger(__name__)

_CLAUDE_DIST_BASE = (
    "https://storage.googleapis.com/claude-code-dist-86c565f3-f756-42ad-8dfa-d59b1c096819/claude-code-releases"
)
_PI_REPOSITORY = "earendil-works/pi"
_PI_RELEASE_TAG = re.compile(r"v[0-9]+[.][0-9]+[.][0-9]+")

CliJobState = Literal["queued", "running", "completed", "failed"]


@dataclass
class CliJobStatus:
    job_id: str
    engine_kind: str
    action: Literal["install", "update"]
    status: CliJobState
    stage: str
    progress_percent: int
    version: str | None = None
    message: str | None = None
    error: str | None = None
    diagnostic: str | None = None
    started_at: str = ""
    finished_at: str | None = None
    requested_version: str | None = None

    def fail(self, exc: BaseException) -> None:
        self.status = self.stage = "failed"
        if isinstance(exc, CliLifecycleError):
            self.error = exc.message_key
        elif isinstance(exc, TimeoutError):
            self.error = "cli_operation_timeout"
        elif isinstance(exc, asyncio.CancelledError):
            self.error = "cli_operation_cancelled"
        else:
            self.error = "cli_operation_failed"
        self.diagnostic = redact_diagnostic_text(exc) or type(exc).__name__
        logger.warning("CLI %s failed for %s: %s", self.action, self.engine_kind, self.diagnostic)


@dataclass(frozen=True, slots=True)
class CliEngineStatus:
    engine_kind: str
    display_name: str
    installed: bool
    resolved_path: str | None
    real_path: str | None
    resolved_source: CliResolutionSource
    explicit_path: str | None
    version: str | None
    install_channel: CliInstallChannel
    update_policy: CliUpdatePolicy
    supports_managed_distribution: bool
    managed_version: str | None
    managed_versions: tuple[str, ...]
    active_lease_count: int
    update_command: tuple[str, ...] | None
    manual_install_hint: str
    node_available: bool | None = None
    active_job: CliJobStatus | None = None


def _current_claude_platform_key() -> str:
    sys_name = platform.system().lower()
    mach = platform.machine().lower()
    arch = "arm64" if mach in {"arm64", "aarch64"} else "x64"
    if sys_name == "darwin":
        return f"darwin-{arch}"
    if sys_name == "windows":
        return f"win32-{arch}"
    return f"linux-{arch}"


def _current_codex_asset_target() -> tuple[str, str]:
    sys_name = platform.system().lower()
    mach = platform.machine().lower()
    if sys_name == "darwin":
        arch = "aarch64" if mach in {"arm64", "aarch64"} else "x86_64"
        return f"codex-{arch}-apple-darwin.tar.gz", f"codex-{arch}-apple-darwin"
    if sys_name == "windows":
        arch = "aarch64" if mach in {"arm64", "aarch64"} else "x86_64"
        return f"codex-{arch}-pc-windows-msvc.exe.zip", f"codex-{arch}-pc-windows-msvc.exe"
    arch = "aarch64" if mach in {"arm64", "aarch64"} else "x86_64"
    return f"codex-{arch}-unknown-linux-musl.tar.gz", f"codex-{arch}-unknown-linux-musl"


_ANTIGRAVITY_MANIFEST_ENV = "ARCREEL_ANTIGRAVITY_MANIFEST_URL"
_ANTIGRAVITY_DEFAULT_MANIFEST_URL = "https://storage.googleapis.com/antigravity-cli-releases/manifests/latest.json"


def _current_antigravity_platform_key() -> str:
    sys_name = platform.system().lower()
    mach = platform.machine().lower()
    arch = "arm64" if mach in {"arm64", "aarch64"} else "amd64"
    if sys_name == "darwin":
        return f"darwin-{arch}"
    if sys_name == "windows":
        return f"windows-{arch}"
    return f"linux-{arch}"


async def fetch_official_managed_artifact(engine_kind: str, *, version: str | None = None) -> ManagedReleaseArtifact:
    """Resolve official managed CLI artifact URL + verified SHA-256 checksum from vendor release manifest."""
    async with httpx2.AsyncClient(timeout=20.0, follow_redirects=True, verify=default_ssl_context()) as client:
        if engine_kind == "claude_code":
            target_version = (version or "").strip()
            if not target_version:
                ver_resp = await client.get(f"{_CLAUDE_DIST_BASE}/latest")
                ver_resp.raise_for_status()
                target_version = ver_resp.text.strip()
            manifest_resp = await client.get(f"{_CLAUDE_DIST_BASE}/{target_version}/manifest.json")
            manifest_resp.raise_for_status()
            manifest = manifest_resp.json()
            plat_key = _current_claude_platform_key()
            plat_entry = (manifest.get("platforms") or {}).get(plat_key)
            if not isinstance(plat_entry, dict):
                raise CliLifecycleError(f"Claude Code release {target_version} has no artifact for {plat_key}")
            checksum = str(plat_entry.get("checksum") or "").strip()
            if not checksum:
                raise CliChecksumVerificationError(
                    f"Claude Code release {target_version} ({plat_key}) is missing a SHA-256 checksum"
                )
            binary_name = "claude.exe" if platform.system() == "Windows" else "claude"
            return ManagedReleaseArtifact(
                engine_kind="claude_code",
                version=target_version,
                url=f"{_CLAUDE_DIST_BASE}/{target_version}/{plat_key}/{binary_name}",
                sha256=checksum,
                archive_type="binary",
                binary_name=binary_name,
            )

        if engine_kind in {"codex", "pi"}:
            requested = (version or "").strip()
            if engine_kind == "pi":
                repository = _PI_REPOSITORY
                if requested:
                    requested = "v" + requested.removeprefix("v")
                    if not _PI_RELEASE_TAG.fullmatch(requested):
                        raise CliLifecycleError("Invalid Pi release version")
                system = platform.system().lower()
                arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x64", "amd64": "x64"}.get(
                    platform.machine().lower()
                )
                if not arch or system not in {"darwin", "linux", "windows"}:
                    raise CliManualUpdateRequiredError("Unsupported Pi platform")
                suffix = "zip" if system == "windows" else "tar.gz"
                asset_name = f"pi-{system}-{arch}.{suffix}"
                inner_binary = "pi.exe" if system == "windows" else "pi"
            else:
                repository = "openai/codex"
                asset_name, inner_binary = _current_codex_asset_target()
            endpoint = f"tags/{requested}" if requested else "latest"
            url = f"https://api.github.com/repos/{repository}/releases/{endpoint}"
            resp = await client.get(url, headers={"Accept": "application/vnd.github+json"})
            resp.raise_for_status()
            release = resp.json()
            tag = str(release.get("tag_name") or "").strip()
            if engine_kind == "pi" and (not _PI_RELEASE_TAG.fullmatch(tag) or (requested and tag != requested)):
                raise CliLifecycleError("Unexpected Pi release tag")
            matched = next(
                (a for a in release.get("assets") or [] if isinstance(a, dict) and a.get("name") == asset_name), None
            )
            if matched is None:
                raise CliLifecycleError(f"Release {tag} has no matching asset {asset_name}")
            digest = str(matched.get("digest") or "").strip()
            if not digest or (engine_kind == "pi" and not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest)):
                raise CliChecksumVerificationError(f"Release asset {asset_name} lacks a verified SHA-256 digest")
            download_url = str(matched["browser_download_url"])
            if (
                engine_kind == "pi"
                and download_url != f"https://github.com/{repository}/releases/download/{tag}/{asset_name}"
            ):
                raise CliLifecycleError("Unexpected Pi download URL")
            return ManagedReleaseArtifact(
                engine_kind=engine_kind,
                version=tag.removeprefix("rust-").removeprefix("v"),
                url=download_url,
                sha256=digest.removeprefix("sha256:"),
                archive_type="zip" if asset_name.endswith(".zip") else "tar.gz",
                binary_name=inner_binary,
            )

        if engine_kind == "acp":
            manifest_url = os.environ.get(_ANTIGRAVITY_MANIFEST_ENV, "").strip() or _ANTIGRAVITY_DEFAULT_MANIFEST_URL
            resp = await client.get(manifest_url)
            resp.raise_for_status()
            manifest = resp.json()
            manifest_version = str(manifest.get("version") or "").strip()
            if not manifest_version:
                raise CliLifecycleError("Antigravity release manifest is missing a version")
            requested_version = (version or "").strip()
            if requested_version and requested_version != manifest_version:
                raise CliLifecycleError(
                    f"Antigravity release manifest only describes {manifest_version}, not the requested {requested_version}"
                )
            target_version = manifest_version
            plat_key = _current_antigravity_platform_key()
            platforms = manifest.get("platforms") if isinstance(manifest, dict) else None
            plat_entry = platforms.get(plat_key) if isinstance(platforms, dict) else None
            if not isinstance(plat_entry, dict):
                raise CliLifecycleError(f"Antigravity release {target_version} has no artifact for {plat_key}")
            checksum = str(plat_entry.get("sha256") or plat_entry.get("checksum") or "").strip()
            if checksum.startswith("sha256:"):
                checksum = checksum[7:].strip()
            if not checksum:
                raise CliChecksumVerificationError(
                    f"Antigravity release {target_version} ({plat_key}) is missing a verified SHA-256 checksum"
                )
            url = str(plat_entry.get("url") or "").strip()
            if not url:
                raise CliLifecycleError(f"Antigravity release {target_version} ({plat_key}) is missing download URL")
            raw_archive = str(plat_entry.get("archive_type") or "binary").strip()
            if raw_archive == "tar.gz":
                archive_kind: Literal["binary", "tar.gz", "zip"] = "tar.gz"
            elif raw_archive == "zip":
                archive_kind = "zip"
            else:
                archive_kind = "binary"
            default_bin = "agy.exe" if platform.system() == "Windows" else "agy"
            binary_name = str(plat_entry.get("binary_name") or default_bin).strip() or default_bin
            return ManagedReleaseArtifact(
                engine_kind="acp",
                version=target_version,
                url=url,
                sha256=checksum,
                archive_type=archive_kind,
                binary_name=binary_name,
            )

    raise CliManualUpdateRequiredError(f"engine {engine_kind!r} does not have an official verified managed release")


def _default_download_to(url: str, destination: Path) -> None:
    with httpx2.Client(timeout=180.0, follow_redirects=True) as client, client.stream("GET", url) as resp:
        resp.raise_for_status()
        with destination.open("wb") as fh:
            for chunk in resp.iter_bytes(chunk_size=65536):
                fh.write(chunk)


async def _probe_cli_version(executable_path: str, version_args: tuple[str, ...], *, engine_kind: str) -> str | None:
    env = await asyncio.to_thread(build_claude_cli_env if engine_kind == "claude_code" else build_agent_cli_env)
    try:
        proc = await asyncio.create_subprocess_exec(
            executable_path,
            *version_args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )
    except OSError:
        return None
    try:
        async with asyncio.timeout(4.0):
            stdout, _ = await proc.communicate()
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        try:
            async with asyncio.timeout(0.25):
                await proc.wait()
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(1.0):
                    await proc.wait()
        return None
    text = stdout.decode("utf-8", errors="replace").strip()
    if not text:
        return None
    return text.splitlines()[0].strip()[:120]


async def _terminate_updater(proc: asyncio.subprocess.Process) -> None:
    if os.name == "nt":
        kill_process_tree = ["taskkill", "/F", "/T", "/PID", str(proc.pid)]
        await asyncio.to_thread(subprocess.run, kill_process_tree, capture_output=True, check=False)
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
    await proc.communicate()
    await proc.wait()


ManifestFetcher = Callable[[str, str | None], Awaitable[ManagedReleaseArtifact]]
ArtifactDownloader = Callable[[str, Path], None]


class _VersionProbe(Protocol):
    def __call__(
        self, executable_path: str, version_args: tuple[str, ...], *, engine_kind: str
    ) -> Awaitable[str | None]: ...


async def _read_saved_cli_paths() -> list[str]:
    async with async_session_factory() as db:
        settings = await SystemSettingRepository(db).get_prefixed("agent_cli_path_")
        paths = list(get_explicit_cli_paths_from_settings(settings).values())
        connection_paths = await db.scalars(
            select(AgentConnection.cli_path).where(AgentConnection.cli_path.is_not(None))
        )
        paths.extend(path.strip() for path in connection_paths if path and path.strip())
        return paths


def _saved_managed_versions(engine_kind: str, data_root: Path, bridge: EventLoopBridge) -> Iterator[str]:
    try:
        paths = bridge.run(_read_saved_cli_paths())
    except SQLAlchemyError:
        logger.warning("Skipping CLI cleanup for %s because saved paths are unavailable", engine_kind)
        yield from list_managed_versions(engine_kind, data_root=data_root)
        return
    for path in paths:
        try:
            real = Path(path).expanduser().resolve()
        except OSError, RuntimeError, ValueError:
            continue
        if version := managed_version_for_path(engine_kind, real, data_root=data_root):
            yield version


class CliLifecycleManager:
    """Coordinates 3-layer CLI resolution, status probing, active leases, and verified installs/updates."""

    def __init__(
        self,
        *,
        data_root: Path | None = None,
        leases: CliLeaseManager | None = None,
        manifest_fetcher: ManifestFetcher | None = None,
        artifact_downloader: ArtifactDownloader | None = None,
        version_probe: _VersionProbe = _probe_cli_version,
    ) -> None:
        self._data_root = data_root
        self.leases = leases or CliLeaseManager(data_root=data_root)
        self._version_probe = version_probe
        self._manifest_fetcher = manifest_fetcher
        self._artifact_downloader = artifact_downloader or _default_download_to
        self._jobs: dict[str, CliJobStatus] = {}
        self._latest_job_by_engine: dict[str, str] = {}
        self._engine_locks: dict[str, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    def data_root(self) -> Path:
        return self._data_root if self._data_root is not None else DataRootLayout.current().root

    def _lock_for(self, engine_kind: str) -> asyncio.Lock:
        lock = self._engine_locks.get(engine_kind)
        if lock is None:
            lock = asyncio.Lock()
            self._engine_locks[engine_kind] = lock
        return lock

    def resolve(
        self,
        engine_kind: str,
        *,
        explicit_path: str | None = None,
        instance_explicit_path: str | None = None,
    ) -> ResolvedCli:
        chosen = (explicit_path or "").strip() or (instance_explicit_path or "").strip() or None
        return resolve_cli_executable(engine_kind, explicit_path=chosen, data_root=self.data_root)

    async def set_explicit_path(self, spec: CliEngineSpec, path: str | None, db: AsyncSession) -> None:
        bridge = EventLoopBridge.capture()

        async def persist() -> None:
            repo = SystemSettingRepository(db)
            if path:
                await repo.upsert(spec.setting_path_key, path)
            else:
                await repo.delete(spec.setting_path_key)
            await db.commit()

        def validate_and_commit() -> None:
            # 安装和释放租约都在这把锁内读取固定路径、回收旧版。提交前不能让回收越过校验。
            with self.leases.transaction():
                if path:
                    validate_explicit_cli_path(path, data_root=self.data_root)
                bridge.run(persist())

        await run_sync_transaction(validate_and_commit)

    async def release_lease(self, lease: CliLease) -> None:
        keep = _saved_managed_versions(lease.engine_kind, self.data_root, EventLoopBridge.capture())
        await run_sync_transaction(self.leases.release, lease.lease_id, keep_versions=keep)

    def get_job(self, job_id: str) -> CliJobStatus | None:
        return self._jobs.get(job_id)

    def latest_job_for(self, engine_kind: str) -> CliJobStatus | None:
        job_id = self._latest_job_by_engine.get(engine_kind)
        return self._jobs.get(job_id) if job_id else None

    async def get_engine_status(
        self,
        engine_kind: str,
        *,
        explicit_path: str | None = None,
    ) -> CliEngineStatus:
        spec = get_engine_cli_spec(engine_kind)
        try:
            resolved = await asyncio.to_thread(
                resolve_cli_executable,
                engine_kind,
                explicit_path=explicit_path,
                data_root=self.data_root,
            )
        except CliPathUnsafeError:
            logger.warning("Ignoring unsafe CLI executable path during status probe for %s", engine_kind)
            resolved = ResolvedCli(
                engine_kind=engine_kind,
                executable_path=None,
                real_path=None,
                source="explicit" if (explicit_path or "").strip() else "none",
                install_channel="none",
                update_policy="manual_only",
            )
        version: str | None = None
        if resolved.executable_path:
            version = await self._version_probe(resolved.executable_path, spec.version_args, engine_kind=engine_kind)
        managed_current = await asyncio.to_thread(read_managed_current, engine_kind, data_root=self.data_root)
        managed_versions = await asyncio.to_thread(list_managed_versions, engine_kind, data_root=self.data_root)
        active_count = await asyncio.to_thread(self.leases.active_count, engine_kind)
        return CliEngineStatus(
            engine_kind=engine_kind,
            display_name=spec.display_name,
            installed=resolved.executable_path is not None,
            resolved_path=resolved.executable_path,
            real_path=resolved.real_path,
            resolved_source=resolved.source,
            explicit_path=(explicit_path or "").strip() or None,
            version=version or resolved.managed_version,
            install_channel=resolved.install_channel,
            update_policy=resolved.update_policy,
            supports_managed_distribution=spec.supports_managed_distribution,
            managed_version=managed_current[0] if managed_current is not None else None,
            managed_versions=tuple(managed_versions),
            active_lease_count=active_count,
            update_command=resolved.update_command,
            manual_install_hint=spec.manual_install_hint,
            node_available=await asyncio.to_thread(
                lambda: shutil.which("node", path=build_agent_cli_env().get("PATH")) is not None
            )
            if engine_kind == "pi"
            else None,
            active_job=self.latest_job_for(engine_kind),
        )

    async def get_all_statuses(self, *, explicit_paths: Mapping[str, str] | None = None) -> list[CliEngineStatus]:
        overrides = explicit_paths or {}
        tasks = [
            self.get_engine_status(engine_kind, explicit_path=overrides.get(engine_kind))
            for engine_kind in MANAGED_ENGINE_KINDS
        ]
        return list(await asyncio.gather(*tasks))

    async def start_managed_install(
        self,
        engine_kind: str,
        *,
        version: str | None = None,
    ) -> CliJobStatus:
        spec = get_engine_cli_spec(engine_kind)
        if not spec.supports_managed_distribution:
            raise CliManualUpdateRequiredError(
                f"{spec.display_name} does not provide a checksum-verified official managed distribution; "
                f"install manually ({spec.manual_install_hint})"
            )
        version = (version or "").strip() or None
        if engine_kind == "pi" and version and _PI_RELEASE_TAG.fullmatch(version):
            version = version.removeprefix("v")
        existing = self.latest_job_for(engine_kind)
        if existing is not None and existing.status in {"queued", "running"}:
            if existing.action != "install" or (
                version is not None and version not in {existing.requested_version, existing.version}
            ):
                raise CliJobConflictError("another CLI installation or update is running")
            return existing

        job = CliJobStatus(
            job_id=f"cli-job-{secrets.token_hex(6)}",
            engine_kind=engine_kind,
            action="install",
            status="queued",
            stage="queued",
            progress_percent=0,
            version=version,
            requested_version=version,
            started_at=datetime.now(UTC).isoformat(),
        )
        self._jobs[job.job_id] = job
        self._latest_job_by_engine[engine_kind] = job.job_id
        task = asyncio.create_task(self._run_managed_install(job, version=version), name=f"cli-install-{engine_kind}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return job

    async def _run_managed_install(self, job: CliJobStatus, *, version: str | None) -> None:
        async with self._lock_for(job.engine_kind):
            job.status = "running"
            job.stage = "fetching_manifest"
            job.progress_percent = 15
            try:
                if self._manifest_fetcher is not None:
                    artifact = await self._manifest_fetcher(job.engine_kind, version)
                else:
                    artifact = await fetch_official_managed_artifact(job.engine_kind, version=version)
                job.version = artifact.version
                job.stage = "downloading_and_verifying"
                job.progress_percent = 50
                keep = _saved_managed_versions(job.engine_kind, self.data_root, EventLoopBridge.capture())
                await run_sync_transaction(
                    lambda: install_managed_artifact(
                        artifact,
                        download_to=self._artifact_downloader,
                        data_root=self.data_root,
                        leases=self.leases,
                        keep_versions=keep,
                    )
                )
                job.stage = "completed"
                job.progress_percent = 100
                job.status = "completed"
                job.message = f"Installed {job.engine_kind} {artifact.version}"
            except Exception as exc:
                job.fail(exc)
            finally:
                job.finished_at = datetime.now(UTC).isoformat()

    async def start_controlled_update(
        self,
        engine_kind: str,
        *,
        explicit_path: str | None = None,
        version: str | None = None,
    ) -> CliJobStatus:
        spec = get_engine_cli_spec(engine_kind)
        resolved = await asyncio.to_thread(
            resolve_cli_executable,
            engine_kind,
            explicit_path=explicit_path,
            data_root=self.data_root,
        )
        if resolved.source == "managed" or (resolved.source == "none" and spec.supports_managed_distribution):
            return await self.start_managed_install(engine_kind, version=version)

        if resolved.update_policy == "manual_only" or not resolved.update_command:
            raise CliManualUpdateRequiredError(
                f"{spec.display_name} ({resolved.install_channel}) requires manual update: {spec.manual_install_hint}"
            )

        existing = self.latest_job_for(engine_kind)
        if existing is not None and existing.status in {"queued", "running"}:
            if existing.action != "update":
                raise CliJobConflictError("another CLI installation is running")
            return existing

        assert resolved.executable_path is not None
        path = resolved.executable_path
        reservation: frozenset[str] = frozenset()

        def reserve() -> None:
            nonlocal reservation
            reservation = self.leases.begin_update(path)

        try:
            await run_sync_transaction(reserve)
        except asyncio.CancelledError:
            if reservation:
                await run_sync_transaction(self.leases.finish_update, reservation)
            raise
        concurrent_job = self.latest_job_for(engine_kind)
        if concurrent_job is not None and concurrent_job.status in {"queued", "running"}:
            await run_sync_transaction(self.leases.finish_update, reservation)
            raise CliJobConflictError("another CLI job is running")

        job = CliJobStatus(
            job_id=f"cli-job-{secrets.token_hex(6)}",
            engine_kind=engine_kind,
            action="update",
            status="queued",
            stage="queued",
            progress_percent=0,
            started_at=datetime.now(UTC).isoformat(),
        )
        self._jobs[job.job_id] = job
        self._latest_job_by_engine[engine_kind] = job.job_id
        task = asyncio.create_task(
            self._run_channel_update(
                job,
                resolved.update_command,
                native_claude=engine_kind == "claude_code" and resolved.install_channel == "native_updater",
            ),
            name=f"cli-update-{engine_kind}",
        )
        self._tasks.add(task)

        def finished(completed: asyncio.Task[None]) -> None:
            self._tasks.discard(completed)
            release = asyncio.create_task(run_sync_transaction(self.leases.finish_update, reservation))
            self._tasks.add(release)
            release.add_done_callback(self._tasks.discard)
            if completed.cancelled():
                job.fail(asyncio.CancelledError())
                job.finished_at = datetime.now(UTC).isoformat()

        task.add_done_callback(finished)
        return job

    async def _run_channel_update(self, job: CliJobStatus, command: tuple[str, ...], *, native_claude: bool) -> None:
        async with self._lock_for(job.engine_kind):
            job.status = "running"
            job.stage = "running_updater"
            job.progress_percent = 40
            try:
                executable = command[0]
                resolved_exec = await asyncio.to_thread(
                    lambda: executable if Path(executable).is_file() else shutil.which(executable)
                )
                if not resolved_exec:
                    raise CliLifecycleError(f"update tool not found: {executable}")
                command = (resolved_exec, *command[1:])
                env = await asyncio.to_thread(build_claude_cli_env) if native_claude else build_allowlisted_base_env()
                spawning = asyncio.create_task(
                    asyncio.create_subprocess_exec(
                        *command,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.STDOUT,
                        env=env,
                        start_new_session=sys.platform != "win32",
                        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0,
                    )
                )
                try:
                    proc = await asyncio.shield(spawning)
                    async with asyncio.timeout(180.0):
                        stdout, _ = await proc.communicate()
                except TimeoutError, asyncio.CancelledError:
                    proc = await run_noninterruptible_async(spawning)
                    await run_noninterruptible_async(_terminate_updater(proc))
                    raise
                output = redact_diagnostic_text(stdout.decode("utf-8", errors="replace").strip())
                if proc.returncode != 0:
                    raise CliLifecycleError(f"updater exited with code {proc.returncode}: {output[-300:]}")
                job.status = "completed"
                job.stage = "completed"
                job.progress_percent = 100
                job.message = output.splitlines()[-1][:200] if output else "Update completed"
            except Exception as exc:
                job.fail(exc)
            finally:
                job.finished_at = datetime.now(UTC).isoformat()


_default_cli_manager: CliLifecycleManager | None = None


def get_cli_lifecycle_manager() -> CliLifecycleManager:
    global _default_cli_manager
    if _default_cli_manager is None:
        _default_cli_manager = CliLifecycleManager()
    return _default_cli_manager


def get_explicit_cli_paths_from_settings(settings: Mapping[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for engine_kind, spec in CLI_ENGINE_SPECS.items():
        val = (settings.get(spec.setting_path_key) or "").strip()
        if val:
            out[engine_kind] = val
    return out


__all__ = [
    "ArtifactDownloader",
    "CliEngineStatus",
    "CliJobState",
    "CliJobStatus",
    "CliLifecycleManager",
    "ManifestFetcher",
    "fetch_official_managed_artifact",
    "get_cli_lifecycle_manager",
    "get_explicit_cli_paths_from_settings",
]
