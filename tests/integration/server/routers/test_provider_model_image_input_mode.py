"""供应商模型级图片传入方式（default / url）接口、注册表真源与本地持久化集成测试。"""

from __future__ import annotations

import importlib
from collections.abc import Generator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lib.backends.backend_assembly.specs import PROVIDER_ENDPOINT_SPECS, builtin_endpoint_supports_image_url
from lib.backends.image_backends.registry import (
    channel_url_image_slots as image_url_slots,
)
from lib.backends.image_backends.registry import (
    get_registered_backends as get_image_backends,
)
from lib.backends.video_backends.registry import (
    channel_url_image_slots as video_url_slots,
)
from lib.backends.video_backends.registry import (
    get_registered_backends as get_video_backends,
)
from lib.catalog import query as catalog
from lib.custom_provider.comfyui.comfyui_backend import ComfyuiVideoBackend
from lib.custom_provider.comfyui.comfyui_image_backend import ComfyuiImageBackend
from lib.custom_provider.endpoints import ENDPOINT_REGISTRY
from lib.db import get_async_session
from lib.db.models.builtin_provider_model import BuiltinProviderModelState
from server.error_handlers import register_error_handlers
from server.routers import custom_endpoints, custom_providers, provider_models
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth


@pytest.fixture
def mode_client(db_factory: async_sessionmaker[AsyncSession]) -> Generator[TestClient]:
    app = FastAPI()
    register_error_handlers(app)

    async def _override_session():
        async with db_factory() as session:
            yield session

    app.dependency_overrides[get_async_session] = _override_session
    override_auth(app)
    app.include_router(custom_endpoints.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.include_router(custom_providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.include_router(provider_models.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    with TestClient(app) as client:
        yield client
    catalog.install_user_added_models(())
    catalog.install_user_entries(())


def test_builtin_channel_registry_and_endpoint_url_support_declarations() -> None:
    """所有内置图片/视频通道显式声明 URL 槽位；ComfyUI 与纯字节接口显式不支持，首批高频通道支持。"""
    importlib.import_module("lib.backends.image_backends")
    importlib.import_module("lib.backends.video_backends")

    for name in get_image_backends():
        assert isinstance(image_url_slots(name), frozenset), f"image backend {name} missing URL_IMAGE_SLOTS"
    for name in get_video_backends():
        assert isinstance(video_url_slots(name), frozenset), f"video backend {name} missing URL_IMAGE_SLOTS"

    for channel in (
        "ark",
        "ark-seedream-3",
        "ark-seedream-4",
        "dashscope",
        "dashscope-qwen-image",
        "dashscope-wan-image",
        "dashscope-qwen-image-edit",
        "vidu",
        "kling",
        "kling-image",
        "kling-image-single",
        "kling-image-model-path",
        "minimax",
        "minimax-h3-image",
        "grok",
    ):
        assert "reference_images" in image_url_slots(channel), f"expected URL support for image channel {channel}"

    for channel in (
        "ark-seedance-1",
        "ark-seedance-2",
        "ark-seedance-2-5",
        "dashscope-video",
        "vidu",
        "kling",
        "kling-video-model-path",
        "grok",
        "grok-video-classic",
        "grok-video-mixed",
    ):
        assert "start_image" in video_url_slots(channel), f"expected URL support for video channel {channel}"

    for channel in ("openai", "gemini", "agnes", "agnes-image-pixels", "agnes-image-tier"):
        assert image_url_slots(channel) == frozenset(), f"expected no URL support for image channel {channel}"
    for channel in (
        "openai",
        "gemini",
        "gemini-vertex-video",
        "gemini-interactions-video",
        "gemini-vertex-interactions-video",
        "agnes-video-2",
        "agnes-video-2-5",
    ):
        assert video_url_slots(channel) == frozenset(), f"expected no URL support for video channel {channel}"
    assert frozenset() == ComfyuiImageBackend.URL_IMAGE_SLOTS
    assert frozenset() == ComfyuiVideoBackend.URL_IMAGE_SLOTS

    assert builtin_endpoint_supports_image_url("minimax", "video", "minimax-h3") is True
    assert builtin_endpoint_supports_image_url("minimax", "image", "minimax-h3-image") is True
    assert builtin_endpoint_supports_image_url("grok", "video", "grok-video-classic") is True
    assert builtin_endpoint_supports_image_url("grok", "video", "grok-video-mixed") is True
    assert builtin_endpoint_supports_image_url("openai", "image", "openai-images") is False
    assert builtin_endpoint_supports_image_url("gemini-aistudio", "video", "gemini-video") is False
    assert ENDPOINT_REGISTRY["ark-seedance-2"].image_url_input_supported is True
    assert ENDPOINT_REGISTRY["openrouter-images"].image_url_input_supported is True
    assert ENDPOINT_REGISTRY["openai-chat-image"].image_url_input_supported is True
    assert ENDPOINT_REGISTRY["minimax-h3-image"].image_url_input_supported is True
    assert ENDPOINT_REGISTRY["openai-images"].image_url_input_supported is False

    for (provider_id, ep_key), spec in PROVIDER_ENDPOINT_SPECS.items():
        if spec.media_type in ("image", "video"):
            assert isinstance(builtin_endpoint_supports_image_url(provider_id, spec.media_type, ep_key), bool)


def test_endpoint_catalog_exposes_image_url_input_supported(mode_client: TestClient) -> None:
    resp = mode_client.get("/api/v1/custom-providers/endpoints")
    assert resp.status_code == 200
    by_key = {ep["key"]: ep for ep in resp.json()["endpoints"]}
    assert by_key["ark-seedance-2"]["image_url_input_supported"] is True
    assert by_key["minimax-h3"]["image_url_input_supported"] is True
    assert by_key["minimax-h3-image"]["image_url_input_supported"] is True
    assert by_key["openrouter-images"]["image_url_input_supported"] is True
    assert by_key["openai-chat-image"]["image_url_input_supported"] is True
    assert by_key["openai-images"]["image_url_input_supported"] is False
    assert by_key["openai-video"]["image_url_input_supported"] is False


def test_custom_provider_model_image_input_mode_lifecycle_and_validation(mode_client: TestClient) -> None:
    bad_create = mode_client.post(
        "/api/v1/custom-providers",
        json={
            "display_name": "Bad Relay",
            "discovery_format": "openai",
            "base_url": "https://relay.example.invalid/v1",
            "api_key": "sk-test",
            "models": [
                {
                    "model_id": "img-unsupported",
                    "display_name": "Img Unsupported",
                    "endpoint": "openai-images",
                    "image_input_mode": "url",
                }
            ],
        },
    )
    assert bad_create.status_code == 422

    created = mode_client.post(
        "/api/v1/custom-providers",
        json={
            "display_name": "Good Relay",
            "discovery_format": "openai",
            "base_url": "https://relay.example.invalid/v1",
            "api_key": "sk-test",
            "models": [
                {"model_id": "vid-default", "display_name": "Vid Default", "endpoint": "ark-seedance-2"},
                {
                    "model_id": "vid-url",
                    "display_name": "Vid Url",
                    "endpoint": "ark-seedance-2",
                    "image_input_mode": "url",
                },
                {"model_id": "img-bytes", "display_name": "Img Bytes", "endpoint": "openai-images"},
            ],
        },
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    provider_id = f"custom-{pid}"
    by_id = {m["model_id"]: m for m in created.json()["models"]}
    assert by_id["vid-default"]["image_input_mode"] == "default"
    assert by_id["vid-default"]["image_url_input_supported"] is True
    assert by_id["vid-url"]["image_input_mode"] == "url"
    assert by_id["img-bytes"]["image_url_input_supported"] is False

    detail = mode_client.get(f"/api/v1/providers/{provider_id}/models/vid-default")
    assert detail.status_code == 200
    assert detail.json()["image_input_mode"] == "default"
    assert detail.json()["image_url_input_supported"] is True

    invalid_put = mode_client.put(
        f"/api/v1/custom-providers/{pid}",
        json={
            "display_name": "Good Relay",
            "base_url": "https://relay.example.invalid/v1",
            "models": [
                {
                    "model_id": "vid-default",
                    "display_name": "Vid Default",
                    "endpoint": "openai-video",
                    "image_input_mode": "url",
                }
            ],
        },
    )
    assert invalid_put.status_code == 422
    assert "URL" in invalid_put.json()["detail"]

    switched = mode_client.patch(
        f"/api/v1/providers/{provider_id}/models/vid-default",
        json={"image_input_mode": "url"},
    )
    assert switched.status_code == 200, switched.text
    assert switched.json()["image_input_mode"] == "url"

    reset = mode_client.patch(
        f"/api/v1/providers/{provider_id}/models/vid-default",
        json={"image_input_mode": None},
    )
    assert reset.status_code == 200, reset.text
    assert reset.json()["image_input_mode"] == "default"

    ep_switched = mode_client.patch(
        f"/api/v1/providers/{provider_id}/models/vid-url",
        json={"endpoint": "openai-video"},
    )
    assert ep_switched.status_code == 200, ep_switched.text
    assert ep_switched.json()["image_input_mode"] == "default"
    assert ep_switched.json()["image_url_input_supported"] is False

    rejected = mode_client.patch(
        f"/api/v1/providers/{provider_id}/models/img-bytes",
        json={"image_input_mode": "url"},
    )
    assert rejected.status_code == 422


async def test_builtin_official_model_persists_local_preference_without_mutating_catalog(
    mode_client: TestClient,
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    """官方收录模型（如方舟视频/百炼/MiniMax/Grok）持久化本地图片传入方式，不改写官方目录；不支持的官方模型拒绝。"""
    ark_models = mode_client.get("/api/v1/providers/ark/models").json()["models"]
    ark_video = next(m for m in ark_models if m["official"] and m["media_type"] == "video" and m["enabled"])
    ark_model_id = ark_video["model_id"]

    before_catalog = catalog.factory_snapshot()

    detail = mode_client.get(f"/api/v1/providers/ark/models/{ark_model_id}")
    assert detail.status_code == 200
    assert detail.json()["image_input_mode"] == "default"
    assert detail.json()["image_url_input_supported"] is True

    saved = mode_client.patch(
        f"/api/v1/providers/ark/models/{ark_model_id}",
        json={"image_input_mode": "url"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["image_input_mode"] == "url"

    async with db_factory() as session:
        row = (
            await session.execute(
                select(BuiltinProviderModelState).where(
                    BuiltinProviderModelState.provider_id == "ark",
                    BuiltinProviderModelState.model_id == ark_model_id,
                )
            )
        ).scalar_one()
        assert row.image_input_mode == "url"
    assert catalog.factory_snapshot() == before_catalog

    reloaded = mode_client.get(f"/api/v1/providers/ark/models/{ark_model_id}")
    assert reloaded.status_code == 200
    assert reloaded.json()["image_input_mode"] == "url"

    reset = mode_client.patch(
        f"/api/v1/providers/ark/models/{ark_model_id}",
        json={"image_input_mode": None},
    )
    assert reset.status_code == 200
    assert reset.json()["image_input_mode"] == "default"

    openai_models = mode_client.get("/api/v1/providers/openai/models").json()["models"]
    openai_img = next(m for m in openai_models if m["official"] and m["media_type"] == "image")
    openai_detail = mode_client.get(f"/api/v1/providers/openai/models/{openai_img['model_id']}")
    assert openai_detail.status_code == 200
    assert openai_detail.json()["image_url_input_supported"] is False
    bad = mode_client.patch(
        f"/api/v1/providers/openai/models/{openai_img['model_id']}",
        json={"image_input_mode": "url"},
    )
    assert bad.status_code == 422


def test_definition_update_clears_stale_image_mode(mode_client):
    from tests.factories import custom_endpoint_definition

    definition = custom_endpoint_definition()
    endpoint = mode_client.post("/api/v1/custom-endpoints", json=definition)
    assert endpoint.status_code == 201, endpoint.text
    key = endpoint.json()["key"]
    created = mode_client.post(
        "/api/v1/custom-providers",
        json={
            "display_name": "Relay",
            "discovery_format": "openai",
            "base_url": "https://relay.test",
            "api_key": "fixture",
            "models": [{"model_id": "video", "display_name": "Video", "endpoint": key, "image_input_mode": "url"}],
        },
    )
    assert created.status_code == 201, created.text
    definition["inputs"]["first_frame"]["encoding"] = "base64"
    saved = mode_client.put(f"/api/v1/custom-endpoints/{endpoint.json()['id']}", json=definition)
    assert saved.status_code == 200, saved.text
    model = mode_client.patch(
        f"/api/v1/providers/custom-{created.json()['id']}/models/video", json={"display_name": "Edited"}
    )
    assert model.status_code == 200, model.text
    assert model.json()["image_input_mode"] == "default"
