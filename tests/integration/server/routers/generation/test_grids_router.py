"""宫格图路由集成测试：真实 ProjectManager + 真实 SQLite GenerationQueue + 真实 GridManager。"""

import asyncio
import json
import threading
import traceback
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import FastAPI, UploadFile
from fastapi.testclient import TestClient
from PIL import Image

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver, register_current_resource_artifact
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactStatus
from lib.artifacts.version_manager import VersionManager
from lib.config.resolver import ImageBucketCapabilityError
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_result import GenerationAction, GenerationProblem, encode_generation_problem
from lib.generation.task_failure import encode_failure
from lib.i18n import _ as i18n_message
from lib.i18n.display_names import DisplayNames
from lib.project.project_change_hints import get_project_change_source
from lib.project.project_manager import ProjectManager
from lib.script.grid.grid_manager import GridManager
from lib.script.grid.models import GridGeneration
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.http.i18n import get_display_names
from server.routers.generation import grids
from server.routers.projects import versions as versions_router
from server.services.currency.upload_finalize import UPLOAD_VERSION_SOURCE
from server.services.grid.grid_split import GridSplitResult
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import image_bytes
from tests.fakes import use_image_admission_context, use_project_manager


def _narration_script(count: int = 4) -> dict:
    return {
        "episode": 1,
        "content_mode": "narration",
        "segments": [
            {
                "segment_id": f"E1S{i:02d}",
                "episode": 1,
                "segment_break": False,
                "duration_seconds": 4,
                "novel_text": "text",
                "characters_in_segment": [],
                "scenes": [],
                "props": [],
                "image_prompt": {
                    "scene": f"scene{i}",
                    "composition": {"shot_type": "medium", "lighting": "natural", "ambiance": "calm"},
                },
                "video_prompt": {
                    "action": f"action{i}",
                    "camera_motion": "static",
                    "ambiance_audio": "quiet",
                    "dialogue": [],
                },
                "generated_assets": {"storyboard_image": None, "video_clip": None, "status": "pending"},
            }
            for i in range(1, count + 1)
        ],
    }


