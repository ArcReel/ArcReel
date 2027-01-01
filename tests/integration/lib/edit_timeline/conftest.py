"""剪辑时间线服务测试共用的真实临时项目与 current 媒体登记。"""

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from lib.artifacts.version_manager import VersionManager
from lib.edit_timeline import EditTimelineService
from lib.project.project_manager import ProjectManager
from lib.project.resource_paths import resource_relative_path
from tests.factories import make_test_video, wav_bytes
from tests.integration.lib.edit_timeline.edit_support import make_timeline_project


@pytest.fixture(scope="session")
def _edit_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    manager = make_timeline_project(tmp_path_factory.mktemp("edit-template"))
    return manager.get_project_path("demo")


@pytest.fixture
def pm(tmp_path: Path, _edit_template: Path) -> ProjectManager:
    manager = ProjectManager(tmp_path / "projects")
    shutil.copytree(_edit_template, manager.projects_dir / "demo")
    return manager


@pytest.fixture
def service(pm: ProjectManager) -> EditTimelineService:
    return EditTimelineService(pm)


def _install_media(pm: ProjectManager, resource_type: str, unit_id: str, source: Path) -> None:
    """登记一个新的 current 版本，并把它放到正式路径上。"""
    project_path = pm.get_project_path("demo")
    VersionManager(project_path).add_version(resource_type, unit_id, "prompt", source_file=source)
    target = project_path / resource_relative_path(resource_type, unit_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


@pytest.fixture
def install_video(pm: ProjectManager, tmp_path: Path) -> Callable[[str, float], None]:
    """为视频单元登记一个指定时长的新 current 视频版本。"""
    counter = iter(range(1, 1_000))

    def install(unit_id: str, seconds: float) -> None:
        source = tmp_path / "media" / f"{unit_id}-{next(counter)}.mp4"
        make_test_video(source, duration_sec=seconds)
        _install_media(pm, "reference_videos", unit_id, source)

    return install


@pytest.fixture
def three_clips(install_video: Callable[[str, float], None]) -> None:
    """E1U1、E1U2、E1U3 各登记一个视频，时长依次 1、1.5、0.5 秒，按脚本新建的时间线共 3 秒。"""
    install_video("E1U1", 1.0)
    install_video("E1U2", 1.5)
    install_video("E1U3", 0.5)


@pytest.fixture
def install_narration(pm: ProjectManager, tmp_path: Path) -> Callable[[str, float], None]:
    """为视频单元登记一个指定时长的 current 旁白配音。"""

    def install(unit_id: str, seconds: float) -> None:
        source = tmp_path / "media" / f"{unit_id}.wav"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(wav_bytes(seconds))
        _install_media(pm, "audio", unit_id, source)

    return install
