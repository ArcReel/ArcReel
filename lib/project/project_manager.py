"""项目文件管理器门面：组合目录/锁存储、剧本账本、资产操作与 Agent Profile 同步。"""

import os
import shutil
from pathlib import Path

import portalocker

from lib.infra.json_io import atomic_write_json
from lib.project.agent_profile_sync import AgentProfileSync
from lib.project.asset_operations import ProjectAssetOperations
from lib.project.project_store import (
    PROJECT_SLUG_SANITIZER,
    VALID_GENERATION_MODES,
    EmptySourceError,
    ProjectManagerStore,
    ProjectOverview,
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
    grid_storyboard_enabled,
    is_episode_number,
    is_reference_video_project,
    resolve_episode_script_binding,
)


class ProjectManager(ProjectAssetOperations):
    """视频项目管理器门面，保持对外公共 API 兼容。"""


__all__ = [
    "PROJECT_SLUG_SANITIZER",
    "VALID_GENERATION_MODES",
    "AgentProfileSync",
    "EmptySourceError",
    "EpisodeScriptReboundError",
    "Path",
    "ProjectAssetOperations",
    "ProjectManager",
    "ProjectManagerStore",
    "ProjectOverview",
    "ProjectScriptStore",
    "ProjectStore",
    "ScriptWriteConflict",
    "atomic_write_json",
    "bind_project_manager",
    "find_episode",
    "get_project_manager",
    "get_project_manager_store",
    "grid_storyboard_enabled",
    "is_episode_number",
    "is_reference_video_project",
    "os",
    "portalocker",
    "project_names_lock",
    "resolve_episode_script_binding",
    "set_project_manager_store",
    "shutil",
]
