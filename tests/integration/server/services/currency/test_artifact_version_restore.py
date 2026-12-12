from dataclasses import replace
from pathlib import Path

import pytest

from lib.artifacts.artifact_activation import register_current_artifact
from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactBasisDescriptor,
    ArtifactKey,
    ArtifactManifest,
    ArtifactManifestEntry,
    ProjectArtifactManifestAdapter,
    compose_video_artifact_basis,
)
from lib.artifacts.artifact_version_provenance import VIDEO_CURRENCY_DURATION_FIELD
from lib.artifacts.version_manager import VersionManager
from lib.artifacts.video_artifact_facts import VideoArtifactCurrencyFacts
from lib.artifacts.visual_artifact_provenance import build_storyboard_video_artifact_visual_basis
from lib.project.project_manager import ProjectManager
from lib.project.project_summary import ProjectSummaryService
from lib.speech.narration_delivery import build_narration_audio_basis_from_canonical_text
from lib.speech.speech_artifact_provenance import build_video_duration_basis, build_video_speech_basis
from lib.speech.speech_composition import admit_script_unit
from server.services.currency.artifact_version_restore import (
    get_typed_media_restore_target,
    restore_typed_media_version,
)
from tests.factories import wav_bytes


def _descriptor(seed: str, *, kind: str = "narration-delivery/tts-audio") -> ArtifactBasisDescriptor:
    audio = kind == "narration-delivery/tts-audio"
    return ArtifactBasisDescriptor.from_basis(
        ArtifactBasis.build(kind, kind_version=2 if audio else 1, inputs={"text" if audio else "seed": seed})
    )


def _project(tmp_path: Path) -> tuple[ProjectManager, Path]:
    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    pm.save_script(
        "demo",
        {
            "episode": 1,
            "title": "E1",
            "content_mode": "narration",
            "segments": [
                {
                    "segment_id": "E1S01",
                    "novel_text": "旁白",
                    "generated_assets": {
                        "narration_audio": "audio/segment_E1S01.wav",
                        "status": "pending",
                    },
                }
            ],
        },
        "episode_1.json",
        validate=False,
    )
    return pm, pm.get_project_path("demo")


def _add_audio_version(
    vm: VersionManager,
    current: Path,
    *,
    content: bytes,
    basis: ArtifactBasisDescriptor | None,
    corrupt: dict | None = None,
) -> int:
    current.parent.mkdir(parents=True, exist_ok=True)
    current.write_bytes(content)
    metadata = (
        {
            "artifact_episode": 1,
            "artifact_audio_basis": basis.to_dict(),
            "execution_script_file": "episode_1.json",
            "tts_actual_duration_seconds": 5.0,
            "tts_provider_id": "dashscope",
            "tts_model_id": "qwen3-tts-flash",
            "tts_voice": "Cherry",
            "tts_speed": None,
            "tts_basis_digest": basis.digest,
        }
        if basis is not None
        else {}
    )
    metadata.update(corrupt or {})
    return vm.add_version("audio", "E1S01", content.decode(), source_file=current, **metadata)


def test_typed_audio_restore_selects_media_script_pointer_and_manifest_together(tmp_path):
    pm, project_path = _project(tmp_path)
    vm = VersionManager(project_path)
    current = project_path / "audio" / "segment_E1S01.wav"
    old_basis = _descriptor("old")
    current_basis = _descriptor("current")
    old_version = _add_audio_version(vm, current, content=b"old", basis=old_basis)
    _add_audio_version(vm, current, content=b"current", basis=current_basis)
    adapter = ProjectArtifactManifestAdapter(project_path)
    ArtifactManifest(adapter).register_descriptor(
        ArtifactKey.episode_audio(1, "E1S01"),
        artifact_path="audio/segment_E1S01.wav",
        basis=current_basis,
    )

    result = restore_typed_media_version(
        project_manager=pm,
        project_name="demo",
        project_path=project_path,
        versions=vm,
        resource_type="audio",
        resource_id="E1S01",
        version=old_version,
        current_file=current,
        artifact_path="audio/segment_E1S01.wav",
    )

    assert result["restored_version"] == old_version
    assert current.read_bytes() == b"old"
    assert vm.get_current_version("audio", "E1S01") == old_version
    assets = pm.load_script("demo", "episode_1.json")["segments"][0]["generated_assets"]
    assert assets["narration_audio"] == "audio/segment_E1S01.wav"
    assert adapter.get_entry(ArtifactKey.episode_audio(1, "E1S01")) == ArtifactManifestEntry(
        artifact_path="audio/segment_E1S01.wav",
        basis_digest=old_basis.digest,
    )