def _png_bytes(size=(64, 64), color=(1, 2, 3)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _jpeg_bytes(size=(64, 64), color=(9, 9, 9)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG")
    return buf.getvalue()


def _setup_grid_env(
    monkeypatch,
    tmp_path: Path,
    bound_db_factory,
    *,
    project_name: str = "demo",
    content_mode: str = "narration",
    generation_mode: str = "storyboard",
    grid_storyboard: bool = True,
    aspect_ratio: str = "9:16",
    style: str = "anime",
    style_description: str = "赛璐璐平涂，高对比描边",
    characters: dict | None = None,
    script: dict | None = None,
    bind_episode: bool = True,
    episodes: list[dict] | None = None,
    include_versions: bool = False,
    **extra_patches,
) -> tuple[ProjectManager, Path, GenerationQueue, TestClient]:
    pm = ProjectManager(tmp_path / "projects")
    project_path = pm.create_project(project_name)
    extras: dict = {
        "style_description": style_description,
        "generation_mode": generation_mode,
        "grid_storyboard": grid_storyboard,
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
    if episodes is not None:
        meta["episodes"] = episodes
    elif bind_episode:
        meta["episodes"] = [{"episode": 1, "script_file": "episode_1.json"}]
    else:
        meta["episodes"] = []
    pm.save_project(project_name, meta)

    queue = GenerationQueue(session_factory=bound_db_factory, project_manager=pm)
    use_project_manager(monkeypatch, pm)
    monkeypatch.setattr(grids, "get_generation_queue", lambda: queue)
    for name, value in extra_patches.items():
        monkeypatch.setattr(grids, name, value)

    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(grids.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    if include_versions:
        app.include_router(versions_router.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    register_error_handlers(app)
    client = TestClient(app, raise_server_exceptions=False)
    return pm, project_path, queue, client


def _list_tasks(queue: GenerationQueue) -> list[dict]:
    return asyncio.run(queue.list_tasks())["items"]


def _get_task(queue: GenerationQueue, task_id: str) -> dict | None:
    return asyncio.run(queue.get_task(task_id))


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
    ("content_mode", "generation_mode", "grid_storyboard", "expect_detail"),
    [
        ("narration", "storyboard", False, "grid_storyboard_not_enabled"),
        ("narration", "reference_video", True, "grid_storyboard_not_enabled"),
        ("ad", "storyboard", False, None),
    ],
)
def test_grid_routes_rejected_when_grid_disabled_or_ad_project(
    monkeypatch, tmp_path, bound_db_factory, content_mode, generation_mode, grid_storyboard, expect_detail
):
    _, project_path, queue, client = _setup_grid_env(
        monkeypatch,
        tmp_path,
        bound_db_factory,
        content_mode=content_mode,
        generation_mode=generation_mode,
        grid_storyboard=grid_storyboard,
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


@pytest.mark.parametrize(
    ("method", "path", "json_body"),
    [
        ("GET", "/api/v1/projects/demo/grids/grid-missing", None),
        ("POST", "/api/v1/projects/demo/grids/grid-missing/regenerate", None),
        ("POST", "/api/v1/projects/demo/grids/grid-missing/split", None),
    ],
)
def test_grid_not_found_returns_404_with_zero_tasks(monkeypatch, tmp_path, bound_db_factory, method, path, json_body):
    _, _, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    with client:
        resp = client.request(method, path, json=json_body)
    assert resp.status_code == 404, resp.text
    assert _list_tasks(queue) == []


@pytest.mark.parametrize(
    ("method", "path", "json_body"),
    [
        ("POST", "/api/v1/projects/bad_name/generate/grid/1", {"script_file": "episode_1.json"}),
        ("GET", "/api/v1/projects/bad_name/grids", None),
        ("GET", "/api/v1/projects/bad_name/grids/grid-123", None),
        ("POST", "/api/v1/projects/bad_name/grids/grid-123/regenerate", None),
    ],
)
def test_grid_routes_reject_invalid_project_name(monkeypatch, tmp_path, bound_db_factory, method, path, json_body):
    _, _, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    with client:
        resp = client.request(method, path, json=json_body)
    assert resp.status_code == 400, resp.text
    assert _list_tasks(queue) == []


@pytest.mark.parametrize(
    ("path", "json_body"),
    [
        ("/api/v1/projects/demo/generate/grid/1", {"script_file": "episode_1.json"}),
        ("/api/v1/projects/demo/grids/grid-123/regenerate", None),
    ],
)
def test_grid_routes_corrupted_project_maps_to_500_not_invalid_name(
    monkeypatch, tmp_path, bound_db_factory, path, json_body
):
    _, project_path, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    (project_path / "project.json").write_text("{corrupted json", encoding="utf-8")
    with client:
        resp = client.post(path, json=json_body)
    assert resp.status_code == 500, resp.text
    assert "非法项目名称" not in resp.text
    assert _list_tasks(queue) == []


def test_generate_grid_invalid_script_file(monkeypatch, tmp_path, bound_db_factory):
    _, _, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    with client:
        resp = client.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "../../etc/passwd"})
    assert resp.status_code == 400, resp.text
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


@pytest.mark.parametrize(
    ("locale", "expected_message"),
    [
        ("zh", "已提交 1 个多宫格分镜生成任务"),
        ("en", "Submitted 1 multi-grid storyboard generation tasks"),
    ],
)
def test_generate_grid_success_and_localized_message(monkeypatch, tmp_path, bound_db_factory, locale, expected_message):
    _, project_path, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    with client:
        resp = client.post(
            "/api/v1/projects/demo/generate/grid/1",
            json={"script_file": "episode_1.json"},
            headers={"Accept-Language": locale},
        )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is True
    assert len(body["grid_ids"]) == 1
    assert len(body["task_ids"]) == 1
    assert body["deduped"] is False
    assert body["message"] == expected_message

    tasks = _list_tasks(queue)
    assert len(tasks) == 1
    task = _get_task(queue, body["task_ids"][0])
    assert task is not None
    assert task["resource_id"] == body["grid_ids"][0]
    assert body["task_ids_by_grid"] == {task["resource_id"]: task["task_id"]}

    saved = json.loads((project_path / "grids" / f"{body['grid_ids'][0]}.json").read_text(encoding="utf-8"))
    assert saved["scene_ids"] == ["E1S01", "E1S02", "E1S03", "E1S04"]
    prompt_lines = task["payload"]["prompt"].splitlines()
    assert "Style: anime" in prompt_lines
    assert "Visual style: 赛璐璐平涂，高对比描边" in prompt_lines
    assert saved["prompt"] == task["payload"]["prompt"]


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
    assert all(task is not None for task in tasks)
    assert len(_list_tasks(queue)) == len(body["grid_ids"]) == len(body["task_ids"])
    return body, [task for task in tasks if task is not None]


@pytest.mark.parametrize(
    ("scene_count", "grid_size", "side"),
    [(10, "grid_16", 4), (16, "grid_16", 4), (17, "grid_25", 5), (25, "grid_25", 5)],
)
def test_generate_grid_uses_large_grid_when_4k(monkeypatch, tmp_path, bound_db_factory, scene_count, grid_size, side):
    _, tasks = _generate_with_gate(
        monkeypatch, tmp_path, bound_db_factory, scene_count=scene_count, allow_large_grid=True
    )
    assert len(tasks) == 1
    payload = tasks[0]["payload"]
    assert payload["grid_size"] == grid_size
    assert (payload["rows"], payload["cols"]) == (side, side)
    assert payload["grid_aspect_ratio"] == payload["video_aspect_ratio"] == "9:16"


def test_generate_grid_above_25_chunks_at_25(monkeypatch, tmp_path, bound_db_factory):
    _, tasks = _generate_with_gate(monkeypatch, tmp_path, bound_db_factory, scene_count=30, allow_large_grid=True)
    payloads = [t["payload"] for t in tasks]
    assert [len(p["scene_ids"]) for p in payloads] == [25, 5]
    assert [p["grid_size"] for p in payloads] == ["grid_25", "grid_9"]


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
        first = client.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})
        second = client.post(
            "/api/v1/projects/demo/generate/grid/1",
            json={"script_file": "episode_1.json", "scene_ids": ["E1S01", "E1S02", "E1S03", "E1S04"]},
        )

    assert first.status_code == second.status_code == 200, second.text
    assert first.json()["deduped"] is False
    assert second.json()["deduped"] is True
    assert second.json()["grid_ids"] == first.json()["grid_ids"]
    assert second.json()["task_ids"] == first.json()["task_ids"]
    assert len(_list_tasks(queue)) == 1
    assert [g.id for g in GridManager(project_path).list_all()] == first.json()["grid_ids"]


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


def test_generate_all_skips_a_ready_but_unsplit_composite(monkeypatch, tmp_path, bound_db_factory):
    _, project_path, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    unsplit = _create_grid(project_path, status="completed", with_image=True)
    assert register_current_resource_artifact(project_path, resource_type="grids", resource_id=unsplit.id)

    with client:
        resp = client.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["grid_ids"] == []
    assert body["unsplit_grid_ids"] == [unsplit.id]
    assert body["message"] == i18n_message("grid_unsplit_awaiting_split", unsplit=1)
    assert _list_tasks(queue) == []


@pytest.mark.parametrize(("allowed", "max_cells"), [(True, 25), (False, 9)])
def test_grid_capability_reports_gate(monkeypatch, tmp_path, bound_db_factory, allowed, max_cells):
    async def _gate(_project):
        return allowed

    _, _, _, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory, resolve_large_grid_allowed=_gate)
    with client:
        resp = client.get("/api/v1/projects/demo/grid-capability")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"large_grid_allowed": allowed, "max_cell_count": max_cells}


