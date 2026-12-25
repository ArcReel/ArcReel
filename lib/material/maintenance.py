"""远端素材的后台维护：启动时结算中断的正式提交，之后定期重试删除待删除的正式对象，并按小时重算各项目的对象引用、
回收失去全部引用的对象、清理闲置的本地工作文件。"""

import asyncio
import contextlib
import logging
import time
from datetime import timedelta
from pathlib import Path

from lib.db.engine import AsyncSessionFactory
from lib.material.external_image_supply import sweep_external_image_leases
from lib.material.formal_objects import recover_formal_commits, retain_formal_objects, sweep_formal_objects
from lib.material.global_library import cleanup_global_work_files
from lib.material.work_files import DEFAULT_MIN_IDLE, cleanup_work_cache

logger = logging.getLogger(__name__)

INITIAL_SWEEP_DELAY_SECONDS = 60.0
SWEEP_INTERVAL_SECONDS = 300.0
CACHE_CLEANUP_INTERVAL = timedelta(hours=1)


class MaterialMaintenance:
    def __init__(
        self,
        session_factory: AsyncSessionFactory,
        projects_dir: Path,
        deleted_projects_dir: Path | None = None,
        data_root: Path | None = None,
        *,
        initial_delay: float = INITIAL_SWEEP_DELAY_SECONDS,
        sweep_interval: float = SWEEP_INTERVAL_SECONDS,
        cache_cleanup_interval: timedelta = CACHE_CLEANUP_INTERVAL,
    ) -> None:
        self._session_factory = session_factory
        self._projects_dir = projects_dir
        self._deleted_projects_dir = deleted_projects_dir
        self._data_root = data_root
        self._initial_delay = max(0.0, initial_delay)
        self._sweep_interval = sweep_interval
        self._cache_cleanup_interval = cache_cleanup_interval
        self._task: asyncio.Task[None] | None = None

    async def _loop(self) -> None:
        if self._initial_delay > 0:
            await asyncio.sleep(self._initial_delay)
        try:
            await recover_formal_commits(self._session_factory)
        except Exception:
            logger.warning("结算中断的正式提交失败", exc_info=True)
        last_cleanup: float | None = None
        cleanup_interval_seconds = self._cache_cleanup_interval.total_seconds()
        while True:
            try:
                await sweep_formal_objects(self._session_factory)
            except Exception:
                logger.warning("重试删除正式素材对象失败，等下一轮", exc_info=True)
            try:
                await sweep_external_image_leases(self._session_factory, data_root=self._data_root)
            except Exception:
                logger.warning("清理外部取图租约失败，等下一轮", exc_info=True)
            now = time.monotonic()
            if last_cleanup is None or now - last_cleanup >= cleanup_interval_seconds:
                last_cleanup = now
                try:
                    await retain_formal_objects(
                        self._projects_dir, self._deleted_projects_dir, session_factory=self._session_factory
                    )
                except Exception:
                    logger.warning("重算正式对象引用失败，等下一轮", exc_info=True)
                try:
                    await cleanup_work_cache(
                        self._projects_dir, min_idle=DEFAULT_MIN_IDLE, session_factory=self._session_factory
                    )
                    if self._data_root is not None:
                        await cleanup_global_work_files(
                            self._data_root, min_idle=DEFAULT_MIN_IDLE, session_factory=self._session_factory
                        )
                except Exception:
                    logger.warning("清理远端素材工作文件失败，等下一轮", exc_info=True)
            await asyncio.sleep(self._sweep_interval)

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._loop(), name="material-maintenance")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None


def start_material_maintenance(
    session_factory: AsyncSessionFactory,
    projects_dir: Path,
    deleted_projects_dir: Path | None = None,
    data_root: Path | None = None,
    *,
    initial_delay: float = INITIAL_SWEEP_DELAY_SECONDS,
    sweep_interval: float = SWEEP_INTERVAL_SECONDS,
    cache_cleanup_interval: timedelta = CACHE_CLEANUP_INTERVAL,
) -> MaterialMaintenance:
    """``data_root`` 给出时一并清理全局资产库里远端图片的闲置工作文件。"""
    maintenance = MaterialMaintenance(
        session_factory,
        projects_dir,
        deleted_projects_dir,
        data_root,
        initial_delay=initial_delay,
        sweep_interval=sweep_interval,
        cache_cleanup_interval=cache_cleanup_interval,
    )
    maintenance.start()
    return maintenance


__all__ = [
    "CACHE_CLEANUP_INTERVAL",
    "INITIAL_SWEEP_DELAY_SECONDS",
    "SWEEP_INTERVAL_SECONDS",
    "MaterialMaintenance",
    "start_material_maintenance",
]
