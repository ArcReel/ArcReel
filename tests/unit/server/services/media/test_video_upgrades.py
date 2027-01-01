"""Tests for GenerationRequest draft/video_upgrades validation and mixed batch preflight."""

import pytest
from pydantic import ValidationError

from server.services.media.generation import GenerationRequest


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
