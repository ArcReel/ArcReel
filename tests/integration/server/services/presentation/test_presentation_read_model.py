"""Project adapter contracts for the shared presentation read model."""

import asyncio
import hashlib
import json
import threading
import zipfile
from pathlib import Path

import pytest

from lib.artifacts.artifact_manifest import (
    MANIFEST_FILENAME,
    ArtifactBasisDescriptor,
    ArtifactKey,
    ArtifactManifest,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.version_manager import VersionManager
from lib.artifacts.visual_artifact_provenance import build_uploaded_video_basis
from lib.edit_timeline.errors import EditTimelineError
from lib.edit_timeline.model import EditClip, EditTimelineContent
from lib.jianying_draft.placement import UnitMaterialUnavailableError
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.speech.narration_delivery import TtsSynthesisSettings, build_narration_audio_basis, canonical_narration_text
from server.services.presentation.presentation_bundle import PresentationBundleService
from server.services.presentation.presentation_read_model import (
    PresentationReadModelService,
    PresentationUnavailableError,
)
from server.services.presentation.timeline_units import TimelineUnitMaterials
from tests.factories import make_test_video, make_test_video_with_audio_tail, run_bundled_ffmpeg, wav_bytes
from tests.fakes import use_private_tempdir
from tests.integration.project_samples import copy_projects
from tests.integration.server.services.presentation.timeline_render_support import (
    register_storyboard_video,
    write_json,
)

type NarratorProject = tuple[ProjectManager, Path]


def _setup_narrator_project(
    tmp_path: Path,
    *,
    video_bytes: bytes = b"provider-video-v1",
    audio_bytes: bytes = b"tts-audio-v1",
) -> NarratorProject:
    projects_root = tmp_path / "projects"
    project_path = projects_root / "demo"
    for subdir in ("scripts", "storyboards", "videos", "audio"):
        (project_path / subdir).mkdir(parents=True, exist_ok=True)
    project = {
        "title": "Demo",
        "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
        "content_mode": "narration",
        "generation_mode": "storyboard",
        "grid_storyboard": False,
        "aspect_ratio": "9:16",
        "default_duration": 8,
        "characters": {},
        "episodes": [{"episode": 1, "title": "One", "script_file": "scripts/episode_1.json"}],
    }
    item = {
        "segment_id": "E1S01",
        "duration_seconds": 8,
        "novel_text": "一\n二二",
        "video_prompt": "Clouds move",
        "generated_assets": {
            "storyboard_image": "storyboards/scene_E1S01.png",
            "video_clip": "videos/scene_E1S01.mp4",
            "narration_audio": "audio/segment_E1S01.wav",
        },
    }
    script = {"episode": 1, "content_mode": "narration", "segments": [item]}
    write_json(project_path / "project.json", project)
    write_json(project_path / "scripts" / "episode_1.json", script)
    storyboard = project_path / "storyboards" / "scene_E1S01.png"
    storyboard.write_bytes(b"storyboard")
    video = project_path / "videos" / "scene_E1S01.mp4"
    video.write_bytes(video_bytes)
    audio = project_path / "audio" / "segment_E1S01.wav"
    audio.write_bytes(audio_bytes)

    preparation = register_storyboard_video(
        project_path, item, duration_seconds=8, duration_tiers=(4, 8, 12), request_digest="d" * 64
    )
    settings = TtsSynthesisSettings("openai", "tts-1", "alloy", 1.0)
    audio_basis = build_narration_audio_basis(preparation)
    VersionManager(project_path).add_version(
        "audio",
        "E1S01",
        canonical_narration_text(preparation),
        source_file=audio,
        execution_script_file="episode_1.json",
        artifact_episode=1,
        artifact_audio_basis=ArtifactBasisDescriptor.from_basis(audio_basis).to_dict(),
        tts_basis_digest=audio_basis.digest,
        tts_actual_duration_seconds=4.5,
        tts_provider_id=settings.provider_id,
        tts_model_id=settings.model_id,
        tts_voice=settings.voice,
        tts_speed=settings.speed,
    )
    ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).register(
        ArtifactKey.episode_audio(1, "E1S01"),
        artifact_path="audio/segment_E1S01.wav",
        basis=audio_basis,
    )
    return ProjectManager(tmp_path), project_path


