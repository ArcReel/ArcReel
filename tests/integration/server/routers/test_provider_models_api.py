"""供应商模型接口：列出、启用与停用、按 ID 添加与移除、Sheet 的供应商设置与模型信息，绑内存库。"""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from arcreel_catalog_core import EntryKey
from lib.catalog import builtin_discovery
from lib.catalog import query as catalog
from lib.config.model_setting_keys import GLOBAL_MODEL_SETTING_KEYS
from lib.config.service import ConfigService
from lib.db import get_async_session
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from server.routers import catalog as catalog_router
from server.routers import provider_models
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.catalog_support import install_catalog, with_min_app_version
from tests.http_capture import capture_http


@pytest.fixture
def models_client(db_factory: async_sessionmaker[AsyncSession]) -> Generator[TestClient]:
    app = FastAPI()

    async def _override_session():
        async with db_factory() as session:
            yield session

    app.dependency_overrides[get_async_session] = _override_session
    override_auth(app)
    app.include_router(provider_models.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.include_router(catalog_router.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    with TestClient(app) as test_client:
        yield test_client
    catalog.install_user_added_models(())
    catalog.install_user_entries(())


def _models(client: TestClient, provider_id: str) -> dict[str, dict]:
    resp = client.get(f"/api/v1/providers/{provider_id}/models")
    assert resp.status_code == 200
    return {item["model_id"]: item for item in resp.json()["models"]}


async def _disabled(db_factory: async_sessionmaker[AsyncSession], provider_id: str) -> frozenset[str]:
    async with db_factory() as session:
        statuses = await ConfigService(session).get_all_providers_status()
    return next(s.disabled_models for s in statuses if s.name == provider_id)


def test_builtin_list_has_state_flags_and_price_summary(models_client: TestClient) -> None:
    models = _models(models_client, "agnes")

    default = models["agnes-3.0-flash"]
    assert (default["enabled"], default["is_default"], default["official"], default["flags"]) == (
        True,
        True,
        True,
        [],
    )
    assert default["price"] == {
        "currency": "USD",
        "items": [
            {"meter": "uncached_input_tokens", "min_price": 0.05, "max_price": 0.05, "per": 1_000_000},
            {"meter": "output_tokens", "min_price": 0.15, "max_price": 0.15, "per": 1_000_000},
        ],
    }
    legacy = models["agnes-2.0-flash"]
    assert (legacy["enabled"], legacy["is_default"]) == (False, False)
    assert "discontinued" in legacy["flags"]
    assert models_client.get("/api/v1/providers/nope/models").status_code == 404


async def test_version_gated_model_is_listed_with_its_requirement_but_never_usable(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """最低应用版本高于当前版本的官方收录模型：列表末尾照常列出并带所需版本，但不启用、不作默认，也不能启用。"""
    install_catalog(
        monkeypatch, with_min_app_version(catalog.factory_snapshot(), "agnes", "agnes-3.0-flash", "999.0.0")
    )

    resp = models_client.get("/api/v1/providers/agnes/models")
    assert resp.status_code == 200
    gated = resp.json()["models"][-1]
    assert gated["model_id"] == "agnes-3.0-flash"
    assert (gated["min_app_version"], gated["min_app_version_satisfied"]) == ("999.0.0", False)
    assert (gated["enabled"], gated["is_default"], gated["official"]) == (False, False, True)
    others = resp.json()["models"][:-1]
    assert others
    assert all(item["min_app_version_satisfied"] for item in others)

    enable = models_client.put(
        "/api/v1/providers/agnes/models/enabled", json={"model_id": "agnes-3.0-flash", "enabled": True}
    )
    assert enable.status_code == 404
    async with db_factory() as session:
        statuses = await ConfigService(session).get_all_providers_status()
    agnes = next(s for s in statuses if s.name == "agnes")
    assert "agnes-3.0-flash" not in (agnes.models or {})


async def test_disabling_default_model_takes_effect_immediately(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession]
) -> None:
    resp = models_client.put(
        "/api/v1/providers/agnes/models/enabled", json={"model_id": "agnes-3.0-flash", "enabled": False}
    )

    assert resp.status_code == 200
    assert (resp.json()["enabled"], resp.json()["is_default"]) == (False, False)
    assert "agnes-3.0-flash" in await _disabled(db_factory, "agnes")

    models_client.put("/api/v1/providers/agnes/models/enabled", json={"model_id": "agnes-3.0-flash", "enabled": True})
    assert "agnes-3.0-flash" not in await _disabled(db_factory, "agnes")

    models_client.put("/api/v1/providers/agnes/models/enabled", json={"model_id": "agnes-2.0-flash", "enabled": True})
    models = _models(models_client, "agnes")
    assert models["agnes-2.0-flash"]["enabled"] is True
    assert models["agnes-2.0-flash"]["lifecycle"]["status"] == "discontinued"
    assert "agnes-2.0-flash" in await _disabled(db_factory, "agnes")
    missing = models_client.put("/api/v1/providers/agnes/models/enabled", json={"model_id": "nope", "enabled": True})
    assert missing.status_code == 404


def test_add_by_id_matches_listing_exactly_and_by_media_type(models_client: TestClient) -> None:
    assert models_client.post("/api/v1/providers/kling/models", json={"model_id": "kling-v3-omni"}).status_code == 422

    models_client.put(
        "/api/v1/providers/kling/models/enabled", json={"model_id": "kling-v3-omni-image", "enabled": False}
    )
    resp = models_client.post(
        "/api/v1/providers/kling/models", json={"model_id": "kling-v3-omni", "media_type": "image"}
    )

    assert resp.status_code == 201
    body = resp.json()
    assert body["official"] is True
    assert (body["model"]["model_id"], body["model"]["enabled"]) == ("kling-v3-omni-image", True)


def test_add_from_catalog_enables_the_official_model_whose_api_name_differs_from_the_entry(
    models_client: TestClient,
) -> None:
    """「模型目录」里选的条目对应这个供应商官方收录的模型（API 模型名与官方模型名不同）：启用它，不另建用户添加的模型。"""
    models_client.put(
        "/api/v1/providers/ark/models/enabled", json={"model_id": "doubao-seedance-2-0-260128", "enabled": False}
    )

    resp = models_client.post(
        "/api/v1/providers/ark/models",
        json={
            "model_id": "doubao-seedance-2.0",
            "media_type": "video",
            "entry_binding": "bytedance/doubao-seedance-2.0",
        },
    )

    assert resp.status_code == 201
    body = resp.json()
    assert body["official"] is True
    assert (body["model"]["model_id"], body["model"]["enabled"]) == ("doubao-seedance-2-0-260128", True)
    assert "doubao-seedance-2.0" not in _models(models_client, "ark")


def test_add_unlisted_model_as_user_added_then_remove(models_client: TestClient) -> None:
    resp = models_client.post("/api/v1/providers/ark/models", json={"model_id": "my-private-ep", "media_type": "text"})

    assert resp.status_code == 201
    added = resp.json()
    assert added["official"] is False
    assert (added["model"]["display_name"], added["model"]["flags"]) == (None, ["unpriced"])
    assert catalog.get_model("ark", "my-private-ep", media_type="text") is not None
    assert models_client.post("/api/v1/providers/ark/models", json={"model_id": "my-private-ep"}).status_code == 422

    assert models_client.delete("/api/v1/providers/ark/models/my-private-ep").status_code == 204
    assert "my-private-ep" not in _models(models_client, "ark")
    assert catalog.get_model("ark", "my-private-ep") is None


def test_user_added_model_matches_entry_by_name(models_client: TestClient) -> None:
    resp = models_client.post("/api/v1/providers/grok/models", json={"model_id": "google/gemini-3-flash-preview"})

    assert resp.status_code == 201
    model = resp.json()["model"]
    assert (model["media_type"], model["display_name"], model["flags"]) == ("text", _flash_name(), [])
    assert model["price"]["currency"] == "USD"


def test_add_by_id_infers_media_type_by_name_when_no_entry_matches(models_client: TestClient) -> None:
    resp = models_client.post("/api/v1/providers/ark/models", json={"model_id": "acme-video-x1"})

    assert resp.status_code == 201
    assert (resp.json()["model"]["media_type"], resp.json()["official"]) == ("video", False)


def test_official_model_cannot_be_removed_and_unsupported_media_type_is_rejected(models_client: TestClient) -> None:
    assert models_client.delete("/api/v1/providers/agnes/models/agnes-3.0-flash").status_code == 422
    assert models_client.delete("/api/v1/providers/agnes/models/nope").status_code == 404
    resp = models_client.post(
        "/api/v1/providers/openai/models", json={"model_id": "mystery-clip", "media_type": "video"}
    )
    assert resp.status_code == 422


async def test_custom_provider_list_and_disable_clears_default(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession]
) -> None:
    async with db_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="中转站",
            discovery_format="openai",
            base_url="https://relay.example.com/v1",
            api_key="k",
            models=[
                {
                    "model_id": "anthropic/gemini-3-flash-preview",
                    "display_name": "anthropic/gemini-3-flash-preview",
                    "endpoint": "openai-chat",
                    "is_default": True,
                    "is_enabled": True,
                },
                {"model_id": "house-model", "display_name": "自家模型", "endpoint": "openai-chat", "is_enabled": True},
            ],
        )
        await session.commit()
        provider_id = f"custom-{provider.id}"

    models = _models(models_client, provider_id)
    matched = models["anthropic/gemini-3-flash-preview"]
    assert (matched["display_name"], matched["is_default"], matched["endpoint"], matched["flags"]) == (
        _flash_name(),
        True,
        "openai-chat",
        [],
    )
    house = models["house-model"]
    assert (house["display_name"], house["flags"], house["price"]) == ("自家模型", ["unpriced"], None)

    worker = SimpleNamespace(reload_limits=AsyncMock())
    cast("FastAPI", models_client.app).state.generation_worker = worker
    resp = models_client.put(
        f"/api/v1/providers/{provider_id}/models/enabled",
        json={"model_id": "anthropic/gemini-3-flash-preview", "enabled": False},
    )
    assert (resp.json()["enabled"], resp.json()["is_default"]) == (False, False)
    worker.reload_limits.assert_awaited_once()
    async with db_factory() as session:
        row = await CustomProviderRepository(session).get_model_by_ids(provider.id, "anthropic/gemini-3-flash-preview")
    assert row is not None
    assert (row.is_enabled, row.is_default) == (False, False)


