"""带旁白与烧入字幕的成片：素材层取自呈现模型，用随包 ffmpeg 真实渲染后检查画面与声音。

共用项目的视频是没有音轨的黑屏、旁白配音是正弦音，所以画面里有亮像素即烧入了字幕，音频有声即混入了旁白。
"""

import asyncio
import errno
import json
import shutil
import subprocess
from array import array
from pathlib import Path
from typing import Any

import pytest

from lib.artifacts.artifact_manifest import ArtifactStatus
from lib.artifacts.version_manager import VersionManager
from lib.edit_timeline import EditTimelineService
from lib.final_cut.errors import FinalCutError
from lib.final_cut.service import FinalCutService
from lib.generation.generation_result import GenerationAction, decode_generation_problem
from lib.infra.ffmpeg import ffmpeg_executable
from lib.project.project_manager import ProjectManager
from server.services.presentation.timeline_jianying_draft import TimelineJianyingDraftService
from server.services.presentation.timeline_preview import TimelinePreviewService
from server.services.presentation.timeline_units import TimelineUnitMaterials
from server.services.tasks.render_tasks import execute_render_task
from tests.integration.server.services.presentation.timeline_render_support import (
    _install_narration,
    edited_timeline,
    mark_uploaded_video,
    narration_segment,
    setup_project,
)

_WIDTH, _HEIGHT = 1080, 1920
_SAMPLE_RATE = 8000


@pytest.fixture(scope="module")
def render_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    _, path = setup_project(tmp_path_factory.mktemp("render-template"))
    return path


@pytest.fixture
def render_project(tmp_path: Path, render_template: Path) -> tuple[ProjectManager, Path]:
    """只复用初始素材和版本清单，每个测试独立创建时间线、修改版本并真实渲染。"""
    project_path = tmp_path / "projects" / "demo"
    shutil.copytree(render_template, project_path)
    return ProjectManager(tmp_path), project_path


def _service(pm: ProjectManager) -> FinalCutService:
    return FinalCutService(pm, unit_materials=TimelineUnitMaterials(pm))


def _decode(path: Path, *args: str) -> bytes:
    return subprocess.run(
        [ffmpeg_executable(), "-hide_banner", "-loglevel", "error", "-i", str(path), *args, "-"],
        capture_output=True,
        check=True,
    ).stdout


def _bright_pixels(path: Path, at: float) -> tuple[int, int]:
    """``at`` 秒那一帧上半幅、下半幅的亮像素数。"""
    frame = _decode(path, "-ss", f"{at}", "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray")
    assert len(frame) == _WIDTH * _HEIGHT
    half = _WIDTH * _HEIGHT // 2
    # 按原阈值滤掉暗像素，避免在 Python 中逐个遍历两百万个采样点。
    dark = bytes(range(201))
    return len(frame[:half].translate(None, dark)), len(frame[half:].translate(None, dark))


def _audio(path: Path) -> array[int]:
    return array("h", _decode(path, "-vn", "-ac", "1", "-ar", str(_SAMPLE_RATE), "-f", "s16le"))


def _peak(samples: array[int], start: float, end: float) -> int:
    """音频在 ``[start, end)`` 秒内的峰值（16 位采样）。"""
    window = samples[round(start * _SAMPLE_RATE) : round(end * _SAMPLE_RATE)]
    return max((abs(sample) for sample in window), default=0)


