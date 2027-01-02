"""Tests for GenerationRequest draft/video_upgrades validation and mixed batch preflight."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from arcreel_market_core.video_backend_contract import ProviderDraftOutput
from lib.artifacts.version_manager import VersionManager
from lib.artifacts.video_draft import (
    VIDEO_STAGE_METADATA_KEY,
    DraftUpgradeBinding,
    build_draft_stage_metadata,
    build_upgraded_stage_metadata,
    credential_fingerprint,
    format_iso_utc,
)
from lib.project.project_manager import ProjectManager
from server.services.admission.cost_estimation import VideoRequestQuote
from server.services.currency.shot_currency import episode_shot_status
from server.services.media import video_upgrades
from server.services.media.generation import GenerationRequest, estimate_generation, submit_generation
from server.services.runtime import CallerContext, ProjectScope, ToolRequest


def _make_project(tmp_path: Path) -> ProjectManager:
    pm = ProjectManager(data_root=tmp_path)
    project_path = tmp_path / "projects" / "demo"
    (project_path / "scripts").mkdir(parents=True)
    (project_path / "videos").mkdir(parents=True)
    (project_path / "project.json").write_text(
        '{"name":"demo","generation_mode":"storyboard_to_video","episodes":[{"episode":1,"script_file":"scripts/ep1.json"}]}',
        encoding="utf-8",
    )
    (project_path / "scripts" / "ep1.json").write_text(
        '{"scenes":[{"scene_id":"E1S01","generated_assets":{"video_clip":"videos/E1S01.mp4"}},'
        '{"scene_id":"E1S02","generated_assets":{"video_clip":"videos/E1S02.mp4"}},'
        '{"scene_id":"E1S03","generated_assets":{"video_clip":"videos/E1S03.mp4"}},'
        '{"scene_id":"E1S04","generated_assets":{}}]}',
        encoding="utf-8",
    )
    vm = VersionManager(project_path)
    now = datetime.now(UTC)

    def add_draft(scene: int, draft_id: str, expires_at: datetime) -> Path:
        unit_id = f"E1S{scene:02d}"
        video = project_path / "videos" / f"{unit_id}.mp4"
        video.write_bytes(f"draft-{scene}".encode())
        stage = build_draft_stage_metadata(
            draft_output=ProviderDraftOutput(
                provider_draft_id=draft_id,
                draft_resolution="480p",
                expires_at=format_iso_utc(expires_at),
                expires_at_source="provider",
            ),
            provider_id="kling",
            endpoint_key="kling-video-model-path",
            provider_model_id="kling-4.5-preview",
            backend_model_id="kling-4.5-preview",
            submitted_base_url="https://api-beijing.klingai.com",
            cred_fingerprint=credential_fingerprint("sk-1"),
            duration_seconds=5,
            aspect_ratio="9:16",
            generate_audio=True,
        )
        vm.add_version(
            "videos", unit_id, f"p{scene}", video, **{VIDEO_STAGE_METADATA_KEY: stage.model_dump(mode="json")}
        )
        return video

    add_draft(1, "d-valid", now + timedelta(days=10))
    add_draft(2, "d-expired", now - timedelta(hours=1))
    v_file_3 = add_draft(3, "d-valid", now + timedelta(days=10))
    v_file_3.write_bytes(b"final-3")
    hd_stage = build_upgraded_stage_metadata(
        source_version=1,
        source_content_version_id=vm.get_versions("videos", "E1S03")["versions"][0].get("content_version_id"),
        provider_draft_id="d-valid",
        target_resolution="1080p",
    )
    vm.add_version("videos", "E1S03", "p3", v_file_3, **{VIDEO_STAGE_METADATA_KEY: hd_stage.model_dump(mode="json")})

    return pm


def test_episode_shot_status_exposes_draft_role_and_status(tmp_path: Path) -> None:
    pm = _make_project(tmp_path)
    status = episode_shot_status(pm, "demo", 1)
    assert status is not None
    shots = status["shots"]
    assert shots["E1S01"]["current_video_role"] == "draft"
    assert shots["E1S01"]["current_video_draft_status"] == "upgradable"
    assert shots["E1S02"]["current_video_role"] == "draft"
    assert shots["E1S02"]["current_video_draft_status"] == "expired"
    assert shots["E1S03"]["current_video_role"] == "final"
    assert shots["E1S03"]["current_video_upgraded_from_version"] == 1
    assert shots["E1S04"]["current_video_role"] is None


@pytest.mark.asyncio
async def test_video_upgrades_mixed_batch_estimate_and_submit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pm = _make_project(tmp_path)
    binding = _draft_binding()
    fake_services: Any = SimpleNamespace(projects=pm, sessions=None, queue=None, capabilities=None)
    scope = ProjectScope(project_name="demo", data_root=tmp_path)
    caller = CallerContext(source="webui", user_id="default")

    async def estimate(**options: object):
        args = GenerationRequest.model_validate({"target": "video_upgrades", "episode_id": 1, **options})
        outcome = await estimate_generation(ToolRequest(args), scope, caller, fake_services)
        assert outcome.problem is None
        assert isinstance(outcome.value, dict)
        return outcome.value

    monkeypatch.setattr(video_upgrades, "resolve_draft_binding_for_ref", AsyncMock(return_value=binding))
    quote = AsyncMock(
        return_value=VideoRequestQuote(
            amount=7.5,
            currency="CNY",
            provider_id="kling",
            model_id="kling-4.5-preview",
            request_duration_seconds=5,
        )
    )
    monkeypatch.setattr(video_upgrades, "quote_video_upgrade", quote)

    batch = await estimate()
    assert [t["unit_id"] for t in batch["targets"]] == ["E1S01"]
    assert batch["estimated_cost"] == {"CNY": 7.5}
    assert batch["unpriced_count"] == 0
    skipped_by_unit = {s["unit_id"]: s["reason"] for s in batch["skipped"]}
    assert skipped_by_unit == {
        "E1S02": "draft_expired",
        "E1S03": "already_final",
        "E1S04": "no_video",
    }

    source = {"unit_ids": ["E1S03"], "source_versions": {"E1S03": 1}}
    reused = await estimate(**source)
    assert reused["targets"] == []
    assert reused["skipped"] == [{"unit_id": "E1S03", "reason": "already_upgraded"}]

    forced = await estimate(**source, force=True)
    assert [t["unit_id"] for t in forced["targets"]] == ["E1S03"]
    assert forced["targets"][0]["kind"] == "redo"

    quote.return_value = VideoRequestQuote(
        amount=None,
        currency=None,
        provider_id="kling",
        model_id="kling-4.5-preview",
        request_duration_seconds=5,
        unpriced_reason="missing_rate",
    )
    unpriced = await estimate(unit_ids=["E1S01"])
    assert unpriced["estimated_cost"] is None
    assert unpriced["unpriced_count"] == 1

    # Submit forwards exact draft_upgrade TaskSpec into submit_media_generation
    fake_batch = SimpleNamespace(batch_id="batch-up-1")
    submit_mock = AsyncMock(return_value=SimpleNamespace(batch=fake_batch, successes=None, failures=None))
    quote.return_value = None
    monkeypatch.setattr(video_upgrades, "submit_media_generation", submit_mock)
    submitted = await submit_generation(
        ToolRequest(
            GenerationRequest.model_validate({"target": "video_upgrades", "episode_id": 1, "unit_ids": ["E1S01"]})
        ),
        scope,
        caller,
        fake_services,
    )
    assert submitted.problem is None
    assert submit_mock.await_count == 1
    kwargs = submit_mock.await_args.kwargs
    assert kwargs["operation"] == "upgrade_video_drafts"
    assert len(kwargs["specs"]) == 1
    spec = kwargs["specs"][0]
    assert spec.task_type == "video"
    assert spec.resource_id == "E1S01"
    assert spec.payload["video_operation"] == "draft_upgrade"
    assert spec.payload["source_version"] == 1
    assert spec.payload["target_resolution"] == "1080p"


def _draft_binding() -> DraftUpgradeBinding:
    return DraftUpgradeBinding(
        provider_id="kling",
        endpoint_key="kling-video-model-path",
        provider_model_id="kling-4.5-preview",
        backend_model_id="kling-4.5-preview",
        base_url="https://api-beijing.klingai.com",
        credential_fingerprint=credential_fingerprint("sk-1"),
        can_upgrade=True,
        upgrade_resolutions=("1080p",),
        ttl_hours=336,
    )


async def test_reference_upgrade_checkpoint_freezes_reference_audio(tmp_path, monkeypatch):
    from arcreel_market_core.video_backend_contract import VideoAudioMode
    from server.services.tasks import draft_upgrade_tasks as upgrades

    pm = _make_project(tmp_path)
    versions = VersionManager(pm.get_project_path("demo"))
    draft = versions.get_versions("videos", "E1S01")["versions"][0]
    versions.add_version(
        "reference_videos", "E1U1", "prompt", **{VIDEO_STAGE_METADATA_KEY: draft[VIDEO_STAGE_METADATA_KEY]}
    )
    checkpoints = []

    async def persist(checkpoint):
        checkpoints.append(checkpoint)

    async def interrupt_after_submit(**kwargs):
        await kwargs["before_submit"]()
        raise OSError("lost connection")

    binding = _draft_binding()
    ctx = SimpleNamespace(
        video=SimpleNamespace(
            provider_model=SimpleNamespace(provider_id=binding.provider_id, model_id=binding.provider_model_id),
            draft_binding=binding,
            backend_model=binding.backend_model_id,
            endpoint=binding.endpoint_key,
        ),
        generator=SimpleNamespace(
            versions=versions,
            _video_snapshot=SimpleNamespace(audio_track={"i2v": "always_on", "r2v": "always_off"}.__getitem__),
            upgrade_video_draft_async=interrupt_after_submit,
        ),
    )
    monkeypatch.setattr(upgrades, "get_project_manager", lambda: pm)
    monkeypatch.setattr(upgrades, "get_generation_queue", lambda: SimpleNamespace(persist_execution_checkpoint=persist))
    monkeypatch.setattr(upgrades, "resolve_generation_context", AsyncMock(return_value=ctx))
    with pytest.raises(OSError, match="lost connection"):
        await upgrades.execute_draft_upgrade_task(
            "demo",
            "E1U1",
            {"source_version": 1},
            resource_type="reference_videos",
            script_file="ep1.json",
            task_id="task-1",
        )
    [checkpoint] = checkpoints
    assert checkpoint.audio_track == VideoAudioMode.ALWAYS_OFF
