"""项目回收站：项目内一切删除的唯一出口（ADR 0024）。

对外只有这几个操作：:func:`record_deletion` 记一次删除、:func:`list_records` 列出、:func:`restore` 恢复、
:func:`purge` 彻底删除、:func:`empty` 清空、:func:`purge_expired` 过期清理。删除记录是
``<项目>/.arcreel/trash/<记录 ID>/``：``record.json`` 记对象描述、被删文件、schema 版本、删除时间、发起方与
占用字节数，被删文件按原相对路径放在 ``files/`` 下；结构删除另把删除前的项目结构文件（:func:`structure_files`）
按原相对路径复制在 ``snapshot/`` 下，恢复时由 :mod:`lib.project.trash_restore` 的流水线处理。流水线降级恢复后，
记录只剩无法加回的结构文件，成为只能下载的记录（``download_only``）。目录在项目私有区，
因此不入归档、不入数据校验、文件视图也不列出；已删除项目整体移动时随项目一起走。
"""

import json
import os
import re
import secrets
import shutil
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, Literal

import portalocker

from lib.agent.agent_memory_paths import ARCREEL_DIRNAME
from lib.artifacts.formal_write import formal_write_transaction, project_metadata_lock
from lib.artifacts.version_manager import VersionManager
from lib.episode.source_text import SOURCE_TEXT_SUFFIXES
from lib.infra.api_errors import ConflictError, NotFoundError
from lib.infra.json_io import atomic_write_bytes, atomic_write_json
from lib.infra.project_write_journal import active_journal, project_operation, track_write
from lib.material.storage import MediaLocator
from lib.project.project_change_hints import (
    emit_project_change_batch,
    emit_project_change_hint,
    get_project_change_source,
)
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.project.resource_paths import resource_of_path, resource_relative_path

__all__ = [
    "FILES_DIRNAME",
    "RETENTION",
    "SCRIPT_ENTRY_KIND",
    "SCRIPT_OVERWRITE_KIND",
    "SNAPSHOT_DIRNAME",
    "TRASH_DIRNAME",
    "TRASH_ENTITY_TYPE",
    "RestoreResult",
    "RestoredFile",
    "TrashRecord",
    "archived_remote_file",
    "consume_restored",
    "empty",
    "is_structure_file",
    "keep_for_download",
    "land_files",
    "list_records",
    "open_record_file",
    "purge",
    "purge_expired",
    "record_deletion",
    "restore",
    "structure_files",
    "trash_dir",
    "withdraw",
]

TRASH_DIRNAME = "trash"
RETENTION = timedelta(days=30)
RECORD_FORMAT = 1

_RECORD_FILE = "record.json"
FILES_DIRNAME = "files"
SNAPSHOT_DIRNAME = "snapshot"
SCRIPT_ENTRY_KIND = "script_entry"
SCRIPT_OVERWRITE_KIND = "script_overwrite"
_RECORD_ID_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{8}$")

Origin = Literal["user", "agent", "migration"]

TRASH_ENTITY_TYPE = "trash"


def trash_dir(project_dir: Path) -> Path:
    return project_dir / ARCREEL_DIRNAME / TRASH_DIRNAME


@dataclass(frozen=True, slots=True)
class TrashRecord:
    """一条删除记录。``object`` 是对象描述，至少含 ``kind``；``files`` 是被删文件删除前的项目内相对路径。"""

    id: str
    object: Mapping[str, Any]
    files: tuple[str, ...]
    schema_version: int
    deleted_at: datetime
    origin: Origin
    size: int
    has_snapshot: bool = False
    download_only: bool = False
    media_locators: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "object": dict(self.object),
            "files": list(self.files),
            "schema_version": self.schema_version,
            "deleted_at": self.deleted_at.isoformat(),
            "origin": self.origin,
            "size": self.size,
            "has_snapshot": self.has_snapshot,
            "download_only": self.download_only,
        }
        if self.media_locators:
            payload["media_locators"] = [dict(item) for item in self.media_locators]
        return payload


@dataclass(frozen=True, slots=True)
class RestoredFile:
    """被恢复的一个文件落在哪里：``as_history`` 为真时它成了 ``resource`` 的一条历史版本。"""

    original: str
    path: str
    as_history: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"original": self.original, "path": self.path, "as_history": self.as_history}