def _setup_grid_with_character(monkeypatch, tmp_path, bound_db_factory, **extra_patches):
    script = _narration_script()
    for item in script["segments"]:
        item["characters_in_segment"] = ["小林"]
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
    (chunk,) = response.json()["reference_inputs"]
    assert chunk["scene_ids"] == ["E1S01", "E1S02", "E1S03", "E1S04"]
    assert (chunk["count"], chunk["limit"]) == (1, limit)
    if limit == 0:
        assert "小林" in chunk["message"]
    else:
        assert not chunk.get("message")


def test_grid_submission_reports_the_blocker_when_no_group_can_generate(monkeypatch, tmp_path, bound_db_factory):
    async def no_reference_input(*_args, **_kwargs):
        raise ImageBucketCapabilityError(generation_type="i2i", provider_id="openai", model_id="local")

    use_image_admission_context(monkeypatch, no_reference_input)
    _, _, queue, client = _setup_grid_with_character(monkeypatch, tmp_path, bound_db_factory)
    with client:
        response = client.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})

    assert response.status_code == 200, response.text
    result = response.json()
    assert not result["success"]
    assert result["task_ids"] == []
    assert {item["code"] for item in result["blocked"]} == {"image_reference_images_exceeded"}
    assert result["message"].splitlines() == [f"{item['scene_id']} · {item['message']}" for item in result["blocked"]]
    assert _list_tasks(queue) == []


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


