"""宫格图路由集成测试：真实 ProjectManager + 真实 SQLite GenerationQueue + 真实 GridManager。"""

import asyncio
import json
import traceback
from collections import deque
from functools import partial
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import FastAPI, UploadFile
from fastapi.testclient import TestClient
from PIL import Image

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver, register_current_resource_artifact
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactStatus, ProjectArtifactManifestAdapter
from lib.artifacts.version_manager import VersionManager
from lib.generation.generation_queue import GenerationQueue
from lib.i18n import _ as i18n_message
from lib.project.project_change_hints import register_project_change_batch_listener
from lib.project.project_manager import ProjectManager
from lib.project.project_trash import list_records
from lib.script.grid.grid_manager import GridManager
from lib.script.grid.models import GridGeneration
from lib.telemetry.client import telemetry
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.generation import grids
from server.routers.projects import versions as versions_router
from server.services.currency.upload_finalize import UPLOAD_VERSION_SOURCE
from server.services.project.project_events import ProjectChange
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import image_bytes
from tests.fakes import use_project_manager
from tests.integration.server.routers.upload_support import cancel_while_staging, upload_image_bytes


def _narration_script(count: int = 4) -> dict:
    return {
        "episode": 1,
        "content_mode": "narration",
        "segments": [
            {
                "segment_id": f"E1S{i:02d}",
                "episode": 1,
                "duration_seconds": 4,
                "novel_text": "text",
                "characters_in_segment": [],
                "scenes": [],
                "props": [],
                "image_prompt": f"scene{i}",
                "video_prompt": f"action{i}",
                "generated_assets": {"storyboard_image": None, "video_clip": None, "status": "pending"},
            }
            for i in range(1, count + 1)
        ],
    }


_png_bytes = partial(upload_image_bytes, "PNG", size=(64, 64), color=(1, 2, 3))


def _setup_grid_env(
    monkeypatch,
    tmp_path: Path,
    bound_db_factory,
    *,
    project_name: str = "demo",
    content_mode: str = "narration",
    generation_mode: str = "storyboard",
    aspect_ratio: str = "9:16",
    style: str = "anime",
    style_description: str = "赛璐璐平涂，高对比描边",
    characters: dict | None = None,
    script: dict | None = None,
    episodes: list[dict] | None = None,
    include_versions: bool = False,
    include_estimates: bool = False,
    **extra_patches,
) -> tuple[ProjectManager, Path, GenerationQueue, TestClient]:
    pm = ProjectManager(tmp_path / "projects")
    project_path = pm.create_project(project_name)
    extras: dict = {
        "style_description": style_description,
        "generation_mode": generation_mode,
    }
    pm.create_project_metadata(project_name, "Demo", style, content_mode, aspect_ratio=aspect_ratio, extras=extras)
    script_payload = _narration_script() if script is None else script
    (project_path / "scripts").mkdir(parents=True, exist_ok=True)
    (project_path / "scripts" / "episode_1.json").write_text(
        json.dumps(script_payload, ensure_ascii=False), encoding="utf-8"
    )
    meta = pm.load_project(project_name)
    if characters is not None:
        meta["characters"] = characters
    meta["episodes"] = episodes if episodes is not None else [{"episode": 1, "script_file": "episode_1.json"}]
    pm.save_project(project_name, meta)

    queue = GenerationQueue(session_factory=bound_db_factory, project_manager=pm)
    use_project_manager(monkeypatch, pm)
    monkeypatch.setattr(grids, "get_generation_queue", lambda: queue)
    for name, value in extra_patches.items():
        monkeypatch.setattr(grids, name, value)

    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(grids.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    if include_estimates:
        from server.routers.generation import storyboard_batches

        app.include_router(storyboard_batches.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
        monkeypatch.setattr(storyboard_batches, "get_generation_queue", lambda: queue)
    if include_versions:
        app.include_router(versions_router.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    register_error_handlers(app)
    client = TestClient(app, raise_server_exceptions=False)
    return pm, project_path, queue, client


def _list_tasks(queue: GenerationQueue) -> list[dict]:
    return asyncio.run(queue.list_tasks())["items"]


def _get_task(queue: GenerationQueue, task_id: str) -> dict:
    task = asyncio.run(queue.get_task(task_id))
    assert task is not None, task_id
    return task


def _enqueue_active_grid_task(queue: GenerationQueue, project_name: str, grid_id: str) -> dict:
    return asyncio.run(
        queue.enqueue_task(
            project_name=project_name,
            task_type="grid",
            media_type="image",
            resource_id=grid_id,
            script_file="episode_1.json",
            payload={"grid_id": grid_id},
        )
    )


def _create_grid(
    project_path: Path,
    *,
    scene_ids: list[str] | None = None,
    status: str = "completed",
    error_message: str | None = None,
    with_image: bool = True,
    video_aspect_ratio: str | None = "9:16",
    provider: str = "p",
    model: str = "m",
    split_at: str | None = None,
) -> GridGeneration:
    grid = GridGeneration.create(
        episode=1,
        script_file="episode_1.json",
        scene_ids=scene_ids or ["E1S01", "E1S02", "E1S03", "E1S04"],
        rows=2,
        cols=2,
        grid_size="grid_4",
        provider=provider,
        model=model,
        video_aspect_ratio="9:16",
    )
    grid.video_aspect_ratio = video_aspect_ratio
    grid.status = status
    grid.error_message = error_message
    grid.split_at = split_at
    if status == "completed" or with_image:
        grid.grid_image_path = f"grids/{grid.id}.png"
    if with_image:
        (project_path / "grids").mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (100, 100)).save(project_path / "grids" / f"{grid.id}.png")
    GridManager(project_path).save(grid)
    return grid


@pytest.mark.parametrize(
    ("content_mode", "generation_mode", "expect_detail"),
    [
        ("narration", "reference_video", "video_route_is_reference_video"),
        ("ad", "storyboard", None),
    ],
)
def test_grid_routes_rejected_for_reference_video_or_ad_project(
    monkeypatch, tmp_path, bound_db_factory, content_mode, generation_mode, expect_detail
):
    _, project_path, queue, client = _setup_grid_env(
        monkeypatch,
        tmp_path,
        bound_db_factory,
        content_mode=content_mode,
        generation_mode=generation_mode,
    )
    grid = _create_grid(project_path)
    with client:
        gen_resp = client.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})
        regen_resp = client.post(f"/api/v1/projects/demo/grids/{grid.id}/regenerate")
        split_resp = client.post(f"/api/v1/projects/demo/grids/{grid.id}/split")
        upload_resp = client.post(
            f"/api/v1/projects/demo/grids/{grid.id}/upload",
            files={"file": ("a.png", _png_bytes(), "image/png")},
        )

    for resp in (gen_resp, regen_resp, split_resp, upload_resp):
        assert resp.status_code == 400, resp.text
        if expect_detail is not None:
            assert resp.json()["detail"] == i18n_message(expect_detail)
    assert _list_tasks(queue) == []


