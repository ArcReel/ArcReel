"""Real-SQLite + capture_http integration tests for /api/v1/providers config and connectivity probes."""

from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.backends import connectivity
from lib.config.registry import PROVIDER_REGISTRY
from lib.config.service import ConfigService
from lib.db import get_async_session
from lib.db.repositories.credential_repository import CredentialRepository
from server.http.error_handlers import register_error_handlers
from server.http.i18n import get_translator
from server.routers.providers import providers
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.factories import make_translator
from tests.fakes import captured_vertex_credentials
from tests.http_capture import capture_http, only_request


def _client(db_factory, *, locale: str = "zh") -> TestClient:
    app = FastAPI()
    register_error_handlers(app)

    async def _override_session():
        async with db_factory() as session:
            yield session

    app.dependency_overrides[get_async_session] = _override_session
    app.dependency_overrides[get_translator] = lambda: make_translator(locale)
    override_auth(app)
    app.include_router(providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return TestClient(app)


async def test_list_get_and_patch_provider_config_contracts(db_factory):
    async with db_factory() as session:
        await CredentialRepository(session).create(provider="gemini-aistudio", name="Primary", api_key="AIza-test")
        await session.commit()

    with _client(db_factory) as client:
        listed = client.get("/api/v1/providers")
        assert listed.status_code == 200
        by_id = {p["id"]: p for p in listed.json()["providers"]}
        assert by_id["gemini-aistudio"]["status"] == "ready"
        assert by_id["ark"]["status"] == "unconfigured"
        assert "resolutions" in next(iter(by_id["gemini-aistudio"]["models"].values()))

        assert client.get("/api/v1/providers/nonexistent/config").status_code == 404
        assert client.patch("/api/v1/providers/nonexistent/config", json={"image_rpm": "10"}).status_code == 404

        ai_cfg = client.get("/api/v1/providers/gemini-aistudio/config").json()
        assert ai_cfg["status"] == "ready"
        assert ai_cfg["supports_base_url"] is True
        assert [f["key"] for f in ai_cfg["secret_fields"]] == ["api_key"]
        assert ai_cfg["secret_field_groups"] == [["api_key"]]
        field_keys = {f["key"] for f in ai_cfg["fields"]}
        assert "api_key" not in field_keys
        assert "image_rpm" in field_keys

        kling_cfg = client.get("/api/v1/providers/kling/config").json()
        assert [f["key"] for f in kling_cfg["secret_fields"]] == ["api_key", "access_key", "secret_key"]
        assert kling_cfg["secret_field_groups"] == [["api_key"], ["access_key", "secret_key"]]

        vertex_cfg = client.get("/api/v1/providers/gemini-vertex/config").json()
        assert vertex_cfg["supports_base_url"] is False
        assert vertex_cfg["secret_fields"] == []
        assert vertex_cfg["secret_field_groups"] == []

        assert client.patch("/api/v1/providers/gemini-aistudio/config", json={"image_rpm": "12"}).status_code == 204
        assert client.patch("/api/v1/providers/gemini-aistudio/config", json={"image_rpm": None}).status_code == 204

    async with db_factory() as session:
        cfg = await ConfigService(session).get_provider_config("gemini-aistudio")
    assert "image_rpm" not in cfg


@pytest.mark.parametrize("bad_value", ["", "3.7", "abc", "-1", "0"])
def test_patch_max_workers_validation_and_locales(db_factory, bad_value: str):
    with _client(db_factory) as client:
        resp = client.patch("/api/v1/providers/dashscope/config", json={"video_max_workers": bad_value})
    assert resp.status_code == 422
    assert resp.json()["detail"] != "max_workers_must_be_positive_integer"

    for locale in ("zh", "en", "vi"):
        with _client(db_factory, locale=locale) as client:
            r = client.patch("/api/v1/providers/dashscope/config", json={"video_max_workers": "abc"})
        assert r.status_code == 422
        assert "abc" in r.json()["detail"]

    with _client(db_factory) as client:
        assert client.patch("/api/v1/providers/dashscope/config", json={"audio_max_workers": "3"}).status_code == 204


def test_every_registered_preset_provider_has_connectivity_probe():
    assert set(PROVIDER_REGISTRY) == set(connectivity.BUILTIN_CONNECTIVITY_PROBES) | (
        connectivity.NO_READONLY_PROBE_PROVIDERS
    )
    assert set(connectivity.BUILTIN_CONNECTIVITY_PROBES).isdisjoint(connectivity.NO_READONLY_PROBE_PROVIDERS)


@pytest.mark.parametrize(
    ("provider_id", "expected_url", "expected_op", "response_json", "status_code"),
    [
        (
            "openai",
            "https://api.openai.com/v1/models",
            "list_models",
            {"object": "list", "data": [{"id": "gpt-5.4", "object": "model"}]},
            200,
        ),
        ("grok", "https://api.x.ai/v1/models", "list_models", {"object": "list", "data": []}, 200),
        (
            "dashscope",
            "https://dashscope.aliyuncs.com/compatible-mode/v1/models",
            "list_models",
            {"object": "list", "data": []},
            200,
        ),
        ("minimax", "https://api.minimaxi.com/v1/models", "list_models", {"object": "list", "data": []}, 200),
        ("agnes", "https://apihub.agnes-ai.com/v1/models", "list_models", {"object": "list", "data": []}, 200),
        (
            "ark",
            "https://ark.cn-beijing.volces.com/api/v3/contents/generations/tasks?page_size=1",
            "list_tasks",
            {"items": [], "total": 0},
            200,
        ),
        (
            "ark-agent-plan",
            "https://ark.cn-beijing.volces.com/api/plan/v3/contents/generations/tasks?page_size=1",
            "list_tasks",
            {"items": [], "total": 0},
            200,
        ),
        ("vidu", "https://api.vidu.cn/ent/v2/tasks/0/creations", "query_task", {"detail": "not found"}, 404),
    ],
)
async def test_builtin_http_connectivity_probes_return_unified_diagnostics(
    db_factory, provider_id: str, expected_url: str, expected_op: str, response_json: dict, status_code: int
):
    async with db_factory() as session:
        await CredentialRepository(session).create(provider=provider_id, name="Main", api_key="sk-route-key")
        await session.commit()

    with capture_http(assert_all_called=True) as http, _client(db_factory) as client:
        route = http.get(expected_url).respond(status_code=status_code, json=response_json)
        resp = client.post(f"/api/v1/providers/{provider_id}/test")

    assert route.call_count == 1
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["operation"] == expected_op
    assert body["error_code"] is None
    assert "available_models" not in body


async def test_connectivity_probe_error_paths_specific_credential_and_redaction(
    db_factory, tmp_path: Path, monkeypatch
):
    with _client(db_factory) as client:
        assert client.post("/api/v1/providers/nonexistent/test").status_code == 404
        assert client.post("/api/v1/providers/openai/test?credential_id=999").status_code == 404
        no_cred = client.post("/api/v1/providers/gemini-aistudio/test").json()
        assert no_cred["success"] is False
        assert no_cred["error_code"] == "invalid_config"

    monkeypatch.setenv("OPENAI_BASE_URL", "https://env-override.example.invalid/v1")
    async with db_factory() as session:
        repo = CredentialRepository(session)
        await repo.create(provider="openai", name="A", api_key="sk-active-A", base_url="https://a.example.invalid/v1")
        cred_b = await repo.create(
            provider="openai", name="B", api_key="sk-inactive-B", base_url="https://b.example.invalid/v1"
        )
        await repo.create(
            provider="gemini-vertex", name="V", credentials_path=str(tmp_path / "secret-dir" / "missing.json")
        )
        await repo.create(
            provider="kling",
            name="K",
            api_key="sk-kling",
            base_url="https://kl-user:sk-leaked-kling@relay.example.com/v1",
        )
        await repo.create(provider="vidu", name="Vidu", api_key="vidu-live-secret")
        await session.commit()
        cred_b_id = cred_b.id

    with capture_http(assert_all_called=True) as http, _client(db_factory) as client:
        route_b = http.get("https://b.example.invalid/v1/models").respond(json={"object": "list", "data": []})
        resp_b = client.post(f"/api/v1/providers/openai/test?credential_id={cred_b_id}")
        assert only_request(route_b).headers["authorization"] == "Bearer sk-inactive-B"
        assert resp_b.json()["success"] is True

        v_resp = client.post("/api/v1/providers/gemini-vertex/test").json()
        assert v_resp["error_code"] == "invalid_config"
        assert "secret-dir" not in v_resp["message"]

        http.get(host="relay.example.com", path="/account/costs").respond(401, text="unauthorized")
        k_resp = client.post("/api/v1/providers/kling/test").json()
        assert k_resp["error_code"] == "auth_failed"
        assert "sk-leaked-kling" not in k_resp["message"]

        leaking_json = f'{{"pad":"{"x" * 145}","api_key":"vidu-very-long-secret-value"}}'
        http.get(host="api.vidu.cn", path="/ent/v2/tasks/0/creations").respond(500, text=leaking_json)
        vidu_resp = client.post("/api/v1/providers/vidu/test").json()
        assert vidu_resp["success"] is False
        assert "vidu-very" not in vidu_resp["message"]


async def test_gemini_aistudio_and_vertex_first_page_only_and_grok_isolation(db_factory, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("GOOGLE_VERTEX_BASE_URL", "https://override.invalid/")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "Authorization: Bearer sk-host-override")
    cred_file = tmp_path / "vertex.json"
    cred_file.write_text('{"project_id": "demo-project"}', encoding="utf-8")

    class _FakeCredentials:
        token = "ya29.fake-token"
        valid = True
        expired = False
        quota_project_id = None

        def before_request(self, _request, _method, _url, headers):
            headers["authorization"] = f"Bearer {self.token}"

        def refresh(self, _request):
            pass

    async with db_factory() as session:
        repo = CredentialRepository(session)
        await repo.create(provider="gemini-aistudio", name="AI", api_key="AIza-test")
        await repo.create(provider="gemini-vertex", name="V", credentials_path=str(cred_file))
        await repo.create(
            provider="grok", name="G", api_key="xai-secret", base_url="https://stray-proxy.example.invalid/v1"
        )
        await session.commit()

    with (
        captured_vertex_credentials() as load_vertex,
        capture_http(assert_all_called=True) as http,
        _client(db_factory) as client,
    ):
        load_vertex.return_value = _FakeCredentials()
        ai_route = http.get("https://generativelanguage.googleapis.com/v1beta/models").respond(
            json={"models": [], "nextPageToken": "page-2"}
        )
        vx_route = http.get(url__startswith="https://aiplatform.googleapis.com/").respond(
            json={"models": [{"name": "publishers/google/models/gemini-2.5-flash"}], "nextPageToken": "next-2"}
        )
        gk_route = http.get("https://api.x.ai/v1/models").respond(json={"object": "list", "data": []})

        assert client.post("/api/v1/providers/gemini-aistudio/test").json()["success"] is True
        assert client.post("/api/v1/providers/gemini-vertex/test").json()["success"] is True
        assert client.post("/api/v1/providers/grok/test").json()["success"] is True

    assert ai_route.call_count == 1
    assert vx_route.call_count == 1
    assert only_request(gk_route).headers.get("authorization") == "Bearer xai-secret"


async def test_unsupported_connectivity_probe_returns_structured_response(db_factory):
    async with db_factory() as session:
        await CredentialRepository(session).create(provider="gemini-aistudio", name="AI", api_key="AIza-test")
        await session.commit()

    with patch.dict(connectivity.BUILTIN_CONNECTIVITY_PROBES, clear=True), _client(db_factory) as client:
        body = client.post("/api/v1/providers/gemini-aistudio/test").json()
    assert body["success"] is False
    assert body["operation"] is None
    assert body["error_code"] == "unsupported"
