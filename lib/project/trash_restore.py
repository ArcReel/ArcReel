"""恢复流水线：带结构快照的删除记录只经这一条路径恢复（ADR 0024）。

1. 在项目回收站目录下的临时目录里，把记录的结构快照与被删文件铺成一个临时项目；
2. 跑源文编码迁移与项目迁移链（与归档导入相同的两步，schema 相同时为空操作）。归档导入的目录树修复、
   数据校验与导入激活面向完整项目，在缺少其余媒体的临时项目上会误报，这里不跑；
3. 按对象类型的落地规则，按身份（不是删除时的原路径）从迁移后的临时项目取出对象；
4. 先取规则声明的领域锁、再取项目锁，再核对一次记录仍在，按落地规则把对象加回当前项目，并为加回的产物补录。
   落地失败时撤掉本次新建的文件，记录原样保留。

迁移失败、或迁移后的临时项目里取不出对象时降级（没有被删文件的记录不降级，记录保留）。读写故障（``OSError``，
文件缺失除外）不降级：磁盘满、权限不足等可以排除后重试，错误原样抛出，记录保留。降级时被删的媒体等文件按迁移后（迁移中途失败时为失败那一刻）的路径，
照只涉及文件的记录的规则加回（原路径空闲则回原路径，否则作为历史版本或换新名）；被删的结构文件不加回，
留在记录里只能下载。

临时项目迁移得出的项目级状态（如集 ID 高水位）留在临时目录里随之丢弃：落地规则只把取出的对象加回当前项目。

新的对象类型在 :func:`_rules` 里登记一个取出函数，返回描述落地的 :class:`Restoration`。
"""

import json
import logging
import os
import shutil
import tempfile
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lib.artifacts.formal_write import project_metadata_lock
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.infra.api_errors import BadRequestError, ConflictError
from lib.infra.data_root_layout import DataRootLayout
from lib.infra.json_io import atomic_write_json
from lib.infra.project_write_journal import is_history_database_name
from lib.material.project_media import (
    ensure_project_media_store,
    list_unversioned_media_locators,
    project_media_path_occupied,
    restore_unversioned_media_locator,
)
from lib.material.storage import MediaLocator
from lib.project import project_trash
from lib.project.project_migration_failure import (
    UnsupportedProjectSchemaError,
    assert_project_dir_schema_compatible,
)
from lib.project.project_migrations.backups import is_migration_copy_name
from lib.project.project_migrations.runner import migrate_project_dir
from lib.project.project_trash import RestoredFile, RestoreResult, TrashRecord
from lib.script.source_loader.migration import migrate_project_source_encoding

__all__ = ["Landing", "Restoration", "RestoreBlocked", "TakeRule", "restore_material", "restore_structural"]

logger = logging.getLogger(__name__)

_COPIED_SUFFIXES = frozenset({".json", ".md", ".txt"})


class RestoreBlocked(ConflictError):
    """对象此刻不能恢复、但之后可以（如所属的集也在项目回收站里）：取出规则抛它时不降级，记录原样保留。"""