@pytest.mark.parametrize("locale", ["zh", "en"])
@pytest.mark.parametrize("error_kind", ["traceback", "generation_problem", "structured_failure"])
def test_grid_reads_localize_failures(monkeypatch, tmp_path, bound_db_factory, locale, error_kind):
    _, project_path, _, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    code = "image_capability_missing_i2i"
    params = {"provider": "custom-42", "model": "model-1"}
    if error_kind == "traceback":
        raw_error = '  File "/private/worker.py", line 10, in run'
        expected = i18n_message("internal_server_error", locale=locale)
    elif error_kind == "generation_problem":
        raw_error = encode_generation_problem(
            GenerationProblem(code=code, detail="worker detail", action=GenerationAction.RETRY, params=params)
        )
        expected = i18n_message(code, locale=locale, provider="Studio", model="Canvas")
    else:
        raw_error = encode_failure(code, **params)
        expected = i18n_message(code, locale=locale, provider="Studio", model="Canvas")

    grid = _create_grid(project_path, status="failed", error_message=raw_error, with_image=False)
    with client:
        assert isinstance(client.app, FastAPI)
        client.app.dependency_overrides[get_display_names] = lambda: DisplayNames(
            {"custom-42": "Studio"}, {("custom-42", "model-1"): "Canvas"}, "deleted provider"
        )
        headers = {"Accept-Language": locale}
        listed = client.get("/api/v1/projects/demo/grids", headers=headers)
        detail = client.get(f"/api/v1/projects/demo/grids/{grid.id}", headers=headers)

    assert listed.status_code == detail.status_code == 200
    assert listed.json()[0]["error_message"] == detail.json()["error_message"] == expected


@pytest.mark.parametrize(
    "bad_id",
    [
        "..%2F..%2Fetc%2Fpasswd",
        "grid_..%2F..%2Fsecret",
        "grid_ABCDEF123456",
        "not-a-grid-id",
    ],
)
def test_get_grid_malformed_id_returns_404(monkeypatch, tmp_path, bound_db_factory, bad_id):
    _, project_path, _, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    (project_path.parent / "secret.json").write_text('{"leak": true}', encoding="utf-8")
    with client:
        resp = client.get(f"/api/v1/projects/demo/grids/{bad_id}")
    assert resp.status_code == 404
    assert "leak" not in resp.text


@pytest.mark.parametrize(
    ("episodes", "script_mutator", "expected_status", "expected_detail"),
    [
        ([], None, 400, i18n_message("invalid_script_file", name="「未命名集」的剧本")),
        (
            None,
            lambda s: s["segments"][0].__setitem__("image_prompt", None),
            409,
            i18n_message("script_prompt_pending", segment_id="第 1 集 · S01"),
        ),
        (
            None,
            lambda s: s["segments"][0].__setitem__("props", ["未登记的道具"]),
            400,
            i18n_message("reference_asset_unregistered", missing_text="未登记的道具"),
        ),
    ],
    ids=["unbound-script", "pending-prompt", "unregistered-prop"],
)
def test_regenerate_grid_rejections_leave_record_and_queue_unchanged(
    monkeypatch, tmp_path, bound_db_factory, episodes, script_mutator, expected_status, expected_detail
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
    assert resp.json()["detail"] == expected_detail
    assert _list_tasks(queue) == []
    assert GridManager(project_path).get(grid.id) == grid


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
    assert task is not None
    assert task["resource_id"] == failed.id

    saved = GridManager(project_path).get(failed.id)
    assert saved is not None
    assert saved.status == "pending"
    assert saved.error_message is None
    assert saved.provider == ""

    assert orphan_regen.status_code == 200, orphan_regen.text
    assert split_after_regen.status_code == 409, split_after_regen.text
    orphan_task = _get_task(queue, orphan_regen.json()["task_id"])
    assert orphan_task is not None
    assert orphan_task["resource_id"] == orphan.id


@pytest.mark.parametrize(("frozen", "expected"), [("16:9", "16:9"), (None, "9:16")])
def test_regenerate_grid_frozen_aspect_ratio(monkeypatch, tmp_path, bound_db_factory, frozen, expected):
    _, project_path, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    grid = _create_grid(project_path, status="completed", video_aspect_ratio=frozen)

    with client:
        resp = client.post(f"/api/v1/projects/demo/grids/{grid.id}/regenerate")

    assert resp.status_code == 200, resp.text
    saved = GridManager(project_path).get(grid.id)
    assert saved is not None
    assert saved.video_aspect_ratio == expected
    task = _get_task(queue, resp.json()["task_id"])
    assert task is not None
    assert task["payload"]["video_aspect_ratio"] == expected
    assert task["payload"]["grid_aspect_ratio"] == expected


def test_split_grid_success(monkeypatch, tmp_path, bound_db_factory):
    calls: list[tuple[str, str]] = []

    async def fake_split(project_name, g):
        calls.append((project_name, g.id))
        g.split_at = "2026-01-01T00:00:00+00:00"
        return GridSplitResult(
            updated_scene_ids=["E1S01", "E1S02"],
            missing_scene_ids=["E1S03"],
            asset_fingerprints={"storyboards/scene_a.png": 1},
        )

    _, project_path, _, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory, apply_grid_split=fake_split)
    grid = _create_grid(project_path)

    with client:
        resp = client.post(f"/api/v1/projects/demo/grids/{grid.id}/split")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is True
    assert body["updated_scene_ids"] == ["E1S01", "E1S02"]
    assert body["missing_scene_ids"] == ["E1S03"]
    assert body["asset_fingerprints"] == {"storyboards/scene_a.png": 1}
    assert body["split_at"] == "2026-01-01T00:00:00+00:00"
    assert calls == [("demo", grid.id)]