def test_grid_not_found_returns_404_with_zero_tasks(monkeypatch, tmp_path, bound_db_factory):
    _, _, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    path = "/api/v1/projects/demo/grids/grid-missing"
    with client:
        for response in (client.get(path), client.post(f"{path}/regenerate"), client.post(f"{path}/split")):
            assert response.status_code == 404, response.text
    assert _list_tasks(queue) == []


def test_grid_routes_reject_invalid_project_name(monkeypatch, tmp_path, bound_db_factory):
    _, _, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    path = "/api/v1/projects/bad_name"
    with client:
        for response in (
            client.post(f"{path}/generate/grid/1", json={"script_file": "episode_1.json"}),
            client.get(f"{path}/grids"),
            client.get(f"{path}/grids/grid-123"),
            client.post(f"{path}/grids/grid-123/regenerate"),
        ):
            assert response.status_code == 400, response.text
    assert _list_tasks(queue) == []


def test_grid_routes_corrupted_project_maps_to_500_not_invalid_name(monkeypatch, tmp_path, bound_db_factory):
    _, project_path, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    (project_path / "project.json").write_text("{corrupted json", encoding="utf-8")
    with client:
        for response in (
            client.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"}),
            client.post("/api/v1/projects/demo/grids/grid-123/regenerate"),
        ):
            assert response.status_code == 500, response.text
            assert "非法项目名称" not in response.text
    assert _list_tasks(queue) == []


@pytest.mark.parametrize(
    ("episode_path", "episodes", "characters", "script_mutator", "scene_ids", "expected_status", "expected_detail"),
    [
        (
            1,
            [],
            None,
            None,
            None,
            400,
            i18n_message("invalid_script_file", name="「未命名集」的剧本"),
        ),
        (
            2,
            [{"episode": 1, "script_file": "scripts/episode_1.json"}],
            None,
            None,
            None,
            400,
            i18n_message("invalid_script_file", name="「第 1 集」的剧本"),
        ),
        (
            1,
            None,
            None,
            lambda s: s["segments"][2].__setitem__("image_prompt", None),
            None,
            409,
            i18n_message("script_prompt_pending", segment_id="第 1 集 · S03"),
        ),
        (
            1,
            None,
            None,
            lambda s: s["segments"][2].__setitem__("scenes", ["未登记的场景"]),
            None,
            400,
            i18n_message("reference_asset_unregistered", missing_text="未登记的场景"),
        ),
        (
            1,
            None,
            {"Alice": {"reference_image": "characters/a.png"}},
            lambda s: s["segments"][1].__setitem__("characters_in_segment", ["Alice"]),
            None,
            400,
            i18n_message("reference_asset_missing", missing_text="character: Alice"),
        ),
        (
            1,
            None,
            None,
            None,
            ["E1S01", "E9S99"],
            400,
            i18n_message("segment_not_found", id="未命名集 · S99"),
        ),
    ],
    ids=[
        "unbound-script",
        "mismatched-episode",
        "pending-prompt",
        "unregistered-reference",
        "sheetless-character",
        "unknown-scene",
    ],
)
def test_generate_grid_rejections_before_enqueue_leave_zero_tasks_and_no_grids(
    monkeypatch,
    tmp_path,
    bound_db_factory,
    episode_path,
    episodes,
    characters,
    script_mutator,
    scene_ids,
    expected_status,
    expected_detail,
):
    script = _narration_script()
    if script_mutator is not None:
        script_mutator(script)
    _, project_path, queue, client = _setup_grid_env(
        monkeypatch,
        tmp_path,
        bound_db_factory,
        characters=characters,
        script=script,
        episodes=episodes,
    )
    payload: dict = {"script_file": "episode_1.json"}
    if scene_ids is not None:
        payload["scene_ids"] = scene_ids

    with client:
        resp = client.post(f"/api/v1/projects/demo/generate/grid/{episode_path}", json=payload)

    assert resp.status_code == expected_status, resp.text
    assert resp.json()["detail"] == expected_detail
    assert _list_tasks(queue) == []
    assert GridManager(project_path).list_all() == []


def test_generate_grid_rejects_a_script_of_the_other_route(monkeypatch, tmp_path, bound_db_factory):
    _, project_path, queue, client = _setup_grid_env(
        monkeypatch,
        tmp_path,
        bound_db_factory,
        script={"episode": 1, "content_mode": "narration", "video_units": []},
    )
    with client:
        resp = client.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})

    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"] == i18n_message("grid_script_route_mismatch")
    assert _list_tasks(queue) == []
    assert GridManager(project_path).list_all() == []


