"""远端内容版本的本地工作文件：按需取回、内容校验、并发协调、使用保护与未使用缓存清理（见 ADR 0021）。

远端内容版本在本地有两类工作文件，位置与本地版本一致，既有读取方因此不用区分存储位置：

- 版本快照位置（记录的 ``file``）；
- 资源被选中时的正式文件（如 ``characters/Alice.png``）。

两者都只是缓存：持久内容在对象存储里，清理后读取方经 :func:`ensure_work_file` 或
:func:`ensure_content_version_file` 取回。取回时按版本记录的摘要校验，同一文件的并发取回只下载一次；写入在版本锁内
复核记录仍未改变、文件仍不在，才安装到位，不会盖住并发提交写下的新正式文件。

使用中的工作文件经 :func:`hold_work_file` 登记，清理（:func:`cleanup_work_cache`）跳过它们，也跳过最近使用过的文件。
清理只删除远端已确认保存、且本地内容与记录摘要一致的工作文件，从不删除对象存储里的正式对象。
"""

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import sqlite3
import stat
import tempfile
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import AsyncGenerator, Callable, Generator, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from itertools import chain
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal
from weakref import WeakValueDictionary

from lib.artifacts.legacy_history_index import LegacyHistoryIndex
from lib.db.engine import AsyncSessionFactory, async_session_factory
from lib.db.repositories.object_storage_repo import ObjectStorageConnectionRepository, relocation_state_epoch
from lib.infra.api_errors import BadGatewayError, ConflictError
from lib.infra.async_thread import run_sync_transaction
from lib.infra.content_digest import FileDigestKey, file_digest_key, sha256_file
from lib.infra.data_root_layout import DataRootLayout, list_project_dirs
from lib.material.formal_objects import stored_object_keys
from lib.material.storage import (
    CONTENT_DIGEST,
    CONTENT_VERSION_ID,
    STORAGE,
    ContentVersion,
    LocalMaterialStorage,
    MediaLocator,
    ObjectLocator,
    normalize_project_media_path,
)
from lib.object_storage.client import ObjectStorageClient, ObjectStorageError
from lib.object_storage.connection import config_from_connection
from lib.project.asset_types import ASSET_SPECS
from lib.project.resource_paths import formal_resource_keys_for_path, resource_relative_path

if TYPE_CHECKING:
    from lib.artifacts.version_manager import VersionManager

logger = logging.getLogger(__name__)

DEFAULT_MIN_IDLE = timedelta(hours=24)


class MaterialFetchFailedError(BadGatewayError):
    """没能从对象存储取回远端内容版本，或取回的内容与记录的摘要不符。"""

    def __init__(self, reason: str) -> None:
        super().__init__("material_remote_fetch_failed", reason=reason)


class MaterialConnectionUnavailableError(ConflictError):
    """内容版本记下的对象存储连接已不存在或已指向另一个桶；不按新连接重新解释旧定位。"""

    def __init__(self) -> None:
        super().__init__("material_object_connection_unavailable")


_LEASE_GUARD = threading.Lock()
_LEASES: Counter[str] = Counter()
_LAST_USED: dict[str, float] = {}
_RELOCATING_CONNECTIONS: Counter[int] = Counter()


def mark_connection_relocating(connection_id: int) -> None:
    with _LEASE_GUARD:
        _RELOCATING_CONNECTIONS[connection_id] += 1


def unmark_connection_relocating(connection_id: int) -> None:
    with _LEASE_GUARD:
        _RELOCATING_CONNECTIONS[connection_id] -= 1
        if not _RELOCATING_CONNECTIONS[connection_id]:
            del _RELOCATING_CONNECTIONS[connection_id]


def is_connection_relocating_in_process(connection_id: int) -> bool:
    with _LEASE_GUARD:
        return connection_id in _RELOCATING_CONNECTIONS


def _lease_key(path: Path) -> str:
    """使用登记按真实路径记：登记方经 ``get_project_path`` 拿到的是真实路径，清理方枚举的是项目目录下的原路径，
    数据目录经过符号链接时两种写法不同，按真实路径比对才对得上。"""
    return os.path.realpath(path)


@contextmanager
def hold_work_file(path: Path) -> Generator[Path]:
    """登记 ``path`` 正在使用，期间清理不会删除它。可嵌套，线程安全。"""
    key = _lease_key(path)
    with _LEASE_GUARD:
        _LEASES[key] += 1
    try:
        yield path
    finally:
        with _LEASE_GUARD:
            _LEASES[key] -= 1
            if _LEASES[key] <= 0:
                del _LEASES[key]
            _LAST_USED[key] = time.time()


@contextmanager
def hold_work_file_leases(paths: Iterable[Path]) -> Generator[None]:
    """在整组源文件观测期间登记使用，不取回已淘汰的缓存。"""
    with contextlib.ExitStack() as leases:
        for path in paths:
            leases.enter_context(hold_work_file(path))
        yield


def _in_use_or_recent(path: Path, stat_result: os.stat_result, idle_before: float) -> bool:
    """调用方持有使用登记锁。"""
    key = _lease_key(path)
    if _LEASES.get(key):
        return True
    last_used = _LAST_USED.get(key, 0.0)
    return max(stat_result.st_mtime, last_used) > idle_before


@dataclass(frozen=True)
class _WorkFile:
    path: str
    resource_type: str
    resource_id: str
    content_version_id: str
    digest: str
    stored: ObjectLocator
    formal: bool
    created_at: object = field(default=None, compare=False)
    source: Literal["version_history", "media_locator"] = "version_history"
    extension: str | None = None