@pytest.fixture(scope="module")
def narrator_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    pm, _ = _setup_narrator_project(tmp_path_factory.mktemp("narrator"))
    return pm.projects_dir


@pytest.fixture
def narrator_project(tmp_path: Path, narrator_template: Path) -> NarratorProject:
    pm = copy_projects(narrator_template, tmp_path)
    return pm, pm.get_project_path("demo")


def _add_second_narrator_video(project_path: Path) -> None:
    script_path = project_path / "scripts" / "episode_1.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    second_item = {
        **script["segments"][0],
        "segment_id": "E1S02",
        "generated_assets": {
            "storyboard_image": "storyboards/scene_E1S02.png",
            "video_clip": "videos/scene_E1S02.mp4",
            "narration_audio": "audio/segment_E1S02.wav",
        },
    }
    script["segments"].append(second_item)
    write_json(script_path, script)
    storyboard = project_path / "storyboards" / "scene_E1S02.png"
    storyboard.write_bytes(b"storyboard-2")
    video = project_path / "videos" / "scene_E1S02.mp4"
    video.write_bytes(b"provider-video-v2")

    register_storyboard_video(
        project_path, second_item, duration_seconds=8, duration_tiers=(4, 8, 12), request_digest="e" * 64
    )


async def _narrator_duration(path: Path) -> float | None:
    return 4.5 if path.suffix == ".wav" else 6.25


async def test_current_tts_presentation_materializes_manifest_and_actual_media_boundaries(
    narrator_project: NarratorProject,
) -> None:
    pm, project_path = narrator_project

    service = PresentationReadModelService(
        pm,
        duration_probe=_narrator_duration,
    )

    result = await service.materialize_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="use_tts",
    )

    assert result.presentation.video.duration_microseconds == 6_250_000
    assert result.presentation.narration_audio is not None
    assert result.presentation.narration_audio.duration_microseconds == 4_500_000
    assert [cue.end_microseconds for cue in result.presentation.subtitles] == [4_500_000]
    assert result.presentation.selection == "current"
    assert result.presentation.currency == "current"
    assert (project_path / result.subtitle_artifact_path).is_file()
    assert (project_path / result.presentation_artifact_path).is_file()
    adapter = ProjectArtifactManifestAdapter(project_path)
    assert adapter.get_entry(ArtifactKey.episode_subtitle(1, "E1S01", "use_tts")) is not None
    assert adapter.get_entry(ArtifactKey.episode_presentation(1, "E1S01", "use_tts")) is not None


@pytest.mark.parametrize("uploaded", [False, True])
async def test_history_read_does_not_replace_current_presentation_or_manifest(
    narrator_project: NarratorProject, uploaded: bool
) -> None:
    pm, project_path = narrator_project
    if uploaded:
        _mark_e1s01_manual_upload(project_path)

    service = PresentationReadModelService(
        pm,
        duration_probe=_narrator_duration,
    )
    current = await service.materialize_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="post_production",
    )
    presentation_path = project_path / current.presentation_artifact_path
    before_bytes = presentation_path.read_bytes()
    before_entry = ProjectArtifactManifestAdapter(project_path).get_entry(
        ArtifactKey.episode_presentation(1, "E1S01", "post_production")
    )

    versions = VersionManager(project_path)
    record = versions.get_versions("videos", "E1S01")["versions"][0]
    source = project_path / record["file"]
    versions.add_version(
        "videos",
        "E1S01",
        "second",
        source_file=source,
        **{
            key: value
            for key, value in record.items()
            if key
            not in {"version", "file", "filename", "prompt", "created_at", "is_current", "file_url", "restored_from"}
        },
    )
    history = await service.materialize_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="post_production",
        video_version=1,
    )

    assert history.presentation.selection == "history"
    assert history.presentation.video.media.version == 1
    assert presentation_path.read_bytes() == before_bytes
    assert (
        ProjectArtifactManifestAdapter(project_path).get_entry(
            ArtifactKey.episode_presentation(1, "E1S01", "post_production")
        )
        == before_entry
    )
    bundle = await PresentationBundleService(pm, presentation_reader=service).export_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="post_production",
        video_version=1,
    )
    with zipfile.ZipFile(bundle) as archive:
        bundled_model = json.loads(archive.read("presentation.json"))
        assert bundled_model["selection"] == "history"
        assert bundled_model["video"]["version"] == 1


