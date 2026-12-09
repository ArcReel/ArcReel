"""Project adapter contracts for the shared presentation read model."""

import asyncio
import hashlib
import json
import threading
import zipfile
from collections import Counter
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import (
    ArtifactBasisDescriptor,
    ArtifactKey,
    ArtifactManifest,
    ArtifactStatus,
    ProjectArtifactManifestAdapter,
    compose_video_artifact_basis,
)
from lib.artifacts.version_manager import VersionManager
from lib.artifacts.video_artifact_facts import VideoArtifactCurrencyFacts
from lib.artifacts.visual_artifact_provenance import (
    build_storyboard_video_artifact_visual_basis,
    build_uploaded_video_basis,
)
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.speech.narration_delivery import TtsSynthesisSettings, build_narration_audio_basis, canonical_narration_text
from lib.speech.speech_artifact_provenance import (
    build_mechanical_subtitle_basis,
    build_video_duration_basis,
    build_video_speech_basis,
    media_content_digest,
)
from lib.speech.speech_composition import admit_script_unit
from server.services.presentation.presentation_bundle import PresentationBundleService
from server.services.presentation.presentation_read_model import (
    PresentationReadModelService,
    PresentationUnavailableError,
)
from tests.factories import make_test_video, make_test_video_with_audio_tail, run_bundled_ffmpeg, wav_bytes
from tests.fakes import use_private_tempdir


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def _setup_narrator_project(
    tmp_path: Path,
    *,
    video_bytes: bytes = b"provider-video-v1",
    audio_bytes: bytes = b"tts-audio-v1",
) -> tuple[ProjectManager, Path, TtsSynthesisSettings]:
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
        "video_prompt": {"action": "Clouds move", "camera_motion": "Static"},
        "generated_assets": {
            "storyboard_image": "storyboards/scene_E1S01.png",
            "video_clip": "videos/scene_E1S01.mp4",
            "narration_audio": "audio/segment_E1S01.wav",
        },
    }
    script = {"episode": 1, "content_mode": "narration", "segments": [item]}
    _write_json(project_path / "project.json", project)
    _write_json(project_path / "scripts" / "episode_1.json", script)
    storyboard = project_path / "storyboards" / "scene_E1S01.png"
    storyboard.write_bytes(b"storyboard")
    video = project_path / "videos" / "scene_E1S01.mp4"
    video.write_bytes(video_bytes)
    audio = project_path / "audio" / "segment_E1S01.wav"
    audio.write_bytes(audio_bytes)

    preparation = admit_script_unit("segments", item).preparation
    visual = build_storyboard_video_artifact_visual_basis(
        resource_id="E1S01",
        visual_prompt=item["video_prompt"],
        storyboard_image=storyboard,
        end_frame_image=None,
        aspect_ratio="9:16",
    )
    speech = build_video_speech_basis(preparation)
    duration = build_video_duration_basis(8)
    currency = VideoArtifactCurrencyFacts(
        episode=1,
        request_duration_seconds=8,
        visual_basis=visual,
        speech_basis=speech,
        duration_basis=duration,
        video_basis=compose_video_artifact_basis(visual=visual, speech=speech, duration=duration),
        voice_style_speakers=(),
        duration_tiers=(4, 8, 12),
        reference_image_limit=None,
        parent_version=0,
    )
    versions = VersionManager(project_path)
    versions.add_version(
        "videos",
        "E1S01",
        "video",
        source_file=video,
        execution_checkpoint_schema_version=3,
        execution_script_file="episode_1.json",
        execution_duration_seconds=8,
        execution_request_digest="d" * 64,
        execution_provider_media=[],
        execution_generate_audio=True,
        artifact_video_currency=currency.to_dict(),
    )
    ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).register(
        ArtifactKey.episode_video(1, "E1S01"),
        artifact_path="videos/scene_E1S01.mp4",
        basis=currency.video_basis,
    )

    settings = TtsSynthesisSettings("openai", "tts-1", "alloy", 1.0)
    audio_basis = build_narration_audio_basis(preparation)
    versions.add_version(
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
    return ProjectManager(tmp_path), project_path, settings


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
    _write_json(script_path, script)
    storyboard = project_path / "storyboards" / "scene_E1S02.png"
    storyboard.write_bytes(b"storyboard-2")
    video = project_path / "videos" / "scene_E1S02.mp4"
    video.write_bytes(b"provider-video-v2")

    preparation = admit_script_unit("segments", second_item).preparation
    visual = build_storyboard_video_artifact_visual_basis(
        resource_id="E1S02",
        visual_prompt=second_item["video_prompt"],
        storyboard_image=storyboard,
        end_frame_image=None,
        aspect_ratio="9:16",
    )
    speech = build_video_speech_basis(preparation)
    duration = build_video_duration_basis(8)
    currency = VideoArtifactCurrencyFacts(
        episode=1,
        request_duration_seconds=8,
        visual_basis=visual,
        speech_basis=speech,
        duration_basis=duration,
        video_basis=compose_video_artifact_basis(visual=visual, speech=speech, duration=duration),
        voice_style_speakers=(),
        duration_tiers=(4, 8, 12),
        reference_image_limit=None,
        parent_version=0,
    )
    VersionManager(project_path).add_version(
        "videos",
        "E1S02",
        "video",
        source_file=video,
        execution_checkpoint_schema_version=3,
        execution_script_file="episode_1.json",
        execution_duration_seconds=8,
        execution_request_digest="e" * 64,
        execution_provider_media=[],
        execution_generate_audio=True,
        artifact_video_currency=currency.to_dict(),
    )
    ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).register(
        ArtifactKey.episode_video(1, "E1S02"),
        artifact_path="videos/scene_E1S02.mp4",
        basis=currency.video_basis,
    )


