"""广告/短片的参考生视频复用通用 video-unit Web API。"""

import asyncio
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.generation.generation_queue import GenerationQueue
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import activate_project_manifest
from tests.fakes import use_generation_queue, use_project_manager, use_reference_projection


@pytest.fixture
def ad_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bound_db_factory) -> TestClient:
    projects_root = tmp_path / "projects"
    project_dir = projects_root / "ad-demo"
    (project_dir / "scripts").mkdir(parents=True)
    (project_dir / "project.json").write_text(
        json.dumps(
            {
                "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                "title": "带货短片",
                "content_mode": "ad",
                "generation_mode": "reference_video",
                "characters": {"小美": {}},
                "scenes": {},
                "props": {},
                "products": {"按摩仪": {"product_sheet": "products/按摩仪.png", "reference_images": []}},
                "episodes": [{"episode": 1, "title": "短片", "script_file": "scripts/episode_1.json"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (project_dir / "products").mkdir()
    (project_dir / "products" / "按摩仪.png").write_bytes(b"image")
    (project_dir / "scripts/episode_1.json").write_text(
        json.dumps(
            {
                "episode": 1,
                "title": "短片",
                "content_mode": "ad",
                "video_units": [
                    {
                        "unit_id": "E1U1",
                        "text": "@[按摩仪] 放在桌面上",
                        "duration_seconds": 5,
                        "generated_assets": {},
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    activate_project_manifest(project_dir)

    from lib.project.project_manager import ProjectManager
    from server.routers.generation import reference_videos as router_mod

    project_manager = ProjectManager(tmp_path)
    use_project_manager(monkeypatch, project_manager)
    from tests.fakes import fake_reference_request_projector

    use_reference_projection(monkeypatch, fake_reference_request_projector(durations=(4, 8, 12)))
    queue = GenerationQueue(session_factory=bound_db_factory, project_manager=project_manager)
    use_generation_queue(monkeypatch, queue)

    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router_mod.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="u1", sub="test", role="admin")
    client = TestClient(app)
    client.queue = queue
    client.project_dir = project_dir
    return client


def _script(client: TestClient) -> dict:
    path: Path = client.project_dir / "scripts/episode_1.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_list_and_legacy_derive_removal(ad_client: TestClient) -> None:
    response = ad_client.get("/api/v1/projects/ad-demo/reference-videos/episodes/1/units")
    assert response.status_code == 200
    assert response.json()["units"][0]["unit_id"] == "E1U1"
    assert ad_client.post("/api/v1/projects/ad-demo/reference-videos/episodes/1/derive-units").status_code == 404


def test_ad_units_support_crud_and_product_mentions(ad_client: TestClient) -> None:
    from lib.project.project_manager import ProjectManager
    from lib.script.reference_video.request_projection import unit_reference_declarations

    added = ad_client.post(
        "/api/v1/projects/ad-demo/reference-videos/episodes/1/units",
        json={"prompt": "@[按摩仪] 被 @[小美] 举到镜头前", "duration_seconds": 6},
    )
    assert added.status_code == 201, added.text
    assert added.json()["unit"]["unit_id"] == "E1U2"

    patched = ad_client.patch(
        "/api/v1/projects/ad-demo/reference-videos/episodes/1/units/E1U2",
        json={"prompt": "@[按摩仪] 正面朝向镜头"},
    )
    assert patched.status_code == 200, patched.text
    project = ProjectManager.for_project_dir(ad_client.project_dir).load_project("ad-demo")
    assert [(ref.type, ref.name) for ref in unit_reference_declarations(project, patched.json()["unit"])] == [
        ("product", "按摩仪")
    ]

    reordered = ad_client.post(
        "/api/v1/projects/ad-demo/reference-videos/episodes/1/units/E1U2/move",
        json={"after_unit_id": None},
    )
    assert reordered.status_code == 200
    assert [unit["unit_id"] for unit in _script(ad_client)["video_units"]] == ["E1U2", "E1U1"]

    deleted = ad_client.delete("/api/v1/projects/ad-demo/reference-videos/episodes/1/units/E1U2")
    assert deleted.status_code == 204, deleted.text


def test_generate_enqueues_self_contained_unit(ad_client: TestClient) -> None:
    response = ad_client.post(
        "/api/v1/projects/ad-demo/reference-videos/episodes/1/units/E1U1/generate",
        json={"confirmed_request_duration_seconds": 8},
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["deduped"] is False
    tasks = asyncio.run(ad_client.queue.list_tasks())["items"]
    assert len(tasks) == 1
    task = asyncio.run(ad_client.queue.get_task(body["task_id"]))
    assert task is not None
    assert task["resource_id"] == "E1U1"
    assert task["script_file"] == "episode_1.json"
    assert "prompt" not in task["payload"]
    assert task["payload"]["reference_request_options"] == {"confirmed_request_duration_seconds": 8}


def test_replan_shell_and_mixed_speech_are_blocked_before_enqueue(ad_client: TestClient) -> None:
    script = _script(ad_client)
    script["video_units"][0].update({"text": "", "duration_seconds": 0, "needs_replan": True})
    path: Path = ad_client.project_dir / "scripts/episode_1.json"
    path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

    response = ad_client.post("/api/v1/projects/ad-demo/reference-videos/episodes/1/units/E1U1/generate")
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["allowed"] is False
    assert detail["unit_id"] == "E1U1"
    assert detail["problems"][0]["code"] == "needs_replan"
    assert detail["problems"][0]["locations"] == [{"path": ["needs_replan"], "line": None}]
    assert asyncio.run(ad_client.queue.list_tasks())["items"] == []


def test_non_planning_patch_keeps_replan_marker_until_content_is_repaired(ad_client: TestClient) -> None:
    script = _script(ad_client)
    script["video_units"][0]["needs_replan"] = True
    path: Path = ad_client.project_dir / "scripts/episode_1.json"
    path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

    noted = ad_client.patch(
        "/api/v1/projects/ad-demo/reference-videos/episodes/1/units/E1U1",
        json={"note": "待复核"},
    )
    assert noted.status_code == 200, noted.text
    assert noted.json()["unit"]["needs_replan"] is True

    repaired = ad_client.patch(
        "/api/v1/projects/ad-demo/reference-videos/episodes/1/units/E1U1",
        json={"prompt": "@[按摩仪] 正面朝向镜头"},
    )
    assert repaired.status_code == 200, repaired.text
    assert "needs_replan" not in repaired.json()["unit"]


def test_duration_repair_clears_an_independent_migration_marker(ad_client: TestClient) -> None:
    script = _script(ad_client)
    script["video_units"][0].update({"duration_seconds": 1, "needs_replan": True})
    path: Path = ad_client.project_dir / "scripts/episode_1.json"
    path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

    repaired = ad_client.patch(
        "/api/v1/projects/ad-demo/reference-videos/episodes/1/units/E1U1",
        json={"duration_seconds": 1},
    )

    assert repaired.status_code == 200, repaired.text
    assert "needs_replan" not in repaired.json()["unit"]


def test_empty_migration_shell_can_repair_body_and_duration_atomically(ad_client: TestClient) -> None:
    script = _script(ad_client)
    script["video_units"][0].update({"text": "", "duration_seconds": 0, "needs_replan": True})
    path: Path = ad_client.project_dir / "scripts/episode_1.json"
    path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

    repaired = ad_client.patch(
        "/api/v1/projects/ad-demo/reference-videos/episodes/1/units/E1U1",
        json={"prompt": "@[按摩仪] 正面朝向镜头", "duration_seconds": 6},
    )

    assert repaired.status_code == 200, repaired.text
    assert "needs_replan" not in repaired.json()["unit"]


def test_precheck_uses_unit_orchestration_duration(ad_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.fakes import fake_reference_request_projector

    use_reference_projection(monkeypatch, fake_reference_request_projector(durations=(4, 8, 12)))
    body = ad_client.get("/api/v1/projects/ad-demo/reference-videos/episodes/1/units/E1U1/duration-precheck").json()
    assert body["needs_confirmation"] is True
    assert body["script_duration"] == 5
    assert body["duration_input"] == 5
    assert body["request_duration"] == 8
    assert body["adjustment"] == "up"
    assert body["declared_capability"] == "r2v"
    assert body["hydrated_capability"] == "r2v"
    assert body["provider_id"] == "fake"
    assert body["model_id"] == "fake-model"
    assert [problem["code"] for problem in body["problems"]] == ["reference_duration_confirmation_required"]
