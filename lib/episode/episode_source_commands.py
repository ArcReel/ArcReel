"""本集原文的读取、写入和整本原文的追加。"""

from contextlib import ExitStack, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from lib.episode.episode_ids import allocate_episode_ids
from lib.episode.episode_paths import episode_script_filename, episode_script_relpath, episode_source_path
from lib.episode.episode_sources import (
    SOURCE_ORIGIN_FIELD,
    WHOLE_SOURCE_FILES_KEY,
    SourceOrigin,
    archive_episode_file_path,
    discover_sources,
    episode_source_origin,
    is_whole_source_file_path,
    remaining_sources,
)
from lib.episode.source_kinds import (
    DEFAULT_SOURCE_KIND,
    SourceKind,
    entry_source_kind,
    record_episode_kind,
    whole_source_file_kind,
)
from lib.episode.source_text import SourceDoc, normalize_source_text, parse_positive_episode_num
from lib.infra.content_digest import canonical_json_digest
from lib.infra.json_io import atomic_write_bytes
from lib.infra.project_write_journal import track_write
from lib.project.project_change_hints import emit_project_change_hint

if TYPE_CHECKING:
    from lib.project.project_manager import ProjectManager


class EpisodeSourceError(ValueError):
    """集原文登记被拒；``code`` 是稳定的原因码，入口据此映射状态码与文案。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def register_whole_source_file(project: dict, rel: str, *, source_kind: SourceKind | None = None) -> None:
    if not is_whole_source_file_path(rel):
        raise EpisodeSourceError("source_name_reserved", "文件名无效")
    files = project.setdefault(WHOLE_SOURCE_FILES_KEY, [])
    for item in files:
        if isinstance(item, dict) and item.get("source_file") == rel:
            if source_kind is not None:
                item["source_kind"] = source_kind
            return
    files.append({"source_file": rel, "source_kind": source_kind or DEFAULT_SOURCE_KIND})


def write_episode_source_file(
    project_dir: Path, episode: int, text: str, *, archive_existing: bool, undo: ExitStack
) -> Path | None:
    """同名的未登记文件永久留底。改写本集时返回临时备份，调用方在登记成功后清理。"""
    path = episode_source_path(project_dir, episode)
    if path.is_symlink():
        raise EpisodeSourceError("episode_source_symlink", f"集（id={episode}）的集文件是符号链接，拒绝写入")
    backup = None
    if path.exists():
        backup = archive_episode_file_path(path)
        # 改名前记录原件。磁盘满时锁内撤销只需改名，不必重写正文。
        track_write(path, backup)
        path.replace(backup)
        undo.callback(backup.replace, path)
    else:
        undo.callback(path.unlink, missing_ok=True)
    atomic_write_bytes(path, text.encode("utf-8"))
    return None if archive_existing else backup


def _require_text(text: str) -> str:
    normalized = normalize_source_text(text)
    if not normalized.strip():
        raise EpisodeSourceError("episode_source_empty", "集原文不能为空")
    return normalized


def add_own_source_episode(
    project_dir: Path,
    project: dict[str, Any],
    text: str,
    *,
    undo: ExitStack,
    title: str = "",
    source_kind: SourceKind | None = None,
) -> int:
    """在 ``locked_source_registration`` 块内登记一集自带原文的集：分配新集 ID、写集文件、接在播出顺序末尾。

    盘上与新集 ID 同名、没有登记的 ``episode_N.txt`` 先改名留底，不被覆盖。新集记
    ``source_kind``，缺省为小说。返回新集 ID。
    """
    if project.get("content_mode") == "ad":
        raise EpisodeSourceError("episode_manage_ad_episode_locked", "广告项目只有一集")
    normalized = _require_text(text)
    (episode,) = allocate_episode_ids(project, 1)
    write_episode_source_file(project_dir, episode, normalized, archive_existing=True, undo=undo)
    raw_episodes = project.get("episodes")
    episodes = list(raw_episodes) if isinstance(raw_episodes, list) else []
    entry: dict[str, Any] = {
        "episode": episode,
        "title": title,
        "script_file": episode_script_relpath(episode),
        SOURCE_ORIGIN_FIELD: SourceOrigin.OWN.value,
    }
    record_episode_kind(project, entry, source_kind)
    episodes.append(entry)
    project["episodes"] = episodes
    return episode


class SourceReplacement(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    old_text: str = Field(min_length=1, description="必须在当前本集原文中恰好出现一次")
    new_text: str


class SourceEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    revision: str = Field(min_length=1, description="get_episode_source 实际读到的 revision，冲突时重新读取")
    text: str | None = None
    replacements: list[SourceReplacement] | None = Field(default=None, min_length=1)
    source_kind: SourceKind | None = None

    @model_validator(mode="after")
    def check_change(self):
        if self.text is not None and self.replacements is not None:
            raise ValueError("text 与 replacements 不能同时提供")
        if self.text is None and not self.replacements and not self.source_kind:
            raise ValueError("请提供原文、局部替换或原文类型")
        return self


class EpisodeSource(BaseModel):
    episode_id: int
    text: str
    source_kind: SourceKind
    revision: str


def _entry(project: dict, episode: int) -> dict:
    for entry in project.get("episodes", []):
        if parse_positive_episode_num(entry.get("episode")) == episode:
            return entry
    raise EpisodeSourceError("episode_not_found", "找不到这一集")


def episode_source_snapshot(root: Path, project: dict, episode: int) -> EpisodeSource:
    """在调用方的项目锁内读同一份原文与基线。未写过的原文也有基线。"""
    entry = _entry(project, episode)
    path = episode_source_path(root, episode)
    if path.is_symlink():
        raise EpisodeSourceError("episode_source_symlink", "原文文件是符号链接")
    text = ""
    if episode_source_origin(entry) is SourceOrigin.OWN:
        text = normalize_source_text(path.read_text(encoding="utf-8"))
    kind = entry_source_kind(project, entry) or "novel"
    revision = entry.get("source_revision") or canonical_json_digest([episode, text, kind])
    return EpisodeSource(episode_id=episode, text=text, source_kind=kind, revision=revision)


def read_episode_source(pm: ProjectManager, name: str, episode: int) -> EpisodeSource:
    with pm.locked_source_mutation(name) as folder:
        return episode_source_snapshot(folder.parent, pm.load_project(name), episode)


def set_episode_source_text(pm: ProjectManager, name: str, episode: int, edit: SourceEdit) -> EpisodeSource:
    remapped = False
    with (
        pm.script_lock(name, episode_script_filename(episode)),
        pm.locked_source_registration(name) as (folder, project, undo),
    ):
        current = episode_source_snapshot(folder.parent, project, episode)
        if edit.revision != current.revision:
            raise EpisodeSourceError("episode_source_conflict", "本集原文已更新。请重新读取并核对修改。")
        text = current.text if edit.text is None else edit.text
        edits = []
        for replacement in edit.replacements or ():
            old = normalize_source_text(replacement.old_text)
            if text.find(old) < 0 or text.find(old) != text.rfind(old):
                raise EpisodeSourceError("episode_source_match", "替换片段须在原文中恰好出现一次。")
            updated = normalize_source_text(text.replace(old, replacement.new_text, 1))
            edits.append((text, updated))
            text = updated
        text = _require_text(text)
        kind = edit.source_kind or current.source_kind
        if (text, kind) == (current.text, current.source_kind):
            return current
        entry = _entry(project, episode)
        backup = None
        if text != current.text:
            backup = write_episode_source_file(
                folder.parent, episode, text, archive_existing=not current.text, undo=undo
            )
            if entry.get("script_file"):
                remapped = pm.remap_source_locked(name, episode, edits or [(current.text, text)], undo)
        entry.update(source_origin="own", source_kind=kind, source_revision=uuid4().hex)
        result = EpisodeSource(episode_id=episode, text=text, source_kind=kind, revision=entry["source_revision"])
    if remapped:
        emit_project_change_hint(name, changed_paths=[episode_script_relpath(episode)])
    if backup is not None:
        with suppress(OSError):
            backup.unlink()
    return result


class ExhaustedSource(BaseModel):
    exhausted: Literal[True] = True
    text: str


class Remainder(BaseModel):
    exhausted: Literal[False] = False
    source_file: str
    offset: int
    text: str
    source_kind: SourceKind
    revision: str


def remainder(project: dict, docs: list[SourceDoc]) -> Remainder | None:
    remaining = remaining_sources(project, docs)
    if not remaining:
        return None
    doc = remaining[0]
    if doc is None:
        raise EpisodeSourceError("whole_source_unavailable", "无法读取待切分的整本原文。请检查原文文件后重试。")
    offset = next(len(item.text) for item in docs if item.rel_path == doc.rel_path) - len(doc.text)
    kind = whole_source_file_kind(project, doc.rel_path) or "novel"
    revision = canonical_json_digest([doc.rel_path, offset, doc.text, kind])
    return Remainder(source_file=doc.rel_path, offset=offset, text=doc.text, source_kind=kind, revision=revision)


def read_whole_source(pm: ProjectManager, name: str) -> Remainder | ExhaustedSource | None:
    with pm.locked_source_mutation(name) as folder:
        project = pm.load_project(name)
        docs = discover_sources(folder.parent, project)
        current = remainder(project, docs)
        if current or not docs:
            return current
        return ExhaustedSource(text="\n\n".join(doc.text for doc in docs))


class UncutRange(BaseModel):
    source_file: str
    start: int
    end: int


class SourceWindow(BaseModel):
    source_file: str | None = None
    source_kind: SourceKind | None = None
    revision: str | None = None
    offset: int = 0
    limit: int
    total_length: int = 0
    text: str = ""
    next_cursor: int | None = None
    remaining_ranges: list[UncutRange] = Field(default_factory=list)


def read_source_window(
    pm: ProjectManager, name: str, offset: int | None = None, limit: int = 5000, revision: str | None = None
) -> SourceWindow:
    with pm.locked_source_mutation(name) as folder:
        project = pm.load_project(name)
        docs = discover_sources(folder.parent, project)
        current = remainder(project, docs)
        if revision is not None and (current is None or current.revision != revision):
            raise EpisodeSourceError("source_cut_conflict", "切分进度已更新，请重新读取余段。")
        if current is None:
            return SourceWindow(limit=limit)
        lengths = {doc.rel_path: len(doc.text) for doc in docs}
        total = lengths[current.source_file]
        start = current.offset if offset is None else offset
        if not current.offset <= start <= total:
            raise EpisodeSourceError("source_offset_invalid", f"offset 须在 {current.offset} 到 {total} 之间。")
        end = min(start + limit, total)
        return SourceWindow(
            source_file=current.source_file,
            source_kind=current.source_kind,
            revision=current.revision,
            offset=start,
            limit=limit,
            total_length=total,
            text=current.text[start - current.offset : end - current.offset],
            next_cursor=end if end < total else None,
            remaining_ranges=[
                UncutRange(
                    source_file=doc.rel_path, start=lengths[doc.rel_path] - len(doc.text), end=lengths[doc.rel_path]
                )
                for doc in remaining_sources(project, docs)
                if doc is not None
            ],
        )


def cut_episodes(
    pm: ProjectManager, name: str, revision: str, cuts: list[tuple[int, dict]], *, absolute: bool = False
) -> tuple[list[int], dict, bool, int]:
    """手动或模型切分同一余段。终点按 Unicode 码点计数，默认相对余段，absolute 时相对文件开头。"""
    with pm.locked_source_registration(name) as (folder, project, undo):
        docs = discover_sources(folder.parent, project)
        current = remainder(project, docs)
        if not current or revision != current.revision:
            raise EpisodeSourceError("source_cut_conflict", "切分进度已更新，请重新读取余段。")
        start = 0
        ids = []
        for end, metadata in cuts:
            if absolute:
                end -= current.offset
            if not start < end <= len(current.text):
                raise EpisodeSourceError("source_end_invalid", "请选择待切原文中的终点。")
            number = add_own_source_episode(
                folder.parent, project, current.text[start:end], undo=undo, source_kind=current.source_kind
            )
            project["episodes"][-1].update(metadata, cut_from=current.source_file)
            ids.append(number)
            start = end
        cursor = {"source_file": current.source_file, "offset": current.offset + start}
        project["split_position"] = cursor
        return ids, cursor, not remaining_sources(project, docs), len(project["episodes"])
