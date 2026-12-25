"""集页面之外的条目指称：给任务与调用记录附上条目所属集的标题与播出位置，以及条目本身的当前位置。

任务与调用记录只存条目 ID（``E3S01``），条目 ID 只分配不复用，对创作者没有意义；界面凭这里附上的
结构拼出「标题 · 5」，并配上缩略图与正文摘录。分镜与视频单元的位置是它在本集条目数组里的当前
序号（从 1 起），按剧本现算；条目已不在剧本里时为 None，界面显示「已删除」。记录可能跨项目，
每个项目的账本、每集的剧本各只读一次。

对真实磁盘上的 :class:`ProjectManager`，账本索引与剧本条目索引按文件
``FileIdentity``（``st_dev, st_ino, st_size, st_mtime_ns``）做进程内 LRU 缓存：
3 秒一次的任务轮询只需极少量 ``stat``，不再每次重读 50 份剧本 JSON。
"""

import os
import re
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Any, NamedTuple

from lib.episode.episode_ids import item_id_episode, item_id_within_episode
from lib.episode.source_text import parse_positive_episode_num
from lib.i18n import _
from lib.infra.content_digest import FileIdentity, file_identity
from lib.infra.path_safety import try_safe_join
from lib.project.project_manager import ProjectManager
from lib.script.item_excerpt import _ITEM_ARRAYS, item_excerpt
from server.services.project.episode_display import present_episode_diagnostics


class _Episode(NamedTuple):
    position: int
    title: str
    script_file: str | None


class _ItemFact(NamedTuple):
    position: int
    excerpt: str
    thumbnail: str | None


@dataclass
class _Ledger:
    project: Mapping[str, Any]
    by_id: dict[int, _Episode] = field(default_factory=dict)
    by_script: dict[str, int | None] = field(default_factory=dict)


type _ScriptItemFacts = dict[str, _ItemFact]

_LEDGER_CACHE_LIMIT = 512
_SCRIPT_CACHE_LIMIT = 4096