async def test_episode_materialization_skips_units_with_only_paid_history(
    narrator_project: NarratorProject,
) -> None:
    pm, project_path = narrator_project
    script_path = project_path / "scripts" / "episode_1.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    history_only_item = {
        **script["segments"][0],
        "segment_id": "E1S02",
        "generated_assets": {"video_clip": "videos/scene_E1S02.mp4"},
    }
    script["segments"].append(history_only_item)
    write_json(script_path, script)

    staged = project_path / "late-paid-result.mp4"
    staged.write_bytes(b"paid-history-only")
    versions = VersionManager(project_path)
    outcome = versions.commit_staged_paid_version(
        "videos",
        "E1S02",
        "late result",
        staged_file=staged,
        current_file=project_path / "videos" / "scene_E1S02.mp4",
        select_current=False,
    )
    assert outcome.selected is False
    assert versions.get_versions("videos", "E1S02")["current_version"] == 0

    async def probe(_path: Path) -> float | None:
        return 6.25

    service = PresentationReadModelService(
        pm,
        duration_probe=probe,
    )

    materialized = await service.materialize_episode(
        project_name="demo",
        episode=1,
        variant="post_production",
    )

    assert [result.presentation.unit_id for result in materialized.presentations] == ["E1S01"]


async def test_episode_materialization_restarts_as_one_snapshot_after_script_edit(
    narrator_project: NarratorProject,
) -> None:
    pm, project_path = narrator_project
    _add_second_narrator_video(project_path)

    video_probes = 0

    async def probe(path: Path) -> float | None:
        nonlocal video_probes
        if path.suffix == ".wav":
            return 4.5
        video_probes += 1
        if video_probes == 2:
            await asyncio.to_thread(_edit_script_and_project)
        return 6.25

    def _edit_script_and_project() -> None:
        edited = pm.load_script("demo", "episode_1.json")
        for item in edited["segments"]:
            item["novel_text"] = "新旁白"
        pm.save_script("demo", edited, "episode_1.json")
        project = pm.load_project("demo")
        project["aspect_ratio"] = "16:9"
        pm.save_project("demo", project)

    service = PresentationReadModelService(
        pm,
        duration_probe=probe,
    )

    materialized = await service.materialize_episode(
        project_name="demo",
        episode=1,
        variant="post_production",
    )

    assert materialized.project_snapshot["aspect_ratio"] == "16:9"
    assert [[cue.text for cue in result.presentation.subtitles] for result in materialized.presentations] == [
        ["新旁白"],
        ["新旁白"],
    ]


async def test_editable_bundle_contains_exact_selected_media_model_and_subtitles(
    narrator_project: NarratorProject,
) -> None:
    pm, project_path = narrator_project

    read_model = PresentationReadModelService(
        pm,
        duration_probe=_narrator_duration,
    )
    service = PresentationBundleService(pm, presentation_reader=read_model)
    video_before = (project_path / "videos" / "scene_E1S01.mp4").read_bytes()
    audio_before = (project_path / "audio" / "segment_E1S01.wav").read_bytes()

    bundle = await service.export_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="use_tts",
    )

    with zipfile.ZipFile(bundle) as archive:
        assert set(archive.namelist()) == {
            "media/video.mp4",
            "media/narration.wav",
            "presentation.json",
            "subtitles.json",
            "subtitles.vtt",
            "subtitles.srt",
        }
        model = json.loads(archive.read("presentation.json"))
        assert model["selection"] == "current"
        assert model["currency"] == "current"
        assert model["video"]["duration_microseconds"] == 6_250_000
        assert model["narration_audio"]["duration_microseconds"] == 4_500_000
        assert archive.read("media/video.mp4") == video_before
        assert archive.read("media/narration.wav") == audio_before
        assert "00:00:00,000 --> 00:00:04,500" in archive.read("subtitles.srt").decode("utf-8")
        assert "00:00:00.000 --> 00:00:04.500" in archive.read("subtitles.vtt").decode("utf-8")
    assert (project_path / "videos" / "scene_E1S01.mp4").read_bytes() == video_before
    assert (project_path / "audio" / "segment_E1S01.wav").read_bytes() == audio_before