def test_typed_audio_restore_accepts_legacy_project_without_episode_index(tmp_path):
    pm, project_path = _project(tmp_path)
    vm = VersionManager(project_path)
    current = project_path / "audio" / "segment_E1S01.wav"
    old_basis = _descriptor("old")
    old_version = _add_audio_version(vm, current, content=b"old", basis=old_basis)
    _add_audio_version(vm, current, content=b"current", basis=_descriptor("current"))
    pm.update_project("demo", lambda project: project.pop("episodes", None))

    result = restore_typed_media_version(
        project_manager=pm,
        project_name="demo",
        project_path=project_path,
        versions=vm,
        resource_type="audio",
        resource_id="E1S01",
        version=old_version,
        current_file=current,
        artifact_path="audio/segment_E1S01.wav",
    )

    assert result["restored_version"] == old_version
    assert current.read_bytes() == b"old"


def test_restore_registration_failure_rolls_back_media_pointer_and_script(tmp_path, monkeypatch):
    pm, project_path = _project(tmp_path)
    vm = VersionManager(project_path)
    current = project_path / "audio" / "segment_E1S01.wav"
    old_basis = _descriptor("old")
    current_basis = _descriptor("current")
    old_version = _add_audio_version(vm, current, content=b"old", basis=old_basis)
    current_version = _add_audio_version(vm, current, content=b"current", basis=current_basis)
    adapter = ProjectArtifactManifestAdapter(project_path)
    ArtifactManifest(adapter).register_descriptor(
        ArtifactKey.episode_audio(1, "E1S01"),
        artifact_path="audio/segment_E1S01.wav",
        basis=current_basis,
    )
    before_script = (project_path / "scripts" / "episode_1.json").read_bytes()

    def _fail(*args, **kwargs):
        raise RuntimeError("injected manifest failure")

    monkeypatch.setattr(  # audit-tests: io-fault-injection -- 注入 manifest 事务登记失败以验证媒体与剧本回滚
        ArtifactManifest, "register_descriptor_transactionally", _fail
    )

    with pytest.raises(RuntimeError, match="injected manifest failure"):
        restore_typed_media_version(
            project_manager=pm,
            project_name="demo",
            project_path=project_path,
            versions=vm,
            resource_type="audio",
            resource_id="E1S01",
            version=old_version,
            current_file=current,
            artifact_path="audio/segment_E1S01.wav",
        )

    assert current.read_bytes() == b"current"
    assert vm.get_current_version("audio", "E1S01") == current_version
    assert (project_path / "scripts" / "episode_1.json").read_bytes() == before_script
    assert adapter.get_entry(ArtifactKey.episode_audio(1, "E1S01")).basis_digest == current_basis.digest


def test_legacy_audio_restore_without_typed_basis_is_rejected_without_mutation(tmp_path):
    pm, project_path = _project(tmp_path)
    vm = VersionManager(project_path)
    current = project_path / "audio" / "segment_E1S01.wav"
    legacy_version = _add_audio_version(vm, current, content=b"legacy", basis=None)
    current_basis = _descriptor("current")
    current_version = _add_audio_version(vm, current, content=b"current", basis=current_basis)

    with pytest.raises(ValueError, match="typed artifact metadata"):
        restore_typed_media_version(
            project_manager=pm,
            project_name="demo",
            project_path=project_path,
            versions=vm,
            resource_type="audio",
            resource_id="E1S01",
            version=legacy_version,
            current_file=current,
            artifact_path="audio/segment_E1S01.wav",
        )

    assert current.read_bytes() == b"current"
    assert vm.get_current_version("audio", "E1S01") == current_version