async def test_burned_and_clean_final_cuts_are_separate_artifacts_and_only_one_shows_subtitles(
    render_project: tuple[ProjectManager, Path],
) -> None:
    pm, project_path = render_project
    timeline_id = await edited_timeline(pm)
    preview = await TimelinePreviewService(pm).media("demo", timeline_id)
    assert [(c.clip_id, c.start_us, c.source_in_us) for c in preview.schedule.clips] == [
        ("c1", 0, 500_000),
        ("c2", 1_500_000, 0),
    ]
    assert [(s.clip_id, s.start_us, s.end_us) for s in preview.schedule.subtitles] == [
        ("c1", 0, 1_200_000),
        ("c2", 1_500_000, 3_000_000),
    ]
    render_dir = project_path / "renders" / "episode_1" / timeline_id

    def check_paths() -> None:
        # 旧式 Win32 路径保留结尾 NUL；渲染目录占 200 个 UTF-16 单元时，分隔符和文件名还可占 59 个。
        for path in render_dir.rglob("*"):
            relative = str(path.relative_to(render_dir))
            assert 1 + len(relative.encode("utf-16-le")) // 2 <= 59, relative

    async def spawn(*args: str, **kwargs: Any) -> asyncio.subprocess.Process:
        await asyncio.to_thread(check_paths)
        return await asyncio.create_subprocess_exec(*args, **kwargs)

    service = FinalCutService(pm, unit_materials=TimelineUnitMaterials(pm), spawn=spawn)

    burned = await service.render("demo", timeline_id, narration="without_narration", subtitles="burned_subtitles")
    clean = await service.render("demo", timeline_id, narration="without_narration", subtitles="no_subtitles")

    assert burned.artifact_path == f"renders/episode_1/{timeline_id}/final_cut.without_narration.burned_subtitles.mp4"
    assert clean.artifact_path == f"renders/episode_1/{timeline_id}/final_cut.without_narration.no_subtitles.mp4"
    for rendered in (burned, clean):
        assert (rendered.version, rendered.acceptance.expected_duration) == (1, 3.0)
        status = await service.status("demo", timeline_id, narration=rendered.narration, subtitles=rendered.subtitles)
        assert status.status is ArtifactStatus.CURRENT
    assert not list(render_dir.glob(".*"))
    upper, lower = _bright_pixels(project_path / burned.artifact_path, 0.5)
    assert (upper, lower > 500) == (0, True)
    assert _bright_pixels(project_path / clean.artifact_path, 0.5) == (0, 0)


@pytest.mark.parametrize(
    ("error_number", "winerror", "missing_source", "path_too_long"),
    [
        (errno.ENAMETOOLONG, None, False, True),
        (errno.ENOENT, 206, False, True),
        (errno.ENOENT, 3, False, True),
        (errno.ENOENT, 2, True, False),
        (errno.EACCES, 5, False, False),
    ],
)
async def test_subtitle_staging_reports_the_filesystem_failure_and_discards_the_partial_render(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_number: int,
    winerror: int | None,
    missing_source: bool,
    path_too_long: bool,
) -> None:
    root = tmp_path / ("p" * max(1, 170 - len(str(tmp_path)))) if winerror == 3 else tmp_path
    pm, project_path = setup_project(root)
    timeline_id = await edited_timeline(pm)

    def other_volume(*args: object, **kwargs: object) -> None:
        raise OSError(errno.EXDEV, "cross-device link")

    def fail_copy(src: Path, dst: Path) -> None:
        failure = OSError(error_number, "copy failed", str(src if missing_source else dst))
        if winerror is not None:
            failure.winerror = winerror
        raise failure

    monkeypatch.setattr(Path, "hardlink_to", other_volume)
    monkeypatch.setattr(shutil, "copyfile", fail_copy)
    task = {
        "task_type": "render_final_cut",
        "project_name": "demo",
        "payload": {"timeline_id": timeline_id, "narration": "without_narration", "subtitles": "burned_subtitles"},
    }
    with pytest.raises(RuntimeError if path_too_long else OSError) as caught:
        await execute_render_task(task, projects=pm)

    if isinstance(caught.value, RuntimeError):
        problem = decode_generation_problem(str(caught.value))
        assert problem is not None
        assert (problem.code, problem.action) == ("final_cut_path_too_long", GenerationAction.NONE)
    else:
        assert caught.value.errno == error_number
    assert list((project_path / "renders" / "episode_1" / timeline_id).iterdir()) == []


