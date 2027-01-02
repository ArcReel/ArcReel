"""Runtime Agent CLI status manager: host PATH / explicit path resolution and version probing."""

import asyncio
import logging
import os
import shutil
from collections import Counter, OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic
from typing import Literal, Protocol

from sqlalchemy import select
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
from lib.db.engine import AsyncSessionFactory
from lib.db.models.agent import Agent
from lib.infra.data_root_layout import DataRootLayout
from server.agent_runtime.cli_installer import CliJob, install_cli, prune_pi_releases, supports_install
from server.agent_runtime.cli_updates import CliUpdateChecker, CliUpdateInfo, CliUpdateStatus, compute_update_status
from server.agent_runtime.process_env import build_agent_cli_env

logger = logging.getLogger(__name__)

_VERSION_CACHE_MAX = 64
# An external upgrade can leave the wrapper or npm shim unchanged.
_VERSION_CACHE_TTL = 60
type _VersionCacheKey = tuple[str, str, int, int, tuple[str, ...]]


def _resolve_and_stat(
    engine_kind: str,
    *,
    explicit_path: str | None,
    data_root: Path,
) -> tuple[ResolvedCli, tuple[str, int, int] | None]:
    resolved = resolve_cli_executable(engine_kind, explicit_path=explicit_path, data_root=data_root)
    stat_path = resolved.real_path or resolved.executable_path
    if not stat_path:
        return resolved, None
    try:
        st = os.stat(stat_path)
    except OSError:
        return resolved, None
    return resolved, (stat_path, st.st_mtime_ns, st.st_size)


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
    latest_version: str | None = None
    update_status: CliUpdateStatus = "unknown"
    checked_at: str | None = None
    in_use: bool = False

    def with_update_info(self, info: CliUpdateInfo | None) -> CliEngineStatus:
        if not self.installed:
            return self
        return replace(
            self,
            latest_version=info.latest_version if info else None,
            checked_at=info.checked_at if info else None,
            update_status=compute_update_status(
                installed=self.installed, current_version=self.version, update_info=info
            ),
        )


