"""Reference-video provider submission checkpoint and immutable media staging."""

import errno
import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from lib.artifacts.artifact_manifest import (
    MANIFEST_FILENAME,
    ArtifactBasis,
    compose_video_artifact_basis,
)
from lib.artifacts.video_artifact_facts import VideoArtifactCurrencyFacts
from lib.infra.path_safety import PathTraversalError
from lib.script.reference_video.execution_checkpoint import (
    ProviderMediaInput,
    ReferenceExecutionIdentityError,
    ReferenceSubmissionCheckpoint,
    StoryboardSubmissionCheckpoint,
    VideoResumeState,
    checkpoint_version_metadata,
    classify_video_resume_state,
    cleanup_staged_provider_media,
    load_task_reference_checkpoint,
    stage_provider_media,
)
from lib.speech.speech_artifact_provenance import build_video_duration_basis


def _reference_visual_basis(unit_id: str) -> ArtifactBasis:
    return ArtifactBasis.build(
        "artifact-visual/video-reference",
        kind_version=1,
        inputs={
            "unit_id": unit_id,
            "visual_lines": ["Alice crosses the room."],
            "style": "cinematic",
            "canvas": {"aspect_ratio": "9:16"},
            "request_references": [],
        },
    )


def _storyboard_visual_basis(resource_id: str) -> ArtifactBasis:
    return ArtifactBasis.build(
        "artifact-visual/video-storyboard",
        kind_version=1,
        inputs={
            "resource_id": resource_id,
            "visual_prompt": {"action": "Alice crosses the room.", "camera_motion": "Static"},
            "canvas": {"aspect_ratio": "9:16"},
            "frames": [{"role": "storyboard", "sha256": "a" * 64}],
        },
    )


def _stage_inputs(project_path: Path) -> tuple[ProviderMediaInput, ...]:
    image = project_path / "characters" / "Alice.png"
    audio = project_path / "characters" / "refs_audio" / "Alice.wav"
    image.parent.mkdir(parents=True)
    audio.parent.mkdir(parents=True)
    image.write_bytes(b"immutable-image")
    audio.write_bytes(b"immutable-audio")
    return (
        ProviderMediaInput(
            path=image,
            role="reference_image",
            logical_type="character",
            logical_name="Alice",
            kind="sheet",
        ),
        ProviderMediaInput(
            path=audio,
            role="reference_audio",
            logical_type="speaker",
            logical_name="Alice",
            kind="voice_reference",
            target_index=0,
        ),
    )


_LEGACY_NARRATION = {
    "delivery": "use_tts",
    "tts_status": "current",
    "artifact_path": "audio/segment_E1U1.wav",
    "basis_digest": "b" * 64,
    "actual_duration_seconds": 6.25,
}