async def test_cancelling_a_bundle_export_settles_the_packaging_and_removes_its_temp_dir(
    narrator_project: NarratorProject, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pm, _project_path = narrator_project

    read_model = PresentationReadModelService(
        pm,
        duration_probe=_narrator_duration,
    )
    temp_root = use_private_tempdir(monkeypatch, tmp_path / "tmp")
    packaging, release, closed = threading.Event(), threading.Event(), threading.Event()

    class _GatedZipFile(zipfile.ZipFile):
        def writestr(self, *args, **kwargs) -> None:
            packaging.set()
            release.wait(5)
            super().writestr(*args, **kwargs)

        def close(self) -> None:
            super().close()
            closed.set()

    monkeypatch.setattr(zipfile, "ZipFile", _GatedZipFile)
    export = asyncio.create_task(
        PresentationBundleService(pm, presentation_reader=read_model).export_unit(
            project_name="demo", resource_type="videos", resource_id="E1S01", variant="use_tts"
        )
    )
    assert await asyncio.to_thread(packaging.wait, 5)

    export.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await export
    assert await asyncio.to_thread(closed.wait, 5)

    assert list(temp_root.iterdir()) == []


@pytest.mark.parametrize(
    ("video_shape", "video_microseconds", "audio_microseconds"),
    [("silent_cfr", 6_000_000, 4_500_000), ("silent_vfr", 2_000_000, 1_000_000), ("audio_tail", 1_000_000, 500_000)],
)
async def test_real_media_presents_without_system_ffmpeg_or_ffprobe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, video_shape: str, video_microseconds: int, audio_microseconds: int
) -> None:
    """系统 PATH 上没有 ffmpeg / ffprobe 时，预览与素材包都用随包 ffmpeg 探出真实时长。"""
    source_video = tmp_path / "source" / "clip.mp4"
    if video_shape == "silent_vfr":
        source_video.parent.mkdir(parents=True)
        run_bundled_ffmpeg(
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=64x64:rate=30:duration=2",
            "-vf",
            r"select=if(lt(t\,1)\,not(mod(n\,2))\,not(mod(n\,5)))",
            "-fps_mode",
            "vfr",
            "-c:v",
            "libx264",
            str(source_video),
        )
    elif video_shape == "audio_tail":
        make_test_video_with_audio_tail(source_video, video_duration_sec=1, audio_duration_sec=1.5)
    else:
        make_test_video(source_video, duration_sec=6, fps=5)
    pm, _project_path = _setup_narrator_project(
        tmp_path, video_bytes=source_video.read_bytes(), audio_bytes=wav_bytes(audio_microseconds / 1_000_000)
    )
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))
    read_model = PresentationReadModelService(pm)

    preview = await read_model.materialize_unit(
        project_name="demo", resource_type="videos", resource_id="E1S01", variant="use_tts"
    )
    bundle = await PresentationBundleService(pm, presentation_reader=read_model).export_unit(
        project_name="demo", resource_type="videos", resource_id="E1S01", variant="use_tts"
    )

    assert preview.presentation.video.duration_microseconds == video_microseconds
    assert preview.presentation.narration_audio is not None
    assert preview.presentation.narration_audio.duration_microseconds == audio_microseconds
    with zipfile.ZipFile(bundle) as archive:
        model = json.loads(archive.read("presentation.json"))
    assert model["video"]["duration_microseconds"] == video_microseconds
    assert model["narration_audio"]["duration_microseconds"] == audio_microseconds