def _add_user_model(client: TestClient, provider_id: str, model_id: str, media_type: str) -> None:
    resp = client.post(f"/api/v1/providers/{provider_id}/models", json={"model_id": model_id, "media_type": media_type})
    assert resp.status_code == 201


@pytest.mark.parametrize(
    ("provider_id", "model_id", "expected"),
    [
        ("ark", "doubao-seedream-4-5-251128", 14),
        ("grok", "grok-imagine-image", 5),
        ("agnes", "agnes-image-2.5-flash", None),
    ],
)
def test_official_image_models_show_the_effective_reference_limit(
    models_client: TestClient, provider_id: str, model_id: str, expected: int | None
) -> None:
    caps = models_client.get(f"/api/v1/providers/{provider_id}/models/{model_id}").json()["capabilities"]
    assert caps["editable"] == []
    assert caps["effective"]["max_reference_images"] == expected


def test_capabilities_list_every_dimension_to_display_in_interface_order(models_client: TestClient) -> None:
    caps = models_client.get("/api/v1/providers/ark/models/doubao-seedream-4-5-251128").json()["capabilities"]

    assert caps["displayed"] == ["text_to_image", "image_to_image", "max_reference_images"]


def test_user_added_video_model_overrides_take_effect_at_runtime(models_client: TestClient) -> None:
    from lib.backends.backend_assembly.specs import builtin_video_capabilities_for_model

    _add_user_model(models_client, "ark", "my-video-ep", "video")

    detail = models_client.get("/api/v1/providers/ark/models/my-video-ep").json()
    caps = detail["capabilities"]
    assert (caps["base"]["durations"], caps["base"]["resolutions"], caps["base"]["audio_switch_controllable"]) == (
        [4, 8],
        None,
        True,
    )
    assert {"durations", "duration_constraints", "resolutions", "has_audio_track"} <= set(caps["editable"])
    assert (detail["multiplier"], detail["entry"]) == (1.0, None)

    resp = models_client.patch(
        "/api/v1/providers/ark/models/my-video-ep",
        json={
            "multiplier": 0.5,
            "capability_overrides": {
                "durations": [10, 5],
                "resolutions": ["720p", "1080p"],
                "duration_constraints": {"by_resolution": {"1080P": [5]}},
                "audio_track": "always_off",
            },
        },
    )

    assert resp.status_code == 200
    saved = resp.json()
    assert saved["multiplier"] == 0.5
    assert saved["capabilities"]["effective"]["durations"] == [5, 10]
    assert saved["capabilities"]["base"]["durations"] == [4, 8]
    model = catalog.get_model("ark", "my-video-ep", media_type="video")
    assert model is not None
    assert (model.supported_durations, model.resolutions, model.duration_resolution_constraints) == (
        [5, 10],
        ["720p", "1080p"],
        {"1080p": [5]},
    )
    assert builtin_video_capabilities_for_model("ark", "my-video-ep").audio_track.value == "always_off"
    price = catalog.provider_model_price("ark", "my-video-ep", "video")
    assert price is not None
    assert price.multiplier == 0.5

    models_client.patch("/api/v1/providers/ark/models/my-video-ep", json={"capability_overrides": None})
    cleared = catalog.get_model("ark", "my-video-ep", media_type="video")
    assert cleared is not None
    assert cleared.supported_durations == [4, 8]


def test_official_model_settings_only_enable(models_client: TestClient) -> None:
    detail = models_client.get("/api/v1/providers/agnes/models/agnes-3.0-flash").json()
    assert (detail["multiplier"], detail["capabilities"]["editable"]) == (None, [])
    assert detail["entry"]["display_name"]

    for body in ({"multiplier": 2}, {"capability_overrides": {"image_input": False}}, {"model_id": "renamed"}):
        assert models_client.patch("/api/v1/providers/agnes/models/agnes-3.0-flash", json=body).status_code == 422
    resp = models_client.patch("/api/v1/providers/agnes/models/agnes-3.0-flash", json={"is_default": True})
    assert resp.status_code == 422

    resp = models_client.patch("/api/v1/providers/agnes/models/agnes-3.0-flash", json={"enabled": False})
    assert (resp.status_code, resp.json()["model"]["enabled"]) == (200, False)


def test_user_added_overrides_are_validated_by_media_type(models_client: TestClient) -> None:
    _add_user_model(models_client, "ark", "my-text-ep", "text")
    url = "/api/v1/providers/ark/models/my-text-ep"

    assert models_client.patch(url, json={"capability_overrides": {"durations": [5]}}).status_code == 422
    assert models_client.patch(url, json={"capability_overrides": {"max_output_tokens": 0}}).status_code == 422

    resp = models_client.patch(url, json={"capability_overrides": {"image_input": True, "max_output_tokens": 4096}})
    assert resp.status_code == 200
    model = catalog.get_model("ark", "my-text-ep", media_type="text")
    assert model is not None
    assert ("vision" in model.capabilities, model.max_output_tokens) == (True, 4096)


def test_user_added_model_rename(models_client: TestClient) -> None:
    _add_user_model(models_client, "ark", "my-text-ep", "text")

    resp = models_client.patch("/api/v1/providers/ark/models/my-text-ep", json={"model_id": "my-text-ep-v2"})

    assert (resp.status_code, resp.json()["model"]["model_id"]) == (200, "my-text-ep-v2")
    assert models_client.get("/api/v1/providers/ark/models/my-text-ep").status_code == 404
    assert catalog.get_model("ark", "my-text-ep-v2", media_type="text") is not None
    official = next(m for m in _models(models_client, "ark").values() if m["official"])
    resp = models_client.patch(
        "/api/v1/providers/ark/models/my-text-ep-v2", json={"model_id": official["api_model_name"]}
    )
    assert resp.status_code == 422


async def _custom_provider(db_factory: async_sessionmaker[AsyncSession], models: list[dict]) -> int:
    async with db_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="中转站",
            discovery_format="openai",
            base_url="https://relay.example.com/v1",
            api_key="k",
            models=models,
        )
        await session.commit()
        return provider.id


async def test_custom_unmatched_video_model_detail_and_settings(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession]
) -> None:
    db_id = await _custom_provider(
        db_factory,
        [
            {"model_id": "house-video", "display_name": "house-video", "endpoint": "newapi-video", "is_enabled": True},
            {
                "model_id": "other-video",
                "display_name": "other-video",
                "endpoint": "newapi-video",
                "is_enabled": True,
                "is_default": True,
            },
        ],
    )
    url = f"/api/v1/providers/custom-{db_id}/models/house-video"

    detail = models_client.get(url).json()
    caps = detail["capabilities"]
    assert (caps["media_type"], caps["base"]["durations"], detail["endpoint"]) == ("video", [4, 8], "newapi-video")
    assert "durations" in caps["editable"]
    assert detail["requests"]

    resp = models_client.patch(
        url,
        json={"is_default": True, "multiplier": 2, "capability_overrides": {"durations": [6, 12]}},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert (body["model"]["is_default"], body["multiplier"]) == (True, 2.0)
    assert body["capabilities"]["effective"]["durations"] == [6, 12]
    models = _models(models_client, f"custom-{db_id}")
    assert models["other-video"]["is_default"] is False

    resp = models_client.patch(url, json={"capability_overrides": {"image_input": True}})
    assert resp.status_code == 422


async def test_custom_kling_omni_reference_audio_is_read_only(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession]
) -> None:
    model_id = "kling-v3-omni"
    db_id = await _custom_provider(
        db_factory,
        [{"model_id": model_id, "display_name": model_id, "endpoint": "kling-video-audio", "is_enabled": True}],
    )
    url = f"/api/v1/providers/custom-{db_id}/models/{model_id}"
    field = "reference_route_has_audio_track"

    saved = models_client.patch(url, json={"capability_overrides": {field: True}})
    assert saved.status_code == 422

    detail = models_client.get(url)
    assert detail.status_code == 200
    caps = detail.json()["capabilities"]
    assert field in caps["displayed"]
    assert caps["effective"][field] is False
    assert field not in caps["overrides"]
    assert field not in caps["editable"]
    assert "has_audio_track" in caps["editable"]


async def test_custom_model_rename_rewrites_and_remove_clears_references(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession]
) -> None:
    db_id = await _custom_provider(
        db_factory,
        [
            {"model_id": "house-model", "display_name": "house-model", "endpoint": "openai-chat", "is_enabled": True},
            {"model_id": "spare", "display_name": "spare", "endpoint": "openai-chat", "is_enabled": True},
        ],
    )
    provider_id = f"custom-{db_id}"
    async with db_factory() as session:
        await ConfigService(session).set_setting("default_text_backend", f"{provider_id}/house-model")
        await session.commit()
    from lib.project.project_manager import get_project_manager

    pm = get_project_manager()
    pm.create_project("demo")
    pm.create_project_metadata("demo", title="演示")
    pm.update_project("demo", lambda p: p.update({"text_backend_simple": f"{provider_id}/house-model"}))

    refs = models_client.get(f"/api/v1/providers/{provider_id}/model-references", params={"model_id": "house-model"})
    assert refs.json() == {"settings": ["default_text_backend"], "projects": [{"name": "demo", "title": "演示"}]}

    resp = models_client.patch(f"/api/v1/providers/{provider_id}/models/house-model", json={"model_id": "house-v2"})
    assert (resp.status_code, resp.json()["model"]["model_id"], resp.json()["model"]["display_name"]) == (
        200,
        "house-v2",
        None,
    )
    assert (
        models_client.patch(f"/api/v1/providers/{provider_id}/models/house-v2", json={"model_id": "spare"}).status_code
        == 422
    )
    async with db_factory() as session:
        assert await ConfigService(session).get_setting("default_text_backend", "") == f"{provider_id}/house-v2"
    assert pm.load_project("demo")["text_backend_simple"] == f"{provider_id}/house-v2"

    assert models_client.delete(f"/api/v1/providers/{provider_id}/models/house-v2").status_code == 204
    async with db_factory() as session:
        assert await ConfigService(session).get_setting("default_text_backend", "") == ""
    assert "text_backend_simple" not in pm.load_project("demo")

    assert models_client.delete(f"/api/v1/providers/{provider_id}/models/spare").status_code == 204
    assert set(_models(models_client, provider_id)) == set()


