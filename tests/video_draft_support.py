from datetime import UTC, datetime

from arcreel_market_core.video_backend_contract import ProviderDraftOutput
from lib.artifacts.video_draft import (
    VIDEO_STAGE_METADATA_KEY,
    build_draft_stage_metadata,
    credential_fingerprint,
)


def draft_record(*, expires_at: str | None = None, invalidated_at: str | None = None) -> dict[str, object]:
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