async def test_tts_longer_than_its_video_is_presented_whole_for_preview_and_bundle(
    narrator_project: NarratorProject,
) -> None:
    pm, project_path = narrator_project

    async def probe(path: Path) -> float | None:
        return 7.0 if path.suffix == ".wav" else 6.25

    service = PresentationReadModelService(
        pm,
        duration_probe=probe,
    )

    result = await service.materialize_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="use_tts",
    )

    presentation = result.presentation
    assert presentation.video.duration_microseconds == 6_250_000
    assert presentation.narration_audio is not None
    assert presentation.narration_audio.duration_microseconds == 7_000_000
    assert presentation.subtitles[-1].end_microseconds == 7_000_000
    assert result.presentation_artifact_path is not None
    assert (project_path / result.presentation_artifact_path).is_file()
    bundle = await PresentationBundleService(pm, presentation_reader=service).export_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="use_tts",
    )
    with zipfile.ZipFile(bundle) as archive:
        packaged = json.loads(archive.read("presentation.json"))
    assert packaged["narration_audio"]["duration_microseconds"] == 7_000_000


def _strip_video_provenance(project_path: Path, *, manual_upload: bool = False) -> None:
    versions_path = project_path / "versions" / "versions.json"
    versions_value = json.loads(versions_path.read_text(encoding="utf-8"))
    records = versions_value["videos"]["E1S01"]["versions"]
    records[0] = {
        key: value
        for key, value in records[0].items()
        if key in {"version", "file", "prompt", "created_at", "_previous_current_version"}
    }
    if manual_upload:
        records[0]["source"] = "manual_upload"
    write_json(versions_path, versions_value)


def _mark_e1s01_manual_upload(project_path: Path) -> None:
    _strip_video_provenance(project_path, manual_upload=True)
    path = "videos/scene_E1S01.mp4"
    ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).register(
        ArtifactKey.episode_video(1, "E1S01"),
        artifact_path=path,
        basis=build_uploaded_video_basis(content_digest=hashlib.sha256((project_path / path).read_bytes()).hexdigest()),
    )


def _add_planned_episode_without_script(project_path: Path) -> None:
    project_file = project_path / "project.json"
    project = json.loads(project_file.read_text(encoding="utf-8"))
    planned = {"episode": 2, "script_file": "scripts/episode_2.json"}
    project["episodes"].append(planned)
    write_json(project_file, project)
    assert not (project_path / "scripts" / "episode_2.json").exists()


async def test_uploaded_video_with_conflicting_record_digest_is_rejected(
    narrator_project: NarratorProject,
) -> None:
    pm, project_path = narrator_project
    _mark_e1s01_manual_upload(project_path)
    versions_file = VersionManager(project_path).versions_file
    versions = json.loads(versions_file.read_text())
    versions["videos"]["E1S01"]["versions"][0]["content_digest"] = "0" * 64
    write_json(versions_file, versions)
    with pytest.raises(PresentationUnavailableError, match="digest"):
        await PresentationReadModelService(pm).materialize_unit(
            project_name="demo",
            resource_type="videos",
            resource_id="E1S01",
            variant="post_production",
        )


async def test_duplicate_uploaded_unit_is_rejected_for_single_and_episode_requests(
    narrator_project: NarratorProject,
) -> None:
    pm, project_path = narrator_project
    _mark_e1s01_manual_upload(project_path)
    _add_planned_episode_without_script(project_path)
    script = pm.load_script("demo", "episode_1.json")
    write_json(project_path / "scripts" / "episode_2.json", dict(script, episode=2))
    reader = PresentationReadModelService(pm)
    with pytest.raises(PresentationUnavailableError, match="one owning episode"):
        await reader.materialize_unit(
            project_name="demo", resource_type="videos", resource_id="E1S01", variant="use_tts"
        )
    with pytest.raises(PresentationUnavailableError, match="one owning episode"):
        await reader.materialize_episode(project_name="demo", episode=1, variant="use_tts")


