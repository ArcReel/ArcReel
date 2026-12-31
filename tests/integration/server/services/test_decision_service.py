from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from arcreel_catalog_core import CatalogEntry, DecisionFacts
from lib.backends.decision_backends import BinaryQuestion, DecisionRequest
from lib.catalog import query as catalog
from lib.config.service import ConfigService
from lib.db import get_async_session
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from server.routers.providers import provider_models
from server.routers.system import system_config
from server.services.decision_service import DecisionService
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.catalog_support import catalog_of, install_catalog, set_catalog_today
from tests.http_capture import capture_http


async def test_decision_service_auto_and_pin(db_factory: async_sessionmaker[AsyncSession]):
    async with db_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            "Relay",
            "openai",
            "https://relay.test/v1",
            "secret-key",
            [
                {"model_id": name, "display_name": name, "endpoint": "systemone", "capability_overrides": facts}
                for name, facts in [
                    ("text", {"image_input": False, "video_input": True, "audio_input": True}),
                    ("image", {}),
                    ("video", {"video_input": True}),
                    ("all", {"video_input": True, "audio_input": True}),
                ]
            ],
        )
        broken = await CustomProviderRepository(session).create_provider(
            "Broken",
            "openai",
            "https://[",
            "test-key",
            [
                {
                    "model_id": "bad",
                    "display_name": "Bad",
                    "endpoint": "systemone",
                    "path_overrides": {"generate": "/judge"},
                }
            ],
        )
        broken_pair = f"{broken.provider_id}/bad"
        pid = provider.provider_id
        await session.commit()
    service = DecisionService(db_factory)
    app = FastAPI()
    app.state.decision_service = service

    async def sessions():
        async with db_factory() as session:
            yield session

    app.dependency_overrides[get_async_session] = sessions
    override_auth(app)
    app.include_router(provider_models.router, dependencies=AUTH_DEPENDENCIES)
    app.include_router(system_config.router, dependencies=AUTH_DEPENDENCIES)
    with TestClient(app) as client:
        first = await service.current_target()
        assert first
        assert first.model_id == "all"
        assert await service.current_target() is first
        config = client.get("/system/config")
        assert "secret-key" not in config.text
        assert "relay.test" not in config.text
        assert config.json()["options"]["decision"]["automatic"]["model_id"] == "all"

        def choose(value: str):
            response = client.patch("/system/config", json={"default_decision_backend": value})
            assert response.status_code == 200, response.text
            assert response.json()["settings"]["default_decision_backend"] == value
            return response.json()["options"]["decision"]

        def disable(model: str):
            response = client.put(f"/providers/{pid}/models/enabled", json={"model_id": model, "enabled": False})
            assert response.status_code == 200, response.text

        unavailable = choose(broken_pair)
        assert unavailable["status"] == "unavailable"
        assert unavailable["target"] is None
        assert await service.current_target() is None
        assert (await service.current_selection()).status == "unavailable"
        choose("")
        disable("all")
        second = await service.current_target()
        assert second
        assert second.model_id == "video"
        assert choose(f"{pid}/all")["status"] == "unavailable"
        assert await service.current_target() is None
        assert choose("off")["status"] == "off"
        assert await service.current_target() is None
        assert choose("")["target"]["model_id"] == "video"
        disable("video")
        image = await service.current_target()
        assert image
        assert image.model_id == "image"
        disable("image")
        assert await service.current_target() is None
        assert choose(f"{pid}/text")["target"]["model_id"] == "text"


async def test_decision_service_missing_credentials_never_falls_back(db_factory: async_sessionmaker[AsyncSession]):
    with catalog.bind_catalog_runtime():
        catalog.install_user_added_models(
            [catalog.UserAddedModel("openai", "judge", "decision", endpoint="openai-decisions")]
        )
        async with db_factory() as session:
            await CustomProviderRepository(session).create_provider(
                "Relay",
                "openai",
                "https://relay.test/v1",
                "test-key",
                [{"model_id": "other", "display_name": "other", "endpoint": "systemone"}],
            )
            await ConfigService(session).set_setting("default_decision_backend", "openai/judge")
            await session.commit()
        service = DecisionService(db_factory)
        selection = await service.current_selection()
        assert selection.status == "unavailable"
        assert selection.target is None
        assert selection.automatic
        assert selection.automatic.model_id == "other"
        request = DecisionRequest((), "2 + 2", {"ok": BinaryQuestion("Is the result four?")})
        assert await service.decide(request) is None
        async with db_factory() as session:
            await CredentialRepository(session).create(
                "openai", "key", api_key="key", base_url="https://example.test/v1"
            )
            await session.commit()
        service.invalidate()
        with capture_http() as router:
            router.post("https://example.test/v1/decisions").respond(
                json={"answers": {"ok": {"probability": 1}}, "usage": {"input_tokens": 1}}
            )
            result = await service.decide(request)
        assert result
        assert "ok" in result.answers