@dataclass(frozen=True, slots=True)
class RestoreResult:
    """一次恢复的结果。``object`` 是加回后的对象描述（换了名或 ID 时与记录里的不同）。

    ``degraded`` 为真时对象无法按原结构恢复，只加回了其中的文件；``download_only`` 是留在记录里、只能下载的结构文件。
    """

    object: Mapping[str, Any]
    restored: list[RestoredFile]
    degraded: bool = False
    download_only: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "object": dict(self.object),
            "restored": [item.to_dict() for item in self.restored],
            "degraded": self.degraded,
            "download_only": list(self.download_only),
        }


_STRUCTURE_FILES = ("project.json", ".arcreel_artifacts.json", "versions/versions.json")
_STRUCTURE_TREES: Mapping[str, frozenset[str]] = {
    "scripts": frozenset({".json"}),
    "drafts": frozenset({".json", ".md", ".txt"}),
    "edit_timelines": frozenset({".json"}),
    "source": frozenset(SOURCE_TEXT_SUFFIXES),
}


def is_structure_file(rel: str) -> bool:
    """结构文件在降级恢复时仅供下载。剪辑修订随所属对象移走，不复制到其他对象的结构快照。"""
    if rel in _STRUCTURE_FILES:
        return True
    top, *rest = rel.split("/")
    suffixes = _STRUCTURE_TREES.get(top)
    if rel.startswith("revisions/timeline/"):
        suffixes = _STRUCTURE_TREES["edit_timelines"]
    return (
        suffixes is not None
        and bool(rest)
        and not any(part.startswith(".") for part in rest)
        and PurePosixPath(rel).suffix.lower() in suffixes
    )


def structure_files(project_dir: Path) -> list[str]:
    """项目当前的结构文件（项目内相对 POSIX 路径）：结构快照的内容，不含其余媒体。

    只收普通文件，不跟随符号链接；以 ``.`` 开头的锁与隐藏文件不收。
    """
    found = [rel for rel in _STRUCTURE_FILES if _is_plain_file(project_dir / rel)]
    for top, suffixes in _STRUCTURE_TREES.items():
        root = project_dir / top
        if root.is_symlink() or not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(name for name in dirnames if not name.startswith("."))
            for name in sorted(filenames):
                path = Path(dirpath) / name
                if not name.startswith(".") and path.suffix.lower() in suffixes and _is_plain_file(path):
                    found.append(path.relative_to(project_dir).as_posix())
    return found


def _store_snapshot(
    project_dir: Path,
    destination: Path,
    deleted: Sequence[str],
    before: Mapping[str, bytes],
    shared: dict[str, Path] | None,
) -> int:
    """A script replacement can link the immutable copies made for the first removed entry."""
    names = shared.keys() if shared else structure_files(project_dir)
    members = sorted(rel for rel in set(names).union(before).difference(deleted) if is_structure_file(rel))
    journal = active_journal(project_dir)
    if journal:
        journal.track_new_files(destination, members)
    size = 0
    for rel in members:
        target = destination / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if rel in before:
            target.write_bytes(before[rel])
        elif shared is not None and rel in shared:
            try:
                os.link(shared[rel], target)
            except OSError:
                shutil.copy2(shared[rel], target)
        else:
            shutil.copy2(project_dir / rel, target)
            if shared is not None:
                shared[rel] = target
        size += target.stat().st_size
    return size


