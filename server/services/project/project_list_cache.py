"""项目列表（``GET /api/v1/projects``）的按项目 stat-stamp 摘要缓存。

大厅每次刷新都要遍历全部项目并汇总封面、注册态产物计数、剪辑/导出状态与最近活动时间。
在百项目账号下，逐项目读 JSON、读产物清单并遍历内容目录会触发数万次系统调用。

本缓存以廉价文件系统 stat 印记（``project.json``、``.artifact_manifest.json``、
``.last_activity``、``.migration_failure.json``、``scripts/*.json``、``edit_timelines/``、
``renders/``、项目记忆目录与顶层内容/资产目录 mtime，外加命中时校验封面原文件 stat）
为键，按项目目录缓存语言无关的列表项骨架：
- 读盘前后各采一次印记，仅前后一致时写入缓存，避免把写入中途的半成品状态写入缓存；
- 存在 ``repair_reason`` 时在返回前经当前请求的 ``translate`` 现地化，保证缓存跨语言安全；
- 固定容量 LRU，进程内线程安全。
"""

import json
import logging
import os
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Any

from lib.agent.agent_memory_paths import project_memory_dir
from lib.artifacts.artifact_manifest import MANIFEST_FILENAME
from lib.infra.content_digest import FileIdentity, file_identity
from lib.infra.path_safety import try_safe_join
from lib.project.project_activity import ACTIVITY_FILENAME
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import MIGRATION_FAILURE_FILENAME
from lib.project.project_summary import ProjectSummaryService
from server.services.project.episode_display import present_episode_diagnostics
from server.services.project.project_activity import project_last_activity_at
from server.services.project.project_cover import resolve_project_cover

logger = logging.getLogger(__name__)

_CACHE_LIMIT = 2048

_KEY_FILES = (
    ProjectManager.PROJECT_FILE,
    MANIFEST_FILENAME,
    ACTIVITY_FILENAME,
    MIGRATION_FAILURE_FILENAME,
)

_KEY_FILES_SET = frozenset(_KEY_FILES)

_WATCHED_DIRS = (
    "storyboards",
    "end_frames",
    "videos",
    "thumbnails",
    "characters",
    "scenes",
    "props",
    "products",
    "grids",
    "reference_videos",
    "audio",
    "bgm",
    "source",
    "materials",
)

_WATCHED_DIRS_SET = frozenset(_WATCHED_DIRS)

type _EntryIdentity = tuple[str, FileIdentity]
type ProjectListStamp = tuple[
    FileIdentity | None,
    tuple[FileIdentity | None, ...],
    tuple[_EntryIdentity, ...],
    tuple[_EntryIdentity, ...],
    tuple[_EntryIdentity, ...],
    tuple[_EntryIdentity, ...],
    tuple[_EntryIdentity, ...],
]


@dataclass(frozen=True, slots=True)
class _CachedProjectListEntry:
    stamp: ProjectListStamp
    item: dict[str, Any]
    last_activity: datetime | None
    thumbnail_rel: str | None
    thumbnail_identity: FileIdentity | None
    repair_project_stub: dict[str, Any] | None


def _stat_identity(path: str | os.PathLike[str]) -> FileIdentity | None:
    try:
        return file_identity(os.stat(path))
    except OSError:
        return None


def _scan_flat_json_dir(dir_path: str | os.PathLike[str]) -> tuple[_EntryIdentity, ...]:
    results: list[_EntryIdentity] = []
    dir_id = _stat_identity(dir_path)
    if dir_id is None:
        return ()
    results.append((".", dir_id))
    try:
        with os.scandir(dir_path) as it:
            for entry in it:
                name = entry.name
                if not name.endswith(".json"):
                    continue
                try:
                    results.append((name, file_identity(entry.stat(follow_symlinks=True))))
                except OSError:
                    continue
    except OSError:
        return tuple(results)
    results.sort()
    return tuple(results)


