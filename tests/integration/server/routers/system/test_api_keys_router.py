"""Real-SQLite integration tests for POST/GET/DELETE /api/v1/api-keys."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.http import auth
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.system import api_keys
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import bind_session_factory


def _client(db_factory, monkeypatch) -> TestClient:
    bind_session_factory(monkeypatch, db_factory)
    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(api_keys.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return TestClient(app)


def test_api_keys_lifecycle_duplicate_and_cache_invalidation(db_factory, monkeypatch):
    with _client(db_factory, monkeypatch) as client:
        created = client.post("/api/v1/api-keys", json={"name": "mykey"})
        assert created.status_code == 201
        body = created.json()
        assert body["name"] == "mykey"
        assert body["key"].startswith("arc-")
        key_id = body["id"]

        dup = client.post("/api/v1/api-keys", json={"name": "mykey"})
        assert dup.status_code == 409

        listed = client.get("/api/v1/api-keys")
        assert listed.status_code == 200
        rows = listed.json()
        assert len(rows) == 1
        assert rows[0]["name"] == "mykey"
        assert "key" not in rows[0]
        for field in ("created_at", "expires_at"):
            assert rows[0][field] == body[field]
            assert rows[0][field].endswith("Z")

        key_hash = auth.hash_api_key(body["key"])
        auth.get_auth_runtime().set_api_key_payload(key_hash, {"sub": "mykey"})
        assert auth.get_auth_runtime().get_api_key_payload(key_hash)[0] is True

        deleted = client.delete(f"/api/v1/api-keys/{key_id}")
        assert deleted.status_code == 204
        assert auth.get_auth_runtime().get_api_key_payload(key_hash) == (False, None)
        assert client.delete("/api/v1/api-keys/999").status_code == 404


def test_api_key_rejects_out_of_range_expiry(db_factory, monkeypatch):
    with _client(db_factory, monkeypatch) as client:
        for days in (1_000_000_000, 4_000_000):
            response = client.post("/api/v1/api-keys", json={"name": "overflow", "expires_days": days})
            assert response.status_code == 422
        assert client.get("/api/v1/api-keys").json() == []