async def test_generated_video_without_typed_provenance_fails_closed(
    narrator_project: NarratorProject,
) -> None:
    pm, project_path = narrator_project
    _strip_video_provenance(project_path)

    read_model = PresentationReadModelService(
        pm,
    )

    with pytest.raises(PresentationUnavailableError, match="typed presentation provenance"):
        await read_model.materialize_unit(
            project_name="demo",
            resource_type="videos",
            resource_id="E1S01",
            variant="post_production",
        )


async def test_current_presentation_reselects_when_version_changes_during_media_probe(
    narrator_project: NarratorProject,
) -> None:
    pm, project_path = narrator_project
    versions = VersionManager(project_path)
    switched = False

    async def probe(path: Path) -> float | None:
        nonlocal switched
        if path.suffix == ".mp4" and not switched:
            switched = True
            await asyncio.to_thread(_add_replacement_version)
        return 6.25

    def _add_replacement_version() -> None:
        current = versions.get_versions("videos", "E1S01")["versions"][0]
        versions.add_version(
            "videos",
            "E1S01",
            "replacement",
            source_file=project_path / current["file"],
            **{
                key: value
                for key, value in current.items()
                if key
                not in {
                    "version",
                    "file",
                    "filename",
                    "prompt",
                    "created_at",
                    "is_current",
                    "file_url",
                    "restored_from",
                    "_previous_current_version",
                }
            },
        )

    service = PresentationReadModelService(
        pm,
        duration_probe=probe,
    )
    result = await service.materialize_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="post_production",
    )

    assert result.presentation.video.media.version == 2
    assert result.presentation_artifact_path is not None
    persisted = json.loads((project_path / result.presentation_artifact_path).read_text(encoding="utf-8"))
    assert persisted["video"]["version"] == 2


async def test_materialize_unit_rolls_back_presentation_when_replace_succeeds_then_raises(
    narrator_project: NarratorProject,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    import lib.infra.json_io as json_io_mod

    pm, project_path = narrator_project

    service = PresentationReadModelService(pm, duration_probe=_narrator_duration)
    first = await service.materialize_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="post_production",
    )
    assert first.subtitle_artifact_path is not None
    assert first.presentation_artifact_path is not None
    subtitle_file = project_path / first.subtitle_artifact_path
    presentation_file = project_path / first.presentation_artifact_path
    original_subtitle = subtitle_file.read_bytes()
    original_presentation = presentation_file.read_bytes()

    # Keep subtitle content identical while changing presentation content (video duration).
    async def changed_video_probe(path: Path) -> float | None:
        return 4.5 if path.suffix == ".wav" else 9.0

    service_updated = PresentationReadModelService(pm, duration_probe=changed_video_probe)

    real_replace = os.replace
    injected = False

    def replace_then_fail(src: os.PathLike[str] | str, dst: os.PathLike[str] | str) -> None:
        nonlocal injected
        real_replace(src, dst)
        if not injected and Path(dst) == presentation_file:
            injected = True
            raise OSError("post-replace failure after destination changed")

    monkeypatch.setattr(json_io_mod.os, "replace", replace_then_fail)

    with pytest.raises(OSError, match="post-replace failure"):
        await service_updated.materialize_unit(
            project_name="demo",
            resource_type="videos",
            resource_id="E1S01",
            variant="post_production",
        )

    assert injected is True
    assert subtitle_file.read_bytes() == original_subtitle
    assert presentation_file.read_bytes() == original_presentation