def _generate_with_gate(monkeypatch, tmp_path, bound_db_factory, *, scene_count: int, allow_large_grid: bool):
    async def _gate(_project):
        return allow_large_grid

    _, _, queue, client = _setup_grid_env(
        monkeypatch,
        tmp_path,
        bound_db_factory,
        script=_narration_script(scene_count),
        resolve_large_grid_allowed=_gate,
    )
    with client:
        resp = client.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["deduped"] is False
    tasks = [_get_task(queue, task_id) for task_id in body["task_ids"]]
    assert len(_list_tasks(queue)) == len(body["grid_ids"]) == len(body["task_ids"])
    return body, tasks


@pytest.mark.parametrize("scene_count", [5, 6, 10, 17, 30])
def test_generate_grid_caps_at_9_without_4k_and_maps_each_grid_to_sqlite_task(
    monkeypatch, tmp_path, bound_db_factory, scene_count
):
    body, tasks = _generate_with_gate(
        monkeypatch, tmp_path, bound_db_factory, scene_count=scene_count, allow_large_grid=False
    )
    payloads = [t["payload"] for t in tasks]
    if scene_count in (5, 6):
        assert len(payloads) == 1
        assert payloads[0]["grid_size"] == "grid_9"
        assert (payloads[0]["rows"], payloads[0]["cols"]) == (3, 3)
    else:
        assert all(p["grid_size"] in {"grid_4", "grid_9"} for p in payloads)
        assert all(p["rows"] * p["cols"] <= 9 for p in payloads)
    assert sum(len(p["scene_ids"]) for p in payloads) == scene_count

    expected_by_grid = {task["resource_id"]: task["task_id"] for task in tasks}
    assert body["task_ids_by_grid"] == expected_by_grid
    assert body["grid_ids"] == [task["resource_id"] for task in tasks]
    assert body["task_ids"] == [task["task_id"] for task in tasks]


def test_generate_grid_resubmitted_while_in_flight_reuses_pending_grid_and_dedups(
    monkeypatch, tmp_path, bound_db_factory
):
    _, project_path, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    with client:
        payload = {"script_file": "episode_1.json", "scene_ids": ["E1S01", "E1S03"]}
        first = client.post("/api/v1/projects/demo/generate/grid/1", json=payload)
        second = client.post(
            "/api/v1/projects/demo/generate/grid/1",
            json=payload,
        )

    assert first.status_code == second.status_code == 200, second.text
    assert first.json()["deduped"] is False
    assert second.json()["deduped"] is True
    assert second.json()["grid_ids"] == first.json()["grid_ids"]
    assert second.json()["task_ids"] == first.json()["task_ids"]
    assert len(_list_tasks(queue)) == 1
    [grid] = GridManager(project_path).list_all()
    assert [grid.id] == first.json()["grid_ids"]
    assert grid.scene_ids == ["E1S01", "E1S03"]


def test_generate_grid_refuses_a_batch_overlapping_another_in_flight_grid(monkeypatch, tmp_path, bound_db_factory):
    _, project_path, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    other = _create_grid(project_path, scene_ids=["E1S03", "E1S04"], status="pending", with_image=False)
    _enqueue_active_grid_task(queue, "demo", other.id)
    before_tasks = _list_tasks(queue)

    with client:
        resp = client.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})

    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == i18n_message("grid_generation_in_progress", grid_id=other.id)
    assert _list_tasks(queue) == before_tasks


def _setup_grid_with_character(
    monkeypatch, tmp_path, bound_db_factory, *, image_model=None, scene_count=4, **extra_patches
):
    script = _narration_script(scene_count)
    for item in script["segments"]:
        item["characters_in_segment"] = ["小林"]
        if image_model:
            item["image_model"] = image_model
    pm, project_path, queue, client = _setup_grid_env(
        monkeypatch,
        tmp_path,
        bound_db_factory,
        characters={"小林": {"description": "林", "character_sheet": "characters/lin.png"}},
        script=script,
        **extra_patches,
    )
    (project_path / "characters").mkdir(exist_ok=True)
    (project_path / "characters" / "lin.png").write_bytes(image_bytes())
    assert register_current_resource_artifact(project_path, resource_type="characters", resource_id="小林")
    return pm, project_path, queue, client


@pytest.mark.parametrize(("large_i2i", "expected_sizes"), [(False, [9, 1]), (True, [10])])
def test_grid_capability_uses_image_to_image_capacity_with_references(
    monkeypatch, tmp_path, bound_db_factory, large_i2i, expected_sizes
):
    async def gate(_project, *, bucket="t2i"):
        return large_i2i if bucket == "i2i" else not large_i2i

    _, _, _, client = _setup_grid_with_character(
        monkeypatch, tmp_path, bound_db_factory, scene_count=10, resolve_large_grid_allowed=gate
    )
    with client:
        response = client.get("/api/v1/projects/demo/grid-capability?episode=1&script_file=episode_1.json")
    assert response.status_code == 200, response.text
    assert [len(chunk["scene_ids"]) for chunk in response.json()["reference_inputs"]] == expected_sizes


@pytest.mark.parametrize("limit", [0, 1])
def test_grid_capability_reports_real_chunk_counts_and_overflow(monkeypatch, tmp_path, bound_db_factory, limit):
    async def image_limit(*_args):
        return limit, "local"

    _, _, _, client = _setup_grid_with_character(
        monkeypatch, tmp_path, bound_db_factory, reference_image_limit=image_limit
    )
    with client:
        response = client.get("/api/v1/projects/demo/grid-capability?episode=1&script_file=episode_1.json")
    assert response.status_code == 200, response.text
    chunks = response.json()["reference_inputs"]
    ids = ["E1S01", "E1S02", "E1S03", "E1S04"]
    assert [chunk["scene_ids"] for chunk in chunks] == ([[key] for key in ids] if limit == 0 else [ids])
    for chunk in chunks:
        assert (chunk["count"], chunk["limit"]) == (1, limit)
        if limit == 0:
            assert "小林" in chunk["message"]
        else:
            assert not chunk.get("message")


