"""
认证依赖注入集成测试

测试替换中间件后，各路径的认证行为是否正确。
"""

import os
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import server.http.auth as auth_module


@pytest.fixture(autouse=True)
def auth_env():
    """为所有测试设置固定的认证环境变量，测试结束后自动还原认证运行时容器。"""
    with (
        auth_module.bind_auth_runtime(),
        patch.dict(
            os.environ,
            {
                "AUTH_USERNAME": "testuser",
                "AUTH_PASSWORD": "testpass",
                "AUTH_TOKEN_SECRET": "test-middleware-secret-key-at-least-32-bytes",
            },
        ),
    ):
        yield


@pytest.fixture
def middleware_client(app_lifespan_stubs, bound_db_factory, monkeypatch):
    """创建使用真实 app 的测试客户端。"""
    from server.app import app
    from tests.unit.server.app_lifespan_support import stub_lifespan_dependencies

    del app_lifespan_stubs, bound_db_factory
    stub_lifespan_dependencies(monkeypatch)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _login(middleware_client: TestClient) -> str:
    resp = middleware_client.post(
        "/api/v1/auth/token",
        data={"username": "testuser", "password": "testpass"},
    )
    assert resp.status_code == 200
    return resp.json()["access_token"]


class TestAuthIntegration:
    def test_health_no_auth(self, middleware_client):
        resp = middleware_client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

    def test_login_no_auth(self, middleware_client):
        resp = middleware_client.post(
            "/api/v1/auth/token",
            data={"username": "testuser", "password": "testpass"},
        )
        assert resp.status_code == 200
        assert "access_token" in resp.json()

    def test_api_without_token(self, middleware_client):
        resp = middleware_client.get("/api/v1/projects")
        assert resp.status_code == 401

    def test_api_with_valid_token(self, middleware_client):
        token = _login(middleware_client)
        resp = middleware_client.get(
            "/api/v1/projects",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200

    def test_api_with_invalid_token(self, middleware_client):
        resp = middleware_client.get(
            "/api/v1/projects",
            headers={"Authorization": "Bearer invalid-token-value"},
        )
        assert resp.status_code == 401

    def test_docs_page_accessible(self, middleware_client):
        resp = middleware_client.get("/docs")
        assert resp.status_code == 200

    def test_frontend_path_no_auth(self, middleware_client):
        """前端路径（非 /api/ 开头）不需要认证"""
        resp = middleware_client.get("/app/projects")
        assert resp.status_code != 401


@patch.dict(os.environ, {"AUTH_USERNAME": "管理员"})
def test_login_with_unicode_username(middleware_client):
    login = middleware_client.post("/api/v1/auth/token", data={"username": "管理员", "password": "testpass"})
    assert login.status_code == 200
    token = login.json()["access_token"]
    response = middleware_client.get("/api/v1/auth/verify", headers={"Authorization": f"Bearer {token}"})
    assert response.json()["username"] == "管理员"
    wrong = middleware_client.post("/api/v1/auth/token", data={"username": "管理者", "password": "testpass"})
    assert wrong.status_code == 401
