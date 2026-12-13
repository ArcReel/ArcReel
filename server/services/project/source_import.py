"""统一导入原文，首次导入后生成故事设定，生成失败不撤销原文。"""

from pathlib import Path
from typing import Any

from lib.episode.episode_paths import episode_source_relpath
from lib.episode.episode_source_commands import (
    EpisodeSourceError,
    add_own_source_episode,
    claim_story,
    register_whole_source_file,
)
from lib.episode.episode_sources import SOURCE_REMAINING_KEY, whole_source_files
from lib.episode.source_kinds import SourceKind
from lib.episode.source_text import is_episode_filename
from lib.episode.source_trash import trash_source_file
from lib.project.project_manager import ProjectManager
from lib.script.source_loader import OnConflict, SourceLoader


def import_source(
    manager: ProjectManager,
    name: str,
    path: Path,
    filename: str,
    kind: SourceKind | None,
    on_conflict: OnConflict,
    role: str,
) -> tuple[dict[str, Any], bool]:
    if Path(filename).name != filename or "\\" in filename or filename.startswith("."):
        raise EpisodeSourceError("source_name_reserved", "文件名无效")
    if role == "episode":
        extracted = SourceLoader.extract(path, original_filename=filename)
        with manager.locked_source_registration(name) as (folder, project, undo):
            first = claim_story(project)
            episode = add_own_source_episode(folder.parent, project, extracted.text, undo=undo, source_kind=kind)
            rel = episode_source_relpath(episode)
            return {"episode": episode, "filename": Path(rel).name, "path": rel, "original_filename": filename}, first
    normalized = f"{Path(filename).stem}.txt"
    if is_episode_filename(normalized) or normalized.startswith(("_", ".")):
        raise EpisodeSourceError("source_name_reserved", "请换一个文件名")
    with manager.locked_source_registration(name) as (folder, project, undo):
        first = claim_story(project)
        if project.get("content_mode") == "ad":
            raise EpisodeSourceError("episode_manage_ad_episode_locked", "广告项目只有一集")
        if on_conflict == "replace":
            rel = f"source/{normalized}"
            files = whole_source_files(project)
            cursor = project.get("split_position")
            if cursor and rel in files and files.index(rel) <= files.index(cursor["source_file"]):
                raise EpisodeSourceError("source_cut_conflict", "已切分的整本原文只供参考。")
            trash_source_file(folder.parent, rel, undo)
            project.pop(SOURCE_REMAINING_KEY, None)
        result = SourceLoader.load(path, folder, original_filename=filename, on_conflict=on_conflict)
        # hard-delete: rollback -- 撤销本次写入，旧文件由回收站放回
        undo.callback(result.normalized_path.unlink, missing_ok=True)
        if result.raw_path is not None:
            # hard-delete: rollback -- 撤销原始上传件
            undo.callback(result.raw_path.unlink, missing_ok=True)
        rel = f"source/{result.normalized_path.name}"
        if not result.normalized_path.read_text(encoding="utf-8").strip():
            raise EpisodeSourceError("episode_source_empty", "原文不能为空")
        register_whole_source_file(project, rel, source_kind=kind)
        return {
            "path": rel,
            "filename": result.normalized_path.name,
            "normalized": True,
            "original_kept": result.raw_path is not None,
            "original_filename": filename,
            "used_encoding": result.used_encoding,
            "chapter_count": result.chapter_count,
        }, first
