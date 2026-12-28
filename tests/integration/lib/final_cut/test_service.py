"""成片服务：在真实临时项目上用随包 ffmpeg 渲染现场合成的低分辨率素材，登记为产物并按时效判定。"""

import asyncio
import io
import math
import os
import struct
import subprocess
import wave
from array import array
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from lib.artifacts.artifact_currency import active_artifact_currency_resolver
from lib.artifacts.artifact_manifest import ArtifactBasis, ArtifactStatus
from lib.artifacts.rendered_artifact import commit_rendered_artifact
from lib.artifacts.version_manager import VersionManager
from lib.bgm.service import BgmLibraryService
from lib.edit_timeline import EditTimelineService, RevisionAuthor
from lib.edit_timeline.model import EditTimelineContent, TimelineRevision, Transition
from lib.edit_timeline.operations import (
    AddAudio,
    SetTransition,
    SetTrim,
    SetVolume,
    TransitionSpec,
    TrimSpec,
)
from lib.edit_timeline.store import EditTimelineStore
from lib.final_cut.basis import FinalCutVariant, final_cut_key
from lib.final_cut.errors import FinalCutError
from lib.final_cut.ffmpeg_render import accept_final_cut, render_plan_to_file
from lib.final_cut.render_plan import OutputProfile, plan_render
from lib.final_cut.service import FinalCutService
from lib.infra.ffmpeg import ffmpeg_executable
from lib.infra.media_probe import probe_media
from lib.jianying_draft.placement import PlacedClip
from lib.material.materials import find_bgm_material
from lib.project.project_manager import ProjectManager
from lib.project.resource_paths import resource_relative_path
from tests.factories import install_current_video, make_test_clip

CREATOR = RevisionAuthor(kind="creator", user_id="u1")
VARIANT = FinalCutVariant()
PLAIN: dict[str, Any] = {"narration": VARIANT.narration, "subtitles": VARIANT.subtitles}
"""现场合成的素材没有呈现模型，这里只渲染不带旁白、不烧入字幕的版本。"""


def _unit(unit_id: str, text: str) -> dict[str, Any]:
    return {"unit_id": unit_id, "text": text, "duration_seconds": 4}


@pytest.fixture
def render_project(tmp_path: Path) -> ProjectManager:
    manager = ProjectManager(str(tmp_path / "projects"))
    manager.create_project("demo")
    manager.create_project_metadata("demo", "Demo", "Anime", "narration")
    manager.upsert_assets("demo", "characters", {"角色A": {"description": "主角"}})
    manager.update_project(
        "demo", lambda project: project.update({"generation_mode": "reference_video", "aspect_ratio": "9:16"})
    )
    manager.save_script(
        "demo",
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "generation_mode": "reference_video",
            "summary": "摘要",
            "novel": {"title": "小说", "chapter": "第一章"},
            "video_units": [
                _unit("E1U1", '@[角色A] 站立 <say who="角色A">你好</say>'),
                {**_unit("E1U2", "风吹草动"), "voiceover": "风起了"},
                _unit("E1U3", "推门进屋"),
            ],
        },
        "episode_1.json",
    )
    return manager


def _install_video(render_project: ProjectManager, tmp_path: Path, unit_id: str, **clip: Any) -> None:
    source = tmp_path / "media" / f"{unit_id}-{len(list((tmp_path / 'media').glob('*.mp4')))}.mp4"
    make_test_clip(source, **clip)
    install_current_video(render_project.get_project_path("demo"), "reference_videos", unit_id, source)


@pytest.fixture
def media(render_project: ProjectManager, tmp_path: Path) -> None:
    _install_video(render_project, tmp_path, "E1U1", size="160x90", fps=24, seconds=1.0, tone=True)
    _install_video(render_project, tmp_path, "E1U2", size="90x160", fps=25, seconds=1.5, tone=False)
    _install_video(render_project, tmp_path, "E1U3", size="160x90", fps=30, seconds=0.7, tone=True)


def _append_revision(render_project: ProjectManager, timeline_id: str, edit: dict[str, dict[str, Any]]) -> int:
    """以最新修订为父修订追加一个修订，按片段 ID 覆盖字段。"""
    store = EditTimelineStore(render_project, "demo")
    document = store.find(timeline_id)
    latest = document.latest
    clips = [{**clip.model_dump(), **edit.get(clip.id, {})} for clip in latest.content.clips]
    revision = TimelineRevision(
        number=latest.number + 1,
        parent=latest.number,
        author=CREATOR,
        summary="测试剪辑",
        created_at=datetime.now(UTC).isoformat(),
        content=EditTimelineContent.model_validate({"clips": clips, "audio_clips": ()}),
    )
    with store.locked_episode(document.episode):
        store.write(document.model_copy(update={"latest": revision}))
    return revision.number