_FLASH = {"maker": "google", "name": "gemini-3-flash-preview", "media_type": "text"}
_FLASH_URL = "/api/v1/providers/gemini-aistudio/models/gemini-3-flash-preview"


def _flash():
    """官方数据里的 Gemini 3 Flash 条目。期望值从它读，出厂快照随目录数据更新时测试不必改。"""
    entry = catalog.get_entry(EntryKey("google", "gemini-3-flash-preview", "text"))
    assert entry is not None
    return entry


def _flash_name() -> str:
    return _flash().display_name


async def _share_flash(db_factory: async_sessionmaker[AsyncSession]) -> str:
    """让 Vertex AI（配好密钥）与一个中转站也使用 Gemini 3 Flash 的条目，返回中转站的供应商 ID。"""
    async with db_factory() as session:
        await CredentialRepository(session).create("gemini-vertex", "k", api_key="k")
        await session.commit()
    db_id = await _custom_provider(
        db_factory,
        [
            {
                "model_id": "anthropic/gemini-3-flash-preview",
                "display_name": "anthropic/gemini-3-flash-preview",
                "endpoint": "openai-chat",
                "is_enabled": True,
            }
        ],
    )
    return f"custom-{db_id}"


async def test_modify_official_entry_then_restore_official_data(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession]
) -> None:
    relay = await _share_flash(db_factory)
    official = _flash()

    entry = models_client.get(_FLASH_URL).json()["entry"]
    assert (entry["source"], entry["official"], entry["display_name"]) == ("official", None, official.display_name)
    assert entry["shared_with"] == [
        {"provider_id": "gemini-vertex", "display_name": "Vertex AI"},
        {"provider_id": relay, "display_name": "中转站"},
    ]

    resp = models_client.patch(
        _FLASH_URL,
        json={
            "enabled": False,
            "entry": {**_FLASH, "display_name": "My Flash", "facts": {"image_input": False, "max_output_tokens": 1000}},
        },
    )

    assert resp.status_code == 200
    body = resp.json()
    assert (body["model"]["enabled"], body["model"]["display_name"]) == (False, "My Flash")
    assert "modified" in body["model"]["flags"]
    assert body["entry"]["source"] == "modified"
    assert body["entry"]["facts"]["max_output_tokens"] == 1000
    assert body["entry"]["official"] == {
        "display_name": official.display_name,
        "facts": {
            "image_input": official.facts.image_input,
            "structured_output": official.facts.structured_output,
            "max_output_tokens": official.facts.max_output_tokens,
            "reasoning_efforts": (
                None if official.facts.reasoning_efforts is None else list(official.facts.reasoning_efforts)
            ),
        },
        "price": entry["price"],
    }
    vertex = _models(models_client, "gemini-vertex")["gemini-3-flash-preview"]
    assert (vertex["display_name"], "modified" in vertex["flags"]) == ("My Flash", True)
    relay_model = _models(models_client, relay)["anthropic/gemini-3-flash-preview"]
    assert relay_model["display_name"] == "My Flash"
    runtime = catalog.get_model("gemini-vertex", "gemini-3-flash-preview")
    assert runtime is not None
    assert (runtime.max_output_tokens, "vision" in runtime.capabilities) == (1000, False)

    resp = models_client.post("/api/v1/catalog/entries/restore-official", json=_FLASH)

    assert resp.status_code == 204
    entry = models_client.get(_FLASH_URL).json()["entry"]
    assert (entry["source"], entry["display_name"], entry["facts"]["max_output_tokens"]) == (
        "official",
        official.display_name,
        official.facts.max_output_tokens,
    )
    vertex = _models(models_client, "gemini-vertex")["gemini-3-flash-preview"]
    assert (vertex["display_name"], "modified" in vertex["flags"]) == (official.display_name, False)
    runtime = catalog.get_model("gemini-vertex", "gemini-3-flash-preview")
    assert runtime is not None
    assert runtime.max_output_tokens == official.facts.max_output_tokens


def test_entry_change_is_saved_atomically_with_provider_settings(models_client: TestClient) -> None:
    resp = models_client.patch(_FLASH_URL, json={"multiplier": 2, "entry": {**_FLASH, "display_name": "My Flash"}})

    assert resp.status_code == 422
    entry = models_client.get(_FLASH_URL).json()["entry"]
    assert (entry["source"], entry["display_name"]) == ("official", _flash_name())


def test_entry_edit_is_validated_and_must_target_the_mapped_entry(models_client: TestClient) -> None:
    resp = models_client.patch(_FLASH_URL, json={"entry": {**_FLASH, "facts": {"max_output_tokens": 0}}})
    assert resp.status_code == 422

    other = {**_FLASH, "name": "gemini-3.1-pro-preview"}
    resp = models_client.patch(_FLASH_URL, json={"entry": {**other, "display_name": "x"}})
    assert resp.status_code == 409

    resp = models_client.patch(_FLASH_URL, json={"entry": {**_FLASH, "display_name": _flash_name()}})
    assert resp.status_code == 200
    assert resp.json()["entry"]["source"] == "official"


def test_entry_price_table_is_shown_edited_cleared_and_compared_with_official(models_client: TestClient) -> None:
    entry = models_client.get(_FLASH_URL).json()["entry"]
    official_price = entry["price"]
    assert official_price["currency"] == "USD"
    assert {meter["meter"] for meter in official_price["meters"]} >= {"uncached_input_tokens", "output_tokens"}

    new_price = {
        "currency": "CNY",
        "meters": [
            {
                "meter": "uncached_input_tokens",
                "dims": ["context_tier"],
                "rows": [{"when": {"context_tier": 0}, "price": 1.5}, {"when": {"context_tier": 100000}, "price": 3}],
            },
            {"meter": "output_tokens", "dims": [], "rows": [{"when": {}, "price": 9}]},
        ],
    }
    resp = models_client.patch(_FLASH_URL, json={"entry": {**_FLASH, "price": new_price}})

    assert resp.status_code == 200
    body = resp.json()
    assert body["entry"]["source"] == "modified"
    assert body["entry"]["price"] == new_price
    assert body["entry"]["official"]["price"] == official_price
    assert body["model"]["price"]["currency"] == "CNY"
    runtime_entry = catalog.get_entry(EntryKey("google", "gemini-3-flash-preview", "text"))
    assert runtime_entry is not None
    assert runtime_entry.price is not None
    assert runtime_entry.price.currency == "CNY"

    resp = models_client.patch(_FLASH_URL, json={"entry": {**_FLASH, "display_name": "My Flash"}})
    assert resp.json()["entry"]["price"] == new_price

    resp = models_client.patch(_FLASH_URL, json={"entry": {**_FLASH, "price": None}})
    assert resp.status_code == 200
    assert resp.json()["entry"]["price"] is None
    assert "unpriced" in resp.json()["model"]["flags"]


def test_entry_price_table_is_validated(models_client: TestClient) -> None:
    overlapping = {
        "currency": "USD",
        "meters": [
            {
                "meter": "output_tokens",
                "dims": ["service_tier"],
                "rows": [{"when": {}, "price": 1}, {"when": {"service_tier": "flex"}, "price": 2}],
            }
        ],
    }

    resp = models_client.patch(_FLASH_URL, json={"entry": {**_FLASH, "price": overlapping}})

    assert resp.status_code == 422
    assert models_client.get(_FLASH_URL).json()["entry"]["source"] == "official"


def test_restore_rejects_entries_without_official_data(models_client: TestClient) -> None:
    resp = models_client.post(
        "/api/v1/catalog/entries/restore-official", json={"maker": "acme", "name": "nope", "media_type": "text"}
    )

    assert resp.status_code == 404
    assert models_client.post("/api/v1/catalog/entries/restore-official", json=_FLASH).status_code == 204


def _model_list(*model_ids: str) -> dict:
    return {
        "object": "list",
        "data": [{"id": mid, "object": "model", "created": 0, "owned_by": "relay"} for mid in model_ids],
    }


async def _create_relay(db_factory: async_sessionmaker[AsyncSession]) -> str:
    async with db_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="中转站",
            discovery_format="openai",
            base_url="https://relay.example.com/v1",
            api_key="k",
        )
        await session.commit()
        return f"custom-{provider.id}"


