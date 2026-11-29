"""项目媒体的统一存储定位查询、枚举与无版本媒体正式提交接缝（见 ``docs/adr/0132``）。

版本化媒体以项目 SQLite 的版本历史表为唯一权威，无版本项目媒体以独立 ``media_locator`` 表为唯一权威，
两者互不重叠。本模块对外提供两类接口：

- 统一只读视图（:func:`get_project_media`、:func:`list_project_media`）与无版本定位查询
  （:func:`get_unversioned_media_locator`、:func:`list_unversioned_media_locators`、
  :func:`project_media_path_occupied`）；
- 无版本媒体的正式提交、移除与路径迁移原语（:func:`commit_unversioned_media_file`、
  :func:`commit_unversioned_media_bytes`、:func:`save_unversioned_media`、
  :func:`remove_unversioned_media`、:func:`relocate_unversioned_media`），统一接入
  :func:`lib.material.formal_objects.formal_commit`、项目锁与项目写入日志回滚。
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lib.artifacts.formal_write import formal_write_transaction, project_metadata_lock
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.artifacts.version_manager import VersionManager
from lib.infra.async_thread import run_sync_transaction
from lib.infra.content_digest import sha256_file
from lib.infra.json_io import atomic_write_bytes
from lib.infra.path_safety import safe_join
from lib.infra.project_write_journal import track_write
from lib.material.formal_objects import NewContentTarget, formal_commit
from lib.material.storage import (
    CONTENT_DIGEST,
    CONTENT_VERSION_ID,
    STORAGE,
    MediaLocator,
    ObjectLocator,
    PersistedContent,
    ProjectMediaEntry,
    active_new_content_storage,
    normalize_media_extension,
    normalize_project_media_path,
)
from lib.material.work_files import formal_path, load_project_json

MediaAuthoritySource = Literal["all", "version_history", "media_locator"]


def _safe_project_target(project_path: Path, normalized_rel: str) -> Path:
    root = Path(project_path)
    safe_join(root, normalized_rel)
    current = root
    for part in PurePosixPath(normalized_rel).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"project media path cannot traverse or target a symlink: {normalized_rel}")
    return root / normalized_rel


def _ensure_sqlite_history_ready(project_path: Path) -> SQLiteHistory:
    store = SQLiteHistory(project_path)
    if store.is_enabled():
        return store
    legacy_versions = Path(project_path) / "versions" / "versions.json"
    if legacy_versions.exists():
        raise ValueError("project must migrate versions.json to history.sqlite3 before writing media locators")
    store.create({})
    return store


def _safe_normalized_ext(path: str) -> str:
    suffix = PurePosixPath(path).suffix
    if not suffix:
        return ""
    try:
        return normalize_media_extension(suffix)
    except ValueError:
        return suffix.lower()


def _entries_from_version_rows(
    rows: Iterable[tuple[str, str, object, dict[str, object]]],
    project: dict[str, object],
    *,
    remote_only: bool,
    include_snapshots: bool,
) -> list[ProjectMediaEntry]:
    entries: list[ProjectMediaEntry] = []
    for resource_type, resource_id, current_version, record in rows:
        stored = ObjectLocator.from_record(record.get(STORAGE))
        if remote_only and stored is None:
            continue
        raw_content_id = record.get(CONTENT_VERSION_ID)
        content_id = raw_content_id if isinstance(raw_content_id, str) else None
        raw_digest = record.get(CONTENT_DIGEST)
        digest = raw_digest if isinstance(raw_digest, str) else None
        raw_version = record.get("version")
        version_num = raw_version if type(raw_version) is int else None
        created_at = record.get("created_at")
        file_rel = record.get("file")
        if include_snapshots and isinstance(file_rel, str) and file_rel:
            entries.append(
                ProjectMediaEntry(
                    path=file_rel,
                    source="version_history",
                    content_id=content_id,
                    digest=digest,
                    extension=_safe_normalized_ext(file_rel),
                    stored=stored,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    version=version_num,
                    formal=False,
                    updated_at=created_at,
                )
            )
        if version_num is not None and current_version == version_num:
            formal_rel = formal_path(project, resource_type, resource_id)
            if formal_rel is not None:
                entries.append(
                    ProjectMediaEntry(
                        path=formal_rel,
                        source="version_history",
                        content_id=content_id,
                        digest=digest,
                        extension=_safe_normalized_ext(formal_rel),
                        stored=stored,
                        resource_type=resource_type,
                        resource_id=resource_id,
                        version=version_num,
                        formal=True,
                        updated_at=created_at,
                    )
                )
    return entries


def _entry_from_media_locator(locator: MediaLocator) -> ProjectMediaEntry:
    return ProjectMediaEntry(
        path=locator.path,
        source="media_locator",
        content_id=locator.content_id,
        digest=locator.digest,
        extension=locator.extension,
        stored=locator.stored,
        formal=True,
        updated_at=locator.updated_at,
    )


def get_unversioned_media_locator(project_path: Path, relative_path: str) -> MediaLocator | None:
    """按项目内规范相对路径查询单条无版本媒体存储定位；不触发远端访问。"""
    return SQLiteHistory(Path(project_path)).get_media_locator(relative_path)


def list_unversioned_media_locators(
    project_path: Path, *, remote_only: bool = False, prefix: str | None = None
) -> list[MediaLocator]:
    """枚举项目无版本媒体存储定位表中的记录；不触发远端访问。"""
    return SQLiteHistory(Path(project_path)).list_media_locators(remote_only=remote_only, prefix=prefix)


def project_media_path_occupied(project_path: Path, relative_path: str) -> bool:
    """同时核对逻辑媒体定位表与磁盘路径是否已被占用，避免清理远端缓存后发生路径碰撞。"""
    root = Path(project_path)
    normalized = normalize_project_media_path(relative_path)
    safe_join(root, normalized)
    if os.path.lexists(root / normalized):
        return True
    return SQLiteHistory(root).get_media_locator(normalized) is not None


def list_project_media(
    project_path: Path,
    *,
    remote_only: bool = False,
    include_snapshots: bool = True,
    source: MediaAuthoritySource = "all",
) -> list[ProjectMediaEntry]:
    """统一枚举项目内的版本化与无版本媒体定位（双权威互不重叠），不访问对象存储。"""
    root = Path(project_path)
    entries: list[ProjectMediaEntry] = []
    if source in ("all", "version_history"):
        project = load_project_json(root)
        manager = VersionManager(root)
        if manager.sqlite.is_enabled():
            entries.extend(
                _entries_from_version_rows(
                    manager.sqlite.rows(remote_only=remote_only),
                    project,
                    remote_only=remote_only,
                    include_snapshots=include_snapshots,
                )
            )
        else:
            with manager.locked_rows(remote_only=remote_only) as rows:
                entries.extend(
                    _entries_from_version_rows(
                        rows,
                        project,
                        remote_only=remote_only,
                        include_snapshots=include_snapshots,
                    )
                )
    if source in ("all", "media_locator"):
        locators = SQLiteHistory(root).list_media_locators(remote_only=remote_only)
        entries.extend(_entry_from_media_locator(locator) for locator in locators)
    return sorted(entries, key=lambda item: (item.path, 0 if item.source == "version_history" else 1))


def get_project_media(project_path: Path, relative_path: str) -> ProjectMediaEntry | None:
    """按项目内规范相对路径统一查询版本化或无版本媒体定位，不访问对象存储。"""
    root = Path(project_path)
    normalized = normalize_project_media_path(relative_path)
    locator = SQLiteHistory(root).get_media_locator(normalized)
    if locator is not None:
        return _entry_from_media_locator(locator)
    for entry in list_project_media(root, source="version_history"):
        if entry.path == normalized:
            return entry
    return None


def commit_unversioned_media_file(
    project_path: Path,
    relative_path: str,
    source: Path,
    *,
    extension: str | None = None,
    content_id: str | None = None,
    retain_stored: ObjectLocator | None = None,
    retain_digest: str | None = None,
) -> MediaLocator:
    """在项目锁内正式提交一份无版本项目媒体文件并写入 ``media_locator``。

    若当前处于 :func:`formal_commit` 的对象存储上下文中，会先完成远端上传并经 HEAD 确认，
    再通过项目写入日志与事务原子落盘工作文件并更新定位表；失败时同步回滚文件与定位记录。
    同路径替换默认分配独立 ``content_id``；恢复场景可通过 ``retain_stored`` / ``retain_digest``
    与 ``content_id`` 沿用原远端定位与身份。
    """
    root = Path(project_path)
    source_path = Path(source)
    if source_path.is_symlink() or not source_path.is_file():
        raise FileNotFoundError(f"source media file not found: {source_path}")
    normalized_rel = normalize_project_media_path(relative_path)
    resolved_ext = normalize_media_extension(extension or PurePosixPath(normalized_rel).suffix)

    with project_metadata_lock(root):
        store = _ensure_sqlite_history_ready(root)
        store.validate_unversioned_media_path(normalized_rel)
        target = _safe_project_target(root, normalized_rel)

        if retain_stored is not None:
            actual_digest = sha256_file(source_path)
            persisted = PersistedContent(actual_digest, retain_stored if actual_digest == retain_digest else None)
        else:
            storage = active_new_content_storage()
            if storage is not None:
                persisted = storage.persist_unversioned(root, source_path, normalized_rel, extension=resolved_ext)
            else:
                persisted = PersistedContent(sha256_file(source_path), None)

        same_file = source_path.resolve(strict=False) == target.resolve(strict=False)
        data = None if same_file else source_path.read_bytes()

        with formal_write_transaction(target):
            if data is not None:
                target.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_bytes(target, data)
            else:
                track_write(target)
            return store.put_media_locator(
                normalized_rel,
                digest=persisted.digest,
                extension=resolved_ext,
                stored=persisted.stored,
                content_id=content_id,
            )


def commit_unversioned_media_bytes(
    project_path: Path,
    relative_path: str,
    data: bytes,
    *,
    extension: str | None = None,
    content_id: str | None = None,
    retain_stored: ObjectLocator | None = None,
    retain_digest: str | None = None,
) -> MediaLocator:
    """将内存字节作为无版本项目媒体正式提交到 ``relative_path``。"""
    normalized_rel = normalize_project_media_path(relative_path)
    resolved_ext = normalize_media_extension(extension or PurePosixPath(normalized_rel).suffix)
    with tempfile.TemporaryDirectory(prefix="arcreel-unversioned-media-") as tmp_dir:
        staged = Path(tmp_dir) / f"payload{resolved_ext}"
        staged.write_bytes(data)
        return commit_unversioned_media_file(
            project_path,
            normalized_rel,
            staged,
            extension=resolved_ext,
            content_id=content_id,
            retain_stored=retain_stored,
            retain_digest=retain_digest,
        )


async def save_unversioned_media(
    project_name: str,
    project_path: Path,
    relative_path: str,
    source: Path | bytes,
    *,
    extension: str | None = None,
    content_id: str | None = None,
    retain_stored: ObjectLocator | None = None,
    retain_digest: str | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    target: NewContentTarget | None = None,
) -> MediaLocator:
    """异步高层正式提交入口：按实例设置提交无版本媒体并自动完成正式提交结算。"""
    async with formal_commit(project_name, session_factory=session_factory, target=target):
        if isinstance(source, bytes):
            return await run_sync_transaction(
                commit_unversioned_media_bytes,
                project_path,
                relative_path,
                source,
                extension=extension,
                content_id=content_id,
                retain_stored=retain_stored,
                retain_digest=retain_digest,
            )
        return await run_sync_transaction(
            commit_unversioned_media_file,
            project_path,
            relative_path,
            source,
            extension=extension,
            content_id=content_id,
            retain_stored=retain_stored,
            retain_digest=retain_digest,
        )


def remove_unversioned_media(
    project_path: Path,
    relative_path: str,
    *,
    remove_local_file: bool = True,
) -> MediaLocator | None:
    """在项目锁内同步移除无版本媒体定位记录与对应本地工作文件（接入写入日志与回滚）。"""
    root = Path(project_path)
    normalized_rel = normalize_project_media_path(relative_path)
    with project_metadata_lock(root):
        target = _safe_project_target(root, normalized_rel)
        with formal_write_transaction(target):
            removed = SQLiteHistory(root).delete_media_locator(normalized_rel)
            if remove_local_file and target.is_file():
                target.unlink()  # hard-delete: derived -- 显式清除无版本媒体记录及其本地文件
            return removed


def relocate_unversioned_media(
    project_path: Path,
    old_relative_path: str,
    new_relative_path: str,
) -> MediaLocator | None:
    """在项目锁内将无版本媒体定位记录与已有本地工作文件同步迁移到新路径。

    保留原 ``content_id``、``digest`` 与远端 ``stored``，缓存已清理时不触发远端下载或重复上传。
    """
    root = Path(project_path)
    old_rel = normalize_project_media_path(old_relative_path)
    new_rel = normalize_project_media_path(new_relative_path)
    with project_metadata_lock(root):
        old_target = _safe_project_target(root, old_rel)
        new_target = _safe_project_target(root, new_rel)
        if old_rel == new_rel:
            return SQLiteHistory(root).get_media_locator(old_rel)
        if new_target.is_symlink() or (
            new_target.exists() and not (old_target.exists() and new_target.samefile(old_target))
        ):
            raise FileExistsError(new_rel)
        with formal_write_transaction(old_target, new_target):
            moved = SQLiteHistory(root).move_media_locator(old_rel, new_rel)
            if old_target.is_file():
                new_target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(old_target, new_target)
            return moved


def restore_unversioned_media_locator(
    project_path: Path,
    relative_path: str,
    locator: MediaLocator,
    *,
    local_file: Path | None = None,
) -> MediaLocator:
    """在项目锁内恢复一条无版本媒体定位（供项目回收站恢复流水线使用）。

    本地文件存在且字节摘要与记录一致时沿用原内容身份与远端定位；字节与摘要不符时降级为本地定位并记录实际摘要。
    本地文件缺席（删除前已清缓存）时要求 ``locator.stored`` 不为空，直接恢复远端定位、零下载。
    """
    root = Path(project_path)
    normalized_rel = normalize_project_media_path(relative_path)
    with project_metadata_lock(root):
        store = _ensure_sqlite_history_ready(root)
        store.validate_unversioned_media_path(normalized_rel)
        if local_file is not None and local_file.is_file() and not local_file.is_symlink():
            actual_digest = sha256_file(local_file)
            if actual_digest == locator.digest:
                digest = locator.digest
                stored = locator.stored
                content_id: str | None = locator.content_id
            else:
                digest = actual_digest
                stored = None
                content_id = None
        else:
            if locator.stored is None:
                raise FileNotFoundError(f"cannot restore local media locator without file: {normalized_rel}")
            digest = locator.digest
            stored = locator.stored
            content_id = locator.content_id
        return store.put_media_locator(
            normalized_rel,
            digest=digest,
            extension=locator.extension,
            stored=stored,
            content_id=content_id,
            updated_at=locator.updated_at,
        )


__all__ = [
    "MediaAuthoritySource",
    "commit_unversioned_media_bytes",
    "commit_unversioned_media_file",
    "get_project_media",
    "get_unversioned_media_locator",
    "list_project_media",
    "list_unversioned_media_locators",
    "project_media_path_occupied",
    "relocate_unversioned_media",
    "remove_unversioned_media",
    "restore_unversioned_media_locator",
    "save_unversioned_media",
]
