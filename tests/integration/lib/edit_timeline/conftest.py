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
from tests.integration.project_samples import copy_projects


@pytest.fixture(scope="session")
def _edit_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    manager = make_timeline_project(tmp_path_factory.mktemp("edit-template"))
    return manager.projects_dir


@pytest.fixture
def pm(tmp_path: Path, _edit_template: Path, request: pytest.FixtureRequest) -> ProjectManager:
    # 三段视频只在显式使用 three_clips 时准备，其他用例仍从空时间线开始。
    template = request.getfixturevalue("three_clips") if "three_clips" in request.fixturenames else _edit_template
    return copy_projects(template, tmp_path / "projects")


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


@pytest.fixture(scope="session")
def three_clips(tmp_path_factory: pytest.TempPathFactory, _edit_template: Path) -> Path:
    """E1U1、E1U2、E1U3 各登记一个视频，时长依次 1、1.5、0.5 秒，按脚本新建的时间线共 3 秒。"""
    root = tmp_path_factory.mktemp("three-clips")
    manager = copy_projects(_edit_template, root)
    for unit_id, seconds in (("E1U1", 1.0), ("E1U2", 1.5), ("E1U3", 0.5)):
        source = root / "media" / f"{unit_id}.mp4"
        make_test_video(source, duration_sec=seconds)
        _install_media(manager, "reference_videos", unit_id, source)
    return manager.projects_dir


@pytest.fixture
def install_narration(pm: ProjectManager, tmp_path: Path) -> Callable[[str, float], None]:
    """为视频单元登记一个指定时长的 current 旁白配音。"""

    def install(unit_id: str, seconds: float) -> None:
        source = tmp_path / "media" / f"{unit_id}.wav"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(wav_bytes(seconds))
        _install_media(pm, "audio", unit_id, source)

    return install


@pytest.fixture(scope="module")
def _narration_template(tmp_path_factory: pytest.TempPathFactory, _edit_template: Path) -> Path:
    """在 E1U1（台词）、E1U2（画外音）、E1U3（无人声）之后追加画外音单元 E1U4，视频各 1 秒。

    E1U2 的旁白 2.5 秒，从 1 秒起延伸到 c3、c4 上；E1U4 的旁白 1.5 秒，超出 4 秒的时间线末尾。
    """
    root = tmp_path_factory.mktemp("narration")
    pm = copy_projects(_edit_template, root)
    script = pm.load_script("demo", "episode_1.json")
    script["video_units"].append({"unit_id": "E1U4", "text": "雨后街角", "voiceover": "雨停了", "duration_seconds": 4})
    pm.save_script("demo", script, "episode_1.json")
    video = root / "sample.mp4"
    make_test_video(video, duration_sec=1.0)
    for unit_id in ("E1U1", "E1U2", "E1U3", "E1U4"):
        _install_media(pm, "reference_videos", unit_id, video)
    for unit_id, seconds in (("E1U2", 2.5), ("E1U4", 1.5)):
        source = root / f"{unit_id}.wav"
        source.write_bytes(wav_bytes(seconds))
        _install_media(pm, "audio", unit_id, source)
    return pm.projects_dir


@pytest.fixture
def four_units(tmp_path: Path, _narration_template: Path) -> tuple[ProjectManager, EditTimelineService]:
    pm = copy_projects(_narration_template, tmp_path / "projects")
    return pm, EditTimelineService(pm)
