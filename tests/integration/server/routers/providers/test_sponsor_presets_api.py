"""赞助商预设经真实接口落库：新建、获取模型与按 ID 添加都把预设给出的调用端点与路径覆盖存进普通模型行。

预设下线后，已保存的行原样读回，并能作为普通自定义供应商整表保存。
"""

from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient

from lib.config import sponsors
from lib.db import bind_runtime_database
from server.routers.providers import provider_models
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.http_capture import capture_http

ROOT = "https://api.modelgo.ai"
SEEDREAM_PATHS = {"generate": "/v1/images/generations"}
MINIMAX_H3_PATHS = {"submit": "/minimax/v2/video_generation", "poll": "/minimax/v2/video_generation/{{ task_id }}"}
EXPECTED = {
    "MiniMax-H3": ("minimax-h3", MINIMAX_H3_PATHS),
    "claude-sonnet-5.5": ("anthropic-messages", None),
    "doubao-seedream-5.0-flash": ("ark-seedream-4", SEEDREAM_PATHS),
    "gemini-3.5-flash": ("openai-chat", None),
    "gpt-5.4": ("openai-responses", None),
}

METASO_ROOT = "https://metaso.cn"
METASO_MODELS_URL = f"{METASO_ROOT}/api/minimax/v1/models"
METASO_H3_PATHS = {
    "submit": "/api/minimax/v2/video_generation",
    "poll": "/api/minimax/v2/query/video_generation/{{ task_id }}",
}
METASO_EXPECTED = {
    "MiniMax-H3": ("minimax-h3", METASO_H3_PATHS),
    "seedance-2.0": ("minimax-h3", METASO_H3_PATHS),
    "seedance-2.5": ("minimax-h3", METASO_H3_PATHS),
    "happywan": ("minimax-h3", METASO_H3_PATHS),
}


@pytest.fixture
def client(custom_providers_app, custom_providers_app_session_factory) -> Generator[TestClient]:
    custom_providers_app.include_router(provider_models.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    engine = custom_providers_app_session_factory.kw["bind"]
    with bind_runtime_database(engine=engine), TestClient(custom_providers_app) as test_client:
        yield test_client


def _create(client: TestClient, models: list[dict]) -> int:
    body = {"display_name": "ModelGo", "discovery_format": "openai", "base_url": ROOT, "api_key": "k", "models": models}
    resp = client.post("/api/v1/custom-providers", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _saved(client: TestClient, provider_id: int) -> dict[str, tuple[str, dict | None]]:
    models = client.get(f"/api/v1/custom-providers/{provider_id}").json()["models"]
    return {m["model_id"]: (m["endpoint"], m["path_overrides"]) for m in models}


def _list_models(*model_ids: str):
    return {"data": [{"id": model_id} for model_id in model_ids]}


def test_new_modelgo_provider_saves_discovered_endpoints_and_paths(client: TestClient):
    with capture_http() as http:
        http.get(f"{ROOT}/v1/models").respond(json=_list_models(*EXPECTED))
        found = client.post(
            "/api/v1/custom-providers/discover", json={"discovery_format": "openai", "base_url": ROOT, "api_key": "k"}
        ).json()["models"]
    keys = ("model_id", "display_name", "endpoint", "is_default", "path_overrides")
    provider_id = _create(client, [{key: m[key] for key in keys} for m in found])

    assert _saved(client, provider_id) == EXPECTED


def test_metaso_discovery_hits_preset_models_url_and_routes_video_models(client: TestClient):
    """发现请求按预设 discovery_base_url 打到 /api/minimax/v1/models，视频模型统一落到 minimax-h3 并带路径覆盖。"""
    with capture_http() as http:
        http.get(METASO_MODELS_URL).respond(json=_list_models(*METASO_EXPECTED))
        found = client.post(
            "/api/v1/custom-providers/discover",
            json={"discovery_format": "openai", "base_url": METASO_ROOT, "api_key": "k"},
        ).json()["models"]
    saved = {m["model_id"]: (m["endpoint"], m["path_overrides"]) for m in found}

    assert saved == METASO_EXPECTED


def test_existing_modelgo_provider_applies_preset_and_survives_sunset(client: TestClient, monkeypatch):
    provider_id = _create(client, [{"model_id": "glm-5.3", "display_name": "glm-5.3", "endpoint": "openai-chat"}])
    with capture_http() as http:
        http.get(f"{ROOT}/v1/models").respond(json=_list_models("MiniMax-H3", "doubao-seedream-5.0-flash", "gpt-5.4"))
        assert client.post(f"/api/v1/providers/custom-{provider_id}/models/sync").json()["added"] == 3
    for model_id in ("claude-sonnet-5.5", "gemini-3.5-flash"):
        resp = client.post(f"/api/v1/providers/custom-{provider_id}/models", json={"model_id": model_id})
        assert resp.status_code == 201, resp.text
    saved = _saved(client, provider_id)
    assert saved == {"glm-5.3": ("openai-chat", None), **EXPECTED}

    monkeypatch.setattr(sponsors, "SPONSOR_PRESETS", {})
    models = client.get(f"/api/v1/custom-providers/{provider_id}").json()["models"]
    resp = client.put(
        f"/api/v1/custom-providers/{provider_id}",
        json={
            "display_name": "ModelGo",
            "base_url": ROOT,
            "models": [
                {key: m[key] for key in ("model_id", "display_name", "endpoint", "is_default", "path_overrides")}
                for m in models
            ],
            "image_max_workers": None,
            "video_max_workers": None,
            "audio_max_workers": None,
        },
    )
    assert resp.status_code == 200, resp.text
    assert _saved(client, provider_id) == saved
