"""
登录 API 路由测试

测试 server.routers.system.auth 中的登录和 token 验证路由。
"""

import os
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import server.http.auth as auth_module
from server.routers.system import auth as auth_router
from tests.auth_deps import AUTH_DEPENDENCIES


@pytest.fixture
def auth_router_client():
    """创建测试客户端，设置固定的认证环境变量"""
    with (
        auth_module.bind_auth_runtime(),
        patch.dict(
            os.environ,
            {
                "AUTH_ENABLED": "true",
                "AUTH_USERNAME": "testuser",
                "AUTH_PASSWORD": "testpass",
                "AUTH_TOKEN_SECRET": "test-router-secret-key-at-least-32-bytes-long",
            },
        ),
    ):
        app = FastAPI()
        app.include_router(auth_router.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
        app.include_router(auth_router.public_router, prefix="/api/v1")
        with TestClient(app) as c:
            yield c


@pytest.mark.parametrize(
    ("username", "password"),
    [("testuser", "wrongpass"), ("wronguser", "testpass")],
)
def test_login_rejects_invalid_credentials(auth_router_client, username, password):
    response = auth_router_client.post(
        "/api/v1/auth/token",
        data={"username": username, "password": password},
    )
    assert response.status_code == 401


def test_login_token_verifies(auth_router_client):
    login_resp = auth_router_client.post(
        "/api/v1/auth/token",
        data={"username": "testuser", "password": "testpass"},
    )
    assert login_resp.status_code == 200
    assert login_resp.json()["token_type"] == "bearer"
    token = login_resp.json()["access_token"]

    resp = auth_router_client.get(
        "/api/v1/auth/verify",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["valid"] is True
    assert data["username"] == "testuser"


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer invalid-token"}])
def test_verify_rejects_missing_or_invalid_token(auth_router_client, headers):
    assert auth_router_client.get("/api/v1/auth/verify", headers=headers).status_code == 401
