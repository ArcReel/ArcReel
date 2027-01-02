"""Tests for video draft artifact metadata, eligibility checks, invalidation, and upgrade checkpoints."""

from pathlib import Path

from lib.artifacts.version_manager import VersionManager
from lib.artifacts.video_draft import (
    VIDEO_STAGE_METADATA_KEY,
    build_upgraded_stage_metadata,
    find_existing_upgrade_version,
    invalidate_draft_version,
    parse_video_stage,
)
from tests.video_draft_support import draft_record as _draft_record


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