class Landing:
    """一次恢复在当前项目里新建的文件与目录；:meth:`rollback` 撤掉它们，当前项目回到恢复前。从不覆盖现有文件。"""

    def __init__(self, project_dir: Path) -> None:
        self.project_dir = project_dir
        self.restored: list[RestoredFile] = []
        self._created: list[Path] = []
        self._created_locators: list[str] = []

    def free(self, rel: str) -> bool:
        try:
            return not project_media_path_occupied(self.project_dir, rel)
        except ValueError:
            target = self.project_dir / rel
            return not (target.exists() or target.is_symlink())

    def place(self, staged: Path, rel: str, *, original: str) -> None:
        """把临时项目里的 ``staged`` 移到当前项目的 ``rel``；``rel`` 必须空闲。"""
        target = self._target(rel)
        from lib.infra.project_write_journal import track_write

        track_write(target)
        os.replace(staged, target)
        self._done(target, rel, original)

    def place_media(
        self,
        staged_file: Path | None,
        rel: str,
        *,
        original: str,
        locator: MediaLocator | None = None,
    ) -> None:
        """加回一份无版本媒体：有本地文件时先落盘，再恢复其 ``media_locator``；缓存已清理的远端文件直接恢复定位。"""
        if staged_file is not None and staged_file.is_file() and not staged_file.is_symlink():
            self.place(staged_file, rel, original=original)
            if locator is not None:
                restore_unversioned_media_locator(self.project_dir, rel, locator, local_file=self.project_dir / rel)
                self._created_locators.append(rel)
            return
        if locator is None or locator.stored is None:
            raise FileNotFoundError(rel)
        project_trash.check_restore_target(self.project_dir, rel)
        if not self.free(rel):
            raise FileExistsError(rel)
        restore_unversioned_media_locator(self.project_dir, rel, locator)
        self._created_locators.append(rel)
        self.restored.append(RestoredFile(original, rel))

    def write_json(self, rel: str, data: Any, *, original: str) -> None:
        target = self._target(rel)
        atomic_write_json(target, data)
        self._done(target, rel, original)

    def rollback(self) -> None:
        if self._created_locators:
            store = SQLiteHistory(self.project_dir)
            if store.is_enabled():
                for rel in reversed(self._created_locators):
                    with suppress(OSError, ValueError):
                        store.delete_media_locator(rel)
        for path in reversed(self._created):
            if path.is_dir() and not path.is_symlink():
                with suppress(OSError):
                    path.rmdir()
            else:
                path.unlink(missing_ok=True)

    def _target(self, rel: str) -> Path:
        project_trash.check_restore_target(self.project_dir, rel)
        target = self.project_dir / rel
        if not self.free(rel):
            raise FileExistsError(rel)
        missing = [parent for parent in target.parents if not parent.exists()]
        target.parent.mkdir(parents=True, exist_ok=True)
        self._created.extend(reversed(missing))
        return target

    def _done(self, target: Path, rel: str, original: str) -> None:
        self._created.append(target)
        self.restored.append(RestoredFile(original, rel))


@dataclass(frozen=True, slots=True)
class Restoration:
    """从临时项目取出、待加回当前项目的一个对象。

    ``land`` 在 ``locks`` 与项目锁之内执行，经 :class:`Landing` 写文件，产物补录放在最后，返回加回后的对象描述
    （换了名或身份时）；它抛错时本次新建的文件被撤掉。``after`` 在锁外、落地成功后执行（发领域刷新信号等）。
    """

    land: Callable[[Landing], Mapping[str, Any] | None]
    locks: Callable[[], AbstractContextManager[object]] = nullcontext
    after: Callable[[], None] = field(default=lambda: None)


TakeRule = Callable[[Path, Path, Mapping[str, Any]], Restoration]


def _rules() -> Mapping[str, TakeRule]:
    from lib.edit_timeline.trash import EDIT_TIMELINE_KIND, take_edit_timeline
    from lib.episode.episode_trash import EPISODE_KIND, take_episode
    from lib.episode.source_trash import SOURCE_FILE_KIND, take_source_file
    from lib.project import media_trash
    from lib.project.asset_trash import ASSET_DERIVATIVE_KIND, ASSET_KIND, take_asset, take_asset_derivative
    from lib.project.script_entry_trash import SCRIPT_ENTRY_KIND, take_script_entry

    return {
        EDIT_TIMELINE_KIND: take_edit_timeline,
        EPISODE_KIND: take_episode,
        media_trash.GRID_KIND: media_trash.take_grid,
        media_trash.END_FRAME_KIND: media_trash.take_end_frame,
        media_trash.REFERENCE_AUDIO_KIND: media_trash.take_reference_audio,
        SCRIPT_ENTRY_KIND: take_script_entry,
        SOURCE_FILE_KIND: take_source_file,
        ASSET_KIND: take_asset,
        ASSET_DERIVATIVE_KIND: take_asset_derivative,
    }


