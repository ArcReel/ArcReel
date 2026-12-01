"""脚本条目离开正式脚本时，名下的媒体与版本历史移进项目回收站（``docs/adr/0107``）。

主动移除时按条目留存可恢复的结构快照。确认整份新剧本时，只归档被替换剧本、旧条目的文件及版本记录。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Iterable, Mapping
from pathlib import Path
from typing import Any

from lib.artifacts.formal_write import formal_write_transaction
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.artifacts.version_manager import VersionManager
from lib.infra.path_safety import try_safe_join
from lib.material.project_media import get_unversioned_media_locator
from lib.material.storage import MediaLocator
from lib.project import project_trash
from lib.project.project_trash import SCRIPT_ENTRY_KIND, SCRIPT_OVERWRITE_KIND
from lib.project.resource_paths import END_FRAME_RESOURCE_TYPE, resource_relative_path
from lib.script.item_excerpt import position_snapshot
from lib.speech.narration_config import POST_PRODUCTION, USE_TTS
from lib.speech.speech_presentation import presentation_artifact_paths

ENTRY_MEDIA_RESOURCE_TYPES: tuple[str, ...] = (
    "storyboards",
    END_FRAME_RESOURCE_TYPE,
    "videos",
    "reference_videos",
    "audio",
)


def entry_media_paths(entry_id: str) -> list[str]:
    """按条目编号命名的媒体与视频缩略图（项目内相对 POSIX 路径），不论是否存在。"""
    return [
        *(resource_relative_path(resource_type, entry_id) for resource_type in ENTRY_MEDIA_RESOURCE_TYPES),
        f"thumbnails/scene_{entry_id}.jpg",
        f"reference_videos/thumbnails/{entry_id}.jpg",
    ]


def entry_derived_paths(episode: int, entry_id: str) -> list[str]:
    """条目的字幕草稿与呈现（两种配音方式各一份），不论是否存在；集号或编号不成立时没有。"""
    try:
        return [
            rel
            for variant in (POST_PRODUCTION, USE_TTS)
            for rel in presentation_artifact_paths(episode, entry_id, variant)
        ]
    except ValueError:
        return []


def _existing_project_files(project_dir: Path, candidates: Iterable[str]) -> list[str]:
    return [
        rel
        for rel in dict.fromkeys(candidates)
        if (path := try_safe_join(project_dir, rel)) is not None and path.is_file() and not path.is_symlink()
    ]


def entry_media_locators(project_dir: Path, entry_id: str) -> list[MediaLocator]:
    """``project_dir`` 中属于这个条目的无版本媒体存储定位（如分镜尾帧）。"""
    found: list[MediaLocator] = []
    for rel in entry_media_paths(entry_id):
        if try_safe_join(project_dir, rel) is None:
            continue
        locator = get_unversioned_media_locator(project_dir, rel)
        if locator is not None:
            found.append(locator)
    return found


def entry_files(project_dir: Path, episode: int, entry_id: str) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """``project_dir`` 里属于这个条目的普通文件与版本记录；删除时取当前项目，恢复时取迁移后的临时项目。

    编号来自盘上的剧本，不可信任：解析不出项目内路径的编号没有文件。
    """
    versions = VersionManager(project_dir)
    history = versions.resource_records((resource_type, entry_id) for resource_type in ENTRY_MEDIA_RESOURCE_TYPES)
    candidates = [
        *entry_media_paths(entry_id),
        *entry_derived_paths(episode, entry_id),
        *versions.snapshot_files(history),
    ]
    return _existing_project_files(project_dir, candidates), history


def archive_script_overwrite(
    project_dir: Path,
    episode: int,
    filename: str,
    removed_ids: Collection[str],
    before: Mapping[str, bytes],
    then: Callable[[], None] | None,
) -> None:
    versions = VersionManager(project_dir)
    resources = [(kind, uid) for uid in removed_ids for kind in ENTRY_MEDIA_RESOURCE_TYPES]
    with formal_write_transaction(versions.versions_file):
        history = versions.resource_records(resources)
        media_locators = [locator for uid in removed_ids for locator in entry_media_locators(project_dir, uid)]
        candidates = [
            path for uid in removed_ids for path in (*entry_media_paths(uid), *entry_derived_paths(episode, uid))
        ]
        candidates.extend(versions.snapshot_files(history))
        files = _existing_project_files(project_dir, candidates)
        from lib.material.work_files import archived_remote_files

        remote = archived_remote_files(history)
        script = f"scripts/{filename}"
        archived = {script: before[script]}
        if history:
            archived["versions/versions.json"] = json.dumps(history, ensure_ascii=False).encode()
        record = project_trash.record_deletion(
            project_dir,
            {"kind": SCRIPT_OVERWRITE_KIND, "episode": episode, "path": script},
            files,
            archived_bytes=archived,
            remote_files=tuple(rel for rel in remote if rel in candidates),
            media_locators=media_locators,
            download_only=True,
        )
        try:
            if history:
                versions.detach_resources(_resources(history))
            if media_locators:
                sqlite_store = SQLiteHistory(project_dir)
                for locator in media_locators:
                    sqlite_store.delete_media_locator(locator.path)
            if then is not None:
                then()
        except BaseException:
            project_trash.withdraw(project_dir, record.id, moved_files=files)
            raise


def trash_entries(
    project_dir: Path,
    *,
    episode: int,
    script_file: str,
    entries: Mapping[str, str],
    before: Mapping[str, bytes],
    removed: Collection[str] = (),
    then: Callable[[], None] | None = None,
) -> list[project_trash.TrashRecord]:
    """把这些条目（编号 → 条目数组键）名下的文件移进项目回收站，每个条目一条删除记录，最后执行 ``then``。

    调用方持该剧本的锁与项目锁，在剧本写入的同一临界区里、产物清单撤登记之前调用（``then`` 传入撤登记），
    快照里的清单与版本历史才带着条目的登记；``before`` 是同一临界区里已改写的结构文件（剧本、``project.json``）
    的改前内容。``removed`` 是其中被结构移除的条目，没有文件也建记录。任一步失败时撤回已建的记录、版本历史回到调用前，异常照常抛出，由调用方的写事务回滚剧本。
    """
    versions = VersionManager(project_dir)
    sqlite_store = SQLiteHistory(project_dir)
    records: list[project_trash.TrashRecord] = []
    script_before = _script_before(before, script_file)
    detached = []
    shared_snapshot: dict[str, Path] | None = {} if versions.sqlite.path.is_file() else None
    with formal_write_transaction(versions.versions_file):
        try:
            for entry_id, item_kind in entries.items():
                files, history = entry_files(project_dir, episode, entry_id)
                media_locators = entry_media_locators(project_dir, entry_id)
                if not files and not media_locators and entry_id not in removed:
                    continue
                obj = {
                    "kind": SCRIPT_ENTRY_KIND,
                    "id": entry_id,
                    "episode": episode,
                    "script_file": script_file,
                    "item_kind": item_kind,
                    **position_snapshot(script_before, entry_id),
                }
                records.append(
                    project_trash.record_deletion(
                        project_dir,
                        obj,
                        files,
                        snapshot=True,
                        before=before,
                        histories=history,
                        media_locators=media_locators,
                        shared_snapshot=shared_snapshot,
                    )
                )
                for locator in media_locators:
                    sqlite_store.delete_media_locator(locator.path)
                if shared_snapshot is not None:
                    detached.extend(_resources(history))
                else:
                    versions.detach_resources(_resources(history))
            if detached:
                versions.detach_resources(detached)
            if then is not None:
                then()
        except BaseException:
            for record in reversed(records):
                project_trash.withdraw(project_dir, record.id)
            raise
    return records


def _script_before(before: Mapping[str, bytes], script_file: str) -> Mapping[str, Any]:
    """改写前的剧本；读不出时为空，记录不带称呼快照。"""
    try:
        script = json.loads(before.get(f"scripts/{script_file}", b"{}"))
    except ValueError:
        return {}
    return script if isinstance(script, Mapping) else {}


def _resources(history: Mapping[str, Mapping[str, Any]]) -> Iterable[tuple[str, str]]:
    return ((resource_type, resource_id) for resource_type, bucket in history.items() for resource_id in bucket)