async def test_decision_service_expires_pinned_model_at_utc_sunset(
    db_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
):
    shutdown = date(2027, 1, 1)
    entry = CatalogEntry("openai", "judge", "decision", "Judge", DecisionFacts(), shutdown_date=shutdown)
    install_catalog(monkeypatch, catalog_of((entry,), {}))
    set_catalog_today(monkeypatch, date(2026, 12, 31))
    async with db_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            "Relay",
            "openai",
            "https://relay.test/v1",
            "test-key",
            [{"model_id": name, "display_name": name, "endpoint": "systemone"} for name in ("judge", "other")],
        )
        await ConfigService(session).set_setting("default_decision_backend", f"{provider.provider_id}/judge")
        await session.commit()
    service = DecisionService(db_factory)
    target = await service.current_target()
    assert target
    assert target.model_id == "judge"
    set_catalog_today(monkeypatch, shutdown)
    assert await service.current_target() is None
    selection = await service.current_selection()
    assert selection.status == "unavailable"
    assert selection.target is None
    assert selection.automatic
    assert selection.automatic.model_id == "other"


async def test_prepared_request_is_not_sent_to_reconfigured_provider(db_factory: async_sessionmaker[AsyncSession]):
    async with db_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            "Relay",
            "openai",
            "https://relay.test/v1",
            "key",
            [{"model_id": "judge", "display_name": "Judge", "endpoint": "systemone"}],
        )
        await session.commit()
    service = DecisionService(db_factory)
    prepared = await service.current_target()
    assert prepared
    async with db_factory() as session:
        await CustomProviderRepository(session).update_provider(provider.id, base_url="https://other.test/v1")
        await session.commit()
    service.invalidate()
    current = await service.current_target()
    assert current
    assert current.pair_key == prepared.pair_key
    request = DecisionRequest((), "test", {"ok": BinaryQuestion("ok?")})
    with capture_http() as router:
        route = router.post("https://other.test/v1/systemone").respond(
            json={"answers": {"ok": {"probability": 1}}, "usage": {"input_tokens": 1}}
        )
        assert await service.decide(request, expected_target=prepared) is None
        assert not route.called
        assert await service.decide(request, expected_target=current)
        assert route.call_count == 1


async def test_decision_service_automatic_requires_score_question_support(
    db_factory: async_sessionmaker[AsyncSession],
):
    async with db_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            "Relay",
            "openai",
            "https://relay.test/v1",
            "test-key",
            [
                {
                    "model_id": "binary-only-av",
                    "display_name": "Binary AV",
                    "endpoint": "systemone",
                    "capability_overrides": {
                        "image_input": True,
                        "video_input": True,
                        "audio_input": True,
                        "question_kinds": ["binary", "choice"],
                    },
                },
                {
                    "model_id": "image-scorer",
                    "display_name": "Image Scorer",
                    "endpoint": "systemone",
                    "capability_overrides": {"image_input": True, "question_kinds": ["score"]},
                },
            ],
        )
        pid = provider.provider_id
        await session.commit()

    service = DecisionService(db_factory)
    selection = await service.current_selection()
    assert selection.status == "ready"
    assert selection.automatic
    assert selection.automatic.model_id == "image-scorer"
    assert selection.target == selection.automatic

    async with db_factory() as session:
        await ConfigService(session).set_setting("default_decision_backend", f"{pid}/binary-only-av")
        await session.commit()
    service.invalidate()
    pinned = await service.current_selection()
    assert pinned.status == "ready"
    assert pinned.target
    assert pinned.target.model_id == "binary-only-av"
    assert pinned.automatic
    assert pinned.automatic.model_id == "image-scorer"

    async with db_factory() as session:
        await ConfigService(session).set_setting("default_decision_backend", "")
        model = await CustomProviderRepository(session).get_model_by_ids(provider.id, "image-scorer")
        assert model is not None
        model.is_enabled = False
        await session.commit()
    service.invalidate()
    unavailable = await service.current_selection()
    assert unavailable.status == "unavailable"
    assert unavailable.automatic is None
    assert unavailable.target is None


async def test_builtin_openai_decision_runtime_clamps_entry_capabilities(
    db_factory: async_sessionmaker[AsyncSession],
):
    from lib.catalog.user_entries import new_entry

    entry = new_entry(
        maker="sample",
        name="oa-omni",
        media_type="decision",
        facts={"image_input": True, "video_input": True, "audio_input": True, "document_input": True},
    )
    with catalog.bind_catalog_runtime():
        catalog.install_user_entries([entry], [entry.key])
        catalog.install_user_added_models(
            [
                catalog.UserAddedModel(
                    "openai",
                    "oa-judge",
                    "decision",
                    endpoint="openai-decisions",
                    entry_binding="sample/oa-omni",
                )
            ]
        )
        async with db_factory() as session:
            await CredentialRepository(session).create(
                "openai", "key", api_key="key", base_url="https://example.test/v1"
            )
            await session.commit()
        service = DecisionService(db_factory)
        target = await service.current_target()
        assert target is not None
        assert target.endpoint == "openai-decisions"
        assert target.capabilities.image_input is True
        assert target.capabilities.video_input is False
        assert target.capabilities.audio_input is False
        assert target.capabilities.document_input is False
