"""Runtime Agent CLI status manager: host PATH / explicit path resolution and version probing."""

import asyncio
import contextlib
import logging
import shutil
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from lib.agent.cli_lifecycle import (
    CLI_ENGINE_SPECS,
    MANAGED_ENGINE_KINDS,
    CliEngineSpec,
    CliResolutionSource,
    ResolvedCli,
    get_engine_cli_spec,
    resolve_cli_executable,
    validate_explicit_cli_path,
)
from lib.config.repository import SystemSettingRepository
from lib.infra.data_root_layout import DataRootLayout
from server.agent_runtime.cli_installer import CliJob, install_cli, supports_install
from server.agent_runtime.process_env import build_agent_cli_env, build_claude_cli_env

logger = logging.getLogger(__name__)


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
    manual_install_hint: str
    node_available: bool | None = None
    can_install: bool = False
    job: CliJob | None = None


async def _probe_cli_version(
    executable_path: str,
    version_args: tuple[str, ...],
    *,
    engine_kind: str,
) -> str | None:
    env = await asyncio.to_thread(build_claude_cli_env if engine_kind == "claude_code" else build_agent_cli_env)
    try:
        proc = await asyncio.create_subprocess_exec(
            executable_path,
            *version_args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
    except OSError:
        return None
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=5.0)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        return None
    if proc.returncode != 0:
        return None
    out_text = out.decode("utf-8", errors="replace").strip()
    err_text = err.decode("utf-8", errors="replace").strip()
    text = out_text or err_text
    return text.splitlines()[0].strip() if text else None


class _VersionProbe(Protocol):
    def __call__(
        self,
        executable_path: str,
        version_args: tuple[str, ...],
        *,
        engine_kind: str,
    ) -> Awaitable[str | None]: ...


class CliLifecycleManager:
    """Coordinates CLI resolution, explicit path persistence, and version probing."""

    def __init__(
        self,
        *,
        data_root: Path | None = None,
        version_probe: _VersionProbe = _probe_cli_version,
    ) -> None:
        self._data_root = data_root
        self._version_probe = version_probe
        self.jobs: dict[str, CliJob] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    @property
    def data_root(self) -> Path:
        return self._data_root if self._data_root is not None else DataRootLayout.current().root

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
        if path:
            await asyncio.to_thread(validate_explicit_cli_path, path)
        repo = SystemSettingRepository(db)
        if path:
            await repo.upsert(spec.setting_path_key, path)
        else:
            await repo.delete(spec.setting_path_key)
        await db.commit()

    async def get_engine_status(
        self,
        engine_kind: str,
        *,
        explicit_path: str | None = None,
    ) -> CliEngineStatus:
        spec = get_engine_cli_spec(engine_kind)
        resolved = await asyncio.to_thread(
            resolve_cli_executable,
            engine_kind,
            explicit_path=explicit_path,
            data_root=self.data_root,
        )
        version: str | None = None
        if resolved.executable_path:
            version = await self._version_probe(resolved.executable_path, spec.version_args, engine_kind=engine_kind)
        return CliEngineStatus(
            engine_kind=engine_kind,
            display_name=spec.display_name,
            installed=resolved.executable_path is not None,
            resolved_path=resolved.executable_path,
            real_path=resolved.real_path,
            resolved_source=resolved.source,
            explicit_path=(explicit_path or "").strip() or None,
            version=version,
            manual_install_hint=spec.manual_install_hint,
            can_install=supports_install(engine_kind) and resolved.source != "explicit",
            job=self.jobs.get(engine_kind),
            node_available=await asyncio.to_thread(
                lambda: shutil.which("node", path=build_agent_cli_env().get("PATH")) is not None
            )
            if engine_kind == "pi"
            else None,
        )

    async def get_all_statuses(self, *, explicit_paths: Mapping[str, str] | None = None) -> list[CliEngineStatus]:
        overrides = explicit_paths or {}
        tasks = [
            self.get_engine_status(engine_kind, explicit_path=overrides.get(engine_kind))
            for engine_kind in MANAGED_ENGINE_KINDS
        ]
        return list(await asyncio.gather(*tasks))

    def start_job(self, engine: str, action: Literal["install", "update"]) -> CliJob | None:
        # No await between checking and registering on the application event loop.
        if not supports_install(engine):
            raise ValueError(engine)
        if (current := self._tasks.get(engine)) and not current.done():
            return None
        job = CliJob(action)
        self.jobs[engine] = job
        self._tasks[engine] = asyncio.create_task(install_cli(DataRootLayout(self.data_root), engine, job))
        return job

    async def cancel_job(self, engine: str, job_id: str) -> CliJob | None:
        job = self.jobs.get(engine)
        if not job or job.id != job_id:
            return None
        task = self._tasks[engine]
        if job.phase in {"download", "install", "verify"} and not task.cancelling():
            task.cancel()
        await asyncio.gather(asyncio.shield(task), return_exceptions=True)
        if task.cancelled():  # Cancelled before its first event loop turn.
            job.phase = "cancelled"
        return job

    async def shutdown(self) -> None:
        await asyncio.gather(*(self.cancel_job(kind, job.id) for kind, job in self.jobs.items()))
        self._tasks.clear()
        self.jobs.clear()


def get_explicit_cli_paths_from_settings(settings: Mapping[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for engine_kind, spec in CLI_ENGINE_SPECS.items():
        val = (settings.get(spec.setting_path_key) or "").strip()
        if val:
            out[engine_kind] = val
    return out


_default_cli_manager: CliLifecycleManager | None = None


def get_cli_lifecycle_manager() -> CliLifecycleManager:
    global _default_cli_manager
    if _default_cli_manager is None:
        _default_cli_manager = CliLifecycleManager()
    return _default_cli_manager


def set_cli_lifecycle_manager(manager: CliLifecycleManager | None) -> None:
    global _default_cli_manager
    _default_cli_manager = manager


__all__ = [
    "CliEngineStatus",
    "CliLifecycleManager",
    "get_cli_lifecycle_manager",
    "get_explicit_cli_paths_from_settings",
    "set_cli_lifecycle_manager",
]