def _redigest(raw: dict[str, object], *, excluded: frozenset[str] = frozenset()) -> None:
    """按旧版写侧的口径重算 request_digest，模拟升级前落库的检查点。"""

    digest_payload = {key: value for key, value in raw.items() if key != "request_digest" and key not in excluded}
    raw["request_digest"] = hashlib.sha256(
        json.dumps(digest_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _checkpoint(project_path: Path) -> ReferenceSubmissionCheckpoint:
    staged = stage_provider_media(project_path, "task-1", _stage_inputs(project_path))
    visual = _reference_visual_basis("E1U1")
    speech = ArtifactBasis.build(
        "artifact-speech/video",
        kind_version=1,
        inputs={
            "mode": "character_speech",
            "utterances": [{"speaker": "Alice", "text": "Move."}],
            "voices": [{"speaker": "Alice", "voice_style": "", "reference_audio_digest": None}],
        },
    )
    duration = ArtifactBasis.build(
        "artifact-speech/video-duration",
        kind_version=1,
        inputs={"request_duration_seconds": 8},
    )
    return ReferenceSubmissionCheckpoint.create(
        task_id="task-1",
        project_name="demo",
        script_file="scripts/episode_1.json",
        unit_id="E1U1",
        generation_type="r2v",
        provider_id="custom-7",
        provider_model_id="cinema-v1",
        backend_model_id="cinema-v1-resolved",
        endpoint_guard="dashscope-async-video",
        prompt="actual execution prompt",
        duration_seconds=8,
        aspect_ratio="9:16",
        resolution="1080p",
        generate_audio=True,
        service_tier="default",
        seed=None,
        visual_basis_digest="a" * 64,
        artifact_currency=VideoArtifactCurrencyFacts(
            episode=1,
            request_duration_seconds=8,
            visual_basis=visual,
            speech_basis=speech,
            duration_basis=duration,
            video_basis=compose_video_artifact_basis(visual=visual, speech=speech, duration=duration),
            voice_style_speakers=("Alice",),
            duration_tiers=(4, 8, 12),
            reference_image_limit=3,
            parent_version=0,
        ),
        media=staged,
        reference_audio_targets=(0,),
    )


def test_stage_provider_media_copies_only_declared_inputs_with_digest_and_identity(tmp_path: Path) -> None:
    project_path = tmp_path / "demo"
    inputs = _stage_inputs(project_path)

    staged = stage_provider_media(project_path, "task-1", inputs)

    assert [item.role for item in staged] == ["reference_image", "reference_audio"]
    assert [item.logical_name for item in staged] == ["Alice", "Alice"]
    assert [item.target_index for item in staged] == [None, 0]
    assert [item.size_bytes for item in staged] == [15, 15]
    assert all(len(item.sha256) == 64 for item in staged)
    assert all(item.staged_locator.startswith(".arcreel/tasks/task-1/provider_media/") for item in staged)
    assert (project_path / staged[0].staged_locator).read_bytes() == b"immutable-image"
    assert (project_path / staged[1].staged_locator).read_bytes() == b"immutable-audio"


def test_stage_provider_media_is_idempotent_but_never_replaces_published_bytes(tmp_path: Path) -> None:
    project_path = tmp_path / "demo"
    inputs = _stage_inputs(project_path)
    first = stage_provider_media(project_path, "task-1", inputs)

    assert stage_provider_media(project_path, "task-1", inputs) == first

    inputs[0].path.write_bytes(b"edited-after-staging")
    with pytest.raises(ValueError, match="immutable provider media staging"):
        stage_provider_media(project_path, "task-1", inputs)
    assert (project_path / first[0].staged_locator).read_bytes() == b"immutable-image"


def test_stage_provider_media_accepts_equivalent_concurrent_posix_publisher(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lib.script.reference_video import execution_checkpoint

    project_path = tmp_path / "demo"
    inputs = _stage_inputs(project_path)
    real_rename = execution_checkpoint.os.rename

    def _publish_then_report_destination_exists(source: Path, destination: Path) -> None:
        real_rename(source, destination)
        raise OSError(errno.ENOTEMPTY, "concurrent directory publisher won")

    monkeypatch.setattr(execution_checkpoint.os, "rename", _publish_then_report_destination_exists)

    staged = stage_provider_media(project_path, "task-1", inputs)

    assert (project_path / staged[0].staged_locator).read_bytes() == b"immutable-image"


def test_stage_provider_media_rejects_escape_and_does_not_publish_partial_directory(tmp_path: Path) -> None:
    project_path = tmp_path / "demo"
    project_path.mkdir()
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"secret")
    valid = project_path / "characters" / "Alice.png"
    valid.parent.mkdir()
    valid.write_bytes(b"valid")

    with pytest.raises(PathTraversalError):
        stage_provider_media(
            project_path,
            "task-1",
            (
                ProviderMediaInput(valid, "reference_image", "character", "Alice", "sheet"),
                ProviderMediaInput(outside, "reference_image", "character", "Mallory", "sheet"),
            ),
        )

    assert not (project_path / ".arcreel" / "tasks" / "task-1" / "provider_media").exists()


@pytest.mark.parametrize("task_id", ["../escape", "/absolute", "bad/task"])
def test_stage_provider_media_rejects_unsafe_task_id(tmp_path: Path, task_id: str) -> None:
    project_path = tmp_path / "demo"
    with pytest.raises(ValueError, match="task_id"):
        stage_provider_media(project_path, task_id, ())


def test_cleanup_removes_only_task_provider_media(tmp_path: Path) -> None:
    project_path = tmp_path / "demo"
    stage_provider_media(project_path, "task-1", _stage_inputs(project_path))
    sibling = project_path / ".arcreel" / "tasks" / "task-1" / "paid-history.keep"
    sibling.write_bytes(b"keep")

    cleanup_staged_provider_media(project_path, "task-1")

    assert sibling.read_bytes() == b"keep"
    assert not (sibling.parent / "provider_media").exists()


def test_cleanup_unlinks_provider_media_symlink_without_deleting_its_target(tmp_path: Path) -> None:
    project_path = tmp_path / "demo"
    paid_history = project_path / "versions" / "videos" / "scene_E1S01"
    paid_history.mkdir(parents=True)
    paid_version = paid_history / "v1.mp4"
    paid_version.write_bytes(b"paid-history")
    task_dir = project_path / ".arcreel" / "tasks" / "task-1"
    task_dir.mkdir(parents=True)
    staging_link = task_dir / "provider_media"
    staging_link.symlink_to(paid_history, target_is_directory=True)

    cleanup_staged_provider_media(project_path, "task-1")

    assert paid_version.read_bytes() == b"paid-history"
    assert not staging_link.exists()


def test_cleanup_removes_provider_media_junction_without_using_file_unlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lib.script.reference_video import execution_checkpoint

    project_path = tmp_path / "demo"
    staging_dir = project_path / ".arcreel" / "tasks" / "task-1" / "provider_media"
    staging_dir.mkdir(parents=True)
    monkeypatch.setattr(
        execution_checkpoint.os.path,
        "isjunction",
        lambda path: Path(path) == staging_dir,
        raising=False,
    )

    cleanup_staged_provider_media(project_path, "task-1")

    assert not staging_dir.exists()


def test_cleanup_does_not_traverse_a_symlinked_task_ancestor(tmp_path: Path) -> None:
    project_path = tmp_path / "demo"
    paid_history = project_path / "versions" / "videos" / "scene_E1S01"
    provider_media = paid_history / "provider_media"
    provider_media.mkdir(parents=True)
    paid_version = provider_media / "v1.mp4"
    paid_version.write_bytes(b"paid-history")
    tasks_dir = project_path / ".arcreel" / "tasks"
    tasks_dir.mkdir(parents=True)
    task_link = tasks_dir / "task-1"
    task_link.symlink_to(paid_history, target_is_directory=True)

    cleanup_staged_provider_media(project_path, "task-1")

    assert task_link.is_symlink()
    assert paid_version.read_bytes() == b"paid-history"


def _strip_v7_media_fields(raw: dict[str, object]) -> None:
    media = raw["media"]
    assert isinstance(media, list)
    for item in media:
        assert isinstance(item, dict)
        item.pop("content_version_id", None)
        item.pop("storage", None)


def test_checkpoint_round_trip_is_versioned_strict_and_self_authenticating(tmp_path: Path) -> None:
    checkpoint = _checkpoint(tmp_path / "demo")
    artifact_visual_basis = checkpoint.artifact_visual_basis
    assert artifact_visual_basis is not None

    restored = ReferenceSubmissionCheckpoint.from_json(checkpoint.to_json())

    assert restored == checkpoint
    assert restored.prompt_sha256 == "0a90e70b38c8a4b4675f11f2fca1da4324d41f12b15c9b6151581d41753c34b7"
    assert len(restored.request_digest) == 64
    assert restored.media[0].source_locator == "characters/Alice.png"
    assert restored.schema_version == 7
    assert restored.provider_asset_references == ()
    assert restored.legacy_narration is None
    assert "narration" not in json.loads(checkpoint.to_json())
    assert "execution_narration" not in checkpoint_version_metadata(restored)
    assert restored.artifact_visual_basis == artifact_visual_basis
    assert restored.artifact_speech_basis is not None
    assert restored.artifact_duration_basis is not None
    assert restored.artifact_video_basis is not None
    assert restored.artifact_episode == 1
    assert restored.artifact_voice_style_speakers == ("Alice",)
    assert restored.artifact_duration_tiers == (4, 8, 12)
    assert restored.artifact_reference_image_limit == 3
    assert restored.artifact_currency is not None
    assert checkpoint_version_metadata(restored)["artifact_video_currency"] == restored.artifact_currency.to_dict()
    assert not (tmp_path / "demo" / MANIFEST_FILENAME).exists()

    raw = json.loads(checkpoint.to_json())
    raw["unexpected"] = True
    with pytest.raises(ValueError, match="unexpected checkpoint fields"):
        ReferenceSubmissionCheckpoint.from_json(json.dumps(raw))

    raw = json.loads(checkpoint.to_json())
    raw["service_tier"] = "priority"
    with pytest.raises(ValueError, match="request_digest"):
        ReferenceSubmissionCheckpoint.from_json(json.dumps(raw))

    raw = json.loads(checkpoint.to_json())
    raw["schema_version"] = True
    with pytest.raises(ValueError, match="version"):
        ReferenceSubmissionCheckpoint.from_json(json.dumps(raw))

    raw = json.loads(checkpoint.to_json())
    raw["script_file"] = "scripts//episode_1.json"
    with pytest.raises(ValueError, match="canonical"):
        ReferenceSubmissionCheckpoint.from_json(json.dumps(raw))

    raw = json.loads(checkpoint.to_json())
    raw["artifact_currency"]["visual_basis"]["inputs"]["unit_id"] = "tampered"
    with pytest.raises(ValueError, match="self-verifying"):
        ReferenceSubmissionCheckpoint.from_json(json.dumps(raw))


def test_checkpoint_from_before_task_linkage_drops_its_stale_call_id(tmp_path: Path) -> None:
    """升级前落库的在途检查点带 api_call_id：丢弃该键后照常接续，摘要不受影响。"""
    checkpoint = _checkpoint(tmp_path / "demo")
    raw = json.loads(checkpoint.to_json())
    raw["api_call_id"] = 42

    restored = ReferenceSubmissionCheckpoint.from_json(json.dumps(raw))

    assert restored == checkpoint
    assert "execution_api_call_id" not in checkpoint_version_metadata(restored)


def test_artifact_currency_facts_are_bound_to_execution_request_digest(tmp_path: Path) -> None:
    checkpoint = _checkpoint(tmp_path / "demo")
    changed_artifact_basis = _reference_visual_basis("E1U2")
    assert checkpoint.artifact_currency is not None
    changed_currency = replace(
        checkpoint.artifact_currency,
        visual_basis=changed_artifact_basis,
        video_basis=compose_video_artifact_basis(
            visual=changed_artifact_basis,
            speech=checkpoint.artifact_currency.speech_basis,
            duration=checkpoint.artifact_currency.duration_basis,
        ),
    )

    with pytest.raises(ValueError, match="request_digest"):
        replace(checkpoint, artifact_currency=changed_currency)


def test_reference_checkpoint_rejects_storyboard_artifact_visual_basis(tmp_path: Path) -> None:
    checkpoint = _checkpoint(tmp_path / "demo")
    storyboard_basis = _storyboard_visual_basis("E1S01")
    assert checkpoint.artifact_currency is not None
    changed = replace(
        checkpoint.artifact_currency,
        visual_basis=storyboard_basis,
        video_basis=compose_video_artifact_basis(
            visual=storyboard_basis,
            speech=checkpoint.artifact_currency.speech_basis,
            duration=checkpoint.artifact_currency.duration_basis,
        ),
        reference_image_limit=None,
    )

    with pytest.raises(ValueError, match="visual kind"):
        replace(checkpoint, artifact_currency=changed)


def test_checkpoint_rejects_duration_basis_that_does_not_describe_the_request_tier(tmp_path: Path) -> None:
    checkpoint = _checkpoint(tmp_path / "demo")
    assert checkpoint.artifact_currency is not None
    wrong_duration = build_video_duration_basis(4)
    wrong_video = compose_video_artifact_basis(
        visual=checkpoint.artifact_currency.visual_basis,
        speech=checkpoint.artifact_currency.speech_basis,
        duration=wrong_duration,
    )

    with pytest.raises(ValueError, match="paid request tier"):
        replace(
            checkpoint.artifact_currency,
            duration_basis=wrong_duration,
            video_basis=wrong_video,
        )


def test_legacy_checkpoint_remains_resumable_without_inventing_artifact_basis(tmp_path: Path) -> None:
    raw = json.loads(_checkpoint(tmp_path / "demo").to_json())
    raw["schema_version"] = 1
    raw.pop("artifact_currency")
    raw.pop("provider_asset_references")
    raw.pop("audio_track")
    _strip_v7_media_fields(raw)
    raw["narration"] = _LEGACY_NARRATION
    _redigest(raw)

    restored = ReferenceSubmissionCheckpoint.from_json(json.dumps(raw))

    assert restored.schema_version == 1
    assert restored.legacy_narration == _LEGACY_NARRATION
    assert restored.artifact_visual_basis is None
    assert "artifact_visual_basis" not in checkpoint_version_metadata(restored)


def test_visual_only_checkpoint_remains_resumable_but_cannot_claim_complete_video_basis(tmp_path: Path) -> None:
    raw = json.loads(_checkpoint(tmp_path / "demo").to_json())
    artifact_visual_basis = raw["artifact_currency"]["visual_basis"]
    raw["schema_version"] = 2
    raw.pop("artifact_currency")
    raw.pop("provider_asset_references")
    raw.pop("audio_track")
    _strip_v7_media_fields(raw)
    raw["artifact_visual_basis"] = {
        "kind": artifact_visual_basis["kind"],
        "kind_version": artifact_visual_basis["kind_version"],
        "digest": artifact_visual_basis["digest"],
    }
    raw["narration"] = _LEGACY_NARRATION
    _redigest(raw, excluded=frozenset({"artifact_visual_basis"}))

    restored = ReferenceSubmissionCheckpoint.from_json(json.dumps(raw))

    assert restored.schema_version == 2
    assert restored.artifact_visual_basis is not None
    assert restored.artifact_video_basis is None
    assert "artifact_video_basis" not in checkpoint_version_metadata(restored)


def test_narration_recording_checkpoint_stays_resumable_with_complete_currency(tmp_path: Path) -> None:
    """v3 检查点仍带旁白交付事实：原样保留以校验摘要，产物时效事实照常可用。"""

    checkpoint = _checkpoint(tmp_path / "demo")
    raw = json.loads(checkpoint.to_json())
    raw["schema_version"] = 3
    raw["narration"] = _LEGACY_NARRATION
    raw.pop("provider_asset_references")
    raw.pop("audio_track")
    _strip_v7_media_fields(raw)
    _redigest(raw)

    restored = ReferenceSubmissionCheckpoint.from_json(json.dumps(raw))

    assert restored.schema_version == 3
    assert restored.legacy_narration == _LEGACY_NARRATION
    assert restored.artifact_currency == checkpoint.artifact_currency
    assert json.loads(restored.to_json()) == raw
    assert "execution_narration" not in checkpoint_version_metadata(restored)

    raw["narration"] = {**_LEGACY_NARRATION, "actual_duration_seconds": 9.5}
    with pytest.raises(ValueError, match="request_digest"):
        ReferenceSubmissionCheckpoint.from_json(json.dumps(raw))

    raw.pop("narration")
    _redigest(raw)
    with pytest.raises(ValueError, match="missing checkpoint fields"):
        ReferenceSubmissionCheckpoint.from_json(json.dumps(raw))


def test_current_checkpoint_refuses_narration_facts(tmp_path: Path) -> None:
    checkpoint = _checkpoint(tmp_path / "demo")
    raw = json.loads(checkpoint.to_json())
    raw["narration"] = _LEGACY_NARRATION
    _redigest(raw)

    with pytest.raises(ValueError, match="unexpected checkpoint fields"):
        ReferenceSubmissionCheckpoint.from_json(json.dumps(raw))
    with pytest.raises(ValueError, match="does not record narration delivery"):
        replace(checkpoint, legacy_narration=_LEGACY_NARRATION)


def test_checkpoint_rejects_incoherent_media_facts(tmp_path: Path) -> None:
    checkpoint = _checkpoint(tmp_path / "demo")

    with pytest.raises(ValueError, match="target_index"):
        replace(
            checkpoint,
            media=(checkpoint.media[0], replace(checkpoint.media[1], target_index=99)),
            reference_audio_targets=(99,),
        )


def test_checkpoint_rejects_noncanonical_staged_locator_and_wrong_identity(tmp_path: Path) -> None:
    checkpoint = _checkpoint(tmp_path / "demo")
    artifact_visual_basis = checkpoint.artifact_visual_basis
    assert artifact_visual_basis is not None
    assert checkpoint.artifact_currency is not None
    with pytest.raises(ValueError, match="staged_locator"):
        replace(checkpoint.media[0], staged_locator="../outside.png")

    wrong_task = replace(
        checkpoint.media[0],
        staged_locator=".arcreel/tasks/task-2/provider_media/000-reference_image.png",
    )
    with pytest.raises(ValueError, match="staged_locator"):
        ReferenceSubmissionCheckpoint.create(
            task_id=checkpoint.task_id,
            project_name=checkpoint.project_name,
            script_file=checkpoint.script_file,
            unit_id=checkpoint.unit_id,
            generation_type=checkpoint.generation_type,
            provider_id=checkpoint.provider_id,
            provider_model_id=checkpoint.provider_model_id,
            backend_model_id=checkpoint.backend_model_id,
            endpoint_guard=checkpoint.endpoint_guard,
            prompt=checkpoint.prompt,
            duration_seconds=checkpoint.duration_seconds,
            aspect_ratio=checkpoint.aspect_ratio,
            resolution=checkpoint.resolution,
            generate_audio=checkpoint.generate_audio,
            service_tier=checkpoint.service_tier,
            seed=checkpoint.seed,
            visual_basis_digest=checkpoint.visual_basis_digest,
            artifact_currency=checkpoint.artifact_currency,
            media=(wrong_task, *checkpoint.media[1:]),
            reference_audio_targets=checkpoint.reference_audio_targets,
        )

    with pytest.raises(ReferenceExecutionIdentityError, match="script_file"):
        load_task_reference_checkpoint(
            {
                "task_id": checkpoint.task_id,
                "project_name": checkpoint.project_name,
                "resource_id": checkpoint.unit_id,
                "script_file": "scripts/other.json",
                "execution_checkpoint_json": checkpoint.to_dict(),
            }
        )


def test_storyboard_checkpoint_round_trip_and_four_resume_states(tmp_path: Path) -> None:
    project_path = tmp_path / "demo"
    frame = project_path / "storyboards" / "scene_E1S01.png"
    frame.parent.mkdir(parents=True)
    frame.write_bytes(b"immutable-storyboard")
    staged = stage_provider_media(
        project_path,
        "task-storyboard",
        (
            ProviderMediaInput(
                path=frame,
                role="start_image",
                logical_type="storyboard",
                logical_name="E1S01",
                kind="first_frame",
            ),
        ),
    )
    storyboard_visual = _storyboard_visual_basis("E1S01")
    storyboard_speech = ArtifactBasis.build("artifact-speech/video", kind_version=1, inputs={"mode": "silent"})
    storyboard_duration = build_video_duration_basis(8)
    checkpoint = StoryboardSubmissionCheckpoint.create(
        task_id="task-storyboard",
        project_name="demo",
        script_file="episode_1.json",
        unit_id="E1S01",
        generation_type="i2v",
        provider_id="openai",
        provider_model_id="sora-2",
        backend_model_id="sora-2",
        endpoint_guard=None,
        prompt="current script prompt",
        duration_seconds=8,
        aspect_ratio="9:16",
        resolution="720p",
        generate_audio=True,
        service_tier="default",
        seed=123,
        visual_basis_digest="c" * 64,
        artifact_currency=VideoArtifactCurrencyFacts(
            episode=1,
            request_duration_seconds=8,
            visual_basis=storyboard_visual,
            speech_basis=storyboard_speech,
            duration_basis=storyboard_duration,
            video_basis=compose_video_artifact_basis(
                visual=storyboard_visual,
                speech=storyboard_speech,
                duration=storyboard_duration,
            ),
            voice_style_speakers=(),
            duration_tiers=(4, 8, 12),
            reference_image_limit=None,
            parent_version=0,
        ),
        media=staged,
        reference_audio_targets=None,
    )
    reference_basis = _reference_visual_basis("E1U01")
    assert checkpoint.artifact_currency is not None
    reference_currency = replace(
        checkpoint.artifact_currency,
        visual_basis=reference_basis,
        video_basis=compose_video_artifact_basis(
            visual=reference_basis,
            speech=checkpoint.artifact_currency.speech_basis,
            duration=checkpoint.artifact_currency.duration_basis,
        ),
        reference_image_limit=1,
    )
    with pytest.raises(ValueError, match="visual kind"):
        replace(checkpoint, artifact_currency=reference_currency)

    restored = StoryboardSubmissionCheckpoint.from_json(checkpoint.to_json())
    assert restored == checkpoint
    assert restored.media[0].role == "start_image"

    base = {
        "task_id": checkpoint.task_id,
        "task_type": "video",
        "project_name": checkpoint.project_name,
        "resource_id": checkpoint.unit_id,
        "script_file": checkpoint.script_file,
    }
    assert classify_video_resume_state({**base, "provider_job_id": None})[0] is VideoResumeState.NO_CHECKPOINT_NO_JOB
    assert (
        classify_video_resume_state(
            {**base, "provider_job_id": None, "execution_checkpoint_json": checkpoint.to_dict()}
        )[0]
        is VideoResumeState.CHECKPOINT_WITHOUT_JOB
    )
    state, parsed = classify_video_resume_state(
        {**base, "provider_job_id": "job-7", "execution_checkpoint_json": checkpoint.to_dict()}
    )
    assert state is VideoResumeState.READY
    assert parsed == checkpoint
    # A double-encoded JSON string (decoded once by SQLAlchemy sa.JSON() into str) must NEVER become READY.
    double_encoded_state, double_encoded_parsed = classify_video_resume_state(
        {**base, "provider_job_id": "job-7", "execution_checkpoint_json": checkpoint.to_json()}
    )
    assert double_encoded_state is VideoResumeState.IDENTITY_UNRECOVERABLE
    assert double_encoded_parsed is None
    assert (
        classify_video_resume_state({**base, "provider_job_id": "job-7"})[0] is VideoResumeState.IDENTITY_UNRECOVERABLE
    )


def test_v4_checkpoint_without_provider_asset_references_stays_resumable(tmp_path: Path) -> None:
    """升级前落库的 v4 检查点没有素材引用一项：照常接续，读出来是空的引用表。"""
    raw = json.loads(_checkpoint(tmp_path / "demo").to_json())
    raw["schema_version"] = 4
    raw.pop("provider_asset_references")
    raw.pop("audio_track")
    _strip_v7_media_fields(raw)
    _redigest(raw)

    restored = ReferenceSubmissionCheckpoint.from_json(json.dumps(raw))

    assert restored.schema_version == 4
    assert restored.provider_asset_references == ()
    assert json.loads(restored.to_json()) == raw


def test_provider_asset_references_are_bound_to_staged_reference_images(tmp_path: Path) -> None:
    """素材引用进请求摘要与版本元数据，只能指向暂存的参考图；改写引用会让摘要对不上。"""
    from lib.script.reference_video.execution_checkpoint import ProviderAssetReference

    base = _checkpoint(tmp_path / "demo")
    ref = ProviderAssetReference(media_index=0, content_version_id="cv-alice-1", asset_uri="asset://asset-alice-1")
    checkpoint = ReferenceSubmissionCheckpoint.create(
        **{
            **{name: getattr(base, name) for name in _CREATE_FIELDS},
            "generation_type": base.generation_type,
            "artifact_currency": base.artifact_currency,
            "provider_asset_references": (ref,),
        }
    )

    restored = ReferenceSubmissionCheckpoint.from_json(checkpoint.to_json())
    assert restored.provider_asset_references == (ref,)
    assert restored.request_digest != base.request_digest
    assert checkpoint_version_metadata(restored)["execution_provider_asset_references"] == [ref.to_dict()]
    assert "execution_provider_asset_references" not in checkpoint_version_metadata(base)

    raw = json.loads(checkpoint.to_json())
    raw["provider_asset_references"][0]["asset_uri"] = "asset://asset-someone-else"
    with pytest.raises(ValueError, match="request_digest"):
        ReferenceSubmissionCheckpoint.from_json(json.dumps(raw))

    with pytest.raises(ValueError, match="staged reference image"):
        replace(checkpoint, provider_asset_references=(replace(ref, media_index=1),))
    with pytest.raises(ValueError, match="asset://"):
        ProviderAssetReference(media_index=0, content_version_id="cv", asset_uri="https://cdn.example/a.png")


_CREATE_FIELDS = (
    "task_id",
    "project_name",
    "script_file",
    "unit_id",
    "provider_id",
    "provider_model_id",
    "backend_model_id",
    "endpoint_guard",
    "prompt",
    "duration_seconds",
    "aspect_ratio",
    "resolution",
    "generate_audio",
    "service_tier",
    "seed",
    "visual_basis_digest",
    "media",
    "reference_audio_targets",
)


@pytest.mark.parametrize("audio_track", ["always_off", "always_on", "controllable"])
def test_checkpoint_freezes_audio_track_and_authenticates_it(tmp_path, audio_track):
    from dataclasses import replace

    from arcreel_market_core.video_backend_contract import VideoAudioMode

    original = _checkpoint(tmp_path / "demo")
    raw = original.to_dict()
    raw["audio_track"] = audio_track
    _redigest(raw)
    restored = ReferenceSubmissionCheckpoint.from_json(json.dumps(raw))
    assert restored.audio_track is VideoAudioMode(audio_track)
    with pytest.raises(ValueError, match="request_digest"):
        replace(
            restored,
            audio_track=VideoAudioMode.CONTROLLABLE if audio_track != "controllable" else VideoAudioMode.ALWAYS_OFF,
        )


def test_v5_checkpoint_retains_original_digest_without_audio_track(tmp_path):
    raw = json.loads(_checkpoint(tmp_path / "demo").to_json())
    raw["schema_version"] = 5
    raw.pop("audio_track")
    _strip_v7_media_fields(raw)
    _redigest(raw)
    restored = ReferenceSubmissionCheckpoint.from_json(json.dumps(raw))
    assert restored.audio_track is None
    assert json.loads(restored.to_json()) == raw


def test_v6_checkpoint_without_remote_media_identity_stays_resumable(tmp_path: Path) -> None:
    """升级前落库的 v6 检查点（10 字段媒体项）照常反序列化并按原摘要校验通过。"""
    raw = json.loads(_checkpoint(tmp_path / "demo").to_json())
    raw["schema_version"] = 6
    _strip_v7_media_fields(raw)
    _redigest(raw)

    restored = ReferenceSubmissionCheckpoint.from_json(json.dumps(raw))
    assert restored.schema_version == 6
    assert restored.media[0].content_version_id is None
    assert restored.media[0].storage is None
    assert json.loads(restored.to_json()) == raw


def test_v7_checkpoint_round_trips_remote_media_descriptor_and_authenticates_locator(tmp_path: Path) -> None:
    """v7 检查点可记录远端正式对象描述符（无 staged_locator），且对象定位参与请求摘要校验。"""
    from lib.material.storage import ObjectLocator
    from lib.script.reference_video.execution_checkpoint import StagedProviderMedia

    base = _checkpoint(tmp_path / "demo")
    locator = ObjectLocator(
        connection_id=1,
        bucket="media-bucket",
        key=f"formal/sha256/{base.media[0].sha256}.png",
    )
    remote_image = StagedProviderMedia(
        index=0,
        role="reference_image",
        logical_type="character",
        logical_name="Alice",
        kind="sheet",
        source_locator="characters/Alice.png",
        staged_locator=None,
        sha256=base.media[0].sha256,
        size_bytes=base.media[0].size_bytes,
        content_version_id="cv-alice-remote-1",
        storage=locator,
    )
    checkpoint = ReferenceSubmissionCheckpoint.create(
        **{
            **{name: getattr(base, name) for name in _CREATE_FIELDS if name != "media"},
            "generation_type": base.generation_type,
            "artifact_currency": base.artifact_currency,
            "media": (remote_image, base.media[1]),
        }
    )

    restored = ReferenceSubmissionCheckpoint.from_json(checkpoint.to_json())
    assert restored == checkpoint
    assert restored.media[0].staged_locator is None
    assert restored.media[0].content_version_id == "cv-alice-remote-1"
    assert restored.media[0].storage == locator

    tampered = json.loads(checkpoint.to_json())
    tampered["media"][0]["storage"]["key"] = (
        "formal/sha256/0000000000000000000000000000000000000000000000000000000000000000.png"
    )
    with pytest.raises(ValueError, match="request_digest"):
        ReferenceSubmissionCheckpoint.from_json(json.dumps(tampered))

    extra_field = json.loads(checkpoint.to_json())
    extra_field["media"][0]["storage"]["path"] = "unexpected"
    with pytest.raises(ValueError, match="storage locator"):
        ReferenceSubmissionCheckpoint.from_json(json.dumps(extra_field))
