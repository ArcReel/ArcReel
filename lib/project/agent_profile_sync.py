"""项目级 Agent Profile 物化与同步。"""

import hashlib
import logging
import os
import threading
from pathlib import Path
from typing import Any, cast

from lib.agent.agent_profile import agent_profile_dir
from lib.agent.profile_manifest import (
    VALID_CONTENT_MODES,
    ContentMode,
    PreparedProfile,
    ProfileEmptyError,
    ProfileMisconfiguredError,
    ProfileMissingError,
    get_profile_status,
    prepare_profile_for_mode,
    sync_profile_to_project,
)
from lib.agent.profile_manifest import (
    force_resync_profile as _force_resync_profile,
)
from lib.agent.skill_files import (
    get_global_skills_generation,
    global_skills_lock_mtime_ns,
    skill_management_lock,
)
from lib.app_version import app_version
from lib.infra.data_root_layout import PROJECT_FILENAME, DataRootLayout, is_project_dir, list_project_dirs
from lib.infra.json_io import atomic_write_json, load_json
from lib.project.project_migration_failure import assert_project_dir_schema_compatible
from lib.project.project_schema import inspect_project_schema

logger = logging.getLogger(__name__)

_STARTUP_PROFILE_SYNC_STAMP_FILENAME = "startup_profile_sync_stamp.json"
_STARTUP_PROFILE_SYNC_STAMP_VERSION = 1


