"""项目大厅列表的按项目 ``FileIdentity`` 缓存与零开销 304 响应快照。

每个项目的摘要、封面、最近活动时间与流水线进度只依赖磁盘上明确的一组文件与目录；
进程内按 ``(解析后的 projects_dir, project_name)`` 缓存单项目大厅条目，并用每个
关联路径的 ``os.lstat`` 标识 ``(st_mode, st_dev, st_ino, st_size, st_mtime_ns, st_ctime_ns)``
校验新鲜度：

- 未变项目跳过 ``project.json`` / ``scripts/*.json`` 重解析、跳过 ``RegisteredArtifactResolver``
  的逐件文件探测与 ``ManifestReadCache`` 填充、跳过 31k 文件的 ``_latest_content_mtime`` 递归遍历；
- 任一项目变更只重算该项目，其余项目全部命中缓存；
- 全量响应按 ``(解析后的 projects_dir, locale)`` 缓存预编码 JSON 字节与强 ETag，
  未变时的 ``If-None-Match`` 请求在服务端直接短路返回 ``304 Not Modified``。
"""

import hashlib
import json
import logging
import os
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

from lib.agent.agent_memory_paths import ARCREEL_DIRNAME, project_memory_dir
from lib.artifacts.manifest_types import LOCK_FILENAME, MANIFEST_FILENAME
from lib.artifacts.rendered_artifact import RENDERS_DIRNAME
from lib.edit_timeline.model import is_timeline_id
from lib.edit_timeline.store import EDIT_TIMELINES_DIRNAME
from lib.infra.path_safety import try_safe_join
from lib.infra.project_write_journal import HISTORY_DB_FILENAME
from lib.material.materials import INDEX as MATERIALS_INDEX_RELPATH
from lib.project.project_activity import ACTIVITY_FILENAME
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import MIGRATION_FAILURE_FILENAME
from lib.project.project_summary import ProjectSummaryService
from server.services.project.episode_display import present_episode_diagnostics
from server.services.project.project_activity import (
    DEFAULT_MAX_TRACKED_CONTENT_FILES,
    project_last_activity_at,
    scan_project_content_activity,
)
from server.services.project.project_cover import resolve_project_cover_target

logger = logging.getLogger(__name__)

_NO_ACTIVITY = datetime.min.replace(tzinfo=UTC)
_PROJECT_CACHE_LIMIT = 1024
_RESPONSE_CACHE_LIMIT = 32

type PathStamp = tuple[int, int, int, int, int, int]
type WatchedPaths = tuple[tuple[str, PathStamp | None], ...]