def test_list_and_get_grid_success_and_sanitize_traceback(monkeypatch, tmp_path, bound_db_factory):
    _, project_path, _, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    secret = "sk-router-secret-123456789"
    host_path = "/Users/alice/secret-host/grids_worker.py"
    try:
        raise RuntimeError(f"upstream failed at {host_path} with api_key={secret}")
    except RuntimeError:
        raw_traceback = traceback.format_exc()
    grid = _create_grid(project_path, status="failed", error_message=raw_traceback, with_image=False)

    with client:
        listed = client.get("/api/v1/projects/demo/grids")
        detail = client.get(f"/api/v1/projects/demo/grids/{grid.id}")

    assert listed.status_code == detail.status_code == 200
    assert len(listed.json()) == 1
    assert listed.json()[0]["id"] == detail.json()["id"] == grid.id
    for payload in (listed.json()[0], detail.json()):
        error_message = payload["error_message"]
        assert isinstance(error_message, str)
        assert error_message
        assert "Traceback" not in error_message
        assert 'File "' not in error_message
        assert __file__ not in error_message
        assert host_path not in error_message
        assert secret not in error_message
        assert "upstream failed" in error_message
        assert "••••" in error_message


@pytest.mark.parametrize(
    ("episodes", "script_mutator", "expected_status", "expected_error"),
    [
        ([], None, 400, {"detail": i18n_message("invalid_script_file", name="「未命名集」的剧本")}),
        (
            None,
            lambda s: s["segments"][0].__setitem__("image_prompt", None),
            409,
            {"detail": i18n_message("script_prompt_pending", segment_id="第 1 集 · S01")},
        ),
        (
            None,
            lambda s: s["segments"][0].__setitem__("props", ["未登记的道具"]),
            400,
            {"detail": i18n_message("reference_asset_unregistered", missing_text="未登记的道具")},
        ),
        (
            None,
            lambda s: s["segments"][1].__setitem__("image_model", "openai/gpt-image-2"),
            400,
            {
                "detail": i18n_message("grid_image_model_mismatch"),
                "diagnostic": {"code": "grid_image_model_mismatch", "params": {}},
            },
        ),
    ],
    ids=["unbound-script", "pending-prompt", "unregistered-prop", "mixed-models"],
)
def test_regenerate_grid_rejections_leave_record_and_queue_unchanged(
    monkeypatch, tmp_path, bound_db_factory, episodes, script_mutator, expected_status, expected_error
):
    script = _narration_script()
    if script_mutator is not None:
        script_mutator(script)
    _, project_path, queue, client = _setup_grid_env(
        monkeypatch, tmp_path, bound_db_factory, script=script, episodes=episodes
    )
    grid = _create_grid(
        project_path,
        status="failed",
        error_message="boom",
        with_image=False,
        provider="stale-provider",
        model="stale-model",
    )

    with client:
        resp = client.post(f"/api/v1/projects/demo/grids/{grid.id}/regenerate")

    assert resp.status_code == expected_status, resp.text
    assert resp.json() == expected_error
    assert _list_tasks(queue) == []
    assert GridManager(project_path).get(grid.id) == grid


@pytest.mark.parametrize("limit", [0, 1])
def test_regenerate_grid_checks_selected_model_references_before_reset(monkeypatch, tmp_path, bound_db_factory, limit):
    from server.services.admission import image_references

    async def image_limit(_name, project, _path):
        return (limit, "selected") if project.get("image_provider_i2i") == "openai/gpt-image-2" else (5, "default")

    async def uses_external_url(project):
        return project.get("image_provider_i2i") == "openai/gpt-image-2"

    monkeypatch.setattr(image_references, "i2i_uses_external_image_url", uses_external_url)
    _, path, queue, client = _setup_grid_with_character(
        monkeypatch, tmp_path, bound_db_factory, image_model="openai/gpt-image-2", reference_image_limit=image_limit
    )
    grid = _create_grid(path)
    with client:
        resp = client.post(f"/api/v1/projects/demo/grids/{grid.id}/regenerate")

    if limit == 0:
        assert resp.status_code == 400
        assert "selected" in resp.json()["detail"]
    else:
        assert resp.status_code == 422
        assert resp.json()["detail"] == i18n_message("external_image_supply_unavailable")
    assert _list_tasks(queue) == []
    assert GridManager(path).get(grid.id) == grid


def test_regenerate_grid_success_and_orphan_replacement(monkeypatch, tmp_path, bound_db_factory):
    _, project_path, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    failed = _create_grid(
        project_path,
        status="failed",
        error_message="boom",
        with_image=False,
        provider="stale-provider",
        model="stale-model",
    )
    orphan = _create_grid(project_path, status="generating", with_image=False, provider="", model="")

    with client:
        regen = client.post(f"/api/v1/projects/demo/grids/{failed.id}/regenerate")
        orphan_regen = client.post(f"/api/v1/projects/demo/grids/{orphan.id}/regenerate")
        split_after_regen = client.post(f"/api/v1/projects/demo/grids/{orphan.id}/split")

    assert regen.status_code == 200, regen.text
    body = regen.json()
    assert body["success"] is True
    assert body["deduped"] is False
    task = _get_task(queue, body["task_id"])
    assert task["resource_id"] == failed.id

    saved = GridManager(project_path).get(failed.id)
    assert saved is not None
    assert saved.status == "pending"
    assert saved.error_message is None
    assert saved.provider == ""

    assert orphan_regen.status_code == 200, orphan_regen.text
    assert split_after_regen.status_code == 409, split_after_regen.text
    orphan_task = _get_task(queue, orphan_regen.json()["task_id"])
    assert orphan_task["resource_id"] == orphan.id