def work_file_from_media_locator(locator: MediaLocator) -> _WorkFile:
    assert locator.stored is not None
    return _WorkFile(
        path=locator.path,
        resource_type="media_locator",
        resource_id=locator.path,
        content_version_id=locator.content_id,
        digest=locator.digest,
        stored=locator.stored,
        formal=True,
        created_at=locator.updated_at,
        source="media_locator",
        extension=locator.extension,
    )


def load_project_json(project_path: Path) -> dict[str, Any]:
    try:
        data = json.loads((project_path / "project.json").read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    return data if isinstance(data, dict) else {}


_ASSET_SHEET_FIELDS = {spec.bucket_key: spec.sheet_field for spec in ASSET_SPECS.values()}


def formal_path(
    project: Mapping[str, Any] | None,
    resource_type: str,
    resource_id: str,
    *,
    lookup_locator: Callable[[str], MediaLocator | bool | None] | None = None,
) -> str | None:
    """资源正式文件的项目内路径：资产以 project.json 的资产图字段为准（可能是 .jpg），其余取规范路径。"""
    sheet_field = _ASSET_SHEET_FIELDS.get(resource_type)
    if project is not None and sheet_field is not None:
        bucket = project.get(resource_type)
        entry = bucket.get(resource_id) if isinstance(bucket, dict) else None
        value = entry.get(sheet_field) if isinstance(entry, dict) else None
        if not isinstance(value, str) or not value:
            return None
        try:
            path = normalize_project_media_path(value)
        except ValueError:
            return None
    else:
        try:
            path = resource_relative_path(resource_type, resource_id)
        except ValueError:
            return None
    return None if lookup_locator and lookup_locator(path) else path


def archived_remote_files(history: dict) -> dict[str, _WorkFile]:
    return {item.path: item for item in remote_work_files(history, {})}


async def fetch_archived_file(item: _WorkFile) -> bytes:
    data = await fetch_object_content(item.stored)
    if (await asyncio.to_thread(hashlib.sha256, data)).hexdigest() != item.digest:
        raise MaterialFetchFailedError("content_mismatch")
    return data


def _work_files_from_rows(rows, project, lookup_locator=None):
    result: list[_WorkFile] = []
    for resource_type, resource_id, current, record in rows:
        stored = ObjectLocator.from_record(record.get(STORAGE))
        content_version_id, digest, file = (
            record.get(CONTENT_VERSION_ID),
            record.get(CONTENT_DIGEST),
            record.get("file"),
        )
        if stored is None or not isinstance(content_version_id, str) or not isinstance(digest, str):
            continue
        if isinstance(file, str):
            result.append(
                _WorkFile(
                    file,
                    resource_type,
                    resource_id,
                    content_version_id,
                    digest,
                    stored,
                    False,
                    record.get("created_at"),
                )
            )
        if current == record.get("version"):
            formal = formal_path(project, resource_type, resource_id, lookup_locator=lookup_locator)
            if formal is not None:
                result.append(
                    _WorkFile(
                        formal,
                        resource_type,
                        resource_id,
                        content_version_id,
                        digest,
                        stored,
                        True,
                        record.get("created_at"),
                    )
                )
    return result


_INDEX_GUARD = threading.Lock()
_SQLITE_SETTLED_AGE_NS = 2_000_000_000


type _SQLiteStat = tuple[FileDigestKey | None, FileDigestKey | None, FileDigestKey | None]


@dataclass(frozen=True, slots=True)
class _DigestIndexEntry:
    version: tuple[object, ...]
    index: dict[str, str]
    sqlite_stat: _SQLiteStat | None = None
    settled: bool = False


_INDEX_CACHE: dict[str, _DigestIndexEntry] = {}
_BATCH_DIGESTS_LOCAL = threading.local()


@dataclass(slots=True)
class _BatchDigestsScope:
    history: LegacyHistoryIndex | None
    depth: int = 0
    snapshot: Mapping[str, str] | None = None


def _batch_digests_scopes() -> dict[str, _BatchDigestsScope]:
    scopes = getattr(_BATCH_DIGESTS_LOCAL, "scopes", None)
    if scopes is None:
        scopes = {}
        _BATCH_DIGESTS_LOCAL.scopes = scopes
    return scopes


def invalidate_batch_remote_work_file_digests(project_path: Path) -> None:
    """在项目 SQLite 写入时立即作废当前线程的批量远端摘要快照，避免同线程后续读取看到旧快照。"""
    scopes = getattr(_BATCH_DIGESTS_LOCAL, "scopes", None)
    if not scopes:
        return
    scope = scopes.get(os.path.realpath(project_path))
    if scope is not None:
        scope.snapshot = None


@contextmanager
def batch_remote_work_file_digests(project_path: Path, *, history: LegacyHistoryIndex | None = None) -> Generator[None]:
    """在单次只读扫描作用域内按需缓存远端工作文件摘要表，避免每个缺席文件重复加锁与查库。"""
    key = os.path.realpath(project_path)
    scopes = _batch_digests_scopes()
    scope = scopes.get(key)
    if scope is None:
        scope = _BatchDigestsScope(history=history)
        scopes[key] = scope
    scope.depth += 1
    try:
        yield
    finally:
        scope.depth -= 1
        if scope.depth == 0:
            scopes.pop(key, None)


def _file_version(path: Path) -> FileDigestKey | None:
    try:
        return file_digest_key(path.stat())
    except OSError:
        return None


def _sqlite_stat_settled(sqlite_stat: _SQLiteStat, now_ns: int) -> bool:
    # 仅在 POSIX 且 inode 非零时启用 settled stat 快路径，规避 Windows NTFS 对活跃句柄 stat 延迟刷新的风险。
    if os.name != "posix" or sqlite_stat[0] is None:
        return False
    for stamp in sqlite_stat:
        if stamp is not None:
            (_, inode, _, mtime), ctime = stamp
            if not inode or now_ns - max(mtime, ctime) <= _SQLITE_SETTLED_AGE_NS:
                return False
    return True


def remote_work_file_digests(project_path: Path, *, history: LegacyHistoryIndex | None = None) -> Mapping[str, str]:
    """项目中远端内容版本的全部工作文件（项目内相对路径 → 记录的内容摘要），不论本地是否在场。

    缓存随 SQLite 历史修订号或版本 JSON 文件标识更新。替换 project.json 也会使缓存失效。
    """
    project_path = Path(project_path)
    from lib.artifacts.formal_write import project_metadata_lock
    from lib.artifacts.sqlite_history import SQLiteHistory

    store = SQLiteHistory(project_path)
    if store.path.is_file():
        with project_metadata_lock(project_path, journal=False):
            return _cached_sqlite_work_file_digests(project_path, store)
    return _cached_work_file_digests(
        project_path, _file_version(project_path / "versions/versions.json"), history=history
    )


def _cached_sqlite_work_file_digests(project_path: Path, store: Any) -> Mapping[str, str]:
    from lib.artifacts.version_manager import VersionManager

    project_json = project_path / "project.json"
    project_stat = _file_version(project_json)
    wal_path = Path(f"{store.path}-wal")
    sqlite_stat = (_file_version(store.path), _file_version(wal_path), project_stat)
    key = os.path.realpath(project_path)
    with _INDEX_GUARD:
        cached = _INDEX_CACHE.get(key)
    if (
        cached is not None
        and cached.settled
        and cached.sqlite_stat == sqlite_stat
        and cached.version[1] == project_stat
    ):
        return cached.index
    with store.read_session():
        revision = store.revision()
        version = (revision, project_stat)
        if cached is not None and cached.version == version:
            index = cached.index
        else:
            index = {item.path: item.digest for item in _sqlite_work_files(VersionManager(project_path))}
    post_stat = (
        _file_version(store.path),
        _file_version(wal_path),
        _file_version(project_json),
    )
    settled = _sqlite_stat_settled(post_stat, time.time_ns())
    with _INDEX_GUARD:
        _INDEX_CACHE[key] = _DigestIndexEntry(version=version, index=index, sqlite_stat=post_stat, settled=settled)
    return index


def _cached_work_file_digests(
    project_path: Path, revision: object, *, history: LegacyHistoryIndex | None = None
) -> Mapping[str, str]:
    versions_file = project_path / "versions" / "versions.json"
    version = (
        revision,
        _file_version(project_path / "project.json"),
    )
    if version[0] is None:
        return {}
    key = os.path.realpath(project_path)
    with _INDEX_GUARD:
        cached = _INDEX_CACHE.get(key)
    if cached is not None and cached.version == version:
        return cached.index
    try:
        rows = (history or LegacyHistoryIndex()).remote_rows(versions_file)
        with contextlib.closing(rows) as stream:
            first = next(stream, None)
            files = (
                _work_files_from_rows(chain((first,), stream), load_project_json(project_path))
                if first is not None
                else ()
            )
            index = {item.path: item.digest for item in files}
    except OSError, ValueError:
        return {}
    with _INDEX_GUARD:
        _INDEX_CACHE[key] = _DigestIndexEntry(version=version, index=index)
    return index


def absent_work_file_digest(
    project_path: Path, relative_path: str, *, history: LegacyHistoryIndex | None = None
) -> str | None:
    """``relative_path`` 是远端内容版本的工作文件、而本地缓存不在时，返回记录的内容摘要。

    文件在本地（应照常读取并校验内容）或它不是远端内容版本的工作文件时返回 ``None``。
    """
    digest = _recorded_work_file_digest(project_path, relative_path, history=history)
    return digest if digest is not None and not (Path(project_path) / relative_path).exists() else None


def _recorded_work_file_digest(
    project_path: Path, relative_path: str, *, history: LegacyHistoryIndex | None = None
) -> str | None:
    path = PurePosixPath(relative_path)
    scope = _batch_digests_scopes().get(os.path.realpath(project_path))
    if scope is not None:
        if scope.snapshot is None:
            scope.snapshot = remote_work_file_digests(project_path, history=history or scope.history)
        return scope.snapshot.get(path.as_posix())
    return remote_work_file_digests(project_path, history=history).get(path.as_posix())


def _owning_project(path: Path) -> Path | None:
    for parent in path.parents:
        if (parent / "project.json").is_file():
            return parent
    return None


def _recorded_digest_at(path: Path) -> str | None:
    absolute = Path(os.path.abspath(path))
    project_path = _owning_project(absolute)
    if project_path is None:
        return None
    return _recorded_work_file_digest(project_path, absolute.relative_to(project_path).as_posix())


def material_file_present(path: Path) -> bool:
    """图片文件是否在场：本地有普通文件，或它是缓存已清理的远端内容版本工作文件（正式素材仍在对象存储）。

    只回答在场；要读字节的调用方先经 :func:`local_work_files` 取回。
    """
    if path.is_file():
        return True
    digest = _recorded_digest_at(path)
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except FileNotFoundError, NotADirectoryError:
        return digest is not None


def material_file_digest(path: Path) -> str:
    """图片文件的内容摘要：文件在本地时按字节计算（照常校验）；它是缓存已清理的远端内容版本工作文件时
    取版本记录里的摘要，不因缓存缺失而视为正式素材缺失。

    Raises:
        FileNotFoundError: 文件不在本地，且不是远端内容版本的工作文件。
    """
    try:
        return sha256_file(path)
    except FileNotFoundError:
        digest = _recorded_digest_at(path)
    try:
        return sha256_file(path)
    except FileNotFoundError:
        if digest is None or (path.exists() and not path.is_file()):
            raise
        return digest


def _locked_work_files(project_path: Path) -> list[_WorkFile]:
    from lib.artifacts.formal_write import project_metadata_lock
    from lib.artifacts.version_manager import VersionManager

    manager = VersionManager(project_path)
    if manager.sqlite.is_enabled():
        with project_metadata_lock(project_path, journal=False):
            return _sqlite_work_files(manager)
    with manager.locked_rows(remote_only=True) as data:
        return _work_files_from_rows(data, load_project_json(project_path))


def _sqlite_work_files(manager: VersionManager) -> list[_WorkFile]:
    with manager.sqlite.read_session():
        locators = manager.sqlite.list_media_locators()
        locator_paths = {locator.path for locator in locators}
        rows = manager.sqlite.rows(remote_only=True)
        with contextlib.closing(rows) as stream:
            first = next(stream, None)
            versioned = (
                _work_files_from_rows(
                    chain((first,), stream), load_project_json(manager.project_path), locator_paths.__contains__
                )
                if first is not None
                else []
            )
    return [*versioned, *(work_file_from_media_locator(locator) for locator in locators if locator.stored is not None)]


def _cleanup_candidates(project_path: Path) -> list[_WorkFile]:
    """SQLite 清理先枚举候选，让使用中的文件直接跳过；每次删除前由 _evict 持锁复核。"""
    from lib.artifacts.version_manager import VersionManager

    manager = VersionManager(project_path)
    if manager.sqlite.is_enabled():
        return _sqlite_work_files(manager)
    return _locked_work_files(project_path)


RemoteWorkFile = _WorkFile


def remote_work_files(versions: object, project: dict[str, Any]) -> list[RemoteWorkFile]:
    """``versions``（versions.json 内容）与 ``project``（project.json 内容）里所有远端内容版本的工作文件。

    纯函数：不读盘、不取锁。读取正在使用的项目时用 :func:`locked_remote_work_files`。
    """
    from lib.artifacts.version_manager import VersionManager

    return _work_files_from_rows(VersionManager._history_rows(versions) if isinstance(versions, dict) else (), project)


def locked_remote_work_files(project_path: Path) -> list[RemoteWorkFile]:
    """在版本锁内读取项目所有远端内容版本的工作文件。同步磁盘操作，异步调用方在工作线程里调用。"""
    return _locked_work_files(Path(project_path))


_SHEET_OWNERS_GUARD = threading.Lock()
_SHEET_OWNERS_CACHE_MAX = 256
_SHEET_OWNERS_CACHE: OrderedDict[str, tuple[FileDigestKey | None, dict[str, tuple[tuple[str, str], ...]]]] = (
    OrderedDict()
)


def _file_stat_settled(stamp: FileDigestKey | None, now_ns: int) -> bool:
    if os.name != "posix" or stamp is None:
        return False
    (_, inode, _, mtime), ctime = stamp
    return bool(inode) and now_ns - max(mtime, ctime) > _SQLITE_SETTLED_AGE_NS


def _project_asset_sheet_owners(project_path: Path) -> dict[str, tuple[tuple[str, str], ...]]:
    """构造 ``project.json`` 中资产正式图路径到 ``(bucket_key, resource_id)`` 的反查表，稳定文件按 stat 缓存。"""
    project_json = project_path / "project.json"
    pre_stat = _file_version(project_json)
    cache_key = os.path.realpath(project_path)
    if pre_stat is not None:
        with _SHEET_OWNERS_GUARD:
            cached = _SHEET_OWNERS_CACHE.get(cache_key)
            if cached is not None and cached[0] == pre_stat:
                _SHEET_OWNERS_CACHE.move_to_end(cache_key)
                return cached[1]
    project = load_project_json(project_path)
    owners: dict[str, list[tuple[str, str]]] = {}
    for bucket_key, sheet_field in _ASSET_SHEET_FIELDS.items():
        bucket = project.get(bucket_key)
        if not isinstance(bucket, dict):
            continue
        for resource_id, entry in bucket.items():
            if not isinstance(resource_id, str) or not isinstance(entry, dict):
                continue
            value = entry.get(sheet_field)
            if not isinstance(value, str) or not value:
                continue
            try:
                normalized = normalize_project_media_path(value)
            except ValueError:
                continue
            owners.setdefault(normalized, []).append((bucket_key, resource_id))
    result = {path: tuple(items) for path, items in owners.items()}
    post_stat = _file_version(project_json)
    if post_stat is not None and post_stat == pre_stat and _file_stat_settled(post_stat, time.time_ns()):
        with _SHEET_OWNERS_GUARD:
            _SHEET_OWNERS_CACHE[cache_key] = (post_stat, result)
            _SHEET_OWNERS_CACHE.move_to_end(cache_key)
            while len(_SHEET_OWNERS_CACHE) > _SHEET_OWNERS_CACHE_MAX:
                _SHEET_OWNERS_CACHE.popitem(last=False)
    return result


def _formal_keys_for_relative(
    relative: str, sheet_owners: Mapping[str, tuple[tuple[str, str], ...]]
) -> tuple[tuple[str, str], ...]:
    non_asset = formal_resource_keys_for_path(relative, exclude_types=_ASSET_SHEET_FIELDS)
    asset = sheet_owners.get(relative, ())
    if not asset:
        return non_asset
    if not non_asset:
        return asset
    return tuple(dict.fromkeys((*non_asset, *asset)))


def _pick_remote_work_file(
    relative: str,
    locator: MediaLocator | None,
    candidate_rows: Sequence[tuple[int, int, int, str, str, object, dict[str, Any]]],
) -> _WorkFile | None:
    """按与 :func:`_sqlite_work_files` 完全一致的优先顺序选出首个匹配 ``relative`` 的远端工作文件。"""
    versioned: list[tuple[int, int, int, _WorkFile]] = []
    for rid, position, is_formal, resource_type, resource_id, current, record in candidate_rows:
        stored = ObjectLocator.from_record(record.get(STORAGE))
        content_version_id, digest = record.get(CONTENT_VERSION_ID), record.get(CONTENT_DIGEST)
        if stored is None or not isinstance(content_version_id, str) or not isinstance(digest, str):
            continue
        if is_formal == 0:
            file_rel = record.get("file")
            if isinstance(file_rel, str) and file_rel == relative:
                versioned.append(
                    (
                        rid,
                        position,
                        0,
                        _WorkFile(
                            file_rel,
                            resource_type,
                            resource_id,
                            content_version_id,
                            digest,
                            stored,
                            False,
                            record.get("created_at"),
                        ),
                    )
                )
        elif current == record.get("version"):
            versioned.append(
                (
                    rid,
                    position,
                    1,
                    _WorkFile(
                        relative,
                        resource_type,
                        resource_id,
                        content_version_id,
                        digest,
                        stored,
                        True,
                        record.get("created_at"),
                    ),
                )
            )
    if versioned:
        return min(versioned, key=lambda item: (item[0], item[1], item[2]))[3]
    if locator is not None and locator.stored is not None:
        return work_file_from_media_locator(locator)
    return None


def _find_locked_remote_work_files(project_path: Path, relatives: Sequence[str]) -> dict[str, _WorkFile | None]:
    """在项目锁内按路径定向反查远端工作文件，SQLite 后端走索引而非全量扫描。"""
    from lib.artifacts.formal_write import project_metadata_lock
    from lib.artifacts.version_manager import VersionManager

    unique_rels = list(dict.fromkeys(relatives))
    if not unique_rels:
        return {}
    manager = VersionManager(project_path)
    if manager.sqlite.is_enabled():
        with project_metadata_lock(project_path, journal=False), manager.sqlite.read_session():
            sheet_owners = _project_asset_sheet_owners(project_path)
            queries = [(rel, _formal_keys_for_relative(rel, sheet_owners)) for rel in unique_rels]
            raw_results = manager.sqlite.lookup_remote_work_files(queries)
        return {
            rel: _pick_remote_work_file(rel, locator, rows)
            for rel, (locator, rows) in zip(unique_rels, raw_results, strict=True)
        }
    wanted = set(unique_rels)
    found: dict[str, _WorkFile | None] = dict.fromkeys(unique_rels, None)
    remaining = len(wanted)
    for work_file in _locked_work_files(project_path):
        if work_file.path in wanted and found[work_file.path] is None:
            found[work_file.path] = work_file
            remaining -= 1
            if remaining == 0:
                break
    return found


def find_remote_work_files(paths: Sequence[Path]) -> dict[Path, tuple[Path, RemoteWorkFile] | None]:
    """批量按路径反查远端工作文件：同项目路径共享单次项目锁、只读会话与 ``project.json`` 解析。"""
    results: dict[Path, tuple[Path, RemoteWorkFile] | None] = {}
    grouped: dict[Path, list[tuple[Path, str]]] = {}
    for path in paths:
        if path in results:
            continue
        absolute = Path(os.path.abspath(path))
        project_path = _owning_project(absolute)
        if project_path is None:
            results[path] = None
            continue
        grouped.setdefault(project_path, []).append((path, absolute.relative_to(project_path).as_posix()))
    for project_path in sorted(grouped):
        entries = grouped[project_path]
        matched = _find_locked_remote_work_files(project_path, [rel for _path, rel in entries])
        for path, rel in entries:
            work_file = matched.get(rel)
            results[path] = (project_path, work_file) if work_file is not None else None
    return results


def find_remote_work_file(path: Path) -> tuple[Path, RemoteWorkFile] | None:
    """按路径反查所属项目内的远端内容版本工作文件，不触发对象存储下载。

    若 ``path`` 指向某项目中已登记为远端内容版本的工作文件（无论本地缓存是否已清理），
    返回 ``(project_path, RemoteWorkFile)``；否则返回 ``None``。
    """
    absolute = Path(os.path.abspath(path))
    project_path = _owning_project(absolute)
    if project_path is None:
        return None
    relative = absolute.relative_to(project_path).as_posix()
    work_file = _find_locked_remote_work_files(project_path, (relative,)).get(relative)
    return (project_path, work_file) if work_file is not None else None


def _same_work_file(project_path: Path, work_file: _WorkFile, data: object) -> bool:
    """``data`` 是版本锁内读取的版本历史：工作文件仍对应同一个内容版本（正式文件仍是它被选中时的位置）。"""
    from lib.artifacts.sqlite_history import SQLiteHistory

    if work_file.formal and SQLiteHistory(project_path).get_media_locator(work_file.path) is not None:
        return False
    return work_file in _work_files_from_rows(data, load_project_json(project_path))


def _same_media_locator(project_path: Path, work_file: _WorkFile) -> bool:
    """在项目锁内复核无版本媒体定位表仍指向同一内容身份、摘要与远端对象。"""
    from lib.artifacts.sqlite_history import SQLiteHistory

    current = SQLiteHistory(project_path).get_media_locator(work_file.path)
    return (
        current is not None
        and current.stored == work_file.stored
        and current.content_id == work_file.content_version_id
        and current.digest == work_file.digest
    )


_FETCH_LOCKS: WeakValueDictionary[tuple[int, str], asyncio.Lock] = WeakValueDictionary()


def _fetch_lock(path: Path) -> asyncio.Lock:
    key = (id(asyncio.get_running_loop()), os.path.abspath(path))
    lock = _FETCH_LOCKS.get(key)
    if lock is None:
        lock = _FETCH_LOCKS[key] = asyncio.Lock()
    return lock


async def _download(stored: ObjectLocator, session_factory: AsyncSessionFactory) -> bytes:
    async with session_factory() as session:
        connection = await ObjectStorageConnectionRepository(session).get()
    if connection is None or connection.id != stored.connection_id or connection.bucket != stored.bucket:
        raise MaterialConnectionUnavailableError()
    try:
        return await ObjectStorageClient(config_from_connection(connection)).get_bytes(stored.key)
    except ObjectStorageError as exc:
        raise MaterialFetchFailedError(exc.kind) from exc


async def fetch_object_content(stored: ObjectLocator, *, session_factory: AsyncSessionFactory | None = None) -> bytes:
    """按记下的连接与桶取回正式对象的内容，不校验摘要；供项目之外的持有方（全局资产库）安装自己的工作文件。

    Raises:
        MaterialConnectionUnavailableError: 记录的连接已不存在或已换桶。
        MaterialFetchFailedError: 下载失败。
    """
    return await _download(stored, session_factory or async_session_factory)


def in_use_or_recent(path: Path, stat_result: os.stat_result, idle_before: float) -> bool:
    """工作文件此刻有使用登记，或在 ``idle_before`` 之后写入或用过；清理须跳过它。"""
    with _LEASE_GUARD:
        return _in_use_or_recent(path, stat_result, idle_before)


def evict_idle_work_file(
    path: Path, stat_result: os.stat_result, idle_before: float, connection_id: int | None = None
) -> tuple[int, int, int]:
    """调用方确认远端已存储且摘要一致后，原子复核使用登记并删除本地缓存。"""
    with _LEASE_GUARD:
        if connection_id in _RELOCATING_CONNECTIONS:
            return 0, 0, 0
        if _in_use_or_recent(path, stat_result, idle_before):
            return 0, 0, 1
        path.unlink()
        _LAST_USED.pop(_lease_key(path), None)
    return 1, stat_result.st_size, 0


def _install(project_path: Path, project_stat: os.stat_result, work_file: _WorkFile, data: bytes) -> None:
    """校验内容后在锁内安装工作文件；记录已变或文件已在时放弃，不覆盖。"""
    from lib.artifacts.formal_write import project_metadata_lock
    from lib.artifacts.version_manager import VersionManager
    from lib.project.deleted_projects import project_directory_move_lock

    if hashlib.sha256(data).hexdigest() != work_file.digest:
        raise MaterialFetchFailedError("content_mismatch")
    target = project_path / work_file.path
    fd, tmp_name = tempfile.mkstemp(prefix=".material-", suffix=".fetch", dir=project_path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        with contextlib.ExitStack() as locks:
            # Profile sync can take the metadata lock while holding the directory move lock.
            locks.enter_context(project_directory_move_lock(DataRootLayout.for_project_dir(project_path)))
            try:
                if not os.path.samestat(project_stat, project_path.stat()):
                    return
                locks.enter_context(project_metadata_lock(project_path, journal=False))
            except FileNotFoundError:
                return
            try:
                if not os.path.samestat(project_stat, project_path.stat()):
                    return
            except FileNotFoundError:
                return
            if work_file.source == "media_locator":
                current = _same_media_locator(project_path, work_file)
            else:
                history = locks.enter_context(VersionManager(project_path).locked_rows(remote_only=True))
                current = _same_work_file(project_path, work_file, history)
            if current and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(tmp, target)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


async def _fetch(
    project_path: Path,
    project_stat: os.stat_result,
    work_file: _WorkFile,
    session_factory: AsyncSessionFactory,
) -> None:
    target = project_path / work_file.path
    async with _fetch_lock(target):
        if await asyncio.to_thread(target.is_file):
            return
        data = await _download(work_file.stored, session_factory)
        await run_sync_transaction(_install, project_path, project_stat, work_file, data)


def _require_same_project(project_path: Path, project_stat: os.stat_result) -> None:
    if not os.path.samestat(project_stat, project_path.stat()):
        raise FileNotFoundError(project_path)


def _fetch_candidate(project_path: Path, project_stat: os.stat_result, relative: str) -> _WorkFile | None:
    try:
        candidate = _find_locked_remote_work_files(project_path, (relative,)).get(relative)
    except sqlite3.Error:
        _require_same_project(project_path, project_stat)
        raise
    _require_same_project(project_path, project_stat)
    return candidate


async def ensure_work_file(
    project_path: Path,
    relative_path: str,
    *,
    session_factory: AsyncSessionFactory | None = None,
    follow_replacement: bool = False,
) -> bool:
    """``relative_path`` 是远端内容版本的工作文件且不在本地时，从对象存储取回。

    返回是否做了取回（文件已在、或不是远端内容版本的工作文件时返回 ``False``，调用方照原有逻辑处理）。
    按当前路径预览时，follow_replacement 允许在旧对象缺失后按同项目的新定位再取一次。

    Raises:
        MaterialConnectionUnavailableError: 记录的连接已不存在或已换桶。
        MaterialFetchFailedError: 下载失败或内容与摘要不符。
    """
    project_path = Path(project_path)
    normalized_rel = PurePosixPath(relative_path).as_posix()
    if await asyncio.to_thread((project_path / normalized_rel).is_file):
        return False
    try:
        project_stat = await asyncio.to_thread(project_path.stat)
    except FileNotFoundError:
        return False
    work_file = await asyncio.to_thread(_fetch_candidate, project_path, project_stat, normalized_rel)
    if work_file is None:
        return False
    session_factory = session_factory or async_session_factory
    try:
        await _fetch(project_path, project_stat, work_file, session_factory)
    except MaterialFetchFailedError as exc:
        if not follow_replacement or work_file.source != "media_locator" or exc.params["reason"] != "not_found":
            raise
        current = await asyncio.to_thread(_fetch_candidate, project_path, project_stat, normalized_rel)
        if current == work_file:
            raise
        if current is not None:
            await _fetch(project_path, project_stat, current, session_factory)
    await asyncio.to_thread(_require_same_project, project_path, project_stat)
    return True


async def ensure_content_version_file(
    project_path: Path,
    content_version: ContentVersion,
    *,
    session_factory: AsyncSessionFactory | None = None,
    missing_media: bool = False,
) -> Path:
    """返回内容版本校验过的本地文件（版本快照位置）；远端内容版本的工作文件不在时先取回。

    已知版本缺实测值时传入 ``missing_media``，即使此前已通过普通文件接口取回快照也能补测。

    Raises:
        MaterialConnectionUnavailableError, MaterialFetchFailedError: 远端取回失败。
        FileNotFoundError, VersionSnapshotCorruptedError: 同 :meth:`LocalMaterialStorage.open`。
    """
    from lib.artifacts.version_manager import VersionManager
    from lib.artifacts.version_media import MEDIA_KINDS

    project_path = Path(project_path)
    fetched = False
    if content_version.stored is not None:
        fetched = await ensure_work_file(project_path, content_version.locator.path, session_factory=session_factory)
    if (fetched or missing_media) and content_version.material.resource_type in MEDIA_KINDS:
        path = project_path / content_version.locator.path
        async with _fetch_lock(path):
            with hold_work_file(path):
                await run_sync_transaction(VersionManager(project_path).backfill_media, content_version)
    return await asyncio.to_thread(LocalMaterialStorage(project_path).open, content_version)


_HELD_FETCH_CONCURRENCY = 4


@asynccontextmanager
async def held_work_files(
    project_path: Path,
    relative_paths: Iterable[str],
    *,
    session_factory: AsyncSessionFactory | None = None,
) -> AsyncGenerator[None]:
    """成批确保工作文件在场，并在这段上下文里登记使用，清理不会删除它们。

    先登记再取回，取回与读取之间不会被清理插队。``relative_paths`` 里不是远端内容版本工作文件的路径照常登记、
    不取回。任何一个取回失败都抛出，不进入上下文。

    Raises:
        MaterialConnectionUnavailableError, MaterialFetchFailedError: 同 :func:`ensure_work_file`。
    """
    project_path = Path(project_path)
    paths = sorted(set(relative_paths))
    session_factory = session_factory or async_session_factory
    gate = asyncio.Semaphore(_HELD_FETCH_CONCURRENCY)

    async def _ensure(relative_path: str) -> None:
        async with gate:
            await ensure_work_file(project_path, relative_path, session_factory=session_factory)

    with contextlib.ExitStack() as stack:
        for relative_path in paths:
            stack.enter_context(hold_work_file(project_path / relative_path))
        fetches = [asyncio.create_task(_ensure(relative_path)) for relative_path in paths]
        try:
            await asyncio.gather(*fetches)
        except BaseException:
            for fetch in fetches:
                fetch.cancel()
            await asyncio.gather(*fetches, return_exceptions=True)
            raise
        yield


def _project_relative_paths(project_path: Path, paths: Iterable[Path | str]) -> list[str]:
    """按真实路径换成项目内相对路径（去重保序，目录外的不在其列）。"""
    root = os.path.realpath(project_path)
    relative: list[str] = []
    for path in paths:
        absolute = os.path.realpath(project_path / path)
        if absolute == root or os.path.commonpath([root, absolute]) != root:
            continue
        rel = Path(absolute).relative_to(root).as_posix()
        if rel not in relative:
            relative.append(rel)
    return relative


@asynccontextmanager
async def local_work_files(
    project_path: Path,
    paths: Iterable[Path | str],
    *,
    session_factory: AsyncSessionFactory | None = None,
) -> AsyncGenerator[None]:
    """要实际读取字节的一批项目文件：期间登记使用，缓存已清理的远端内容版本工作文件先取回并校验摘要。

    ``paths`` 是项目内相对路径或项目目录下的绝对路径；不是远端内容版本工作文件的路径原样放行，
    由调用方照原有逻辑读取。先登记使用再取回，取回后到读取前不会被清理。

    Raises:
        MaterialConnectionUnavailableError, MaterialFetchFailedError: 远端取回失败。
    """
    project_path = Path(project_path)
    relative = await asyncio.to_thread(_project_relative_paths, project_path, paths)
    async with held_work_files(project_path, relative, session_factory=session_factory):
        yield


@dataclass(frozen=True)
class CacheCleanupResult:
    removed: int
    freed_bytes: int
    kept_in_use: int


def _evict(project_path: Path, work_file: _WorkFile, idle_before: float) -> tuple[int, int, int]:
    """删除一个可清理的工作文件，返回 (删除数, 释放字节, 因使用中保留数)。"""
    from lib.artifacts.formal_write import project_metadata_lock
    from lib.artifacts.version_manager import VersionManager

    target = project_path / work_file.path
    try:
        if in_use_or_recent(target, target.stat(), idle_before):
            return 0, 0, 1
    except FileNotFoundError:
        return 0, 0, 0

    def evict_if_current(is_current: Callable[[], bool]) -> tuple[int, int, int]:
        if is_connection_relocating_in_process(work_file.stored.connection_id):
            return 0, 0, 0
        try:
            stat_result = target.stat()
        except OSError:
            return 0, 0, 0
        if in_use_or_recent(target, stat_result, idle_before):
            return 0, 0, 1
        if not is_current() or sha256_file(target) != work_file.digest:
            return 0, 0, 0
        return evict_idle_work_file(target, stat_result, idle_before, work_file.stored.connection_id)

    if work_file.source == "media_locator":
        with project_metadata_lock(project_path):
            return evict_if_current(lambda: _same_media_locator(project_path, work_file))
    with VersionManager(project_path).locked_rows(remote_only=True) as data:
        return evict_if_current(lambda: _same_work_file(project_path, work_file, data))


def _prune_missing_usage() -> None:
    """在锁外检查已删除的路径，保留扫描期间被重新使用的记录。"""
    with _LEASE_GUARD:
        snapshot = _LAST_USED.copy()
    for key, used in snapshot.items():
        try:
            os.stat(key)
        except FileNotFoundError, NotADirectoryError:
            with _LEASE_GUARD:
                if key not in _LEASES and _LAST_USED.get(key) == used:
                    del _LAST_USED[key]
        except OSError:
            continue


async def cleanup_work_cache(
    projects_dir: Path,
    *,
    min_idle: timedelta = DEFAULT_MIN_IDLE,
    session_factory: AsyncSessionFactory | None = None,
) -> CacheCleanupResult:
    """删除各项目中闲置超过 ``min_idle`` 的远端内容版本工作文件。

    只删除远端已确认保存（``stored``）、本地内容与摘要一致、此刻没有使用登记的文件；本地内容版本、
    正式对象与中转副本都不受影响。
    """
    session_factory = session_factory or async_session_factory
    idle_before = time.time() - min_idle.total_seconds()
    removed = freed = kept = 0
    await asyncio.to_thread(_prune_missing_usage)
    for project_path in await asyncio.to_thread(list_project_dirs, Path(projects_dir)):
        work_files = await asyncio.to_thread(_cleanup_candidates, project_path)
        if not work_files:
            continue
        epoch = relocation_state_epoch()
        async with session_factory() as session:
            stored = await stored_object_keys(session, {item.stored for item in work_files})
            active_conn = await ObjectStorageConnectionRepository(session).get()
        for work_file in work_files:
            if work_file.stored not in stored:
                continue
            if epoch != relocation_state_epoch():
                if not await asyncio.to_thread((project_path / work_file.path).exists):
                    continue
                epoch = relocation_state_epoch()
                async with session_factory() as session:
                    active_conn = await ObjectStorageConnectionRepository(session).get()
            if active_conn and active_conn.relocating and work_file.stored.connection_id == active_conn.id:
                continue
            count, size, in_use = await asyncio.to_thread(_evict, project_path, work_file, idle_before)
            removed += count
            freed += size
            kept += in_use
    if removed:
        logger.info("清理远端素材工作文件 %d 个，释放 %d 字节", removed, freed)
    return CacheCleanupResult(removed=removed, freed_bytes=freed, kept_in_use=kept)


__all__ = [
    "DEFAULT_MIN_IDLE",
    "CacheCleanupResult",
    "MaterialConnectionUnavailableError",
    "MaterialFetchFailedError",
    "RemoteWorkFile",
    "absent_work_file_digest",
    "batch_remote_work_file_digests",
    "cleanup_work_cache",
    "ensure_content_version_file",
    "ensure_work_file",
    "evict_idle_work_file",
    "fetch_object_content",
    "find_remote_work_file",
    "find_remote_work_files",
    "formal_path",
    "held_work_files",
    "hold_work_file",
    "hold_work_file_leases",
    "in_use_or_recent",
    "invalidate_batch_remote_work_file_digests",
    "load_project_json",
    "local_work_files",
    "locked_remote_work_files",
    "material_file_digest",
    "material_file_present",
    "remote_work_file_digests",
    "remote_work_files",
    "work_file_from_media_locator",
]
