from collections import deque
from datetime import UTC, datetime
from pathlib import Path

import pytest

from lib.artifacts.artifact_currency import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import ArtifactKey
from lib.artifacts.artifact_registration import register_current_artifact
from lib.artifacts.version_manager import VersionManager
from lib.generation.result_sink import CandidateSelection
from lib.project.project_manager import ProjectManager
from lib.script.script_history import script_revision
from lib.telemetry.client import telemetry
from server.services.admission.asset_sheet_batch import collect_asset_sheet_statuses
from server.services.currency.shot_currency import episode_shot_status
from tests.factories import add_typed_video_version
from tests.integration.server.agent_tool_support import ToolHarness, run_declared_tool

pytestmark = pytest.mark.usefixtures("bound_db_factory")


@pytest.fixture
def ctx(tmp_path: Path) -> ToolHarness:
    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    return ToolHarness(project_name="demo", data_root=tmp_path, pm=pm)


def _select(root: Path, key: ArtifactKey, resource: str, name: str, path: str):
    (root / path).write_bytes(b"selected")
    basis = ArtifactCurrencyResolver(root).resolve_basis(key)
    assert basis
    VersionManager(root).add_version(
        resource, name, "prompt", source_file=root / path, artifact_image_basis=basis.to_evidence_dict()
    )
    register_current_artifact(root, key, artifact_path=path, basis=basis)


async def test_upsert_keeps_only_named_sheets_and_rolls_back_on_failure(ctx, monkeypatch, telemetry_events):
    from server.services.runtime import CallerContext

    ctx.caller = CallerContext(user_id=ctx.caller.user_id, source="mcp")
    pm = ctx.pm
    root = pm.get_project_path("demo")
    for name in ("Alice", "Bob"):
        pm.add_character("demo", name, "白衣")
        path = f"characters/{name}.png"
        pm.update_project_character_sheet("demo", name, path)
        _select(root, ArtifactKey.asset_sheet("character", name), "characters", name, path)

    async def edit(entries, **options):
        return await run_declared_tool(
            "upsert_project_assets", ctx, {"table": "characters", "entries": entries, **options}
        )

    def statuses():
        return {row["name"]: row["status"] for row in collect_asset_sheet_statuses(pm, "demo")[1]}

    assert (await edit({"Bob": {"description": "绿衣"}})).value
    candidate = CandidateSelection("group", 1, "batch", datetime.now(UTC).isoformat())
    assert (await edit({"Alice": {"description": "蓝衣"}}, keep_existing_images=True)).value
    assert statuses() == {"Alice": "current", "Bob": "stale"}
    [event] = telemetry_events("rework_performed")
    assert (event["action"], event["source"], event["is_sample"]) == ("basis_keep", "mcp", False)
    histories = VersionManager(root).resource_records([("characters", name) for name in ("Alice", "Bob")])["characters"]
    assert not candidate.may_select(histories["Alice"])
    assert candidate.may_select(histories["Bob"])
    original = VersionManager.commit_sheet_keep

    def fail_second(self, kind, name, **kwargs):
        return name != "Bob" and original(self, kind, name, **kwargs)

    monkeypatch.setattr(VersionManager, "commit_sheet_keep", fail_second)
    result = await edit({"Alice": {"description": "黄衣"}, "Bob": {"description": "紫衣"}}, keep_existing_images=True)
    assert result.problem
    after = VersionManager(root).resource_records([("characters", "Alice")])["characters"]["Alice"]
    assert after["manual_selection_at"] == histories["Alice"]["manual_selection_at"]
    assert pm.load_project("demo")["characters"]["Alice"]["description"] == "蓝衣"
    assert pm.load_project("demo")["characters"]["Bob"]["description"] == "绿衣"
    assert statuses() == {"Alice": "current", "Bob": "stale"}


@pytest.mark.parametrize("with_video", [False, True])
async def test_script_patch_keep_is_atomic_and_preserves_video_regeneration(ctx, monkeypatch, with_video):
    pm = ctx.pm
    root = pm.get_project_path("demo")
    path = "storyboards/scene_E1S01.png"
    assets = {"storyboard_image": path}
    if with_video:
        assets["video_clip"] = "videos/scene_E1S01.mp4"
    filename = "episode_1.json"
    pm.save_script(
        "demo",
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "summary": "摘要",
            "novel": {"title": "小说", "chapter": "第一章"},
            "segments": [
                {
                    "segment_id": "E1S01",
                    "duration_seconds": 4,
                    "novel_text": "雨落",
                    "characters_in_segment": [],
                    "image_prompt": "雨天",
                    "video_prompt": "落雨",
                    "generated_assets": assets,
                }
            ],
        },
        filename,
    )
    _select(root, ArtifactKey.episode_storyboard(1, "E1S01"), "storyboards", "E1S01", path)

    if with_video:
        version = add_typed_video_version(root, "videos", "E1S01")
        VersionManager(root).update_version_metadata("videos", "E1S01", version, execution_provider_media=[])
        register_current_artifact(root, ArtifactKey.episode_video(1, "E1S01"))

    async def edit(**fields):
        return await run_declared_tool(
            "patch_episode_script",
            ctx,
            {
                "script": filename,
                "base_revision": script_revision(pm.load_script("demo", filename)),
                "operations": [{"op": "update", "id": "E1S01", "fields": fields}],
                "keep_existing_images": True,
            },
        )

    def status():
        return episode_shot_status(pm, "demo", 1)["shots"]["E1S01"]

    monkeypatch.setattr(telemetry, "_enabled", True)
    monkeypatch.setattr(telemetry, "_queue", deque())
    first = await edit(image_prompt="细雨")
    assert first.value.success
    assert [e["properties"] for e in telemetry._queue if e["event"] == "rework_performed"] == [
        {
            "action": "basis_keep",
            "source": "session_mcp",
            "is_sample": False,
            "resource_type": "storyboards",
            "project_hash": telemetry.anon_ref("demo"),
            "target_hash": telemetry.anon_ref("E1S01"),
        }
    ]
    assert not first.value.regeneration_required_ids
    assert status()["storyboard_status"] == "current"
    assert status()["video_status"] == ("current" if with_video else "missing")

    longer = await edit(image_prompt="阵雨", duration_seconds=8)
    assert longer.value.success
    assert status()["storyboard_status"] == "current"
    assert status()["video_status"] == ("stale" if with_video else "missing")
    assert longer.value.regeneration_required_ids == (("E1S01",) if with_video else ())

    second = await edit(image_prompt="大雨", video_prompt="雷声")
    assert second.value.success
    assert second.value.regeneration_required_ids == ("E1S01",)
    assert status()["storyboard_status"] == "current"
    before = pm.load_script("demo", filename)
    monkeypatch.setattr(VersionManager, "commit_sheet_keep", lambda *_args, **_kwargs: False)
    telemetry._queue.clear()
    assert not (await edit(image_prompt="晴天")).value.success
    assert not telemetry._queue
    assert pm.load_script("demo", filename) == before
    assert status()["storyboard_status"] == "current"
