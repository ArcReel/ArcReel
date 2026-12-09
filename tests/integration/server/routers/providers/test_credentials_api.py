"""Real-SQLite integration tests for provider credential CRUD endpoints."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.config.recommended_models import FROZEN_SETTING_KEY
from lib.config.service import ConfigService
from lib.db import get_async_session
from server.http.error_handlers import register_error_handlers
from server.routers.providers import providers
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth


def _client(db_factory) -> TestClient:
    app = FastAPI()
    register_error_handlers(app)

    async def _override_session():
        async with db_factory() as session:
            yield session

    app.dependency_overrides[get_async_session] = _override_session
    override_auth(app)
    app.include_router(providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return TestClient(app)


async def test_credential_crud_masking_activation_and_recommendation_seeding(db_factory):
    async with db_factory() as session:
        await ConfigService(session).set_setting(FROZEN_SETTING_KEY, "[]")
        await session.commit()

    with _client(db_factory) as client:
        assert client.get("/api/v1/providers/nonexistent/credentials").status_code == 404
        assert client.post("/api/v1/providers/gemini-aistudio/credentials", json={"api_key": "k"}).status_code == 422

        first = client.post(
            "/api/v1/providers/gemini-aistudio/credentials",
            json={"name": "Primary", "api_key": "AIzaSyFAKE12345678"},
        )
        assert first.status_code == 201
        first_body = first.json()
        assert first_body["is_active"] is True
        assert first_body["api_key_masked"] is not None
        assert "FAKE" not in first_body["api_key_masked"]

        second = client.post(
            "/api/v1/providers/gemini-aistudio/credentials",
            json={"name": "Backup", "api_key": "AIzaSyBACKUP999999"},
        )
        assert second.status_code == 201
        second_id = second.json()["id"]
        assert second.json()["is_active"] is False

        listed = client.get("/api/v1/providers/gemini-aistudio/credentials")
        assert listed.status_code == 200
        assert [c["name"] for c in listed.json()["credentials"]] == ["Primary", "Backup"]

        activated = client.post(f"/api/v1/providers/gemini-aistudio/credentials/{second_id}/activate")
        assert activated.status_code == 204
        refreshed = client.get("/api/v1/providers/gemini-aistudio/credentials").json()["credentials"]
        assert [c["is_active"] for c in refreshed] == [False, True]

        updated = client.patch(
            f"/api/v1/providers/gemini-aistudio/credentials/{second_id}",
            json={"name": "Backup Renamed"},
        )
        assert updated.status_code == 204
        renamed = client.get("/api/v1/providers/gemini-aistudio/credentials").json()["credentials"]
        assert [c["name"] for c in renamed] == ["Primary", "Backup Renamed"]

        deleted = client.delete(f"/api/v1/providers/gemini-aistudio/credentials/{second_id}")
        assert deleted.status_code == 204
        assert client.delete(f"/api/v1/providers/gemini-aistudio/credentials/{second_id}").status_code == 404

    async with db_factory() as session:
        settings = await ConfigService(session).get_all_settings()
    assert settings.get("default_image_backend") or settings.get("default_video_backend")


def test_kling_dual_secret_creation_strips_whitespace(db_factory):
    with _client(db_factory) as client:
        resp = client.post(
            "/api/v1/providers/kling/credentials",
            json={"name": "Kling", "access_key": "  AK-new  ", "secret_key": "  SK-new  "},
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["name"] == "Kling"
        assert body["access_key_masked"] is not None
        assert body["secret_key_masked"] is not None
        assert "AK-new" not in body["access_key_masked"]
        assert "SK-new" not in body["secret_key_masked"]