def test_upload_grid_image_normalizes_versions_and_refreshes_aspect_ratio(monkeypatch, tmp_path, bound_db_factory):
    _, project_path, _, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    grid = _create_grid(
        project_path,
        status="failed",
        error_message="boom",
        split_at="2026-01-01T00:00:00+00:00",
        video_aspect_ratio="16:9",
    )
    monkeypatch.setattr(
        "server.services.tasks.generation_tasks.emit_generation_success_batch",
        lambda **kw: {f"grids/{grid.id}.png": 123},
    )

    with client:
        resp = client.post(
            f"/api/v1/projects/demo/grids/{grid.id}/upload",
            files={"file": ("photo.jpg", upload_image_bytes("JPEG", size=(64, 64), color=(9, 9, 9)), "image/jpeg")},
        )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is True
    assert body["path"] == f"grids/{grid.id}.png"
    assert body["asset_fingerprints"] == {f"grids/{grid.id}.png": 123}

    with Image.open(BytesIO((project_path / "grids" / f"{grid.id}.png").read_bytes())) as img:
        assert img.format == "PNG"

    versions = VersionManager(project_path).get_versions("grids", grid.id)
    assert len(versions["versions"]) >= 2

    saved = GridManager(project_path).get(grid.id)
    assert saved is not None
    assert saved.status == "completed"
    assert saved.error_message is None
    assert saved.split_at is None
    assert saved.grid_image_path == f"grids/{grid.id}.png"
    assert saved.video_aspect_ratio == "9:16"


def test_restoring_an_uploaded_grid_version_preserves_its_manifest_claim(monkeypatch, tmp_path, bound_db_factory):
    _, project_path, _, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory, include_versions=True)
    grid = _create_grid(project_path)
    monkeypatch.setattr("server.services.tasks.generation_tasks.emit_generation_success_batch", lambda **_kwargs: {})

    with client:
        first = client.post(
            f"/api/v1/projects/demo/grids/{grid.id}/upload",
            files={"file": ("first.png", BytesIO(_png_bytes(color=(10, 20, 30))), "image/png")},
        )
        second = client.post(
            f"/api/v1/projects/demo/grids/{grid.id}/upload",
            files={"file": ("second.png", BytesIO(_png_bytes(color=(40, 50, 60))), "image/png")},
        )
        assert first.status_code == second.status_code == 200

        uploaded = [
            record
            for record in VersionManager(project_path).get_versions("grids", grid.id)["versions"]
            if record.get("source") == UPLOAD_VERSION_SOURCE
        ]
        assert len(uploaded) == 2
        assert "artifact_image_basis" in uploaded[0], uploaded[0]
        restored = client.post(f"/api/v1/projects/demo/versions/grids/{grid.id}/restore/{uploaded[0]['version']}")
        assert restored.status_code == 200, restored.text

    with Image.open(project_path / "grids" / f"{grid.id}.png") as restored_image:
        assert restored_image.getpixel((0, 0)) == (10, 20, 30)
    comparison = ArtifactCurrencyResolver(project_path).compare(
        ArtifactKey.episode_grid(1, grid.id),
        artifact_path=f"grids/{grid.id}.png",
    )
    assert comparison.status is ArtifactStatus.CURRENT


def test_upload_grid_image_registration_failure_restores_file_version_and_record(
    monkeypatch, tmp_path, bound_db_factory
):
    _, project_path, _, client = _setup_grid_env(
        monkeypatch,
        tmp_path,
        bound_db_factory,
        register_current_resource_artifact=lambda *_a, **_kw: (_ for _ in ()).throw(
            RuntimeError("manifest commit failed")
        ),
    )
    grid = _create_grid(project_path, split_at="2026-01-01T00:00:00+00:00")
    target = project_path / "grids" / f"{grid.id}.png"
    old_bytes = target.read_bytes()
    versions = VersionManager(project_path)
    versions.add_version("grids", grid.id, "old", source_file=target)
    versions_before = versions.get_versions("grids", grid.id)
    record = project_path / "grids" / f"{grid.id}.json"
    record_bytes = record.read_bytes()

    with client:
        resp = client.post(
            f"/api/v1/projects/demo/grids/{grid.id}/upload",
            files={"file": ("replacement.png", _png_bytes(color=(200, 1, 2)), "image/png")},
        )

    assert resp.status_code == 500
    assert target.read_bytes() == old_bytes
    assert versions.get_versions("grids", grid.id) == versions_before
    assert record.read_bytes() == record_bytes


def test_upload_grid_image_validation_conflict_and_orphan_recovery(monkeypatch, tmp_path, bound_db_factory):
    _, project_path, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    valid_grid = _create_grid(project_path)
    before_valid = (project_path / "grids" / f"{valid_grid.id}.png").read_bytes()

    active_grid = _create_grid(project_path, status="pending")
    _enqueue_active_grid_task(queue, "demo", active_grid.id)
    before_active = (project_path / "grids" / f"{active_grid.id}.png").read_bytes()

    orphan_grid = _create_grid(project_path, status="pending")
    monkeypatch.setattr("server.services.tasks.generation_tasks.emit_generation_success_batch", lambda **kw: {})

    with client:
        bad = client.post(
            f"/api/v1/projects/demo/grids/{valid_grid.id}/upload",
            files={"file": ("bad.png", b"not-an-image", "image/png")},
        )
        conflict = client.post(
            f"/api/v1/projects/demo/grids/{active_grid.id}/upload",
            files={"file": ("a.png", _png_bytes(), "image/png")},
        )
        recovered = client.post(
            f"/api/v1/projects/demo/grids/{orphan_grid.id}/upload",
            files={"file": ("a.png", _png_bytes(), "image/png")},
        )

    assert bad.status_code == 400
    assert bad.json()["detail"] == i18n_message("invalid_image_file")
    assert (project_path / "grids" / f"{valid_grid.id}.png").read_bytes() == before_valid

    assert conflict.status_code == 409
    assert (project_path / "grids" / f"{active_grid.id}.png").read_bytes() == before_active

    assert recovered.status_code == 200, recovered.text
    saved = GridManager(project_path).get(orphan_grid.id)
    assert saved is not None
    assert saved.status == "completed"


