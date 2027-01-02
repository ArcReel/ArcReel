"""项目大厅列表的按项目 ``FileIdentity`` 缓存与零开销 304 响应快照。

每个项目的摘要、封面、最近活动时间与流水线进度只依赖磁盘上明确的一组文件与目录；
进程内按 ``(解析后的 projects_dir, project_name)`` 缓存单项目大厅条目，并用每个
关联路径的 ``os.lstat`` 标识 ``(st_mode, st_dev, st_ino, st_size, st_mtime_ns, st_ctime_ns)``
校验新鲜度：

- 未变项目跳过 ``project.json`` / ``scripts/*.json`` 重解析、跳过 ``RegisteredArtifactResolver``
  的逐件文件探测与 ``ManifestReadCache`` 填充、跳过 31k 文件的 ``_latest_content_mtime`` 递归遍历；
- 对刚写入且尚未度过粗粒度文件系统时间戳窗口（2 秒）的关键文件，附带 16 字节 BLAKE2b
  内容指纹校验，捕获同大小、同时间戳刻度内的就地覆写；度过稳定窗口后自动晋升为纯 ``lstat`` 校验；
- 遇到符号链接或非 ``ENOENT``/``ENOTDIR`` 的 ``OSError``（如权限错误）时不缓存该条目，始终现读；
- 任一项目变更只重算该项目，其余项目全部命中缓存；
- 全量响应按 ``(解析后的 projects_dir, locale)`` 缓存预编码 JSON 字节与强 ETag，并受条目数
  与总字节数双上限约束，未变时的 ``If-None-Match`` 请求在服务端直接短路返回 ``304 Not Modified``。
"""

import errno
import hashlib
import json
import logging
import os
import stat
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, replace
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
from lib.material.materials import MEDIA_DIRS as MATERIAL_MEDIA_DIRS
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
_RESPONSE_CACHE_MAX_BYTES = 8 * 1024 * 1024
_UNSETTLED_WINDOW_NS = 2_000_000_000
_UNSETTLED_DIGEST_MAX_BYTES = 1024 * 1024
_ABSENT_ERRNOS = frozenset({errno.ENOENT, errno.ENOTDIR})

type PathStamp = tuple[int, int, int, int, int, int]
type WatchedPaths = tuple[tuple[str, PathStamp | None], ...]
type ContentFingerprint = tuple[int, bytes]
type UnsettledFileCheck = tuple[str, int, ContentFingerprint]

_UNREADABLE_STAMP: PathStamp = (-1, -1, -1, -1, -1, -1)


