"""get_asset_sheet_status 与 generate_assets handler 的 ``ToolOutcome``。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from lib.db.base import DEFAULT_USER_ID
from lib.project.project_manager import ProjectManager
from server.media_tools.assets import AssetSheetStatusResult
from server.services.admission.asset_sheet_batch import AssetSheetScope, load_asset_sheet_batch_plan
from tests.integration.server.agent_tool_support import (
    ToolHarness,
    read_generation_result,
    run_declared_tool,
)


async def test_get_asset_sheet_status_project_scope_happy(fake_ctx: ToolHarness) -> None:
    fake_ctx.pm.mirror_to_disk()

    out = await run_declared_tool("get_asset_sheet_status", fake_ctx, {})

    assert out.problem is None
    assert isinstance(out.value, AssetSheetStatusResult)
    assert out.value.scope == "project"
    names = {row["name"] for row in out.value.assets}
    assert {"张三", "村口", "保温杯"} <= names
    assert out.value.summary.total == len(out.value.assets)


@pytest.mark.usefixtures("bound_db_factory")
async def test_pending_asset_tools_include_an_unclaimed_schema8_sheet(tmp_path: Path) -> None:
    projects_root = tmp_path / "projects"
    pm = ProjectManager(projects_root)
    project_dir = pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo")
    pm.add_project_scene("demo", "客厅", "宽敞的客厅")
    pm.update_scene_sheet("demo", "客厅", "scenes/客厅.png")
    (project_dir / "scenes" / "客厅.png").write_bytes(b"png")
    ctx = ToolHarness(project_name="demo", data_root=projects_root, pm=pm)

    listed = await run_declared_tool("get_asset_sheet_status", ctx, {"type": "scene", "only_pending": True})

    assert isinstance(listed.value, AssetSheetStatusResult)
    assert [row["name"] for row in listed.value.assets] == ["客厅"]
    assert listed.value.assets[0]["status"] == "missing"

    enqueued: list[str] = []

    async def _capture_batch(*, specs, **_batch_kwargs):
        enqueued.extend(spec.resource_id for spec in specs)
        return [], []

    await run_declared_tool("generate_assets", ctx, {"type": "scene"}, batch_waiter=_capture_batch)

    assert enqueued == ["客厅"]


async def test_get_asset_sheet_status_error(fake_ctx: ToolHarness) -> None:
    fake_ctx.pm.mirror_to_disk()

    def boom(_name):
        raise RuntimeError("db down")

    fake_ctx.pm.load_project = boom

    out = await run_declared_tool("get_asset_sheet_status", fake_ctx, {"type": "character"})

    assert out.problem is not None
    assert out.problem.code == "internal_error"


async def test_generate_assets_happy(fake_ctx: ToolHarness) -> None:
    async def fake_batch(*, specs, **_batch_kwargs):
        from lib.generation.generation_queue_client import BatchTaskResult

        succ = [
            BatchTaskResult(
                resource_id=s.unit_id or s.resource_id,
                task_id="t1",
                status="succeeded",
                result={"file_path": f"characters/{s.resource_id}.png", "version": 1},
            )
            for s in specs
        ]
        return succ, []

    fake_ctx.pm.mirror_to_disk()

    out = await run_declared_tool("generate_assets", fake_ctx, {"type": "character"}, batch_waiter=fake_batch)

    result = read_generation_result(out)
    assert result.succeeded == ["character/张三"]
    assert result.blocked == ["character/李四"]


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param({"type": "character", "names": []}, id="empty-names"),
        pytest.param({"names": ["张三"]}, id="names-without-type"),
        pytest.param({"type": "character", "names": ["张三"], "all": True}, id="names-with-all"),
    ],
)
async def test_generate_assets_rejects_an_ambiguous_selection_before_enqueue(
    fake_ctx: ToolHarness, arguments: dict[str, Any]
) -> None:
    """含糊的选择是调用方错误，绝不能被当成「全部缺图资产」去扫全库付费。"""

    async def fail_batch(**_kwargs):
        raise AssertionError("含糊的选择不该入队任何任务")

    out = await run_declared_tool("generate_assets", fake_ctx, arguments, batch_waiter=fail_batch)

    assert out.problem is not None
    assert out.problem.code == "invalid_request"


@pytest.mark.usefixtures("bound_db_factory")
async def test_episode_scope_matches_the_web_episode_plan(tmp_path: Path) -> None:
    """Agent 按 episode_id 列出与生成的，与 Web 集层批量生成同一份规划。"""

    projects_root = tmp_path / "projects"
    pm = ProjectManager(projects_root)
    project_dir = pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo")
    pm.add_character("demo", "Alice", "勇敢的少女")
    pm.add_character("demo", "Bob", "沉默的剑客")
    pm.add_project_scene("demo", "客厅", "宽敞的客厅")
    pm.add_product("demo", "手机", "旗舰手机")

    def _derivative(project: dict) -> None:
        project["characters"]["Alice"]["derivatives"] = {"战损": {"description": "衣服破损"}}

    pm.update_project("demo", _derivative)
    (project_dir / "scripts").mkdir(exist_ok=True)
    script = {
        "episode": 1,
        "segments": [
            {
                "segment_id": "E1S01",
                "characters_in_segment": ["Alice/战损"],
                "scenes": ["客厅"],
                "products_in_shot": ["手机"],
            }
        ],
    }
    (project_dir / "scripts" / "episode_1.json").write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    pm.add_episode("demo", 1, "第一集", "scripts/episode_1.json")
    ctx = ToolHarness(project_name="demo", data_root=projects_root, pm=pm)

    project_wide = await run_declared_tool("get_asset_sheet_status", ctx, {"include_derivative_references": True})
    listed = await run_declared_tool("get_asset_sheet_status", ctx, {"episode_id": 1, "only_pending": True})
    submitted: list[tuple[str | None, str | None]] = []

    async def _capture_batch(*, specs, **_batch_kwargs):
        submitted.extend((spec.unit_id, spec.dependency_resource_id) for spec in specs)
        return [], []

    await run_declared_tool("generate_assets", ctx, {"episode_id": 1}, batch_waiter=_capture_batch)
    _project, plan = await load_asset_sheet_batch_plan(
        pm, ctx.queue, project_name="demo", scope=AssetSheetScope(episode_id=1), user_id=DEFAULT_USER_ID
    )

    assert isinstance(project_wide.value, AssetSheetStatusResult)
    assert project_wide.value.scope == "project"
    assert "character/Bob" in {row["unit_id"] for row in project_wide.value.assets}
    deriv_row = next(row for row in project_wide.value.assets if row["unit_id"] == "character/Alice/战损")
    assert deriv_row["referenced"] is True

    assert isinstance(listed.value, AssetSheetStatusResult)
    assert listed.value.scope == "episode"
    episode_units = {row["unit_id"] for row in listed.value.assets}
    assert "character/Bob" not in episode_units
    assert episode_units == {"character/Alice", "character/Alice/战损", "scene/客厅", "product/手机"}
    assert [unit_id for unit_id, _dependency in submitted] == plan.target_ids
    assert submitted == [
        ("character/Alice", None),
        ("character/Alice/战损", "Alice"),
        ("scene/客厅", None),
        ("product/手机", None),
    ]


@pytest.mark.usefixtures("bound_db_factory")
async def test_an_unknown_episode_is_reported_as_such(tmp_path: Path) -> None:
    projects_root = tmp_path / "projects"
    pm = ProjectManager(projects_root)
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo")
    ctx = ToolHarness(project_name="demo", data_root=projects_root, pm=pm)

    out = await run_declared_tool("generate_assets", ctx, {"episode_id": 3})

    assert out.problem is not None
    assert out.problem.code == "episode_not_found"


@pytest.mark.usefixtures("bound_db_factory")
async def test_get_asset_sheet_status_reports_blocked_when_manifest_unreadable(tmp_path: Path) -> None:
    """产物清单不可读时与 HTTP /asset-sheets/status 同口径逐项报 blocked，而不是抛工具错误。"""
    from lib.artifacts.artifact_manifest import MANIFEST_FILENAME

    projects_root = tmp_path / "projects"
    pm = ProjectManager(projects_root)
    project_dir = pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo")
    pm.add_character("demo", "Alice", "勇敢的少女")
    (project_dir / MANIFEST_FILENAME).write_text("{broken json", encoding="utf-8")
    ctx = ToolHarness(project_name="demo", data_root=projects_root, pm=pm)

    out = await run_declared_tool("get_asset_sheet_status", ctx, {})

    assert out.problem is None
    assert isinstance(out.value, AssetSheetStatusResult)
    assert out.value.summary.blocked == 1
    assert [row["status"] for row in out.value.assets] == ["blocked"]


@pytest.mark.usefixtures("bound_db_factory")
async def test_get_asset_sheet_status_tracks_generating_for_existing_current_sheet(tmp_path: Path) -> None:
    """已有 current 资产图正在显式重生成时，generating=True 且被 only_pending=True 包含。"""
    from lib.generation.generation_queue import GenerationQueue
    from server.services.currency.upload_finalize import install_manual_asset_sheet_upload
    from tests.factories import image_bytes

    projects_root = tmp_path / "projects"
    pm = ProjectManager(projects_root)
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo")
    pm.add_character("demo", "Alice", "勇敢的少女")
    install_manual_asset_sheet_upload(
        project_manager=pm,
        project_name="demo",
        asset_type="character",
        name="Alice",
        sheet_path="characters/Alice.png",
        content=image_bytes(),
        original_filename="Alice.png",
    )

    queue = GenerationQueue(project_manager=pm)
    ctx = ToolHarness(project_name="demo", data_root=projects_root, pm=pm, queue=queue)
    await ctx.queue.enqueue_task(
        project_name="demo",
        task_type="character",
        media_type="image",
        resource_id="Alice",
        user_id=DEFAULT_USER_ID,
    )

    out = await run_declared_tool("get_asset_sheet_status", ctx, {"only_pending": True})

    assert out.problem is None
    assert isinstance(out.value, AssetSheetStatusResult)
    assert out.value.summary.current == 1
    assert out.value.summary.generating == 1
    assert len(out.value.assets) == 1
    assert out.value.assets[0]["unit_id"] == "character/Alice"
    assert out.value.assets[0]["status"] == "current"
    assert out.value.assets[0]["generating"] is True