def _scan_small_tree(root: str | os.PathLike[str]) -> tuple[_EntryIdentity, ...]:
    root_id = _stat_identity(root)
    if root_id is None:
        return ()
    results: list[_EntryIdentity] = [(".", root_id)]
    stack: list[tuple[str, str]] = [(os.fspath(root), "")]
    while stack:
        current, prefix = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    name = entry.name
                    if name.startswith(".") or name == "versions":
                        continue
                    rel = f"{prefix}/{name}" if prefix else name
                    try:
                        st = entry.stat(follow_symlinks=False)
                        results.append((rel, file_identity(st)))
                        if entry.is_dir(follow_symlinks=False):
                            stack.append((entry.path, rel))
                    except OSError:
                        continue
        except OSError:
            continue
    results.sort()
    return tuple(results)


def project_list_stamp(project_dir: Path) -> ProjectListStamp:
    """采集单个项目用于列表缓存判定的轻量 stat 印记（单趟 ``scandir``，不读任何文件内容）。"""
    root_str = str(project_dir)
    root_id = _stat_identity(root_str)
    if root_id is None:
        return (None, (None,) * len(_KEY_FILES), (), (), (), (), ())

    key_file_map: dict[str, FileIdentity] = {}
    dir_ids: list[_EntryIdentity] = []
    has_scripts = False
    has_timelines = False
    has_renders = False
    has_characters = False

    try:
        with os.scandir(root_str) as it:
            for entry in it:
                name = entry.name
                if name in _KEY_FILES_SET:
                    try:
                        key_file_map[name] = file_identity(entry.stat(follow_symlinks=True))
                    except OSError:
                        continue
                elif name == "scripts":
                    has_scripts = True
                elif name == "edit_timelines":
                    has_timelines = True
                elif name == "renders":
                    has_renders = True
                elif name in _WATCHED_DIRS_SET:
                    try:
                        dir_ids.append((name, file_identity(entry.stat(follow_symlinks=True))))
                    except OSError:
                        continue
                    if name == "characters":
                        has_characters = True
    except OSError:
        return (root_id, (None,) * len(_KEY_FILES), (), (), (), (), ())

    if has_characters:
        deriv_id = _stat_identity(os.path.join(root_str, "characters", "derivatives"))
        if deriv_id is not None:
            dir_ids.append(("characters/derivatives", deriv_id))
    dir_ids.sort()

    file_ids = tuple(key_file_map.get(name) for name in _KEY_FILES)
    scripts_ids = _scan_flat_json_dir(os.path.join(root_str, "scripts")) if has_scripts else ()
    timelines_ids = _scan_small_tree(os.path.join(root_str, "edit_timelines")) if has_timelines else ()
    renders_ids = _scan_small_tree(os.path.join(root_str, "renders")) if has_renders else ()
    memory_ids = _scan_small_tree(project_memory_dir(project_dir))
    return (root_id, file_ids, scripts_ids, timelines_ids, renders_ids, memory_ids, tuple(dir_ids))


def _thumbnail_rel_from_url(project_name: str, url: str | None) -> str | None:
    if not url:
        return None
    prefix = f"/api/v1/files/{project_name}/"
    if not url.startswith(prefix):
        return None
    rel = url[len(prefix) :].split("?", 1)[0]
    return rel or None


def _thumbnail_file_identity(project_dir: Path, rel: str | None) -> FileIdentity | None:
    if not rel:
        return None
    resolved = try_safe_join(project_dir, rel, require_file=True)
    if resolved is None:
        return None
    return _stat_identity(resolved)