async def _create_timeline(render_project: ProjectManager) -> str:
    readout = await EditTimelineService(render_project).create_from_script(
        "demo", episode=1, name="完整版", author=CREATOR
    )
    return readout.timeline.id


def _status(render_project: ProjectManager, timeline_id: str, artifact_path: str) -> ArtifactStatus:
    project_dir = render_project.get_project_path("demo")
    resolver = active_artifact_currency_resolver(project_dir, render_project.load_project("demo"))
    return resolver.compare(final_cut_key(1, timeline_id, VARIANT), artifact_path=artifact_path).status


async def test_ffmpeg_reports_an_overlong_output_name_as_a_render_path_error(tmp_path: Path) -> None:
    source = tmp_path / "input.mp4"
    make_test_clip(source, size="32x32", fps=5, seconds=1, tone=False)
    clip = PlacedClip(
        clip_id="c1",
        unit_id="E1U1",
        video_path=str(source),
        start_us=0,
        source_in_us=0,
        source_duration_us=1_000_000,
        hold_us=0,
        volume=0,
        transition_to_next=None,
        media_duration_us=1_000_000,
    )
    plan = plan_render([clip], OutputProfile(width=32, height=32, fps=5))

    with pytest.raises(FinalCutError) as caught:
        await render_plan_to_file(ffmpeg_executable(), plan, tmp_path / ("x" * 256 + ".mp4"), tmp_path)

    assert caught.value.code == "final_cut_path_too_long"


