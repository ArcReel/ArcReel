"""
供应商配置管理 API 测试。

通过 TestClient + dependency_overrides 测试 GET/PATCH/POST /api/v1/providers 端点，
无需实际数据库或应用启动。
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.config.service import ConfigService, ProviderStatus
from lib.db import get_async_session
from lib.db.models.credential import ProviderCredential
from lib.db.repositories.credential_repository import CredentialRepository
from server.http.dependencies import get_config_service
from server.http.i18n import get_translator
from server.routers.providers import providers
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.factories import make_translator
from tests.http_capture import capture_http, only_request


def _make_app(mock_svc: ConfigService) -> FastAPI:
    """创建绑定 mock ConfigService 的最小 FastAPI 应用。"""
    app = FastAPI()

    app.dependency_overrides[get_config_service] = lambda: mock_svc

    override_auth(app)
    app.include_router(providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return app


def _make_client(mock_svc: ConfigService) -> TestClient:
    return TestClient(_make_app(mock_svc))


class TestListProviders:
    def _mock_svc(self) -> ConfigService:
        svc = MagicMock(spec=ConfigService)
        svc.get_all_providers_status = AsyncMock(
            return_value=[
                ProviderStatus(
                    name="gemini-aistudio",
                    display_name="AI Studio",
                    status="ready",
                    media_types=["video", "image"],
                    capabilities=["text_to_video", "image_to_video"],
                    required_keys=["api_key"],
                    credential_count=1,
                ),
                ProviderStatus(
                    name="ark",
                    display_name="火山方舟",
                    status="unconfigured",
                    media_types=["video", "image"],
                    capabilities=["text_to_video"],
                    required_keys=["api_key"],
                    credential_count=0,
                ),
            ]
        )
        return svc

    def test_returns_200(self):
        with _make_client(self._mock_svc()) as client:
            resp = client.get("/api/v1/providers")
        assert resp.status_code == 200

    def test_contains_providers_key(self):
        with _make_client(self._mock_svc()) as client:
            resp = client.get("/api/v1/providers")
        body = resp.json()
        assert "providers" in body

    def test_provider_count(self):
        with _make_client(self._mock_svc()) as client:
            resp = client.get("/api/v1/providers")
        body = resp.json()
        assert len(body["providers"]) == 2

    def test_provider_structure(self):
        with _make_client(self._mock_svc()) as client:
            resp = client.get("/api/v1/providers")
        first = resp.json()["providers"][0]
        assert first["id"] == "gemini-aistudio"
        assert first["display_name"] == "AI Studio"
        assert first["status"] == "ready"
        assert "video" in first["media_types"]

    def test_provider_without_translation_keeps_source_name(self):
        svc = MagicMock(spec=ConfigService)
        svc.get_all_providers_status = AsyncMock(
            return_value=[
                ProviderStatus(
                    name="untranslated-provider",
                    display_name="Original Provider Name",
                    status="ready",
                    media_types=[],
                    capabilities=[],
                    required_keys=[],
                    credential_count=0,
                )
            ]
        )

        with _make_client(svc) as client:
            resp = client.get("/api/v1/providers", headers={"accept-language": "en"})

        assert resp.json()["providers"][0]["display_name"] == "Original Provider Name"

    def test_unconfigured_provider(self):
        with _make_client(self._mock_svc()) as client:
            resp = client.get("/api/v1/providers")
        second = resp.json()["providers"][1]
        assert second["status"] == "unconfigured"

    def _mock_svc_with_models(self) -> ConfigService:
        """构造带 models 字段的 ProviderStatus，用于校验 ModelInfoResponse 透传。"""
        svc = MagicMock(spec=ConfigService)
        svc.get_all_providers_status = AsyncMock(
            return_value=[
                ProviderStatus(
                    name="gemini-aistudio",
                    display_name="AI Studio",
                    status="ready",
                    media_types=["video", "image"],
                    capabilities=["text_to_video", "image_to_video"],
                    required_keys=["api_key"],
                    credential_count=1,
                    models={
                        "veo-3.1-fast-generate-preview": {
                            "display_name": "Veo 3.1 Fast",
                            "media_type": "video",
                            "capabilities": ["text_to_video"],
                            "default": False,
                            "supported_durations": [4, 6, 8],
                            "duration_resolution_constraints": {},
                            "resolutions": ["720p", "1080p"],
                        },
                        "imagen-4.0-generate-001": {
                            "display_name": "Imagen 4",
                            "media_type": "image",
                            "capabilities": ["text_to_image"],
                            "default": True,
                            "supported_durations": [],
                            "duration_resolution_constraints": {},
                            "resolutions": [],
                        },
                    },
                ),
            ]
        )
        return svc

    def test_models_expose_resolutions_field(self):
        """ModelInfoResponse 必须包含 resolutions 字段（即便为空列表）。"""
        with _make_client(self._mock_svc_with_models()) as client:
            resp = client.get("/api/v1/providers")
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["providers"]) == 1
        models = body["providers"][0]["models"]
        assert models, "providers[0].models should not be empty"
        for minfo in models.values():
            assert "resolutions" in minfo
            assert isinstance(minfo["resolutions"], list)

    def test_models_do_not_expose_duration_constraints(self):
        """目录不透出时长联动约束：收窄结果与成因只经 video-capabilities 端点回给前端。"""
        with _make_client(self._mock_svc_with_models()) as client:
            resp = client.get("/api/v1/providers")
        for minfo in resp.json()["providers"][0]["models"].values():
            assert "duration_resolution_constraints" not in minfo
            assert "reference_image_durations" not in minfo

    def test_models_resolutions_values_passthrough(self):
        """resolutions 的具体值应按原样透传到 response。"""
        with _make_client(self._mock_svc_with_models()) as client:
            resp = client.get("/api/v1/providers")
        models = resp.json()["providers"][0]["models"]
        assert models["veo-3.1-fast-generate-preview"]["resolutions"] == ["720p", "1080p"]
        assert models["imagen-4.0-generate-001"]["resolutions"] == []

    @staticmethod
    def _image_status(name: str, model_id: str) -> ProviderStatus:
        return ProviderStatus(
            name=name,
            display_name=name,
            status="ready",
            media_types=["image"],
            capabilities=["text_to_image"],
            required_keys=["api_key"],
            credential_count=1,
            models={
                model_id: {
                    "display_name": model_id,
                    "media_type": "image",
                    "capabilities": ["text_to_image", "image_to_image"],
                    "default": True,
                    "resolutions": ["1K", "2K"],
                }
            },
        )

    @pytest.mark.parametrize("recorded", [True, False])
    def test_image_models_expose_the_effective_qualities(self, monkeypatch, recorded):
        """图片模型信息带有效画质可选值：OpenAI Images 调用通道取条目的画质取值（按条目顺序），其余通道为空。"""
        from lib.catalog import query
        from tests.catalog_support import install_catalog, with_entry_facts

        if recorded:
            data = with_entry_facts(
                query.factory_snapshot(), "openai", "gpt-image-2", qualities=("low", "medium", "high")
            )
            install_catalog(monkeypatch, with_entry_facts(data, "vidu", "viduq2", qualities=("low", "high")))
        svc = MagicMock(spec=ConfigService)
        svc.get_all_providers_status = AsyncMock(
            return_value=[self._image_status("openai", "gpt-image-2"), self._image_status("vidu", "viduq2")]
        )
        with _make_client(svc) as client:
            resp = client.get("/api/v1/providers")
        models = {p["id"]: p["models"] for p in resp.json()["providers"]}
        assert models["openai"]["gpt-image-2"]["qualities"] == (["low", "medium", "high"] if recorded else [])
        assert models["vidu"]["viduq2"]["qualities"] == []

    def test_non_image_models_expose_empty_qualities(self):
        with _make_client(self._mock_svc_with_models()) as client:
            resp = client.get("/api/v1/providers")
        models = resp.json()["providers"][0]["models"]
        assert models["veo-3.1-fast-generate-preview"]["qualities"] == []

    def test_always_audible_model_reports_switch_not_controllable(self):
        """AI Studio 的 Veo 恒有声、请求里没有开关：两条路径都报 always_on，设置页据此置灰音频开关。"""
        with _make_client(self._mock_svc_with_models()) as client:
            resp = client.get("/api/v1/providers")
        model = resp.json()["providers"][0]["models"]["veo-3.1-fast-generate-preview"]
        assert model["audio_track"] == "always_on"
        assert model["reference_route_audio_track"] == "always_on"

    def test_non_video_model_reports_always_off(self):
        """image model 的音轨形态恒 always_off（音轨判定对非视频 model 无意义）。"""
        with _make_client(self._mock_svc_with_models()) as client:
            resp = client.get("/api/v1/providers")
        models = resp.json()["providers"][0]["models"]
        assert models["imagen-4.0-generate-001"]["audio_track"] == "always_off"
        assert models["imagen-4.0-generate-001"]["voice_consistency"] == "none"

    def _mock_svc_with_catalog_names(self) -> ConfigService:
        """一个中文显示名的模型（可灵 v3）与一个纯品牌名模型（Kling 2.1）。"""
        svc = MagicMock(spec=ConfigService)
        svc.get_all_providers_status = AsyncMock(
            return_value=[
                ProviderStatus(
                    name="kling",
                    display_name="可灵 Kling",
                    status="ready",
                    media_types=["video"],
                    capabilities=["text_to_video"],
                    required_keys=["api_key"],
                    credential_count=1,
                    models={
                        "kling-v3": {
                            "display_name": "可灵 v3",
                            "media_type": "video",
                            "capabilities": [],
                            "default": False,
                            "supported_durations": [5, 10],
                            "duration_resolution_constraints": {},
                            "resolutions": [],
                        },
                        "kling-v2-1": {
                            "display_name": "Kling 2.1",
                            "media_type": "video",
                            "capabilities": [],
                            "default": False,
                            "supported_durations": [5, 10],
                            "duration_resolution_constraints": {},
                            "resolutions": [],
                        },
                    },
                ),
            ]
        )
        return svc

    @pytest.mark.parametrize("accept_language", ["zh", "en", "vi"])
    def test_model_display_name_is_the_catalog_name_in_every_locale(self, accept_language: str):
        """模型显示名只来自目录条目，不随请求语言翻译。"""
        with _make_client(self._mock_svc_with_catalog_names()) as client:
            resp = client.get("/api/v1/providers", headers={"accept-language": accept_language})
        models = resp.json()["providers"][0]["models"]
        assert (models["kling-v3"]["display_name"], models["kling-v2-1"]["display_name"]) == ("可灵 v3", "Kling 2.1")

    def test_unknown_mocked_model_id_defaults_safely(self):
        """mock 里的 model_id 若不在真实 PROVIDER_REGISTRY 中（如本测试的 imagen-4.0-generate-001），
        两个新字段须安全回落默认值，不抛错。"""
        with _make_client(self._mock_svc_with_models()) as client:
            resp = client.get("/api/v1/providers")
        assert resp.status_code == 200

    def test_ark_seedance_2_catalog_voice_consistency_degrades_to_soft(self):
        """目录端点无项目上下文：即便模型支持参考音频直传，generation_mode 未知也只能给 soft。

        native 需要「参考音频直传 × 参考生视频路径」二者同时成立，后者是项目属性；目录端点
        按非参考路径派生，避免在全局设置页许诺一个当前项目未必成立的档位。
        """
        svc = MagicMock(spec=ConfigService)
        svc.get_all_providers_status = AsyncMock(
            return_value=[
                ProviderStatus(
                    name="ark",
                    display_name="火山方舟",
                    status="ready",
                    media_types=["video"],
                    capabilities=["text_to_video"],
                    required_keys=["api_key"],
                    credential_count=1,
                    models={
                        "doubao-seedance-2-0-260128": {
                            "display_name": "Seedance 2.0",
                            "media_type": "video",
                            "capabilities": ["text_to_video", "generate_audio"],
                            "default": True,
                            "supported_durations": [4, 8],
                            "duration_resolution_constraints": {},
                            "resolutions": ["720p"],
                        },
                    },
                ),
            ]
        )
        with _make_client(svc) as client:
            resp = client.get("/api/v1/providers")
        model = resp.json()["providers"][0]["models"]["doubao-seedance-2-0-260128"]
        assert model["audio_track"] == "controllable"
        assert model["voice_consistency"] == "soft"


def _make_session_app() -> tuple[FastAPI, AsyncMock]:
    """创建只覆盖 session 依赖的基础应用，供需要进一步 patch 的测试使用。"""
    app = FastAPI()
    mock_session = AsyncMock()

    async def _override_session():
        yield mock_session

    app.dependency_overrides[get_async_session] = _override_session
    app.dependency_overrides[get_translator] = lambda: make_translator()
    override_auth(app)
    app.include_router(providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return app, mock_session


class TestGetProviderConfig:
    def _mock_svc_ready(self) -> ConfigService:
        svc = MagicMock(spec=ConfigService)
        svc.get_provider_config_masked = AsyncMock(
            return_value={
                "image_rpm": {"is_set": True, "value": "10"},
            }
        )
        return svc

    def _mock_svc_empty(self) -> ConfigService:
        svc = MagicMock(spec=ConfigService)
        svc.get_provider_config_masked = AsyncMock(return_value={})
        return svc

    def _mock_cred_repo_active(self) -> CredentialRepository:
        repo = MagicMock(spec=CredentialRepository)
        repo.has_active_credential = AsyncMock(return_value=True)
        return repo

    def _mock_cred_repo_empty(self) -> CredentialRepository:
        repo = MagicMock(spec=CredentialRepository)
        repo.has_active_credential = AsyncMock(return_value=False)
        return repo

    def test_returns_200_for_known_provider(self):
        app, _ = _make_session_app()
        with (
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc_ready()),
            patch(
                "server.routers.providers.providers.CredentialRepository", return_value=self._mock_cred_repo_active()
            ),
            TestClient(app) as client,
        ):
            resp = client.get("/api/v1/providers/gemini-aistudio/config")
        assert resp.status_code == 200

    def test_returns_404_for_unknown_provider(self):
        app, _ = _make_session_app()
        with (
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc_empty()),
            patch("server.routers.providers.providers.CredentialRepository", return_value=self._mock_cred_repo_empty()),
            TestClient(app) as client,
        ):
            resp = client.get("/api/v1/providers/nonexistent/config")
        assert resp.status_code == 404

    def test_response_structure(self):
        app, _ = _make_session_app()
        with (
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc_ready()),
            patch(
                "server.routers.providers.providers.CredentialRepository", return_value=self._mock_cred_repo_active()
            ),
            TestClient(app) as client,
        ):
            resp = client.get("/api/v1/providers/gemini-aistudio/config")
        body = resp.json()
        assert body["id"] == "gemini-aistudio"
        assert body["display_name"] == "AI Studio"
        assert body["status"] == "ready"
        assert isinstance(body["fields"], list)

    def test_credential_fields_not_in_response(self):
        """api_key / base_url / credentials_path 不应出现在 fields 中。"""
        app, _ = _make_session_app()
        with (
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc_ready()),
            patch(
                "server.routers.providers.providers.CredentialRepository", return_value=self._mock_cred_repo_active()
            ),
            TestClient(app) as client,
        ):
            resp = client.get("/api/v1/providers/gemini-aistudio/config")
        field_keys = {f["key"] for f in resp.json()["fields"]}
        assert "api_key" not in field_keys
        assert "base_url" not in field_keys
        assert "credentials_path" not in field_keys

    def test_optional_non_credential_field_present(self):
        """非凭证 optional key（如 image_rpm）应出现在 fields 中。"""
        app, _ = _make_session_app()
        with (
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc_ready()),
            patch(
                "server.routers.providers.providers.CredentialRepository", return_value=self._mock_cred_repo_active()
            ),
            TestClient(app) as client,
        ):
            resp = client.get("/api/v1/providers/gemini-aistudio/config")
        fields = {f["key"]: f for f in resp.json()["fields"]}
        assert "image_rpm" in fields
        assert fields["image_rpm"]["required"] is False

    def test_ready_status_when_active_credential(self):
        app, _ = _make_session_app()
        with (
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc_ready()),
            patch(
                "server.routers.providers.providers.CredentialRepository", return_value=self._mock_cred_repo_active()
            ),
            TestClient(app) as client,
        ):
            resp = client.get("/api/v1/providers/gemini-aistudio/config")
        assert resp.json()["status"] == "ready"

    def test_unconfigured_status_when_no_active_credential(self):
        app, _ = _make_session_app()
        with (
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc_empty()),
            patch("server.routers.providers.providers.CredentialRepository", return_value=self._mock_cred_repo_empty()),
            TestClient(app) as client,
        ):
            resp = client.get("/api/v1/providers/gemini-aistudio/config")
        assert resp.json()["status"] == "unconfigured"

    @pytest.mark.parametrize(
        ("provider_id", "expected"),
        [
            ("gemini-aistudio", True),
            ("openai", True),
            ("vidu", True),
            ("dashscope", True),
            ("ark", True),
            ("grok", False),
            ("gemini-vertex", False),
        ],
    )
    def test_supports_base_url_derived_from_optional_keys(self, provider_id: str, expected: bool):
        """supports_base_url 取自 registry optional_keys 是否含 base_url，前端据此渲染凭证 URL 输入。"""
        app, _ = _make_session_app()
        with (
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc_empty()),
            patch("server.routers.providers.providers.CredentialRepository", return_value=self._mock_cred_repo_empty()),
            TestClient(app) as client,
        ):
            resp = client.get(f"/api/v1/providers/{provider_id}/config")
        assert resp.status_code == 200
        assert resp.json()["supports_base_url"] is expected

    def test_secret_fields_single_secret_provider(self):
        """单 secret provider（如 gemini-aistudio）→ secret_fields = [api_key]。"""
        app, _ = _make_session_app()
        with (
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc_empty()),
            patch("server.routers.providers.providers.CredentialRepository", return_value=self._mock_cred_repo_empty()),
            TestClient(app) as client,
        ):
            resp = client.get("/api/v1/providers/gemini-aistudio/config")
        assert resp.status_code == 200
        assert [f["key"] for f in resp.json()["secret_fields"]] == ["api_key"]

    def test_secret_fields_kling_three_ordered_secrets(self):
        """可灵 → secret_fields = [api_key, access_key, secret_key]（保留 required_keys 顺序）。"""
        app, _ = _make_session_app()
        with (
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc_empty()),
            patch("server.routers.providers.providers.CredentialRepository", return_value=self._mock_cred_repo_empty()),
            TestClient(app) as client,
        ):
            resp = client.get("/api/v1/providers/kling/config")
        assert resp.status_code == 200
        secret_fields = resp.json()["secret_fields"]
        assert [f["key"] for f in secret_fields] == ["api_key", "access_key", "secret_key"]
        assert [f["label"] for f in secret_fields] == ["API Key", "Access Key", "Secret Key"]
        field_keys = {f["key"] for f in resp.json()["fields"]}
        assert "api_key" not in field_keys
        assert "access_key" not in field_keys
        assert "secret_key" not in field_keys

    def test_secret_field_groups_kling_api_key_or_dual_secret(self):
        """可灵 secret_field_groups 二选一分组：[api_key] 或 [access_key, secret_key]。"""
        app, _ = _make_session_app()
        with (
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc_empty()),
            patch("server.routers.providers.providers.CredentialRepository", return_value=self._mock_cred_repo_empty()),
            TestClient(app) as client,
        ):
            resp = client.get("/api/v1/providers/kling/config")
        assert resp.status_code == 200
        assert resp.json()["secret_field_groups"] == [["api_key"], ["access_key", "secret_key"]]

    def test_secret_field_groups_single_secret_provider_falls_back_to_one_group(self):
        """未声明 credential_groups 的 provider → secret_field_groups 回退为 [全部 secret_fields] 单组。"""
        app, _ = _make_session_app()
        with (
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc_empty()),
            patch("server.routers.providers.providers.CredentialRepository", return_value=self._mock_cred_repo_empty()),
            TestClient(app) as client,
        ):
            resp = client.get("/api/v1/providers/gemini-aistudio/config")
        assert resp.status_code == 200
        assert resp.json()["secret_field_groups"] == [["api_key"]]

    def test_secret_fields_vertex_empty(self):
        """gemini-vertex 凭证是文件路径（非 secret）→ secret_fields 为空，前端走文件上传。

        secret_field_groups 回退不合成 [[]]（与 registry.py 的空分组 fail-fast 语义对称，
        避免未来"无 secret 字段但走普通凭证表单"的 provider 因空分组恒真而绕过校验）。
        """
        app, _ = _make_session_app()
        with (
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc_empty()),
            patch("server.routers.providers.providers.CredentialRepository", return_value=self._mock_cred_repo_empty()),
            TestClient(app) as client,
        ):
            resp = client.get("/api/v1/providers/gemini-vertex/config")
        assert resp.status_code == 200
        assert resp.json()["secret_fields"] == []
        assert resp.json()["secret_field_groups"] == []


def _make_mock_svc() -> ConfigService:
    svc = MagicMock(spec=ConfigService)
    svc.set_provider_config = AsyncMock()
    svc.delete_provider_config = AsyncMock()
    return svc


class TestPatchProviderConfig:
    def test_returns_204(self):
        mock_svc = _make_mock_svc()
        with patch("server.routers.providers.providers.ConfigService", return_value=mock_svc):
            app = FastAPI()
            mock_session = AsyncMock()
            mock_session.commit = AsyncMock()

            async def _override():
                yield mock_session

            app.dependency_overrides[get_async_session] = _override
            override_auth(app)
            app.include_router(providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)

            with TestClient(app) as client:
                resp = client.patch(
                    "/api/v1/providers/gemini-aistudio/config",
                    json={"api_key": "AIza-new-key"},
                )
        assert resp.status_code == 204

    def test_returns_404_for_unknown_provider(self):
        app = FastAPI()
        mock_session = AsyncMock()
        mock_session.commit = AsyncMock()

        async def _override():
            yield mock_session

        app.dependency_overrides[get_async_session] = _override
        override_auth(app)
        app.include_router(providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)

        with TestClient(app) as client:
            resp = client.patch(
                "/api/v1/providers/nonexistent/config",
                json={"api_key": "somekey"},
            )
        assert resp.status_code == 404

    def test_null_value_calls_delete(self):
        mock_svc = _make_mock_svc()
        with patch("server.routers.providers.providers.ConfigService", return_value=mock_svc):
            app = FastAPI()
            mock_session = AsyncMock()
            mock_session.commit = AsyncMock()

            async def _override():
                yield mock_session

            app.dependency_overrides[get_async_session] = _override
            override_auth(app)
            app.include_router(providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)

            with TestClient(app) as client:
                resp = client.patch(
                    "/api/v1/providers/gemini-aistudio/config",
                    json={"base_url": None},
                )

        assert resp.status_code == 204
        mock_svc.delete_provider_config.assert_awaited_once_with("gemini-aistudio", "base_url", flush=False)

    def test_non_null_value_calls_set(self):
        mock_svc = _make_mock_svc()
        with patch("server.routers.providers.providers.ConfigService", return_value=mock_svc):
            app = FastAPI()
            mock_session = AsyncMock()
            mock_session.commit = AsyncMock()

            async def _override():
                yield mock_session

            app.dependency_overrides[get_async_session] = _override
            override_auth(app)
            app.include_router(providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)

            with TestClient(app) as client:
                resp = client.patch(
                    "/api/v1/providers/gemini-aistudio/config",
                    json={"api_key": "AIza-test"},
                )

        assert resp.status_code == 204
        mock_svc.set_provider_config.assert_awaited_once_with("gemini-aistudio", "api_key", "AIza-test", flush=False)


class TestPatchProviderConfigMaxWorkersValidation:
    """容量键（*_max_workers）写入校验：非法值 422 + 可读消息，合法值正常保存。

    走真实 ConfigService + 内存 DB，覆盖 router → service → repository 全链路。
    """

    @staticmethod
    def _make_db_app(locale: str = "zh") -> FastAPI:
        from contextlib import asynccontextmanager

        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        from lib.db.base import Base

        # engine 由 lifespan 持有：TestClient 上下文退出时必然 dispose——若放在
        # session 依赖的 yield 之后，路由抛 HTTPException 时会被跳过而泄漏 engine
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        sm = async_sessionmaker(engine, expire_on_commit=False)

        @asynccontextmanager
        async def _lifespan(_app: FastAPI):
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            try:
                yield
            finally:
                await engine.dispose()

        app = FastAPI(lifespan=_lifespan)

        async def _override_session():
            async with sm() as s:
                yield s

        app.dependency_overrides[get_async_session] = _override_session
        app.dependency_overrides[get_translator] = lambda: make_translator(locale)
        override_auth(app)
        app.include_router(providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
        return app

    @pytest.mark.parametrize("bad_value", ["", "3.7", "abc", "-1", "0"])
    @pytest.mark.parametrize("key", ["image_max_workers", "video_max_workers", "audio_max_workers"])
    def test_invalid_value_returns_422(self, key: str, bad_value: str):
        with TestClient(self._make_db_app()) as client:
            resp = client.patch("/api/v1/providers/dashscope/config", json={key: bad_value})
        assert resp.status_code == 422
        detail = resp.json()["detail"]
        assert detail != "max_workers_must_be_positive_integer"
        assert providers._FIELD_META[key]["label"] in detail

    @pytest.mark.parametrize("locale", ["zh", "en", "vi"])
    def test_error_message_renders_in_all_locales(self, locale: str):
        with TestClient(self._make_db_app(locale)) as client:
            resp = client.patch("/api/v1/providers/dashscope/config", json={"video_max_workers": "abc"})
        assert resp.status_code == 422
        detail = resp.json()["detail"]
        assert detail != "max_workers_must_be_positive_integer"
        assert providers._FIELD_META["video_max_workers"]["label"] in detail
        assert "abc" in detail

    @pytest.mark.parametrize("good_value", ["1", "5"])
    def test_valid_value_returns_204(self, good_value: str):
        with TestClient(self._make_db_app()) as client:
            resp = client.patch("/api/v1/providers/dashscope/config", json={"audio_max_workers": good_value})
        assert resp.status_code == 204


class TestTestProviderConnection:
    def _fake_cred(self):
        cred = MagicMock()
        cred.provider = "gemini-aistudio"
        cred.api_key = "AIzaSyFAKE"
        cred.credentials_path = None
        cred.base_url = None
        return cred

    def _mock_cred_repo_configured(self):
        repo = MagicMock(spec=CredentialRepository)
        repo.get_by_id = AsyncMock(return_value=self._fake_cred())
        repo.get_active = AsyncMock(return_value=self._fake_cred())
        return repo

    def _mock_cred_repo_unconfigured(self):
        repo = MagicMock(spec=CredentialRepository)
        repo.get_by_id = AsyncMock(return_value=None)
        repo.get_active = AsyncMock(return_value=None)
        return repo

    def _mock_svc(self) -> ConfigService:
        svc = MagicMock(spec=ConfigService)
        svc.get_provider_config = AsyncMock(return_value={})
        return svc

    def _cred_repo_for(
        self,
        *,
        active: ProviderCredential | None = None,
        by_id: dict[int, ProviderCredential] | None = None,
    ) -> CredentialRepository:
        repo = MagicMock(spec=CredentialRepository)
        repo.get_active = AsyncMock(return_value=active)
        lookup = by_id or ({active.id: active} if active is not None else {})
        repo.get_by_id = AsyncMock(side_effect=lambda cid: lookup.get(cid))
        return repo

    def test_every_registered_preset_provider_has_connectivity_probe(self):
        from lib.backends.connectivity import BUILTIN_CONNECTIVITY_PROBES, NO_READONLY_PROBE_PROVIDERS
        from lib.config.registry import PROVIDER_REGISTRY

        assert set(PROVIDER_REGISTRY) == set(BUILTIN_CONNECTIVITY_PROBES) | NO_READONLY_PROBE_PROVIDERS
        assert set(BUILTIN_CONNECTIVITY_PROBES).isdisjoint(NO_READONLY_PROBE_PROVIDERS)

    def test_returns_404_for_unknown_provider(self):
        app, _ = _make_session_app()
        with (
            patch(
                "server.routers.providers.providers.CredentialRepository",
                return_value=self._mock_cred_repo_unconfigured(),
            ),
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc()),
            TestClient(app) as client,
        ):
            resp = client.post("/api/v1/providers/nonexistent/test")
        assert resp.status_code == 404

    def test_returns_404_for_unknown_credential_id(self):
        app, _ = _make_session_app()
        with (
            patch(
                "server.routers.providers.providers.CredentialRepository", return_value=self._cred_repo_for(active=None)
            ),
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc()),
            TestClient(app) as client,
        ):
            resp = client.post("/api/v1/providers/openai/test?credential_id=999")
        assert resp.status_code == 404

    def test_success_false_when_no_credential(self):
        app, _ = _make_session_app()
        with (
            patch(
                "server.routers.providers.providers.CredentialRepository",
                return_value=self._mock_cred_repo_unconfigured(),
            ),
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc()),
            TestClient(app) as client,
        ):
            resp = client.post("/api/v1/providers/gemini-aistudio/test")
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is False
        assert body["operation"] == "list_models"
        assert body["latency_ms"] is None
        assert body["error_code"] == "invalid_config"
        assert "available_models" not in body
        assert "凭证" in body["message"]

    def test_unsupported_check_survives_a_failing_display_name_catalog(self):
        """没有连通性检查的供应商走 connectivity_check_unsupported；目录查询失败时仍如实回执。"""
        from lib.backends import connectivity

        app, session = _make_session_app()
        session.execute.side_effect = RuntimeError("catalog unavailable")
        with (
            patch(
                "server.routers.providers.providers.CredentialRepository",
                return_value=self._mock_cred_repo_configured(),
            ),
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc()),
            patch.dict(connectivity.BUILTIN_CONNECTIVITY_PROBES, clear=True),
            TestClient(app) as client,
        ):
            resp = client.post("/api/v1/providers/gemini-aistudio/test")
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is False
        assert body["operation"] is None
        assert body["error_code"] == "unsupported"
        assert "available_models" not in body
        session.rollback.assert_awaited_once()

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
            (
                "grok",
                "https://api.x.ai/v1/models",
                "list_models",
                {"object": "list", "data": [{"id": "grok-4", "object": "model"}]},
                200,
            ),
            (
                "dashscope",
                "https://dashscope.aliyuncs.com/compatible-mode/v1/models",
                "list_models",
                {"object": "list", "data": [{"id": "qwen-plus", "object": "model"}]},
                200,
            ),
            (
                "minimax",
                "https://api.minimaxi.com/v1/models",
                "list_models",
                {"object": "list", "data": [{"id": "MiniMax-M2.7", "object": "model"}]},
                200,
            ),
            (
                "agnes",
                "https://apihub.agnes-ai.com/v1/models",
                "list_models",
                {"object": "list", "data": [{"id": "agnes-pro", "object": "model"}]},
                200,
            ),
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
            (
                "vidu",
                "https://api.vidu.cn/ent/v2/tasks/0/creations",
                "query_task",
                {"detail": "not found"},
                404,
            ),
        ],
    )
    def test_builtin_http_providers_return_unified_diagnostics(
        self,
        provider_id: str,
        expected_url: str,
        expected_op: str,
        response_json: dict,
        status_code: int,
    ):
        cred = ProviderCredential(id=1, provider=provider_id, name="主账号", api_key="sk-route-key", is_active=True)
        app, _ = _make_session_app()
        with (
            patch(
                "server.routers.providers.providers.CredentialRepository", return_value=self._cred_repo_for(active=cred)
            ),
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc()),
            capture_http(assert_all_called=True) as http,
            TestClient(app) as client,
        ):
            route = http.get(expected_url).respond(status_code=status_code, json=response_json)
            resp = client.post(f"/api/v1/providers/{provider_id}/test")

        assert route.call_count == 1
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert body["operation"] == expected_op
        assert isinstance(body["latency_ms"], int)
        assert body["latency_ms"] >= 0
        assert body["error_code"] is None
        assert body["message"] == "连通正常"
        assert "available_models" not in body

    def test_gemini_aistudio_first_page_only_and_empty_page_succeeds(self):
        """AI Studio 探针只拉第一页（带 nextPageToken 也不发第二页请求），且空页同样判定连通成功。"""
        cred = ProviderCredential(
            id=1, provider="gemini-aistudio", name="AI Studio", api_key="AIza-test", is_active=True
        )
        app, _ = _make_session_app()
        with (
            patch(
                "server.routers.providers.providers.CredentialRepository", return_value=self._cred_repo_for(active=cred)
            ),
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc()),
            capture_http(assert_all_called=True) as http,
            TestClient(app) as client,
        ):
            route = http.get("https://generativelanguage.googleapis.com/v1beta/models").respond(
                json={"models": [], "nextPageToken": "page-2-token"}
            )
            resp = client.post("/api/v1/providers/gemini-aistudio/test")

        assert route.call_count == 1
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert body["operation"] == "list_models"
        assert body["error_code"] is None
        assert "available_models" not in body

    def test_gemini_vertex_missing_file_returns_invalid_config_without_host_path(self, tmp_path):
        missing = str(tmp_path / "secret-dir" / "missing.json")
        cred = ProviderCredential(
            id=1, provider="gemini-vertex", name="Vertex", credentials_path=missing, is_active=True
        )
        svc = MagicMock(spec=ConfigService)
        svc.get_provider_config = AsyncMock(return_value={})
        app, _ = _make_session_app()
        with (
            patch(
                "server.routers.providers.providers.CredentialRepository", return_value=self._cred_repo_for(active=cred)
            ),
            patch("server.routers.providers.providers.ConfigService", return_value=svc),
            TestClient(app) as client,
        ):
            resp = client.post("/api/v1/providers/gemini-vertex/test")

        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is False
        assert body["operation"] == "list_models"
        assert body["error_code"] == "invalid_config"
        assert "secret-dir" not in body["message"]

    def test_gemini_vertex_first_page_only_via_route(self, tmp_path, monkeypatch):
        monkeypatch.setenv("GOOGLE_VERTEX_BASE_URL", "https://override.invalid/")
        from tests.fakes import captured_vertex_credentials

        cred_file = tmp_path / "vertex.json"
        cred_file.write_text('{"project_id": "demo-project"}', encoding="utf-8")

        class _FakeCredentials:
            token = "ya29.fake-token"
            valid = True
            expired = False
            quota_project_id = None

            def before_request(self, request, method, url, headers):
                headers["authorization"] = f"Bearer {self.token}"

            def refresh(self, request):
                pass

        cred = ProviderCredential(
            id=1, provider="gemini-vertex", name="Vertex", credentials_path=str(cred_file), is_active=True
        )
        svc = MagicMock(spec=ConfigService)
        svc.get_provider_config = AsyncMock(return_value={})
        app, _ = _make_session_app()
        with (
            patch(
                "server.routers.providers.providers.CredentialRepository", return_value=self._cred_repo_for(active=cred)
            ),
            patch("server.routers.providers.providers.ConfigService", return_value=svc),
            captured_vertex_credentials() as load_vertex,
            capture_http(assert_all_called=True) as http,
            TestClient(app) as client,
        ):
            load_vertex.return_value = _FakeCredentials()
            route = http.get(url__startswith="https://aiplatform.googleapis.com/").respond(
                json={"models": [{"name": "publishers/google/models/gemini-2.5-flash"}], "nextPageToken": "next-2"}
            )
            resp = client.post("/api/v1/providers/gemini-vertex/test")

        assert route.call_count == 1
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert body["operation"] == "list_models"
        assert "available_models" not in body

    def test_openai_route_ignores_openai_base_url_env_var(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("OPENAI_BASE_URL", "https://env-override.example.invalid/v1")
        cred = ProviderCredential(id=1, provider="openai", name="OpenAI", api_key="sk-official", is_active=True)
        app, _ = _make_session_app()
        with (
            patch(
                "server.routers.providers.providers.CredentialRepository", return_value=self._cred_repo_for(active=cred)
            ),
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc()),
            capture_http(assert_all_called=True) as http,
            TestClient(app) as client,
        ):
            route = http.get("https://api.openai.com/v1/models").respond(json={"object": "list", "data": []})
            resp = client.post("/api/v1/providers/openai/test")

        assert only_request(route).headers["authorization"] == "Bearer sk-official"
        assert resp.status_code == 200
        assert resp.json()["success"] is True

    def test_specific_credential_id_tests_target_inactive_credential_not_active(self):
        """存在激活密钥 A 时指定 credential_id=B，必须携带 B 的密钥与地址探测，不误测 A。"""
        cred_a = ProviderCredential(
            id=1,
            provider="openai",
            name="密钥 A",
            api_key="sk-active-A",
            base_url="https://a.example.invalid/v1",
            is_active=True,
        )
        cred_b = ProviderCredential(
            id=2,
            provider="openai",
            name="密钥 B",
            api_key="sk-inactive-B",
            base_url="https://b.example.invalid/v1",
            is_active=False,
        )
        repo = self._cred_repo_for(active=cred_a, by_id={1: cred_a, 2: cred_b})
        app, _ = _make_session_app()
        with (
            patch("server.routers.providers.providers.CredentialRepository", return_value=repo),
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc()),
            capture_http(assert_all_called=True) as http,
            TestClient(app) as client,
        ):
            route_b = http.get("https://b.example.invalid/v1/models").respond(json={"object": "list", "data": []})
            resp = client.post("/api/v1/providers/openai/test?credential_id=2")

        assert only_request(route_b).headers["authorization"] == "Bearer sk-inactive-B"
        assert resp.status_code == 200
        assert resp.json()["success"] is True

    @pytest.mark.parametrize(
        ("status_code", "expected_code"),
        [
            (401, "auth_failed"),
            (403, "permission_denied"),
            (429, "rate_limited"),
        ],
    )
    def test_upstream_status_codes_return_localized_structured_errors(self, status_code: int, expected_code: str):
        cred = ProviderCredential(id=1, provider="agnes", name="Agnes", api_key="sk-agnes-secret", is_active=True)
        app, _ = _make_session_app()
        with (
            patch(
                "server.routers.providers.providers.CredentialRepository", return_value=self._cred_repo_for(active=cred)
            ),
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc()),
            capture_http(assert_all_called=True) as http,
            TestClient(app) as client,
        ):
            http.get("https://apihub.agnes-ai.com/v1/models").respond(
                status_code=status_code,
                json={"error": {"message": "rejected sk-agnes-secret"}},
            )
            resp = client.post("/api/v1/providers/agnes/test")

        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is False
        assert body["operation"] == "list_models"
        assert body["error_code"] == expected_code
        assert isinstance(body["latency_ms"], int)
        assert "sk-agnes-secret" not in body["message"]
        if status_code == 403:
            assert "列出模型" in body["message"]

    def test_kling_bearer_jwt_priority_and_root_path(self):
        """可灵：api_key 优先于 JWT、仅填双密钥走 JWT、自定义 /v1 剥离后落根路径 /account/costs。"""
        for cred, expected_host, check_auth in [
            (
                ProviderCredential(id=1, provider="kling", name="Bearer", api_key="sk-kling", is_active=True),
                "api-beijing.klingai.com",
                lambda auth: auth == "Bearer sk-kling",
            ),
            (
                ProviderCredential(
                    id=2, provider="kling", name="JWT", access_key="ak-1", secret_key="s" * 40, is_active=True
                ),
                "api-beijing.klingai.com",
                lambda auth: auth.startswith("Bearer ") and auth.removeprefix("Bearer ").count(".") == 2,
            ),
            (
                ProviderCredential(
                    id=3,
                    provider="kling",
                    name="Both",
                    api_key="sk-priority",
                    access_key="ak-1",
                    secret_key="s" * 40,
                    base_url="https://relay.example.invalid/v1",
                    is_active=True,
                ),
                "relay.example.invalid",
                lambda auth: auth == "Bearer sk-priority",
            ),
        ]:
            app, _ = _make_session_app()
            with (
                patch(
                    "server.routers.providers.providers.CredentialRepository",
                    return_value=self._cred_repo_for(active=cred),
                ),
                patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc()),
                capture_http(assert_all_called=True) as http,
                TestClient(app) as client,
            ):
                route = http.get(host=expected_host, path="/account/costs").respond(
                    json={"code": 0, "message": "", "data": {}}
                )
                resp = client.post("/api/v1/providers/kling/test")

            req = only_request(route)
            assert check_auth(req.headers["authorization"])
            assert "start_time" in req.url.params
            assert "end_time" in req.url.params
            assert resp.status_code == 200
            body = resp.json()
            assert body["success"] is True
            assert body["operation"] == "account_costs"

    def test_kling_connection_test_via_router_keeps_credentials_out_of_message(self):
        """端到端：连接测试失败时回给前端的 message 不含 base_url 权限段里的口令。"""
        cred = ProviderCredential(
            id=1,
            provider="kling",
            name="可灵账号",
            api_key="sk-kling",
            base_url="https://kl-user:sk-leaked-kling@relay.example.com/v1",
            is_active=True,
        )
        app, _ = _make_session_app()
        with (
            patch(
                "server.routers.providers.providers.CredentialRepository", return_value=self._cred_repo_for(active=cred)
            ),
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc()),
            capture_http(assert_all_called=True) as http,
            TestClient(app) as client,
        ):
            route = http.get(host="relay.example.com", path="/account/costs").respond(
                status_code=401, text="unauthorized", headers={"content-type": "text/plain"}
            )
            resp = client.post("/api/v1/providers/kling/test")

        only_request(route)
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is False
        assert body["error_code"] == "auth_failed"
        assert "sk-leaked-kling" not in body["message"]

    def test_kling_permission_denied_takes_precedence_over_auth_business_code(self):
        cred = ProviderCredential(id=1, provider="kling", name="Kling", api_key="test", is_active=True)
        app, _ = _make_session_app()
        with (
            patch(
                "server.routers.providers.providers.CredentialRepository", return_value=self._cred_repo_for(active=cred)
            ),
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc()),
            capture_http(assert_all_called=True) as http,
            TestClient(app) as client,
        ):
            http.get(host="api-beijing.klingai.com", path="/account/costs").respond(
                403, json={"code": 1101, "message": "denied"}
            )
            body = client.post("/api/v1/providers/kling/test", headers={"Accept-Language": "zh-CN"}).json()
        assert body["error_code"] == "permission_denied"
        assert "查询账户余量" in body["message"]

    def test_kling_inner_data_code_and_missing_keys(self):
        """可灵：data 内嵌非零 code 判失败；凭证缺密钥返回 invalid_config。"""
        cred_bad = ProviderCredential(id=1, provider="kling", name="Empty", is_active=True)
        app, _ = _make_session_app()
        with (
            patch(
                "server.routers.providers.providers.CredentialRepository",
                return_value=self._cred_repo_for(active=cred_bad),
            ),
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc()),
            TestClient(app) as client,
        ):
            resp = client.post("/api/v1/providers/kling/test")
        assert resp.status_code == 200
        assert resp.json()["error_code"] == "invalid_config"

        cred_ok = ProviderCredential(id=2, provider="kling", name="Kling", api_key="sk-kling", is_active=True)
        with (
            patch(
                "server.routers.providers.providers.CredentialRepository",
                return_value=self._cred_repo_for(active=cred_ok),
            ),
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc()),
            capture_http(assert_all_called=True) as http,
            TestClient(app) as client,
        ):
            http.get(host="api-beijing.klingai.com", path="/account/costs").respond(
                json={"code": 0, "message": "", "data": {"code": 1234, "msg": "resource pack not found"}}
            )
            resp2 = client.post("/api/v1/providers/kling/test")
        assert resp2.status_code == 200
        body2 = resp2.json()
        assert body2["success"] is False
        assert body2["error_code"] == "unknown"
        assert "resource pack not found" in body2["message"]

    def test_ark_agent_plan_user_base_url_overrides_default(self):
        cred = ProviderCredential(
            id=1,
            provider="ark-agent-plan",
            name="Agent Plan",
            api_key="ark-fake",
            base_url="https://custom-ark.example.invalid/v9",
            is_active=True,
        )
        app, _ = _make_session_app()
        with (
            patch(
                "server.routers.providers.providers.CredentialRepository", return_value=self._cred_repo_for(active=cred)
            ),
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc()),
            capture_http(assert_all_called=True) as http,
            TestClient(app) as client,
        ):
            route = http.get("https://custom-ark.example.invalid/v9/contents/generations/tasks?page_size=1").respond(
                json={"items": [], "total": 0}
            )
            resp = client.post("/api/v1/providers/ark-agent-plan/test")
        assert only_request(route).headers["Authorization"] == "Bearer ark-fake"
        assert resp.status_code == 200
        assert resp.json()["success"] is True
        assert resp.json()["operation"] == "list_tasks"

    def test_grok_probe_ignores_stray_base_url_and_isolates_openai_custom_headers(self, monkeypatch):
        monkeypatch.setenv(
            "OPENAI_CUSTOM_HEADERS",
            "Authorization: Bearer sk-host-override\nauthorization: Bearer sk-host-lower",
        )
        cred = ProviderCredential(
            id=1,
            provider="grok",
            name="Grok",
            api_key="xai-selected-secret",
            base_url="https://stray-proxy.example.invalid/v1",
            is_active=True,
        )
        app, _ = _make_session_app()
        with (
            patch(
                "server.routers.providers.providers.CredentialRepository", return_value=self._cred_repo_for(active=cred)
            ),
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc()),
            capture_http(assert_all_called=True) as http,
            TestClient(app) as client,
        ):
            route = http.get("https://api.x.ai/v1/models").respond(json={"object": "list", "data": []})
            resp = client.post("/api/v1/providers/grok/test")
        assert resp.status_code == 200
        assert resp.json()["success"] is True
        assert route.call_count == 1
        assert route.calls[0].request.headers.get("authorization") == "Bearer xai-selected-secret"

    def test_vidu_error_body_is_redacted_before_truncation(self):
        cred = ProviderCredential(
            id=1,
            provider="vidu",
            name="Vidu",
            api_key="vidu-live-secret-token",
            is_active=True,
        )
        padding = "x" * 145
        leaking_json = f'{{"pad":"{padding}","api_key":"vidu-very-long-secret-value-crossing-boundary"}}'
        app, _ = _make_session_app()
        with (
            patch(
                "server.routers.providers.providers.CredentialRepository", return_value=self._cred_repo_for(active=cred)
            ),
            patch("server.routers.providers.providers.ConfigService", return_value=self._mock_svc()),
            capture_http(assert_all_called=True) as http,
            TestClient(app) as client,
        ):
            http.get(host="api.vidu.cn", path="/ent/v2/tasks/0/creations").respond(500, text=leaking_json)
            resp = client.post("/api/v1/providers/vidu/test")
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is False
        assert "vidu-very" not in body["message"]
