"""从已经关闭数据库连接的样本复制项目，不共享可写目录、历史库或运行时对象。"""

import shutil
from pathlib import Path

from lib.project.project_manager import ProjectManager


def copy_projects(source: Path, data_root: Path) -> ProjectManager:
    manager = ProjectManager(data_root, ensure_dir=False)
    shutil.copytree(source, manager.projects_dir)
    return manager
