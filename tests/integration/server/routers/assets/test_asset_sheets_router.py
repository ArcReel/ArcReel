"""资产图 HTTP 面：卡片状态、批量生成的预览与提交、单张重生的连带影响。

预览与提交使用真实项目、产物清单、队列与供应商配置；费用按测试数据库中的各通道单价计算。
"""

from collections import deque
from collections.abc import AsyncIterator
from pathlib import Path

import httpx2
import pytest
from fastapi import FastAPI

from lib.artifacts.artifact_manifest import MANIFEST_FILENAME
from lib.custom_provider import make_provider_id
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.generation.generation_queue import GenerationQueue
from lib.project.project_manager import ProjectManager
from lib.telemetry.client import telemetry
from server.http.error_handlers import register_error_handlers
from server.routers.assets import asset_sheets
from server.routers.generation import storyboard_batches
from server.routers.projects import versions as version_routes
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.fakes import bind_session_factory, use_generation_queue, use_project_manager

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

    async with session_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="Images",
            discovery_format="openai",
            base_url="https://api.example.com",
            api_key="test",
            models=[
                {
                    "model_id": "text-image",
                    "display_name": "Text image",
                    "endpoint": "openai-images-generations",
                    "entry_binding": "alibaba/wan2.7-image",
                },
                {
                    "model_id": "edit-image",
                    "display_name": "Edit image",
                    "endpoint": "openai-images-edits",
                    "entry_binding": "alibaba/wan2.7-image",
                    "multiplier": 2.0,
                },
            ],
        )
        provider_id = make_provider_id(provider.id)
        await session.commit()
    sheet_projects.update_project(
        PROJECT,
        lambda project: project.update(
            {
                "image_provider_t2i": f"{provider_id}/text-image",
                "image_provider_i2i": f"{provider_id}/edit-image",
            }
        ),
    )

    use_project_manager(monkeypatch, sheet_projects)
    use_generation_queue(monkeypatch, queue)
    bind_session_factory(monkeypatch, session_factory)
    app = FastAPI()
    register_error_handlers(app)
    override_auth(app)
    app.include_router(version_routes.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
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
    sheet_projects.add_episode(PROJECT, 1, "雨", "scripts/episode_1.json")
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
    assert preview["estimated_cost"] == {
        currency: sum(row["estimated_cost"][currency] for row in rows.values())
        for currency in rows["character/Bob"]["estimated_cost"]
    }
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


async def test_keep_acknowledges_full_basis_for_selected_version(sheet_client, sheet_projects, tmp_path, monkeypatch):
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
    monkeypatch.setattr(telemetry, "_enabled", True)
    monkeypatch.setattr(telemetry, "_queue", deque())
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
    assert [e["properties"] for e in telemetry._queue if e["event"] == "rework_performed"] == [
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
    sheet_projects.add_episode(PROJECT, 1, "雨", "scripts/episode_1.json")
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