async def test_custom_discovery_matches_entries_and_infers_default_endpoints(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    data = catalog.factory_snapshot()
    entries = tuple(
        replace(e, aliases=(*e.aliases, "house-painter")) if e.name == "gpt-image-2" else e for e in data.entries
    )
    install_catalog(monkeypatch, replace(data, entries=entries))
    provider_id = await _create_relay(db_factory)

    with capture_http() as http:
        http.get("https://relay.example.com/v1/models").respond(
            json=_model_list("openai/gpt-5.5", "house-painter", "acme-video-pro", "house-chat")
        )
        resp = models_client.post(f"/api/v1/providers/{provider_id}/models/discover")

    assert resp.status_code == 200
    rows = {m["model_id"]: m for m in resp.json()["models"]}
    summary = {
        mid: (m["recognized"], m["media_type"], m["endpoint"], (m["matched_entry"] or {}).get("name"))
        for mid, m in rows.items()
    }
    assert summary == {
        "openai/gpt-5.5": (True, "text", "openai-chat", "gpt-5.5"),
        "house-painter": (True, "image", "openai-images", "gpt-image-2"),
        "acme-video-pro": (False, "video", "openai-video", None),
        "house-chat": (False, "text", "openai-chat", None),
    }
    assert rows["house-chat"]["endpoint_by_media_type"]["video"] == "openai-video"


async def test_custom_discovery_failure_reports_reason(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession]
) -> None:
    provider_id = await _create_relay(db_factory)

    with capture_http() as http:
        http.get("https://relay.example.com/v1/models").respond(401, json={"error": {"message": "bad key"}})
        resp = models_client.post(f"/api/v1/providers/{provider_id}/models/discover")

    assert resp.status_code == 502
    assert "bad key" in resp.json()["detail"]


async def test_builtin_discovery_matches_listing_exactly(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession]
) -> None:
    async with db_factory() as session:
        await CredentialRepository(session).create(provider="dashscope", name="k", api_key="sk-test")
        await session.commit()

    with capture_http() as http:
        route = http.get("https://dashscope.aliyuncs.com/compatible-mode/v1/models").respond(
            json=_model_list("qwen3-max", "Qwen3-Max", "qwen-vl-max-latest")
        )
        resp = models_client.post("/api/v1/providers/dashscope/models/discover")

    assert route.call_count == 1
    assert route.calls.last.request.headers["authorization"] == "Bearer sk-test"
    rows = {m["model_id"]: m for m in resp.json()["models"]}
    assert {mid: (m["recognized"], m["model_key"], m["media_type"]) for mid, m in rows.items()} == {
        "qwen3-max": (True, "qwen3-max", "text"),
        "Qwen3-Max": (False, None, "text"),
        "qwen-vl-max-latest": (False, None, "text"),
    }


async def test_builtin_discovery_unlisted_model_returns_the_entry_its_name_maps_to(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    data = catalog.factory_snapshot()
    entries = tuple(replace(e, price=None) if e.name == "qwen3-max" else e for e in data.entries)
    install_catalog(monkeypatch, replace(data, entries=entries))
    async with db_factory() as session:
        await CredentialRepository(session).create(provider="dashscope", name="k", api_key="sk-test")
        await session.commit()

    with capture_http() as http:
        http.get("https://dashscope.aliyuncs.com/compatible-mode/v1/models").respond(
            json=_model_list("gpt-5.5", "Qwen3-Max", "acme-x")
        )
        resp = models_client.post("/api/v1/providers/dashscope/models/discover")

    assert resp.status_code == 200
    rows = {m["model_id"]: m for m in resp.json()["models"]}
    assert {
        mid: (m["recognized"], (m["matched_entry"] or {}).get("name"), (m["matched_entry"] or {}).get("priced"))
        for mid, m in rows.items()
    } == {
        "gpt-5.5": (False, "gpt-5.5", True),
        "Qwen3-Max": (False, "qwen3-max", False),
        "acme-x": (False, None, None),
    }
    assert rows["gpt-5.5"]["display_name"] == rows["gpt-5.5"]["matched_entry"]["display_name"]


def test_builtin_discovery_without_list_api_or_credentials(models_client: TestClient) -> None:
    ark = models_client.post("/api/v1/providers/ark/models/discover").json()
    assert (ark["not_applicable"], ark["models"]) == (True, [])
    assert models_client.post("/api/v1/providers/openai/models/discover").status_code == 422
    listed = models_client.get("/api/v1/providers/openai/models").json()
    assert listed["discoverable"] is True
    assert models_client.get("/api/v1/providers/ark/models").json()["discoverable"] is False


async def test_vertex_discovery_errors_hide_host_paths_and_tracebacks(models_client, db_factory, monkeypatch, tmp_path):
    path = str(tmp_path / "private-key.json")
    async with db_factory() as session:
        await CredentialRepository(session).create(provider="gemini-vertex", name="v", credentials_path=path)
        await session.commit()
    url = "/api/v1/providers/gemini-vertex/models/discover"
    missing = models_client.post(url)
    assert missing.status_code == 422
    assert path not in missing.json()["detail"]

    def fail(*args, **kwargs):
        raise RuntimeError(
            f'upstream rejected Authorization: Bearer secret-token\nTraceback (most recent call last):\n  File "{path}", line 1'
        )

    monkeypatch.setattr(builtin_discovery, "discover_model_ids", fail)
    failed = models_client.post(url)
    assert failed.status_code == 502
    detail = failed.json()["detail"]
    assert "upstream rejected" in detail
    assert all(secret not in detail for secret in ("Traceback", "File ", path, "secret-token"))


async def test_vertex_discovery_route_returns_merged_models_and_partial_failure_warning(
    models_client: TestClient,
    db_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with db_factory() as session:
        await CredentialRepository(session).create(
            provider="gemini-vertex",
            name="v",
            credentials_path="/fake/vertex.json",
        )
        await session.commit()

    def fake_discover(provider_id: str, config: dict[str, str], *, timeout: float = 30.0):
        assert provider_id == "gemini-vertex"
        assert timeout > 0
        return builtin_discovery.DiscoveryListResult(
            model_ids=["gemini-2.5-pro", "veo-3.1-generate-preview"],
            region_failures=(
                builtin_discovery.DiscoveryRegionFailure(
                    location="us-central1",
                    error=TimeoutError("deadline exceeded"),
                ),
            ),
        )

    monkeypatch.setattr(builtin_discovery, "discover_model_ids", fake_discover)
    resp = models_client.post("/api/v1/providers/gemini-vertex/models/discover")

    assert resp.status_code == 200
    body = resp.json()
    assert [m["model_id"] for m in body["models"]] == ["gemini-2.5-pro", "veo-3.1-generate-preview"]
    assert len(body["warnings"]) == 1
    assert body["warnings"][0]["location"] == "us-central1"
    assert body["warnings"][0]["error_code"] == "timeout"
    assert "us-central1" in body["warnings"][0]["message"]


async def test_custom_comfyui_discovery_reports_not_applicable_on_unified_route(
    models_client: TestClient,
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with db_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="本地 ComfyUI",
            discovery_format="comfyui",
            base_url="http://127.0.0.1:8188",
            api_key="",
        )
        await session.commit()
        provider_id = f"custom-{provider.id}"

    resp = models_client.post(f"/api/v1/providers/{provider_id}/models/discover")

    assert resp.status_code == 200
    body = resp.json()
    assert body["not_applicable"] is True
    assert body["models"] == []
    assert body["warnings"] == []


async def test_custom_add_by_id_infers_endpoint_and_takes_default(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession]
) -> None:
    provider_id = await _create_relay(db_factory)

    first = models_client.post(f"/api/v1/providers/{provider_id}/models", json={"model_id": "openai/gpt-5.5"})
    second = models_client.post(f"/api/v1/providers/{provider_id}/models", json={"model_id": "house-chat"})
    bound = models_client.post(
        f"/api/v1/providers/{provider_id}/models",
        json={"model_id": "relay-omni", "media_type": "image", "entry_binding": "kuaishou/kling-v3-omni"},
    )

    assert first.status_code == second.status_code == bound.status_code == 201
    assert (first.json()["model"]["endpoint"], first.json()["model"]["is_default"]) == ("openai-chat", True)
    assert (second.json()["model"]["endpoint"], second.json()["model"]["is_default"]) == ("openai-chat", False)
    assert (bound.json()["model"]["endpoint"], bound.json()["model"]["media_type"]) == ("openai-images", "image")
    assert bound.json()["model"]["flags"] == []
    duplicate = models_client.post(f"/api/v1/providers/{provider_id}/models", json={"model_id": "house-chat"})
    assert duplicate.status_code == 422
    omni = models_client.post(
        f"/api/v1/providers/{provider_id}/models", json={"model_id": "kling-v3-omni", "media_type": "image"}
    )
    assert omni.status_code == 201
    assert omni.json()["model"]["media_type"] == "image"
    mismatched = models_client.post(
        f"/api/v1/providers/{provider_id}/models",
        json={"model_id": "relay-chat", "endpoint": "openai-chat", "entry_binding": "kuaishou/kling-v3-omni"},
    )
    assert mismatched.status_code == 422
    assert "kuaishou/kling-v3-omni" in mismatched.json()["detail"]
    assert (
        models_client.post(
            "/api/v1/providers/ark/models", json={"model_id": "x", "endpoint": "openai-chat"}
        ).status_code
        == 422
    )


def test_builtin_user_added_model_prefills_and_switches_its_endpoint(models_client: TestClient) -> None:
    """内置供应商下添加的模型按名字预填调用端点，候选只有这个供应商的端点；换端点后调用通道随之改变。"""
    from lib.backends.backend_assembly.specs import declared_builtin_video_capabilities

    _add_user_model(models_client, "minimax", "MiniMax-H3-Preview", "video")
    url = "/api/v1/providers/minimax/models/MiniMax-H3-Preview"
    detail = models_client.get(url).json()
    assert detail["endpoint"] == "minimax-h3"
    assert [option["key"] for option in detail["endpoint_options"]] == [
        "minimax-hailuo-v1",
        "minimax-hailuo-v1-fast",
        "minimax-s2v-01",
        "minimax-h3",
    ]
    assert declared_builtin_video_capabilities("minimax", "MiniMax-H3-Preview").text_to_video is True

    rejected = models_client.patch(url, json={"endpoint": "ark-seedance-2"})
    assert rejected.status_code == 422
    assert "ark-seedance-2" in rejected.json()["detail"]

    switched = models_client.patch(url, json={"endpoint": "minimax-hailuo-v1-fast"})
    assert switched.status_code == 200
    assert switched.json()["endpoint"] == "minimax-hailuo-v1-fast"
    assert switched.json()["capabilities"]["base"]["text_to_video"] is False
    assert declared_builtin_video_capabilities("minimax", "MiniMax-H3-Preview").text_to_video is False


def test_switching_endpoint_keeps_compatible_duration_override(models_client: TestClient) -> None:
    _add_user_model(models_client, "ark", "my-switch-ep", "video")
    url = "/api/v1/providers/ark/models/my-switch-ep"
    assert models_client.patch(url, json={"endpoint": "ark-seedance-1"}).status_code == 200
    overridden = models_client.patch(url, json={"capability_overrides": {"durations": [5]}})
    assert overridden.json()["capabilities"]["effective"]["durations"] == [5]

    same = models_client.patch(url, json={"endpoint": "ark-seedance-1"})
    assert same.json()["capabilities"]["effective"]["durations"] == [5]

    switched = models_client.patch(url, json={"endpoint": "ark-seedance-2"}).json()
    assert switched["endpoint"] == "ark-seedance-2"
    assert switched["capabilities"]["effective"]["durations"] == [5]

    resubmitted = models_client.patch(
        url, json={"endpoint": "ark-seedance-1", "capability_overrides": {"durations": [5]}}
    ).json()
    assert resubmitted["capabilities"]["effective"]["durations"] == [5]


def test_builtin_add_rejects_an_endpoint_of_another_provider(models_client: TestClient) -> None:
    resp = models_client.post(
        "/api/v1/providers/grok/models",
        json={"model_id": "grok-imagine-video-2", "media_type": "video", "endpoint": "openai-video"},
    )
    assert resp.status_code == 422
    accepted = models_client.post(
        "/api/v1/providers/grok/models",
        json={"model_id": "grok-imagine-video-2", "media_type": "video"},
    )
    assert accepted.status_code == 201
    detail = models_client.get("/api/v1/providers/grok/models/grok-imagine-video-2").json()
    assert (detail["endpoint"], [o["key"] for o in detail["endpoint_options"]]) == (
        "grok-video-classic",
        ["grok-video-classic", "grok-video-mixed"],
    )


def test_official_builtin_models_have_no_endpoint_setting(models_client: TestClient) -> None:
    detail = models_client.get("/api/v1/providers/minimax/models/MiniMax-H3").json()
    assert (detail["endpoint"], detail["endpoint_options"]) == (None, [])
    resp = models_client.patch("/api/v1/providers/minimax/models/MiniMax-H3", json={"endpoint": "minimax-h3"})
    assert resp.status_code == 422


_HOUSE_IMAGE = {"model_id": "house-flux", "display_name": "house-flux", "endpoint": "openai-images", "is_enabled": True}
_NEW_IMAGE = {
    "maker": "acme",
    "name": "house-flux",
    "media_type": "image",
    "display_name": "House Flux",
    "facts": {"text_to_image": True, "resolutions": ["1K", "2K"]},
}


async def _house_model(db_factory: async_sessionmaker[AsyncSession], **extra: object) -> tuple[str, str]:
    db_id = await _custom_provider(db_factory, [{**_HOUSE_IMAGE, **extra}])
    return f"custom-{db_id}", f"/api/v1/providers/custom-{db_id}/models/house-flux"


async def test_manual_entry_is_created_with_the_sheet_save_and_bound(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession]
) -> None:
    provider_id, url = await _house_model(db_factory)
    detail = models_client.get(url).json()
    assert (detail["entry"], detail["entry_binding"]) == (None, None)
    assert detail["model"]["flags"] == ["unpriced"]

    resp = models_client.patch(url, json={"multiplier": 2, "new_entry": _NEW_IMAGE})

    assert resp.status_code == 200
    body = resp.json()
    assert (body["entry_binding"], body["multiplier"]) == ("acme/house-flux", 2.0)
    entry = body["entry"]
    assert (entry["source"], entry["official"], entry["display_name"]) == ("user_created", None, "House Flux")
    assert entry["facts"]["resolutions"] == ["1K", "2K"]
    assert body["model"]["flags"] == ["unpriced"]
    assert [
        h["name"] for h in models_client.get("/api/v1/catalog/entries", params={"q": "house-flux"}).json()["entries"]
    ] == ["house-flux"]
    assert _models(models_client, provider_id)["house-flux"]["display_name"] == "House Flux"