def test_split_grid_conflict_and_image_not_ready(monkeypatch, tmp_path, bound_db_factory):
    _, project_path, queue, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    active_grid = _create_grid(project_path, status="generating", with_image=True)
    _enqueue_active_grid_task(queue, "demo", active_grid.id)
    orphan_grid = _create_grid(project_path, status="generating", with_image=False)
    missing_img_grid = _create_grid(project_path, status="completed", with_image=False)

    with client:
        conflict = client.post(f"/api/v1/projects/demo/grids/{active_grid.id}/split")
        orphan = client.post(f"/api/v1/projects/demo/grids/{orphan_grid.id}/split")
        missing = client.post(f"/api/v1/projects/demo/grids/{missing_img_grid.id}/split")

    assert conflict.status_code == 409, conflict.text
    assert orphan.status_code == 400, orphan.text
    assert orphan.json()["detail"] == i18n_message("grid_image_not_ready", grid_id=orphan_grid.id)
    assert missing.status_code == 400, missing.text
    assert missing.json()["detail"] == i18n_message("grid_image_not_ready", grid_id=missing_img_grid.id)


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
            files={"file": ("photo.jpg", _jpeg_bytes(), "image/jpeg")},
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


def test_upload_grid_image_marks_stage_and_emit_as_webui(monkeypatch, tmp_path, bound_db_factory):
    sources: list[tuple[str, str]] = []
    original_stage = grids.stage_uploaded_bytes

    def _stage(*args, **kwargs):
        sources.append(("stage", get_project_change_source()))
        return original_stage(*args, **kwargs)

    def _emit(**_kwargs):
        sources.append(("emit", get_project_change_source()))
        return {}

    _, project_path, _, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory, stage_uploaded_bytes=_stage)
    grid = _create_grid(project_path)
    monkeypatch.setattr("server.services.tasks.generation_tasks.emit_generation_success_batch", _emit)

    with client:
        resp = client.post(
            f"/api/v1/projects/demo/grids/{grid.id}/upload",
            files={"file": ("photo.png", _png_bytes(), "image/png")},
        )

    assert resp.status_code == 200, resp.text
    assert sources == [("stage", "webui"), ("emit", "webui")]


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


def test_upload_grid_image_does_not_downscale(monkeypatch, tmp_path, bound_db_factory):
    _, project_path, _, client = _setup_grid_env(monkeypatch, tmp_path, bound_db_factory)
    grid = _create_grid(project_path)
    monkeypatch.setattr("server.services.tasks.generation_tasks.emit_generation_success_batch", lambda **kw: {})

    with client:
        resp = client.post(
            f"/api/v1/projects/demo/grids/{grid.id}/upload",
            files={"file": ("big.png", _png_bytes(size=(4096, 64)), "image/png")},
        )
    assert resp.status_code == 200, resp.text

    with Image.open(BytesIO((project_path / "grids" / f"{grid.id}.png").read_bytes())) as img:
        assert img.size == (4096, 64)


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
    started = threading.Event()
    release = threading.Event()
    staged = threading.Event()
    original_stage = grids.stage_uploaded_bytes

    def _stage(*args, **kwargs):
        started.set()
        release.wait(5)
        try:
            return original_stage(*args, **kwargs)
        finally:
            staged.set()

    monkeypatch.setattr(grids, "stage_uploaded_bytes", _stage)
    content = _png_bytes()
    task = asyncio.create_task(
        grids.upload_grid_image(
            project_name="demo",
            grid_id=grid.id,
            user=CurrentUserInfo(id="default", sub="testuser", role="admin"),
            _t=lambda key, **_kwargs: key,
            file=UploadFile(file=BytesIO(content), filename="photo.png", size=len(content)),
        )
    )
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(staged.wait, 5)

    assert set(grids_dir.iterdir()) == before
