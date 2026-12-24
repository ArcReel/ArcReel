"""官方同步：从目录数据仓库取回更新的数据集，整批应用到目录查询（ADR 0013）。

应用启动时检查一次，之后每天一次。只经 raw 地址抓取，复用市场的 GitHub raw 代理前缀与抓取工具（只接受 https、
限制体积与耗时），请求不带实例标识。清单文件的数据集版本比本地官方数据新时才取数据文件，核对哈希、整份读入后
存进官方同步表并装入目录查询；整份无法解析或抓取失败时这一次作废，本地目录不变，等下一轮。

停止跟随官方的条目由目录合成跳过（用户副本照旧替换官方条目）；上游删除的条目保留本地最后一个版本；内置供应商的
供应商模型清单整份取新数据。官方数据收录了用户添加的同名模型时，目录查询改用官方版本，只保留启用状态。

装入新数据后调用 ``on_applied``：按目录数据构造、随实例缓存的东西由调用方在这里失效（应用启动时由 ``server.app``
注入）。数据集未变化或这一次作废时不调用。
"""

import asyncio
import contextlib
import json
import logging
import os
import threading
from collections.abc import Awaitable, Callable, Generator
from dataclasses import dataclass, replace
from datetime import UTC, datetime

import httpx2
from sqlalchemy.ext.asyncio import AsyncSession

from arcreel_catalog_core import (
    CATALOG_FILENAME,
    MANIFEST_FILENAME,
    CatalogData,
    dump_entry,
    load_catalog,
    parse_catalog,
    parse_dataset_version,
    parse_manifest,
)
from arcreel_market_core.market.fetch import MarketPayloadTooLargeError, MarketTransportError, fetch_bytes
from lib.catalog import query as catalog
from lib.catalog.composition import retain_entries
from lib.config.repository import SystemSettingRepository
from lib.db.base import utc_now
from lib.db.engine import AsyncSessionFactory
from lib.db.models.catalog_official_sync import CatalogOfficialSync
from lib.infra.httpx_shared import get_http_client
from lib.infra.task_cancel import raise_if_cancel_absorbed
from lib.market.sources import PROXY_PREFIX_SETTING

logger = logging.getLogger(__name__)

_REPO_RAW = "https://raw.githubusercontent.com/ArcReel/arcreel-catalog/main"
MANIFEST_URL = f"{_REPO_RAW}/{MANIFEST_FILENAME}"
CATALOG_URL = f"{_REPO_RAW}/{CATALOG_FILENAME}"

SYNC_INTERVAL_SECONDS = 24 * 60 * 60
_MANIFEST_MAX_BYTES = 64 * 1024
_CATALOG_MAX_BYTES = 8 * 1024 * 1024
_FETCH_DEADLINE_SECONDS = 60.0
_ERROR_MAX_CHARS = 1000
_ROW_ID = 1


@dataclass(frozen=True)
class SyncStatus:
    """供系统诊断信息读取的同步状态。"""

    last_success_at: datetime | None = None
    last_error: str | None = None


class OfficialSyncState:
    """Owns official catalog sync status for one runtime lifecycle."""

    def __init__(self, status: SyncStatus | None = None) -> None:
        self._lock = threading.RLock()
        self._status: SyncStatus = status if status is not None else SyncStatus()

    def get(self) -> SyncStatus:
        with self._lock:
            return self._status

    def set(self, status: SyncStatus) -> None:
        with self._lock:
            self._status = status

    def set_error(self, error: str) -> None:
        with self._lock:
            self._status = replace(self._status, last_error=error)


from lib.infra.runtime_context import bind_runtime_containers, get_runtime_container, set_runtime_container

_OFFICIAL_SYNC_SLOT = "official_sync"


def get_official_sync_state() -> OfficialSyncState:
    """Return the active :class:`OfficialSyncState` container."""
    return get_runtime_container(_OFFICIAL_SYNC_SLOT, OfficialSyncState)


def set_official_sync_state(state: OfficialSyncState) -> OfficialSyncState:
    """Install *state* as the active official-sync state and return the previous one."""
    return set_runtime_container(_OFFICIAL_SYNC_SLOT, state, OfficialSyncState)


@contextlib.contextmanager
def bind_official_sync_state(state: OfficialSyncState | None = None) -> Generator[OfficialSyncState]:
    """Bind an isolated :class:`OfficialSyncState` for the duration of the block."""
    next_state = state if state is not None else OfficialSyncState()
    with bind_runtime_containers({_OFFICIAL_SYNC_SLOT: next_state}):
        yield next_state


def _status_of(row: CatalogOfficialSync) -> SyncStatus:
    at = row.last_success_at
    return SyncStatus(at.replace(tzinfo=UTC) if at is not None and at.tzinfo is None else at, row.last_error)


def sync_status() -> SyncStatus:
    return get_official_sync_state().get()


def _parse_stored(content: bytes) -> CatalogData:
    return parse_catalog(json.loads(content))


async def load_synced_data(session: AsyncSession) -> None:
    """应用启动时装入已存的同步数据与同步状态。存的数据读不进来时按没有同步数据处理，等下一轮同步。"""
    row = await session.get(CatalogOfficialSync, _ROW_ID)
    if row is None:
        return
    get_official_sync_state().set(_status_of(row))
    if row.catalog is None:
        return
    try:
        data = await asyncio.to_thread(_parse_stored, row.catalog)
    except ValueError:
        logger.warning("已存的官方同步数据无法读入，暂用出厂快照", exc_info=True)
        return
    factory = await asyncio.to_thread(catalog.factory_snapshot)
    missing = factory.builtin_providers.keys() - data.builtin_providers.keys()
    if missing:
        logger.warning("已存的官方同步数据缺少内置供应商 %s，暂用出厂快照", sorted(missing))
        return
    catalog.install_synced_data(data)


