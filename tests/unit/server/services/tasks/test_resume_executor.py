"""Focused unit tests for resume_executor contracts not covered by full-chain integration tests."""

import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from arcreel_market_core.video_backend_contract import ResumeEndpointChangedError, ResumeExpiredError
from lib.artifacts.artifact_manifest import ArtifactBasis, compose_video_artifact_basis
from lib.artifacts.version_manager import PaidVersionCommit
from lib.artifacts.video_artifact_facts import VideoArtifactCurrencyFacts
from lib.config.resolver import ProviderModel
from lib.infra.content_digest import canonical_json_digest
from lib.script.reference_video.execution_checkpoint import (
    ReferenceExecutionIdentityError,
    ReferenceSubmissionCheckpoint,
    StagedProviderMedia,
    StoryboardSubmissionCheckpoint,
)
from server.services.tasks import resume_executor
from server.services.tasks.generation_context import GenerationContext, SubmittedVideoLaneRequest, VideoLaneResult
from server.services.tasks.resume_executor import execute_resume_video_task
from tests.fakes import use_project_manager, use_video_thumbnail_extractor, write_backend_output


class _StubPM:
    def __init__(self, project_path: Path) -> None:
        self.project_path = project_path
        self.project: dict[str, Any] = {"content_mode": "narration", "default_duration": 8, "aspect_ratio": "9:16"}
        self.scene_assets: list[dict[str, Any]] = []

    def load_project(self, _project_name: str) -> dict[str, Any]:
        return self.project

    def get_project_path(self, _project_name: str) -> Path:
        return self.project_path

    def load_script(self, _project_name: str, script_file: str) -> dict[str, Any]:
        raise FileNotFoundError(script_file)

    def update_scene_asset(self, **kwargs: Any) -> None:
        self.scene_assets.append(kwargs)


class _StubGenerator:
    def __init__(self, *, raises: Exception | None = None, warning: dict[str, Any] | None = None) -> None:
        self.resume_calls: list[dict[str, Any]] = []
        self.raises = raises
        self.warning = warning
        self.versions = self

    async def resume_video_async(self, **kwargs: Any) -> tuple[Path, int, Any, str | None]:
        self.resume_calls.append(kwargs)
        if self.warning is not None:
            kwargs["warnings"].append(self.warning)
        if self.raises is not None:
            raise self.raises
        output_path = kwargs.get("output_path") or Path(tempfile.gettempdir()) / "video.mp4"
        await write_backend_output(output_path, b"paid-resume-video")
        if (prepare := kwargs.get("before_formal_commit")) is not None:
            metadata = {k: v for k, v in kwargs.items() if k.startswith(("execution_", "artifact_"))}
            await prepare(output_path, int(kwargs.get("duration_seconds") or 8), metadata)
        if (commit := kwargs.get("commit_formal_output")) is not None:
            commit.outcome = PaidVersionCommit(version=3, selected=True)
        return output_path, 3, None, "video-uri-xyz"

    def get_versions(self, _resource_type: str, _resource_id: str) -> dict[str, Any]:
        return {"versions": [{"created_at": "2026-05-26T00:00:00Z"}]}


def _storyboard_checkpoint(*, provider_id: str = "openai", endpoint_guard: str | None = None) -> dict[str, Any]:
    media = StagedProviderMedia(
        index=0,
        role="start_image",
        logical_type="storyboard",
        logical_name="E1S01",
        kind="first_frame",
        source_locator="storyboards/scene_E1S01.png",
        staged_locator=".arcreel/tasks/T-1/provider_media/000-start_image.png",
        sha256="a" * 64,
        size_bytes=1,
    )
    visual = ArtifactBasis.build(
        "artifact-visual/video-storyboard",
        kind_version=1,
        inputs={
            "resource_id": "E1S01",
            "visual_prompt": {"action": "Run.", "camera_motion": "Static"},
            "canvas": {"aspect_ratio": "9:16"},
            "frames": [{"role": "storyboard", "sha256": "a" * 64}],
        },
    )
    speech = ArtifactBasis.build("artifact-speech/video", kind_version=1, inputs={"mode": "silent"})
    duration = ArtifactBasis.build(
        "artifact-speech/video-duration", kind_version=1, inputs={"request_duration_seconds": 8}
    )
    return StoryboardSubmissionCheckpoint.create(
        task_id="T-1",
        project_name="demo",
        script_file="episode_1.json",
        unit_id="E1S01",
        generation_type="i2v",
        provider_id=provider_id,
        provider_model_id="sora-2",
        backend_model_id="sora-2",
        endpoint_guard=endpoint_guard,
        prompt="p",
        duration_seconds=8,
        aspect_ratio="9:16",
        resolution="720p",
        generate_audio=True,
        service_tier="default",
        seed=None,
        visual_basis_digest="b" * 64,
        artifact_currency=VideoArtifactCurrencyFacts(
            episode=1,
            request_duration_seconds=8,
            visual_basis=visual,
            speech_basis=speech,
            duration_basis=duration,
            video_basis=compose_video_artifact_basis(visual=visual, speech=speech, duration=duration),
            voice_style_speakers=(),
            duration_tiers=(8,),
            reference_image_limit=None,
            parent_version=0,
        ),
        media=(media,),
        reference_audio_targets=None,
    ).to_dict()