async def test_batch_materialization_uses_single_manifest_commit_and_skips_writes_when_warm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """冷批量物化将多个单元的 Manifest 登记合并为一次原子替换；热命中时文件与 Manifest 均零写入。"""
    source_video = tmp_path / "src.mp4"
    make_test_video(source_video, duration_sec=2, fps=10)
    pm, project_path = _setup_narrator_project(
        tmp_path,
        video_bytes=source_video.read_bytes(),
        audio_bytes=wav_bytes(1.5),
    )
    # 切换到 SQLite 历史并追加两个单元，模拟真实多单元批量物化。
    versions_data = json.loads((project_path / "versions" / "versions.json").read_text(encoding="utf-8"))
    (project_path / "versions" / "versions.json").unlink()
    VersionManager(project_path).enable_sqlite_history(versions_data)

    script_path = project_path / "scripts" / "episode_1.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    for uid in ("E1S02", "E1S03"):
        item = {
            **script["segments"][0],
            "segment_id": uid,
            "novel_text": f"旁白 {uid}",
            "generated_assets": {
                "storyboard_image": f"storyboards/scene_{uid}.png",
                "video_clip": f"videos/scene_{uid}.mp4",
                "narration_audio": f"audio/segment_{uid}.wav",
            },
        }
        script["segments"].append(item)
        (project_path / f"storyboards/scene_{uid}.png").write_bytes(b"storyboard")
        (project_path / f"videos/scene_{uid}.mp4").write_bytes(source_video.read_bytes())
        (project_path / f"audio/segment_{uid}.wav").write_bytes(wav_bytes(1.5))
    write_json(script_path, script)
    settings = TtsSynthesisSettings("openai", "tts-1", "alloy", 1.0)
    versions = VersionManager(project_path)
    manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project_path))
    for item in script["segments"][1:]:
        uid = item["segment_id"]
        prep = register_storyboard_video(
            project_path, item, duration_seconds=8, duration_tiers=(4, 8, 12), request_digest="e" * 64
        )
        audio_basis = build_narration_audio_basis(prep)
        versions.add_version(
            "audio",
            uid,
            canonical_narration_text(prep),
            source_file=project_path / f"audio/segment_{uid}.wav",
            execution_script_file="episode_1.json",
            artifact_episode=1,
            artifact_audio_basis=ArtifactBasisDescriptor.from_basis(audio_basis).to_dict(),
            tts_basis_digest=audio_basis.digest,
            tts_actual_duration_seconds=1.5,
            tts_provider_id=settings.provider_id,
            tts_model_id=settings.model_id,
            tts_voice=settings.voice,
            tts_speed=settings.speed,
        )
        manifest.register(
            ArtifactKey.episode_audio(1, uid),
            artifact_path=f"audio/segment_{uid}.wav",
            basis=audio_basis,
        )

    replace_calls = 0
    real_atomic_replace = ProjectArtifactManifestAdapter._atomic_replace

    def counting_atomic_replace(self: ProjectArtifactManifestAdapter, content: bytes, root_fd: int | None) -> None:
        nonlocal replace_calls
        replace_calls += 1
        real_atomic_replace(self, content, root_fd)

    monkeypatch.setattr(ProjectArtifactManifestAdapter, "_atomic_replace", counting_atomic_replace)

    content = EditTimelineContent(
        clips=tuple(
            EditClip.model_validate(
                {
                    "id": f"c{i}",
                    "source": {"kind": "shot", "unit_id": uid},
                    "trim": {"in_us": 0, "out_us": 1_500_000},
                    "source_volume": 1.0,
                    "carries_narration": True,
                }
            )
            for i, uid in enumerate(("E1S01", "E1S02", "E1S03"), start=1)
        )
    )

    # 1. 冷跑：3 个单元 × 2 个产物（6 条 Manifest 登记）合并为 1 次 Manifest 原子替换。
    tum = TimelineUnitMaterials(pm)
    cold = await tum("demo", episode=1, content=content, narration="with_narration")
    assert list(cold.materials) == ["E1S01", "E1S02", "E1S03"]
    assert replace_calls == 1

    # 记录磁盘文件与 Manifest 的 inode / mtime，验证热跑零写盘。
    manifest_file = project_path / MANIFEST_FILENAME
    before_stats = {
        p: (p.stat().st_ino, p.stat().st_mtime_ns)
        for p in [
            manifest_file,
            *(project_path / "subtitles" / "episode_1").glob("*.json"),
            *(project_path / "presentations" / "episode_1").glob("*.json"),
        ]
    }
    assert len(before_stats) == 7

    # 2. 热跑（TimelineUnitMaterials 与 materialize_episode）：零写盘、结果完全一致。
    warm = await tum("demo", episode=1, content=content, narration="with_narration")
    ep_warm = await PresentationReadModelService(pm).materialize_episode(
        project_name="demo", episode=1, variant="use_tts"
    )
    assert warm == cold
    assert [p.presentation.unit_id for p in ep_warm.presentations] == ["E1S01", "E1S02", "E1S03"]
    assert replace_calls == 1
    after_stats = {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in before_stats}
    assert after_stats == before_stats