@pytest.mark.parametrize(
    "corrupt",
    [
        {"prompt_mismatch": True},
        {"tts_voice": ""},
        {"tts_provider_id": None},
        {"tts_model_id": False},
        {"tts_speed": -1},
        {"tts_actual_duration_seconds": 0},
    ],
)
def test_audio_restore_rejects_damaged_frozen_record(tmp_path, corrupt):
    pm, project_path = _project(tmp_path)
    vm = VersionManager(project_path)
    current = project_path / "audio" / "segment_E1S01.wav"
    unverifiable = _descriptor("different prompt" if "prompt_mismatch" in corrupt else "old")
    invalid_version = _add_audio_version(
        vm, current, content=b"old", basis=unverifiable, corrupt={} if "prompt_mismatch" in corrupt else corrupt
    )
    current_version = _add_audio_version(vm, current, content=b"current", basis=_descriptor("current"))

    with pytest.raises(ValueError, match="typed artifact metadata"):
        restore_typed_media_version(
            project_manager=pm,
            project_name="demo",
            project_path=project_path,
            versions=vm,
            resource_type="audio",
            resource_id="E1S01",
            version=invalid_version,
            current_file=current,
            artifact_path="audio/segment_E1S01.wav",
        )

    assert current.read_bytes() == b"current"
    assert vm.get_current_version("audio", "E1S01") == current_version


def test_video_restore_rejects_composite_kind_without_complete_v3_components(tmp_path):
    project_path = tmp_path / "demo"
    current = project_path / "videos" / "scene_E1S01.mp4"
    current.parent.mkdir(parents=True)
    current.write_bytes(b"video")
    vm = VersionManager(project_path)
    kind_only = _descriptor("video", kind="artifact-components/video")
    version = vm.add_version(
        "videos",
        "E1S01",
        "video",
        source_file=current,
        artifact_episode=1,
        execution_script_file="episode_1.json",
        artifact_video_basis=kind_only.to_dict(),
    )

    with pytest.raises(ValueError, match="typed artifact metadata"):
        get_typed_media_restore_target(
            vm,
            project_manager=ProjectManager(tmp_path),
            project_name=project_path.name,
            resource_type="videos",
            resource_id="E1S01",
            version=version,
        )


def _seed_tts_raised_video_project(tmp_path: Path, *, raised_duration_seconds: int = 8) -> tuple[ProjectManager, Path]:
    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    pm.update_project(
        "demo",
        lambda project: project.update(
            narration_delivery="use_tts",
            audio_backend="dashscope/qwen3-tts-flash",
            narration_voice="Cherry",
        ),
    )
    project_path = pm.get_project_path("demo")
    storyboard = project_path / "storyboards" / "scene_E1S1.png"
    audio = project_path / "audio" / "segment_E1S1.wav"
    video = project_path / "videos" / "scene_E1S1.mp4"
    for target, payload in (
        (storyboard, b"storyboard-bytes"),
        (audio, wav_bytes(duration_seconds=5.0)),
        (video, b"raised-video-bytes"),
    ):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
    segment = {
        "segment_id": "E1S1",
        "novel_text": "旁白文本",
        "duration_seconds": 4,
        "characters_in_segment": [],
        "scenes": [],
        "props": [],
        "image_prompt": "画面",
        "video_prompt": "镜头",
        "generated_assets": {
            "storyboard_image": "storyboards/scene_E1S1.png",
            "narration_audio": "audio/segment_E1S1.wav",
            "video_clip": "videos/scene_E1S1.mp4",
            "status": "completed",
        },
    }
    pm.save_script(
        "demo",
        {"episode": 1, "title": "E1", "content_mode": "narration", "segments": [segment]},
        "episode_1.json",
        validate=False,
    )
    project = pm.load_project("demo")
    vm = VersionManager(project_path)
    audio_basis = ArtifactBasisDescriptor.from_basis(build_narration_audio_basis_from_canonical_text("旁白文本"))
    vm.add_version(
        "audio",
        "E1S1",
        segment["novel_text"],
        source_file=audio,
        artifact_episode=1,
        execution_script_file="episode_1.json",
        artifact_audio_basis=audio_basis.to_dict(),
        tts_actual_duration_seconds=5.0,
        tts_provider_id="dashscope",
        tts_model_id="qwen3-tts-flash",
        tts_voice="Cherry",
        tts_speed=None,
        tts_basis_digest=audio_basis.digest,
    )
    register_current_artifact(project_path, ArtifactKey.episode_storyboard(1, "E1S1"))
    register_current_artifact(
        project_path,
        ArtifactKey.episode_audio(1, "E1S1"),
        artifact_path="audio/segment_E1S1.wav",
        basis=audio_basis,
    )

    visual_basis = build_storyboard_video_artifact_visual_basis(
        resource_id="E1S1",
        visual_prompt=segment["video_prompt"],
        storyboard_image=storyboard,
        end_frame_image=None,
        aspect_ratio=str(project.get("aspect_ratio") or "9:16"),
    )
    speech_basis = build_video_speech_basis(admit_script_unit("segments", segment))
    paid_duration_basis = build_video_duration_basis(raised_duration_seconds)
    paid_video_basis = compose_video_artifact_basis(
        visual=visual_basis, speech=speech_basis, duration=paid_duration_basis
    )
    planned_duration_basis = build_video_duration_basis(4)
    current_video_basis = ArtifactBasisDescriptor.from_basis(
        compose_video_artifact_basis(visual=visual_basis, speech=speech_basis, duration=planned_duration_basis)
    )
    currency_facts = VideoArtifactCurrencyFacts(
        episode=1,
        request_duration_seconds=raised_duration_seconds,
        visual_basis=visual_basis,
        speech_basis=speech_basis,
        duration_basis=paid_duration_basis,
        video_basis=paid_video_basis,
        voice_style_speakers=(),
        duration_tiers=(4, 8, 12),
        reference_image_limit=None,
        parent_version=0,
    )
    vm.add_version(
        "videos",
        "E1S1",
        "video",
        source_file=video,
        artifact_episode=1,
        execution_checkpoint_schema_version=3,
        execution_script_file="episode_1.json",
        execution_duration_seconds=raised_duration_seconds,
        execution_provider_media=[],
        execution_request_digest="d" * 64,
        artifact_video_basis=ArtifactBasisDescriptor.from_basis(paid_video_basis).to_dict(),
        artifact_video_currency=currency_facts.to_dict(),
        **{VIDEO_CURRENCY_DURATION_FIELD: 4},
    )
    register_current_artifact(
        project_path,
        ArtifactKey.episode_video(1, "E1S1"),
        artifact_path="videos/scene_E1S1.mp4",
        basis=current_video_basis,
    )
    return pm, project_path