def _reference_checkpoint(project_path: Path, *, endpoint_guard: str | None = None, v3_narration: bool = False) -> dict:
    staging = project_path / ".arcreel" / "tasks" / "T-ref" / "provider_media"
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "crash-leftover").write_bytes(b"staged")
    visual = ArtifactBasis.build(
        "artifact-visual/video-reference",
        kind_version=1,
        inputs={
            "unit_id": "E1U1",
            "visual_lines": ["Run."],
            "style": "cinematic",
            "canvas": {"aspect_ratio": "16:9"},
            "request_references": [],
        },
    )
    speech = ArtifactBasis.build("artifact-speech/video", kind_version=1, inputs={"mode": "silent"})
    duration = ArtifactBasis.build(
        "artifact-speech/video-duration", kind_version=1, inputs={"request_duration_seconds": 12}
    )
    raw = ReferenceSubmissionCheckpoint.create(
        task_id="T-ref",
        project_name="demo",
        script_file="scripts/frozen.json",
        unit_id="E1U1",
        generation_type="r2v",
        provider_id="custom-7",
        provider_model_id="cinema-v1",
        backend_model_id="cinema-v1-resolved",
        endpoint_guard=endpoint_guard,
        prompt="frozen actual prompt",
        duration_seconds=12,
        aspect_ratio="16:9",
        resolution="1080p",
        generate_audio=False,
        service_tier="pro",
        seed=123,
        visual_basis_digest="sha256-v1:" + "a" * 64,
        artifact_currency=VideoArtifactCurrencyFacts(
            episode=1,
            request_duration_seconds=12,
            visual_basis=visual,
            speech_basis=speech,
            duration_basis=duration,
            video_basis=compose_video_artifact_basis(visual=visual, speech=speech, duration=duration),
            voice_style_speakers=(),
            duration_tiers=(12,),
            reference_image_limit=3,
            parent_version=0,
        ),
        media=(),
        reference_audio_targets=None,
    ).to_dict()
    if v3_narration:
        raw.pop("request_digest")
        raw.pop("provider_asset_references")
        raw.pop("audio_track")
        raw["schema_version"] = 3
        raw["narration"] = {"delivery": "use_tts", "tts_status": "current", "artifact_path": "audio/segment_E1U1.wav"}
        raw["request_digest"] = canonical_json_digest(raw)
    return raw


def _wire_deps(
    monkeypatch,
    tmp_path: Path,
    gen: _StubGenerator,
    *,
    endpoint: str | None = None,
    provider_id: str = "openai",
    provider_model_id: str = "sora-2",
    backend_model_id: str = "sora-2",
) -> tuple[_StubPM, dict[str, Any]]:
    project_path = tmp_path / "projects" / "demo"
    (project_path / "videos").mkdir(parents=True, exist_ok=True)
    pm = _StubPM(project_path)
    captured_resolve: dict[str, Any] = {}

    async def _resolve(_project_name: str, payload: Any, **kwargs: Any):
        captured_resolve.update(payload=payload, kwargs=kwargs)
        return GenerationContext(
            generator=gen,
            video_lane=VideoLaneResult(
                provider_model=ProviderModel(provider_id, provider_model_id),
                backend_name="openai",
                backend_model=backend_model_id,
                resolution="720p",
                endpoint=endpoint,
            ),
        )

    monkeypatch.setattr(resume_executor, "get_project_manager", lambda: pm)
    monkeypatch.setattr(resume_executor, "resolve_generation_context", _resolve)
    monkeypatch.setattr(resume_executor, "emit_generation_success_batch", lambda **_k: None)
    use_project_manager(monkeypatch, pm)

    async def _no_thumb(*_a, **_k):
        return False

    use_video_thumbnail_extractor(monkeypatch, _no_thumb)
    return pm, captured_resolve