class ProjectListSummaryCache:
    """按项目目录维护 stat-stamped 列表项缓存。"""

    def __init__(self, *, max_entries: int = _CACHE_LIMIT) -> None:
        self._max_entries = max(1, max_entries)
        self._lock = Lock()
        self._entries: OrderedDict[str, _CachedProjectListEntry] = OrderedDict()

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def _get(self, key: str) -> _CachedProjectListEntry | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
            return entry

    def _put(self, key: str, entry: _CachedProjectListEntry) -> None:
        with self._lock:
            self._entries[key] = entry
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def _evict(self, key: str) -> None:
        with self._lock:
            self._entries.pop(key, None)

    def _materialize(
        self, entry: _CachedProjectListEntry, translate: Callable[..., str]
    ) -> tuple[dict[str, Any], datetime | None]:
        if entry.repair_project_stub is None:
            return entry.item, entry.last_activity
        localized_status = present_episode_diagnostics(entry.item["status"], entry.repair_project_stub, translate)
        return {**entry.item, "status": localized_status}, entry.last_activity

    def get_project_entry(
        self,
        manager: ProjectManager,
        summaries: ProjectSummaryService,
        name: str,
        translate: Callable[..., str],
    ) -> tuple[dict[str, Any], datetime | None] | None:
        """返回 ``(列表项 dict, last_activity)``；项目目录或 ``project.json`` 缺失时返回 ``None``。"""
        use_cache = type(summaries) is ProjectSummaryService
        try:
            project_dir = manager.get_project_path(name)
        except FileNotFoundError:
            return None

        cache_key = str(project_dir)
        stamp_before: ProjectListStamp | None = None
        if use_cache:
            stamp_before = project_list_stamp(project_dir)
            if stamp_before[1][0] is None:
                self._evict(cache_key)
                return None
            cached = self._get(cache_key)
            if cached is not None and cached.stamp == stamp_before:
                thumb_id = _thumbnail_file_identity(project_dir, cached.thumbnail_rel)
                if thumb_id == cached.thumbnail_identity:
                    return self._materialize(cached, translate)

        try:
            project = manager.load_project(name)
        except FileNotFoundError:
            self._evict(cache_key)
            return None

        preloaded_scripts: dict[str, dict[str, Any]] = {}
        for ep in project.get("episodes") or []:
            script_file = ep.get("script_file")
            if not script_file:
                continue
            try:
                preloaded_scripts[script_file] = manager.load_script(name, script_file)
            except (FileNotFoundError, OSError, json.JSONDecodeError, ValueError) as load_err:
                logger.debug(
                    "list_projects 预加载剧本失败 project=%s script=%s err=%s",
                    name,
                    script_file,
                    load_err,
                )

        thumbnail = resolve_project_cover(manager, name, project, preloaded_scripts=preloaded_scripts)
        summary = summaries.get_project_summary(
            name, project=project, preloaded_scripts=preloaded_scripts, currency="registered"
        )
        raw_status = summary.model_dump(mode="json", exclude={"episodes"})
        raw_status["pipeline"] = summaries.lobby_pipeline(name, summary)
        aspect = project.get("aspect_ratio")
        if isinstance(aspect, dict):
            aspect = aspect.get("video") or aspect.get("storyboard")

        activity = project_last_activity_at(project_dir, project, preloaded_scripts.values())
        raw_title = project.get("title")
        base_item: dict[str, Any] = {
            "name": name,
            "title": raw_title if isinstance(raw_title, str) else "",
            "style": project.get("style", ""),
            "style_template_id": project.get("style_template_id"),
            "style_image": project.get("style_image"),
            "thumbnail": thumbnail,
            "aspect_ratio": aspect,
            "content_mode": project.get("content_mode"),
            "generation_mode": project.get("generation_mode"),
            "status": raw_status,
            "last_activity_at": activity.isoformat() if activity is not None else None,
        }
        needs_localization = isinstance(raw_status.get("repair_reason"), str)
        repair_stub = {"episodes": project.get("episodes", [])} if needs_localization else None
        thumb_rel = _thumbnail_rel_from_url(name, thumbnail)
        thumb_id = _thumbnail_file_identity(project_dir, thumb_rel)

        entry = _CachedProjectListEntry(
            stamp=stamp_before if stamp_before is not None else project_list_stamp(project_dir),
            item=base_item,
            last_activity=activity,
            thumbnail_rel=thumb_rel,
            thumbnail_identity=thumb_id,
            repair_project_stub=repair_stub,
        )
        if use_cache and stamp_before is not None and project_list_stamp(project_dir) == stamp_before:
            self._put(cache_key, entry)
        return self._materialize(entry, translate)


_PROJECT_LIST_CACHE = ProjectListSummaryCache()


def get_project_list_cache() -> ProjectListSummaryCache:
    return _PROJECT_LIST_CACHE


def clear_project_list_cache() -> None:
    _PROJECT_LIST_CACHE.clear()


__all__ = [
    "ProjectListStamp",
    "ProjectListSummaryCache",
    "clear_project_list_cache",
    "get_project_list_cache",
    "project_list_stamp",
]