async def test_upload_grid_image_cancelled_while_staging_leaves_no_staged_file(monkeypatch, tmp_path, bound_db_factory):
    _, project_path, _, _ = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    grid = _create_grid(project_path)
    grids_dir = project_path / "grids"
    before = set(grids_dir.iterdir())
    content = _png_bytes()
    await cancel_while_staging(
        monkeypatch,
        grids,
        grids.upload_grid_image(
            project_name="demo",
            grid_id=grid.id,
            user=CurrentUserInfo(id="default", sub="testuser", role="admin"),
            _t=lambda key, **_kwargs: key,
            file=UploadFile(file=BytesIO(content), filename="photo.png", size=len(content)),
        ),
    )

    assert set(grids_dir.iterdir()) == before


def test_split_requires_the_reviewed_composite_when_a_digest_is_supplied(monkeypatch, tmp_path, bound_db_factory):
    _, project, _, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    grid = _create_grid(project)
    url = f"/api/v1/projects/demo/grids/{grid.id}"
    existing = project / "storyboards" / "scene_E1S01.png"
    original = _png_bytes()
    existing.write_bytes(original)
    versions = VersionManager(project)

    with client:
        reviewed = client.get(f"{url}/preview")
        assert reviewed.status_code == 200
        upload = client.post(f"{url}/upload", files={"file": ("new.png", _png_bytes(color=(40, 50, 60)), "image/png")})
        assert upload.status_code == 200
        stale = client.post(f"{url}/split", json={"expected_sha256": reviewed.headers["X-ArcReel-SHA256"]})
        assert stale.status_code == 409
        assert stale.json()["detail"] == i18n_message("grid_image_changed")
        assert existing.read_bytes() == original
        assert not versions.get_versions("storyboards", "E1S01")["versions"]
        assert client.get(url).json()["split_at"] is None

        latest = client.get(f"{url}/preview")
        assert latest.content != reviewed.content
        result = client.post(f"{url}/split", json={"expected_sha256": latest.headers["X-ArcReel-SHA256"]})
        assert result.status_code == 200, result.text
        assert result.json()["updated_scene_ids"] == grid.scene_ids
        with Image.open(existing) as image:
            assert image.getpixel((0, 0)) == (40, 50, 60)


def test_reviewed_split_only_consumes_the_current_unsplit_grid_once(
    monkeypatch, tmp_path, bound_db_factory, telemetry_events
):
    _, project, _, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    grid = _create_grid(project)
    url = f"/api/v1/projects/demo/grids/{grid.id}"
    image = {"file": ("grid.png", _png_bytes(), "image/png")}
    versions = VersionManager(project)
    with client:
        assert client.post(f"{url}/upload", files=image).is_success
        reviewed = {"expected_sha256": client.get(f"{url}/preview").headers["X-ArcReel-SHA256"]}
        assert client.post(f"{url}/split", json={**reviewed, "scene_ids": ["E1S01"]}).status_code == 422
        assert client.post(f"{url}/split", json=reviewed).json()["updated_scene_ids"] == grid.scene_ids
        assert client.get("/api/v1/projects/demo/grids?review_episode=1").json() == []
        before = versions.get_versions("storyboards", "E1S01")
        assert client.post(f"{url}/split", json=reviewed).status_code == 409
        assert versions.get_versions("storyboards", "E1S01") == before
        [event] = telemetry_events("rework_performed")
        assert (event["action"], event["source"], event["is_sample"]) == ("grid_split", "webui", False)

        # 同号、同字节重新上传也属于新的待切分版本。无条件切分仍允许主动重切。
        assert client.post(f"{url}/upload", files=image).is_success
        assert client.post(f"{url}/split", json=reviewed).is_success
        assert client.post(f"{url}/split").is_success


def test_reviewed_split_leaves_grid_unsplit_if_all_members_were_deleted(monkeypatch, tmp_path, bound_db_factory):
    pm, project, _, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    grid = _create_grid(project, scene_ids=["E1S01", "E1S02"])
    assert register_current_resource_artifact(project, resource_type="grids", resource_id=grid.id)
    url = f"/api/v1/projects/demo/grids/{grid.id}"
    with client:
        reviewed = client.get(f"{url}/preview")
        with pm.locked_script("demo", grid.script_file) as script:
            script["segments"] = script["segments"][2:]
        assert client.get("/api/v1/projects/demo/grids?review_episode=1").json() == []
        result = client.post(f"{url}/split", json={"expected_sha256": reviewed.headers["X-ArcReel-SHA256"]})
        assert result.status_code == 409, result.text
        assert client.get(url).json()["split_at"] is None