async def test_storyboard_resume_uses_checkpoint_declares_video_lane_only_and_carries_warnings(monkeypatch, tmp_path):
    warning = {"key": "comfyui_multiple_outputs", "params": {"count": 2, "filename": "final.mp4"}}
    gen = _StubGenerator(warning=warning)
    pm, captured = _wire_deps(monkeypatch, tmp_path, gen)
    task = {
        "task_id": "T-1",
        "task_type": "video",
        "media_type": "video",
        "project_name": "demo",
        "resource_id": "E1S01",
        "provider_id": "openai",
        "provider_job_id": "openai-job-1",
        "script_file": "episode_1.json",
        "payload": {"script_file": "episode_1.json", "prompt": "stale", "duration_seconds": "12.0"},
        "execution_checkpoint_json": _storyboard_checkpoint(),
    }

    result = await execute_resume_video_task(task, job_id="openai-job-1")

    assert result["warnings"] == [warning]
    assert result["file_path"] == "videos/scene_E1S01.mp4"
    assert isinstance(captured["kwargs"].get("video"), SubmittedVideoLaneRequest)
    assert captured["kwargs"].get("image") is None
    assert captured["kwargs"].get("audio") is None
    assert gen.resume_calls[0]["prompt"] == "p"
    assert gen.resume_calls[0]["duration_seconds"] == 8
    assert {"video_clip", "video_uri"} <= {a["asset_type"] for a in pm.scene_assets}


async def test_resume_rejects_non_video_and_propagates_expired_and_releases_guard(monkeypatch, tmp_path):
    # Non-video raises NotImplementedError
    gen = _StubGenerator()
    _wire_deps(monkeypatch, tmp_path, gen)
    with pytest.raises(NotImplementedError):
        await execute_resume_video_task(
            {"task_id": "T-img", "task_type": "storyboard", "project_name": "demo", "resource_id": "E1S01"}, job_id="x"
        )

    # ResumeExpiredError propagates
    expired_gen = _StubGenerator(raises=ResumeExpiredError(job_id="j1", provider="openai"))
    _wire_deps(monkeypatch, tmp_path, expired_gen)
    task = {
        "task_id": "T-1",
        "task_type": "video",
        "project_name": "demo",
        "resource_id": "E1S01",
        "provider_id": "openai",
        "script_file": "episode_1.json",
        "payload": {"script_file": "episode_1.json"},
        "execution_checkpoint_json": _storyboard_checkpoint(),
    }
    with pytest.raises(ResumeExpiredError):
        await execute_resume_video_task(task, job_id="j1")

    # Guard released when generator fails after prepare_selection
    class _FailAfterPrepare(_StubGenerator):
        async def resume_video_async(self, **kwargs: Any):
            await kwargs["before_formal_commit"](
                Path(tempfile.gettempdir()) / "video.mp4", 8, {"execution_script_file": kwargs["execution_script_file"]}
            )
            raise RuntimeError("post-prepare boom")

    class _GuardedCommitter:
        active = False

        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def prepare_selection(self, *_a: Any, **_k: Any) -> None:
            _GuardedCommitter.active = True

        async def release_admission_guard(self) -> None:
            _GuardedCommitter.active = False

    _wire_deps(monkeypatch, tmp_path, _FailAfterPrepare())
    monkeypatch.setattr(resume_executor, "VideoArtifactCommitter", _GuardedCommitter)
    with pytest.raises(RuntimeError, match="post-prepare boom"):
        await execute_resume_video_task(task, job_id="j1")
    assert _GuardedCommitter.active is False


