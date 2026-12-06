"""统一资源版本工具（list_resource_versions / restore_resource_version）的 handler 契约测试。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from lib.artifacts.version_manager import MANUAL_UPLOAD_VERSION_SOURCE, VersionManager
from lib.project.project_manager import ProjectManager
from server.services.project.project_events import ProjectEventService
from tests.factories import add_typed_video_version
from tests.integration.server.agent_tool_support import ToolHarness, problem_of, run_declared_tool

_STORYBOARD_SCRIPT = {
    "episode": 1,
    "title": "E1",
    "content_mode": "narration",
    "segments": [
        {"segment_id": "E1S01", "novel_text": "旁白", "generated_assets": {"video_clip": "videos/scene_E1S01.mp4"}}
    ],
}
_REFERENCE_SCRIPT = {
    "episode": 1,
    "title": "E1",
    "content_mode": "narration",
    "generation_mode": "reference_video",
    "video_units": [{"unit_id": "E1U1", "generated_assets": {"video_clip": "reference_videos/E1U1.mp4"}}],
}


def _harness(tmp_path: Path, *, reference: bool) -> ToolHarness:
    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    extras = {"generation_mode": "reference_video"} if reference else None
    pm.create_project_metadata("demo", "Demo", "Anime", "narration", extras=extras)
    pm.save_script("demo", _REFERENCE_SCRIPT if reference else _STORYBOARD_SCRIPT, "episode_1.json", validate=False)
    return ToolHarness("demo", tmp_path, pm)


@pytest.mark.parametrize(
    ("reference", "resource_type", "unit_id", "media"),
    [
        (False, "videos", "E1S01", Path("videos/scene_E1S01.mp4")),
        (True, "reference_videos", "E1U1", Path("reference_videos/E1U1.mp4")),
    ],
)
@pytest.mark.parametrize("source", ["generated", MANUAL_UPLOAD_VERSION_SOURCE])
async def test_list_and_restore_video_versions_updates_current(
    tmp_path: Path, reference: bool, resource_type: str, unit_id: str, media: Path, source: str
) -> None:
    ctx = _harness(tmp_path, reference=reference)
    versions = VersionManager(ctx.project_path)
    if source == MANUAL_UPLOAD_VERSION_SOURCE:
        current = ctx.project_path / media
        current.parent.mkdir(parents=True, exist_ok=True)
        current.write_bytes(b"first")
        versions.add_version(resource_type, unit_id, "", source_file=current, source=source)
    else:
        add_typed_video_version(ctx.project_path, resource_type, unit_id, content=b"first")
    add_typed_video_version(ctx.project_path, resource_type, unit_id, content=b"second")
    assert versions.get_current_version(resource_type, unit_id) == 2

    listed = await run_declared_tool("list_resource_versions", ctx, {"resource_type": "video", "resource_id": unit_id})
    assert listed.problem is None
    assert listed.value.resource_type == "video"
    assert listed.value.resource_id == unit_id
    assert listed.value.current_version == 2
    assert [(v.version, v.is_current, v.restorable) for v in listed.value.versions] == [
        (1, False, True),
        (2, True, True),
    ]

    assert (
        await run_declared_tool(
            "restore_resource_version", ctx, {"resource_type": "video", "resource_id": unit_id, "version": 2}
        )
    ).problem is None
    thumbnail = (
        Path(f"reference_videos/thumbnails/{unit_id}.jpg") if reference else Path(f"thumbnails/scene_{unit_id}.jpg")
    )
    (ctx.project_path / thumbnail).parent.mkdir(parents=True, exist_ok=True)
    (ctx.project_path / thumbnail).write_bytes(b"old thumbnail")
    events = ProjectEventService(data_root=ctx.data_root)
    await events.start()
    try:
        async with events.stream_events(ctx.project_name, idle_timeout=10) as stream:
            assert (await anext(stream))[0] == "snapshot"
            outcome = await run_declared_tool(
                "restore_resource_version", ctx, {"resource_type": "video", "resource_id": unit_id, "version": 1}
            )
            assert outcome.problem is None, outcome.problem
            async with asyncio.timeout(5):
                event_name, payload = await anext(stream)
            assert event_name == "changes"
            change = next(change for change in payload["changes"] if change["entity_id"] == unit_id)
            assert change["action"] == "video_ready"
            assert change["episode"] == 1
            assert change["script_file"] == "episode_1.json"
            assert change["entity_type"] == ("reference_unit" if reference else "segment")
            assert change["asset_fingerprints"] == {
                media.as_posix(): (ctx.project_path / media).stat().st_mtime_ns,
                thumbnail.as_posix(): 0,
            }
    finally:
        await events.shutdown()

    assert not (ctx.project_path / thumbnail).exists()
    assert outcome.value.resource_type == "video"
    assert outcome.value.resource_id == unit_id
    assert outcome.value.current_version == 1
    assert outcome.value.restored_version == 1
    assert outcome.value.file_path == media.as_posix()
    assert versions.get_current_version(resource_type, unit_id) == 1
    assert (ctx.project_path / media).read_bytes() == b"first"


async def test_unknown_version_reports_available_versions_and_next_action(tmp_path: Path) -> None:
    ctx = _harness(tmp_path, reference=False)
    add_typed_video_version(ctx.project_path, "videos", "E1S01")

    problem = problem_of(
        await run_declared_tool(
            "restore_resource_version", ctx, {"resource_type": "video", "resource_id": "E1S01", "version": 7}
        )
    )

    assert problem.code == "version_not_found"
    assert problem.action == "list_resource_versions"
    assert problem.params == {"resource_type": "video", "resource_id": "E1S01", "available_versions": [1]}
    assert VersionManager(ctx.project_path).get_current_version("videos", "E1S01") == 1


async def test_unknown_unit_is_reported_with_self_explanatory_problem(tmp_path: Path) -> None:
    ctx = _harness(tmp_path, reference=False)
    add_typed_video_version(ctx.project_path, "videos", "E1S01")

    list_problem = problem_of(
        await run_declared_tool("list_resource_versions", ctx, {"resource_type": "video", "resource_id": "E1S99"})
    )
    restore_problem = problem_of(
        await run_declared_tool(
            "restore_resource_version", ctx, {"resource_type": "video", "resource_id": "E1S99", "version": 1}
        )
    )

    assert list_problem.code == "resource_not_found"
    assert list_problem.action == "check_episode_script"
    assert restore_problem.code == "resource_not_found"
    assert restore_problem.action == "check_episode_script"


async def test_generated_version_without_restore_descriptor_is_rejected(tmp_path: Path) -> None:
    ctx = _harness(tmp_path, reference=False)
    media = ctx.project_path / "videos" / "scene_E1S01.mp4"
    media.parent.mkdir(parents=True, exist_ok=True)
    media.write_bytes(b"legacy generated video")
    VersionManager(ctx.project_path).add_version("videos", "E1S01", "legacy prompt", source_file=media)

    problem = problem_of(
        await run_declared_tool(
            "restore_resource_version", ctx, {"resource_type": "video", "resource_id": "E1S01", "version": 1}
        )
    )

    assert problem.code == "request_invalid"


@pytest.mark.parametrize("version", [0, -1, "1", True])
async def test_version_must_be_a_positive_integer(tmp_path: Path, version: object) -> None:
    ctx = _harness(tmp_path, reference=False)

    problem = problem_of(
        await run_declared_tool(
            "restore_resource_version", ctx, {"resource_type": "video", "resource_id": "E1S01", "version": version}
        )
    )

    assert problem.code == "invalid_request"
