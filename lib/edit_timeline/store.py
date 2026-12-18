"""剪辑时间线的文件存储：``edit_timelines/episode_{N}/{timeline_id}.json``，每条一个文件。

同集的名称分配持集锁。编辑、恢复和渲染引用按时间线 ID 加锁，再取修订索引锁。
"""

import json
import logging
import os
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from lib.artifacts.formal_write import formal_write_transaction
from lib.edit_timeline.errors import EditTimelineError
from lib.edit_timeline.model import (
    EDIT_TIMELINE_DOCUMENT_SCHEMA,
    EditTimelineDocument,
    TimelineRevision,
    is_timeline_id,
)
from lib.infra.json_io import atomic_write_json
from lib.material.materials import MaterialRecord, read_index
from lib.project.focus import TimelineTarget
from lib.project.project_activity import record_project_activity
from lib.project.project_change_hints import build_change_label, emit_project_change_batch
from lib.project.project_manager import ProjectManager
from lib.project.revision_store import RevisionStore

logger = logging.getLogger(__name__)

EDIT_TIMELINES_DIRNAME = "edit_timelines"


def document_relpath(episode: int, timeline_id: str) -> str:
    """一条剪辑时间线文档的项目内相对路径。"""
    return f"{EDIT_TIMELINES_DIRNAME}/episode_{episode}/{timeline_id}.json"


def episode_timeline_dirs(project_dir: Path, episode: int | None = None) -> list[tuple[int, Path]]:
    root = project_dir / EDIT_TIMELINES_DIRNAME
    if not root.is_dir():
        return []
    found: list[tuple[int, Path]] = []
    with os.scandir(root) as entries:
        for entry in entries:
            prefix, _, number = entry.name.partition("_")
            if prefix != "episode" or not number.isdecimal():
                continue
            value = int(number)
            if value >= 1 and (episode is None or value == episode) and entry.is_dir():
                found.append((value, Path(entry.path)))
    return sorted(found)


def episode_timeline_dir_index(project_dir: Path) -> dict[int, list[Path]]:
    by_episode: dict[int, list[Path]] = {}
    for number, directory in episode_timeline_dirs(project_dir):
        by_episode.setdefault(number, []).append(directory)
    return by_episode


def timeline_ids_in(directory: Path) -> list[str]:
    """按正式文档名列出本集时间线 ID，不计迁移备份。"""
    return sorted(path.stem for path in directory.glob("*.json") if is_timeline_id(path.stem))


def _legacy_bgm_map(root: Path, prepared: list[MaterialRecord] | None) -> dict[Any, MaterialRecord]:
    return {
        (m.source_detail or {}).get("bgm_id"): m
        for m in (prepared if prepared is not None else read_index(root))
        if m.source_kind == "legacy_bgm"
    }


def upgrade_content(
    root: Path, content: dict[str, Any], *, prepared: list[MaterialRecord] | None = None
) -> dict[str, Any]:
    """旧快照只在读取时转换，保留未能映射的 BGM 身份和原剪辑区间；后续读到已登记的旧 BGM 时自动补齐。"""
    for clip in content.get("clips", ()):
        if "unit_id" in clip:
            clip["source"] = {"kind": "shot", "unit_id": clip.pop("unit_id")}
    if "bgm" in content:
        tracks = content.pop("bgm")
        legacy = _legacy_bgm_map(root, prepared) if tracks else {}
        for track in tracks:
            old = track.pop("bgm_id")
            item = legacy.get(old)
            track.update(
                role="music",
                material_id=item.id if item else old,
                content_version_id=item.content_version_id if item else None,
            )
            if not item:
                track["legacy_bgm_id"] = old
        content["audio_clips"] = tracks
    else:
        unresolved = [
            track
            for track in content.get("audio_clips", ())
            if isinstance(track, dict) and track.get("legacy_bgm_id") and not track.get("content_version_id")
        ]
        if unresolved:
            legacy = _legacy_bgm_map(root, prepared)
            for track in unresolved:
                item = legacy.get(track["legacy_bgm_id"])
                if item:
                    track["material_id"] = item.id
                    track["content_version_id"] = item.content_version_id
                    track.pop("legacy_bgm_id", None)
    return content


