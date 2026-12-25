"""v5→v6 目录交换的命名约定、中间目录清理与磁盘预检。

v6 迁移在同父目录 staging 树上改写，全部成功后用两次 ``os.replace`` 把项目目录换成 staging 树：
先把原目录改名为 rollback 目录，再把 staging 树改名为项目目录。迁移器进程内的 ``finally`` 负责把
失败的交换改回；两次改名之间进程被强杀属于非常规条件，不做自动恢复，只保证清理端
不删项目目录缺失时的 rollback 目录，留给人工改回。
"""

import logging
import os
import shutil
import threading
import uuid
from pathlib import Path

from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION, inspect_project_schema

logger = logging.getLogger(__name__)

_ROLLBACK_INFIX = ".v6-rollback-"
_STAGING_INFIX = ".v6-"
_SUFFIX_CHARS = "0123456789abcdef"
_SUFFIX_LENGTH = 32


def new_rollback_dir(project_dir: Path) -> Path:
    """为一次交换生成唯一的 rollback 目录路径（不创建）。"""
    return project_dir.parent / f".{project_dir.name}{_ROLLBACK_INFIX}{uuid.uuid4().hex}"


def new_staging_dir(project_dir: Path) -> Path:
    """创建并返回本次交换的 staging 目录。

    名字与 rollback 目录同构（十六进制后缀），清理端才能按同一条约定反解出项目名。
    ``mkdir`` 的独占语义顶替 ``tempfile.mkdtemp``：uuid 后缀已保证唯一，重名即异常。"""
    staging = project_dir.parent / f".{project_dir.name}{_STAGING_INFIX}{uuid.uuid4().hex}"
    staging.mkdir(mode=0o700)
    return staging


def _project_name_from_swap_dir(dir_name: str, infix: str) -> str | None:
    """从交换中间目录名反解项目名；不匹配命名约定或名字不安全时返回 None。"""
    if not dir_name.startswith("."):
        return None
    head, separator, suffix = dir_name.rpartition(infix)
    if not separator or len(suffix) != _SUFFIX_LENGTH or not all(char in _SUFFIX_CHARS for char in suffix):
        return None
    name = head[1:]
    if not name or name in {".", ".."} or "/" in name or "\\" in name or os.sep in name:
        return None
    return name


def rollback_project_name(dir_name: str) -> str | None:
    """rollback 目录名 → 项目名；非 rollback 目录返回 None。"""
    return _project_name_from_swap_dir(dir_name, _ROLLBACK_INFIX)


def staging_project_name(dir_name: str) -> str | None:
    """staging 目录名 → 项目名；rollback 目录与非 staging 目录返回 None。"""
    if rollback_project_name(dir_name) is not None:
        return None
    return _project_name_from_swap_dir(dir_name, _STAGING_INFIX)


def _candidate_dirs(projects_dir: Path) -> list[Path]:
    """projects_dir 下可参与命名反解的子目录：真目录、排除符号链接。

    合法命名一律以 ``.`` 开头，字符串前缀过滤先行、短路掉非候选项的 ``is_dir``/``is_symlink``
    系统调用——启动期无条件扫描整个 projects_dir，项目数多或文件系统慢（网络挂载、Docker
    共享目录）时这两次 stat 调用的量级会被放大。"""
    try:
        with os.scandir(projects_dir) as it:
            names = sorted(
                entry.name for entry in it if entry.name.startswith(".") and entry.is_dir(follow_symlinks=False)
            )
    except OSError:
        return []
    return [projects_dir / name for name in names]


def cleanup_completed_swap_dirs(
    projects_dir: Path,
    cutoff: float,
    *,
    current_version: int = CURRENT_PROJECT_SCHEMA_VERSION,
    stop_event: threading.Event | None = None,
) -> None:
    """删除交换已完成、且 mtime 早于 cutoff 的 rollback / staging 遗留目录。

    仅当对应项目目录已到达当前受支持 schema 时才视为交换已完成；项目目录缺失或 schema
    不兼容时 rollback / staging 目录一律保留，留给人工恢复。年龄闸口既沿用备份清理
    策略，也保证正在运行的迁移的 staging 树不会被误删。"""
    if not projects_dir.is_dir():
        return
    for child in _candidate_dirs(projects_dir):
        if stop_event is not None and stop_event.is_set():
            return
        name = rollback_project_name(child.name) or staging_project_name(child.name)
        if name is None:
            continue
        project_dir = projects_dir / name
        if not project_dir.is_dir():
            continue
        status = inspect_project_schema(project_dir, current_version=current_version)
        if status.state != "supported" or status.version != current_version:
            continue
        try:
            if child.stat().st_mtime >= cutoff:
                continue
        except OSError:
            continue
        shutil.rmtree(child, ignore_errors=True)
        if child.exists():
            logger.warning("无法删除迁移中间目录：%s", child)


def tree_size(root: Path) -> int:
    """目录树里文件占用的字节数，不跟随符号链接；读不到的条目跳过。"""
    total = 0
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
                    continue
                total += entry.stat(follow_symlinks=False).st_size
            except OSError:
                continue
    return total


__all__ = [
    "cleanup_completed_swap_dirs",
    "new_rollback_dir",
    "new_staging_dir",
    "rollback_project_name",
    "staging_project_name",
    "tree_size",
]
