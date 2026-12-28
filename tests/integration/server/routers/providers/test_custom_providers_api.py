"""自定义供应商管理 API 测试。

通过 TestClient + dependency_overrides 测试 CRUD、模型管理、
模型发现和连接测试端点。使用内存 SQLite 数据库。
"""

from collections.abc import Generator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from lib.config.service import ConfigService
from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository
from lib.project.project_manager import ProjectManager
from tests.factories import comfyui_endpoint_definition, custom_endpoint_definition
from tests.fakes import use_project_manager
from tests.http_capture import capture_http, only_request


@pytest.fixture
def custom_providers_client(custom_providers_app) -> Generator[TestClient]:
    with TestClient(custom_providers_app) as c:
        yield c


class TestCreateProvider:
    def test_create_returns_201_and_masked_structure(self, custom_providers_client: TestClient):
        resp = custom_providers_client.post(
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
    def test_rejects_model_id_with_dot_segment(self, custom_providers_client: TestClient, model_id: str):
        resp = custom_providers_client.post(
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
        assert custom_providers_client.get("/api/v1/custom-providers").json() == {"providers": []}


class TestDiscoverModels:
    def test_discover_refuses_a_metadata_destination_with_a_redacted_reason(self, custom_providers_client: TestClient):
        """出站目的地被拒按 502 回显，正文是截断脱敏后的失败串，与上游故障同一条出口。"""
        with capture_http() as router:
            route = router.get("http://169.254.169.254/v1/models").respond(json={"data": []})
            resp = custom_providers_client.post(
                "/api/v1/custom-providers/discover",
                json={"discovery_format": "anthropic", "base_url": "http://169.254.169.254", "api_key": "sk-secret"},
            )
        assert route.call_count == 0
        assert resp.status_code == 502
        detail = resp.json()["detail"]
        assert "disallowed address" in detail
        assert "sk-secret" not in detail

    def test_discover_rejects_credential_bearing_base_url(self, custom_providers_client: TestClient):
        """带查询串 / 权限段凭证的 anthropic base_url 在发起请求前就被拒，回给前端的文案不含凭证。"""
        base_url = "https://ant-user:sk-leaked-userinfo@relay.example.com/anthropic?api_key=sk-leaked-query"
        with capture_http() as http:
            route = http.get(host="relay.example.com").respond(status_code=401, text="unauthorized")
            resp = custom_providers_client.post(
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
    def test_anthropic_probe_retries_after_closing_401_and_limits_body(
        self, custom_providers_client, status, error_code
    ):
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
            response = custom_providers_client.post(
                "/api/v1/custom-providers/test",
                json={"discovery_format": "anthropic", "base_url": "https://relay.example.com", "api_key": "test"},
            )
        assert route.call_count == 2
        assert final.closed
        assert response.status_code == 200
        assert response.json()["success"] is (status == 200)
        assert response.json()["error_code"] == error_code

    def test_openai_empty_api_key_omits_authorization_header(
        self, custom_providers_client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-env-should-not-leak")
        with capture_http(assert_all_called=True) as http:
            route = http.get("https://local.example.invalid/v1/models").respond(json=_openai_models_page(1))
            resp = custom_providers_client.post(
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

    def test_openai_probe_uses_sponsor_preset_discovery_base_url(self, custom_providers_client: TestClient):
        """接口地址对应赞助商预设时，连通性探针与模型发现同一地址口径（metaso 的模型列表在子路径下）。"""
        with capture_http(assert_all_called=True) as http:
            route = http.get("https://metaso.cn/api/minimax/v1/models").respond(json=_openai_models_page(1))
            resp = custom_providers_client.post(
                "/api/v1/custom-providers/test",
                json={"discovery_format": "openai", "base_url": "https://metaso.cn", "api_key": "k"},
            )
        assert resp.status_code == 200
        assert resp.json()["success"] is True
        assert only_request(route).url == "https://metaso.cn/api/minimax/v1/models"

    def test_stored_provider_check_uses_saved_credentials_and_returns_404_when_missing(
        self, custom_providers_client: TestClient
    ):
        missing_resp = custom_providers_client.post("/api/v1/custom-providers/9999/test")
        assert missing_resp.status_code == 404

        created = custom_providers_client.post("/api/v1/custom-providers", json=_PROVIDER_PAYLOAD).json()
        with capture_http(assert_all_called=True) as http:
            route = http.get("https://api.example.com/v1/models").respond(status_code=403, json={"error": "forbidden"})
            resp = custom_providers_client.post(f"/api/v1/custom-providers/{created['id']}/test")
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


class TestDeleteProviderCleansGlobalSettings:
    """删除 provider 时应清理全局 DB 中引用该 provider 的 default_*_backend。"""

    async def test_global_settings_cleaned_on_delete(
        self, custom_providers_client: TestClient, db_session: AsyncSession
    ):
        resp = custom_providers_client.post("/api/v1/custom-providers", json=_PROVIDER_PAYLOAD)
        pid = resp.json()["id"]

        svc = ConfigService(db_session)
        await svc.set_setting("default_text_backend", f"custom-{pid}/gpt-4o")
        await svc.set_setting("default_image_backend", f"custom-{pid}/dall-e-3")
        await svc.set_setting("default_audio_backend", f"custom-{pid}/tts-1")
        await svc.set_setting("default_video_backend", "gemini-aistudio/veo-3")
        await db_session.commit()

        del_resp = custom_providers_client.delete(f"/api/v1/custom-providers/{pid}")
        assert del_resp.status_code == 204

        assert await svc.get_setting("default_text_backend", "") == f"custom-{pid}/gpt-4o"
        assert await svc.get_setting("default_image_backend", "") == ""
        assert await svc.get_setting("default_audio_backend", "") == ""
        assert await svc.get_setting("default_video_backend", "") == "gemini-aistudio/veo-3"


class TestDeleteProviderCleansProjectRefs:
    """删除 provider 时应清理项目级 project.json 中的悬空引用。"""

    def test_project_refs_cleaned_on_delete(self, custom_providers_client: TestClient, monkeypatch, tmp_path: Path):
        resp = custom_providers_client.post("/api/v1/custom-providers", json=_PROVIDER_PAYLOAD)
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
                "audio_backend": f"{prefix}tts-1",
                "image_provider_t2i": "gemini-aistudio/gemini-3.1-flash-image-preview",
            }
        )
        pm.save_project("project-a", meta)

        use_project_manager(monkeypatch, pm)
        del_resp = custom_providers_client.delete(f"/api/v1/custom-providers/{pid}")
        assert del_resp.status_code == 204

        reloaded = pm.load_project("project-a")
        assert reloaded["text_backend_complex"] == f"{prefix}gpt-4o"
        assert reloaded["default_text_backend"] == f"{prefix}gpt-4o-mini"
        assert "video_backend" not in reloaded
        assert "audio_backend" not in reloaded
        assert reloaded["image_provider_t2i"].startswith("gemini-aistudio/")
        assert reloaded["title"] == "Test"


class TestFullUpdateCleansStaleModelRefs:
    """设置页保存走 PUT /{provider_id} 整表替换模型：全局默认里指向被删模型的键随之清空。"""

    async def test_only_refs_to_deleted_models_of_this_provider_are_cleared(
        self, custom_providers_client: TestClient, db_session: AsyncSession
    ):
        pid = custom_providers_client.post("/api/v1/custom-providers", json=_PROVIDER_PAYLOAD).json()["id"]
        other_pid = custom_providers_client.post("/api/v1/custom-providers", json=_PROVIDER_PAYLOAD).json()["id"]

        svc = ConfigService(db_session)
        await svc.set_setting("default_text_backend", f"custom-{pid}/gpt-4o")
        await svc.set_setting("default_image_backend", f"custom-{pid}/dall-e-3")
        await svc.set_setting("text_backend_simple", f"custom-{other_pid}/gpt-4o")
        await svc.set_setting("default_video_backend_i2v", f"custom-{pid}/gpt-4o")
        await db_session.commit()

        resp = custom_providers_client.put(
            f"/api/v1/custom-providers/{pid}",
            json={
                "display_name": "Regression Test",
                "base_url": "https://api.example.com/v1",
                "models": [
                    {
                        "model_id": "dall-e-3",
                        "display_name": "DALL-E 3",
                        "endpoint": "openai-images",
                        "is_default": True,
                        "is_enabled": True,
                    },
                ],
            },
        )
        assert resp.status_code == 200

        assert await svc.get_setting("default_text_backend", "") == f"custom-{pid}/gpt-4o"
        assert await svc.get_setting("default_image_backend", "") == f"custom-{pid}/dall-e-3"
        assert await svc.get_setting("text_backend_simple", "") == f"custom-{other_pid}/gpt-4o"
        assert await svc.get_setting("default_video_backend_i2v", "") == f"custom-{pid}/gpt-4o"


class TestDuplicateDefaultRejected:
    """不同 media_type 各设一个默认允许；同 media_type 冲突由下方参数化契约统一覆盖。"""

    def test_single_default_per_type_allowed(self, custom_providers_client: TestClient):
        """不同 media_type 各一个 default，期望 201 成功。"""
        resp = custom_providers_client.post(
            "/api/v1/custom-providers",
            json={
                "display_name": "Multi Default Provider",
                "discovery_format": "openai",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-multi-default-12",
                "models": [
                    {
                        "model_id": "text-model",
                        "display_name": "Text Model",
                        "endpoint": "openai-chat",
                        "is_default": True,
                        "is_enabled": True,
                    },
                    {
                        "model_id": "image-model",
                        "display_name": "Image Model",
                        "endpoint": "openai-images",
                        "is_default": True,
                        "is_enabled": True,
                    },
                    {
                        "model_id": "video-model",
                        "capability_overrides": {"resolutions": ["720p", "1080p"]},
                        "display_name": "Video Model",
                        "endpoint": "newapi-video",
                        "is_default": True,
                        "is_enabled": True,
                    },
                ],
            },
        )
        assert resp.status_code == 201
        video = next(row for row in resp.json()["models"] if row["model_id"] == "video-model")
        assert video["resolutions"] == ["720p", "1080p"]


def test_split_image_endpoints_may_both_be_default(custom_providers_client):
    """同 provider 内 -generations 与 -edits 两条都设默认 → 允许（capability 不交叠）。"""
    payload = {
        "display_name": "X",
        "discovery_format": "openai",
        "base_url": "https://x",
        "api_key": "k",
        "models": [
            {
                "model_id": "m1",
                "display_name": "m1",
                "endpoint": "openai-images-generations",
                "is_default": True,
                "is_enabled": True,
            },
            {
                "model_id": "m2",
                "display_name": "m2",
                "endpoint": "openai-images-edits",
                "is_default": True,
                "is_enabled": True,
            },
        ],
    }
    resp = custom_providers_client.post("/api/v1/custom-providers", json=payload)
    assert resp.status_code == 201, resp.text
    defaults = {model["model_id"]: model["is_default"] for model in resp.json()["models"]}
    assert defaults == {"m1": True, "m2": True}


async def _store_custom_endpoint(session_factory, definition: dict[str, Any], *, media_type: str) -> str:
    defn = {**definition, "media_type": media_type}
    async with session_factory() as session:
        row = await CustomEndpointRepository(session).create(
            definition=defn,
            kind=str(defn["kind"]),
            schema_version=str(defn["schema_version"]),
            media_type=media_type,
            display_name=str(defn["meta"]["name"]),
        )
        await session.commit()
        return f"ce-{row.id}"


def _comfyui_image_definition(*, reference_slots: int) -> dict[str, Any]:
    definition = comfyui_endpoint_definition(media_type="image")
    if reference_slots:
        definition["workflow"]["20"] = {"class_type": "LoadImage", "inputs": {"image": "draft.png"}}
        definition["bindings"]["reference_images"] = [
            {"node": "20", "input": "image", "class_type": "LoadImage"}
        ] * reference_slots
    return definition


def _post_default_models(client: TestClient, endpoints: list[str], *, discovery_format: str = "openai"):
    payload = {
        "display_name": "Defaults Provider",
        "discovery_format": discovery_format,
        "base_url": "https://relay.example.com/v1",
        "api_key": "sk-test",
        "models": [
            {
                "model_id": f"m{i}",
                "display_name": f"m{i}",
                "endpoint": ep,
                "is_default": True,
                "is_enabled": True,
            }
            for i, ep in enumerate(endpoints, start=1)
        ],
    }
    return client.post("/api/v1/custom-providers", json=payload)


@pytest.mark.parametrize(
    "endpoints",
    [
        ["openai-chat", "openai-chat"],
        ["openai-chat", "gemini-generate"],
        ["openai-images-generations", "openai-images-generations"],
        ["openai-images", "openai-images-generations"],
    ],
    ids=[
        "two-same-text-defaults",
        "two-cross-endpoint-text-defaults",
        "two-generations-defaults",
        "wildcard-and-split-defaults",
    ],
)
def test_builtin_endpoint_conflicting_defaults_return_422_and_persist_nothing(
    custom_providers_client: TestClient, endpoints: list[str]
):
    resp = _post_default_models(custom_providers_client, endpoints)
    assert resp.status_code == 422, resp.text
    assert "默认模型" in resp.json()["detail"]
    assert custom_providers_client.get("/api/v1/custom-providers").json() == {"providers": []}


async def test_custom_endpoint_default_uniqueness_uses_resolved_media_type(
    custom_providers_client: TestClient, custom_providers_app_session_factory
):
    audio_a = await _store_custom_endpoint(
        custom_providers_app_session_factory, custom_endpoint_definition(), media_type="audio"
    )
    audio_b = await _store_custom_endpoint(
        custom_providers_app_session_factory, custom_endpoint_definition(), media_type="audio"
    )
    video_c = await _store_custom_endpoint(
        custom_providers_app_session_factory, custom_endpoint_definition(), media_type="video"
    )

    same_lane = _post_default_models(custom_providers_client, [audio_a, audio_b])
    assert same_lane.status_code == 422, same_lane.text
    assert custom_providers_client.get("/api/v1/custom-providers").json() == {"providers": []}

    split_lanes = _post_default_models(custom_providers_client, [audio_a, video_c])
    assert split_lanes.status_code == 201, split_lanes.text
    assert {m["model_id"]: m["is_default"] for m in split_lanes.json()["models"]} == {"m1": True, "m2": True}


async def test_custom_image_endpoint_without_capabilities_allows_one_default_but_rejects_two(
    custom_providers_client: TestClient, custom_providers_app_session_factory
):
    img_a = await _store_custom_endpoint(
        custom_providers_app_session_factory, custom_endpoint_definition(), media_type="image"
    )
    img_b = await _store_custom_endpoint(
        custom_providers_app_session_factory, custom_endpoint_definition(), media_type="image"
    )

    two = _post_default_models(custom_providers_client, [img_a, img_b])
    assert two.status_code == 422, two.text
    assert custom_providers_client.get("/api/v1/custom-providers").json() == {"providers": []}

    one = _post_default_models(custom_providers_client, [img_a])
    assert one.status_code == 201, one.text
    assert [m["is_default"] for m in one.json()["models"]] == [True]


async def test_comfyui_image_endpoint_defaults_separate_by_t2i_and_i2i_capabilities(
    custom_providers_client: TestClient, custom_providers_app_session_factory
):
    t2i_a = await _store_custom_endpoint(
        custom_providers_app_session_factory, _comfyui_image_definition(reference_slots=0), media_type="image"
    )
    t2i_b = await _store_custom_endpoint(
        custom_providers_app_session_factory, _comfyui_image_definition(reference_slots=0), media_type="image"
    )
    i2i = await _store_custom_endpoint(
        custom_providers_app_session_factory, _comfyui_image_definition(reference_slots=1), media_type="image"
    )

    both_t2i = _post_default_models(custom_providers_client, [t2i_a, t2i_b], discovery_format="comfyui")
    assert both_t2i.status_code == 422, both_t2i.text
    assert custom_providers_client.get("/api/v1/custom-providers").json() == {"providers": []}

    split_caps = _post_default_models(custom_providers_client, [t2i_a, i2i], discovery_format="comfyui")
    assert split_caps.status_code == 201, split_caps.text
    assert {m["model_id"]: m["is_default"] for m in split_caps.json()["models"]} == {"m1": True, "m2": True}


class TestProviderSecretReadback:
    def test_stored_api_key_has_no_readback_route(self, custom_providers_client: TestClient):
        """供应商密钥只以掩码形式出现在响应中，不提供按 id 读回明文的路由。"""
        create_resp = custom_providers_client.post(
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

        resp = custom_providers_client.get(f"/api/v1/custom-providers/{provider_id}/credentials")
        assert resp.status_code in (404, 405)
        detail = custom_providers_client.get(f"/api/v1/custom-providers/{provider_id}")
        assert "sk-secret" not in detail.text


class TestCustomDiscoveryConfigValidation:
    def test_draft_discover_invalid_base_url_returns_localized_422(self, custom_providers_client: TestClient):
        resp = custom_providers_client.post(
            "/api/v1/custom-providers/discover",
            json={"discovery_format": "openai", "base_url": "localhost:8000", "api_key": "sk-test"},
            headers={"Accept-Language": "zh-CN"},
        )
        assert resp.status_code == 422
        detail = resp.json()["detail"]
        assert "connectivity_error_invalid_endpoint" not in detail
        assert "地址" in detail

    async def test_saved_provider_with_empty_base_url_is_rejected_consistently(
        self, custom_providers_client: TestClient, db_session: AsyncSession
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

        check_resp = custom_providers_client.post(f"/api/v1/custom-providers/{provider.id}/test")
        assert check_resp.status_code == 200
        assert check_resp.json()["success"] is False
        assert check_resp.json()["error_code"] == "invalid_endpoint"

        with pytest.raises(HTTPException) as exc_info:
            await discover_custom_provider_models(db_session, provider.id, lambda key, **_kw: key)
        assert exc_info.value.status_code == 422
        assert exc_info.value.detail == "connectivity_error_invalid_endpoint"
