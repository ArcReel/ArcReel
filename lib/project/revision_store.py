"""脚本与剪辑共用的项目内修订历史。正文写锁和基准修订检查由调用方负责。"""

import logging
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import portalocker
from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter

from lib.infra.json_io import atomic_write_bytes, atomic_write_json, load_json
from lib.infra.path_safety import safe_join
from lib.infra.project_write_journal import track_write

logger = logging.getLogger(__name__)
RECENT_LIMIT = 200

type AuthorKind = Literal["creator", "arcreel_agent", "external_agent"]


class RevisionAuthor(BaseModel):
    """修订作者：创作者（Web）、ArcReel Agent 或外部 Agent。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: AuthorKind
    user_id: str | None = None


class RevisionSummary(BaseModel, frozen=True):
    number: int = Field(ge=1, strict=True)
    author: RevisionAuthor
    summary: str = Field(min_length=1)
    changed_ids: tuple[str | int, ...]
    anchors: tuple[str | None, ...] = ()
    moved_ids: tuple[str, ...] = ()
    generation_id: str | None = None
    restored_from: int | None = Field(default=None, ge=1, strict=True)
    was_restored: bool = False
    migrated: bool = False
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class RevisionInfo(RevisionSummary, frozen=True):
    clip_count: int | None = None
    task_ids: frozenset[str] = frozenset()
    failed_enqueues: frozenset[str] = Field(default=frozenset(), exclude_if=lambda value: not value)
    generation_start: int | None = None
    writing_base: int | None = None


class Revision(RevisionInfo, frozen=True):
    content: dict[str, JsonValue]


_history = TypeAdapter(list[RevisionInfo])


class RevisionStore:
    """每个对象独立编号，索引按写入顺序排列，正文和其他修订不参与单版回读。"""

    def __init__(self, project_dir: Path, kind: Literal["script", "timeline"], object_id: str):
        if (
            kind not in ("script", "timeline")
            or not object_id
            or not object_id.replace("-", "").replace("_", "").isalnum()
        ):
            raise ValueError("invalid revision object")
        self.directory = safe_join(project_dir, "revisions", kind, object_id)
        self._index = self.directory / "index.json"

    @contextmanager
    def _locked(self, *, create: bool = False) -> Generator[list[RevisionInfo]]:
        if create:
            self.directory.mkdir(parents=True, exist_ok=True)
        else:
            try:
                self._index.stat()
            except FileNotFoundError:
                yield []
                return
        with portalocker.Lock(self.directory / ".index.json.lock", flags=portalocker.LOCK_EX):
            try:
                data = self._index.read_bytes()
            except FileNotFoundError:
                yield []
            else:
                yield _history.validate_json(data)

    def history(self) -> tuple[RevisionInfo, ...]:
        with self._locked() as entries:
            return tuple(entries)

    @staticmethod
    def _find(entries: list[RevisionInfo], number: int) -> int:
        for index, entry in enumerate(entries):
            if entry.number == number:
                return index
        raise KeyError(number)

    def _path(self, number: int) -> Path:
        return self.directory / f"{number}.json"

    def read(self, number: int) -> Revision:
        with self._locked() as entries:
            info = entries[self._find(entries, number)]
            return Revision(**info.model_dump(), content=load_json(self._path(info.number)))

    @contextmanager
    def locked_latest_path(self, number: int) -> Generator[Path]:
        """更新当前修订的写稿断点时，读取方不能在正式稿提交或回滚前读到新断点。"""
        with self._locked() as entries:
            if not entries or entries[-1].number != number:
                raise KeyError(number)
            yield self._path(number)

    def append_rollback_paths(self, base: int) -> tuple[Path, ...]:
        """没有项目写日志时，外层正式写事务需要保护索引、新修订和这次可能裁剪的旧稿。"""
        entries = self.history()
        if entries and entries[-1].number != base:
            raise ValueError("revision index does not match current document")
        if not entries:
            return (self._index, self._path(1)) if base == 0 else (self._index, self._path(base), self._path(base + 1))
        return self._index, self._path(base + 1), *(self._path(e.number) for e in self._expired(entries, reserve=1))

    @staticmethod
    def _expired(entries: Sequence[RevisionInfo], *, reserve: int = 0) -> list[RevisionInfo]:
        cutoff = max(0, len(entries) + reserve - RECENT_LIMIT)
        # 窗口内的增量写稿还需要组首的前一版和其后的冲突证据。最后一批离开窗口时一起释放。
        keep_from = min((e.writing_base for e in entries[cutoff:] if e.writing_base is not None), default=None)
        return [
            item
            for item in entries[:cutoff]
            if not (item.was_restored or item.migrated or item.task_ids)
            and (keep_from is None or item.number < keep_from)
        ]

    def _publish(self, entries: list[RevisionInfo]) -> None:
        expired = self._expired(entries)
        numbers = {item.number for item in expired}
        kept = [item for item in entries if item.number not in numbers]
        paths = [self._path(item.number) for item in expired]
        if paths:
            track_write(*paths)
        atomic_write_bytes(self._index, _history.dump_json(kept))
        # 索引替换即提交。旧快照回收失败不能让调用方重复提交已生效的编辑。
        for path in paths:
            try:
                path.unlink(missing_ok=True)  # hard-delete: infra -- 超出保留期且无引用的修订日志
            except OSError:
                logger.warning("Failed to remove expired revision %s", path.name, exc_info=True)

    def _write(self, entries: list[RevisionInfo], info: RevisionInfo, content: dict[str, JsonValue]) -> RevisionInfo:
        path = self._path(info.number)
        atomic_write_json(path, content)
        try:
            self._publish([*entries, info])
        except Exception:
            path.unlink(missing_ok=True)  # hard-delete: rollback -- 索引未提交的新快照
            raise
        return info

    def append(
        self,
        content: dict[str, JsonValue],
        *,
        author: RevisionAuthor,
        summary: str,
        changed_ids: Sequence[str | int],
        anchors: Sequence[str | None] = (),
        moved_ids: Sequence[str] = (),
        generation_id: str | None = None,
        writing_base: int | None = None,
        restored_from: int | None = None,
        clip_count: int | None = None,
        created_at: str | None = None,
    ) -> RevisionInfo:
        with self._locked(create=True) as entries:
            if restored_from is not None:
                index = self._find(entries, restored_from)
                entries[index] = entries[index].model_copy(update={"was_restored": True})
            number = entries[-1].number + 1 if entries else 1
            start = None
            if generation_id:
                prior = next((e for e in reversed(entries) if e.generation_id == generation_id), None)
                start = (prior.generation_start or prior.number) if prior else number
            info = RevisionInfo(
                number=number,
                generation_start=start,
                writing_base=writing_base,
                author=author,
                summary=summary,
                changed_ids=tuple(changed_ids),
                anchors=tuple(anchors),
                moved_ids=tuple(moved_ids),
                generation_id=generation_id,
                restored_from=restored_from,
                clip_count=clip_count,
                created_at=created_at or datetime.now(UTC).isoformat(),
            )
            return self._write(entries, info, content)

    def restore(
        self, number: int, *, author: RevisionAuthor, summary: str, changed_ids: Sequence[str | int]
    ) -> RevisionInfo:
        """恢复来源永久保留，即使本次操作产生的新修订将来被清理。"""
        with self._locked() as entries:
            index = self._find(entries, number)
            source = entries[index]
            entries[index] = source.model_copy(update={"was_restored": True})
            info = RevisionInfo(
                number=entries[-1].number + 1,
                author=author,
                summary=summary,
                changed_ids=tuple(changed_ids),
                restored_from=source.number,
            )
            return self._write(entries, info, load_json(self._path(source.number)))

    def import_history(self, revisions: Sequence[Revision]) -> None:
        """在迁移写日志内一次发布完整历史，不覆盖已有修订。"""
        with self._locked(create=True) as entries:
            if entries:
                raise ValueError("revision history already present")
            for revision in revisions:
                path = self._path(revision.number)
                if path.exists() or (entries and revision.number <= entries[-1].number):
                    raise ValueError("unexpected revision number or existing snapshot")
                atomic_write_json(path, revision.content)
                entries.append(RevisionInfo(**revision.model_dump(exclude={"content", "migrated"}), migrated=True))
            self._publish(entries)

    def import_revision(self, revision: Revision) -> RevisionInfo:
        """按旧修订号升序迁入，允许历史跳号。"""
        with self._locked(create=True) as entries:
            if entries and revision.number <= entries[-1].number:
                raise ValueError("imported revision must follow the current revision")
            info = RevisionInfo(**revision.model_dump(exclude={"content", "migrated"}), migrated=True)
            return self._write(entries, info, revision.content)

    def clear_exported_tasks(self) -> None:
        """只用于归档临时副本。保留快照，移除属于原实例的任务引用。"""
        with self._locked() as entries:
            if any(item.task_ids for item in entries):
                detached = [
                    item.model_copy(update={"task_ids": frozenset(), "failed_enqueues": frozenset()})
                    for item in entries
                ]
                atomic_write_bytes(self._index, _history.dump_json(detached))

    def pin(self, number: int, task_id: str) -> None:
        with self._locked() as entries:
            index = self._find(entries, number)
            item = entries[index]
            entries[index] = item.model_copy(update={"task_ids": item.task_ids | {task_id}})
            self._publish(entries)

    def mark_failed_enqueue(self, number: int, task_id: str) -> None:
        """仅标记仍持有的引用。丢失提交响应时，任务可能已经执行完并释放。"""
        with self._locked() as entries:
            for index, item in enumerate(entries):
                if item.number == number and task_id in item.task_ids:
                    entries[index] = item.model_copy(update={"failed_enqueues": item.failed_enqueues | {task_id}})
                    self._publish(entries)
                    return

    def release(self, number: int, task_id: str) -> None:
        with self._locked() as entries:
            index = self._find(entries, number)
            item = entries[index]
            entries[index] = item.model_copy(
                update={"task_ids": item.task_ids - {task_id}, "failed_enqueues": item.failed_enqueues - {task_id}}
            )
            self._publish(entries)
