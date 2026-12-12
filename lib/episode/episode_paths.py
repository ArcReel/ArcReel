"""分集路径与迁移所需的旧草稿目录名。"""

import re
from pathlib import Path

EPISODE_DRAFT_DIR_PATTERN = re.compile(r"episode_(0*[1-9][0-9]*)")


def episode_drafts_relpath(episode: int) -> str:
    """该集旧版规划草稿目录相对项目根的路径 ``drafts/episode_N``。"""
    return f"drafts/episode_{episode}"


def episode_drafts_dir(project_path: Path, episode: int) -> Path:
    """该集旧版规划草稿目录 ``{project}/drafts/episode_N``。"""
    return project_path / episode_drafts_relpath(episode)


def episode_source_relpath(episode: int) -> str:
    """该集派生源文相对项目根的路径 ``source/episode_N.txt``。"""
    return f"source/episode_{episode}.txt"


def episode_source_path(project_path: Path, episode: int) -> Path:
    """该集派生源文的绝对路径 ``{project}/source/episode_N.txt``。

    生产侧（分集规划的派生文件写盘与对账）按本函数取路径，与消费侧共享
    ``episode_source_relpath`` 的同一份路径形状。
    """
    return project_path / episode_source_relpath(episode)


def episode_script_filename(episode: int) -> str:
    """该集剧本文件名 ``episode_N.json``（不含 ``scripts/`` 目录前缀）。"""
    return f"episode_{episode}.json"


def episode_script_relpath(episode: int) -> str:
    """该集剧本相对项目根的默认路径 ``scripts/episode_N.json``。"""
    return f"scripts/{episode_script_filename(episode)}"
