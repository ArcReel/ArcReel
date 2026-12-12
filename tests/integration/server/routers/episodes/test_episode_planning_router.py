"""分集规划请求校验。"""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.project.project_manager import ProjectManager
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.episodes import episode_planning
from tests.auth_deps import AUTH_DEPENDENCIES

pytestmark = pytest.mark.usefixtures("bound_db_factory")


@pytest.fixture
def planning_client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> TestClient:
    pm = ProjectManager(tmp_path / "projects")
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(pm.data_root))
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    monkeypatch.setattr(episode_planning, "get_project_manager", lambda: pm)
    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(episode_planning.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return TestClient(app)


def test_instructions_are_the_only_accepted_field(planning_client: TestClient) -> None:
    with planning_client:
        resp = planning_client.post("/api/v1/projects/demo/episode-planning", json={"continue_to_end": False})

    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert isinstance(detail, list)
    assert any("continue_to_end" in item["loc"] for item in detail)