async def _probe_cli_version(
    executable_path: str,
    version_args: tuple[str, ...],
    *,
    engine_kind: str,
) -> str | None:
    env = await asyncio.to_thread(build_agent_cli_env)
    # Drivers import this manager while loading the package.
    from server.agent_runtime.drivers.base import probe_cli_version

    return await probe_cli_version(executable_path, env, args=version_args, timeout_seconds=5.0, engine=engine_kind)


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
        update_checker: CliUpdateChecker | None = None,
    ) -> None:
        self._data_root = data_root
        self._version_probe = version_probe
        self._update_checker = update_checker or CliUpdateChecker()
        self.jobs: dict[str, CliJob] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._version_cache: OrderedDict[_VersionCacheKey, tuple[str, float]] = OrderedDict()
        self._version_generation: Counter[str] = Counter()

    def _invalidate_version_cache(self, engine_kind: str) -> None:
        self._version_generation[engine_kind] += 1
        for key in [k for k in self._version_cache if k[0] == engine_kind]:
            self._version_cache.pop(key, None)

    @property
    def data_root(self) -> Path:
        return self._data_root if self._data_root is not None else DataRootLayout.current().root

    async def set_explicit_path(self, spec: CliEngineSpec, path: str | None, db: AsyncSession) -> None:
        if path:
            await asyncio.to_thread(validate_explicit_cli_path, path)
        repo = SystemSettingRepository(db)
        if path:
            await repo.upsert(spec.setting_path_key, path)
        else:
            await repo.delete(spec.setting_path_key)
        await db.commit()
        self._invalidate_version_cache(spec.engine_kind)

    async def get_engine_status(
        self,
        engine_kind: str,
        *,
        explicit_path: str | None = None,
        in_use: bool = False,
        proxy_prefix: str = "",
    ) -> CliEngineStatus:
        spec = get_engine_cli_spec(engine_kind)
        resolved, stat_key = await asyncio.to_thread(
            _resolve_and_stat,
            engine_kind,
            explicit_path=explicit_path,
            data_root=self.data_root,
        )
        version: str | None = None
        if resolved.executable_path:
            cache_key: _VersionCacheKey | None = (
                (engine_kind, stat_key[0], stat_key[1], stat_key[2], spec.version_args)
                if stat_key is not None
                else None
            )
            cached = self._version_cache.get(cache_key) if cache_key is not None else None
            if cache_key is not None and cached and monotonic() < cached[1]:
                self._version_cache.move_to_end(cache_key)
                version = cached[0]
            else:
                generation = self._version_generation[engine_kind]
                version = await self._version_probe(
                    resolved.executable_path, spec.version_args, engine_kind=engine_kind
                )
                if version and cache_key is not None and generation == self._version_generation[engine_kind]:
                    self._version_cache[cache_key] = (version, monotonic() + _VERSION_CACHE_TTL)
                    self._version_cache.move_to_end(cache_key)
                    while len(self._version_cache) > _VERSION_CACHE_MAX:
                        self._version_cache.popitem(last=False)
        node_available = None
        if engine_kind == "pi" and resolved.source not in {"managed", "bundled"}:
            # A resolved npm shim may use a sibling node.exe outside PATH.
            node_available = bool(
                resolved.executable_path and resolved.executable_path.lower().endswith((".cmd", ".bat"))
            ) or await asyncio.to_thread(
                lambda: shutil.which("node", path=build_agent_cli_env().get("PATH")) is not None
            )
        status = CliEngineStatus(
            engine_kind=engine_kind,
            display_name=spec.display_name,
            installed=resolved.executable_path is not None,
            resolved_path=resolved.executable_path,
            real_path=resolved.real_path,
            resolved_source=resolved.source,
            explicit_path=(explicit_path or "").strip() or None,
            version=version,
            manual_install_hint=(
                spec.install_command
                if engine_kind == "codex" and (resolved.executable_path or "").lower().endswith((".cmd", ".bat"))
                else spec.manual_install_hint
            ),
            can_install=supports_install(engine_kind) and resolved.source != "explicit",
            job=self.jobs.get(engine_kind),
            in_use=in_use,
            node_available=node_available,
        )
        return status.with_update_info(self._update_checker.get_cached(engine_kind, proxy_prefix=proxy_prefix))

    async def get_all_statuses(
        self,
        *,
        explicit_paths: Mapping[str, str] | None = None,
        in_use_engines: AbstractSet[str] | None = None,
        proxy_prefix: str = "",
    ) -> list[CliEngineStatus]:
        overrides = explicit_paths or {}
        tasks = [
            self.get_engine_status(
                engine_kind,
                explicit_path=overrides.get(engine_kind),
                in_use=engine_kind in (in_use_engines or ()),
                proxy_prefix=proxy_prefix,
            )
            for engine_kind in MANAGED_ENGINE_KINDS
        ]
        return list(await asyncio.gather(*tasks))

    async def check_updates(
        self,
        *,
        explicit_paths: Mapping[str, str] | None = None,
        in_use_engines: AbstractSet[str] | None = None,
        force: bool = True,
        proxy_prefix: str = "",
    ) -> list[CliEngineStatus]:
        if force:
            for engine_kind in MANAGED_ENGINE_KINDS:
                self._invalidate_version_cache(engine_kind)
        statuses = await self.get_all_statuses(
            explicit_paths=explicit_paths, in_use_engines=in_use_engines, proxy_prefix=proxy_prefix
        )
        installed = [status.engine_kind for status in statuses if status.installed]
        updates = await self._update_checker.check_engines(installed, force=force, proxy_prefix=proxy_prefix)
        return [status.with_update_info(updates.get(status.engine_kind)) for status in statuses]

    def start_job(self, engine: str, action: Literal["install", "update"], *, proxy_prefix: str = "") -> CliJob | None:
        # No await between checking and registering on the application event loop.
        if not supports_install(engine):
            raise ValueError(engine)
        if (current := self._tasks.get(engine)) and not current.done():
            return None
        job = CliJob(action)
        self.jobs[engine] = job
        task = asyncio.create_task(install_cli(DataRootLayout(self.data_root), engine, job, proxy_prefix=proxy_prefix))
        task.add_done_callback(lambda _t, kind=engine: self._invalidate_version_cache(kind))
        self._tasks[engine] = task
        return job

    def add_job_done_callback(self, engine: str, callback: Callable[[], None]) -> None:
        """Invoke ``callback`` once the active install/update task for ``engine`` completes."""
        task = self._tasks.get(engine)
        if task is None:
            return
        if task.done():
            callback()
        else:
            task.add_done_callback(lambda _t: callback())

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


async def cleanup_windows_pi(layout: DataRootLayout, session_factory: AsyncSessionFactory) -> None:
    """A cleanup failure must never prevent normal server shutdown."""
    try:
        if not await asyncio.to_thread((layout.managed_cli_dir / "pi/current").is_file):
            return
        async with session_factory() as db:
            settings = await SystemSettingRepository(db).get_prefixed("agent_cli_path_")
            paths = await db.scalars(select(Agent.cli_path).where(Agent.cli_path.is_not(None)))
            configured = [*settings.values(), *(path for path in paths if path)]
        configured.extend(os.environ.get(spec.env_path_var, "") for spec in CLI_ENGINE_SPECS.values())
        await asyncio.to_thread(prune_pi_releases, layout, configured)
    except Exception:
        logger.warning("Skipping Windows Pi release cleanup", exc_info=True)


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


__all__ = [
    "CliEngineStatus",
    "CliLifecycleManager",
    "cleanup_windows_pi",
    "get_cli_lifecycle_manager",
    "get_explicit_cli_paths_from_settings",
]