def restore_structural(project_dir: Path, record: TrashRecord) -> RestoreResult:
    """把一条带结构快照的删除记录经流水线加回 ``project_dir``，成功后记录消失；降级时记录只剩结构文件。调用方不持锁。"""
    rule = _rules().get(str(record.object.get("kind")))
    if rule is None:
        raise BadRequestError("trash_restore_unsupported")
    record_dir = project_trash.trash_dir(project_dir) / record.id
    with tempfile.TemporaryDirectory(prefix=".restore-", dir=record_dir.parent) as tmp:
        staged = DataRootLayout(Path(tmp)).projects_dir / project_dir.name
        with project_metadata_lock(project_dir):
            project_trash.require_unchanged_record(project_dir, record)
            _stage(record_dir, staged, record)
        try:
            assert_project_dir_schema_compatible(staged, allow_missing=True, project_name=project_dir.name)
            migrate_project_source_encoding(staged)
            migrate_project_dir(staged, restoring_snapshot=True)
            _seed_staged_media_locators(staged, record)
            restoration = rule(project_dir, staged, record.object)
        except RestoreBlocked, UnsupportedProjectSchemaError:
            raise
        except Exception as exc:
            if isinstance(exc, OSError) and not isinstance(exc, FileNotFoundError):
                raise
            if not record.files and not record.media_locators:
                logger.warning("删除记录 %s 无法按原结构恢复，记录保留", record.id, exc_info=True)
                raise ConflictError("trash_restore_unsupported") from exc
            logger.warning("删除记录 %s 无法按原结构恢复，降级为只恢复文件", record.id, exc_info=True)
            return _restore_files_only(project_dir, record, staged)
        landing = Landing(project_dir)
        with restoration.locks(), project_metadata_lock(project_dir):
            project_trash.require_unchanged_record(project_dir, record)
            try:
                landed = restoration.land(landing)
                project_trash.consume(project_dir, record.id)
            except BaseException:
                landing.rollback()
                raise
    restoration.after()
    return RestoreResult(landed or record.object, landing.restored)


def _seed_staged_media_locators(staged: Path, record: TrashRecord) -> None:
    """将删除记录携带的无版本媒体定位写入临时项目 SQLite，供后续取出与改名规则统一消费。"""
    locators = [parsed for raw in record.media_locators if (parsed := MediaLocator.from_record(raw)) is not None]
    if not locators:
        return
    store = SQLiteHistory(staged)
    if not store.is_enabled():
        legacy = staged / "versions" / "versions.json"
        if legacy.is_file() and not legacy.is_symlink():
            data = json.loads(legacy.read_text(encoding="utf-8"))
            store.create(data if isinstance(data, dict) else {})
            legacy.unlink()
        else:
            store.create({})
    for locator in locators:
        store.put_media_locator(
            locator.path,
            digest=locator.digest,
            extension=locator.extension,
            stored=locator.stored,
            content_id=locator.content_id,
            updated_at=locator.updated_at,
        )


def _restore_files_only(project_dir: Path, record: TrashRecord, staged: Path) -> RestoreResult:
    """降级：临时项目里被删的非结构文件与无版本远端定位按它们此刻的路径加回，记录里的结构文件留着只能下载。"""
    disk_rels = _non_structure_files(staged)
    staged_locators = {loc.path: loc for loc in list_unversioned_media_locators(staged)}
    seen_content_ids = {loc.content_id for loc in staged_locators.values()}
    for raw in record.media_locators:
        parsed = MediaLocator.from_record(raw)
        if (
            parsed is None
            or parsed.content_id in seen_content_ids
            or parsed.path in staged_locators
            or project_trash.is_structure_file(parsed.path)
        ):
            continue
        staged_locators[parsed.path] = parsed
        seen_content_ids.add(parsed.content_id)
    files = [(staged / rel, rel) for rel in disk_rels]
    kept = tuple(rel for rel in record.files if project_trash.is_structure_file(rel))

    def settle() -> None:
        if kept:
            project_trash.keep_for_download(project_dir, record.id, kept)
        else:
            project_trash.consume(project_dir, record.id)

    with project_metadata_lock(project_dir):
        project_trash.require_unchanged_record(project_dir, record)
        restored = project_trash.land_files(
            project_dir,
            files,
            record.object,
            then=settle,
            media_locators=staged_locators,
        )
    return RestoreResult(record.object, restored, degraded=True, download_only=kept)


def _non_structure_files(staged: Path) -> list[str]:
    """临时项目里的非结构文件：结构快照只收结构文件，所以它们都是记录里被删的文件（可能已被迁移步挪了位置）。

    不收私有区、项目根下的迁移记录等隐藏文件、迁移备份与符号链接。
    """
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(staged):
        top = Path(dirpath) == staged
        dirnames[:] = sorted(
            name for name in dirnames if not (top and name.startswith(".")) and not is_migration_copy_name(name)
        )
        for name in sorted(filenames):
            path = Path(dirpath) / name
            rel = path.relative_to(staged).as_posix()
            if (
                (top and name.startswith("."))
                or (path.parent == staged / "versions" and is_history_database_name(name))
                or is_migration_copy_name(name)
                or path.is_symlink()
                or not path.is_file()
                or project_trash.is_structure_file(rel)
            ):
                continue
            found.append(rel)
    return found


