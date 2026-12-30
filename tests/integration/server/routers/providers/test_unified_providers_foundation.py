"""统一供应商底座 API 测试（#4376）。

验证：
1. `/api/v1/providers` 与 `/api/v1/providers/{id}/config` 返回后端同源的厂商分组、方案标签、区域站点预设、计费模式与计划风险提示；
2. 同厂商多方案通道（如 ark / ark-agent-plan / ark-coding-plan）凭证完全独立并存，互不覆盖、各自持久化 billing_mode；
3. 自定义供应商支持 billing_mode 与 discovery_format="anthropic" 的创建、更新、发现与连通性检查。
"""

import socket

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.config import sponsors
from lib.db import get_async_session
from server.routers.providers import custom_providers, providers
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.http_capture import capture_http


def _make_app(session_factory) -> FastAPI:
    app = FastAPI()
    app.include_router(providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.include_router(custom_providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)

    async def _override_session():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_async_session] = _override_session
    override_auth(app)
    return app


def test_providers_api_exposes_vendor_grouping_site_presets_and_risk_hints(custom_providers_app_session_factory):
    app = _make_app(custom_providers_app_session_factory)
    with TestClient(app) as client:
        resp = client.get("/api/v1/providers", headers={"accept-language": "zh"})
        assert resp.status_code == 200
        by_id = {p["id"]: p for p in resp.json()["providers"]}

        assert len({p["vendor_id"] for p in by_id.values()}) == 15
        assert len(by_id) == 22
        assert resp.json()["sponsors"] == [
            {
                "id": "modelgo",
                "display_name": "ModelGo",
                "icon_key": "modelgo",
                "url": "https://modelgo.ai/?utm_source=arcreel&utm_medium=sponsorship&utm_content=app&campaign_id=arcreel&ad_group_id=app",
                "base_url": "https://api.modelgo.ai",
                "discovery_format": "openai",
                "tagline": "一个 API Key 调用多款 AI 模型",
                "benefit": "新用户首充最高赠 25 美元",
                "order": 0,
            }
        ]
        for locale, benefit in (("en", "Up to $25"), ("vi", "Tặng tối đa 25 USD"), ("ru", "До 25 долларов")):
            listing = client.get("/api/v1/providers", headers={"accept-language": locale}).json()
            assert listing["sponsors"][0]["benefit"].startswith(benefit)
        openai_models = by_id["openai"]["models"]
        for model_id in ("o3-pro", "gpt-5.3-codex", "gpt-5.4-pro", "gpt-5.5-pro"):
            assert openai_models[model_id]["agent_protocols"] == ["openai_responses"]
            assert openai_models[model_id]["default_agent_protocol"] == "openai_responses"
        assert openai_models["gpt-5.4-mini"]["agent_protocols"] == ["openai_responses", "openai_chat"]

        assert by_id["ark"]["vendor_id"] == "ark"
        assert "decision" not in by_id["ark"]["media_types"]
        for decision_provider in ("gemini-aistudio", "gemini-vertex", "openai", "dashscope", "agnes"):
            assert "decision" in by_id[decision_provider]["media_types"]
            detail = client.get(f"/api/v1/providers/{decision_provider}/config")
            assert detail.status_code == 200
            assert by_id[decision_provider]["media_types"] == detail.json()["media_types"]
        assert by_id["ark"]["default_billing_mode"] == "metered"
        assert by_id["ark"]["plan_risk_hint"] is False
        assert by_id["ark-coding-plan"]["vendor_id"] == "ark"
        assert by_id["ark-coding-plan"]["default_billing_mode"] == "subscription"
        assert by_id["ark-coding-plan"]["plan_risk_hint"] is True
        assert by_id["ark-coding-plan"]["plan_label"]

        assert [s["id"] for s in by_id["xiaomi-token-plan"]["site_presets"]] == ["cn", "sgp", "ams"]

        cfg = client.get("/api/v1/providers/kimi-code/config", headers={"accept-language": "en"})
        assert cfg.status_code == 200
        body = cfg.json()
        assert body["vendor_id"] == "moonshot"
        assert body["default_billing_mode"] == "subscription"
        assert body["plan_risk_hint"] is True
        assert [s["id"] for s in body["site_presets"]] == ["cn", "global"]
        assert body["agent_protocols"] == ["anthropic", "openai_responses", "openai_chat"]
        assert body["default_agent_protocol"] == "anthropic"