def record_deletion(
    project_dir: Path,
    obj: Mapping[str, Any],
    files: Sequence[str],
    *,
    snapshot: bool = False,
    notify: bool = True,
    origin: Origin | None = None,
    sources: Mapping[str, Path] | None = None,
    before: Mapping[str, bytes] | None = None,
    histories: Mapping | None = None,
    archived_bytes: Mapping[str, bytes] | None = None,
    remote_files: Sequence[str] = (),
    media_locators: Sequence[MediaLocator] = (),
    download_only: bool = False,
    shared_snapshot: dict[str, Path] | None = None,
) -> TrashRecord:
    """把 ``files``（项目内相对 POSIX 路径，必须是普通文件）移进一条新的删除记录。

    调用方持有项目锁，并已在同一临界区里确认这些文件可以删除；发起方取当前的变更来源。``snapshot``
    为真时先把删除前的结构文件复制进记录（结构删除用；被删文件本身不重复复制），恢复时按身份从中取出对象。
    文件实际不在该路径上时（例如生成结果的暂存文件），``sources`` 给出它的位置，记录里仍记原路径。
    调用方已在同一临界区里改写过的结构文件（如删集时的 ``project.json``），由 ``before`` 给出删除前的内容。
    结构删除的对象可以没有被删文件（它只存在于结构文件里）。
    任一文件移动失败时已移走的文件搬回原处，不留下半条记录；记录建立后提交失败时用 :func:`withdraw` 撤回。
    """
    unique_locators = list({locator.path: locator for locator in media_locators}.values())
    if "kind" not in obj or not (files or snapshot or archived_bytes or unique_locators):
        raise ValueError("删除记录需要对象类型与至少一个被删文件")
    record_id = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}"
    record_dir = trash_dir(project_dir) / record_id
    stored = record_dir / FILES_DIRNAME
    moved: list[tuple[Path, Path]] = []
    # 只有独占建成的记录目录才归下方的失败补偿清理。
    record_dir.mkdir(parents=True)
    try:
        size = 0
        stored.mkdir()
        if snapshot:
            store = VersionManager(project_dir).sqlite
            if store.path.is_file():
                before = dict(before or {})
                before["versions/versions.json"] = json.dumps(histories or {}).encode()
            size += _store_snapshot(project_dir, record_dir / SNAPSHOT_DIRNAME, files, before or {}, shared_snapshot)
        moves: list[tuple[Path, Path]] = []
        for rel in files:
            rel = _checked_rel(rel)
            source = (sources or {}).get(rel) or project_dir / rel
            if source.is_symlink() or not source.is_file():
                raise FileNotFoundError(rel)
            target = stored / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            size += source.stat().st_size
            moves.append((source, target))
        if moves:
            track_write(*(path for move in moves for path in move))
        for source, target in moves:
            os.replace(source, target)
            moved.append((target, source))
        for rel, data in (archived_bytes or {}).items():
            target = stored / _checked_rel(rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(target, data)
            size += len(data)
        remote_media_paths = tuple(
            locator.path
            for locator in unique_locators
            if locator.stored is not None and locator.path not in files and locator.path not in (archived_bytes or {})
        )
        record = TrashRecord(
            id=record_id,
            object=dict(obj),
            files=tuple(dict.fromkeys([*files, *(archived_bytes or {}), *remote_files, *remote_media_paths])),
            download_only=download_only,
            schema_version=CURRENT_PROJECT_SCHEMA_VERSION,
            deleted_at=datetime.now(UTC),
            origin=origin or ("user" if get_project_change_source() == "webui" else "agent"),
            size=size,
            has_snapshot=snapshot,
            media_locators=tuple(locator.to_record() for locator in unique_locators),
        )
        atomic_write_json(record_dir / _RECORD_FILE, {"format": RECORD_FORMAT, **record.to_dict()})
    except BaseException:
        for target, source in reversed(moved):
            source.parent.mkdir(parents=True, exist_ok=True)
            os.replace(target, source)
        shutil.rmtree(record_dir, ignore_errors=True)
        raise
    if notify:
        _notify(project_dir)
    return record


def _track_tree(project_dir: Path, directory: Path) -> None:
    if active_journal(project_dir) is None or not directory.is_dir():
        return
    for path in directory.rglob("*"):
        if path.is_file():
            track_write(path)


def withdraw(project_dir: Path, record_id: str, *, moved_files: Sequence[str] | None = None) -> None:
    """撤回同一临界区里刚建立的删除记录：被删文件搬回原处，记录消失。删除提交失败时补偿用；调用方持有项目锁。"""
    record = require_record(project_dir, record_id)
    record_dir = trash_dir(project_dir) / record.id
    remote_locator_paths = {
        parsed.path
        for raw in record.media_locators
        if (parsed := MediaLocator.from_record(raw)) is not None and parsed.stored is not None
    }
    for rel in record.files if moved_files is None else moved_files:
        source = record_dir / FILES_DIRNAME / rel
        if moved_files is None and not source.exists() and rel in remote_locator_paths:
            continue
        target = project_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        track_write(source, target)
        os.replace(source, target)
    _track_tree(project_dir, record_dir)
    shutil.rmtree(record_dir)
    _notify(project_dir)


def list_records(project_dir: Path) -> list[TrashRecord]:
    """全部删除记录，新删除的在前。读不出的记录跳过。"""
    root = trash_dir(project_dir)
    if not root.is_dir():
        return []
    records = [record for entry in root.iterdir() if (record := _load(entry)) is not None]
    return sorted(records, key=lambda record: record.deleted_at, reverse=True)


def restore(project_dir: Path, record_id: str) -> RestoreResult:
    """把一条删除记录加回项目，成功后记录消失；失败时项目与记录都保持恢复前的样子。

    带结构快照的记录走恢复流水线（:mod:`lib.project.trash_restore`），对象无法按原结构恢复时降级为只加回文件。
    只涉及文件的记录按 :func:`land_files` 的规则加回。只能下载的记录不能恢复。
    """
    record = require_record(project_dir, record_id)
    if record.download_only:
        raise ConflictError("trash_restore_download_only", id=record.id)
    if record.object.get("kind") == "project_material":
        from lib.project.trash_restore import restore_material

        result = restore_material(project_dir, record)
        _notify(project_dir)
        return result
    if record.has_snapshot:
        from lib.project.trash_restore import restore_structural

        result = restore_structural(project_dir, record)
        _notify(project_dir)
        return result
    with _file_restore_transaction(project_dir, record):
        record_dir = trash_dir(project_dir) / record.id
        restored = land_files(
            project_dir,
            [(record_dir / FILES_DIRNAME / rel, rel) for rel in record.files],
            record.object,
            then=lambda: consume(project_dir, record_id),
        )
    _notify(project_dir)
    return RestoreResult(record.object, restored)


def land_files(
    project_dir: Path,
    files: Sequence[tuple[Path, str]],
    obj: Mapping[str, Any],
    *,
    then: Callable[[], None],
    media_locators: Mapping[str, MediaLocator] | None = None,
) -> list[RestoredFile]:
    """把 ``(待加回的文件, 项目内相对路径)`` 逐个加回项目，全部成功后执行 ``then``；调用方持有项目锁。

    原路径空闲则回原路径；原路径已有文件时，它是某个资源的当前文件就作为该资源的历史版本加回，否则换一个新文件名。
    从不覆盖现有文件。任一步失败时已落回的文件搬回原处，项目回到加回之前。
    """
    from lib.artifacts.sqlite_history import SQLiteHistory
    from lib.material.project_media import project_media_path_occupied, restore_unversioned_media_locator

    locators = dict(media_locators or {})
    disk_rels = {rel for _source, rel in files}
    for _source, rel in files:
        check_restore_target(project_dir, rel)
    for rel, loc in locators.items():
        if rel not in disk_rels and loc.stored is not None:
            check_restore_target(project_dir, rel)
    moved: list[tuple[Path, Path]] = []
    created_dirs: list[Path] = []
    written_locators: list[str] = []
    with VersionManager(project_dir).history_transaction():
        try:
            restored = [_land_file(project_dir, source, rel, obj, moved, created_dirs) for source, rel in files]
            for item in restored:
                loc = locators.get(item.original)
                if loc is not None and not item.as_history:
                    restore_unversioned_media_locator(project_dir, item.path, loc, local_file=project_dir / item.path)
                    written_locators.append(item.path)
            for rel, loc in sorted(locators.items()):
                if rel in disk_rels or loc.stored is None:
                    continue
                target_rel = rel
                if project_media_path_occupied(project_dir, target_rel):
                    path = PurePosixPath(rel)
                    for n in range(1, 1000):
                        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}").as_posix()
                        if not project_media_path_occupied(project_dir, candidate):
                            target_rel = candidate
                            break
                    else:
                        raise FileExistsError(rel)
                restore_unversioned_media_locator(project_dir, target_rel, loc)
                written_locators.append(target_rel)
                restored.append(RestoredFile(rel, target_rel))
            then()
        except BaseException:
            if written_locators:
                store = SQLiteHistory(project_dir)
                if store.is_enabled():
                    for rel in reversed(written_locators):
                        store.delete_media_locator(rel)
            for source, target in reversed(moved):
                source.parent.mkdir(parents=True, exist_ok=True)
                os.replace(target, source)
            for directory in reversed(created_dirs):
                with suppress(OSError):
                    directory.rmdir()
            raise
    return restored