async def test_current_tts_presentation_materializes_manifest_and_actual_media_boundaries(tmp_path: Path) -> None:
    pm, project_path, _settings = _setup_narrator_project(tmp_path)

    async def probe(path: Path) -> float | None:
        return 4.5 if path.suffix == ".wav" else 6.25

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


async def test_persisted_presentation_records_no_transition_and_stays_current(tmp_path: Path) -> None:
    pm, project_path, _settings = _setup_narrator_project(tmp_path)

    async def probe(path: Path) -> float | None:
        return 4.5 if path.suffix == ".wav" else 6.25

    result = await PresentationReadModelService(
        pm,
        duration_probe=probe,
    ).materialize_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="post_production",
    )
    assert result.presentation_artifact_path is not None
    persisted = json.loads((project_path / result.presentation_artifact_path).read_text(encoding="utf-8"))
    assert "transition_to_next" not in persisted
    assert "transition_to_next" not in result.to_dict()

    comparison = ArtifactCurrencyResolver(project_path).compare(
        ArtifactKey.episode_presentation(1, "E1S01", "post_production"),
        artifact_path=result.presentation_artifact_path,
    )

    assert comparison.status is ArtifactStatus.CURRENT


async def test_video_and_audio_use_their_semantic_duration_probes(tmp_path: Path) -> None:
    pm, project_path, _settings = _setup_narrator_project(tmp_path)
    video_probe = AsyncMock(return_value=6.25)
    audio_probe = AsyncMock(return_value=4.5)
    service = PresentationReadModelService(
        pm,
        video_duration_probe=video_probe,
        audio_duration_probe=audio_probe,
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
    video_probe.assert_awaited_once()
    audio_probe.assert_awaited_once()

    _mark_e1s01_manual_upload(project_path)
    video_probe.reset_mock()
    audio_probe.reset_mock()

    await service.materialize_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="post_production",
    )

    video_probe.assert_awaited_once()
    audio_probe.assert_not_awaited()


async def test_current_media_content_identity_is_reused_after_manifest_verification(tmp_path: Path) -> None:
    pm, project_path, _settings = _setup_narrator_project(tmp_path)
    digest_calls: Counter[Path] = Counter()

    def digest(path: Path) -> str:
        digest_calls[path] += 1
        return media_content_digest(path)

    async def probe(_path: Path) -> float | None:
        return 6.25

    service = PresentationReadModelService(
        pm,
        duration_probe=probe,
        content_digest=digest,
    )
    await service.materialize_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="post_production",
    )

    record = VersionManager(project_path).get_versions("videos", "E1S01")["versions"][0]
    selected_path = project_path / record["file"]
    canonical_path = project_path / "videos" / "scene_E1S01.mp4"
    assert digest_calls == Counter({selected_path: 1, canonical_path: 1})


