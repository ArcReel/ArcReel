"""Real-SQLite integration tests for GET/PATCH /api/v1/system/config and narration/TTS config endpoints."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from lib.catalog import query as catalog_query
from lib.config.service import ConfigService
from lib.db import get_async_session
from lib.db.repositories.agent_connection_repo import AgentConnectionRepository
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.system import system_config as system_config_router
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.catalog_support import install_catalog, with_entry_changes
from tests.fakes import bind_session_factory


def _make_app(db_factory) -> FastAPI:
    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")

    async def _override_session():
        async with db_factory() as session:
            yield session

    app.dependency_overrides[get_async_session] = _override_session
    app.include_router(system_config_router.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return app


async def test_get_system_config_defaults_and_unconfigured_options(db_factory, monkeypatch):
    bind_session_factory(monkeypatch, db_factory)
    async with AsyncClient(transport=ASGITransport(app=_make_app(db_factory)), base_url="http://test") as client:
        res = await client.get("/api/v1/system/config")

    assert res.status_code == 200
    body = res.json()
    settings = body["settings"]
    expected_keys = {
        "default_video_backend",
        "default_video_backend_i2v",
        "default_video_backend_r2v",
        "default_image_backend",
        "default_image_backend_t2i",
        "default_image_backend_i2i",
        "default_text_backend",
        "video_generate_audio",
        "video_poll_timeout_seconds",
        "agent_configured",
        "agent_session_cleanup_delay_seconds",
        "agent_max_concurrent_sessions",
        "text_backend_simple",
        "text_backend_complex",
        "text_reasoning_effort_simple",
        "text_reasoning_effort_complex",
        "default_audio_backend",
        "narration_voice",
        "narration_speed",
        "market_github_proxy_prefix",
    }
    assert set(settings.keys()) == expected_keys
    assert settings["video_generate_audio"] is True
    assert settings["video_poll_timeout_seconds"] == 3600
    assert settings["agent_configured"] is False
    assert settings["default_audio_backend"] == ""
    assert settings["narration_voice"] == ""
    assert settings["narration_speed"] is None

    options = body["options"]
    assert options["video_backends"] == []
    assert options["image_backends"] == []
    assert options["audio_backends"] == []


async def test_get_system_config_options_reflect_ready_providers_and_hide_discontinued(
    db_factory, monkeypatch, tmp_path
):
    bind_session_factory(monkeypatch, db_factory)
    data = with_entry_changes(
        catalog_query.factory_snapshot(), "gemini-vertex", "veo-3.1-generate-001", discontinued=True
    )
    install_catalog(monkeypatch, data)
    sa_path = tmp_path / "vertex-sa.json"
    sa_path.write_text('{"type":"service_account","project_id":"p"}', encoding="utf-8")

    async with db_factory() as session:
        repo = CredentialRepository(session)
        await repo.create(provider="gemini-vertex", name="V", credentials_path=str(sa_path))
        await repo.create(provider="ark", name="A", api_key="ark-key")
        await repo.create(provider="dashscope", name="D", api_key="ds-key")
        await repo.create(provider="agnes", name="Ag", api_key="ag-key")
        await session.commit()

    async with AsyncClient(transport=ASGITransport(app=_make_app(db_factory)), base_url="http://test") as client:
        res = await client.get("/api/v1/system/config")

    assert res.status_code == 200
    options = res.json()["options"]
    assert "gemini-vertex/veo-3.1-generate-001" not in options["video_backends"]
    assert "gemini-vertex/veo-3.1-fast-generate-001" in options["video_backends"]
    assert "ark/doubao-seedance-2-0-260128" in options["video_backends"]
    assert "gemini-vertex/gemini-3.1-flash-image" in options["image_backends"]
    assert "dashscope/qwen3-tts-flash" in options["audio_backends"]
    assert "agnes/agnes-3.0-flash" in options["text_backends"]
    assert "agnes/agnes-2.0-flash" not in options["text_backends"]


@pytest.mark.parametrize("mode", ["oauth", "anthropic_credential"])
async def test_agent_configured_true_from_active_oauth_or_anthropic_credential(db_factory, monkeypatch, mode):
    bind_session_factory(monkeypatch, db_factory)
    async with db_factory() as session:
        if mode == "oauth":
            repo = AgentConnectionRepository(session)
            conn = await repo.create(
                display_name="OAuth", auth_mode="oauth", billing_mode="subscription", engine_kind="claude_code"
            )
            await repo.set_active(conn.id)
        else:
            await CredentialRepository(session).create(provider="anthropic", name="Main", api_key="sk-ant-test")
        await session.commit()

    async with AsyncClient(transport=ASGITransport(app=_make_app(db_factory)), base_url="http://test") as client:
        res = await client.get("/api/v1/system/config")

    assert res.status_code == 200
    assert res.json()["settings"]["agent_configured"] is True


async def test_patch_system_config_roundtrip_clears_and_ignores_legacy_keys(db_factory, monkeypatch):
    bind_session_factory(monkeypatch, db_factory)
    async with AsyncClient(transport=ASGITransport(app=_make_app(db_factory)), base_url="http://test") as client:
        res = await client.patch(
            "/api/v1/system/config",
            json={
                "default_video_backend": "ark/doubao-seedance-2-0-260128",
                "default_video_backend_i2v": "minimax/MiniMax-Hailuo-2.3",
                "default_video_backend_r2v": "ark/doubao-seedance-2-0-260128",
                "text_backend_simple": "gemini-aistudio/gemini-3-flash-preview",
                "text_backend_complex": "gemini-aistudio/gemini-3.1-pro-preview",
                "default_audio_backend": "dashscope/qwen3-tts-flash",
                "narration_voice": "Cherry",
                "narration_speed": 1.5,
                "video_generate_audio": False,
                "video_poll_timeout_seconds": 7200,
                "market_github_proxy_prefix": "  https://proxy.example.net/  ",
                "text_backend_script": "gemini-aistudio/gemini-3-flash-preview",
            },
        )
        assert res.status_code == 200
        settings = res.json()["settings"]
        assert settings["default_video_backend"] == "ark/doubao-seedance-2-0-260128"
        assert settings["default_video_backend_i2v"] == "minimax/MiniMax-Hailuo-2.3"
        assert settings["default_video_backend_r2v"] == "ark/doubao-seedance-2-0-260128"
        assert settings["text_backend_simple"] == "gemini-aistudio/gemini-3-flash-preview"
        assert settings["text_backend_complex"] == "gemini-aistudio/gemini-3.1-pro-preview"
        assert settings["default_audio_backend"] == "dashscope/qwen3-tts-flash"
        assert settings["narration_voice"] == "Cherry"
        assert settings["narration_speed"] == 1.5
        assert settings["video_generate_audio"] is False
        assert settings["video_poll_timeout_seconds"] == 7200
        assert settings["market_github_proxy_prefix"] == "https://proxy.example.net/"
        assert "text_backend_script" not in settings

        cleared = await client.patch(
            "/api/v1/system/config",
            json={
                "default_video_backend_r2v": "",
                "text_backend_simple": "",
                "narration_speed": None,
                "market_github_proxy_prefix": "",
            },
        )
        assert cleared.status_code == 200
        cs = cleared.json()["settings"]
        assert cs["default_video_backend_r2v"] == ""
        assert cs["text_backend_simple"] == ""
        assert cs["narration_speed"] is None
        assert cs["market_github_proxy_prefix"] == ""

    async with db_factory() as session:
        stored = await ConfigService(session).get_all_settings()
    assert "text_backend_script" not in stored


async def test_patch_system_config_rejects_invalid_backends_and_values(db_factory, monkeypatch):
    bind_session_factory(monkeypatch, db_factory)
    async with AsyncClient(transport=ASGITransport(app=_make_app(db_factory)), base_url="http://test") as client:
        assert (
            await client.patch(
                "/api/v1/system/config",
                json={"market_github_proxy_prefix": "https://proxy.example.net/"},
            )
        ).status_code == 200

        for bad_payload in (
            {"default_video_backend": "invalid-no-slash"},
            {"default_video_backend_i2v": "gemini-aistudio/gemini-3.1-flash-image"},
            {"default_audio_backend": "unknown-provider/some-model"},
            {"text_backend_simple": "invalid-no-slash"},
            {"text_backend_simple": "gemini-aistudio/veo-3.1-generate-preview"},
        ):
            res = await client.patch("/api/v1/system/config", json=bad_payload)
            assert res.status_code == 400, bad_payload

        for bad_422 in (
            {"video_poll_timeout_seconds": 59},
            {"narration_speed": 0},
            {"narration_speed": "nan"},
            {"narration_speed": "inf"},
            {"narration_speed": "-inf"},
            {"market_github_proxy_prefix": "http://proxy.example.net/"},
            {"market_github_proxy_prefix": "https://user:secret@proxy.example.net/"},
            {"market_github_proxy_prefix": "https://proxy.example.net/?token=abc"},
            {"market_github_proxy_prefix": "https://proxy.example.net/#frag"},
            {"market_github_proxy_prefix": "https://proxy.example.net/a b/"},
        ):
            res = await client.patch("/api/v1/system/config", json=bad_422)
            assert res.status_code == 422, bad_422

        after = await client.get("/api/v1/system/config")
        assert after.json()["settings"]["market_github_proxy_prefix"] == "https://proxy.example.net/"


async def test_global_narration_settings_and_tts_model_capabilities(db_factory, monkeypatch):
    bind_session_factory(monkeypatch, db_factory)
    async with db_factory() as session:
        svc = ConfigService(session)
        await svc.set_setting("default_audio_backend", "dashscope/qwen3-tts-flash")
        await svc.set_setting("narration_voice", "Ethan")
        await svc.set_setting("narration_speed", "1.2")
        await session.commit()

    async with AsyncClient(transport=ASGITransport(app=_make_app(db_factory)), base_url="http://test") as client:
        narration = await client.get("/api/v1/system/global-narration-settings")
        assert narration.status_code == 200
        assert narration.json() == {
            "audio_backend": "dashscope/qwen3-tts-flash",
            "narration_voice": "Ethan",
            "narration_speed": 1.2,
        }

        incomplete = await client.get("/api/v1/system/tts-model-capabilities", params={"backend": "dashscope"})
        assert incomplete.status_code == 422

        retired = await client.get(
            "/api/v1/system/tts-model-capabilities",
            params={"backend": "minimax/speech-retired"},
            headers={"Accept-Language": "en"},
        )
        assert retired.status_code == 400
        assert "re-select a model" in retired.json()["detail"]


async def test_options_merge_enabled_custom_models_and_localized_display_names(db_factory, monkeypatch):
    bind_session_factory(monkeypatch, db_factory)
    async with db_factory() as session:
        cred_repo = CredentialRepository(session)
        await cred_repo.create(provider="ark", name="Ark", api_key="ark-key")
        await cred_repo.create(provider="openai", name="OpenAI", api_key="sk-key")

        cp_repo = CustomProviderRepository(session)
        p_enabled = await cp_repo.create_provider(
            display_name="我的自定义服务",
            discovery_format="openai",
            base_url="https://api.example.com/v1",
            api_key="sk-custom",
            models=[
                {
                    "model_id": "my-text",
                    "display_name": "我的文本模型",
                    "endpoint": "openai-chat",
                    "is_default": True,
                    "is_enabled": True,
                },
                {
                    "model_id": "my-image",
                    "display_name": "我的生图模型",
                    "endpoint": "openai-images",
                    "is_default": True,
                    "is_enabled": True,
                },
                {
                    "model_id": "my-video",
                    "display_name": "我的视频模型",
                    "endpoint": "newapi-video",
                    "is_default": True,
                    "is_enabled": True,
                },
                {
                    "model_id": "disabled-text",
                    "display_name": "禁用模型",
                    "endpoint": "openai-chat",
                    "is_default": False,
                    "is_enabled": False,
                },
            ],
        )
        p_all_disabled = await cp_repo.create_provider(
            display_name="All Disabled",
            discovery_format="openai",
            base_url="https://disabled.example.com/v1",
            api_key="sk-off",
            models=[
                {
                    "model_id": "off-model",
                    "display_name": "Off",
                    "endpoint": "openai-chat",
                    "is_default": False,
                    "is_enabled": False,
                }
            ],
        )
        await session.commit()

    async with AsyncClient(transport=ASGITransport(app=_make_app(db_factory)), base_url="http://test") as client:
        zh = (await client.get("/api/v1/system/config", headers={"Accept-Language": "zh"})).json()["options"]
        en = (await client.get("/api/v1/system/config", headers={"Accept-Language": "en"})).json()["options"]

    prefix = f"custom-{p_enabled.id}"
    assert f"{prefix}/my-text" in zh["text_backends"]
    assert f"{prefix}/my-text" not in zh["image_backends"]
    assert f"{prefix}/my-image" in zh["image_backends"]
    assert f"{prefix}/my-video" in zh["video_backends"]
    assert f"{prefix}/disabled-text" not in zh["text_backends"]
    assert f"custom-{p_all_disabled.id}" not in zh["provider_names"]

    # Builtin provider names localize per request; user-authored custom names stay verbatim
    assert zh["provider_names"]["ark"] == "火山方舟"
    assert en["provider_names"]["ark"] == "Volcengine Ark"
    assert en["provider_names"][prefix] == "我的自定义服务"
    assert en["model_names"][f"{prefix}/my-text"] == "我的文本模型"

    ark_text = catalog_query.default_model("ark", "text")
    assert ark_text is not None
    ark_model = catalog_query.get_model("ark", ark_text)
    assert ark_model is not None
    assert zh["model_names"][f"ark/{ark_text}"] == ark_model.display_name
    assert en["model_names"][f"ark/{ark_text}"] == ark_model.display_name

    listed = [*zh["video_backends"], *zh["image_backends"], *zh["text_backends"], *zh["audio_backends"]]
    assert listed
    assert [opt for opt in listed if opt not in zh["model_names"]] == []


async def test_build_options_custom_provider_db_failure_is_nonfatal(db_factory):
    async with db_factory() as session:
        svc = ConfigService(session)
        broken_session = MagicMock(spec=AsyncSession)
        broken_session.execute = AsyncMock(side_effect=RuntimeError("db unavailable"))
        options = await system_config_router._build_options(svc, broken_session)

    assert "video_backends" in options
    assert "image_backends" in options
    assert "text_backends" in options
    assert options["provider_names"] == {}
