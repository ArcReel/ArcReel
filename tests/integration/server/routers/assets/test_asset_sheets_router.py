"""资产图 HTTP 面：卡片状态、批量生成的预览与提交、单张重生的连带影响。

预览与提交使用真实项目、产物清单、队列与供应商配置；费用按测试数据库中的各通道单价计算。
"""

from collections.abc import AsyncIterator
from pathlib import Path

import httpx2
import pytest
from fastapi import FastAPI

from lib.artifacts.artifact_manifest import MANIFEST_FILENAME
from lib.generation.generation_queue import GenerationQueue
from lib.project.project_manager import ProjectManager
from lib.telemetry.client import telemetry
from server.http.error_handlers import register_error_handlers
from server.routers.assets import asset_sheets, asset_views
from server.routers.generation import storyboard_batches
from server.routers.projects import versions as version_routes
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.fakes import bind_session_factory, use_generation_queue, use_project_manager
from tests.integration.server.routers.generation.app_support import configure_image_provider

PROJECT = "demo"


@pytest.fixture
def sheet_projects(tmp_path: Path) -> ProjectManager:
    manager = ProjectManager(tmp_path / "projects")
    manager.create_project(PROJECT)
    manager.create_project_metadata(PROJECT, "Demo")
    return manager


@pytest.fixture
async def sheet_client(
    session_factory, sheet_projects: ProjectManager, monkeypatch
) -> AsyncIterator[httpx2.AsyncClient]:
    queue = GenerationQueue(session_factory=session_factory, project_manager=sheet_projects)
    await queue.acquire_or_renew_worker_lease(name="default", owner_id="worker-a", ttl_seconds=60)

    await configure_image_provider(session_factory, sheet_projects, PROJECT)

    use_project_manager(monkeypatch, sheet_projects)
    use_generation_queue(monkeypatch, queue)
    bind_session_factory(monkeypatch, session_factory)
    app = FastAPI()
    register_error_handlers(app)
    override_auth(app)
    app.include_router(version_routes.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.include_router(asset_views.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.include_router(asset_sheets.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.include_router(storyboard_batches.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as http:
        yield http


def _add_derivative(sheet_projects: ProjectManager, owner: str, derivative: str, description: str) -> None:
    def _mutate(project: dict) -> None:
        project["characters"][owner].setdefault("derivatives", {})[derivative] = {"description": description}

    sheet_projects.update_project(PROJECT, _mutate)


def _seed_pending_cast(sheet_projects: ProjectManager) -> None:
    sheet_projects.add_character(PROJECT, "Alice", "勇敢的少女")
    _add_derivative(sheet_projects, "Alice", "战损", "衣服破损")
    _add_derivative(sheet_projects, "Alice", "雨夜", "")


async def test_submit_returns_member_tasks_and_a_second_run_reports_them_generating(
    sheet_client: httpx2.AsyncClient, sheet_projects
) -> None:
    _seed_pending_cast(sheet_projects)
    url = f"/api/v1/projects/{PROJECT}/asset-sheets/batch"

    submitted = await sheet_client.post(url, json={"asset_type": "character"})

    assert submitted.status_code == 200
    members = {member["unit_id"]: member for member in submitted.json()["members"]}
    assert set(members) == {"character/Alice", "character/Alice/战损", "character/Alice/雨夜"}
    assert members["character/Alice"]["task_id"]
    assert members["character/Alice/战损"]["task_id"]
    assert members["character/Alice/雨夜"]["task_id"] is None
    assert members["character/Alice/雨夜"]["status"] == "blocked"

    preview = await sheet_client.post(f"{url}/preview", json={"asset_type": "character"})
    body = preview.json()
    assert body["targets"] == []
    assert [(item["unit_id"], item["reason"]) for item in body["skipped"]] == [
        ("character/Alice", "generating"),
        ("character/Alice/战损", "generating"),
        ("character/Alice/雨夜", "missing_description"),
    ]


@pytest.mark.parametrize("body", [{}, {"asset_type": "character", "episode_id": 1}])
async def test_a_batch_needs_exactly_one_scope(sheet_client: httpx2.AsyncClient, body: dict) -> None:
    response = await sheet_client.post(f"/api/v1/projects/{PROJECT}/asset-sheets/batch/preview", json=body)

    assert response.status_code == 422


async def test_an_unknown_episode_is_not_found(sheet_client: httpx2.AsyncClient) -> None:
    response = await sheet_client.post(f"/api/v1/projects/{PROJECT}/asset-sheets/batch/preview", json={"episode_id": 7})

    assert response.status_code == 404


async def test_regeneration_impact_of_an_unknown_asset_is_not_found(sheet_client: httpx2.AsyncClient) -> None:
    response = await sheet_client.get(f"/api/v1/projects/{PROJECT}/asset-sheets/scene/不存在/regeneration-impact")

    assert response.status_code == 404


async def test_status_reports_every_sheet_blocked_when_the_manifest_is_unreadable(
    sheet_client: httpx2.AsyncClient, sheet_projects
) -> None:
    _seed_pending_cast(sheet_projects)
    (sheet_projects.get_project_path(PROJECT) / MANIFEST_FILENAME).write_text("{", encoding="utf-8")

    response = await sheet_client.get(f"/api/v1/projects/{PROJECT}/asset-sheets/status")

    assert response.status_code == 200
    rows = {row["unit_id"]: (row["status"], row["description_missing"]) for row in response.json()["assets"]}
    assert rows == {
        "character/Alice": ("blocked", False),
        "character/Alice/战损": ("blocked", False),
        "character/Alice/雨夜": ("blocked", True),
    }


async def test_blocked_batch_keeps_host_paths_out_of_member_and_terminal_receipts(
    sheet_client: httpx2.AsyncClient, sheet_projects, monkeypatch
) -> None:
    from lib.artifacts.artifact_currency import ArtifactCurrencyResolver

    sheet_projects.add_character(PROJECT, "Alice", "少女")
    sheet_projects.update_project(
        PROJECT, lambda p: p["characters"]["Alice"].update(character_sheet="characters/Alice.png")
    )

    def unreadable(*_args, **_kwargs):
        raise PermissionError("C:/private/data/characters/Alice.png")

    monkeypatch.setattr(ArtifactCurrencyResolver, "compare", unreadable)
    response = await sheet_client.post(
        f"/api/v1/projects/{PROJECT}/asset-sheets/batch", json={"asset_type": "character"}
    )
    batch = response.json()["generation_batch"]
    assert batch["done"]
    assert batch["members"][0]["problem"]["code"] == "generation_artifact_state_unavailable"
    assert "C:/private" not in response.text


async def test_episode_sheet_selection_prices_each_call_and_never_adds_unchecked_owner(sheet_client, sheet_projects):
    _seed_pending_cast(sheet_projects)
    sheet_projects.add_character(PROJECT, "Bob", "医生")
    sheet_projects.add_character(PROJECT, "Carol", "未出场")
    sheet_projects.save_script(
        PROJECT,
        {
            "episode": 1,
            "title": "雨",
            "content_mode": "narration",
            "video_units": [
                {"unit_id": "E1U9", "text": "@[Alice/战损] 躲雨", "duration_seconds": 8},
                {"unit_id": "E1U2", "text": "@[Bob] 走向 @[Alice]", "duration_seconds": 8},
            ],
        },
        "episode_1.json",
    )
    status = await sheet_client.get(f"/api/v1/projects/{PROJECT}/asset-sheets/status?include=appearances")
    usage = {row["unit_id"]: row["appearances"] for row in status.json()["assets"]}
    assert usage["character/Alice/战损"] == [{"episode_id": 1, "shot_id": "E1U9", "storyboard": None}]
    assert [shot["shot_id"] for shot in usage["character/Alice"]] == ["E1U9", "E1U2"]
    assert usage["character/Carol"] == []

    url = f"/api/v1/projects/{PROJECT}/generation"
    body = {"scope": "batch", "action": "asset", "episode_id": 1}
    preview = (await sheet_client.post(f"{url}/estimate", json=body)).json()
    rows = {row["unit_id"]: row for row in preview["targets"]}
    assert set(rows) == {"character/Alice", "character/Alice/战损", "character/Bob"}
    assert rows["character/Alice"]["shots"] == ["E1U9", "E1U2"]
    assert rows["character/Alice/战损"]["depends_on"] == "character/Alice"
    assert rows["character/Alice/战损"]["shots"] == ["E1U9"]
    for row in rows.values():
        assert row["estimated_cost"]["CNY"] > 0
    assert preview["estimated_cost"] == {"CNY": sum(row["estimated_cost"]["CNY"] for row in rows.values())}
    body["unit_ids"] = ["character/Bob", "character/Alice/战损"]
    batch = (await sheet_client.post(f"{url}/submit", json=body)).json()["generation_batch"]
    assert {m["unit_id"]: m["receipt"] for m in batch["members"]} == {
        "character/Bob": "submitted",
        "character/Alice/战损": "blocked",
    }
    again = (await sheet_client.post(f"{url}/estimate", json=body)).json()
    assert not again["targets"]
    assert not again["estimated_cost"]
    assert {row["unit_id"]: row["shots"] for row in again["skipped"]} == {
        "character/Bob": ["E1U2"],
        "character/Alice/战损": ["E1U9"],
    }


async def test_keep_acknowledges_full_basis_for_selected_version(
    sheet_client, sheet_projects, tmp_path, telemetry_events
):
    from lib.artifacts.version_manager import VersionManager
    from server.services.tasks.formal_image_commit import asset_sheet_formal_image_callback

    pm = sheet_projects
    pm.add_character(PROJECT, "Alice", "白裙")
    root = pm.get_project_path(PROJECT)
    versions = VersionManager(root)
    path = "characters/Alice.png"
    commit = asset_sheet_formal_image_callback(
        asset_type="character",
        project_name=PROJECT,
        resource_id="Alice",
        sheet_path=path,
        prompt="白裙",
        versions=versions,
        task_id=None,
        basis=None,
        outcome_box=[],
        project_manager=pm,
    )
    staged = tmp_path / "staged.png"
    staged.write_bytes(b"image one")
    commit(staged, root / path, {})
    url = f"/api/v1/projects/{PROJECT}/asset-sheets"

    async def status():
        return (await sheet_client.get(f"{url}/status")).json()["assets"][0]

    original_basis = versions.get_version_metadata("characters", "Alice", 1, "artifact_image_basis")
    assert original_basis["inputs"]["asset"]["description"] == "白裙"
    pm.update_project(PROJECT, lambda p: p.update(style="watercolor"))
    style = await status()
    assert style["reasons"] == ["style_changed"]
    assert style["keep_token"]
    pm.update_project(PROJECT, lambda p: p["characters"]["Alice"].update(description="红裙"))
    body = {"unit_id": "character/Alice", "keep_token": (await status())["keep_token"]}
    telemetry._queue.clear()
    pm.update_project(PROJECT, lambda p: p["characters"]["Alice"].update(description="蓝裙"))
    assert (await sheet_client.post(f"{url}/keep", json=body)).status_code == 409
    changed = await status()
    assert changed["reasons"] == ["description_changed", "style_changed"]
    assert changed["previous_text"] == "白裙"
    assert changed["current_text"] == "蓝裙"
    body["keep_token"] = changed["keep_token"]
    (root / path).write_bytes(b"changed")
    assert (await sheet_client.post(f"{url}/keep", json=body)).status_code == 409
    assert not telemetry._queue
    (root / path).write_bytes(b"image one")
    assert (await sheet_client.post(f"{url}/keep", json=body)).status_code == 200
    assert telemetry_events("rework_performed") == [
        {
            "action": "basis_keep",
            "is_sample": False,
            "source": "webui",
            "resource_type": "characters",
            "project_hash": telemetry.anon_ref(PROJECT),
            "target_hash": telemetry.anon_ref("Alice"),
        }
    ]
    assert PROJECT not in str(telemetry._queue)
    assert "Alice" not in str(telemetry._queue)
    after = await status()
    assert after["status"] == "current"
    assert "keep_token" not in after
    assert (await status())["status"] == "current"
    assert (root / path).read_bytes() == b"image one"
    assert versions.get_current_version("characters", "Alice") == 1

    pm.update_project(PROJECT, lambda p: p["characters"]["Alice"].update(description="白裙"))
    staged.write_bytes(b"image two")
    commit(staged, root / path, {})
    pm.update_project(PROJECT, lambda p: p["characters"]["Alice"].update(description="蓝裙"))
    second = await status()
    assert second["status"] == "stale"
    assert second["keep_token"]
    assert (await sheet_client.post(f"{url}/keep", json=body)).status_code == 409
    restore = await sheet_client.post(f"/api/v1/projects/{PROJECT}/versions/characters/Alice/restore/1")
    assert restore.status_code == 200, restore.text
    assert (root / path).read_bytes() == b"image one"
    assert versions.get_version_metadata("characters", "Alice", 1, "artifact_image_basis") == original_basis
    restored = await status()
    assert restored["status"] == "current"
    assert "keep_token" not in restored
    pm.update_project(PROJECT, lambda p: p["characters"]["Alice"].update(description="绿裙"))
    assert (await status())["keep_token"]
    pm.update_project(PROJECT, lambda p: p["characters"]["Alice"].update(description=""))
    assert not (await status()).get("keep_token")


async def test_legacy_generated_sheet_without_basis_can_be_compared_but_not_kept(sheet_client, sheet_projects):
    from lib.artifacts.artifact_manifest import ArtifactKey
    from lib.artifacts.artifact_registration import register_current_artifact
    from lib.artifacts.version_manager import VersionManager

    pm = sheet_projects
    pm.add_character(PROJECT, "Alice", "白裙")
    root = pm.get_project_path(PROJECT)
    path = "characters/Alice.png"
    pm.update_project_character_sheet(PROJECT, "Alice", path)
    (root / path).write_bytes(b"legacy")
    VersionManager(root).add_version("characters", "Alice", "白裙", source_file=root / path)
    register_current_artifact(root, ArtifactKey.asset_sheet("character", "Alice"))
    pm.update_project(PROJECT, lambda p: p["characters"]["Alice"].update(description="红裙"))

    response = await sheet_client.get(f"/api/v1/projects/{PROJECT}/asset-sheets/status")
    row = response.json()["assets"][0]
    assert row["status"] == "stale"
    assert row["previous_text"] == "白裙"
    assert row["snapshot"]
    assert not row.get("keep_token")


async def test_malformed_script_leaves_appearances_unknown(sheet_client, sheet_projects):
    _seed_pending_cast(sheet_projects)
    sheet_projects.update_project(
        PROJECT,
        lambda project: project["episodes"].append(
            {"episode": 1, "title": "雨", "script_file": "scripts/episode_1.json"}
        ),
    )
    script = sheet_projects.get_project_path(PROJECT) / "scripts" / "episode_1.json"
    script.write_text('{"video_units": null}', encoding="utf-8")
    status = await sheet_client.get(f"/api/v1/projects/{PROJECT}/asset-sheets/status?include=appearances")
    assert status.json()["assets"][0]["appearances"] is None


@pytest.mark.parametrize(
    ("asset_type", "owner_name", "description"),
    [("character", "阿岚", "换上黑色重甲"), ("scene", "客厅", "从窗边拍门口")],
)
def test_keep_derivative_after_owner_sheet_changes(
    tmp_path, monkeypatch, bound_db_factory, asset_type, owner_name, description
):
    from server.services.admission.asset_sheet_batch import collect_asset_sheet_statuses
    from server.services.assets.asset_sheets import KeepAssetSheetRequest, keep_asset_sheet
    from tests.integration.server.derivative_sheet_support import (
        run_derivative_generation,
        seed_derivative_project,
        solid_png_bytes,
    )

    pm, root = seed_derivative_project(
        tmp_path, asset_type=asset_type, owner=owner_name, derivative="夜景", description=description
    )
    run_derivative_generation(pm, root, monkeypatch, asset_type=asset_type, owner=owner_name, derivative="夜景")

    def derivative():
        return collect_asset_sheet_statuses(pm, PROJECT)[1][1]

    owner = root / f"{asset_type}s/{owner_name}.png"
    owner.write_bytes(solid_png_bytes((15, 20, 25)))
    changed = derivative()
    assert changed["reasons"] == ("reference_changed",)
    assert changed["previous_text"] == changed["current_text"] == description
    request = KeepAssetSheetRequest(unit_id=changed["unit_id"], keep_token=changed["keep_token"])
    owner.write_bytes(solid_png_bytes((25, 30, 35)))
    assert not keep_asset_sheet(pm, PROJECT, request)
    assert keep_asset_sheet(pm, PROJECT, request.model_copy(update={"keep_token": derivative()["keep_token"]}))
    assert derivative()["status"] == "current"
    owner.unlink()
    assert not derivative().get("keep_token")


async def test_view_preview_queue_and_busy_lock(sheet_client, sheet_projects):
    from server.services.tasks.generation_context import ImageLaneRequest, resolve_generation_context
    from tests.integration.server.derivative_sheet_support import solid_png_bytes

    sheet_projects.add_character(PROJECT, "Alice", "hero")
    base = "/api/v1/projects/demo/characters/Alice/views"
    response = await sheet_client.post(base + "/generate-pack", json={})
    assert response.status_code == 400, response.text
    content = solid_png_bytes((22, 31, 42))
    sheet_projects.install_asset_sheet_bytes("character", PROJECT, "Alice", "characters/Alice.png", content)
    from lib.artifacts.artifact_activation import register_current_resource_artifact

    register_current_resource_artifact(
        sheet_projects.get_project_path(PROJECT), resource_type="characters", resource_id="Alice"
    )
    project = sheet_projects.load_project(PROJECT)
    context = await resolve_generation_context(
        PROJECT,
        None,
        project=project,
        project_path=sheet_projects.get_project_path(PROJECT),
        image=ImageLaneRequest(generation_type="i2i", asset=True),
    )
    assert context.image.resolution == "2K"
    preview = await sheet_client.post(base + "/preview", json={"slots": ["back", "side"]})
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert data["calls"] == 2
    assert len(data["prompts"]) == 2
    assert data["estimated_cost"]["CNY"] > 0
    single = await sheet_client.post(base + "/preview?slot=side", json={})
    assert single.json()["estimated_cost"]["CNY"] * 2 == pytest.approx(data["estimated_cost"]["CNY"])
    submitted = await sheet_client.post(base + "/generate-pack", json={"slots": ["side", "back"]})
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["task_id"], submitted.text
    busy = await sheet_client.post(base + "/side/upload", files={"file": ("side.png", content, "image/png")})
    assert busy.status_code == 409, busy.text


async def test_gemini_view_quotes_use_one_4k_pack_or_one_2k_angle(sheet_client, sheet_projects):
    from server.services.currency.upload_finalize import install_manual_asset_sheet_upload
    from tests.integration.server.derivative_sheet_support import solid_png_bytes

    sheet_projects.add_character(PROJECT, "Alice", "hero")
    install_manual_asset_sheet_upload(
        project_manager=sheet_projects,
        project_name=PROJECT,
        asset_type="character",
        name="Alice",
        sheet_path="characters/Alice.png",
        content=solid_png_bytes((77, 40, 80)),
        original_filename="sheet.png",
    )
    sheet_projects.update_project(
        PROJECT, lambda project: project.update(image_provider_i2i="gemini-aistudio/gemini-3.1-flash-image")
    )
    url = "/api/v1/projects/demo/characters/Alice/views/preview"
    pack = await sheet_client.post(url, json={})
    assert pack.status_code == 200, pack.text
    assert pack.json()["calls"] == 1
    assert pack.json()["mode"] == "grid_4k"
    assert pack.json()["resolution"] == "4K"
    assert pack.json()["estimated_cost"] == {"USD": 0.151}
    assert "2×2" in pack.json()["prompts"][0]
    single = await sheet_client.post(url + "?slot=back", json={})
    assert single.json()["mode"] == "per_slot"
    assert single.json()["resolution"] == "2K"
    assert single.json()["estimated_cost"] == {"USD": 0.101}
    assert "背对镜头" in single.json()["prompts"][0]
    single_via_slots = await sheet_client.post(url, json={"slots": ["back"], "overwrite_existing": True})
    assert single_via_slots.json()["calls"] == 1
    assert single_via_slots.json()["mode"] == "per_slot"
    assert single_via_slots.json()["resolution"] == "2K"
    assert single_via_slots.json()["estimated_cost"] == {"USD": 0.101}


async def test_agent_view_status_quote_and_durable_deduped_receipt(sheet_client, sheet_projects, tmp_path):
    from dataclasses import replace

    from lib.generation.generation_queue import get_generation_queue
    from server.services.currency.upload_finalize import install_manual_asset_sheet_upload
    from tests.integration.server.agent_tool_support import ToolHarness, run_declared_tool
    from tests.integration.server.derivative_sheet_support import solid_png_bytes

    sheet_projects.add_character(PROJECT, "Alice", "hero")
    _add_derivative(sheet_projects, "Alice", "礼服", "red")
    install_manual_asset_sheet_upload(
        project_manager=sheet_projects,
        project_name=PROJECT,
        asset_type="character",
        name="Alice",
        sheet_path="characters/Alice.png",
        content=solid_png_bytes((77, 40, 80)),
        original_filename="sheet.png",
    )
    ctx = ToolHarness(PROJECT, tmp_path, sheet_projects, queue=get_generation_queue())
    ctx.caller = replace(ctx.caller, source="mcp", batch_waiter=None)
    status = await run_declared_tool("get_asset_sheet_status", ctx, {})
    assert status.value
    assert len(status.value.assets) == 2
    for row in status.value.assets:
        assert {k: v["status"] for k, v in row["views"].items()} == {
            "closeup": "missing",
            "side": "missing",
            "back": "missing",
        }
    args = {"target": "asset_views", "unit_ids": ["character/Alice"]}
    quote = await run_declared_tool("estimate_generation", ctx, args)
    assert quote.value, quote
    assert quote.value["total_calls"] == 3
    sheet_projects.update_project(
        PROJECT, lambda project: project.update(image_provider_i2i="gemini-aistudio/gemini-3.1-flash-image")
    )
    pack = await run_declared_tool("estimate_generation", ctx, args)
    assert pack.value
    assert pack.value["total_calls"] == 1
    assert pack.value["estimated_cost"] == {"USD": 0.151}
    single = await run_declared_tool("estimate_generation", ctx, {**args, "slots": ["back"], "force": True})
    assert single.value
    assert single.value["estimated_cost"] == {"USD": 0.101}
    first = await run_declared_tool("submit_generation", ctx, args)
    assert first.value, first
    assert first.value.members[0].task_id
    repeat = await run_declared_tool("submit_generation", ctx, args)
    assert repeat.value
    assert repeat.value.members[0].deduped
    assert repeat.value.members[0].task_id == first.value.members[0].task_id
