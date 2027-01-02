"""Tests for video draft artifact metadata, eligibility checks, invalidation, and upgrade checkpoints."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from lib.artifacts.video_draft import (
    VIDEO_STAGE_METADATA_KEY,
    DraftProvenance,
    DraftUpgradeBinding,
    ProviderDraftRef,
    VideoStageMetadata,
    build_upgraded_stage_metadata,
    credential_fingerprint,
    evaluate_draft_eligibility,
    find_existing_upgrade_version,
    parse_video_stage,
    project_video_stage_summary,
)
from lib.generation.request_identity import request_input
from lib.script.reference_video.execution_checkpoint import (
    DraftUpgradeSubmissionCheckpoint,
    ReferenceExecutionIdentityError,
    draft_upgrade_checkpoint_version_metadata,
    load_task_video_checkpoint,
)
from tests.video_draft_support import draft_record as _draft_record


def _binding(**overrides) -> DraftUpgradeBinding:
    base = {
        "provider_id": "kling",
        "endpoint_key": "kling-video-model-path",
        "provider_model_id": "kling-4.5-preview",
        "backend_model_id": "kling-4.5-preview",
        "base_url": "https://api-beijing.klingai.com",
        "credential_fingerprint": credential_fingerprint("sk-secret-key"),
        "can_upgrade": True,
        "upgrade_resolutions": ("1080p",),
        "ttl_hours": 336,
    }
    base.update(overrides)
    return DraftUpgradeBinding(**base)


def test_video_stage_role_invariants_and_legacy_default() -> None:
    assert parse_video_stage({"version": 1, "file": "versions/videos/E1S01/v1.mp4"}) == VideoStageMetadata(role="final")

    with pytest.raises(ValidationError):
        VideoStageMetadata(role="draft")

    ref = ProviderDraftRef(
        provider_draft_id="d-1",
        provider_id="kling",
        endpoint_key="kling-video-model-path",
        provider_model_id="kling-4.5-preview",
        backend_model_id="kling-4.5-preview",
        draft_resolution="480p",
        duration_seconds=5,
        aspect_ratio="9:16",
    )
    with pytest.raises(ValidationError):
        VideoStageMetadata(role="final", draft_ref=ref)
    with pytest.raises(ValidationError):
        VideoStageMetadata(
            role="draft",
            draft_ref=ref,
            upgraded_from=DraftProvenance(source_version=1, provider_draft_id="d-1", target_resolution="1080p"),
        )


def test_credential_fingerprint_hides_secret_and_summary_hides_draft_id() -> None:
    assert credential_fingerprint("sk-live-very-secret-123456") == "175ef09db42de129"
    assert credential_fingerprint("   ", None) is None

    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    summary = project_video_stage_summary(_draft_record(), binding=_binding(), now=now)
    assert summary["role"] == "draft"
    assert summary["draft_status"] == "upgradable"
    assert summary["draft_upgrade_resolutions"] == ["1080p"]
    assert "provider_draft_id" not in summary
    assert "credential_fingerprint" not in summary
    assert "draft-9988" not in str(summary)


def test_draft_eligibility_enforces_expiry_binding_and_invalidation() -> None:
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    record = _draft_record()

    ok = evaluate_draft_eligibility(record, binding=_binding(), now=now)
    assert ok.eligible is True
    assert ok.status == "upgradable"
    assert ok.resolved_target_resolution == "1080p"

    soon_record = _draft_record(expires_at=(now + timedelta(hours=12)).isoformat().replace("+00:00", "Z"))
    soon = evaluate_draft_eligibility(soon_record, binding=_binding(), now=now)
    assert soon.eligible is True
    assert soon.status == "expiring_soon"

    expired_record = _draft_record(expires_at=(now + timedelta(seconds=30)).isoformat().replace("+00:00", "Z"))
    expired = evaluate_draft_eligibility(expired_record, binding=_binding(), now=now)
    assert expired.eligible is False
    assert expired.status == "expired"
    assert expired.reason == "draft_expired"

    invalidated = evaluate_draft_eligibility(
        _draft_record(invalidated_at="2026-12-30T15:00:00Z"), binding=_binding(), now=now
    )
    assert invalidated.eligible is False
    assert invalidated.status == "invalidated"
    assert invalidated.reason == "draft_invalidated"

    assert evaluate_draft_eligibility(record, binding=_binding(provider_id="dashscope"), now=now).reason == (
        "draft_provider_mismatch"
    )
    assert evaluate_draft_eligibility(record, binding=_binding(endpoint_key="other-ep"), now=now).reason == (
        "draft_endpoint_mismatch"
    )
    assert evaluate_draft_eligibility(record, binding=_binding(backend_model_id="kling-4.0"), now=now).reason == (
        "draft_model_mismatch"
    )
    assert evaluate_draft_eligibility(record, binding=_binding(base_url="https://api.other.com"), now=now).reason == (
        "draft_base_url_mismatch"
    )
    assert (
        evaluate_draft_eligibility(
            record, binding=_binding(credential_fingerprint=credential_fingerprint("sk-other")), now=now
        ).reason
        == "draft_credential_mismatch"
    )
    assert evaluate_draft_eligibility(record, binding=_binding(can_upgrade=False), now=now).reason == (
        "draft_upgrade_unsupported"
    )
    assert evaluate_draft_eligibility(record, binding=_binding(), target_resolution="4k", now=now).reason == (
        "draft_resolution_unsupported"
    )


@pytest.mark.parametrize(
    ("version", "content_id", "expected"),
    [(1, "new-draft", None), (3, "old-draft", 2), (1, None, 2)],
)
def test_upgrade_lookup_prefers_content_identity_over_reusable_version_number(
    version: int, content_id: str | None, expected: int | None
) -> None:
    upgrade = build_upgraded_stage_metadata(
        source_version=1, source_content_version_id="old-draft", provider_draft_id="draft", target_resolution="1080p"
    )
    records = [{"version": 2, VIDEO_STAGE_METADATA_KEY: upgrade.model_dump(mode="json")}]

    assert (
        find_existing_upgrade_version(
            records, source_version=version, source_content_version_id=content_id, target_resolution="1080p"
        )
        == expected
    )


def test_draft_upgrade_checkpoint_roundtrip_and_request_identity(tmp_path: Path) -> None:
    cp = DraftUpgradeSubmissionCheckpoint.create(
        task_id="task-up-1",
        project_name="demo",
        script_file="scripts/ep1.json",
        unit_id="E1S01",
        resource_type="videos",
        provider_id="kling",
        endpoint_key="kling-video-model-path",
        provider_model_id="kling-4.5-preview",
        backend_model_id="kling-4.5-preview",
        endpoint_guard="builtin:kling-video-model-path",
        source_version=1,
        source_content_version_id="cv-1",
        provider_draft_id="draft-9988",
        target_resolution="1080p",
        duration_seconds=5,
        aspect_ratio="9:16",
        generate_audio=True,
    )
    raw = cp.to_dict()
    assert raw["schema_version"] == 8
    loaded = load_task_video_checkpoint(
        {
            "task_id": "task-up-1",
            "task_type": "video",
            "project_name": "demo",
            "script_file": "scripts/ep1.json",
            "resource_id": "E1S01",
            "execution_checkpoint_json": raw,
        }
    )
    assert loaded == cp
    meta = draft_upgrade_checkpoint_version_metadata(cp)
    stage_meta = meta[VIDEO_STAGE_METADATA_KEY]
    assert isinstance(stage_meta, dict)
    assert stage_meta["role"] == "final"
    assert stage_meta["upgraded_from"]["source_version"] == 1

    with pytest.raises(ReferenceExecutionIdentityError):
        load_task_video_checkpoint(
            {
                "task_id": "task-up-1",
                "task_type": "reference_video",
                "project_name": "demo",
                "script_file": "scripts/ep1.json",
                "resource_id": "E1S01",
                "execution_checkpoint_json": raw,
            }
        )

    class _FakePM:
        def get_project_path(self, name: str) -> Path:
            p = tmp_path / name
            p.mkdir(exist_ok=True)
            (p / "project.json").write_text("{}", encoding="utf-8")
            return p

    digest, has_refs = request_input(
        _FakePM(),
        "demo",
        "video",
        "E1S01",
        "scripts/ep1.json",
        {
            "video_operation": "draft_upgrade",
            "source_version": 1,
            "source_content_version_id": "cv-1",
            "target_resolution": "1080P",
        },
    )
    assert digest == "draft_upgrade:cv-1:1080p"
    assert has_refs is False