async def test_narrated_final_cut_mixes_each_narration_from_its_carrying_clip_and_cuts_it_at_the_end(
    render_project: tuple[ProjectManager, Path],
) -> None:
    pm, project_path = render_project
    mark_uploaded_video(project_path, "E1S02")
    timeline_id = await edited_timeline(pm)
    service = _service(pm)

    narrated = await service.render("demo", timeline_id, narration="with_narration", subtitles="no_subtitles")
    silent = await service.render("demo", timeline_id, narration="without_narration", subtitles="no_subtitles")

    assert [(issue.code, issue.params.get("cause")) for issue in narrated.warnings] == [
        ("narration_overrun", "timeline_end")
    ]
    assert narrated.acceptance.audio_duration == narrated.acceptance.expected_duration == 3.0
    samples = _audio(project_path / narrated.artifact_path)
    assert _peak(samples, 0.1, 1.1) > 3000
    assert _peak(samples, 1.27, 1.43) < 300
    assert _peak(samples, 1.6, 2.9) > 3000
    assert _peak(_audio(project_path / silent.artifact_path), 0.0, 3.0) < 300


async def test_a_corrupted_narration_snapshot_names_the_unit_and_version(
    render_project: tuple[ProjectManager, Path],
) -> None:
    pm, project_path = render_project
    timeline_id = await edited_timeline(pm)
    versions = VersionManager(project_path)
    unit_id = sorted(json.loads(versions.versions_file.read_text(encoding="utf-8"))["audio"])[0]
    history = versions.get_versions("audio", unit_id)
    record = next(item for item in history["versions"] if item["version"] == history["current_version"])
    (project_path / record["file"]).write_bytes(b"corrupted")

    with pytest.raises(FinalCutError) as caught:
        await _service(pm).render("demo", timeline_id, narration="with_narration", subtitles="no_subtitles")

    assert caught.value.code == "final_cut_narration_version_corrupted"
    assert (caught.value.params["unit_id"], caught.value.params["version"]) == (unit_id, record["version"])


@pytest.mark.parametrize("edit", ["script", "narration"])
async def test_upload_material_edits_age_both_narrated_exports(
    render_project: tuple[ProjectManager, Path], edit: str
) -> None:
    pm, project_path = render_project
    mark_uploaded_video(project_path, "E1S02")
    timeline_id = await edited_timeline(pm)
    cuts = _service(pm)
    drafts = TimelineJianyingDraftService(pm)
    await cuts.render("demo", timeline_id, narration="with_narration", subtitles="burned_subtitles")
    await drafts.render("demo", timeline_id, narration="with_narration")
    if edit == "script":
        with pm.locked_script("demo", "episode_1.json", validate=False) as script:
            script["segments"][1]["novel_text"] = "新的旁白"
    else:
        _install_narration(project_path, narration_segment("E1S02", "第二段"), 1.4)
    cut = await cuts.status("demo", timeline_id, narration="with_narration", subtitles="burned_subtitles")
    draft = await drafts.status("demo", timeline_id, narration="with_narration")
    assert cut.status is ArtifactStatus.STALE
    assert draft.status is ArtifactStatus.STALE


@pytest.mark.parametrize("entry", ["read", "preview", "render", "draft"])
async def test_local_sqlite_media_without_measurements(render_project: tuple[ProjectManager, Path], entry: str) -> None:
    pm, root = render_project
    timeline_id = await edited_timeline(pm)
    versions = VersionManager(root)
    history = json.loads(versions.versions_file.read_text())
    for kind in ("videos", "audio"):
        record = history[kind]["E1S01"]["versions"][0]
        record.pop("media_info")
        if kind == "audio" or entry == "read":
            record.pop("content_version_id")
            record.pop("content_digest")
    versions.versions_file.unlink()
    versions.enable_sqlite_history(history)

    if entry == "preview":
        preview = await TimelinePreviewService(pm).media("demo", timeline_id)
        assert preview.schedule.clips[0].media_duration_us == 2_000_000
        assert preview.schedule.narrations[0].duration_us == 1_200_000
    elif entry == "render":
        result = await _service(pm).render("demo", timeline_id)
        assert (root / result.artifact_path).is_file()
    elif entry == "draft":
        draft = await TimelineJianyingDraftService(pm).render("demo", timeline_id, narration="with_narration")
        assert draft.duration == 3.0
    readout = await EditTimelineService(pm).read("demo", timeline_id)
    assert readout.clips[0].source_duration == 2.0
    assert VersionManager(root).get_current_record("videos", "E1S01")["media_info"]["video_us"] == 2_000_000
