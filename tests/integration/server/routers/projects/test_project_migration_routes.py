"""项目数据升级的 Web 入口：确认升级报告后工作台不再提示。"""

from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from lib.project.project_manager import ProjectManager
from lib.project.project_migration_report import (
    ArtifactBackfillOutcome,
    MigrationAdjustment,
    MigrationSkippedArtifact,
    build_migration_report,
    load_migration_report,
    visible_migration_report,
    write_migration_report,
)
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.projects import project_migration, workspace_routes
from tests.fakes import use_project_manager

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _client(monkeypatch, pm: ProjectManager) -> TestClient:
    use_project_manager(monkeypatch, pm)
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="tester", role="admin")
    app.include_router(project_migration.router, dependencies=[Depends(get_current_user)])
    app.include_router(workspace_routes.router)
    register_error_handlers(app)
    return TestClient(app)


def test_acknowledging_the_report_hides_it(tmp_path: Path, monkeypatch) -> None:
    pm = ProjectManager(str(tmp_path))
    pm.create_project("demo")
    pm.create_project_metadata("demo", title="Demo", style="Anime")
    project_dir = pm.get_project_path("demo")
    media = "videos/scene_1.mp4"
    reason = str(PermissionError(13, "File in use", str(project_dir / media)))
    skipped = MigrationSkippedArtifact(
        kind="episode-video", episode=1, resource_id="1", artifact_path=media, reason=reason, category="unreadable"
    )
    write_migration_report(
        project_dir,
        build_migration_report(
            ArtifactBackfillOutcome(registered={}, skipped=(skipped,)),
            from_schema_version=14,
            to_schema_version=18,
            adjusted=[MigrationAdjustment(code="placeholder_asset_added", params={"asset_type": "prop", "name": "伞"})],
        ),
    )

    with _client(monkeypatch, pm) as client:
        workspace = client.get("/projects/demo/workspace?include_episodes=false").json()
        assert "migration_report" not in workspace["project"]
        shown = workspace["migration_report"]
        assert shown["adjusted"][0]["params"]["name"] == "伞"
        assert shown["skipped"][0]["artifact_path"] == media
        assert shown["skipped"][0]["category"] == "unreadable"
        assert str(project_dir) not in shown["skipped"][0]["reason"]
        response = client.post(
            "/projects/demo/migration-report/acknowledge", json={"migrated_at": shown["migrated_at"]}
        )
        assert response.status_code == 200
        assert response.json()["acknowledged"] is True
        assert visible_migration_report(project_dir) is None
        local = load_migration_report(project_dir)
        assert local is not None
        assert local.skipped[0].reason == reason
        refreshed = client.get("/projects/demo/workspace")
        assert refreshed.status_code == 200
        assert "migration_report" not in refreshed.json()


def test_a_report_other_than_the_one_shown_stays_unacknowledged(tmp_path: Path, monkeypatch) -> None:
    """页面还停在旧报告上时，之后又一次升级写下的新报告不会被一并确认掉。"""
    pm = ProjectManager(str(tmp_path))
    pm.create_project("demo")
    project_dir = pm.get_project_path("demo")
    write_migration_report(
        project_dir,
        build_migration_report(
            None,
            from_schema_version=14,
            to_schema_version=18,
            adjusted=[MigrationAdjustment(code="placeholder_asset_added", params={"asset_type": "prop", "name": "伞"})],
        ),
    )

    response = _client(monkeypatch, pm).post(
        "/projects/demo/migration-report/acknowledge", json={"migrated_at": "2000-01-01T00:00:00Z"}
    )

    assert response.status_code == 200
    assert response.json()["acknowledged"] is False
    assert visible_migration_report(project_dir) is not None


def test_acknowledging_without_a_report_succeeds(tmp_path: Path, monkeypatch) -> None:
    pm = ProjectManager(str(tmp_path))
    pm.create_project("demo")

    response = _client(monkeypatch, pm).post(
        "/projects/demo/migration-report/acknowledge", json={"migrated_at": "2000-01-01T00:00:00Z"}
    )

    assert response.status_code == 200


def test_acknowledging_an_unknown_project_is_not_found(tmp_path: Path, monkeypatch) -> None:
    response = _client(monkeypatch, ProjectManager(str(tmp_path))).post(
        "/projects/nope/migration-report/acknowledge", json={"migrated_at": "2000-01-01T00:00:00Z"}
    )

    assert response.status_code == 404