async def test_stale_current_tts_remains_materializable_without_touching_paid_media(tmp_path: Path) -> None:
    pm, project_path, _settings = _setup_narrator_project(tmp_path)

    async def probe(path: Path) -> float | None:
        return 4.5 if path.suffix == ".wav" else 6.25

    service = PresentationReadModelService(
        pm,
        duration_probe=probe,
    )
    script_path = project_path / "scripts" / "episode_1.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    script["segments"][0]["novel_text"] = "新的旁白"
    _write_json(script_path, script)
    video_before = (project_path / "videos" / "scene_E1S01.mp4").read_bytes()
    audio_before = (project_path / "audio" / "segment_E1S01.wav").read_bytes()

    result = await service.materialize_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="use_tts",
    )

    assert result.presentation.selection == "current"
    assert result.presentation.currency == "stale"
    assert (project_path / "videos" / "scene_E1S01.mp4").read_bytes() == video_before
    assert (project_path / "audio" / "segment_E1S01.wav").read_bytes() == audio_before
    bundle = await PresentationBundleService(pm, presentation_reader=service).export_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="use_tts",
    )
    with zipfile.ZipFile(bundle) as archive:
        assert json.loads(archive.read("presentation.json"))["currency"] == "stale"


@pytest.mark.parametrize("uploaded", [False, True])
async def test_history_read_does_not_replace_current_presentation_or_manifest(tmp_path: Path, uploaded: bool) -> None:
    pm, project_path, _settings = _setup_narrator_project(tmp_path)
    if uploaded:
        _mark_e1s01_manual_upload(project_path)

    async def probe(path: Path) -> float | None:
        return 4.5 if path.suffix == ".wav" else 6.25

    service = PresentationReadModelService(
        pm,
        duration_probe=probe,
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


async def test_episode_materialization_skips_units_with_only_paid_history(tmp_path: Path) -> None:
    pm, project_path, _settings = _setup_narrator_project(tmp_path)
    script_path = project_path / "scripts" / "episode_1.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    history_only_item = {
        **script["segments"][0],
        "segment_id": "E1S02",
        "generated_assets": {"video_clip": "videos/scene_E1S02.mp4"},
    }
    script["segments"].append(history_only_item)
    _write_json(script_path, script)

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


async def test_episode_tts_materialization_keeps_video_without_selected_narration(tmp_path: Path) -> None:
    pm, project_path, _settings = _setup_narrator_project(tmp_path)
    _add_second_narrator_video(project_path)

    async def probe(path: Path) -> float | None:
        return 4.5 if path.suffix == ".wav" else 6.25

    service = PresentationReadModelService(
        pm,
        duration_probe=probe,
    )

    materialized = await service.materialize_episode(
        project_name="demo",
        episode=1,
        variant="use_tts",
    )

    assert [(result.presentation.unit_id, result.presentation.variant) for result in materialized.presentations] == [
        ("E1S01", "use_tts"),
        ("E1S02", "post_production"),
    ]


async def test_episode_materialization_restarts_as_one_snapshot_after_script_edit(tmp_path: Path) -> None:
    pm, project_path, _settings = _setup_narrator_project(tmp_path)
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


async def test_editable_bundle_contains_exact_selected_media_model_and_subtitles(tmp_path: Path) -> None:
    pm, project_path, _settings = _setup_narrator_project(tmp_path)

    async def probe(path: Path) -> float | None:
        return 4.5 if path.suffix == ".wav" else 6.25

    read_model = PresentationReadModelService(
        pm,
        duration_probe=probe,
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
        }
        model = json.loads(archive.read("presentation.json"))
        assert model["selection"] == "current"
        assert model["currency"] == "current"
        assert model["video"]["duration_microseconds"] == 6_250_000
        assert model["narration_audio"]["duration_microseconds"] == 4_500_000
        assert archive.read("media/video.mp4") == video_before
        assert archive.read("media/narration.wav") == audio_before
        assert "00:00:00.000 --> 00:00:04.500" in archive.read("subtitles.vtt").decode("utf-8")
    assert (project_path / "videos" / "scene_E1S01.mp4").read_bytes() == video_before
    assert (project_path / "audio" / "segment_E1S01.wav").read_bytes() == audio_before


