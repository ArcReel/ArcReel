"""Focused unit tests for assistant router HTTP status contracts (410, 502 redaction, 503)."""

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.db.repositories.display_names import build_display_names
from server.agent_runtime.session_manager import AgentStartupError, SessionCapacityError
from server.http import error_handlers
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.http.i18n import get_translator
from server.routers.agent import assistant
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import make_translator

PROJECT = "demo"
PREFIX = f"/api/v1/projects/{PROJECT}/assistant"


def _build_client() -> TestClient:
    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.dependency_overrides[get_translator] = lambda: make_translator()
    app.include_router(
        assistant.router, prefix="/api/v1/projects/{project_name}/assistant", dependencies=AUTH_DEPENDENCIES
    )
    return TestClient(app)


@pytest.mark.parametrize("suffix", ["messages", "snapshot", "stream"])
def test_retired_session_endpoints_return_410(suffix: str):
    with _build_client() as client:
        response = client.get(f"{PREFIX}/sessions/session-1/{suffix}")
    assert response.status_code == 410
    assert "下线" in response.json().get("detail", "")


def test_agent_startup_error_returns_502_and_redacts_secrets_without_truncating():
    long_detail = "diagnostic-" + "x" * 1200
    api_key = "sk-ant-api03-this-must-not-leak"
    bearer = "bearer-token-must-not-leak"
    cookie = "session-cookie-must-not-leak"
    signature = "signed-url-secret-must-not-leak"
    startup_err = AgentStartupError(
        "",
        sdk_stderr=(
            f"OPENAI_API_KEY={api_key}\nCookie: sid={cookie}\nAuthorization: Bearer {bearer}\n"
            f"https://example.test/file?part=1&X-Amz-Signature={signature}\n{long_detail}"
        ),
    )
    startup_err.__cause__ = RuntimeError(f"{long_detail} at /opt/arcreel/runtime.py?line=42")

    with (
        patch.object(assistant.assistant_service, "send_or_create", new=AsyncMock(side_effect=startup_err)),
        _build_client() as client,
    ):
        response = client.post(f"{PREFIX}/sessions/send", json={"content": "hi"})

    assert response.status_code == 502
    body = response.text
    for secret in (api_key, bearer, cookie, signature):
        assert secret not in body
    assert long_detail in body
    failure = response.json()["detail"]["failure"]
    assert failure["phase"] == "startup"
    assert failure["raw"]["sdk_stderr"].splitlines()[3] == "https://example.test/file?<redacted>"


def test_queued_message_reconnect_capacity_error_maps_to_503(monkeypatch):
    monkeypatch.setattr(
        error_handlers,
        "request_display_names",
        AsyncMock(return_value=build_display_names("zh", custom_providers={}, custom_models={})),
    )
    with (
        patch.object(
            assistant.assistant_service,
            "resend_queued_message",
            new=AsyncMock(side_effect=SessionCapacityError("full")),
        ),
        _build_client() as client,
    ):
        response = client.post(
            f"{PREFIX}/sessions/session-1/queued-messages/m-1/resend",
            headers={"Accept-Language": "zh"},
        )
    assert response.status_code == 503
    assert response.json()["detail"] == make_translator()("session_capacity_exceeded")