def keep_for_download(project_dir: Path, record_id: str, files: Sequence[str]) -> None:
    """降级恢复后把记录改成只剩 ``files``（记录里的结构文件）、只能下载；调用方持有项目锁。"""
    record = require_record(project_dir, record_id)
    record_dir = trash_dir(project_dir) / record.id
    stored = record_dir / FILES_DIRNAME
    kept_set = set(files)
    kept = replace(
        record,
        files=tuple(files),
        size=sum((stored / rel).stat().st_size for rel in files),
        has_snapshot=False,
        download_only=True,
        media_locators=tuple(item for item in record.media_locators if item.get("path") in kept_set),
    )
    atomic_write_json(record_dir / _RECORD_FILE, {"format": RECORD_FORMAT, **kept.to_dict()})
    snapshot_dir = record_dir / SNAPSHOT_DIRNAME
    _track_tree(project_dir, snapshot_dir)
    shutil.rmtree(snapshot_dir, ignore_errors=True)
    for rel in record.files:
        if rel not in kept.files:
            removed = stored / rel
            track_write(removed)
            removed.unlink(missing_ok=True)


def open_record_file(project_dir: Path, record_id: str, rel: str) -> tuple[BinaryIO, os.stat_result]:
    """以不跟随符号链接的方式打开记录里的一个被删文件，供下载；调用方负责关闭句柄。"""
    from lib.project.file_view import open_project_file

    record = require_record(project_dir, record_id)
    if rel not in record.files:
        raise NotFoundError("file_not_found", path=rel)
    try:
        return open_project_file(trash_dir(project_dir) / record.id / FILES_DIRNAME, rel)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise NotFoundError("file_not_found", path=rel) from exc