async def test_cancelling_a_bundle_export_settles_the_packaging_and_removes_its_temp_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pm, _project_path, _settings = _setup_narrator_project(tmp_path)

    async def probe(path: Path) -> float | None:
        return 4.5 if path.suffix == ".wav" else 6.25

    read_model = PresentationReadModelService(
        pm,
        duration_probe=probe,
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
    pm, _project_path, _settings = _setup_narrator_project(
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


async def test_tts_longer_than_its_video_is_presented_whole_for_preview_and_bundle(tmp_path: Path) -> None:
    pm, project_path, _settings = _setup_narrator_project(tmp_path)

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


async def test_manual_upload_includes_narration_and_subtitles_in_presentation_and_bundle(tmp_path: Path) -> None:
    pm, project_path, _settings = _setup_narrator_project(tmp_path)
    _mark_e1s01_manual_upload(project_path)

    async def probe(_path: Path) -> float | None:
        return 6.25

    read_model = PresentationReadModelService(
        pm,
        duration_probe=probe,
    )
    result = await read_model.materialize_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="use_tts",
    )

    assert result.presentation.narration_audio is not None
    assert result.presentation.variant == "use_tts"
    assert result.persisted
    assert result.presentation.subtitles
    assert result.presentation.video.audio_enabled
    assert result.presentation.video.gain == 1

    bundle = await PresentationBundleService(pm, presentation_reader=read_model).export_unit(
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
        }
        assert archive.read("media/video.mp4") == b"provider-video-v1"
        assert json.loads(archive.read("presentation.json"))["provenance"] == "verified"


def _mark_e1s01_manual_upload(project_path: Path) -> None:
    versions_path = project_path / "versions" / "versions.json"
    versions_value = json.loads(versions_path.read_text(encoding="utf-8"))
    record = versions_value["videos"]["E1S01"]["versions"][0]
    versions_value["videos"]["E1S01"]["versions"][0] = {
        key: value
        for key, value in record.items()
        if key in {"version", "file", "prompt", "created_at", "_previous_current_version"}
    } | {"source": "manual_upload"}
    _write_json(versions_path, versions_value)
    path = "videos/scene_E1S01.mp4"
    ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).register(
        ArtifactKey.episode_video(1, "E1S01"),
        artifact_path=path,
        basis=build_uploaded_video_basis(content_digest=hashlib.sha256((project_path / path).read_bytes()).hexdigest()),
    )


def _add_planned_episode_without_script(project_path: Path, *, first: bool) -> None:
    project_file = project_path / "project.json"
    project = json.loads(project_file.read_text(encoding="utf-8"))
    planned = {"episode": 2, "script_file": "scripts/episode_2.json"}
    project["episodes"] = [planned, *project["episodes"]] if first else [*project["episodes"], planned]
    _write_json(project_file, project)
    assert not (project_path / "scripts" / "episode_2.json").exists()


async def test_manual_upload_skips_planned_episode_without_script(tmp_path: Path) -> None:
    pm, project_path, _settings = _setup_narrator_project(tmp_path)
    _mark_e1s01_manual_upload(project_path)
    _add_planned_episode_without_script(project_path, first=True)

    async def probe(_path: Path) -> float | None:
        return 6.25

    read_model = PresentationReadModelService(
        pm,
        duration_probe=probe,
    )
    result = await read_model.materialize_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="use_tts",
    )

    assert result.episode == 1
    assert result.presentation.provenance == "verified"


async def test_manual_upload_unit_missing_from_existing_scripts_stays_unavailable(tmp_path: Path) -> None:
    pm, project_path, _settings = _setup_narrator_project(tmp_path)
    _mark_e1s01_manual_upload(project_path)
    _add_planned_episode_without_script(project_path, first=False)
    (project_path / "scripts" / "episode_1.json").unlink()

    read_model = PresentationReadModelService(
        pm,
    )
    with pytest.raises(PresentationUnavailableError):
        await read_model.materialize_unit(
            project_name="demo",
            resource_type="videos",
            resource_id="E1S01",
            variant="use_tts",
        )


async def test_uploaded_video_with_conflicting_record_digest_is_rejected(tmp_path: Path) -> None:
    pm, project_path, _ = _setup_narrator_project(tmp_path)
    _mark_e1s01_manual_upload(project_path)
    versions_file = VersionManager(project_path).versions_file
    versions = json.loads(versions_file.read_text())
    versions["videos"]["E1S01"]["versions"][0]["content_digest"] = "0" * 64
    _write_json(versions_file, versions)
    with pytest.raises(PresentationUnavailableError, match="digest"):
        await PresentationReadModelService(pm).materialize_unit(
            project_name="demo",
            resource_type="videos",
            resource_id="E1S01",
            variant="post_production",
        )


