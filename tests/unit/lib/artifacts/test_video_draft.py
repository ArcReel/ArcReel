"""Tests for video draft artifact metadata, eligibility checks, invalidation, and upgrade checkpoints."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from arcreel_market_core.video_backend_contract import ProviderDraftOutput
from lib.artifacts.version_manager import VersionManager
from lib.artifacts.video_draft import (
    VIDEO_STAGE_METADATA_KEY,
    DraftProvenance,
    DraftUpgradeBinding,
    ProviderDraftRef,
    VideoStageMetadata,
    build_draft_stage_metadata,
    build_upgraded_stage_metadata,
    credential_fingerprint,
    evaluate_draft_eligibility,
    find_existing_upgrade_version,
    invalidate_draft_version,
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


def _draft_record(*, expires_at: str | None = None, invalidated_at: str | None = None) -> dict[str, object]:
    now = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
    stage = build_draft_stage_metadata(
        draft_output=ProviderDraftOutput(
            provider_draft_id="draft-9988",
            draft_resolution="480p",
            expires_at=expires_at,
            expires_at_source="provider" if expires_at is not None else "unknown",
        ),
        provider_id="kling",
        endpoint_key="kling-video-model-path",
        provider_model_id="kling-4.5-preview",
        backend_model_id="kling-4.5-preview",
        submitted_base_url="https://api-beijing.klingai.com/",
        cred_fingerprint=credential_fingerprint("sk-secret-key"),
        duration_seconds=5,
        aspect_ratio="9:16",
        generate_audio=True,
        ttl_hours=336,
        completed_at=now,
    )
    if invalidated_at is not None:
        assert stage.draft_ref is not None
        stage = stage.model_copy(
            update={
                "draft_ref": stage.draft_ref.model_copy(
                    update={"invalidated_at": invalidated_at, "invalidated_reason": "upstream_expired"}
                )
            }
        )
    return {
        "version": 1,
        "content_version_id": "cv-draft-1",
        VIDEO_STAGE_METADATA_KEY: stage.model_dump(mode="json"),
    }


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


def test_invalidate_draft_version_and_existing_upgrade_lookup(tmp_path: Path) -> None:
    project_path = tmp_path / "proj"
    (project_path / "videos").mkdir(parents=True)
    video_file = project_path / "videos" / "E1S01.mp4"
    video_file.write_bytes(b"draft-bytes")

    vm = VersionManager(project_path)
    draft_meta = _draft_record()[VIDEO_STAGE_METADATA_KEY]
    v1 = vm.add_version("videos", "E1S01", "hello", video_file, **{VIDEO_STAGE_METADATA_KEY: draft_meta})
    assert v1 == 1

    assert invalidate_draft_version(vm, "videos", "E1S01", 1, reason="upstream_expired") is True
    records = vm.get_versions("videos", "E1S01")["versions"]
    stage = parse_video_stage(records[0])
    assert stage.draft_ref is not None
    assert stage.draft_ref.invalidated_reason == "upstream_expired"
    assert stage.draft_ref.invalidated_at is not None

    upgraded_meta = build_upgraded_stage_metadata(
        source_version=1,
        source_content_version_id=records[0].get("content_version_id"),
        provider_draft_id="draft-9988",
        target_resolution="1080p",
    ).model_dump(mode="json")
    video_file.write_bytes(b"hd-bytes")
    v2 = vm.add_version("videos", "E1S01", "hello", video_file, **{VIDEO_STAGE_METADATA_KEY: upgraded_meta})
    assert v2 == 2
    all_records = vm.get_versions("videos", "E1S01")["versions"]
    assert (
        find_existing_upgrade_version(
            all_records,
            source_version=1,
            source_content_version_id=records[0].get("content_version_id"),
            target_resolution="1080p",
        )
        == 2
    )
    assert (
        find_existing_upgrade_version(
            all_records,
            source_version=1,
            source_content_version_id=records[0].get("content_version_id"),
            target_resolution="4k",
        )
        is None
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