def test_removed_member_invalidates_review_but_preserves_grid_history(monkeypatch, tmp_path, bound_db_factory):
    from lib.script.script_batch_edit import ScriptBatchEditCommand, ScriptBatchEditor
    from lib.script.script_history import script_revision

    script = _narration_script(2)
    script["title"] = "第一集"
    for row in script["segments"]:
        del row["episode"]
    pm, project, _, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory, script=script)
    grid = _create_grid(project, scene_ids=["E1S01", "E1S02"])
    assert register_current_resource_artifact(project, resource_type="grids", resource_id=grid.id)
    url = "/api/v1/projects/demo/grids"
    with client:
        assert [item["id"] for item in client.get(f"{url}?review_episode=1").json()] == [grid.id]
        preview = client.get(f"{url}/{grid.id}/preview")
        command = ScriptBatchEditCommand.model_validate(
            {
                "episode": 1,
                "expected_revision": script_revision(pm.load_script("demo", grid.script_file)),
                "operations": [{"op": "remove", "id": "E1S02"}],
            }
        )
        assert ScriptBatchEditor(pm).execute("demo", command).success
        assert client.get(f"{url}?review_episode=1").json() == []
        assert client.get(url).json()[0]["id"] == grid.id
        review = {"expected_sha256": preview.headers["X-ArcReel-SHA256"]}
        assert client.post(f"{url}/{grid.id}/split", json=review).status_code == 409
        assert not VersionManager(project).get_versions("storyboards", "E1S01")["versions"]


def test_grid_resolution_mismatch_prevents_reset(monkeypatch, tmp_path, bound_db_factory):
    script = _narration_script()
    script["segments"][0]["image_resolution"] = "2K"
    script["segments"][1]["image_resolution"] = "4K"
    _, path, queue, client = _setup_grid_env(
        monkeypatch, tmp_path, bound_db_factory, script=script, include_estimates=True
    )
    grid = _create_grid(path)
    with client:
        estimate = client.post(
            "/api/v1/projects/demo/generation/estimate",
            json={
                "action": "storyboard",
                "storyboard_method": "grid",
                "episode_id": 1,
                "force": True,
                "unit_ids": ["E1S01", "E1S02"],
                "count": 3,
            },
        )
        assert estimate.status_code == 400, estimate.text
        assert all(label in estimate.json()["detail"] for label in ("S01", "S02", "2K", "4K")), estimate.text
        response = client.post(f"/api/v1/projects/demo/grids/{grid.id}/regenerate")
    assert response.status_code == 400, response.text
    assert response.json()["diagnostic"]["code"] == "grid_image_config_mismatch"
    assert GridManager(path).get(grid.id) == grid
    assert not _list_tasks(queue)


@pytest.mark.parametrize("explicit", [False, True])
def test_grid_scene_transitions_apply_only_to_automatic_groups(monkeypatch, tmp_path, bound_db_factory, explicit):
    script = _narration_script(5)
    for item in script["segments"][2:4]:
        item["scenes"] = ["街道"]
    pm, root, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory, script=script)
    pm.update_project(
        "demo", lambda p: p["scenes"].update({"街道": {"description": "街道", "scene_sheet": "scenes/street.png"}})
    )
    (root / "scenes/street.png").write_bytes(image_bytes())
    assert register_current_resource_artifact(root, resource_type="scenes", resource_id="街道")
    ids = [item["segment_id"] for item in script["segments"]]
    groups = [ids[:2], ids[2:4], ids[4:]]
    with client:
        preview = client.get("/api/v1/projects/demo/grid-capability?episode=1&script_file=episode_1.json")
        assert preview.status_code == 200, preview.text
        assert [chunk["scene_ids"] for chunk in preview.json()["reference_inputs"]] == groups
        payload = {"script_file": "episode_1.json"}
        if explicit:
            payload["scene_ids"] = ids
        response = client.post("/api/v1/projects/demo/generate/grid/1", json=payload)
    assert response.status_code == 200, response.text
    tasks = [_get_task(queue, task_id) for task_id in response.json()["task_ids"]]
    assert [task["payload"]["scene_ids"] for task in tasks] == ([ids] if explicit else groups)


def test_discard_refuses_a_replaced_composite_until_reviewed_again(monkeypatch, tmp_path, bound_db_factory):
    _, project, _, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    grid = _create_grid(project)
    url = f"/api/v1/projects/demo/grids/{grid.id}"
    with client:
        reviewed = client.get(f"{url}/preview")
        assert client.post(f"{url}/upload", files={"file": ("new.png", _png_bytes(), "image/png")}).is_success
        latest = client.get(f"{url}/preview")
        assert latest.content != reviewed.content

        monkeypatch.setattr(telemetry, "_enabled", True)
        monkeypatch.setattr(telemetry, "_queue", deque())
        stale = client.delete(url, params={"expected_sha256": reviewed.headers["X-ArcReel-SHA256"]})
        assert stale.status_code == 409
        assert not telemetry._queue
        assert stale.json()["detail"] == i18n_message("grid_image_changed")
        assert not list_records(project)
        assert client.get(f"{url}/preview").content == latest.content
        assert client.delete(url, params={"expected_sha256": latest.headers["X-ArcReel-SHA256"]}).is_success
        assert [e["properties"] for e in telemetry._queue if e["event"] == "rework_performed"] == [
            {
                "action": "grid_discard",
                "source": "webui",
                "is_sample": False,
                "resource_type": "grids",
                "project_hash": telemetry.anon_ref("demo"),
                "target_hash": telemetry.anon_ref(grid.id),
            }
        ]
        assert "demo" not in str(telemetry._queue)
        assert grid.id not in str(telemetry._queue)


def test_discard_missing_composite_requires_omitting_the_digest(monkeypatch, tmp_path, bound_db_factory):
    _, project, _, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    grid = _create_grid(project, with_image=False)
    url = f"/api/v1/projects/demo/grids/{grid.id}"
    with client:
        stale = client.delete(url, params={"expected_sha256": "a" * 64})
        assert stale.status_code == 409
        assert stale.json()["detail"] == i18n_message("grid_image_changed")
        assert client.delete(url).is_success


