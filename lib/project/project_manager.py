"""项目文件管理器门面：组合目录/锁存储、剧本账本、资产操作与 Agent Profile 同步。"""

import os
from pathlib import Path

import portalocker

from lib.infra.json_io import atomic_write_json
from lib.project.agent_profile_sync import AgentProfileSync
from lib.project.asset_operations import ProjectAssetOperations
from lib.project.project_store import (
    PROJECT_SLUG_SANITIZER,
    VALID_GENERATION_MODES,
    ProjectManagerStore,
    ProjectStore,
    bind_project_manager,
    get_project_manager,
    get_project_manager_store,
    project_names_lock,
    set_project_manager_store,
)
from lib.project.script_store import (
    EpisodeScriptReboundError,
    ProjectScriptStore,
    ScriptWriteConflict,
    find_episode,
    is_episode_number,
    is_reference_video_project,
    resolve_episode_script_binding,
)


class ProjectManager(ProjectAssetOperations):
    """视频项目管理器门面，保持对外公共 API 兼容。"""

    def resolve_live_project_path(self, name: str) -> Path | None:
        """恢复任务时只定位仍在活动目录中的项目，不把墓碑名还原为可能已复用的原名。"""
        from lib.db.repositories.project_records import is_deleted_project_name

        if is_deleted_project_name(name):
            return None
        try:
            return self.get_project_path(name)
        except FileNotFoundError:
            return None


__all__ = [
    "PROJECT_SLUG_SANITIZER",
    "VALID_GENERATION_MODES",
    "AgentProfileSync",
    "EpisodeScriptReboundError",
    "Path",
    "ProjectAssetOperations",
    "ProjectManager",
    "ProjectManagerStore",
    "ProjectScriptStore",
    "ProjectStore",
    "ScriptWriteConflict",
    "atomic_write_json",
    "bind_project_manager",
    "find_episode",
    "get_project_manager",
    "get_project_manager_store",
    "is_episode_number",
    "is_reference_video_project",
    "os",
    "portalocker",
    "project_names_lock",
    "resolve_episode_script_binding",
    "set_project_manager_store",
]