def _parse_document(
    path: Path, read_bytes: Callable[[Path], bytes] = Path.read_bytes, *, material_root: Path | None = None
) -> EditTimelineDocument:
    try:
        raw = json.loads(read_bytes(path).decode("utf-8"))
        if raw.get("schema_version") == 2:
            raw["schema_version"] = EDIT_TIMELINE_DOCUMENT_SCHEMA
            raw["next_audio_number"] = raw.pop("next_bgm_number", 1)
            upgrade_content(material_root or path.parents[2], raw["latest"]["content"])
        elif raw.get("schema_version") == EDIT_TIMELINE_DOCUMENT_SCHEMA and isinstance(raw.get("latest"), dict):
            content = raw["latest"].get("content")
            if isinstance(content, dict):
                upgrade_content(material_root or path.parents[2], content)
        document = EditTimelineDocument.model_validate(raw)
    except (OSError, ValueError, ValidationError, KeyError, AttributeError, TypeError) as exc:
        raise EditTimelineError("timeline_invalid", f"剪辑时间线文件无法解析：{path.name}", file=path.name) from exc
    if document.id != path.stem:
        raise EditTimelineError("timeline_invalid", f"剪辑时间线文件与其 ID 不一致：{path.name}", file=path.name)
    return document


class EditTimelineStore:
    def __init__(self, projects: ProjectManager, project_name: str) -> None:
        self._projects = projects
        self._project_name = project_name
        self._project_dir = projects.get_project_path(project_name)
        self._root = self._project_dir / EDIT_TIMELINES_DIRNAME

    def _episode_dir(self, episode: int) -> Path:
        return self._root / f"episode_{episode}"

    def _episode_dirs(self, episode: int | None = None) -> list[tuple[int, Path]]:
        return episode_timeline_dirs(self._project_dir, episode)

    @staticmethod
    def _parse(path: Path) -> EditTimelineDocument:
        return _parse_document(path)

    def list_documents(
        self,
        episode: int | None = None,
        *,
        strict: bool = False,
        episode_dirs: Sequence[Path] | None = None,
    ) -> list[EditTimelineDocument]:
        """列出剪辑时间线（按集、再按创建时间）。

        无法解析的文件默认跳过并记日志；``strict`` 时抛出 ``timeline_invalid``。
        """
        documents: list[EditTimelineDocument] = []
        targets = (
            [(episode, directory) for directory in episode_dirs]
            if episode is not None and episode_dirs is not None
            else self._episode_dirs(episode)
        )
        for number, directory in targets:
            for path in sorted(directory.glob("*.json")):
                if not is_timeline_id(path.stem):
                    continue
                try:
                    document = self._parse(path)
                except EditTimelineError:
                    if strict:
                        raise
                    logger.warning("跳过无法解析的剪辑时间线文件: %s", path, exc_info=True)
                    continue
                if document.episode == number:
                    documents.append(document)
        documents.sort(key=lambda document: (document.episode, document.created_at, document.id))
        return documents

    def timeline_ids(self, episode: int) -> list[str]:
        return timeline_ids_in(self._episode_dir(episode))

    def has_documents(self, episode: int) -> bool:
        """该集目录下有没有剪辑时间线文件；只看文件名，不解析内容，供只要计数口径的广度视图使用。"""
        directory = self._episode_dir(episode)
        if not directory.is_dir():
            return False
        return any(is_timeline_id(path.stem) for path in directory.glob("*.json"))

    def find(self, timeline_id: str) -> EditTimelineDocument:
        if is_timeline_id(timeline_id):
            for number, directory in self._episode_dirs():
                path = directory / f"{timeline_id}.json"
                if path.is_file():
                    document = self._parse(path)
                    if document.episode != number:
                        raise EditTimelineError(
                            "timeline_invalid", f"剪辑时间线文件与所在集不一致：{path.name}", file=path.name
                        )
                    return document
        raise EditTimelineError("timeline_not_found", f"剪辑时间线「{timeline_id}」不存在", timeline_id=timeline_id)

    @contextmanager
    def locked_episode(self, episode: int) -> Generator[None]:
        """串行化同一集剪辑时间线的写入。"""
        with self._projects.file_lock(self._episode_dir(episode)):
            yield

    @contextmanager
    def _timeline_lock(self, timeline_id: str, *, blocking: bool = True) -> Generator[None]:
        if not is_timeline_id(timeline_id):
            raise EditTimelineError("timeline_not_found", "剪辑时间线不存在", timeline_id=timeline_id)
        with self._projects.file_lock(self._root / timeline_id, blocking=blocking):
            yield

    @contextmanager
    def locked_timeline(self, timeline_id: str, *, blocking: bool = True) -> Generator[EditTimelineDocument]:
        with self._timeline_lock(timeline_id, blocking=blocking):
            yield self.find(timeline_id)

    @contextmanager
    def locked_render_pins(self, timeline_id: str) -> Generator[dict[str, int]]:
        """在时间线锁内读取该剪法的任务与修订对应关系。"""
        with self._timeline_lock(timeline_id):
            history = RevisionStore(self._project_dir, "timeline", timeline_id)
            yield {task: item.number for item in history.history() for task in item.task_ids}

    def render_pin_snapshot(self, timeline_id: str) -> tuple[dict[str, int], set[str]]:
        with self._timeline_lock(timeline_id):
            entries = RevisionStore(self._project_dir, "timeline", timeline_id).history()
            return (
                {task: item.number for item in entries for task in item.task_ids},
                {task for item in entries for task in item.task_ids & item.guarded_enqueues},
            )

    def release_finished(self, timeline_id: str, finished: dict[str, int]) -> None:
        # 查询队列时已放开文件锁。保留其间新增的引用，跳过已由正常终态处理释放的任务。
        with self.locked_render_pins(timeline_id) as pins:
            history = RevisionStore(self._project_dir, "timeline", timeline_id)
            for task, number in finished.items():
                if pins.get(task) == number:
                    history.release(number, task)

    def revisions(self, document: EditTimelineDocument) -> RevisionStore:
        return RevisionStore(self._project_dir, "timeline", document.id)

    def read_revision(self, document: EditTimelineDocument, number: int | None) -> TimelineRevision:
        if number is None or number == document.latest.number:
            return document.latest
        try:
            revision = self.revisions(document).read(number)
        except (OSError, ValueError) as exc:
            raise EditTimelineError("timeline_invalid", "修订无法读取", file=f"{document.id}/{number}.json") from exc
        except KeyError as exc:
            raise EditTimelineError(
                "revision_not_found",
                f"剪辑时间线「{document.id}」没有修订 {number}",
                timeline_id=document.id,
                revision=number,
                latest_revision=document.latest.number,
            ) from exc
        try:
            return TimelineRevision.model_validate(
                {
                    **revision.model_dump(include={"number", "author", "summary", "created_at", "restored_from"}),
                    "content": upgrade_content(self._project_dir, revision.content),
                    "parent": number - 1 if number > 1 else None,
                    "changed_clip_ids": revision.changed_ids or None,
                }
            )
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise EditTimelineError("timeline_invalid", "修订无法读取", file=f"{document.id}/{number}.json") from exc

    def load(self, timeline_id: str, number: int | None) -> tuple[EditTimelineDocument, TimelineRevision]:
        with self.locked_timeline(timeline_id) as document:
            return document, self.read_revision(document, number)

    def write(self, document: EditTimelineDocument, *, rename: bool = False) -> None:
        """新建持集锁，后续写持该时间线锁。快照和索引先落盘，最后替换正文。"""
        path = self._episode_dir(document.episode) / f"{document.id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        latest = document.latest
        if rename:
            atomic_write_json(path, document.model_dump(mode="json"))
        else:
            store = self.revisions(document)
            with formal_write_transaction(path, *store.append_rollback_paths(latest.number - 1)):
                info = store.append(
                    latest.content.model_dump(mode="json"),
                    author=latest.author,
                    summary=latest.summary,
                    changed_ids=latest.changed_clip_ids or (),
                    restored_from=latest.restored_from,
                    created_at=latest.created_at,
                    clip_count=len(latest.content.clips),
                )
                if info.number != latest.number:
                    raise EditTimelineError("timeline_invalid", "修订索引与正文不一致", file=path.name)
                atomic_write_json(path, document.model_dump(mode="json"))
        self.changed(
            document.episode,
            target=TimelineTarget(episode_id=document.episode, timeline_id=document.id, version=document.latest.number),
        )

    def changed(self, episode: int, *, target: TimelineTarget | None = None) -> None:
        """该集的剪辑时间线有增删改：记项目活动并发刷新信号。"""
        record_project_activity(self._project_dir)
        emit_project_change_batch(
            self._project_name,
            [
                {
                    "entity_type": "episode",
                    "action": "updated",
                    "entity_id": str(episode),
                    "episode": episode,
                    **build_change_label("episode", episode=episode),
                    "target": target.model_dump() if target else None,
                    "fields": ["edit_timelines"],
                    "important": False,
                }
            ],
        )


def read_timeline_document(
    project_dir: Path,
    episode: int,
    timeline_id: str,
    *,
    read_bytes: Callable[[Path], bytes] = Path.read_bytes,
    material_root: Path | None = None,
) -> EditTimelineDocument | None:
    """按集与 ID 直接读一条剪辑时间线；文件不存在、无法解析或与所在集不一致时返回 None。

    供只持有项目目录的读方（产物时效判定）使用，不取集锁。
    """
    if not is_timeline_id(timeline_id):
        return None
    path = project_dir / EDIT_TIMELINES_DIRNAME / f"episode_{episode}" / f"{timeline_id}.json"
    if not path.is_file():
        return None
    try:
        document = _parse_document(path, read_bytes, material_root=material_root)
    except EditTimelineError:
        return None
    return document if document.episode == episode else None


__all__ = [
    "EDIT_TIMELINES_DIRNAME",
    "EditTimelineStore",
    "document_relpath",
    "episode_timeline_dir_index",
    "episode_timeline_dirs",
    "read_timeline_document",
    "timeline_ids_in",
    "upgrade_content",
]