async def test_duplicate_uploaded_unit_is_rejected_for_single_and_episode_requests(tmp_path: Path) -> None:
    pm, project_path, _ = _setup_narrator_project(tmp_path)
    _mark_e1s01_manual_upload(project_path)
    _add_planned_episode_without_script(project_path, first=False)
    script = pm.load_script("demo", "episode_1.json")
    _write_json(project_path / "scripts" / "episode_2.json", dict(script, episode=2))
    reader = PresentationReadModelService(pm)
    with pytest.raises(PresentationUnavailableError, match="one owning episode"):
        await reader.materialize_unit(
            project_name="demo", resource_type="videos", resource_id="E1S01", variant="use_tts"
        )
    with pytest.raises(PresentationUnavailableError, match="one owning episode"):
        await reader.materialize_episode(project_name="demo", episode=1, variant="use_tts")


async def test_generated_video_without_typed_provenance_fails_closed(tmp_path: Path) -> None:
    pm, project_path, _settings = _setup_narrator_project(tmp_path)
    versions_path = project_path / "versions" / "versions.json"
    versions_value = json.loads(versions_path.read_text(encoding="utf-8"))
    record = versions_value["videos"]["E1S01"]["versions"][0]
    versions_value["videos"]["E1S01"]["versions"][0] = {
        key: value
        for key, value in record.items()
        if key in {"version", "file", "prompt", "created_at", "_previous_current_version"}
    }
    _write_json(versions_path, versions_value)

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


async def test_current_presentation_reselects_when_version_changes_during_media_probe(tmp_path: Path) -> None:
    pm, project_path, _settings = _setup_narrator_project(tmp_path)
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


@pytest.mark.parametrize(
    ("text", "expected_cues"),
    [
        ("甲。乙乙乙！", ["甲。", "乙乙乙！"]),
        ("中文。Hello. Bye", ["中文。", "Hello. Bye"]),
        ("Kho\u0302ng sao. Đi thôi!", ["Không sao.", "Đi thôi!"]),
    ],
)
async def test_legacy_subtitle_policy_is_stale_and_regenerates_as_current(
    tmp_path: Path, text: str, expected_cues: list[str]
) -> None:
    pm, project_path, _settings = _setup_narrator_project(tmp_path)
    script_path = project_path / "scripts" / "episode_1.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    script["segments"][0]["novel_text"] = text
    _write_json(script_path, script)

    async def probe(path: Path) -> float | None:
        return 4.5 if path.suffix == ".wav" else 6.25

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
    assert result.subtitle_artifact_path is not None
    subtitle_key = ArtifactKey.episode_subtitle(1, "E1S01", "post_production")
    assert [cue.text for cue in result.presentation.subtitles] == expected_cues
    assert (
        ArtifactCurrencyResolver(project_path).compare(subtitle_key, artifact_path=result.subtitle_artifact_path).status
        is ArtifactStatus.CURRENT
    )
    preparation = admit_script_unit(
        "segments", json.loads((project_path / "scripts" / "episode_1.json").read_text(encoding="utf-8"))["segments"][0]
    ).preparation
    legacy_basis = build_mechanical_subtitle_basis(
        preparation,
        variant="post_production",
        video=result.presentation.video.media.evidence,
        timing_policy={"kind": "mechanical-text-length", "version": 1},
    )
    ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).register(
        subtitle_key,
        artifact_path=result.subtitle_artifact_path,
        basis=legacy_basis,
    )

    resolver = ArtifactCurrencyResolver(project_path)
    assert resolver.compare(subtitle_key, artifact_path=result.subtitle_artifact_path).status is ArtifactStatus.STALE

    regenerated = await service.materialize_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="post_production",
    )

    assert regenerated.subtitle_artifact_path is not None
    assert [cue.text for cue in regenerated.presentation.subtitles] == expected_cues
    assert (
        ArtifactCurrencyResolver(project_path)
        .compare(subtitle_key, artifact_path=regenerated.subtitle_artifact_path)
        .status
        is ArtifactStatus.CURRENT
    )