async def test_manual_entry_can_carry_a_price_table(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession]
) -> None:
    _, url = await _house_model(db_factory)
    price = {
        "currency": "USD",
        "meters": [{"meter": "output_images", "dims": [], "rows": [{"when": {}, "price": 0.04}]}],
    }

    resp = models_client.patch(url, json={"new_entry": {**_NEW_IMAGE, "price": price}})

    assert resp.status_code == 200
    body = resp.json()
    assert body["entry"]["price"] == price
    assert body["model"]["flags"] == []
    assert (
        models_client.patch(
            url, json={"new_entry": {**_NEW_IMAGE, "name": "other", "price": {"currency": "XXX"}}}
        ).status_code
        == 422
    )


async def test_manual_entry_is_not_left_behind_when_the_save_is_rejected(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession]
) -> None:
    _, url = await _house_model(db_factory)

    assert models_client.patch(url, json={"multiplier": -1, "new_entry": _NEW_IMAGE}).status_code == 422
    wrong = {**_NEW_IMAGE, "media_type": "video", "facts": {"durations": [5]}}
    resp = models_client.patch(url, json={"new_entry": wrong})
    assert resp.status_code == 422
    assert "acme/house-flux" in resp.json()["detail"]

    assert models_client.get("/api/v1/catalog/entries", params={"q": "house-flux"}).json()["entries"] == []
    assert models_client.get(url).json()["entry_binding"] is None


async def test_manual_entry_rejects_a_name_the_catalog_already_has(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession]
) -> None:
    _, url = await _house_model(db_factory)
    clash = {**_NEW_IMAGE, "maker": "my-relay", "name": "gemini-3.1-flash-image"}
    assert catalog.find_entry(clash["name"], media_type="image") is not None

    resp = models_client.patch(url, json={"new_entry": clash})

    assert resp.status_code == 422
    assert resp.json()["detail"] == "模型目录中已有这个模型，请直接选择。"
    assert (
        models_client.patch(url, json={"new_entry": {**_NEW_IMAGE, "facts": {"text_to_image": "x"}}}).status_code == 422
    )


async def test_link_to_another_entry_then_unlink(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession]
) -> None:
    _, url = await _house_model(db_factory)
    target = catalog.find_entry("gemini-3.1-flash-image", media_type="image")
    assert target is not None

    resp = models_client.patch(url, json={"entry_binding": target.key.ref})

    assert resp.status_code == 200
    body = resp.json()
    assert body["entry_binding"] == target.key.ref
    assert (body["entry"]["name"], body["entry"]["source"]) == (target.name, "official")
    assert (body["model"]["display_name"], body["model"]["flags"]) == (target.display_name, [])
    assert body["model"]["price"] is not None

    body = models_client.patch(url, json={"entry_binding": None}).json()
    assert (body["entry_binding"], body["entry"]) == (None, None)


async def test_link_is_validated_against_the_catalog_and_the_media_type(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession]
) -> None:
    _, url = await _house_model(db_factory)
    text_entry = catalog.find_entry("gemini-3-flash-preview", media_type="text")
    assert text_entry is not None

    assert models_client.patch(url, json={"entry_binding": "acme/nope"}).status_code == 422
    assert models_client.patch(url, json={"entry_binding": text_entry.key.ref}).status_code == 422
    malformed = models_client.patch(url, json={"entry_binding": "no-slash"})
    assert malformed.status_code == 422
    assert "no-slash" in malformed.json()["detail"]
    assert models_client.get(url).json()["entry_binding"] is None

    image_entry = catalog.find_entry("gemini-3.1-flash-image", media_type="image")
    assert image_entry is not None
    assert models_client.patch(url, json={"entry_binding": image_entry.key.ref}).status_code == 200
    switched = models_client.patch(url, json={"endpoint": "openai-chat"})
    assert switched.status_code == 422
    assert image_entry.key.ref in switched.json()["detail"]
    assert models_client.get(url).json()["entry_binding"] == image_entry.key.ref
    relinked = models_client.patch(url, json={"endpoint": "openai-chat", "entry_binding": text_entry.key.ref})
    assert (relinked.status_code, relinked.json()["entry_binding"]) == (200, text_entry.key.ref)


def test_builtin_user_added_model_can_link_or_fill_in_but_official_cannot(models_client: TestClient) -> None:
    _add_user_model(models_client, "ark", "my-private-ep", "text")
    url = "/api/v1/providers/ark/models/my-private-ep"
    assert models_client.get(url).json()["entry_binding"] is None

    linked = models_client.patch(url, json={"entry_binding": "google/gemini-3-flash-preview"})
    assert linked.status_code == 200
    assert (linked.json()["entry_binding"], linked.json()["entry"]["name"]) == (
        "google/gemini-3-flash-preview",
        "gemini-3-flash-preview",
    )
    runtime = catalog.get_model("ark", "my-private-ep", media_type="text")
    assert runtime is not None
    assert "vision" in runtime.capabilities

    manual = {"maker": "acme", "name": "private-chat", "media_type": "text", "display_name": "Private Chat"}
    body = models_client.patch(url, json={"new_entry": manual}).json()
    assert (body["entry_binding"], body["entry"]["source"]) == ("acme/private-chat", "user_created")

    official = "/api/v1/providers/gemini-aistudio/models/gemini-3-flash-preview"
    assert models_client.patch(official, json={"entry_binding": "acme/private-chat"}).status_code == 422
    assert models_client.patch(official, json={"new_entry": manual}).status_code == 422