class _FileIdentityCache[T]:
    """按 ``(文件路径, FileIdentity)`` 缓存解析后的只读结构，固定容量 LRU 且线程安全。"""

    def __init__(self, max_entries: int) -> None:
        self._max_entries = max(1, max_entries)
        self._lock = Lock()
        self._entries: OrderedDict[str, tuple[FileIdentity, T]] = OrderedDict()

    def get(self, path_key: str, identity: FileIdentity) -> T | None:
        with self._lock:
            hit = self._entries.get(path_key)
            if hit is None or hit[0] != identity:
                return None
            self._entries.move_to_end(path_key)
            return hit[1]

    def put(self, path_key: str, identity: FileIdentity, value: T) -> None:
        with self._lock:
            self._entries[path_key] = (identity, value)
            self._entries.move_to_end(path_key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def evict(self, path_key: str) -> None:
        with self._lock:
            self._entries.pop(path_key, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


_LEDGER_CACHE: _FileIdentityCache[_Ledger] = _FileIdentityCache(_LEDGER_CACHE_LIMIT)
_SCRIPT_ITEMS_CACHE: _FileIdentityCache[_ScriptItemFacts] = _FileIdentityCache(_SCRIPT_CACHE_LIMIT)


def clear_episode_item_refs_cache() -> None:
    """清空账本与剧本条目索引缓存（供测试或显式重置使用）。"""
    _LEDGER_CACHE.clear()
    _SCRIPT_ITEMS_CACHE.clear()


def _stat_file(path: Path) -> FileIdentity | None:
    try:
        return file_identity(os.stat(path))
    except OSError:
        return None


def _project_dir(projects: object, project_name: str) -> Path | None:
    if not isinstance(projects, ProjectManager):
        return None
    try:
        return projects.get_project_path(project_name)
    except OSError, ValueError:
        return None


def with_episode_item_refs(
    items: Iterable[Mapping[str, Any]],
    *,
    id_field: str,
    ref_field: str,
    projects: ProjectManager,
    translate: Callable[..., str] = _,
) -> list[dict[str, Any]]:
    """返回附上 ``ref_field`` 的副本；项目读不到、ID 不带集前缀或集已不在账本里时为 None。"""

    ledgers: dict[str, _Ledger] = {}
    project_dirs: dict[str, Path | None] = {}
    scripts: dict[tuple[str, str], _ScriptItemFacts] = {}
    enriched: list[dict[str, Any]] = []
    for item in items:
        project_name = item.get("project_name")
        if not isinstance(project_name, str) or not project_name:
            enriched.append({**item, ref_field: None})
            continue
        if project_name not in ledgers:
            pdir = _project_dir(projects, project_name)
            project_dirs[project_name] = pdir
            ledgers[project_name] = _load_ledger(projects, project_name, pdir)
        ledger = ledgers[project_name]
        pdir = project_dirs[project_name]
        raw_id = item.get(id_field)
        item_id = raw_id if isinstance(raw_id, str) else ""
        episode_id = item_id_episode(item_id) if ledger.by_id else None
        episode = ledger.by_id.get(episode_id) if episode_id is not None else None
        ref = None
        positioned = False
        if episode is not None:
            positioned = bool(_POSITIONED_ITEM_ID.match(item_id))
            script_file = episode.script_file if positioned else None
            ref = {
                "episode_title": episode.title,
                "episode_position": episode.position,
                "item_id": item_id_within_episode(item_id),
                **_item_facts(projects, project_name, pdir, script_file, item_id, scripts),
            }
        item = present_episode_diagnostics(dict(item), ledger.project, translate)
        if ref and positioned:
            item = {**item, "episode": episode_id, "item_id": item_id, "position": ref["item_position"]}
        elif item.get("episode") is None:
            script_file = item.get("script_file")
            if isinstance(script_file, str) and script_file:
                fallback = ledger.by_script.get(script_file.removeprefix("scripts/"))
                if fallback is not None:
                    item = {**item, "episode": fallback}
        enriched.append({**item, ref_field: ref})
    return enriched


_POSITIONED_ITEM_ID = re.compile(r"^E\d+[SU]\d")
_NO_FACTS: dict[str, Any] = {"item_position": None, "item_excerpt": "", "item_thumbnail": None}


def _item_facts(
    projects: ProjectManager,
    project_name: str,
    project_dir: Path | None,
    script_file: str | None,
    item_id: str,
    cache: dict[tuple[str, str], _ScriptItemFacts],
) -> dict[str, Any]:
    if not script_file:
        return _NO_FACTS
    key = (project_name, script_file)
    if key not in cache:
        cache[key] = _load_script_items(projects, project_name, project_dir, script_file)
    found = cache[key].get(item_id)
    if found is None:
        return _NO_FACTS
    return {"item_position": found.position, "item_excerpt": found.excerpt, "item_thumbnail": found.thumbnail}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _thumbnail(item: Mapping[str, Any]) -> str | None:
    assets = item.get("generated_assets")
    if not isinstance(assets, Mapping):
        return None
    return _text(assets.get("video_thumbnail")) or _text(assets.get("storyboard_image")) or None


def _build_script_item_facts(script: Mapping[str, Any]) -> _ScriptItemFacts:
    index: _ScriptItemFacts = {}
    for array_key, id_field in _ITEM_ARRAYS:
        items = script.get(array_key)
        if not isinstance(items, list):
            continue
        for position, item in enumerate(items, start=1):
            if isinstance(item, Mapping) and isinstance(item_id := item.get(id_field), str) and item_id not in index:
                index[item_id] = _ItemFact(position, item_excerpt(item), _thumbnail(item))
    return index


def _load_script_items(
    projects: ProjectManager,
    project_name: str,
    project_dir: Path | None,
    script_file: str,
) -> _ScriptItemFacts:
    script_path: Path | None = None
    path_key: str | None = None
    identity_before: FileIdentity | None = None
    if project_dir is not None:
        try:
            normalized = ProjectManager.normalize_script_filename(script_file)
        except ValueError:
            return {}
        script_path = try_safe_join(project_dir / "scripts", normalized)
        if script_path is None:
            return {}
        path_key = str(script_path)
        identity_before = _stat_file(script_path)
        if identity_before is None:
            _SCRIPT_ITEMS_CACHE.evict(path_key)
            return {}
        cached = _SCRIPT_ITEMS_CACHE.get(path_key, identity_before)
        if cached is not None:
            return cached

    try:
        script = projects.load_script_readonly(project_name, script_file) or {}
    except OSError, ValueError:
        if path_key is not None:
            _SCRIPT_ITEMS_CACHE.evict(path_key)
        return {}
    index = _build_script_item_facts(script)
    if (
        script_path is not None
        and path_key is not None
        and identity_before is not None
        and _stat_file(script_path) == identity_before
    ):
        _SCRIPT_ITEMS_CACHE.put(path_key, identity_before, index)
    return index


def _build_ledger(project: Mapping[str, Any]) -> _Ledger:
    raw_episodes = project.get("episodes")
    stub: dict[str, Any] = {"episodes": raw_episodes} if isinstance(raw_episodes, list) else {}
    ledger = _Ledger(stub)
    if not isinstance(raw_episodes, list):
        return ledger
    position = 0
    for entry in raw_episodes:
        if not isinstance(entry, Mapping):
            continue
        episode_id = parse_positive_episode_num(entry.get("episode"))
        script_file = entry.get("script_file")
        if isinstance(script_file, str):
            ledger.by_script.setdefault(script_file.removeprefix("scripts/"), episode_id)
        else:
            script_file = None
        if episode_id is not None:
            position += 1
            ledger.by_id.setdefault(episode_id, _Episode(position, _text(entry.get("title")), script_file))
    return ledger


def _load_ledger(projects: ProjectManager, project_name: str, project_dir: Path | None) -> _Ledger:
    project_file: Path | None = None
    path_key: str | None = None
    identity_before: FileIdentity | None = None
    if project_dir is not None:
        project_file = project_dir / ProjectManager.PROJECT_FILE
        path_key = str(project_file)
        identity_before = _stat_file(project_file)
        if identity_before is None:
            _LEDGER_CACHE.evict(path_key)
            return _Ledger({})
        cached = _LEDGER_CACHE.get(path_key, identity_before)
        if cached is not None:
            return cached

    try:
        project = projects.load_project(project_name) or {}
    except OSError, ValueError:
        if path_key is not None:
            _LEDGER_CACHE.evict(path_key)
        return _Ledger({})
    ledger = _build_ledger(project)
    if (
        project_file is not None
        and path_key is not None
        and identity_before is not None
        and _stat_file(project_file) == identity_before
    ):
        _LEDGER_CACHE.put(path_key, identity_before, ledger)
    return ledger


__all__ = ["clear_episode_item_refs_cache", "with_episode_item_refs"]