def test_restore_tts_raised_video_keeps_current_currency_and_original_paid_duration(tmp_path: Path) -> None:
    manager, project_path = _seed_tts_raised_video_project(tmp_path, raised_duration_seconds=8)
    versions = VersionManager(project_path)
    adapter = ProjectArtifactManifestAdapter(project_path)
    key = ArtifactKey.episode_video(1, "E1S1")
    entry = adapter.get_entry(key)
    current = project_path / "videos" / "scene_E1S1.mp4"
    video_bytes = current.read_bytes()
    current.write_bytes(b"replaced-video")
    adapter.delete_entry(key)

    restored = restore_typed_media_version(
        project_manager=manager,
        project_name=project_path.name,
        project_path=project_path,
        versions=versions,
        resource_type="videos",
        resource_id="E1S1",
        version=1,
        current_file=current,
        artifact_path="videos/scene_E1S1.mp4",
    )

    assert current.read_bytes() == video_bytes
    assert adapter.get_entry(key) == entry
    assert restored["restored_version"] == 1
    assert versions.get_versions("videos", "E1S1")["versions"][0]["execution_duration_seconds"] == 8
    episode = ProjectSummaryService(manager).get_project_summary(project_path.name).episodes[0]
    assert episode.videos.available == 1
    assert episode.videos.stale == 0


@pytest.mark.parametrize("invalid_duration", [True, "4", 0, 12, None])
def test_video_restore_rejects_currency_duration_outside_frozen_tiers_without_mutation(
    tmp_path: Path, invalid_duration: object
) -> None:
    manager, project_path = _seed_tts_raised_video_project(tmp_path, raised_duration_seconds=8)
    store = VersionManager(project_path).sqlite
    metadata = store.resources([("videos", "E1S1")])
    selected = metadata["videos"]["E1S1"]["versions"][0]
    facts = VideoArtifactCurrencyFacts.from_dict(selected["artifact_video_currency"])
    selected["artifact_video_currency"] = replace(facts, duration_tiers=(4, 8, 12)).to_dict()
    metadata["videos"]["E1S1"]["versions"][0][VIDEO_CURRENCY_DURATION_FIELD] = invalid_duration
    store.save(metadata)
    current = project_path / "videos" / "scene_E1S1.mp4"
    video_bytes = current.read_bytes()
    entries = ProjectArtifactManifestAdapter(project_path).snapshot_entries()

    with pytest.raises(ValueError, match="currency duration"):
        get_typed_media_restore_target(
            VersionManager(project_path),
            project_manager=manager,
            project_name=project_path.name,
            resource_type="videos",
            resource_id="E1S1",
            version=1,
        )

    assert current.read_bytes() == video_bytes
    assert ProjectArtifactManifestAdapter(project_path).snapshot_entries() == entries