async def test_user_created_entry_switches_to_official_data_once_it_appears(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, url = await _house_model(db_factory)
    models_client.patch(url, json={"new_entry": _NEW_IMAGE})
    key = {"maker": "acme", "name": "house-flux", "media_type": "image"}
    resp = models_client.post("/api/v1/catalog/entries/restore-official", json=key)
    assert resp.status_code == 422
    assert models_client.get(url).json()["entry"]["source"] == "user_created"

    snapshot = catalog.factory_snapshot()
    official = replace(
        next(e for e in snapshot.entries if e.media_type == "image"),
        maker="acme",
        name="house-flux",
        display_name="Official Flux",
        aliases=(),
    )
    install_catalog(monkeypatch, replace(snapshot, entries=(*snapshot.entries, official)))

    entry = models_client.get(url).json()["entry"]
    assert (entry["source"], entry["display_name"], entry["official"]["display_name"]) == (
        "user_created",
        "House Flux",
        "Official Flux",
    )
    assert "modified" not in models_client.get(url).json()["model"]["flags"]

    assert models_client.post("/api/v1/catalog/entries/restore-official", json=key).status_code == 204

    entry = models_client.get(url).json()["entry"]
    assert (entry["source"], entry["display_name"], entry["official"]) == ("official", "Official Flux", None)
    assert [
        h["display_name"]
        for h in models_client.get("/api/v1/catalog/entries", params={"q": "house-flux"}).json()["entries"]
    ] == ["Official Flux"]


def test_create_entry_endpoint_and_new_entry_hints(models_client: TestClient) -> None:
    hints = models_client.get("/api/v1/catalog/new-entry-hints", params={"name": "kling-v2-pro", "media_type": "video"})
    assert hints.json() == {"existing": None, "durations": [5, 10]}
    hints = models_client.get(
        "/api/v1/catalog/new-entry-hints", params={"name": "Google/Gemini-3-Flash-Preview", "media_type": "text"}
    ).json()
    assert (hints["existing"]["name"], hints["durations"]) == ("gemini-3-flash-preview", None)

    created = models_client.post("/api/v1/catalog/entries", json=_NEW_IMAGE)

    assert created.status_code == 201
    assert (created.json()["name"], created.json()["display_name"]) == ("house-flux", "House Flux")
    assert models_client.post("/api/v1/catalog/entries", json=_NEW_IMAGE).status_code == 422
    entry = catalog.find_entry("house-flux", media_type="image")
    assert entry is not None
    assert catalog.entry_source(entry.key) == "user_created"


_DOT_SEGMENT_IDS = [".", "..", "a/../b", "a/./b"]
_PLAIN_IDS = ["a.b", "gpt-4.1", "x/y"]


@pytest.mark.parametrize("model_id", _DOT_SEGMENT_IDS)
async def test_model_id_with_dot_segment_is_rejected_on_every_entry(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession], model_id: str
) -> None:
    custom = await _create_relay(db_factory)
    for provider_id in ("ark", custom):
        added = models_client.post(f"/api/v1/providers/{provider_id}/models", json={"model_id": model_id})
        assert added.status_code == 422
        assert model_id in added.json()["detail"]
    _add_user_model(models_client, "ark", "keep-me", "text")
    renamed = models_client.patch("/api/v1/providers/ark/models/keep-me", json={"model_id": model_id})
    assert renamed.status_code == 422
    assert "keep-me" in _models(models_client, "ark")

    models_client.post(f"/api/v1/providers/{custom}/models", json={"model_id": "house-chat"})
    renamed = models_client.patch(f"/api/v1/providers/{custom}/models/house-chat", json={"model_id": model_id})
    assert renamed.status_code == 422
    assert "house-chat" in _models(models_client, custom)


@pytest.mark.parametrize("model_id", _PLAIN_IDS)
async def test_model_id_without_dot_segment_is_accepted(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession], model_id: str
) -> None:
    custom = await _create_relay(db_factory)
    for provider_id in ("ark", custom):
        resp = models_client.post(
            f"/api/v1/providers/{provider_id}/models", json={"model_id": model_id, "media_type": "text"}
        )
        assert resp.status_code == 201


async def test_discovery_drops_model_ids_with_dot_segment(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession]
) -> None:
    ids = ("a/../b", "a/./b", "..", "gpt-4.1", "x/y")
    provider_id = await _create_relay(db_factory)
    with capture_http() as http:
        http.get("https://relay.example.com/v1/models").respond(json=_model_list(*ids))
        custom = models_client.post(f"/api/v1/providers/{provider_id}/models/discover")
    async with db_factory() as session:
        await CredentialRepository(session).create(provider="dashscope", name="k", api_key="sk-test")
        await session.commit()
    with capture_http() as http:
        http.get("https://dashscope.aliyuncs.com/compatible-mode/v1/models").respond(json=_model_list(*ids))
        builtin = models_client.post("/api/v1/providers/dashscope/models/discover")

    for resp in (custom, builtin):
        assert resp.status_code == 200
        assert sorted(m["model_id"] for m in resp.json()["models"]) == ["gpt-4.1", "x/y"]


def test_model_reference_setting_keys_have_i18n_labels() -> None:
    """删除确认列出的全局引用按 `global_bucket_label_<key>` 动态取词，每个键都须有三语文案：缺文案会把
    原始 key 渲染给用户，而 zh/en/vi 三语一致性检查只比对彼此、看不见后端新增的键。"""
    i18n_dir = Path(__file__).resolve().parents[4] / "frontend" / "src" / "i18n"
    for locale in ("zh", "en", "vi"):
        content = (i18n_dir / locale / "dashboard.ts").read_text(encoding="utf-8")
        for key in GLOBAL_MODEL_SETTING_KEYS:
            assert f"'global_bucket_label_{key}'" in content, f"{locale} 缺 global_bucket_label_{key} 文案"


@pytest.mark.parametrize("custom", [False, True])
@pytest.mark.parametrize("entry_limit", [0, 3])
async def test_image_reference_override_controls_api_candidates_and_execution(
    models_client, db_factory, monkeypatch, custom, entry_limit
):
    from lib.backends.generation_type_buckets import builtin_model_buckets, custom_model_buckets
    from lib.backends.image_backends.base import ImageCapabilityError
    from lib.backends.image_backends.grok import GrokImageBackend
    from lib.backends.image_capabilities import backend_reference_image_limit, gate_image_request
    from lib.config.resolver import ConfigResolver
    from lib.video_runtime.image_assembly import assemble_image
    from lib.video_runtime.image_resolution import ImageRuntime
    from tests.catalog_support import with_entry_facts

    install_catalog(
        monkeypatch,
        with_entry_facts(catalog.factory_snapshot(), "grok", "grok-imagine-image", max_reference_images=entry_limit),
    )
    if custom:
        pid = await _custom_provider(
            db_factory,
            [
                {
                    "model_id": "grok-imagine-image",
                    "display_name": "Image",
                    "endpoint": "openai-images",
                    "is_enabled": True,
                }
            ],
        )
        provider = f"custom-{pid}"
    else:
        provider = "grok"
        _add_user_model(models_client, provider, "relay-image", "image")
        linked = models_client.patch(
            f"/api/v1/providers/{provider}/models/relay-image",
            json={"entry_binding": catalog.find_entry("grok-imagine-image", media_type="image").key.ref},
        )
        assert linked.status_code == 200, linked.text
    model_id = "grok-imagine-image" if custom else "relay-image"
    url = f"/api/v1/providers/{provider}/models/{model_id}"

    async def runtime(expected):
        if custom:
            target = await ImageRuntime(ConfigResolver(db_factory)).resolve(
                None, {"image_provider": provider, "image_model": model_id}, bucket="i2i" if expected else "t2i"
            )
            backend = await assemble_image(target.spec)
        else:
            backend = GrokImageBackend(api_key="fake", model=model_id)
        limit = await backend_reference_image_limit(backend, provider_id=provider)
        assert limit.to_json() == expected
        if expected:
            await gate_image_request(backend, provider_id=provider, reference_count=expected)
            with pytest.raises(ImageCapabilityError) as error:
                await gate_image_request(backend, provider_id=provider, reference_count=expected + 1)
            assert error.value.code == "image_reference_images_exceeded"
        else:
            with pytest.raises(ImageCapabilityError) as error:
                await gate_image_request(backend, provider_id=provider, reference_count=1)
            assert error.value.code == "image_capability_missing_i2i"

    for override, expected in [(8, 8), (0, 0), (None, entry_limit)]:
        overrides = {"image_to_image": True}
        if override is not None:
            overrides["max_reference_images"] = override
        response = models_client.patch(url, json={"capability_overrides": overrides})
        assert response.status_code == 200, response.text
        detail = models_client.get(url).json()
        caps = detail["capabilities"]
        assert "max_reference_images" in caps["editable"]
        assert caps["base"]["max_reference_images"] == entry_limit
        assert caps["overrides"] == overrides
        assert caps["effective"]["max_reference_images"] == expected
        assert caps["effective"]["image_to_image"] is bool(expected)
        buckets = (
            custom_model_buckets(endpoint="openai-images", model_id=model_id, capability_overrides=overrides)
            if custom
            else builtin_model_buckets(provider, model_id, catalog.get_model(provider, model_id, media_type="image"))
        )
        assert ("i2i" in buckets) is bool(expected)
        await runtime(expected)


@pytest.mark.parametrize("value", [-1, True, 1.5, None])
@pytest.mark.parametrize("custom", [False, True])
async def test_image_reference_override_rejects_invalid_values(models_client, db_factory, value, custom):
    if custom:
        _, url = await _house_model(db_factory)
    else:
        _add_user_model(models_client, "grok", "relay-image", "image")
        url = "/api/v1/providers/grok/models/relay-image"
    response = models_client.patch(url, json={"capability_overrides": {"max_reference_images": value}})
    assert response.status_code == 422, response.text