def _dir_tree_metadata_digest(root: Path, *, require_non_empty: bool = False) -> str | None:
    """Compute a fast stat-only digest of a small directory tree (profile or global skills)."""
    if not root.is_dir():
        return None
    entries: list[tuple[str, int, int]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        current = Path(dirpath)
        for name in filenames:
            path = current / name
            try:
                st = path.lstat()
            except OSError:
                continue
            rel = path.relative_to(root).as_posix()
            entries.append((rel, st.st_size, st.st_mtime_ns))
    if require_non_empty and not entries:
        return None
    digest = hashlib.sha256()
    for rel, size, mtime_ns in entries:
        digest.update(f"{rel}\0{size}\0{mtime_ns}\n".encode())
    return digest.hexdigest()


class AgentProfileSync:
    """项目目录的 Agent Profile 同步能力。"""

    PROJECT_FILE = PROJECT_FILENAME
    projects_dir: Path

    def sync_session_profile(self, project_dir: Path) -> None:
        """Only materialize profiles on a current project, as in startup sync."""
        if inspect_project_schema(project_dir).state == "supported":
            self.sync_agent_profile(project_dir)

    def sync_agent_profile(
        self,
        project_dir: Path,
        *,
        content_mode: ContentMode | None = None,
        reset_skills: set[str] | None = None,
        prepared: PreparedProfile | None = None,
    ) -> dict:
        """物化 agent_runtime_profile 到项目目录的 .claude / CLAUDE.md。

        ``content_mode=None`` 时从 ``project_dir/project.json`` 读取；
        project.json 缺失或 ``content_mode`` 字段缺失 → 回退到 ``"narration"`` + log info。
        ``content_mode`` 显式非法值 → 抛 ``ValueError``。

        详见 ``lib.agent.profile_manifest.sync_profile_to_project``：manifest-driven
        物化流程用 sha256 区分内置 skill 升级（自动传播）/ 用户修改（保留）/ 用户主动
        删除（不复活）；profile 上游删除时移除项目内未改副本；命名碰撞 /
        状态机回流等 15 行决策表完整覆盖。

        Returns:
            含向后兼容 ``created/repaired/skipped/errors`` + 细分 stat key 的字典
        """
        assert_project_dir_schema_compatible(project_dir, allow_missing=True)
        if content_mode is None:
            content_mode = self._resolve_content_mode(project_dir)
        profile_dir = agent_profile_dir()
        return sync_profile_to_project(
            profile_dir,
            project_dir,
            content_mode,
            reset_skills=reset_skills,
            prepared=prepared,
        )

    def force_resync_profile(
        self,
        project_dir: Path,
        *,
        paths: list[str] | None = None,
        confirm_overwrite: bool = False,
        content_mode: ContentMode | None = None,
    ) -> dict:
        """强制按 profile 覆盖项目内对应文件并刷新 manifest。

        用于 UI"恢复内置 skill"按钮等显式触发的场景。``paths=None`` 表示全量；
        指定 paths 中若某文件 profile 已删，会 skip + log warn（不算 error）。

        ``content_mode=None`` 时与 ``sync_agent_profile`` 同语义，自动从 project.json 解析。
        """
        assert_project_dir_schema_compatible(project_dir)
        if content_mode is None:
            content_mode = self._resolve_content_mode(project_dir)
        profile_dir = agent_profile_dir()
        return _force_resync_profile(
            profile_dir, project_dir, content_mode, paths=paths, confirm_overwrite=confirm_overwrite
        )

    def get_agent_profile_status(self, project_dir: Path) -> dict[str, object]:
        """Describe project-local Agent Profile customizations for settings UI."""
        content_mode = self._resolve_content_mode(project_dir)
        return get_profile_status(agent_profile_dir(), project_dir, content_mode)

    def _resolve_content_mode(self, project_dir: Path) -> ContentMode:
        """从 project_dir/project.json 读 content_mode；缺失回退 narration。

        ``project.json`` 不存在或缺 ``content_mode`` 字段 → 回退 narration（兼容
        老项目）。文件存在但读取/解析失败 → raise，让上层 sync_all_agent_profiles
        走 failed_projects 分支；若静默回退到 narration，drama 项目会因 manifest
        记录的 mode 不匹配触发破坏性 reset，把 profile 错误切回旁白/解说变体。
        """
        pj_path = project_dir / self.PROJECT_FILE
        try:
            data = load_json(pj_path)
        except FileNotFoundError:
            logger.info("project.json missing under %s, defaulting content_mode=narration", project_dir)
            return "narration"
        mode = data.get("content_mode") if isinstance(data, dict) else None
        if mode is None:
            logger.info("project.json has no content_mode under %s, defaulting narration", project_dir)
            return "narration"
        if not isinstance(mode, str) or mode not in VALID_CONTENT_MODES:
            raise ValueError(
                f"project {project_dir.name}: invalid content_mode={mode!r} "
                f"(must be one of {sorted(VALID_CONTENT_MODES)})"
            )
        return cast(ContentMode, mode)

    def sync_all_agent_profiles(self, *, stop_event: threading.Event | None = None) -> dict:
        """扫描所有项目目录，物化 agent_runtime_profile（启动 hook 用）。

        单项目失败隔离：捕获普通异常后继续下一项目（``failed_projects`` 计数）。
        ``ProfileMissingError`` / ``ProfileEmptyError`` 是部署级错误，全部跳过
        并设 ``aborted=True``，避免静默把所有项目的 .claude 删空。

        Returns:
            含向后兼容 ``created/repaired/skipped/errors`` + 细分 stat + 兜底
            ``failed_projects`` / ``aborted`` 字段
        """
        from lib.project.deleted_projects import project_directory_move_lock

        totals = {
            "created": 0,
            "repaired": 0,
            "skipped": 0,
            "errors": 0,
            "failed_projects": 0,
            "aborted": False,
        }
        _STAT_KEYS_TO_AGGREGATE = (
            "created",
            "repaired",
            "skipped",
            "errors",
            "upgraded",
            "user_modified",
            "user_only",
            "pruned",
            "orphaned",
            "deleted_user",
            "tombstoned",
            "unchanged",
            "collision",
        )
        profile_dir = agent_profile_dir()
        layout = DataRootLayout(self.projects_dir.parent)
        global_skills_dir = layout.global_skills_dir
        runtime_dir = layout.runtime_dir
        prepared_by_mode: dict[ContentMode, PreparedProfile] = {}
        cached_skills_state: tuple[int, int | None] | None = None

        for project_dir in list_project_dirs(self.projects_dir):
            if stop_event is not None and stop_event.is_set():
                break
            try:
                # On Windows even an open project.json can prevent a concurrent directory rename.
                with project_directory_move_lock(layout):
                    if not is_project_dir(project_dir):
                        totals["skipped"] += 1
                        continue
                    schema_status = inspect_project_schema(project_dir)
                    if schema_status.state != "supported":
                        if schema_status.state == "invalid":
                            logger.warning(
                                "Skip profile sync for corrupt project %s: %s",
                                project_dir.name,
                                schema_status.reason,
                            )
                            totals["failed_projects"] += 1
                        else:
                            logger.info(
                                "Skip profile sync for incompatible schema project %s: %s",
                                project_dir.name,
                                schema_status.reason,
                            )
                            totals["skipped"] += 1
                        continue
                    with skill_management_lock(runtime_dir):
                        current_skills_state = (
                            get_global_skills_generation(),
                            global_skills_lock_mtime_ns(global_skills_dir),
                        )
                        if cached_skills_state != current_skills_state:
                            prepared_by_mode.clear()
                            cached_skills_state = current_skills_state
                        content_mode = self._resolve_content_mode(project_dir)
                        prepared = prepared_by_mode.get(content_mode)
                        if prepared is None:
                            prepared = prepare_profile_for_mode(profile_dir, content_mode, global_skills_dir)
                            prepared_by_mode[content_mode] = prepared
                        result = self.sync_agent_profile(project_dir, content_mode=content_mode, prepared=prepared)
                for key in _STAT_KEYS_TO_AGGREGATE:
                    if key in result:
                        totals[key] = totals.get(key, 0) + result[key]
            except (ProfileMissingError, ProfileEmptyError, ProfileMisconfiguredError) as e:
                logger.error("profile sync ABORTED for ALL projects: %s", e)
                totals["aborted"] = True
                break
            except ValueError as e:
                logger.warning("Skip sync for %s: %s", project_dir.name, e)
                totals["failed_projects"] += 1
            except Exception:
                logger.exception("profile sync failed for %s", project_dir.name)
                totals["failed_projects"] += 1
        return totals

    def _compute_startup_profile_sync_stamp(self, layout: DataRootLayout) -> dict[str, Any]:
        profile_dir = agent_profile_dir()
        try:
            resolved_profile_dir = str(profile_dir.resolve())
        except OSError:
            resolved_profile_dir = str(profile_dir)
        profile_digest = _dir_tree_metadata_digest(profile_dir, require_non_empty=True)
        global_skills_digest = _dir_tree_metadata_digest(layout.global_skills_dir, require_non_empty=False)
        try:
            projects_dir_mtime_ns: int | None = self.projects_dir.stat().st_mtime_ns
        except OSError:
            projects_dir_mtime_ns = None
        project_names = [p.name for p in list_project_dirs(self.projects_dir)]
        return {
            "version": _STARTUP_PROFILE_SYNC_STAMP_VERSION,
            "app_version": app_version(),
            "profile_dir": resolved_profile_dir,
            "profile_digest": profile_digest,
            "global_skills_lock_mtime_ns": global_skills_lock_mtime_ns(layout.global_skills_dir),
            "global_skills_digest": global_skills_digest,
            "projects_dir_mtime_ns": projects_dir_mtime_ns,
            "project_names": project_names,
        }

    def sync_all_agent_profiles_if_needed(self, *, stop_event: threading.Event | None = None) -> dict:
        """Warm-restart fast path for startup maintenance.

        Skips the O(N projects) disk scan when app version, built-in profile files,
        global skills, and the project directory set are unchanged since the last
        clean full sync. Individual sessions still lazily call ``sync_session_profile``.
        """
        layout = DataRootLayout(self.projects_dir.parent)
        stamp_path = layout.runtime_dir / _STARTUP_PROFILE_SYNC_STAMP_FILENAME
        stamp = self._compute_startup_profile_sync_stamp(layout)

        if stamp["profile_digest"] is not None:
            try:
                cached = load_json(stamp_path)
            except OSError, ValueError:
                cached = None
            if cached == stamp:
                return {
                    "created": 0,
                    "repaired": 0,
                    "skipped": 0,
                    "errors": 0,
                    "failed_projects": 0,
                    "aborted": False,
                    "stamp_hit": True,
                }

        stats = self.sync_all_agent_profiles(stop_event=stop_event)
        cancelled = stop_event is not None and stop_event.is_set()
        if (
            not cancelled
            and not stats.get("aborted")
            and stats.get("failed_projects", 0) == 0
            and stats.get("errors", 0) == 0
            and stamp["profile_digest"] is not None
        ):
            post_stamp = self._compute_startup_profile_sync_stamp(layout)
            if post_stamp == stamp:
                try:
                    layout.runtime_dir.mkdir(parents=True, exist_ok=True)
                    atomic_write_json(stamp_path, stamp)
                except OSError:
                    logger.debug("写入启动 profile 同步缓存标记失败（忽略）", exc_info=True)
        return stats