def test_builtin_anthropic_connectivity_stops_after_first_page(custom_providers_app_session_factory, monkeypatch):
    def resolve(host, port, *, type):
        assert (host, port, type) == ("api.anthropic.com", 443, socket.SOCK_STREAM)
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("203.0.113.10", port))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    with TestClient(_make_app(custom_providers_app_session_factory)) as client, capture_http() as http:
        created = client.post("/api/v1/providers/anthropic/credentials", json={"name": "key", "api_key": "test"})
        assert created.status_code == 201
        route = http.get("https://api.anthropic.com/v1/models").respond(
            json={"data": [{"id": "a"}], "has_more": True, "last_id": "a"}
        )
        response = client.post("/api/v1/providers/anthropic/test")

    assert response.status_code == 200
    assert response.json()["success"] is True
    assert route.call_count == 1


@pytest.mark.parametrize("redirect", [False, True])
def test_builtin_anthropic_connectivity_reports_rejected_endpoint(custom_providers_app_session_factory, redirect):
    gateway = "http://127.0.0.1:8080"
    metadata = "http://169.254.169.254"
    with TestClient(_make_app(custom_providers_app_session_factory)) as client, capture_http() as http:
        created = client.post(
            "/api/v1/providers/anthropic/credentials",
            json={"name": "key", "api_key": "test", "base_url": gateway if redirect else metadata},
        )
        assert created.status_code == 201
        source = http.get(f"{gateway}/v1/models").respond(307, headers={"location": f"{metadata}/v1/models"})
        target = http.get(f"{metadata}/v1/models")
        response = client.post("/api/v1/providers/anthropic/test")

    assert response.status_code == 200
    assert response.json()["error_code"] == "invalid_endpoint"
    assert source.call_count == int(redirect)
    assert not target.called


def test_multi_plan_channels_coexist_independently_with_billing_mode(custom_providers_app_session_factory):
    app = _make_app(custom_providers_app_session_factory)
    with TestClient(app) as client:
        c_payg = client.post(
            "/api/v1/providers/ark/credentials",
            json={"name": "Ark PAYG", "api_key": "sk-ark-payg"},
        )
        assert c_payg.status_code == 201
        assert c_payg.json()["billing_mode"] == "metered"

        c_agent = client.post(
            "/api/v1/providers/ark-agent-plan/credentials",
            json={"name": "Ark Agent", "api_key": "sk-ark-agent"},
        )
        assert c_agent.status_code == 201
        assert c_agent.json()["billing_mode"] == "subscription"

        c_coding = client.post(
            "/api/v1/providers/ark-coding-plan/credentials",
            json={"name": "Ark Coding", "api_key": "sk-ark-coding", "billing_mode": "metered"},
        )
        assert c_coding.status_code == 201
        probe = client.post("/api/v1/providers/ark-coding-plan/test")
        assert probe.status_code == 200
        assert probe.json()["error_code"] == "unsupported"
        coding_id = c_coding.json()["id"]
        assert c_coding.json()["billing_mode"] == "metered"
        [created] = client.get("/api/v1/providers/ark-coding-plan/credentials").json()["credentials"]
        assert created["billing_mode"] == "metered"

        patch_resp = client.patch(
            f"/api/v1/providers/ark-coding-plan/credentials/{coding_id}",
            json={"billing_mode": "subscription"},
        )
        assert patch_resp.status_code == 204
        listed = client.get("/api/v1/providers/ark-coding-plan/credentials").json()["credentials"]
        assert listed[0]["billing_mode"] == "subscription"

        by_id = {p["id"]: p for p in client.get("/api/v1/providers").json()["providers"]}
        assert by_id["ark"]["status"] == "ready"
        assert by_id["ark-agent-plan"]["status"] == "ready"
        assert by_id["ark-coding-plan"]["status"] == "ready"