@pytest.mark.parametrize("variant", ["use_tts", "post_production"])
async def test_manual_reference_video_uses_admitted_speech_and_rejects_replan(tmp_path: Path, variant) -> None:
    pm, project_path, _settings = _setup_narrator_project(tmp_path)
    project = pm.load_project("demo")
    _write_json(project_path / "project.json", dict(project, generation_mode="reference_video"))
    script = {
        "episode": 1,
        "content_mode": "narration",
        "video_units": [{"unit_id": "E1S01", "duration_seconds": 8, "text": "{一}\n{二二}"}],
    }
    script_path = project_path / "scripts/episode_1.json"
    _write_json(script_path, script)
    relative = "reference_videos/E1S01.mp4"
    video = project_path / relative
    video.parent.mkdir()
    video.write_bytes(b"uploaded reference")
    VersionManager(project_path).add_version("reference_videos", "E1S01", "", source_file=video, source="manual_upload")
    ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).register(
        ArtifactKey.episode_video(1, "E1S01"),
        artifact_path=relative,
        basis=build_uploaded_video_basis(content_digest=hashlib.sha256(video.read_bytes()).hexdigest()),
    )
    service = PresentationReadModelService(
        pm,
        video_duration_probe=AsyncMock(return_value=6.0),
        audio_duration_probe=AsyncMock(return_value=4.5),
    )
    result = await service.materialize_unit(
        project_name="demo", resource_type="reference_videos", resource_id="E1S01", variant=variant
    )
    assert result.presentation.subtitles[-1].end_microseconds == (4_500_000 if variant == "use_tts" else 6_000_000)
    script["video_units"][0]["needs_replan"] = True
    _write_json(script_path, script)
    with pytest.raises(PresentationUnavailableError, match="not presentable"):
        await service.materialize_unit(
            project_name="demo", resource_type="reference_videos", resource_id="E1S01", variant=variant
        )


async def test_materialize_unit_skips_disk_rewrite_when_presentation_and_subtitles_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import server.services.presentation.presentation_read_model as read_model_mod
    from lib.artifacts.artifact_manifest import MANIFEST_FILENAME

    pm, project_path, _settings = _setup_narrator_project(tmp_path)

    async def probe(path: Path) -> float | None:
        return 4.5 if path.suffix == ".wav" else 6.25

    service = PresentationReadModelService(pm, duration_probe=probe)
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
    manifest_file = project_path / MANIFEST_FILENAME

    from lib.infra.json_io import atomic_write_json

    reference_subtitle = tmp_path / "reference_subtitle.json"
    reference_presentation = tmp_path / "reference_presentation.json"
    atomic_write_json(reference_subtitle, first.presentation.subtitle_artifact_dict())
    atomic_write_json(reference_presentation, first.to_dict())
    assert subtitle_file.read_bytes() == reference_subtitle.read_bytes()
    assert presentation_file.read_bytes() == reference_presentation.read_bytes()

    before_stats = {
        path: (path.stat().st_ino, path.stat().st_mtime_ns)
        for path in (subtitle_file, presentation_file, manifest_file)
    }

    written_paths: list[Path] = []
    real_write_bytes = read_model_mod.atomic_write_bytes

    def tracking_write_bytes(path: Path, data: bytes, *, journal: bool = True) -> None:
        written_paths.append(path)
        real_write_bytes(path, data, journal=journal)

    monkeypatch.setattr(read_model_mod, "atomic_write_bytes", tracking_write_bytes)

    second = await service.materialize_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="post_production",
    )
    assert second == first
    assert written_paths == []
    for path, expected_stat in before_stats.items():
        current = path.stat()
        assert (current.st_ino, current.st_mtime_ns) == expected_stat

    script_path = project_path / "scripts" / "episode_1.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    script["segments"][0]["novel_text"] = "更新后的旁白字幕。"
    _write_json(script_path, script)

    third = await service.materialize_unit(
        project_name="demo",
        resource_type="videos",
        resource_id="E1S01",
        variant="post_production",
    )
    assert [cue.text for cue in third.presentation.subtitles] == ["更新后的旁白字幕。"]
    assert set(written_paths) == {subtitle_file, presentation_file}
    assert json.loads(subtitle_file.read_text(encoding="utf-8")) == third.presentation.subtitle_artifact_dict()
    assert json.loads(presentation_file.read_text(encoding="utf-8")) == third.to_dict()


async def test_materialize_unit_rolls_back_presentation_when_replace_succeeds_then_raises(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    import lib.infra.json_io as json_io_mod

    pm, project_path, _settings = _setup_narrator_project(tmp_path)

    async def probe(path: Path) -> float | None:
        return 4.5 if path.suffix == ".wav" else 6.25

    service = PresentationReadModelService(pm, duration_probe=probe)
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