async def test_batch_materialization_rolls_back_all_units_on_mid_batch_replace_failure(
    narrator_project: NarratorProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    import lib.infra.json_io as json_io_mod

    pm, project_path = narrator_project
    _add_second_narrator_video(project_path)

    service = PresentationReadModelService(pm, duration_probe=_narrator_duration)
    baseline = await service.materialize_episode(project_name="demo", episode=1, variant="post_production")
    assert len(baseline.presentations) == 2

    tracked_files = [
        project_path / path
        for item in baseline.presentations
        for path in (item.subtitle_artifact_path, item.presentation_artifact_path)
        if path is not None
    ]
    before_bytes = {p: p.read_bytes() for p in tracked_files}
    manifest_before = (project_path / MANIFEST_FILENAME).read_bytes()

    async def changed_probe(path: Path) -> float | None:
        return 4.5 if path.suffix == ".wav" else 9.0

    failing_target = project_path / baseline.presentations[1].presentation_artifact_path
    real_replace = os.replace
    injected = False

    def fail_on_second_unit(src: os.PathLike[str] | str, dst: os.PathLike[str] | str) -> None:
        nonlocal injected
        real_replace(src, dst)
        if not injected and Path(dst) == failing_target:
            injected = True
            raise OSError("mid-batch disk error")

    monkeypatch.setattr(json_io_mod.os, "replace", fail_on_second_unit)

    with pytest.raises(OSError, match="mid-batch disk error"):
        await PresentationReadModelService(pm, duration_probe=changed_probe).materialize_episode(
            project_name="demo", episode=1, variant="post_production"
        )

    assert injected is True
    assert {p: p.read_bytes() for p in tracked_files} == before_bytes
    assert (project_path / MANIFEST_FILENAME).read_bytes() == manifest_before


async def test_timeline_unit_materials_preserves_error_and_fake_reader_contracts(
    narrator_project: NarratorProject,
) -> None:
    pm, project_path = narrator_project
    content = EditTimelineContent(
        clips=(
            EditClip.model_validate(
                {
                    "id": "c1",
                    "source": {"kind": "shot", "unit_id": "E1S01"},
                    "trim": {"in_us": 0, "out_us": 1_000_000},
                    "source_volume": 1.0,
                }
            ),
        )
    )
    tum = TimelineUnitMaterials(pm)
    with pytest.raises(EditTimelineError) as missing_ep:
        await tum("demo", episode=99, content=content, narration="without_narration")
    assert missing_ep.value.code == "episode_not_found"

    _strip_video_provenance(project_path)
    with pytest.raises(UnitMaterialUnavailableError) as bad_unit:
        await tum("demo", episode=1, content=content, narration="without_narration")
    assert bad_unit.value.unit_id == "E1S01"

    # 自定义子类覆写 materialize_unit 时仍走原逐单元路径，不绕过注入点。
    called: list[str] = []

    class _RecordingReader(PresentationReadModelService):
        async def materialize_unit(self, **kwargs: object):
            called.append(str(kwargs["resource_id"]))
            raise PresentationUnavailableError("custom-reader-stop")

    with pytest.raises(UnitMaterialUnavailableError, match="custom-reader-stop"):
        await TimelineUnitMaterials(pm, presentation_reader=_RecordingReader(pm))(
            "demo", episode=1, content=content, narration="without_narration"
        )
    assert called == ["E1S01"]