def archived_remote_file(project_dir: Path, record_id: str, rel: str):
    """删除记录里的远端素材在本地缓存已逐出时，返回其媒体定位或归档版本记录里的远端定位。"""
    record = require_record(project_dir, record_id)
    if rel not in record.files:
        return None
    for raw in record.media_locators:
        locator = MediaLocator.from_record(raw)
        if locator is not None and locator.path == rel and locator.stored is not None:
            from lib.material.work_files import work_file_from_media_locator

            return work_file_from_media_locator(locator)
    if record.object.get("kind") != SCRIPT_OVERWRITE_KIND:
        return None
    with open_record_file(project_dir, record_id, "versions/versions.json")[0] as history:
        from lib.material.work_files import archived_remote_files

        return archived_remote_files(json.load(history)).get(rel)


def consume(project_dir: Path, record_id: str) -> None:
    """恢复流水线落地成功后删去记录；调用方持有项目锁。记录已被并发的恢复或清理拿走时抛 ``trash_record_not_found``。"""
    directory = trash_dir(project_dir) / require_record(project_dir, record_id).id
    _track_tree(project_dir, directory)
    shutil.rmtree(directory)


def consume_restored(project_dir: Path, records: Sequence[TrashRecord], then: Callable[[], None] | None) -> None:
    """在 land_files 已移出媒体后批量消耗记录，最后提交清单。旧 JSON 项目单独保护剩余结构文件。"""
    remaining = []
    if active_journal(project_dir) is None:
        for record in records:
            remaining.extend(p for p in (trash_dir(project_dir) / record.id).rglob("*") if p.is_file())
    with formal_write_transaction(*remaining):
        try:
            for record in records:
                require_unchanged_record(project_dir, record)
                consume(project_dir, record.id)
            if then:
                then()
        except BaseException:
            for parent in {p.parent for p in remaining}:
                parent.mkdir(parents=True, exist_ok=True)
            raise
    _notify(project_dir)


def purge(project_dir: Path, record_id: str) -> None:
    """彻底删除一条记录。"""
    with project_metadata_lock(project_dir):
        record = require_record(project_dir, record_id)
        shutil.rmtree(trash_dir(project_dir) / record.id)
    _notify(project_dir)


def empty(project_dir: Path) -> int:
    """清空项目回收站，返回删掉的记录数。"""
    with project_metadata_lock(project_dir):
        records = list_records(project_dir)
        with suppress(FileNotFoundError):
            shutil.rmtree(trash_dir(project_dir))
    _notify(project_dir)
    return len(records)


def purge_expired(project_dir: Path, *, now: datetime | None = None) -> int:
    """清除删除时间早于保留期的记录，返回清除数。"""
    if not trash_dir(project_dir).is_dir():
        return 0
    cutoff = (now or datetime.now(UTC)) - RETENTION
    with project_metadata_lock(project_dir):
        expired = [record for record in list_records(project_dir) if record.deleted_at <= cutoff]
        for record in expired:
            shutil.rmtree(trash_dir(project_dir) / record.id)
    if expired:
        _notify(project_dir)
    return len(expired)


