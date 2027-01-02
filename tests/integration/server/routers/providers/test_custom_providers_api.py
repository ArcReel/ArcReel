"""自定义供应商管理 API 测试。

通过 TestClient + dependency_overrides 测试 CRUD、模型管理、
模型发现和连接测试端点。使用内存 SQLite 数据库。
"""

from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from lib.catalog import query as catalog
from lib.config.recommended_models import FROZEN_SETTING_KEY
from lib.config.service import ConfigService
from lib.project.project_manager import ProjectManager
from tests.catalog_support import install_catalog, with_entry_changes
from tests.factories import comfyui_endpoint_definition, custom_endpoint_definition
from tests.fakes import use_project_manager
from tests.http_capture import capture_http, only_request
from tests.integration.server.routers.providers.client_support import concurrent_starter_seed
from tests.integration.server.routers.providers.support import store_endpoint


class TestCreateProvider:
    def test_create_returns_201_and_masked_structure(self, provider_client: TestClient):
        resp = provider_client.post(
            "/api/v1/custom-providers",
            json={
                "display_name": "Test Provider",
                "discovery_format": "openai",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-test-key-12345678",
                "models": [
                    {
                        "model_id": "gpt-4",
                        "display_name": "GPT-4",
                        "endpoint": "openai-chat",
                    }
                ],
            },
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["display_name"] == "Test Provider"
        assert body["discovery_format"] == "openai"
        assert body["base_url"] == "https://api.example.com/v1"
        assert "sk-test-key-12345678" not in body["api_key_masked"]
        assert body["api_key_masked"].startswith("sk-t")
        assert len(body["models"]) == 1
        assert body["models"][0]["model_id"] == "gpt-4"
        assert "created_at" in body

    @pytest.mark.parametrize("model_id", [".", "..", "a/../b", "a/./b"])
    def test_rejects_model_id_with_dot_segment(self, provider_client: TestClient, model_id: str):
        resp = provider_client.post(
            "/api/v1/custom-providers",
            json={
                "display_name": "Test Provider",
                "discovery_format": "openai",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-test-key-12345678",
                "models": [{"model_id": model_id, "display_name": "x", "endpoint": "openai-chat"}],
            },
        )
        assert resp.status_code == 422
        assert provider_client.get("/api/v1/custom-providers").json() == {"providers": []}


class TestDiscoverModels:
    def test_discover_refuses_a_metadata_destination_with_a_redacted_reason(self, provider_client: TestClient):
        """出站目的地被拒按 502 回显，正文是截断脱敏后的失败串，与上游故障同一条出口。"""
        with capture_http() as router:
            route = router.get("http://169.254.169.254/v1/models").respond(json={"data": []})
            resp = provider_client.post(
                "/api/v1/custom-providers/discover",
                json={"discovery_format": "anthropic", "base_url": "http://169.254.169.254", "api_key": "sk-secret"},
            )
        assert route.call_count == 0
        assert resp.status_code == 502
        detail = resp.json()["detail"]
        assert "disallowed address" in detail
        assert "sk-secret" not in detail

    def test_discover_rejects_credential_bearing_base_url(self, provider_client: TestClient):
        """带查询串 / 权限段凭证的 anthropic base_url 在发起请求前就被拒，回给前端的文案不含凭证。"""
        base_url = "https://ant-user:sk-leaked-userinfo@relay.example.com/anthropic?api_key=sk-leaked-query"
        with capture_http() as http:
            route = http.get(host="relay.example.com").respond(status_code=401, text="unauthorized")
            resp = provider_client.post(
                "/api/v1/custom-providers/discover",
                json={
                    "discovery_format": "anthropic",
                    "base_url": base_url,
                    "api_key": "sk-ant",
                },
            )

        assert route.call_count == 0
        assert resp.status_code == 422
        detail = resp.json()["detail"]
        assert "sk-leaked-userinfo" not in detail
        assert "sk-leaked-query" not in detail


def _openai_models_page(count: int) -> dict[str, object]:
    """OpenAI ``GET /models`` 的响应体形状。"""
    return {"object": "list", "data": [{"id": f"m{i}", "object": "model"} for i in range(count)]}


class TestConnectionTest:
    @pytest.mark.parametrize(("status", "error_code"), [(200, None), (403, "permission_denied"), (503, "unknown")])
    def test_anthropic_probe_retries_after_closing_401_and_limits_body(self, provider_client, status, error_code):
        from lib.backends.artifact_download_guard import ERROR_BODY_MAX_BYTES

        class ProbeBody(httpx2.AsyncByteStream):
            def __init__(self, *, allow_error_prefix=False):
                self.allow_error_prefix = allow_error_prefix
                self.closed = False

            async def __aiter__(self):
                if self.allow_error_prefix:
                    yield b"x" * ERROR_BODY_MAX_BYTES
                pytest.fail("probe read beyond the allowed response body")

            async def aclose(self):
                self.closed = True

        unauthorized = ProbeBody()
        final = ProbeBody(allow_error_prefix=status != 200)

        def respond(request):
            if "x-api-key" in request.headers:
                return httpx2.Response(401, stream=unauthorized)
            assert unauthorized.closed
            assert request.headers["authorization"] == "Bearer test"
            assert "x-api-key" not in request.headers
            return httpx2.Response(status, stream=final)

        with capture_http() as http:
            route = http.get("https://relay.example.com/v1/models").mock(side_effect=respond)
            response = provider_client.post(
                "/api/v1/custom-providers/test",
                json={"discovery_format": "anthropic", "base_url": "https://relay.example.com", "api_key": "test"},
            )
        assert route.call_count == 2
        assert final.closed
        assert response.status_code == 200
        assert response.json()["success"] is (status == 200)
        assert response.json()["error_code"] == error_code

    def test_openai_empty_api_key_omits_authorization_header(
        self, provider_client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-env-should-not-leak")
        with capture_http(assert_all_called=True) as http:
            route = http.get("https://local.example.invalid/v1/models").respond(json=_openai_models_page(1))
            resp = provider_client.post(
                "/api/v1/custom-providers/test",
                json={
                    "discovery_format": "openai",
                    "base_url": "https://local.example.invalid",
                    "api_key": "",
                },
            )
        assert resp.status_code == 200
        assert resp.json()["success"] is True
        assert "authorization" not in only_request(route).headers

    def test_stored_provider_check_uses_saved_credentials_and_returns_404_when_missing(
        self, provider_client: TestClient
    ):
        missing_resp = provider_client.post("/api/v1/custom-providers/9999/test")
        assert missing_resp.status_code == 404

        created = provider_client.post("/api/v1/custom-providers", json=_PROVIDER_PAYLOAD).json()
        with capture_http(assert_all_called=True) as http:
            route = http.get("https://api.example.com/v1/models").respond(status_code=403, json={"error": "forbidden"})
            resp = provider_client.post(f"/api/v1/custom-providers/{created['id']}/test")
        assert only_request(route).headers["authorization"] == "Bearer sk-regression-1234"
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is False
        assert body["operation"] == "list_models"
        assert body["error_code"] == "permission_denied"
        assert "列出模型" in body["message"]


_PROVIDER_PAYLOAD = {
    "display_name": "Regression Test",
    "discovery_format": "openai",
    "base_url": "https://api.example.com/v1",
    "api_key": "sk-regression-1234",
    "models": [
        {
            "model_id": "gpt-4o",
            "display_name": "GPT-4o",
            "endpoint": "openai-chat",
            "is_default": True,
            "is_enabled": True,
        },
        {
            "model_id": "dall-e-3",
            "display_name": "DALL-E 3",
            "endpoint": "openai-images",
            "is_default": True,
            "is_enabled": True,
        },
    ],
}


async def test_custom_defaults_prefer_enabled_callable_models_and_preserve_prior_choices(
    provider_client, db_session, monkeypatch
):
    install_catalog(
        monkeypatch, with_entry_changes(catalog.factory_snapshot(), "dashscope", "wan2.7-r2v", discontinued=True)
    )
    svc = ConfigService(db_session)
    await svc.set_setting(FROZEN_SETTING_KEY, "[]")
    await db_session.commit()
    models = [
        {"model_id": "first", "display_name": "First", "endpoint": "openai-images"},
        {"model_id": "preferred", "display_name": "Preferred", "endpoint": "openai-images", "is_default": True},
        {"model_id": "wan2.7-r2v", "display_name": "Retired", "endpoint": "openai-video", "is_default": True},
        {"model_id": "disabled", "display_name": "Disabled", "endpoint": "newapi-video", "is_enabled": False},
        {"model_id": "clip", "display_name": "Clip", "endpoint": "newapi-video"},
        {"model_id": "later", "display_name": "Later", "endpoint": "newapi-video"},
        {"model_id": "reader", "display_name": "Reader", "endpoint": "openai-tts", "is_enabled": False},
        {"model_id": "chat", "display_name": "Chat", "endpoint": "openai-chat"},
    ]
    created = provider_client.post("/api/v1/custom-providers", json={**_PROVIDER_PAYLOAD, "models": models})
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    assert await svc.get_setting("default_image_backend") == f"custom-{pid}/preferred"
    assert await svc.get_setting("default_video_backend") == f"custom-{pid}/clip"
    assert not await svc.get_setting("default_audio_backend")
    assert not await svc.get_setting("default_text_backend")
    assert not await svc.get_setting("default_decision_backend")

    by_id = {model["model_id"]: model for model in models}
    by_id["first"]["is_default"] = True
    by_id["preferred"]["is_default"] = False
    by_id["reader"]["is_enabled"] = True
    updated = provider_client.put(f"/api/v1/custom-providers/{pid}", json={**_PROVIDER_PAYLOAD, "models": models})
    assert updated.status_code == 200, updated.text
    assert await svc.get_setting("default_audio_backend") == f"custom-{pid}/reader"
    assert await svc.get_setting("default_image_backend") == f"custom-{pid}/preferred"


class TestDeleteProviderCleansGlobalSettings:
    """删除 provider 时应清理全局 DB 中引用该 provider 的 default_*_backend。"""

    async def test_global_settings_cleaned_on_delete(self, provider_client: TestClient, db_session: AsyncSession):
        resp = provider_client.post("/api/v1/custom-providers", json=_PROVIDER_PAYLOAD)
        pid = resp.json()["id"]

        svc = ConfigService(db_session)
        await svc.set_setting("default_text_backend", f"custom-{pid}/gpt-4o")
        await svc.set_setting("default_image_backend", f"custom-{pid}/dall-e-3")
        await svc.set_setting("default_audio_backend", f"custom-{pid}/tts-1")
        await svc.set_setting("default_video_backend_i2v", f"custom-{pid}/video")
        await svc.set_setting("default_video_backend_r2v", f"custom-{pid}/video")
        await svc.set_setting("default_decision_backend", f"custom-{pid}/decision")
        await svc.set_setting("default_video_backend", "gemini-aistudio/veo-3")
        await db_session.commit()

        del_resp = provider_client.delete(f"/api/v1/custom-providers/{pid}")
        assert del_resp.status_code == 204

        assert await svc.get_setting("default_text_backend", "") == f"custom-{pid}/gpt-4o"
        assert await svc.get_setting("default_image_backend", "") == ""
        assert await svc.get_setting("default_audio_backend", "") == ""
        assert await svc.get_setting("default_video_backend_i2v", "") == ""
        assert await svc.get_setting("default_video_backend_r2v", "") == ""
        assert await svc.get_setting("default_decision_backend", "") == ""
        assert await svc.get_setting("default_video_backend", "") == "gemini-aistudio/veo-3"


class TestDeleteProviderCleansProjectRefs:
    """删除 provider 时应清理项目级 project.json 中的悬空引用。"""

    def test_project_refs_cleaned_on_delete(self, provider_client: TestClient, monkeypatch, tmp_path: Path):
        resp = provider_client.post("/api/v1/custom-providers", json=_PROVIDER_PAYLOAD)
        pid = resp.json()["id"]
        prefix = f"custom-{pid}/"

        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("project-a")
        pm.create_project_metadata("project-a", "Test")
        meta = pm.load_project("project-a")
        meta.update(
            {
                "text_backend_complex": f"{prefix}gpt-4o",
                "default_text_backend": f"{prefix}gpt-4o-mini",
                "video_backend": f"{prefix}sora-2",
                "video_provider_i2v": f"{prefix}sora-2",
                "video_provider_r2v": f"{prefix}sora-2",
                "audio_backend": f"{prefix}tts-1",
                "image_provider_t2i": "gemini-aistudio/gemini-3.1-flash-image-preview",
            }
        )
        pm.save_project("project-a", meta)

        use_project_manager(monkeypatch, pm)
        del_resp = provider_client.delete(f"/api/v1/custom-providers/{pid}")
        assert del_resp.status_code == 204

        reloaded = pm.load_project("project-a")
        assert reloaded["text_backend_complex"] == f"{prefix}gpt-4o"
        assert reloaded["default_text_backend"] == f"{prefix}gpt-4o-mini"
        assert "video_backend" not in reloaded
        assert "video_provider_i2v" not in reloaded
        assert "video_provider_r2v" not in reloaded
        assert "audio_backend" not in reloaded
        assert reloaded["image_provider_t2i"].startswith("gemini-aistudio/")
        assert reloaded["title"] == "Test"


async def test_replacing_models_clears_only_removed_image_defaults(
    provider_client: TestClient, db_session: AsyncSession
):
    svc = ConfigService(db_session)
    await svc.set_setting(FROZEN_SETTING_KEY, "[]")
    await db_session.commit()
    retained = {"model_id": "retained", "display_name": "Retained", "endpoint": "openai-images"}
    payload = {**_PROVIDER_PAYLOAD, "models": [*_PROVIDER_PAYLOAD["models"], retained]}
    pid = provider_client.post("/api/v1/custom-providers", json=payload).json()["id"]
    other = provider_client.post("/api/v1/custom-providers", json=_PROVIDER_PAYLOAD).json()["id"]
    await svc.set_setting("default_image_backend", f"custom-{pid}/dall-e-3")
    await svc.set_setting("default_image_backend_t2i", f"custom-{pid}/retained")
    await svc.set_setting("default_image_backend_i2i", f"custom-{other}/dall-e-3")
    await db_session.commit()

    response = provider_client.put(
        f"/api/v1/custom-providers/{pid}",
        json={"display_name": "Regression Test", "base_url": "https://api.example.com/v1", "models": [retained]},
    )

    assert response.status_code == 200
    assert await svc.get_setting("default_image_backend", "") == ""
    assert await svc.get_setting("default_image_backend_t2i", "") == f"custom-{pid}/retained"
    assert await svc.get_setting("default_image_backend_i2i", "") == f"custom-{other}/dall-e-3"


def _default_models(endpoints: list[str], video_resolutions: list[str] | None) -> list[dict[str, Any]]:
    return [
        {
            "model_id": f"m{i}",
            "display_name": f"m{i}",
            "endpoint": ep,
            "is_default": True,
            "is_enabled": True,
            **(
                {"capability_overrides": {"resolutions": video_resolutions}}
                if video_resolutions is not None and ep == "newapi-video"
                else {}
            ),
        }
        for i, ep in enumerate(endpoints, start=1)
    ]


def _comfyui_image_definition(*, reference_slots: int) -> dict[str, Any]:
    definition = comfyui_endpoint_definition(media_type="image")
    if reference_slots:
        definition["workflow"]["20"] = {"class_type": "LoadImage", "inputs": {"image": "draft.png"}}
        definition["bindings"]["reference_images"] = [
            {"node": "20", "input": "image", "class_type": "LoadImage"}
        ] * reference_slots
    return definition


def _post_default_models(
    client: TestClient,
    endpoints: list[str],
    *,
    discovery_format: str = "openai",
    video_resolutions: list[str] | None = None,
):
    payload = {
        "display_name": "Defaults Provider",
        "discovery_format": discovery_format,
        "base_url": "https://relay.example.com/v1",
        "api_key": "sk-test",
        "models": _default_models(endpoints, video_resolutions),
    }
    return client.post("/api/v1/custom-providers", json=payload)


def test_default_models_can_span_media_types_and_split_image_capabilities(provider_client: TestClient):
    response = _post_default_models(
        provider_client,
        ["openai-chat", "openai-images-generations", "openai-images-edits", "newapi-video"],
        video_resolutions=["720p", "1080p"],
    )
    assert response.status_code == 201, response.text
    models = {row["model_id"]: row for row in response.json()["models"]}
    assert {model_id: model["is_default"] for model_id, model in models.items()} == {
        "m1": True,
        "m2": True,
        "m3": True,
        "m4": True,
    }
    assert models["m4"]["resolutions"] == ["720p", "1080p"]


@pytest.mark.parametrize(
    "endpoints",
    [
        ["openai-chat", "gemini-generate"],
        ["openai-images-generations", "openai-images-generations"],
        ["openai-images", "openai-images-generations"],
    ],
    ids=[
        "two-cross-endpoint-text-defaults",
        "two-generations-defaults",
        "wildcard-and-split-defaults",
    ],
)
def test_builtin_endpoint_conflicting_defaults_return_422_and_persist_nothing(
    provider_client: TestClient, endpoints: list[str]
):
    resp = _post_default_models(provider_client, endpoints)
    assert resp.status_code == 422, resp.text
    assert "默认模型" in resp.json()["detail"]
    assert provider_client.get("/api/v1/custom-providers").json() == {"providers": []}


async def test_custom_endpoint_default_uniqueness_uses_resolved_media_type(
    provider_client: TestClient, custom_providers_app_session_factory
):
    audio_a = await store_endpoint(custom_providers_app_session_factory, custom_endpoint_definition(media_type="audio"))
    audio_b = await store_endpoint(custom_providers_app_session_factory, custom_endpoint_definition(media_type="audio"))
    video_c = await store_endpoint(custom_providers_app_session_factory, custom_endpoint_definition(media_type="video"))

    same_lane = _post_default_models(provider_client, [audio_a, audio_b])
    assert same_lane.status_code == 422, same_lane.text
    assert provider_client.get("/api/v1/custom-providers").json() == {"providers": []}

    split_lanes = _post_default_models(provider_client, [audio_a, video_c])
    assert split_lanes.status_code == 201, split_lanes.text
    assert {m["model_id"]: m["is_default"] for m in split_lanes.json()["models"]} == {"m1": True, "m2": True}


async def test_custom_image_endpoint_without_capabilities_allows_one_default_but_rejects_two(
    provider_client: TestClient, custom_providers_app_session_factory
):
    img_a = await store_endpoint(custom_providers_app_session_factory, custom_endpoint_definition(media_type="image"))
    img_b = await store_endpoint(custom_providers_app_session_factory, custom_endpoint_definition(media_type="image"))

    two = _post_default_models(provider_client, [img_a, img_b])
    assert two.status_code == 422, two.text
    assert provider_client.get("/api/v1/custom-providers").json() == {"providers": []}

    one = _post_default_models(provider_client, [img_a])
    assert one.status_code == 201, one.text
    assert [m["is_default"] for m in one.json()["models"]] == [True]


async def test_comfyui_image_endpoint_defaults_separate_by_t2i_and_i2i_capabilities(
    provider_client: TestClient, custom_providers_app_session_factory
):
    t2i_a = await store_endpoint(custom_providers_app_session_factory, _comfyui_image_definition(reference_slots=0))
    t2i_b = await store_endpoint(custom_providers_app_session_factory, _comfyui_image_definition(reference_slots=0))
    i2i = await store_endpoint(custom_providers_app_session_factory, _comfyui_image_definition(reference_slots=1))

    both_t2i = _post_default_models(provider_client, [t2i_a, t2i_b], discovery_format="comfyui")
    assert both_t2i.status_code == 422, both_t2i.text
    assert provider_client.get("/api/v1/custom-providers").json() == {"providers": []}

    split_caps = _post_default_models(provider_client, [t2i_a, i2i], discovery_format="comfyui")
    assert split_caps.status_code == 201, split_caps.text
    assert {m["model_id"]: m["is_default"] for m in split_caps.json()["models"]} == {"m1": True, "m2": True}


class TestProviderSecretReadback:
    def test_stored_api_key_has_no_readback_route(self, provider_client: TestClient):
        """供应商密钥只以掩码形式出现在响应中，不提供按 id 读回明文的路由。"""
        create_resp = provider_client.post(
            "/api/v1/custom-providers",
            json={
                "display_name": "OneAPI",
                "discovery_format": "openai",
                "base_url": "https://oneapi.example.com",
                "api_key": "sk-secret",
                "models": [],
            },
        )
        assert create_resp.status_code == 201
        provider_id = create_resp.json()["id"]

        resp = provider_client.get(f"/api/v1/custom-providers/{provider_id}/credentials")
        assert resp.status_code in (404, 405)
        detail = provider_client.get(f"/api/v1/custom-providers/{provider_id}")
        assert detail.status_code == 200
        assert detail.json()["id"] == provider_id
        assert "sk-secret" not in detail.text


class TestCustomDiscoveryConfigValidation:
    def test_draft_discover_invalid_base_url_returns_localized_422(self, provider_client: TestClient):
        resp = provider_client.post(
            "/api/v1/custom-providers/discover",
            json={"discovery_format": "openai", "base_url": "localhost:8000", "api_key": "sk-test"},
            headers={"Accept-Language": "zh-CN"},
        )
        assert resp.status_code == 422
        detail = resp.json()["detail"]
        assert "connectivity_error_invalid_endpoint" not in detail
        assert "地址" in detail

    async def test_saved_provider_with_empty_base_url_is_rejected_consistently(
        self, provider_client: TestClient, db_session: AsyncSession
    ):
        from fastapi import HTTPException

        from lib.db.repositories.custom_provider_repo import CustomProviderRepository
        from server.routers.providers.custom_providers import discover_custom_provider_models

        provider = await CustomProviderRepository(db_session).create_provider(
            display_name="Empty URL",
            discovery_format="openai",
            base_url="",
            api_key="sk-test",
        )
        await db_session.commit()

        check_resp = provider_client.post(f"/api/v1/custom-providers/{provider.id}/test")
        assert check_resp.status_code == 200
        assert check_resp.json()["success"] is False
        assert check_resp.json()["error_code"] == "invalid_endpoint"

        with pytest.raises(HTTPException) as exc_info:
            await discover_custom_provider_models(db_session, provider.id, lambda key, **_kw: key)
        assert exc_info.value.status_code == 422
        assert exc_info.value.detail == "connectivity_error_invalid_endpoint"


def test_list_custom_providers_response_model_matches_jsonable_encoder_parity(
    provider_client: TestClient,
):
    from fastapi.encoders import jsonable_encoder

    from server.routers.providers.custom_providers import CustomProvidersListResponse

    created = provider_client.post(
        "/api/v1/custom-providers",
        json={
            "display_name": "Parity Relay",
            "discovery_format": "openai",
            "base_url": "https://relay.example.com/v1",
            "api_key": "sk-parity-12345678",
            "models": [
                {"model_id": "gpt-4o", "display_name": "GPT-4o", "endpoint": "openai-chat", "is_default": True},
                {"model_id": "gpt-image-1", "display_name": "Image", "endpoint": "openai-images", "is_default": True},
                {"model_id": "sora-2", "display_name": "Video", "endpoint": "openai-video", "is_default": True},
                {"model_id": "tts-1", "display_name": "Audio", "endpoint": "openai-tts", "is_default": True},
            ],
        },
    )
    assert created.status_code == 201

    listed = provider_client.get("/api/v1/custom-providers")
    assert listed.status_code == 200
    payload = listed.json()
    validated = CustomProvidersListResponse.model_validate(payload)
    assert payload == jsonable_encoder(validated)
    assert len(payload["providers"]) == 1
    assert len(payload["providers"][0]["models"]) == 4


@pytest.mark.parametrize("method", [None, "preset", "manual", "import"])
def test_configuration_events_follow_entry_point_and_saved_models(provider_client, monkeypatch, method):
    from collections import deque

    from lib.telemetry.client import telemetry

    monkeypatch.setattr(telemetry, "_enabled", True)
    monkeypatch.setattr(telemetry, "_queue", deque())
    body = {
        "display_name": "private_name",
        "base_url": "https://tenant.example.org/v1?token=private_query",
        "api_key": "private_key",
        "models": [
            {"model_id": "private_model", "display_name": "private", "endpoint": "openai-chat", "is_enabled": False}
        ],
    }
    path = "/api/v1/custom-providers"
    created = provider_client.post(
        path, json={**body, "discovery_format": "openai", **({"setup_method": method} if method else {})}
    )
    assert created.status_code == 201
    url = f"{path}/{created.json()['id']}"
    assert provider_client.patch(url, json={"api_key": "private_key"}).status_code == 200
    assert provider_client.put(url, json=body).status_code == 200
    assert len(telemetry._queue) == 1
    body["models"][0]["is_enabled"] = True
    assert provider_client.put(url, json=body).status_code == 200
    assert provider_client.patch(url, json={"api_key": "rotated"}).status_code == 200
    assert [(e["event"], e["properties"]) for e in telemetry._queue] == [
        (
            "provider_configured",
            {
                "provider_host": "example.org",
                "provider_kind": "custom",
                "setup_method": entry,
                "has_enabled_model": enabled,
            },
        )
        for entry, enabled in [(method or "unknown", False), ("unknown", True), ("unknown", True)]
    ]

    def fail(*args):
        raise RuntimeError

    monkeypatch.setattr(telemetry, "provider_host", fail)
    assert provider_client.patch(url, json={"api_key": "new_key"}).status_code == 200


def test_duplicate_disabled_empty_model_ids_rejected(provider_client):
    model = {"model_id": "", "display_name": "Draft", "endpoint": "openai-chat", "is_enabled": False}
    response = provider_client.post("/api/v1/custom-providers", json={**_PROVIDER_PAYLOAD, "models": [model, model]})
    assert response.status_code == 422
    assert provider_client.get("/api/v1/custom-providers").json() == {"providers": []}


async def test_split_image_endpoints_seed_each_bucket_and_resolve_both_purposes(
    provider_client: TestClient, custom_providers_app_session_factory
):
    from lib.config.recommended_models import FROZEN_SETTING_KEY
    from lib.config.repository import SystemSettingRepository
    from lib.config.resolver import ConfigResolver
    from lib.video_runtime.image_resolution import ImageRuntime

    async with custom_providers_app_session_factory() as session:
        await SystemSettingRepository(session).upsert(FROZEN_SETTING_KEY, "[]")
        await session.commit()

    created = _post_default_models(
        provider_client,
        ["openai-images-generations", "openai-images-edits"],
    )
    assert created.status_code == 201, created.text
    provider_key = f"custom-{created.json()['id']}"

    async with custom_providers_app_session_factory() as session:
        repo = SystemSettingRepository(session)
        assert await repo.get("default_image_backend", "") == ""
        assert await repo.get("default_image_backend_t2i", "") == f"{provider_key}/m1"
        assert await repo.get("default_image_backend_i2i", "") == f"{provider_key}/m2"

    runtime = ImageRuntime(ConfigResolver(custom_providers_app_session_factory))
    t2i_target = await runtime.resolve({}, None, bucket="t2i")
    i2i_target = await runtime.resolve({}, None, bucket="i2i")
    assert (t2i_target.snapshot.provider_id, t2i_target.snapshot.model_id) == (provider_key, "m1")
    assert (i2i_target.snapshot.provider_id, i2i_target.snapshot.model_id) == (provider_key, "m2")


async def test_split_image_endpoints_preserve_existing_bucket_and_fill_only_missing_bucket(
    provider_client: TestClient, custom_providers_app_session_factory
):
    from lib.config.recommended_models import FROZEN_SETTING_KEY
    from lib.config.repository import SystemSettingRepository

    async with custom_providers_app_session_factory() as session:
        repo = SystemSettingRepository(session)
        await repo.upsert(FROZEN_SETTING_KEY, "[]")
        await repo.upsert("default_image_backend_t2i", "gemini/imagen-4")
        await session.commit()

    created = _post_default_models(provider_client, ["openai-images-generations", "openai-images-edits"])
    assert created.status_code == 201, created.text
    provider_key = f"custom-{created.json()['id']}"

    async with custom_providers_app_session_factory() as session:
        repo = SystemSettingRepository(session)
        assert await repo.get("default_image_backend", "") == ""
        assert await repo.get("default_image_backend_t2i", "") == "gemini/imagen-4"
        assert await repo.get("default_image_backend_i2i", "") == f"{provider_key}/m2"


async def test_custom_provider_survives_starter_seed_conflict(db_factory, monkeypatch, provider_client):
    async with concurrent_starter_seed(db_factory, monkeypatch):
        path = "/api/v1/custom-providers"
        response = provider_client.post(
            path,
            json={
                "display_name": "custom",
                "discovery_format": "openai",
                "base_url": "https://example.com/v1",
                "api_key": "test",
                "models": [{"model_id": "a", "display_name": "A", "endpoint": "anthropic-messages"}],
            },
        )
        assert response.status_code == 201
        assert provider_client.get(path).json()["providers"][0]["display_name"] == "custom"
