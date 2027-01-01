"""生成 worker 集成测试共用的 fixture。

需验证回队及容量读取的用例使用根目录的 bound_db_factory，让队列使用的会话工厂
和 CapacityTable.from_db 读取的运行期默认工厂指向同一个内存库。
"""

from pathlib import Path

import pytest


@pytest.fixture
def staged_project(tmp_path, monkeypatch) -> Path:
    """把 worker 的项目定位指向 tmp 项目，让 staging 清理落在真实文件系统上。"""
    from lib.project.project_manager import ProjectManager

    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    monkeypatch.setattr("lib.generation.video_resume.get_project_manager", lambda: pm)
    return pm.get_project_path("demo")