def test_discard_grid_moves_composite_and_history_to_trash_and_notifies_reviewers(
    monkeypatch, tmp_path, bound_db_factory
):
    _, project, _, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    grid = _create_grid(project)
    url = f"/api/v1/projects/demo/grids/{grid.id}"
    manifest = ProjectArtifactManifestAdapter(project)
    key = ArtifactKey.episode_grid(1, grid.id)
    versions = VersionManager(project)
    with client:
        assert client.post(f"{url}/upload", files={"file": ("grid.png", _png_bytes(), "image/png")}).is_success
        assert manifest.get_entry(key)
        assert versions.get_versions("grids", grid.id)["versions"]
        changes = []
        unregister = register_project_change_batch_listener(lambda name, source, batch: changes.extend(batch))
        try:
            assert client.delete(url).is_success
        finally:
            unregister()
        assert client.delete(url).status_code == 404
        assert client.get("/api/v1/projects/demo/grids?review_episode=1").json() == []
    [deleted] = [ProjectChange.model_validate(c) for c in changes if c["entity_type"] == "grid"]
    assert (deleted.action, deleted.entity_id, deleted.episode) == ("deleted", grid.id, 1)
    assert not GridManager(project).image_path(grid.id).exists()
    assert not versions.get_versions("grids", grid.id)["versions"]
    assert manifest.get_entry(key) is None
    [record] = list_records(project)
    assert record.object == {"kind": "grid", "id": grid.id, "episode": 1}
    assert {f"grids/{grid.id}.json", f"grids/{grid.id}.png"}.issubset(record.files)


def test_discard_refuses_in_flight_or_already_split_grids(monkeypatch, tmp_path, bound_db_factory):
    _, project, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    active = _create_grid(project, status="pending")
    _enqueue_active_grid_task(queue, "demo", active.id)
    split = _create_grid(project, split_at="2026-01-01T00:00:00+00:00")
    with client:
        for grid in [active, split]:
            assert client.delete(f"/api/v1/projects/demo/grids/{grid.id}").status_code == 409
            assert GridManager(project).get(grid.id)
    assert not list_records(project)


async def test_split_grids_tool_writes_all_members(monkeypatch, tmp_path, bound_db_factory):
    from tests.integration.server.agent_tool_support import ToolHarness, run_declared_tool

    pm, project, queue, _ = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    grid = _create_grid(project)
    assert register_current_resource_artifact(project, resource_type="grids", resource_id=grid.id)
    ctx = ToolHarness("demo", tmp_path, pm, queue=queue)
    result = await run_declared_tool("split_grids", ctx, {"grid_ids": [grid.id]})
    assert result.value["results"][0]["updated_scene_ids"] == grid.scene_ids
    segments = pm.load_script("demo", "episode_1.json")["segments"]
    paths = {item["segment_id"]: item["generated_assets"]["storyboard_image"] for item in segments}
    assert paths == {scene_id: f"storyboards/scene_{scene_id}.png" for scene_id in grid.scene_ids}
    for path in paths.values():
        with Image.open(project / path) as image:
            image.verify()


def test_regenerate_refuses_in_flight_grid_without_resetting_metadata(monkeypatch, tmp_path, bound_db_factory):
    _, project, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    grid = _create_grid(project, status="generating")
    _enqueue_active_grid_task(queue, "demo", grid.id)
    with client:
        response = client.post(f"/api/v1/projects/demo/grids/{grid.id}/regenerate", json={"count": 2})
    assert response.status_code == 409
    assert GridManager(project).get(grid.id) == grid
    assert len(_list_tasks(queue)) == 1


@pytest.mark.parametrize("conflict", [True, False])
def test_regenerate_restores_grid_when_no_task_submitted(monkeypatch, tmp_path, bound_db_factory, conflict):
    from types import SimpleNamespace

    from lib.infra.api_errors import ConflictError
    from server.services.media import batch_submission

    _, project, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    grid = _create_grid(project, status="failed", error_message="previous failure", video_aspect_ratio=None)

    async def refuse(**kwargs):
        if conflict:
            raise ConflictError("grid_generation_in_progress", grid_id=grid.id)
        member = SimpleNamespace(task_id=None, deduped=False, receipt=None)
        return SimpleNamespace(members=[member]), [], []

    monkeypatch.setattr(batch_submission, "submit_generation_batch", refuse)
    with client:
        response = client.post(f"/api/v1/projects/demo/grids/{grid.id}/regenerate")
    if conflict:
        assert response.status_code == 409
    else:
        assert response.json()["success"] is False
    assert GridManager(project).get(grid.id) == grid
    assert not _list_tasks(queue)


def test_regenerate_keeps_pending_when_post_enqueue_failure_leaves_active_task(monkeypatch, tmp_path, bound_db_factory):
    from server.services.media import batch_submission

    _, project, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    grid = _create_grid(project, status="completed")

    async def fail_after_enqueue(**kwargs):
        await queue.enqueue_task(
            project_name="demo",
            task_type="grid",
            media_type="image",
            resource_id=grid.id,
            script_file=grid.script_file,
            payload={"grid_id": grid.id},
        )
        raise RuntimeError("batch readback failed")

    monkeypatch.setattr(batch_submission, "submit_generation_batch", fail_after_enqueue)
    with client:
        response = client.post(f"/api/v1/projects/demo/grids/{grid.id}/regenerate")
    assert response.status_code == 500
    saved = GridManager(project).get(grid.id)
    assert saved is not None
    assert saved.status == "pending"
    assert len(_list_tasks(queue)) == 1


def test_corrupt_grid_is_not_reported_as_missing(monkeypatch, tmp_path, bound_db_factory):
    _, project, _, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    grid = _create_grid(project)
    (project / "grids" / f"{grid.id}.json").write_text("{", encoding="utf-8")
    with client:
        assert client.get(f"/api/v1/projects/demo/grids/{grid.id}").status_code == 500
        assert client.get("/api/v1/projects/demo/grids/bad").status_code == 404
