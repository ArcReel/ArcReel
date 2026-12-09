"""生成 worker 集成测试共用的 fixture。"""

from pathlib import Path

import pytest

from tests.fakes import bind_session_factory


@pytest.fixture
async def worker_db(db_factory, monkeypatch):
    """把 worker 直接触达的全局 session factory 换成内存库。

    ``_requeue_single_task`` 与 ``CapacityTable.from_db`` 绕开注入的 queue 协作者、
    直接经运行期 ``safe_session_factory`` 落库；绑到内存库后这两条路径真的执行，
    断言因而能落在行状态上。
    """
    bind_session_factory(monkeypatch, db_factory)
    return db_factory


@pytest.fixture
def staged_project(tmp_path, monkeypatch) -> Path:
    """把 worker 的项目定位指向 tmp 项目，让 staging 清理落在真实文件系统上。"""
    from lib.project.project_manager import ProjectManager

    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    monkeypatch.setattr("lib.generation.video_resume.get_project_manager", lambda: pm)
    return pm.get_project_path("demo")
