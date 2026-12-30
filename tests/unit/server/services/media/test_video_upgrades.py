"""Tests for GenerationRequest draft/video_upgrades validation, mixed batch preflight, and MCP risk declarations."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from arcreel_market_core.video_backend_contract import ProviderDraftOutput
from lib.artifacts.version_manager import VersionManager
from lib.artifacts.video_draft import (
    VIDEO_STAGE_METADATA_KEY,
    DraftUpgradeBinding,
    build_draft_stage_metadata,
    build_upgraded_stage_metadata,
    credential_fingerprint,
)
from lib.project.project_manager import ProjectManager
from server.agent_toolset.declaration import ToolRisk
from server.agent_toolset.media_generation import ESTIMATE_GENERATION, SUBMIT_GENERATION
from server.services.admission.cost_estimation import VideoRequestQuote
from server.services.currency.shot_currency import episode_shot_status
from server.services.media.generation import GenerationRequest, estimate_generation, submit_generation
from server.services.runtime import CallerContext, ProjectScope, ToolRequest


def _make_project(tmp_path: Path) -> tuple[ProjectManager, Path]:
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

    # E1S01: valid draft v1
    v_file_1 = project_path / "videos" / "E1S01.mp4"
    v_file_1.write_bytes(b"draft-1")
    valid_stage = build_draft_stage_metadata(
        draft_output=ProviderDraftOutput(
            provider_draft_id="d-valid",
            draft_resolution="480p",
            expires_at=(now + timedelta(days=10)).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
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
    vm.add_version("videos", "E1S01", "p1", v_file_1, **{VIDEO_STAGE_METADATA_KEY: valid_stage.model_dump(mode="json")})

    # E1S02: expired draft v1
    v_file_2 = project_path / "videos" / "E1S02.mp4"
    v_file_2.write_bytes(b"draft-2")
    expired_stage = build_draft_stage_metadata(
        draft_output=ProviderDraftOutput(
            provider_draft_id="d-expired",
            draft_resolution="480p",
            expires_at=(now - timedelta(hours=1)).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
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
        "videos", "E1S02", "p2", v_file_2, **{VIDEO_STAGE_METADATA_KEY: expired_stage.model_dump(mode="json")}
    )

    # E1S03: already final upgraded from v1
    v_file_3 = project_path / "videos" / "E1S03.mp4"
    v_file_3.write_bytes(b"draft-3")
    vm.add_version("videos", "E1S03", "p3", v_file_3, **{VIDEO_STAGE_METADATA_KEY: valid_stage.model_dump(mode="json")})
    v_file_3.write_bytes(b"final-3")
    hd_stage = build_upgraded_stage_metadata(
        source_version=1,
        source_content_version_id=vm.get_versions("videos", "E1S03")["versions"][0].get("content_version_id"),
        provider_draft_id="d-valid",
        target_resolution="1080p",
    )
    vm.add_version("videos", "E1S03", "p3", v_file_3, **{VIDEO_STAGE_METADATA_KEY: hd_stage.model_dump(mode="json")})

    return pm, project_path


def test_generation_request_draft_and_video_upgrades_validation() -> None:
    req_draft = GenerationRequest.model_validate({"target": "videos", "episode_id": 1, "draft": True})
    assert req_draft.action == "video"
    assert req_draft.draft is True

    with pytest.raises(ValidationError):
        GenerationRequest.model_validate({"target": "storyboards", "episode_id": 1, "draft": True})

    req_up = GenerationRequest.model_validate(
        {"target": "video_upgrades", "episode_id": 1, "unit_ids": ["E1S01"], "resolution": "1080p"}
    )
    assert req_up.action == "video_upgrade"

    with pytest.raises(ValidationError):
        GenerationRequest.model_validate({"target": "video_upgrades", "episode_id": 1, "count": 2})
    with pytest.raises(ValidationError):
        GenerationRequest.model_validate({"target": "video_upgrades", "episode_id": 1, "draft": True})
    with pytest.raises(ValidationError):
        GenerationRequest.model_validate({"target": "videos", "episode_id": 1, "source_versions": {"E1S01": 1}})

    assert ESTIMATE_GENERATION.risk is ToolRisk.READ_ONLY
    assert SUBMIT_GENERATION.risk is ToolRisk.GENERATE


def test_episode_shot_status_exposes_draft_role_and_status(tmp_path: Path) -> None:
    pm, _ = _make_project(tmp_path)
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
async def test_video_upgrades_mixed_batch_estimate_and_submit(tmp_path: Path) -> None:
    pm, _ = _make_project(tmp_path)
    binding = DraftUpgradeBinding(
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
    fake_services: Any = SimpleNamespace(projects=pm, sessions=None, queue=None, capabilities=None)
    scope = ProjectScope(project_name="demo", data_root=tmp_path)
    caller = CallerContext(source="webui", user_id="default")

    with (
        patch("server.services.media.video_upgrades.resolve_draft_binding_for_ref", AsyncMock(return_value=binding)),
        patch(
            "server.services.media.video_upgrades.quote_video_upgrade",
            AsyncMock(
                return_value=VideoRequestQuote(
                    amount=7.5,
                    currency="CNY",
                    provider_id="kling",
                    model_id="kling-4.5-preview",
                    request_duration_seconds=5,
                )
            ),
        ),
    ):
        outcome = await estimate_generation(
            ToolRequest(GenerationRequest.model_validate({"target": "video_upgrades", "episode_id": 1})),
            scope,
            caller,
            fake_services,
        )
        assert outcome.problem is None
        assert isinstance(outcome.value, dict)
        assert [t["unit_id"] for t in outcome.value["targets"]] == ["E1S01"]
        assert outcome.value["estimated_cost"] == {"CNY": 7.5}
        assert outcome.value["unpriced_count"] == 0
        skipped_by_unit = {s["unit_id"]: s["reason"] for s in outcome.value["skipped"]}
        assert skipped_by_unit == {
            "E1S02": "draft_expired",
            "E1S03": "already_final",
            "E1S04": "no_video",
        }

        # Explicit source_version pointing to E1S03 v1 (already upgraded): skipped unless force=True
        outcome_reused = await estimate_generation(
            ToolRequest(
                GenerationRequest.model_validate(
                    {
                        "target": "video_upgrades",
                        "episode_id": 1,
                        "unit_ids": ["E1S03"],
                        "source_versions": {"E1S03": 1},
                    }
                )
            ),
            scope,
            caller,
            fake_services,
        )
        assert isinstance(outcome_reused.value, dict)
        assert outcome_reused.value["targets"] == []
        assert outcome_reused.value["skipped"] == [{"unit_id": "E1S03", "reason": "already_upgraded"}]

        outcome_forced = await estimate_generation(
            ToolRequest(
                GenerationRequest.model_validate(
                    {
                        "target": "video_upgrades",
                        "episode_id": 1,
                        "unit_ids": ["E1S03"],
                        "source_versions": {"E1S03": 1},
                        "force": True,
                    }
                )
            ),
            scope,
            caller,
            fake_services,
        )
        assert isinstance(outcome_forced.value, dict)
        assert [t["unit_id"] for t in outcome_forced.value["targets"]] == ["E1S03"]
        assert outcome_forced.value["targets"][0]["kind"] == "redo"

    # Unpriced quote keeps unpriced_count=1 and estimated_cost=None (never 0)
    with (
        patch("server.services.media.video_upgrades.resolve_draft_binding_for_ref", AsyncMock(return_value=binding)),
        patch(
            "server.services.media.video_upgrades.quote_video_upgrade",
            AsyncMock(
                return_value=VideoRequestQuote(
                    amount=None,
                    currency=None,
                    provider_id="kling",
                    model_id="kling-4.5-preview",
                    request_duration_seconds=5,
                    unpriced_reason="missing_rate",
                )
            ),
        ),
    ):
        unpriced_out = await estimate_generation(
            ToolRequest(
                GenerationRequest.model_validate({"target": "video_upgrades", "episode_id": 1, "unit_ids": ["E1S01"]})
            ),
            scope,
            caller,
            fake_services,
        )
        assert isinstance(unpriced_out.value, dict)
        assert unpriced_out.value["estimated_cost"] is None
        assert unpriced_out.value["unpriced_count"] == 1

    # Submit forwards exact draft_upgrade TaskSpec into submit_media_generation
    fake_batch = SimpleNamespace(batch_id="batch-up-1")
    submit_mock = AsyncMock(return_value=SimpleNamespace(batch=fake_batch, successes=None, failures=None))
    with (
        patch("server.services.media.video_upgrades.resolve_draft_binding_for_ref", AsyncMock(return_value=binding)),
        patch("server.services.media.video_upgrades.quote_video_upgrade", AsyncMock(return_value=None)),
        patch("server.services.media.video_upgrades.submit_media_generation", submit_mock),
    ):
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


def test_reference_video_enqueue_payload_preserves_draft_upgrade_fields() -> None:
    from lib.generation.generation_queue import reference_video_enqueue_payload

    upgrade_payload = reference_video_enqueue_payload(
        {
            "script_file": "episode_1.json",
            "video_operation": "draft_upgrade",
            "source_version": 2,
            "source_content_version_id": "cv-2",
            "target_resolution": "1080p",
            "video_provider": "kling",
            "video_model": "kling-4.5-preview",
            "unexpected": "dropped",
        },
        script_file="episode_1.json",
    )
    assert upgrade_payload == {
        "script_file": "episode_1.json",
        "video_operation": "draft_upgrade",
        "source_version": 2,
        "source_content_version_id": "cv-2",
        "target_resolution": "1080p",
        "video_provider": "kling",
        "video_model": "kling-4.5-preview",
    }

    normal_payload = reference_video_enqueue_payload(
        {"script_file": "episode_1.json", "source_version": 2, "target_resolution": "1080p"},
        script_file="episode_1.json",
    )
    assert normal_payload == {"script_file": "episode_1.json"}