@pytest.mark.parametrize(
    ("raw_base_url", "expected"),
    [
        ("HTTPS://maas-a.example.com/ws-1/api/v1", "HTTPS://maas-a.example.com/ws-1/api/v1"),
        ("dashscope-async-video", None),
        (None, None),
    ],
)
async def test_resume_submitted_base_url_validation_and_uppercase_scheme(monkeypatch, tmp_path, raw_base_url, expected):
    gen = _StubGenerator()
    _wire_deps(monkeypatch, tmp_path, gen)
    task = {
        "task_id": "T-1",
        "task_type": "video",
        "project_name": "demo",
        "resource_id": "E1S01",
        "provider_id": "dashscope",
        "script_file": "episode_1.json",
        "submitted_base_url": raw_base_url,
        "payload": {"script_file": "episode_1.json"},
        "execution_checkpoint_json": _storyboard_checkpoint(),
    }
    await execute_resume_video_task(task, job_id="job-1")
    assert gen.resume_calls[0]["submitted_base_url"] == expected


@pytest.mark.parametrize("v3_narration", [False, True])
async def test_reference_resume_reads_checkpoint_declares_no_audio_lane_and_cleans_staging(
    monkeypatch, tmp_path, v3_narration
):
    gen = _StubGenerator()
    pm, captured = _wire_deps(
        monkeypatch,
        tmp_path,
        gen,
        endpoint="dashscope-async-video",
        provider_id="custom-7",
        provider_model_id="cinema-v1",
        backend_model_id="cinema-v1-resolved",
    )
    finalize = AsyncMock(return_value={"resource_type": "reference_videos", "resource_id": "E1U1"})
    monkeypatch.setattr(resume_executor, "finalize_reference_video_unit", finalize)
    task = {
        "task_id": "T-ref",
        "task_type": "reference_video",
        "project_name": "demo",
        "resource_id": "E1U1",
        "script_file": "scripts/frozen.json",
        "submitted_base_url": "https://submitted.example/v1",
        "execution_checkpoint_json": _reference_checkpoint(
            pm.project_path, endpoint_guard="dashscope-async-video", v3_narration=v3_narration
        ),
        "payload": {"script_file": "scripts/wrong.json", "prompt": "wrong", "duration_seconds": 3},
    }

    result = await execute_resume_video_task(task, job_id="job-1")

    assert result["resource_type"] == "reference_videos"
    assert captured["payload"] is None
    assert captured["kwargs"].get("audio") is None
    assert gen.resume_calls[0]["prompt"] == "frozen actual prompt"
    assert gen.resume_calls[0]["duration_seconds"] == 12
    assert gen.resume_calls[0]["submitted_base_url"] == "https://submitted.example/v1"
    assert not (pm.project_path / ".arcreel" / "tasks" / "T-ref" / "provider_media").exists()


@pytest.mark.parametrize(
    ("checkpoint_endpoint", "current_endpoint"),
    [(None, "openai-video"), ("openai-video", None), ("openai-video", "minimax-video")],
)
async def test_reference_resume_endpoint_guard_and_model_drift_fail_and_clean_staging(
    monkeypatch, tmp_path, checkpoint_endpoint, current_endpoint
):
    gen = _StubGenerator()
    pm, _ = _wire_deps(
        monkeypatch,
        tmp_path,
        gen,
        endpoint=current_endpoint,
        provider_id="custom-7",
        provider_model_id="cinema-v1",
        backend_model_id="cinema-v1-resolved",
    )
    task = {
        "task_id": "T-ref",
        "task_type": "reference_video",
        "project_name": "demo",
        "resource_id": "E1U1",
        "script_file": "scripts/frozen.json",
        "execution_checkpoint_json": _reference_checkpoint(pm.project_path, endpoint_guard=checkpoint_endpoint),
        "payload": {},
    }
    with pytest.raises(ResumeEndpointChangedError):
        await execute_resume_video_task(task, job_id="job-1")
    assert gen.resume_calls == []
    assert not (pm.project_path / ".arcreel" / "tasks" / "T-ref" / "provider_media").exists()

    # Backend model drift also fails before polling and cleans staging
    gen2 = _StubGenerator()
    pm2, _ = _wire_deps(
        monkeypatch,
        tmp_path / "drift",
        gen2,
        provider_id="custom-7",
        provider_model_id="cinema-v1",
        backend_model_id="fallback-model",
    )
    drift_task = {
        **task,
        "execution_checkpoint_json": _reference_checkpoint(pm2.project_path),
    }
    with pytest.raises(ReferenceExecutionIdentityError):
        await execute_resume_video_task(drift_task, job_id="job-1")
    assert gen2.resume_calls == []
    assert not (pm2.project_path / ".arcreel" / "tasks" / "T-ref" / "provider_media").exists()