def _with_retained(
    manifest: bytes, content: bytes, current: CatalogData, required_providers: frozenset[str]
) -> tuple[CatalogData, bytes]:
    """读入新数据集（核对哈希、版本与内置供应商完整性），补上本地独有条目，返回装入用的数据与存库的内容。"""
    data = load_catalog(manifest, content)
    missing = required_providers - data.builtin_providers.keys()
    if missing:
        raise ValueError(f"同步数据缺少内置供应商：{sorted(missing)}")
    merged = retain_entries(data, current)
    if merged is data:
        return data, content
    raw = json.loads(content)
    raw["entries"].extend(dump_entry(entry) for entry in merged.entries[len(data.entries) :])
    return merged, json.dumps(raw, ensure_ascii=False).encode()


async def _fetch(client: httpx2.AsyncClient, url: str, max_bytes: int, proxy_prefix: str) -> bytes:
    response = await fetch_bytes(
        client, url, max_bytes=max_bytes, proxy_prefix=proxy_prefix, deadline_seconds=_FETCH_DEADLINE_SECONDS
    )
    raise_if_cancel_absorbed()
    if response.status_code == 304:
        raise MarketTransportError("HTTP 304 without If-None-Match")
    return response.content


async def _record(
    session_factory: AsyncSessionFactory, *, error: str | None, applied: tuple[str, bytes] | None = None
) -> None:
    async with session_factory() as session:
        row = await session.get(CatalogOfficialSync, _ROW_ID)
        if row is None:
            row = CatalogOfficialSync(id=_ROW_ID)
            session.add(row)
        if applied is not None:
            row.dataset_version, row.catalog = applied
        if error is None:
            row.last_success_at = utc_now()
        row.last_error = error
        await session.commit()
        get_official_sync_state().set(_status_of(row))


async def sync_once(
    session_factory: AsyncSessionFactory,
    http_client: Callable[[], httpx2.AsyncClient] = get_http_client,
    on_applied: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """检查一次：数据集版本比本地新时取回并整批应用，随后调用 ``on_applied``。失败只记下原因，本地目录不变。"""
    async with session_factory() as session:
        proxy_prefix = await SystemSettingRepository(session).get(PROXY_PREFIX_SETTING)
    try:
        manifest = await _fetch(http_client(), MANIFEST_URL, _MANIFEST_MAX_BYTES, proxy_prefix)
        version = parse_manifest(manifest).dataset_version
        current = await asyncio.to_thread(catalog.official_data)
        if parse_dataset_version(version) <= parse_dataset_version(current.dataset_version):
            await _record(session_factory, error=None)
            return
        required_providers = frozenset((await asyncio.to_thread(catalog.factory_snapshot)).builtin_providers)
        content = await _fetch(http_client(), CATALOG_URL, _CATALOG_MAX_BYTES, proxy_prefix)
        data, stored = await asyncio.to_thread(_with_retained, manifest, content, current, required_providers)
    except (MarketTransportError, MarketPayloadTooLargeError, ValueError) as exc:
        logger.info(
            "官方模型目录同步检查失败（%s）。本地内置模型仍可正常使用，系统将在下一轮重试。"
            "如无法访问 raw.githubusercontent.com，可在全局设置的「技能市场」中配置代理前缀。",
            exc,
        )
        await _record(session_factory, error=str(exc)[:_ERROR_MAX_CHARS] or type(exc).__name__)
        return
    await _record(session_factory, error=None, applied=(data.dataset_version, stored))
    catalog.install_synced_data(data)
    if on_applied is not None:
        await on_applied()
    logger.info("官方同步已应用数据集 %s", data.dataset_version)


async def _sync_loop(
    session_factory: AsyncSessionFactory,
    http_client: Callable[[], httpx2.AsyncClient],
    on_applied: Callable[[], Awaitable[None]] | None,
) -> None:
    while True:
        try:
            await sync_once(session_factory, http_client, on_applied)
        except Exception as exc:
            logger.warning("官方同步异常，等下一轮", exc_info=True)
            get_official_sync_state().set_error((str(exc) or type(exc).__name__)[:_ERROR_MAX_CHARS])
        # 抓取建立连接时，关停的取消可能被 anyio 吞掉、这一轮照常跑完；在这里生效，免得带着取消请求睡满一整天
        raise_if_cancel_absorbed()
        await asyncio.sleep(SYNC_INTERVAL_SECONDS)


def start_official_sync(
    session_factory: AsyncSessionFactory,
    http_client: Callable[[], httpx2.AsyncClient] = get_http_client,
    on_applied: Callable[[], Awaitable[None]] | None = None,
) -> asyncio.Task[None] | None:
    """立即检查一次，之后每天一次；每次装入新数据后调用 ``on_applied``。离线录制设 ARCREEL_SKIP_CATALOG_SYNC=1 跳过网络同步。"""
    if os.getenv("ARCREEL_SKIP_CATALOG_SYNC") == "1":
        logger.info("ARCREEL_SKIP_CATALOG_SYNC=1，跳过官方目录同步")
        return None
    return asyncio.get_running_loop().create_task(
        _sync_loop(session_factory, http_client, on_applied), name="catalog-official-sync"
    )


async def stop_official_sync(task: asyncio.Task[None] | None) -> None:
    """取消同步循环，等它连同被打断的数据库会话一起收尾完再返回。"""
    if task is None:
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
