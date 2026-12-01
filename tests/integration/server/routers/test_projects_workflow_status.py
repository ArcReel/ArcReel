from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from lib.artifacts.artifact_currency import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactStatus
from lib.project.project_manager import ProjectManager
from lib.workflow.workflow_state import WorkflowRequestError, WorkflowStateService
from server.auth import CurrentUserInfo, get_current_user
from server.error_handlers import register_error_handlers
from server.routers import projects
from tests.fakes import use_project_manager

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _project(tmp_path: Path) -> ProjectManager:
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Ad", "", "ad", target_duration=30)
    return pm


async def test_rest_serializes_the_authoritative_workflow_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pm = _project(tmp_path)
    expected = WorkflowStateService(pm).get_status("demo", None).model_dump(mode="json")

    use_project_manager(monkeypatch, pm)
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="u1", sub="tester")
    app.include_router(projects.router, prefix="/api/v1", dependencies=[Depends(get_current_user)])
    with TestClient(app) as client:
        response = client.get("/api/v1/projects/demo/workflow-status")

    assert response.status_code == 200
    assert response.json() == expected


async def test_workflow_status_rest_treats_corrupt_project_as_server_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pm = _project(tmp_path)

    def _corrupt(*args: object, **kwargs: object) -> None:
        raise json.JSONDecodeError("broken", "{", 0)

    monkeypatch.setattr(WorkflowStateService, "read_status", _corrupt)

    use_project_manager(monkeypatch, pm)
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="u1", sub="tester")
    app.include_router(projects.router, prefix="/api/v1", dependencies=[Depends(get_current_user)])
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/api/v1/projects/demo/workflow-status")

    assert response.status_code == 500


@pytest.mark.parametrize(
    ("error", "expected_status"),
    [
        (WorkflowRequestError("ad workflow only has episode 1"), 400),
        (ValueError("scenes must be an array of objects"), 500),
    ],
)
async def test_workflow_status_rest_blames_the_request_only_for_request_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    expected_status: int,
) -> None:
    pm = _project(tmp_path)

    def _raise(*args: object, **kwargs: object) -> None:
        raise error

    monkeypatch.setattr(WorkflowStateService, "read_status", _raise)

    use_project_manager(monkeypatch, pm)
    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="u1", sub="tester")
    app.include_router(projects.router, prefix="/api/v1", dependencies=[Depends(get_current_user)])
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/api/v1/projects/demo/workflow-status", params={"episode": 2})

    assert response.status_code == expected_status


async def test_episode_next_steps_rest_lists_each_episode_and_404s_missing_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pm = _project(tmp_path)
    expected = WorkflowStateService(pm).get_episode_next_steps("demo")

    use_project_manager(monkeypatch, pm)
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="u1", sub="tester")
    app.include_router(projects.router, prefix="/api/v1", dependencies=[Depends(get_current_user)])
    register_error_handlers(app)
    with TestClient(app) as client:
        listed = client.get("/api/v1/projects/demo/workflow-status/episodes")
        endpoint = "/api/v1/projects/demo/workflow-status/episodes"
        for numbers in ([34], [0], [-1], [1, 1], list(range(1, 34))):
            assert client.get(endpoint, params={"episodes": numbers}).status_code == 400
        assert client.get(endpoint, params={"episodes": 1, "cursor": "invalid"}).status_code == 400
        assert client.get(endpoint, params={"cursor": "invalid"}).status_code == 400
        missing = client.get("/api/v1/projects/ghost/workflow-status/episodes")

    assert listed.status_code == 200
    steps = listed.json()["episodes"]
    assert expected.episodes
    assert [(step["episode"], step["next_action"]["type"]) for step in steps] == [
        (step.episode, step.next_action.type.value) for step in expected.episodes if step.next_action
    ]
    assert missing.status_code == 404


@pytest.mark.parametrize("field", ["brief", "synopsis", "genre", "theme", "world_setting"])
async def test_saving_ad_inspiration_or_story_setting_makes_the_script_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    pm = _project(tmp_path)
    pm.update_project(
        "demo",
        lambda project: project.update(
            {
                "brief": "新品发布",
                "overview": {"synopsis": "开箱", "genre": "广告", "theme": "轻便", "world_setting": "工作室"},
            }
        ),
    )
    script_path = pm.save_script(
        "demo", {"episode": 1, "title": "新品", "content_mode": "ad", "shots": []}, "episode_1.json"
    )
    original_script = script_path.read_bytes()
    project_dir = pm.get_project_path("demo")
    key = ArtifactKey.episode_script(1)
    assert (
        ArtifactCurrencyResolver(project_dir).compare(key, artifact_path="scripts/episode_1.json").status
        is ArtifactStatus.CURRENT
    )

    use_project_manager(monkeypatch, pm)
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="u1", sub="tester")
    app.include_router(projects.router, prefix="/api/v1", dependencies=[Depends(get_current_user)])
    with TestClient(app) as client:
        response = (
            client.patch("/api/v1/projects/demo", json={field: "新的创作灵感"})
            if field == "brief"
            else client.patch("/api/v1/projects/demo/overview", json={field: "新的故事设定"})
        )

    assert response.status_code == 200
    assert script_path.read_bytes() == original_script
    assert (
        ArtifactCurrencyResolver(project_dir).compare(key, artifact_path="scripts/episode_1.json").status
        is ArtifactStatus.STALE
    )