def _stage(record_dir: Path, staged: Path, record: TrashRecord) -> None:
    snapshot = record_dir / project_trash.SNAPSHOT_DIRNAME
    if snapshot.is_dir():
        shutil.copytree(snapshot, staged, symlinks=True, dirs_exist_ok=True)
    # 消耗记录失败时，写入日志只还原文件。纯结构记录重试不依赖空的 files/ 目录。
    if not record.files:
        return
    shutil.copytree(
        record_dir / project_trash.FILES_DIRNAME, staged, symlinks=True, dirs_exist_ok=True, copy_function=_link_or_copy
    )


def _link_or_copy(source: str, target: str) -> None:
    if Path(source).suffix.lower() not in _COPIED_SUFFIXES:
        try:
            os.link(source, target)
            return
        except OSError:
            pass
    shutil.copy2(source, target)


def restore_material(project_dir: Path, record: TrashRecord) -> RestoreResult:
    """Restore one owned item, preserving its identity unless the slot is already occupied."""
    from lib.artifacts.artifact_registration import register_current_artifact
    from lib.artifacts.formal_write import formal_write_transaction
    from lib.bgm.library import bgm_basis, bgm_file_path, bgm_key
    from lib.infra.json_io import load_json
    from lib.material.materials import INDEX, MaterialRecord, material_path, new_id, read_index, write_index
    from lib.project.project_change_hints import emit_project_change_hint

    ensure_project_media_store(project_dir)
    project_path = project_dir / "project.json"
    with project_metadata_lock(project_dir), formal_write_transaction(project_dir / INDEX, project_path):
        project_trash.require_unchanged_record(project_dir, record)
        item = MaterialRecord.model_validate(record.object["material"])
        original = item.relative_path
        if item.scope != "project" or original not in record.files:
            raise ValueError("invalid trashed material")
        items = read_index(project_dir)
        landing = Landing(project_dir)
        project = load_json(project_path) if item.source_kind == "legacy_bgm" else None
        bgm = project.setdefault("bgm", {}) if project is not None else {}
        key = (item.source_detail or {}).get("bgm_id")
        if any(m.id == item.id for m in items) or not landing.free(original) or (project is not None and key in bgm):
            id_ = new_id()
            if project is not None:
                import secrets

                key = "bgm-" + secrets.token_hex(4)
                while key in bgm:
                    key = "bgm-" + secrets.token_hex(4)
                item = item.changed(
                    id=id_, relative_path=bgm_file_path(key, item.extension), source_detail={"bgm_id": key}
                )
            else:
                item = item.changed(
                    id=id_, relative_path=material_path("project", item.media_type, id_, item.extension)
                )
        source = project_trash.trash_dir(project_dir) / record.id / project_trash.FILES_DIRNAME / original
        locator = next(
            (MediaLocator.from_record(raw) for raw in record.media_locators if raw.get("path") == original), None
        )
        try:
            with tempfile.TemporaryDirectory(prefix=".restore-", dir=project_trash.trash_dir(project_dir)) as tmp:
                staged = Path(tmp) / source.name
                if source.is_file() and not source.is_symlink():
                    _link_or_copy(str(source), str(staged))
                landing.place_media(staged, item.relative_path, original=original, locator=locator)
            if locator:
                restored = SQLiteHistory(project_dir).get_media_locator(item.relative_path)
                if restored is None:
                    raise ValueError("missing restored locator")
                item = item.changed(
                    storage=restored.stored.to_record() if restored.stored else None,
                    content_digest=restored.digest,
                    content_version_id=restored.content_id,
                )
            if project is not None:
                assert isinstance(key, str)
                bgm[key] = {**record.object["bgm"], "file": item.relative_path}
                atomic_write_json(project_path, project)
                register_current_artifact(
                    project_dir, bgm_key(key), artifact_path=item.relative_path, basis=bgm_basis(item.content_digest)
                )
            write_index(project_dir, [*items, item])
            project_trash.consume(project_dir, record.id)
        except BaseException:
            landing.rollback()
            raise
    emit_project_change_hint(project_dir.name, changed_paths=[INDEX, "project.json"])
    return RestoreResult({**record.object, "material": item.model_dump(mode="json")}, landing.restored)