def test_vertex_credential_upload_and_edit_billing_mode(custom_providers_app_session_factory):
    app = _make_app(custom_providers_app_session_factory)
    path = "/api/v1/providers/gemini-vertex/credentials"
    contents = b'{"project_id":"test-vertex"}'
    with TestClient(app) as client:
        uploaded = client.post(
            f"{path}/upload",
            params={"name": "Vertex plan", "billing_mode": "subscription"},
            files={"file": ("vertex.json", contents, "application/json")},
        )
        assert uploaded.status_code == 201
        credential = uploaded.json()
        assert credential["billing_mode"] == "subscription"
        updated = client.patch(f"{path}/{credential['id']}", json={"name": "Vertex API", "billing_mode": "metered"})
        assert updated.status_code == 204
        [saved] = client.get(path).json()["credentials"]
        assert (saved["name"], saved["billing_mode"]) == ("Vertex API", "metered")
        assert credential["credentials_filename"]
        assert saved["credentials_filename"] == credential["credentials_filename"]


def test_custom_provider_anthropic_discovery_connectivity_and_billing_mode(custom_providers_app_session_factory):
    app = _make_app(custom_providers_app_session_factory)
    with TestClient(app) as client:
        with capture_http(assert_all_called=True) as http:
            http.get("https://relay.example.com/v1/models").respond(
                json={"data": [{"id": "claude-sonnet-4-6", "display_name": "Claude Sonnet 4.6"}]}
            )
            disc = client.post(
                "/api/v1/custom-providers/discover",
                json={
                    "discovery_format": "anthropic",
                    "base_url": "https://relay.example.com",
                    "api_key": "sk-ant-relay",
                },
            )
            assert disc.status_code == 200
            models = disc.json()["models"]
            assert len(models) == 1
            assert models[0]["model_id"] == "claude-sonnet-4-6"
            assert models[0]["endpoint"] == "anthropic-messages"

            http.get("https://relay.example.com/v1/models").respond(json={"data": []})
            conn = client.post(
                "/api/v1/custom-providers/test",
                json={
                    "discovery_format": "anthropic",
                    "base_url": "https://relay.example.com",
                    "api_key": "sk-ant-relay",
                },
            )
            assert conn.status_code == 200
            assert conn.json()["success"] is True

        created = client.post(
            "/api/v1/custom-providers",
            json={
                "display_name": "Anthropic Relay",
                "discovery_format": "anthropic",
                "base_url": "https://relay.example.com",
                "api_key": "sk-ant-relay",
                "billing_mode": "subscription",
                "models": [
                    {
                        "model_id": "claude-sonnet-4-6",
                        "display_name": "Claude Sonnet 4.6",
                        "endpoint": "anthropic-messages",
                        "is_default": True,
                        "is_enabled": True,
                    }
                ],
            },
        )
        assert created.status_code == 201
        body = created.json()
        assert body["discovery_format"] == "anthropic"
        assert body["billing_mode"] == "subscription"
        assert body["models"][0]["agent_protocols"] == ["anthropic"]
        assert body["models"][0]["default_agent_protocol"] == "anthropic"

        pid = body["id"]
        updated = client.put(
            f"/api/v1/custom-providers/{pid}",
            json={
                "display_name": "Anthropic Relay",
                "base_url": "https://relay.example.com",
                "billing_mode": "metered",
            },
        )
        assert updated.status_code == 200
        assert updated.json()["billing_mode"] == "metered"


def test_provider_projection_follows_locale_credentials_and_catalog(custom_providers_app_session_factory, monkeypatch):
    from unittest.mock import Mock

    from lib.catalog import query as catalog

    caps = Mock(wraps=providers._video_model_caps)
    monkeypatch.setattr(providers, "_video_model_caps", caps)
    with TestClient(_make_app(custom_providers_app_session_factory)) as client:

        def read(locale="zh"):
            response = client.get("/api/v1/providers", headers={"accept-language": locale})
            return {p["id"]: p for p in response.json()["providers"]}

        first = read()
        cold = caps.call_count
        assert cold > 0
        assert read() == first
        assert caps.call_count == cold
        assert read("en")["dashscope"]["vendor_name"] != first["dashscope"]["vendor_name"]
        monkeypatch.setattr(sponsors, "SPONSOR_PRESETS", {})
        assert client.get("/api/v1/providers").json()["sponsors"] == []
        assert client.post("/api/v1/providers/openai/credentials", json={"name": "key", "api_key": "test"}).is_success
        assert read()["openai"]["credential_count"] == 1
        try:
            catalog.install_user_added_models(
                [catalog.UserAddedModel(provider_id="openai", model_id="local-chat", media_type="text")]
            )
            assert "local-chat" in read()["openai"]["models"]
        finally:
            catalog.install_user_added_models(())
        assert "local-chat" not in read()["openai"]["models"]
