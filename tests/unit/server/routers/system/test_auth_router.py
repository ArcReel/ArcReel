import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.routers.system import auth as auth_router
from tests.auth_deps import AUTH_DEPENDENCIES


@pytest.fixture
def auth_router_client(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_USERNAME", "testuser")
    monkeypatch.setenv("AUTH_PASSWORD", "testpass")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "test-router-secret-key-at-least-32-bytes-long")
    app = FastAPI()
    app.include_router(auth_router.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.include_router(auth_router.public_router, prefix="/api/v1")
    with TestClient(app) as client:
        yield client


class TestLoginRoute:
    def test_login_success(self, auth_router_client):
        resp = auth_router_client.post(
            "/api/v1/auth/token",
            data={"username": "testuser", "password": "testpass"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["token_type"] == "bearer"
        assert len(data["access_token"]) > 0

    @pytest.mark.parametrize(
        ("username", "password"),
        [("testuser", "wrongpass"), ("wronguser", "testpass")],
    )
    def test_login_rejects_wrong_credentials(self, auth_router_client, username, password):
        resp = auth_router_client.post("/api/v1/auth/token", data={"username": username, "password": password})
        assert resp.status_code == 401


class TestVerifyRoute:
    def test_verify_valid_token(self, auth_router_client):
        login_resp = auth_router_client.post(
            "/api/v1/auth/token",
            data={"username": "testuser", "password": "testpass"},
        )
        token = login_resp.json()["access_token"]

        resp = auth_router_client.get(
            "/api/v1/auth/verify",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["valid"] is True
        assert data["username"] == "testuser"

    def test_verify_no_token(self, auth_router_client):
        resp = auth_router_client.get("/api/v1/auth/verify")
        assert resp.status_code == 401

    def test_verify_invalid_token(self, auth_router_client):
        resp = auth_router_client.get(
            "/api/v1/auth/verify",
            headers={"Authorization": "Bearer invalid-token"},
        )
        assert resp.status_code == 401