def _notify(project_dir: Path) -> None:
    """广播回收站变化，并先替被删或加回的项目文件发一次同来源的 hint。

    这批只描述回收站自身；被删文件引起的项目变更（草稿消失、登记变化）由事件服务读盘补扫或轮询发现，
    来源按读盘前已到达的 hint 结算。hint 要先于这批送达，否则 Web 端的删除会被补扫成外部改动。
    """
    emit_project_change_hint(project_dir.name)
    change = {"entity_type": TRASH_ENTITY_TYPE, "action": "updated", "entity_id": "trash", "label": "trash"}
    emit_project_change_batch(project_dir.name, [{**change, "important": False}])


def _checked_rel(rel: str) -> str:
    path = PurePosixPath(rel)
    if not rel or "\\" in rel or path.is_absolute() or any(part in {"", ".", ".."} for part in rel.split("/")):
        raise ValueError(f"非法的项目内路径: {rel!r}")
    return rel


def _load(record_dir: Path) -> TrashRecord | None:
    if not _RECORD_ID_RE.match(record_dir.name) or record_dir.is_symlink():
        return None
    try:
        data = json.loads((record_dir / _RECORD_FILE).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        raw_locators = data.get("media_locators")
        parsed_locators: list[dict[str, Any]] = []
        if raw_locators is not None:
            if not isinstance(raw_locators, list):
                return None
            for item in raw_locators:
                parsed = MediaLocator.from_record(item)
                if parsed is None:
                    return None
                parsed_locators.append(parsed.to_record())
        deleted_at = datetime.fromisoformat(data["deleted_at"])
        if deleted_at.tzinfo is None:
            return None
        return TrashRecord(
            id=record_dir.name,
            object=data["object"],
            files=tuple(_checked_rel(rel) for rel in data["files"]),
            schema_version=int(data["schema_version"]),
            deleted_at=deleted_at,
            origin=data["origin"],
            size=int(data["size"]),
            has_snapshot=bool(data.get("has_snapshot", False)),
            download_only=bool(data.get("download_only", False)),
            media_locators=tuple(parsed_locators),
        )
    except OSError, ValueError, KeyError, TypeError:
        return None


def require_record(project_dir: Path, record_id: str) -> TrashRecord:
    """按 ID 读一条删除记录，不存在时抛 ``trash_record_not_found``。"""
    record = _load(trash_dir(project_dir) / record_id) if _RECORD_ID_RE.match(record_id) else None
    if record is None:
        raise NotFoundError("trash_record_not_found", id=record_id)
    return record


def _is_plain_file(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


@contextmanager
def _file_restore_transaction(project_dir: Path, record: TrashRecord) -> Generator[None]:
    skills = {
        parts[2]
        for rel in record.files
        if (parts := rel.split("/", 3))[:2] == [".claude", "skills"] and len(parts) == 4
    }
    sync_lock = _profile_restore_lock(project_dir) if skills else nullcontext()
    with sync_lock, project_metadata_lock(project_dir, journal=False):
        require_unchanged_record(project_dir, record)
        with ExitStack() as rollback:
            for name in sorted(skills):
                _detach_skill_projection(project_dir, name, rollback)
            with project_operation(project_dir):
                yield
            rollback.pop_all()


def _profile_restore_lock(project_dir: Path):
    from lib.agent.profile_manifest import LOCK_FILENAME, LOCK_TIMEOUT_SECONDS

    def open_lock(path: str, flags: int) -> int:
        if os.path.islink(path):
            raise ConflictError("trash_restore_target_blocked", path=LOCK_FILENAME)
        return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0), 0o600)

    return portalocker.Lock(project_dir / LOCK_FILENAME, mode="ab", timeout=LOCK_TIMEOUT_SECONDS, opener=open_lock)


