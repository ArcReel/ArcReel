"""Real-SQLite integration tests for provider credential CRUD endpoints."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.config.recommended_models import FROZEN_SETTING_KEY
from lib.config.service import ConfigService
from lib.db import get_async_session
from lib.db.repositories.credential_repository import CredentialRepository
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


async def test_kling_credential_group_switching_rotation_and_whitespace_persistence(db_factory):
    async def _stored_secrets(cred_id: int) -> tuple[str | None, str | None, str | None]:
        async with db_factory() as session:
            row = await CredentialRepository(session).get_by_id(cred_id)
            assert row is not None
            return row.api_key, row.access_key, row.secret_key

    with _client(db_factory) as client:
        # 1. Dual-secret POST strips surrounding whitespace before persisting to SQLite.
        created = client.post(
            "/api/v1/providers/kling/credentials",
            json={"name": "  Kling  ", "access_key": "  AK-new  ", "secret_key": "  SK-new  "},
        )
        assert created.status_code == 201
        body = created.json()
        cred_id = body["id"]
        assert body["name"] == "Kling"
        assert body["access_key_masked"] is not None
        assert body["secret_key_masked"] is not None
        assert "AK-new" not in body["access_key_masked"]
        assert "SK-new" not in body["secret_key_masked"]
        assert await _stored_secrets(cred_id) == (None, "AK-new", "SK-new")

        # 2. Rotating one secret inside the dual-secret group preserves the sibling and keeps api_key empty.
        rot_one = client.patch(
            f"/api/v1/providers/kling/credentials/{cred_id}",
            json={"secret_key": "  SK-rotated  "},
        )
        assert rot_one.status_code == 204
        assert await _stored_secrets(cred_id) == (None, "AK-new", "SK-rotated")

        # 3. Switching from dual-secret to api_key clears both access_key and secret_key in SQLite.
        to_api_key = client.patch(
            f"/api/v1/providers/kling/credentials/{cred_id}",
            json={"api_key": "  KLING-API-1  "},
        )
        assert to_api_key.status_code == 204
        assert await _stored_secrets(cred_id) == ("KLING-API-1", None, None)

        # 4. Switching back from api_key to dual-secret clears api_key in SQLite.
        to_dual = client.patch(
            f"/api/v1/providers/kling/credentials/{cred_id}",
            json={"access_key": "  AK-2  ", "secret_key": "  SK-2  "},
        )
        assert to_dual.status_code == 204
        assert await _stored_secrets(cred_id) == (None, "AK-2", "SK-2")

        # 5. Mixed groups in one PATCH are rejected with 422 without modifying stored secrets.
        mixed = client.patch(
            f"/api/v1/providers/kling/credentials/{cred_id}",
            json={"api_key": "KLING-MIX", "access_key": "AK-MIX"},
        )
        assert mixed.status_code == 422
        assert await _stored_secrets(cred_id) == (None, "AK-2", "SK-2")

        # 6. Legacy coexisting row: rotating one already-complete group keeps the dormant group intact.
        async with db_factory() as session:
            legacy = await CredentialRepository(session).create(
                provider="kling",
                name="Legacy Both",
                api_key="OLD-API",
                access_key="OLD-AK",
                secret_key="OLD-SK",
            )
            await session.commit()
            legacy_id = legacy.id

        rotate_legacy = client.patch(
            f"/api/v1/providers/kling/credentials/{legacy_id}",
            json={"api_key": "  NEW-API  "},
        )
        assert rotate_legacy.status_code == 204
        assert await _stored_secrets(legacy_id) == ("NEW-API", "OLD-AK", "OLD-SK")


def test_credential_events_ignore_labels_and_unchanged_secrets(db_factory, monkeypatch):
    from collections import deque

    from lib.telemetry.client import telemetry

    monkeypatch.setattr(telemetry, "_enabled", True)
    monkeypatch.setattr(telemetry, "_queue", deque())
    with _client(db_factory) as client:
        path = "/api/v1/providers/openai/credentials"
        body = {"name": "private_label", "api_key": "private_key", "base_url": "https://relay.example.org/v1"}
        created = client.post(path, json=body)
        assert created.status_code == 201
        url = f"{path}/{created.json()['id']}"
        assert client.patch(url, json={**body, "name": "renamed"}).status_code == 204
        assert len(telemetry._queue) == 1
        assert client.patch(url, json={"api_key": "another_key"}).status_code == 204
        assert client.patch(url, json={"base_url": "https://127.0.0.1/private"}).status_code == 204
        assert client.post(f"{url}/activate").status_code == 204
    assert [(e["event"], e["properties"]) for e in telemetry._queue] == [
        (
            "provider_configured",
            {"provider_kind": "builtin", "setup_method": "builtin", "has_enabled_model": True, "provider_host": host},
        )
        for host in ("example.org", "example.org", "loopback", "loopback")
    ]
