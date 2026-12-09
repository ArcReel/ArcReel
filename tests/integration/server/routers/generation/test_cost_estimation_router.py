"""Tests for cost estimation router."""

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.project.project_manager import ProjectManager
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.generation import cost_estimation
from tests.auth_deps import AUTH_DEPENDENCIES

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _make_app():
    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(cost_estimation.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return app


class TestCostEstimationRouter:
    def test_project_not_found_returns_404(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path / "projects")
        monkeypatch.setattr(cost_estimation, "get_project_manager", lambda: pm)
        with TestClient(_make_app()) as client:
            resp = client.get("/api/v1/projects/nonexistent/cost-estimate")
        assert resp.status_code == 404
        assert "不存在" in resp.json()["detail"]

    def test_success_returns_correct_structure(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        monkeypatch.setattr(cost_estimation, "get_project_manager", lambda: pm)

        with TestClient(_make_app()) as client:
            resp = client.get("/api/v1/projects/demo/cost-estimate")

        assert resp.status_code == 200
        body = resp.json()
        assert body["project_name"] == "demo"
        assert "models" in body
        assert "episodes" in body
        assert "project_totals" in body

    @pytest.mark.parametrize(
        ("params", "rejected"),
        [
            (
                {"reference_unit_id": "E1U1", "narration_delivery": "use_tts"},
                ["narration_delivery", "reference_unit_id"],
            ),
            ({"narration_delivery": "post_production"}, ["narration_delivery"]),
            ({"reference_unit_id": "missing"}, ["reference_unit_id"]),
        ],
    )
    def test_rejects_the_retired_query_params(self, tmp_path, monkeypatch, params, rejected):
        """旁白交付方式与单元参数都不参与估价：旧客户端仍带着它们查询时拒收，不计算估价。"""
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        monkeypatch.setattr(cost_estimation, "get_project_manager", lambda: pm)

        with patch.object(cost_estimation, "CostEstimationService") as mock_service:
            mock_service.return_value.compute = AsyncMock(return_value={})
            with TestClient(_make_app()) as client:
                response = client.get("/api/v1/projects/demo/cost-estimate", params=params)

        assert response.status_code == 422, response.text
        assert [(item["type"], item["loc"]) for item in response.json()["detail"]] == [
            ("extra_forbidden", ["query", name]) for name in rejected
        ]
        mock_service.return_value.compute.assert_not_awaited()

    def test_no_auth_returns_401(self, monkeypatch):
        monkeypatch.setenv("AUTH_ENABLED", "true")
        app = FastAPI()
        register_error_handlers(app)
        app.include_router(cost_estimation.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
        with TestClient(app, raise_server_exceptions=False) as client:
            resp = client.get("/api/v1/projects/demo/cost-estimate")
        assert resp.status_code == 401