def _lstat_stamp(path: str) -> PathStamp | None:
    try:
        st = os.lstat(path)
    except OSError as exc:
        if exc.errno in _ABSENT_ERRNOS:
            return None
        return _UNREADABLE_STAMP
    return (st.st_mode, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _stamp_last_change_ns(stamp: PathStamp) -> int:
    changed_ns = stamp[5] if os.name == "posix" else 0
    return max(stamp[4], changed_ns)


def _file_content_fingerprint(path: str) -> ContentFingerprint | None:
    try:
        with open(path, "rb") as handle:
            raw = handle.read(_UNSETTLED_DIGEST_MAX_BYTES + 1)
    except OSError:
        return None
    if len(raw) > _UNSETTLED_DIGEST_MAX_BYTES:
        return None
    return len(raw), hashlib.blake2b(raw, digest_size=16).digest()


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
        except OSError as exc:
            current = None if exc.errno in _ABSENT_ERRNOS else _UNREADABLE_STAMP
        if current != expected:
            return False
    return True


def _matches_unsettled_files(
    unsettled_files: tuple[UnsettledFileCheck, ...],
    *,
    now_ns: int,
) -> tuple[bool, bool]:
    """核验尚未度过稳定窗口的文件内容指纹；返回 ``(全部匹配, 是否可晋升为已稳定)``。"""
    if not unsettled_files:
        return True, False
    latest_change_ns = 0
    for path_str, last_change_ns, expected_fp in unsettled_files:
        if _file_content_fingerprint(path_str) != expected_fp:
            return False, False
        if last_change_ns > latest_change_ns:
            latest_change_ns = last_change_ns
    can_promote = (now_ns - latest_change_ns) > _UNSETTLED_WINDOW_NS
    return True, can_promote


def _stamp_digest(
    name: str,
    watched_paths: WatchedPaths,
    unsettled_files: tuple[UnsettledFileCheck, ...],
) -> bytes:
    hasher = hashlib.blake2b(digest_size=16)
    hasher.update(name.encode("utf-8"))
    for path_str, stamp in watched_paths:
        hasher.update(b"\x00")
        hasher.update(path_str.encode("utf-8", errors="surrogateescape"))
        hasher.update(b"\x01")
        if stamp is not None:
            hasher.update(repr(stamp).encode("ascii"))
    for path_str, _last_change_ns, (size, digest) in unsettled_files:
        hasher.update(b"\x02")
        hasher.update(path_str.encode("utf-8", errors="surrogateescape"))
        hasher.update(b"\x03")
        hasher.update(size.to_bytes(8, "big", signed=False))
        hasher.update(digest)
    return hasher.digest()


def _default_encode_body(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _default_compute_etag(body: bytes) -> str:
    return f'"{hashlib.blake2b(body, digest_size=16).hexdigest()}"'


@dataclass(frozen=True, slots=True)
class _CachedProjectLobbyEntry:
    watched_paths: WatchedPaths
    unsettled_files: tuple[UnsettledFileCheck, ...]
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
    has_timelines = False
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
                                    has_timelines = True
                    except OSError:
                        continue
        except OSError:
            pass

    materials_index = project_dir / MATERIALS_INDEX_RELPATH
    if materials_index.exists():
        add_path(str(materials_index))
        if has_timelines:
            materials_root = project_dir / "materials"
            for subdir in MATERIAL_MEDIA_DIRS.values():
                media_dir = materials_root / subdir
                if not media_dir.is_dir():
                    continue
                add_path(str(media_dir))
                try:
                    with os.scandir(media_dir) as media_entries:
                        for media_entry in media_entries:
                            if media_entry.is_file(follow_symlinks=False):
                                add_path(media_entry.path)
                except OSError:
                    continue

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


def _collect_unsettled_files(
    watched_paths: WatchedPaths,
    *,
    now_ns: int,
    prefetched_digests: dict[str, ContentFingerprint] | None = None,
) -> tuple[tuple[UnsettledFileCheck, ...], bool]:
    """为最近写入的普通文件采集内容指纹，同时拦截符号链接或不可读路径。

    返回 ``(unsettled_files, cacheable)``。
    """
    unsettled: list[UnsettledFileCheck] = []
    for path_str, stamp in watched_paths:
        if stamp is None:
            continue
        if stamp == _UNREADABLE_STAMP or stat.S_ISLNK(stamp[0]):
            return (), False
        if not stat.S_ISREG(stamp[0]):
            continue
        last_change_ns = _stamp_last_change_ns(stamp)
        if (now_ns - last_change_ns) <= _UNSETTLED_WINDOW_NS:
            if stamp[3] > _UNSETTLED_DIGEST_MAX_BYTES:
                return (), False
            fingerprint = prefetched_digests.get(path_str) if prefetched_digests is not None else None
            if fingerprint is None:
                fingerprint = _file_content_fingerprint(path_str)
            if fingerprint is None:
                return (), False
            unsettled.append((path_str, last_change_ns, fingerprint))
    return tuple(unsettled), True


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
    *,
    clock_ns: Callable[[], int] = time.time_ns,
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
    prefetched_digests: dict[str, ContentFingerprint] = {}
    scripts_dir = project_dir / "scripts"
    for ep in project.get("episodes") or []:
        script_file = ep.get("script_file") if isinstance(ep, dict) else None
        if not script_file:
            continue
        try:
            script_path = try_safe_join(scripts_dir, ProjectManager.normalize_script_filename(script_file))
            if script_path is not None and not script_path.is_symlink() and script_path.is_file():
                raw_script = script_path.read_bytes()
                if len(raw_script) <= _UNSETTLED_DIGEST_MAX_BYTES:
                    prefetched_digests[str(script_path)] = (
                        len(raw_script),
                        hashlib.blake2b(raw_script, digest_size=16).digest(),
                    )
                preloaded_scripts[script_file] = manager.load_script(name, script_file, snapshot=raw_script)
            else:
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
    unsettled_files, paths_cacheable = _collect_unsettled_files(
        watched_paths,
        now_ns=clock_ns(),
        prefetched_digests=prefetched_digests,
    )
    stable = paths_cacheable and post_core_stamps == pre_stamps
    entry = _CachedProjectLobbyEntry(
        watched_paths=watched_paths,
        unsettled_files=unsettled_files,
        stamp_digest=_stamp_digest(name, watched_paths, unsettled_files),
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
        response_max_bytes: int = _RESPONSE_CACHE_MAX_BYTES,
        clock_ns: Callable[[], int] = time.time_ns,
    ) -> None:
        if project_limit < 0:
            raise ValueError(f"ProjectLobbyCache project_limit must be non-negative, got {project_limit}")
        if response_limit < 0:
            raise ValueError(f"ProjectLobbyCache response_limit must be non-negative, got {response_limit}")
        if response_max_bytes < 0:
            raise ValueError(f"ProjectLobbyCache response_max_bytes must be non-negative, got {response_max_bytes}")
        self._project_limit = project_limit
        self._response_limit = response_limit
        self._response_max_bytes = response_max_bytes
        self._clock_ns = clock_ns
        self._lock = Lock()
        self._projects: OrderedDict[tuple[str, str], _CachedProjectLobbyEntry] = OrderedDict()
        self._responses: OrderedDict[tuple[str, str], _CachedResponseSlot] = OrderedDict()
        self._response_bytes = 0

    @property
    def project_count(self) -> int:
        with self._lock:
            return len(self._projects)

    @property
    def response_count(self) -> int:
        with self._lock:
            return len(self._responses)

    @property
    def response_bytes(self) -> int:
        with self._lock:
            return self._response_bytes

    def _get_project(self, key: tuple[str, str]) -> _CachedProjectLobbyEntry | None:
        with self._lock:
            entry = self._projects.get(key)
            if entry is not None:
                self._projects.move_to_end(key)
            return entry

    def _put_project(self, key: tuple[str, str], entry: _CachedProjectLobbyEntry) -> None:
        with self._lock:
            if self._project_limit == 0:
                self._projects.pop(key, None)
                return
            self._projects[key] = entry
            self._projects.move_to_end(key)
            while len(self._projects) > self._project_limit:
                self._projects.popitem(last=False)

    def _promote_settled(self, key: tuple[str, str], expected: _CachedProjectLobbyEntry) -> _CachedProjectLobbyEntry:
        promoted = replace(expected, unsettled_files=())
        with self._lock:
            if self._projects.get(key) is expected:
                self._projects[key] = promoted
                self._projects.move_to_end(key)
        return promoted

    def _evict_project(self, key: tuple[str, str]) -> None:
        with self._lock:
            self._projects.pop(key, None)

    def _prune_deleted_projects(self, root_key: str, live_names: set[str]) -> None:
        with self._lock:
            stale_keys = [key for key in self._projects if key[0] == root_key and key[1] not in live_names]
            for key in stale_keys:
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
        body_size = len(slot.response.body)
        with self._lock:
            previous = self._responses.pop(key, None)
            if previous is not None:
                self._response_bytes -= len(previous.response.body)
            if self._response_limit == 0 or body_size > self._response_max_bytes:
                return
            self._responses[key] = slot
            self._responses.move_to_end(key)
            self._response_bytes += body_size
            while len(self._responses) > self._response_limit or self._response_bytes > self._response_max_bytes:
                _, evicted = self._responses.popitem(last=False)
                self._response_bytes -= len(evicted.response.body)

    def invalidate(self, projects_dir: Path | str, project_name: str | None = None) -> None:
        """显式失效某个数据根下的单项目或全部项目大厅缓存。"""
        root_key = os.path.realpath(projects_dir)
        with self._lock:
            if project_name is None:
                for key in [k for k in self._projects if k[0] == root_key]:
                    self._projects.pop(key, None)
            else:
                self._projects.pop((root_key, project_name), None)
            for resp_key in [k for k in self._responses if k[0] == root_key]:
                evicted = self._responses.pop(resp_key, None)
                if evicted is not None:
                    self._response_bytes -= len(evicted.response.body)

    def clear(self) -> None:
        with self._lock:
            self._projects.clear()
            self._responses.clear()
            self._response_bytes = 0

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
        self._prune_deleted_projects(root_key, set(project_names))
        resolved_names: list[str] = []
        resolved_digests: list[bytes] = []
        resolved_entries: list[_CachedProjectLobbyEntry] = []
        fallback_rows: list[dict[str, Any]] = []
        all_cacheable = True
        now_ns = self._clock_ns()

        for name in project_names:
            proj_key = (root_key, name)
            cached = self._get_project(proj_key)
            if cached is not None and _matches_watched_paths(cached.watched_paths):
                unsettled_ok, can_promote = _matches_unsettled_files(cached.unsettled_files, now_ns=now_ns)
                if unsettled_ok:
                    if can_promote:
                        cached = self._promote_settled(proj_key, cached)
                    resolved_names.append(name)
                    resolved_digests.append(cached.stamp_digest)
                    resolved_entries.append(cached)
                    continue

            try:
                entry, stable = _build_project_entry(
                    manager,
                    summaries,
                    name,
                    clock_ns=self._clock_ns,
                )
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


def invalidate_project_lobby_cache(projects_dir: Path | str, project_name: str | None = None) -> None:
    """显式失效某个数据根下单个或全部项目的大厅缓存。"""
    _LOBBY_CACHE.invalidate(projects_dir, project_name)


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
    "invalidate_project_lobby_cache",
    "list_projects_lobby_response",
]