async def test_commit_rendered_artifact_preserves_render_failure_when_partial_unlink_fails(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    timeline_id = "tl-00000001"
    render_dir = project_dir / "renders" / "episode_1" / timeline_id

    async def fail_render(output: Path, workspace: Path) -> None:
        await asyncio.to_thread((workspace / "stage.txt").write_text, "temp", encoding="utf-8")
        raise FinalCutError("final_cut_render_failed", "boom")

    async def accept(_output: Path) -> None:
        raise AssertionError("accept should not run after render failure")

    with pytest.raises(FinalCutError) as caught:
        await commit_rendered_artifact(
            project_dir,
            key=final_cut_key(1, timeline_id, VARIANT),
            artifact_path=f"renders/episode_1/{timeline_id}/out.{'x' * 220}",
            basis=ArtifactBasis.build("test/final-cut", kind_version=1, inputs={"id": timeline_id}),
            render=fail_render,
            accept=accept,
        )

    assert caught.value.code == "final_cut_render_failed"
    assert list(render_dir.iterdir()) == []


@pytest.mark.usefixtures("media")
async def test_mechanical_timeline_renders_to_a_current_final_cut_with_aligned_streams(
    render_project: ProjectManager,
) -> None:
    timeline_id = await _create_timeline(render_project)
    readout = await EditTimelineService(render_project).read("demo", timeline_id)

    result = await FinalCutService(render_project).render("demo", timeline_id, **PLAIN)

    output = render_project.get_project_path("demo") / result.artifact_path
    probe = await probe_media(output)
    video, audio = probe.first_stream("video"), probe.first_stream("audio")
    assert video is not None
    assert audio is not None
    assert video.duration_seconds is not None
    assert audio.duration_seconds is not None
    assert video.duration_seconds == pytest.approx(readout.duration, abs=0.05)
    assert audio.duration_seconds == pytest.approx(video.duration_seconds, abs=0.05)
    assert result.revision == 1
    assert result.version == 1
    assert _status(render_project, timeline_id, result.artifact_path) is ArtifactStatus.CURRENT


@pytest.mark.usefixtures("media")
async def test_trim_and_hold_shape_the_rendered_duration(render_project: ProjectManager) -> None:
    timeline_id = await _create_timeline(render_project)
    _append_revision(
        render_project,
        timeline_id,
        {
            "c1": {"trim": {"in_us": 200_000, "out_us": 800_000, "basis_version": 1}},
            "c3": {"hold_us": 500_000, "source_volume": 0.5},
        },
    )

    result = await FinalCutService(render_project).render("demo", timeline_id, **PLAIN)

    assert result.acceptance.expected_duration == pytest.approx(3.3, abs=0.034)
    assert result.acceptance.video_duration == pytest.approx(3.3, abs=0.05)
    assert result.acceptance.audio_duration == pytest.approx(3.3, abs=0.05)
    assert result.revision == 2


@pytest.mark.usefixtures("media")
async def test_an_edit_while_rendering_makes_the_final_cut_stale_on_arrival(render_project: ProjectManager) -> None:
    timeline_id = await _create_timeline(render_project)
    edited = asyncio.Event()

    async def spawn_after_edit(*args: Any, **kwargs: Any) -> Any:
        if not edited.is_set():
            await EditTimelineService(render_project).edit(
                "demo",
                timeline_id,
                base_revision=1,
                summary="降低原声音量",
                operations=[SetVolume(op="set_volume", clip="c1", volume=0.6)],
                author=CREATOR,
            )
            edited.set()
        return await asyncio.create_subprocess_exec(*args, **kwargs)

    result = await FinalCutService(render_project, spawn=spawn_after_edit).render("demo", timeline_id, **PLAIN)

    assert edited.is_set()
    assert result.revision == 1
    assert _status(render_project, timeline_id, result.artifact_path) is ArtifactStatus.STALE


@pytest.mark.usefixtures("media")
async def test_rendering_reads_the_snapshotted_video_version_when_the_formal_file_is_replaced(
    render_project: ProjectManager, tmp_path: Path
) -> None:
    timeline_id = await _create_timeline(render_project)
    readout = await EditTimelineService(render_project).read("demo", timeline_id)
    formal = render_project.get_project_path("demo") / resource_relative_path("reference_videos", "E1U2")
    replacement = tmp_path / "replacement.mp4"
    make_test_clip(replacement, size="90x160", fps=25, seconds=3.0, tone=False)
    replaced = asyncio.Event()

    async def spawn_after_replacing(*args: Any, **kwargs: Any) -> Any:
        if not replaced.is_set():
            replaced.set()
            await asyncio.to_thread(os.replace, replacement, formal)
        return await asyncio.create_subprocess_exec(*args, **kwargs)

    result = await FinalCutService(render_project, spawn=spawn_after_replacing).render("demo", timeline_id, **PLAIN)

    assert replaced.is_set()
    assert result.acceptance.video_duration == pytest.approx(readout.duration, abs=0.05)
    assert _status(render_project, timeline_id, result.artifact_path) is ArtifactStatus.CURRENT


@pytest.mark.usefixtures("media")
async def test_a_corrupted_video_snapshot_blocks_rendering_and_names_the_version(
    render_project: ProjectManager,
) -> None:
    project_dir = render_project.get_project_path("demo")
    record = VersionManager(project_dir).get_versions("reference_videos", "E1U2")["versions"][-1]
    (project_dir / record["file"]).write_bytes(b"corrupted")
    timeline_id = await _create_timeline(render_project)

    with pytest.raises(FinalCutError) as caught:
        await FinalCutService(render_project).render("demo", timeline_id, **PLAIN)

    assert caught.value.code == "final_cut_video_version_corrupted"
    assert caught.value.params == {"unit_id": "E1U2", "resource_type": "reference_videos", "version": record["version"]}
    assert not (project_dir / "renders").exists()


@pytest.mark.usefixtures("media")
async def test_transitions_render_without_changing_the_timeline_duration(render_project: ProjectManager) -> None:
    timeline_id = await _create_timeline(render_project)
    edited = await EditTimelineService(render_project).edit(
        "demo",
        timeline_id,
        base_revision=1,
        summary="加转场",
        operations=[
            SetTrim(op="set_trim", clip="c2", trim=TrimSpec(source_in=0.3, source_out=1.2)),
            SetTransition(op="set_transition", clip="c1", transition=TransitionSpec(type="dissolve", duration=0.4)),
            SetTransition(op="set_transition", clip="c2", transition=TransitionSpec(type="fade_black", duration=0.3)),
        ],
        author=CREATOR,
    )

    result = await FinalCutService(render_project).render("demo", timeline_id, **PLAIN)

    assert edited.duration == pytest.approx(2.6)
    assert result.acceptance.expected_duration == pytest.approx(edited.duration, abs=0.034)
    assert result.acceptance.video_duration == pytest.approx(edited.duration, abs=0.05)
    assert result.acceptance.audio_duration == pytest.approx(edited.duration, abs=0.05)
    assert _status(render_project, timeline_id, result.artifact_path) is ArtifactStatus.CURRENT


def _quiet_bgm_with_loud_hits(seconds: float, sample_rate: int = 8000) -> bytes:
    """−40 dBFS 上下的正弦音，每 0.5 秒一下几个采样长、接近满幅的脉冲：积分响度很低，登记的响度增益很高。"""
    samples = array("h")
    for index in range(int(seconds * sample_rate)):
        if index % (sample_rate // 2) < 3:
            samples.append(30000 if index % 2 == 0 else -30000)
        else:
            samples.append(round(300 * math.sin(2 * math.pi * 330 * index / sample_rate)))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(samples.tobytes())
    return buffer.getvalue()


def _float_peak(path: Path) -> float:
    """成片音轨解码为浮点采样后的峰值；超过 1.0 即越过 0 dBFS。"""
    decoded = subprocess.run(
        [ffmpeg_executable(), "-hide_banner", "-nostdin", "-i", str(path), "-vn", "-f", "f32le", "-"],
        capture_output=True,
        check=True,
    ).stdout
    values = struct.unpack(f"<{len(decoded) // 4}f", decoded)
    return max(abs(value) for value in values)


@pytest.mark.usefixtures("media")
async def test_a_high_gain_bgm_over_source_audio_is_limited_below_full_scale(render_project: ProjectManager) -> None:
    track = await BgmLibraryService(render_project).upload(
        "demo", filename="hits.wav", content=_quiet_bgm_with_loud_hits(3.0)
    )
    assert track.gain_db > 6
    timeline_id = await _create_timeline(render_project)
    await EditTimelineService(render_project).edit(
        "demo",
        timeline_id,
        base_revision=1,
        summary="加 BGM",
        operations=[
            AddAudio(
                op="add_audio",
                role="music",
                material_id=find_bgm_material(render_project.get_project_path("demo"), track.id).id,
                start=0.0,
                volume=1.0,
            )
        ],
        author=CREATOR,
    )

    result = await FinalCutService(render_project).render("demo", timeline_id, **PLAIN)

    output = render_project.get_project_path("demo") / result.artifact_path
    assert 0.5 < _float_peak(output) <= 1.0


async def test_still_image_clips_render_across_formats_with_transitions_and_exact_frame_count(
    tmp_path: Path,
) -> None:
    png_path = tmp_path / "shot1.png"
    webp_path = tmp_path / "shot2.webp"
    jpg_path = tmp_path / "shot3.jpg"
    Image.new("RGB", (120, 90), (220, 40, 40)).save(png_path, format="PNG")
    Image.new("RGB", (90, 120), (40, 200, 60)).save(webp_path, format="WEBP")
    Image.new("RGB", (160, 90), (40, 80, 220)).save(jpg_path, format="JPEG")
    video_path = tmp_path / "shot4.mp4"
    make_test_clip(video_path, size="160x90", fps=30, seconds=1.2, tone=False)

    clips = [
        PlacedClip(
            clip_id="c1",
            unit_id="E1U1",
            video_path=str(png_path),
            start_us=0,
            source_in_us=0,
            source_duration_us=1_000_000,
            hold_us=0,
            volume=0,
            transition_to_next=Transition(type="dissolve", duration_us=400_000),
            media_duration_us=0,
            fade_out_us=200_000,
            is_image=True,
        ),
        PlacedClip(
            clip_id="c2",
            unit_id="E1U2",
            video_path=str(webp_path),
            start_us=1_000_000,
            source_in_us=0,
            source_duration_us=1_000_000,
            hold_us=0,
            volume=0,
            transition_to_next=Transition(type="fade_black", duration_us=400_000),
            media_duration_us=0,
            fade_out_us=200_000,
            is_image=True,
        ),
        PlacedClip(
            clip_id="c3",
            unit_id="E1U3",
            video_path=str(jpg_path),
            start_us=2_000_000,
            source_in_us=0,
            source_duration_us=1_000_000,
            hold_us=0,
            volume=0,
            transition_to_next=Transition(type="dissolve", duration_us=400_000),
            media_duration_us=0,
            fade_out_us=200_000,
            is_image=True,
        ),
        PlacedClip(
            clip_id="c4",
            unit_id="E1U4",
            video_path=str(video_path),
            start_us=3_000_000,
            source_in_us=200_000,
            source_duration_us=800_000,
            hold_us=0,
            volume=0,
            transition_to_next=None,
            media_duration_us=1_200_000,
            is_image=False,
        ),
    ]
    plan = plan_render(clips, OutputProfile(width=160, height=90, fps=30))
    assert plan.segments[0].clips[1].lead.freeze_frames > 0
    assert plan.segments[0].clips[1].fade_out is not None
    assert plan.segments[1].clips[0].fade_in is not None

    output = tmp_path / "still_final_cut.mp4"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    await render_plan_to_file(ffmpeg_executable(), plan, output, workspace)

    acceptance = await accept_final_cut(output, plan)
    probe = await probe_media(output)
    video = probe.first_stream("video")
    assert video is not None
    assert video.packet_count == plan.total_frames
    assert acceptance.video_duration == pytest.approx(plan.duration_seconds, abs=0.05)