def _lstat_stamp(path: str) -> PathStamp | None:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return (st.st_mode, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _matches_watched_paths(watched_paths: WatchedPaths) -> bool:
    lstat = os.lstat
    for path_str, expected in watched_paths:
        try:
            st = lstat(path_str)
            current: PathStamp | None = (
                st.st_mode,
                st.st_dev,
                st.st_ino,
                st.st_size,
                st.st_mtime_ns,
                st.st_ctime_ns,
            )
        except OSError:
            current = None
        if current != expected:
            return False
    return True


def _stamp_digest(name: str, watched_paths: WatchedPaths) -> bytes:
    hasher = hashlib.blake2b(digest_size=16)
    hasher.update(name.encode("utf-8"))
    for path_str, stamp in watched_paths:
        hasher.update(b"\x00")
        hasher.update(path_str.encode("utf-8", errors="surrogateescape"))
        hasher.update(b"\x01")
        if stamp is not None:
            hasher.update(repr(stamp).encode("ascii"))
    return hasher.digest()


def _default_encode_body(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _default_compute_etag(body: bytes) -> str:
    return f'"{hashlib.blake2b(body, digest_size=16).hexdigest()}"'


@dataclass(frozen=True, slots=True)
class _CachedProjectLobbyEntry:
    watched_paths: WatchedPaths
    stamp_digest: bytes
    row: dict[str, Any]
    activity: datetime | None
    diag_project: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class CachedLobbyResponse:
    """预编码的大厅 JSON 响应及其强 ETag。"""

    etag: str
    body: bytes


@dataclass(frozen=True, slots=True)
class _CachedResponseSlot:
    project_names: tuple[str, ...]
    entry_digests: tuple[bytes, ...]
    response: CachedLobbyResponse


def _collect_timeline_and_render_paths(project_dir: Path, add_path: Callable[[str], None]) -> None:
    timelines_root = project_dir / EDIT_TIMELINES_DIRNAME
    if timelines_root.is_dir():
        add_path(str(timelines_root))
        try:
            with os.scandir(timelines_root) as ep_entries:
                for ep_entry in ep_entries:
                    prefix, _, number = ep_entry.name.partition("_")
                    if prefix != "episode" or not number.isdecimal() or not ep_entry.is_dir(follow_symlinks=False):
                        continue
                    add_path(ep_entry.path)
                    try:
                        with os.scandir(ep_entry.path) as tl_entries:
                            for tl_entry in tl_entries:
                                if tl_entry.name.endswith(".json") and is_timeline_id(tl_entry.name[:-5]):
                                    add_path(tl_entry.path)
                    except OSError:
                        continue
        except OSError:
            pass

    materials_index = project_dir / MATERIALS_INDEX_RELPATH
    if materials_index.exists():
        add_path(str(materials_index))

    renders_root = project_dir / RENDERS_DIRNAME
    if renders_root.is_dir():
        add_path(str(renders_root))
        try:
            with os.scandir(renders_root) as ep_entries:
                for ep_entry in ep_entries:
                    if not ep_entry.is_dir(follow_symlinks=False):
                        continue
                    add_path(ep_entry.path)
                    try:
                        with os.scandir(ep_entry.path) as tl_entries:
                            for tl_entry in tl_entries:
                                if not tl_entry.is_dir(follow_symlinks=False):
                                    continue
                                add_path(tl_entry.path)
                                try:
                                    with os.scandir(tl_entry.path) as render_entries:
                                        for render_entry in render_entries:
                                            rname = render_entry.name
                                            if (
                                                rname.endswith(".render.json")
                                                or (rname.startswith("final_cut.") and rname.endswith(".mp4"))
                                                or (rname.startswith("jianying_draft.") and rname.endswith(".zip"))
                                            ):
                                                add_path(render_entry.path)
                                except OSError:
                                    continue
                    except OSError:
                        continue
        except OSError:
            pass


def _collect_watched_paths(
    project_dir: Path,
    *,
    core_paths: tuple[str, ...],
    project: dict[str, Any],
    cover_path: Path | None,
    content_dirs: tuple[str, ...],
    tracked_content_files: tuple[str, ...],
) -> WatchedPaths:
    seen: set[str] = set()
    ordered_paths: list[str] = []

    def add_path(path_str: str) -> None:
        if path_str not in seen:
            seen.add(path_str)
            ordered_paths.append(path_str)

    for core_path in core_paths:
        add_path(core_path)

    versions_dir = project_dir / "versions"
    if versions_dir.is_dir():
        add_path(str(versions_dir))
        add_path(str(versions_dir / HISTORY_DB_FILENAME))
        add_path(str(versions_dir / f"{HISTORY_DB_FILENAME}-wal"))
        add_path(str(versions_dir / "versions.json"))

    scripts_dir = project_dir / "scripts"
    if scripts_dir.is_dir():
        add_path(str(scripts_dir))
        for ep in project.get("episodes") or []:
            if not isinstance(ep, dict):
                continue
            script_file = ep.get("script_file")
            if not isinstance(script_file, str) or not script_file:
                continue
            try:
                normalized = ProjectManager.normalize_script_filename(script_file)
            except ValueError:
                continue
            script_path = try_safe_join(scripts_dir, normalized)
            if script_path is not None:
                add_path(str(script_path))

    if cover_path is not None:
        add_path(str(cover_path))

    arcreel_dir = project_dir / ARCREEL_DIRNAME
    if arcreel_dir.is_dir():
        add_path(str(arcreel_dir))
        add_path(str(project_memory_dir(project_dir)))

    _collect_timeline_and_render_paths(project_dir, add_path)

    for dir_path in content_dirs:
        add_path(dir_path)
    for file_path in tracked_content_files:
        add_path(file_path)

    return tuple((path_str, _lstat_stamp(path_str)) for path_str in ordered_paths)


def _render_row(
    entry: _CachedProjectLobbyEntry,
    translate: Callable[..., str],
) -> dict[str, Any]:
    if entry.diag_project is None:
        return entry.row
    return {
        **entry.row,
        "status": present_episode_diagnostics(entry.row["status"], entry.diag_project, translate),
    }


def _build_project_entry(
    manager: ProjectManager,
    summaries: ProjectSummaryService,
    name: str,
) -> tuple[_CachedProjectLobbyEntry | None, bool]:
    """计算单个项目的大厅条目，返回 ``(entry, cacheable_entry)``；项目已删除时返回 ``(None, False)``。"""
    project_dir = manager.get_project_path(name)
    core_paths = (
        str(project_dir),
        str(project_dir / ProjectManager.PROJECT_FILE),
        str(project_dir / MANIFEST_FILENAME),
        str(project_dir / LOCK_FILENAME),
        str(project_dir / MIGRATION_FAILURE_FILENAME),
        str(project_dir / ACTIVITY_FILENAME),
    )
    pre_stamps = tuple(_lstat_stamp(path_str) for path_str in core_paths)

    try:
        project = manager.load_project(name)
    except FileNotFoundError:
        return None, False

    preloaded_scripts: dict[str, dict[str, Any]] = {}
    for ep in project.get("episodes") or []:
        script_file = ep.get("script_file") if isinstance(ep, dict) else None
        if not script_file:
            continue
        try:
            preloaded_scripts[script_file] = manager.load_script(name, script_file)
        except (OSError, ValueError) as load_err:
            logger.debug(
                "list_projects 预加载剧本失败 project=%s script=%s err=%s",
                name,
                script_file,
                load_err,
            )

    thumbnail, cover_path = resolve_project_cover_target(
        manager,
        name,
        project,
        preloaded_scripts=preloaded_scripts,
    )
    summary = summaries.get_project_summary(
        name,
        project=project,
        preloaded_scripts=preloaded_scripts,
        currency="registered",
    )
    base_status = summary.model_dump(mode="json", exclude={"episodes"})
    base_status["pipeline"] = summaries.lobby_pipeline(name, summary)
    aspect = project.get("aspect_ratio")
    if isinstance(aspect, dict):
        aspect = aspect.get("video") or aspect.get("storyboard")

    content_scan = scan_project_content_activity(
        project_dir,
        max_tracked_files=DEFAULT_MAX_TRACKED_CONTENT_FILES,
    )
    activity = project_last_activity_at(
        project_dir,
        project,
        preloaded_scripts.values(),
        content_mtime=content_scan.latest_mtime,
        content_mtime_scanned=True,
    )

    raw_title = project.get("title")
    row = {
        "name": name,
        "title": raw_title if isinstance(raw_title, str) else "",
        "style": project.get("style", ""),
        "style_template_id": project.get("style_template_id"),
        "style_image": project.get("style_image"),
        "thumbnail": thumbnail,
        "aspect_ratio": aspect,
        "content_mode": project.get("content_mode"),
        "generation_mode": project.get("generation_mode"),
        "status": base_status,
        "last_activity_at": activity.isoformat() if activity is not None else None,
    }
    diag_project: dict[str, Any] | None = None
    if summary.needs_repair:
        diag_project = {
            "episodes": [
                {"episode": ep.get("episode"), "title": ep.get("title")}
                for ep in (project.get("episodes") or [])
                if isinstance(ep, dict)
            ]
        }

    watched_paths = _collect_watched_paths(
        project_dir,
        core_paths=core_paths,
        project=project,
        cover_path=cover_path,
        content_dirs=content_scan.dir_paths,
        tracked_content_files=content_scan.tracked_files,
    )
    post_core_stamps = tuple(stamp for _path, stamp in watched_paths[: len(core_paths)])
    stable = post_core_stamps == pre_stamps
    entry = _CachedProjectLobbyEntry(
        watched_paths=watched_paths,
        stamp_digest=_stamp_digest(name, watched_paths),
        row=row,
        activity=activity,
        diag_project=diag_project,
    )
    return entry, stable


class ProjectLobbyCache:
    """线程安全的两级项目大厅缓存：单项目 FileIdentity 缓存 + 预编码响应/ETag 缓存。"""

    def __init__(
        self,
        *,
        project_limit: int = _PROJECT_CACHE_LIMIT,
        response_limit: int = _RESPONSE_CACHE_LIMIT,
    ) -> None:
        self._project_limit = max(1, project_limit)
        self._response_limit = max(1, response_limit)
        self._lock = Lock()
        self._projects: OrderedDict[tuple[str, str], _CachedProjectLobbyEntry] = OrderedDict()
        self._responses: OrderedDict[tuple[str, str], _CachedResponseSlot] = OrderedDict()

    def _get_project(self, key: tuple[str, str]) -> _CachedProjectLobbyEntry | None:
        with self._lock:
            entry = self._projects.get(key)
            if entry is not None:
                self._projects.move_to_end(key)
            return entry

    def _put_project(self, key: tuple[str, str], entry: _CachedProjectLobbyEntry) -> None:
        with self._lock:
            self._projects[key] = entry
            self._projects.move_to_end(key)
            while len(self._projects) > self._project_limit:
                self._projects.popitem(last=False)

    def _evict_project(self, key: tuple[str, str]) -> None:
        with self._lock:
            self._projects.pop(key, None)

    def _get_response(
        self,
        key: tuple[str, str],
        project_names: tuple[str, ...],
        entry_digests: tuple[bytes, ...],
    ) -> CachedLobbyResponse | None:
        with self._lock:
            slot = self._responses.get(key)
            if slot is None:
                return None
            if slot.project_names != project_names or slot.entry_digests != entry_digests:
                return None
            self._responses.move_to_end(key)
            return slot.response

    def _put_response(self, key: tuple[str, str], slot: _CachedResponseSlot) -> None:
        with self._lock:
            self._responses[key] = slot
            self._responses.move_to_end(key)
            while len(self._responses) > self._response_limit:
                self._responses.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._projects.clear()
            self._responses.clear()

    def list_response(
        self,
        *,
        manager: ProjectManager,
        summaries: ProjectSummaryService,
        locale: str,
        translate: Callable[..., str],
        encode_body: Callable[[Any], bytes] = _default_encode_body,
        compute_etag: Callable[[bytes], str] = _default_compute_etag,
    ) -> CachedLobbyResponse:
        root_key = os.path.realpath(manager.projects_dir)
        project_names = manager.list_projects()
        resolved_names: list[str] = []
        resolved_digests: list[bytes] = []
        resolved_entries: list[_CachedProjectLobbyEntry] = []
        fallback_rows: list[dict[str, Any]] = []
        all_cacheable = True

        for name in project_names:
            proj_key = (root_key, name)
            cached = self._get_project(proj_key)
            if cached is not None and _matches_watched_paths(cached.watched_paths):
                resolved_names.append(name)
                resolved_digests.append(cached.stamp_digest)
                resolved_entries.append(cached)
                continue

            try:
                entry, stable = _build_project_entry(manager, summaries, name)
            except Exception as exc:
                logger.warning("加载项目 '%s' 元数据失败: %s", name, exc)
                self._evict_project(proj_key)
                all_cacheable = False
                fallback_rows.append(
                    {
                        "name": name,
                        "title": "",
                        "style": "",
                        "thumbnail": None,
                        "status": {},
                        "last_activity_at": None,
                    }
                )
                continue

            if entry is None:
                self._evict_project(proj_key)
                continue

            if stable:
                self._put_project(proj_key, entry)
            else:
                self._evict_project(proj_key)
                all_cacheable = False

            resolved_names.append(name)
            resolved_digests.append(entry.stamp_digest)
            resolved_entries.append(entry)

        names_tuple = tuple(resolved_names)
        digests_tuple = tuple(resolved_digests)
        response_key = (root_key, locale)
        if all_cacheable:
            cached_response = self._get_response(response_key, names_tuple, digests_tuple)
            if cached_response is not None:
                return cached_response

        sortable: list[tuple[datetime, dict[str, Any]]] = [
            (
                entry.activity if entry.activity is not None else _NO_ACTIVITY,
                _render_row(entry, translate),
            )
            for entry in resolved_entries
        ]
        sortable.extend((_NO_ACTIVITY, fallback) for fallback in fallback_rows)
        sortable.sort(key=lambda pair: pair[0], reverse=True)

        payload = {"projects": [row for _activity, row in sortable]}
        body = encode_body(payload)
        etag = compute_etag(body)
        response = CachedLobbyResponse(etag=etag, body=body)
        if all_cacheable:
            self._put_response(
                response_key,
                _CachedResponseSlot(
                    project_names=names_tuple,
                    entry_digests=digests_tuple,
                    response=response,
                ),
            )
        return response


_LOBBY_CACHE = ProjectLobbyCache()


def get_project_lobby_cache() -> ProjectLobbyCache:
    return _LOBBY_CACHE


def clear_project_lobby_cache() -> None:
    """清空项目大厅缓存（供测试或显式重置使用）。"""
    _LOBBY_CACHE.clear()


def list_projects_lobby_response(
    *,
    manager: ProjectManager,
    summaries: ProjectSummaryService,
    locale: str,
    translate: Callable[..., str],
    encode_body: Callable[[Any], bytes] = _default_encode_body,
    compute_etag: Callable[[bytes], str] = _default_compute_etag,
) -> CachedLobbyResponse:
    return _LOBBY_CACHE.list_response(
        manager=manager,
        summaries=summaries,
        locale=locale,
        translate=translate,
        encode_body=encode_body,
        compute_etag=compute_etag,
    )


__all__ = [
    "CachedLobbyResponse",
    "ProjectLobbyCache",
    "clear_project_lobby_cache",
    "get_project_lobby_cache",
    "list_projects_lobby_response",
]
