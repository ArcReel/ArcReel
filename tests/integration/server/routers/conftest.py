"""路由测试的本地项目样本。每个用例复制到自己的数据根后再绑定服务。"""

from pathlib import Path

import pytest

from lib.project.project_manager import ProjectManager


@pytest.fixture(scope="session")
def storage_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    pm = ProjectManager(tmp_path_factory.mktemp("storage-projects"))
    for name in ("demo", "other"):
        pm.create_project(name)
        pm.create_project_metadata(name, name, "Anime", "narration")
        pm.add_character(name, "Alice", "银发少女")
    return pm.projects_dir