def _detach_skill_projection(project_dir: Path, name: str, rollback: ExitStack) -> None:
    from lib.agent.profile_manifest import DEFAULT_PROJECTION_ADAPTER as adapter

    relative = f".claude/skills/{name}"
    check_restore_target(project_dir, relative)
    link = project_dir / relative
    junction = adapter.is_windows_junction(link)
    if not junction and not link.is_symlink():
        return
    canonical = project_dir.resolve() / f".agents/skills/{name}"
    try:
        owned = link.resolve(strict=True) == canonical and canonical.is_dir()
    except OSError, RuntimeError:
        owned = False
    if not owned:
        raise ConflictError("trash_restore_target_blocked", path=relative)

    if junction:
        adapter.remove_windows_junction(link)
        rollback.callback(adapter.create_windows_junction, canonical, link)
    else:
        destination = os.readlink(link)
        link.unlink()
        rollback.callback(link.symlink_to, destination, target_is_directory=True)
    rollback.callback(_remove_empty_skill_dirs, link)


def _remove_empty_skill_dirs(root: Path) -> None:
    for directory, _, _ in root.walk(top_down=False):
        directory.rmdir()


def require_unchanged_record(project_dir: Path, record: TrashRecord) -> None:
    """记录仍在、且仍是这次恢复读到的样子；调用方持有项目锁。不在时抛 ``trash_record_not_found``。"""
    if require_record(project_dir, record.id) != record:
        raise ConflictError("trash_restore_download_only", id=record.id)


def check_restore_target(project_dir: Path, rel: str) -> None:
    """恢复落点 ``rel`` 的途经目录不能是符号链接，否则抛 ``trash_restore_target_blocked``。"""
    from lib.agent.profile_manifest import DEFAULT_PROJECTION_ADAPTER

    target = project_dir / rel
    if any(
        parent.is_symlink() or DEFAULT_PROJECTION_ADAPTER.is_windows_junction(parent)
        for parent in reversed(target.parents)
        if parent.is_relative_to(project_dir)
    ):
        raise ConflictError("trash_restore_target_blocked", path=rel)


def _ensure_restore_parent(parent: Path, created_dirs: list[Path]) -> None:
    if parent.is_dir():
        return
    _ensure_restore_parent(parent.parent, created_dirs)
    try:
        parent.mkdir()
    except FileExistsError:
        if not parent.is_dir():
            raise
    else:
        created_dirs.append(parent)


def _land_file(
    project_dir: Path,
    stored: Path,
    rel: str,
    obj: Mapping[str, Any],
    moved: list[tuple[Path, Path]],
    created_dirs: list[Path],
) -> RestoredFile:
    """加回一个文件；搬出记录的 ``(记录内位置, 落点)`` 追加到 ``moved``，供失败时搬回。"""
    target = project_dir / rel
    if obj.get("kind") == "version" and obj.get("resource_type") in VersionManager.RESOURCE_TYPES:
        resource_type, resource_id = str(obj["resource_type"]), str(obj["resource_id"])
        path = VersionManager(project_dir).add_history_version(
            resource_type,
            resource_id,
            stored,
            current_file=project_dir / resource_relative_path(resource_type, resource_id),
            prompt=str(obj.get("prompt") or ""),
            metadata=obj["metadata"] if isinstance(obj.get("metadata"), dict) else None,
        )
        return RestoredFile(rel, path, as_history=True)
    from lib.material.project_media import project_media_path_occupied

    if not project_media_path_occupied(project_dir, rel):
        _ensure_restore_parent(target.parent, created_dirs)
        track_write(stored, target)
        os.replace(stored, target)
        moved.append((stored, target))
        return RestoredFile(rel, rel)
    resource = resource_of_path(rel)
    if resource is not None and target.is_file() and not target.is_symlink():
        path = VersionManager(project_dir).add_history_version(*resource, stored, current_file=target)
        return RestoredFile(rel, path, as_history=True)
    path = PurePosixPath(rel)
    for n in range(1, 1000):
        suffix = f" ({n}){path.suffix}"
        stem = path.stem
        if obj.get("kind") == "memory":
            from lib.agent.agent_memory_store import FILENAME_MAX_LENGTH

            stem = stem[: FILENAME_MAX_LENGTH - len(suffix)]
        candidate = path.with_name(f"{stem}{suffix}").as_posix()
        if not project_media_path_occupied(project_dir, candidate):
            _ensure_restore_parent(target.parent, created_dirs)
            track_write(stored, project_dir / candidate)
            os.replace(stored, project_dir / candidate)
            moved.append((stored, project_dir / candidate))
            return RestoredFile(rel, candidate)
    raise FileExistsError(rel)