def test_editing_an_image_entry_keeps_its_qualities(models_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """条目编辑界面不编辑画质取值：按界面回传的模型事实（不含画质取值）保存后，副本保留它，画质选项不消失。"""
    from lib.backends.image_capabilities import builtin_image_quality_options
    from tests.catalog_support import with_entry_facts

    qualities = ("low", "medium", "high")
    install_catalog(
        monkeypatch, with_entry_facts(catalog.factory_snapshot(), "openai", "gpt-image-2", qualities=qualities)
    )
    url = "/api/v1/providers/openai/models/gpt-image-2"
    entry = models_client.get(url).json()["entry"]
    assert "qualities" not in entry["facts"]

    resp = models_client.patch(
        url,
        json={
            "entry": {
                "maker": "openai",
                "name": "gpt-image-2",
                "media_type": "image",
                "facts": {**entry["facts"], "resolutions": ["1K", "2K"]},
            }
        },
    )

    assert resp.status_code == 200
    assert resp.json()["entry"]["source"] == "modified"
    saved = catalog.get_entry(EntryKey("openai", "gpt-image-2", "image"))
    assert saved is not None
    assert (saved.facts.resolutions, saved.facts.qualities) == (("1K", "2K"), qualities)
    assert builtin_image_quality_options("openai", "gpt-image-2") == qualities


@pytest.mark.parametrize("custom", [False, True], ids=["builtin", "custom"])
@pytest.mark.parametrize(
    ("provider", "endpoint", "invalid"),
    [
        ("dashscope", "dashscope-video", {"audio_track": "controllable", "has_audio_track": True}),
        ("dashscope", "dashscope-video", {"has_audio_track": False, "audio_track": "always_on"}),
        ("kling", "kling-video-audio", {"reference_route_has_audio_track": True}),
        ("minimax", "minimax-s2v-01", {"last_frame": True}),
        ("vidu", "vidu-video-q3-turbo", {"max_prompt_chars": 5001}),
        ("kling", "kling-video-audio", {"reference_audio_mode": "direct"}),
    ],
)
async def test_video_model_writes_enforce_endpoint_boundaries(
    models_client, db_factory, custom, provider, endpoint, invalid
):
    model = "relay-alias"
    if custom:
        pid = await _custom_provider(db_factory, [{"model_id": model, "display_name": model, "endpoint": endpoint}])
        provider = f"custom-{pid}"
    else:
        added = models_client.post(
            f"/api/v1/providers/{provider}/models",
            json={"model_id": model, "media_type": "video", "endpoint": endpoint},
        )
        assert added.status_code == 201, added.text
    url = f"/api/v1/providers/{provider}/models/{model}"
    rejected = models_client.patch(url, json={"capability_overrides": invalid})
    assert rejected.status_code == 422, rejected.text
    accepted = models_client.patch(
        url, json={"capability_overrides": {"audio_track": "always_off", "has_audio_track": False}}
    )
    assert accepted.status_code == 200, accepted.text
    assert models_client.get(url).json()["capabilities"]["overrides"] == {"has_audio_track": False}


@pytest.mark.parametrize("custom", [False, True], ids=["builtin", "custom"])
async def test_endpoint_change_preserves_only_compatible_video_overrides(models_client, db_factory, custom):
    model = "relay-vidu"
    if custom:
        pid = await _custom_provider(
            db_factory, [{"model_id": model, "display_name": model, "endpoint": "vidu-video-q4"}]
        )
        provider = f"custom-{pid}"
    else:
        provider = "vidu"
        added = models_client.post(
            "/api/v1/providers/vidu/models",
            json={"model_id": model, "media_type": "video", "endpoint": "vidu-video-q4"},
        )
        assert added.status_code == 201
    url = f"/api/v1/providers/{provider}/models/{model}"
    overrides = {"max_reference_audio_count": 2, "reference_audio_mode": "direct", "max_prompt_chars": 1200}
    assert models_client.patch(url, json={"capability_overrides": overrides}).status_code == 200
    rebound = models_client.patch(url, json={"endpoint": "vidu-video-q3-turbo"})
    assert rebound.status_code == 200, rebound.text
    assert models_client.get(url).json()["capabilities"]["overrides"] == {"max_prompt_chars": 1200}


async def test_endpoint_change_with_explicit_incoherent_audio_pair_rejected(models_client):
    model = "relay-incoherent-rebound"
    added = models_client.post(
        "/api/v1/providers/vidu/models",
        json={"model_id": model, "media_type": "video", "endpoint": "vidu-video-q4"},
    )
    assert added.status_code == 201
    url = f"/api/v1/providers/vidu/models/{model}"
    assert (
        models_client.patch(
            url, json={"capability_overrides": {"reference_audio_mode": "direct", "max_reference_audio_count": 2}}
        ).status_code
        == 200
    )
    rejected = models_client.patch(
        url,
        json={
            "endpoint": "vidu-video-q3-drama",
            "capability_overrides": {"reference_audio_mode": "direct", "max_reference_audio_count": 0},
        },
    )
    assert rejected.status_code == 422
    assert "max_reference_audio_count" in rejected.json()["detail"]


async def test_patch_endpoint_change_drops_carried_legacy_controllable_audio(models_client, db_factory):
    from lib.db.repositories.custom_provider_repo import CustomProviderRepository

    model = "relay-legacy-controllable"
    pid = await _custom_provider(db_factory, [{"model_id": model, "display_name": model, "endpoint": "newapi-video"}])
    async with db_factory() as session:
        repo = CustomProviderRepository(session)
        row = (await repo.list_models(pid))[0]
        row.capability_overrides = {"audio_track": "controllable", "durations": [5]}
        await session.commit()
    url = f"/api/v1/providers/custom-{pid}/models/{model}"
    patched = models_client.patch(url, json={"endpoint": "dashscope-video"})
    assert patched.status_code == 200, patched.text
    assert models_client.get(url).json()["capabilities"]["overrides"] == {"durations": [5]}


async def test_builtin_legacy_audio_survives_detail_edit_and_runtime_reload(models_client, db_factory):
    from lib.backends.backend_assembly.specs import builtin_video_snapshot
    from lib.capabilities.kernel import RequestConditions
    from lib.db.repositories.builtin_provider_model_repo import BuiltinProviderModelRepository
    from server.routers.provider_models import reload_user_added_models

    model = "relay-wan"
    _add_user_model(models_client, "dashscope", model, "video")
    async with db_factory() as session:
        row = await BuiltinProviderModelRepository(session).get("dashscope", model)
        assert row
        row.capability_overrides = {"audio_track": "always_off"}
        await session.commit()
        await reload_user_added_models(session)
    url = f"/api/v1/providers/dashscope/models/{model}"
    opened = models_client.get(url).json()["capabilities"]["overrides"]
    assert opened == {"has_audio_track": False}
    saved = models_client.patch(url, json={"capability_overrides": {**opened, "max_prompt_chars": 250}})
    assert saved.status_code == 200, saved.text
    reopened = models_client.get(url).json()["capabilities"]["overrides"]
    assert reopened == {"has_audio_track": False, "max_prompt_chars": 250}
    async with db_factory() as session:
        row = await BuiltinProviderModelRepository(session).get("dashscope", model)
        assert row
        assert row.capability_overrides == reopened
    snapshot = builtin_video_snapshot("dashscope", model)
    for route in ("i2v", "r2v"):
        assert not snapshot.for_request(RequestConditions(route)).audio(route, requested=True).output


@pytest.mark.parametrize("custom", [False, True], ids=["builtin", "custom"])
async def test_single_save_validates_overrides_with_newly_bound_model_facts(models_client, db_factory, custom):
    model = "relay-voice"
    if custom:
        pid = await _custom_provider(
            db_factory, [{"model_id": model, "display_name": model, "endpoint": "ark-seedance-2"}]
        )
        provider = f"custom-{pid}"
    else:
        provider = "ark"
        _add_user_model(models_client, provider, model, "video")
    url = f"/api/v1/providers/{provider}/models/{model}"
    entry = {
        "maker": "acme",
        "name": "voice",
        "media_type": "video",
        "facts": {"durations": [5], "reference_audio": True, "max_reference_audio_count": 2},
    }
    saved = models_client.patch(
        url,
        json={
            "new_entry": entry,
            "endpoint": "ark-seedance-2",
            "capability_overrides": {"reference_audio_mode": "direct"},
        },
    )
    assert saved.status_code == 200, saved.text
    effective = models_client.get(url).json()["capabilities"]["effective"]
    assert (effective["reference_audio_mode"], effective["max_reference_audio_count"]) == ("direct", 2)


async def test_silent_dashscope_model_from_settings_to_billed_request(models_client, db_factory, tmp_path):
    from dataclasses import replace

    import httpx2

    from lib.backends.video_backends.dashscope import DashScopeVideoBackend
    from lib.backends.video_backends.registry import backend_metered_usage
    from lib.billing.ledger import Ledger
    from lib.config.resolver import ConfigResolver
    from lib.db.models.api_call import ApiCall
    from lib.generation.video_request_facts import VideoRequestCostFacts, VideoRequestFacts, audio_switch_conflict
    from lib.video_runtime.resolution import read_video_request_facts
    from server.services.admission.cost_estimation import quote_video_request
    from tests.factories import image_bytes
    from tests.http_capture import only_request, request_json

    model = "relay-wan"
    base = "/api/v1/providers/dashscope/models"
    response = models_client.post(
        base,
        json={
            "model_id": model,
            "media_type": "video",
            "endpoint": "dashscope-video",
            "entry_binding": "google/veo-3.1-fast-generate-001",
        },
    )
    assert response.status_code == 201, response.text
    url = f"{base}/{model}"
    assert models_client.patch(url, json={"capability_overrides": {"audio_track": "controllable"}}).status_code == 422
    saved = models_client.patch(url, json={"capability_overrides": {"has_audio_track": False}})
    assert saved.status_code == 200, saved.text
    assert models_client.get(url).json()["capabilities"]["effective"]["has_audio_track"] is False
    project = {"video_provider_i2v": f"dashscope/{model}", "video_generate_audio": False}
    facts = await read_video_request_facts(
        project, route="storyboard", generation_type="i2v", resolver=ConfigResolver(db_factory)
    )
    assert isinstance(facts, VideoRequestFacts)
    assert audio_switch_conflict(facts) is None
    cost = VideoRequestCostFacts(facts, 8, "16:9", has_first_frame=True)
    quote = await quote_video_request(cost, db_factory)
    assert quote is not None
    assert quote.amount == pytest.approx(0.64)
    first = tmp_path / "first.png"
    first.write_bytes(image_bytes())
    request = replace(cost.provider_request(), start_image=first, output_path=tmp_path / "clip.mp4")
    backend = DashScopeVideoBackend(api_key="test", model=model)
    ledger = Ledger(session_factory=db_factory)
    async with ledger.record(project_name="demo", model=model, provider="dashscope", call_type="video") as call:
        with capture_http(assert_all_called=True) as http:
            submit = http.post(url__regex=r".*/video-synthesis$").mock(
                return_value=httpx2.Response(200, json={"output": {"task_id": "job"}})
            )
            http.get(url__regex=r".*/tasks/job$").mock(
                return_value=httpx2.Response(
                    200, json={"output": {"task_status": "SUCCEEDED", "video_url": "https://cdn.test/video.mp4"}}
                )
            )
            http.get("https://cdn.test/video.mp4").mock(return_value=httpx2.Response(200, content=b"local-video"))
            result = await backend.generate(request)
            assert "audio" not in request_json(only_request(submit))["parameters"]
        call.success(result, usage=backend_metered_usage(backend, request, result))
    async with db_factory() as session:
        row = await session.get(ApiCall, call.call_id)
        assert row is not None
        assert row.generate_audio is False
        assert row.cost_amount == pytest.approx(quote.amount)


def test_builtin_resolutions_narrow_price_summary_and_unpriced_flag_without_altering_entry(
    models_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from arcreel_catalog_core import (
        BuiltinProviderListing,
        BuiltinProviderModel,
        CatalogData,
        CatalogEntry,
        Meter,
        PriceRow,
        PriceTable,
        VideoFacts,
    )

    seedance_25 = CatalogEntry(
        maker="bytedance",
        name="doubao-seedance-2.5",
        media_type="video",
        display_name="Seedance 2.5",
        facts=VideoFacts(durations=(5, 10), resolutions=("480p", "720p", "1080p", "4k")),
        price=PriceTable(
            currency="CNY",
            meters=(
                Meter(
                    meter="video_tokens",
                    dims=("resolution", "input_video"),
                    rows=(
                        PriceRow(when={"resolution": "480p", "input_video": False}, price=70.0),
                        PriceRow(when={"resolution": "480p", "input_video": True}, price=42.0),
                        PriceRow(when={"resolution": "720p", "input_video": False}, price=70.0),
                        PriceRow(when={"resolution": "720p", "input_video": True}, price=42.0),
                        PriceRow(when={"resolution": "1080p", "input_video": False}, price=77.0),
                        PriceRow(when={"resolution": "1080p", "input_video": True}, price=46.0),
                        PriceRow(when={"resolution": "4k", "input_video": False}, price=31.0),
                        PriceRow(when={"resolution": "4k", "input_video": True}, price=19.0),
                    ),
                    defaults={"resolution": "720p", "input_video": False},
                ),
            ),
        ),
    )
    only_4k = CatalogEntry(
        maker="bytedance",
        name="doubao-seedance-4k-only",
        media_type="video",
        display_name="Seedance 4K Only",
        facts=VideoFacts(durations=(5,), resolutions=("480p", "4k")),
        price=PriceTable(
            currency="CNY",
            meters=(
                Meter(
                    meter="video_tokens",
                    dims=("resolution",),
                    rows=(PriceRow(when={"resolution": "4k"}, price=31.0),),
                    defaults={"resolution": "4k"},
                ),
            ),
        ),
    )
    only_4k_with_aux = CatalogEntry(
        maker="bytedance",
        name="doubao-seedance-4k-aux",
        media_type="video",
        display_name="Seedance 4K Aux",
        facts=VideoFacts(durations=(5,), resolutions=("480p", "4k")),
        price=PriceTable(
            currency="CNY",
            meters=(
                Meter(
                    meter="video_tokens",
                    dims=("resolution",),
                    rows=(PriceRow(when={"resolution": "4k"}, price=31.0),),
                    defaults={"resolution": "4k"},
                ),
                Meter(
                    meter="output_tokens",
                    dims=(),
                    rows=(PriceRow(when={}, price=1.0),),
                ),
            ),
        ),
    )
    install_catalog(
        monkeypatch,
        CatalogData(
            dataset_version="2026-11-28T14:00:00Z",
            entries=(seedance_25, only_4k, only_4k_with_aux),
            builtin_providers={
                "ark": BuiltinProviderListing(
                    models=(
                        BuiltinProviderModel(
                            api_model_name="doubao-seedance-2-5-260628",
                            entry="bytedance/doubao-seedance-2.5",
                            endpoint="ark-seedance-2-5",
                        ),
                        BuiltinProviderModel(
                            api_model_name="doubao-seedance-4k-only",
                            entry="bytedance/doubao-seedance-4k-only",
                            endpoint="ark-seedance-2-5",
                            resolutions=("480p",),
                        ),
                        BuiltinProviderModel(
                            api_model_name="doubao-seedance-4k-free",
                            entry="bytedance/doubao-seedance-4k-only",
                            endpoint="ark-seedance-2-5",
                            resolutions=("480p",),
                            multiplier=0.0,
                        ),
                        BuiltinProviderModel(
                            api_model_name="doubao-seedance-4k-aux",
                            entry="bytedance/doubao-seedance-4k-aux",
                            endpoint="ark-seedance-2-5",
                            resolutions=("480p",),
                        ),
                    ),
                    defaults={"video": "doubao-seedance-2-5-260628"},
                ),
                "ark-agent-plan": BuiltinProviderListing(
                    models=(
                        BuiltinProviderModel(
                            api_model_name="doubao-seedance-2.5",
                            entry="bytedance/doubao-seedance-2.5",
                            endpoint="ark-seedance-2-5",
                            resolutions=("480p", "720p", "1080p"),
                        ),
                        BuiltinProviderModel(
                            api_model_name="doubao-seedance-4k-only",
                            entry="bytedance/doubao-seedance-4k-only",
                            endpoint="ark-seedance-2-5",
                            resolutions=("480p",),
                        ),
                        BuiltinProviderModel(
                            api_model_name="doubao-seedance-4k-aux",
                            entry="bytedance/doubao-seedance-4k-aux",
                            endpoint="ark-seedance-2-5",
                            resolutions=("480p",),
                        ),
                    ),
                    defaults={"video": "doubao-seedance-2.5"},
                ),
            },
        ),
    )

    ark_models = _models(models_client, "ark")
    assert ark_models["doubao-seedance-2-5-260628"]["flags"] == []
    assert ark_models["doubao-seedance-2-5-260628"]["price"] == {
        "currency": "CNY",
        "items": [{"meter": "video_tokens", "min_price": 19.0, "max_price": 77.0, "per": 1_000_000}],
    }

    unpriced = ark_models["doubao-seedance-4k-only"]
    assert unpriced["price"] is None
    assert "unpriced" in unpriced["flags"]
    unpriced_detail = models_client.get("/api/v1/providers/ark/models/doubao-seedance-4k-only").json()
    assert unpriced_detail["model"]["price"] is None
    assert "unpriced" in unpriced_detail["model"]["flags"]
    assert len(unpriced_detail["entry"]["price"]["meters"][0]["rows"]) == 1

    free = ark_models["doubao-seedance-4k-free"]
    assert free["price"] is None
    assert "unpriced" not in free["flags"]
    free_detail = models_client.get("/api/v1/providers/ark/models/doubao-seedance-4k-free").json()
    assert free_detail["model"]["price"] is None
    assert "unpriced" not in free_detail["model"]["flags"]

    plan_models = _models(models_client, "ark-agent-plan")
    narrowed = plan_models["doubao-seedance-2.5"]
    assert narrowed["flags"] == []
    assert narrowed["price"] == {
        "currency": "CNY",
        "items": [{"meter": "video_tokens", "min_price": 42.0, "max_price": 77.0, "per": 1_000_000}],
    }

    detail_resp = models_client.get("/api/v1/providers/ark-agent-plan/models/doubao-seedance-2.5")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["model"]["flags"] == []
    assert detail["model"]["price"] == narrowed["price"]
    entry_rows = detail["entry"]["price"]["meters"][0]["rows"]
    assert len(entry_rows) == 8
    assert {row["price"] for row in entry_rows if row["when"]["resolution"] == "4k"} == {31.0, 19.0}

    plan_unpriced = plan_models["doubao-seedance-4k-only"]
    assert plan_unpriced["price"] is None
    assert "unpriced" not in plan_unpriced["flags"]

    aux_unpriced = ark_models["doubao-seedance-4k-aux"]
    assert aux_unpriced["price"] is None
    assert "unpriced" in aux_unpriced["flags"]
    aux_detail = models_client.get("/api/v1/providers/ark/models/doubao-seedance-4k-aux").json()
    assert aux_detail["model"]["price"] is None
    assert "unpriced" in aux_detail["model"]["flags"]
    assert plan_models["doubao-seedance-4k-aux"]["price"] is None
    assert "unpriced" not in plan_models["doubao-seedance-4k-aux"]["flags"]
