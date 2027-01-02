"""供应商模型接口：列出、启用与停用、按 ID 添加与移除、Sheet 的供应商设置与模型信息。"""

import os
import sqlite3
import threading
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import portalocker
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from arcreel_catalog_core import EntryKey
from lib.catalog import builtin_discovery
from lib.catalog import query as catalog
from lib.config.recommended_models import FROZEN_SETTING_KEY
from lib.config.service import ConfigService
from lib.db import bind_runtime_database, get_async_session
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.infra.project_write_journal import HISTORY_DB_RELATIVE_PATH, HISTORY_UNDO_RELATIVE_PATH
from lib.project.project_manager import ProjectManager, bind_project_manager, get_project_manager
from lib.project.revision_store import RevisionStore
from server.routers.providers import catalog as catalog_router
from server.routers.providers import provider_models
from tests.asset_rename_scripts import make_reference_script, narration_script
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.catalog_support import install_catalog, with_min_app_version
from tests.fakes import fail_project_json_write
from tests.http_capture import capture_http
from tests.integration.server.routers.providers.client_support import concurrent_starter_seed


@pytest.fixture
def models_client(db_factory: async_sessionmaker[AsyncSession]) -> Generator[TestClient]:
    with _open_models_client(db_factory) as client:
        yield client


@contextmanager
def _open_models_client(db_factory: async_sessionmaker[AsyncSession]) -> Generator[TestClient]:
    app = FastAPI()

    async def _override_session():
        async with db_factory() as session:
            yield session

    app.dependency_overrides[get_async_session] = _override_session
    override_auth(app)
    app.include_router(provider_models.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.include_router(catalog_router.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    try:
        with bind_runtime_database(engine=db_factory.kw["bind"]), TestClient(app) as test_client:
            yield test_client
    finally:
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


@pytest.mark.parametrize("operation", ["add", "enable"])
async def test_builtin_model_survives_starter_seed_conflict(db_factory, monkeypatch, models_client, operation):
    async with db_factory() as session:
        await CredentialRepository(session).create(provider="openai", name="primary", api_key="test")
        await session.commit()
    async with concurrent_starter_seed(db_factory, monkeypatch):
        if operation == "add":
            response = models_client.post(
                "/api/v1/providers/openai/models", json={"model_id": "extra", "media_type": "text"}
            )
            assert response.status_code == 201
            assert "extra" in _models(models_client, "openai")
        else:
            model = next(iter(_models(models_client, "openai")))
            path = "/api/v1/providers/openai/models/enabled"
            for enabled in (False, True):
                assert models_client.put(path, json={"model_id": model, "enabled": enabled}).status_code == 200
            assert _models(models_client, "openai")[model]["enabled"]


async def test_concurrent_starter_seed_after_commit_avoids_sqlite_read_upgrade_lock(file_db_factory, monkeypatch):
    import asyncio

    from sqlalchemy import text

    from lib.agent.session_config import seed_starter_agent
    from lib.db.repositories.agent_repo import AgentRepository

    async with file_db_factory() as session:
        await CredentialRepository(session).create(provider="openai", name="primary", api_key="test")
        await session.commit()

    original_list = AgentRepository.list_for_user

    async def slow_list(self, *args, **kwargs):
        result = await original_list(self, *args, **kwargs)
        await asyncio.sleep(0.05)
        return result

    monkeypatch.setattr(AgentRepository, "list_for_user", slow_list)

    async def worker():
        async with file_db_factory() as session:
            await session.execute(text("SELECT 1"))
            await seed_starter_agent(session, "openai")
            await session.commit()

    await asyncio.gather(worker(), worker())
    async with file_db_factory() as verify_session:
        agents = await AgentRepository(verify_session).list_for_user()
        assert len(agents) == 1
        assert agents[0].is_default is True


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
    db_id = await _custom_provider(
        db_factory,
        [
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
    provider_id = f"custom-{db_id}"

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
        row = await CustomProviderRepository(session).get_model_by_ids(db_id, "anthropic/gemini-3-flash-preview")
    assert row is not None
    assert (row.is_enabled, row.is_default) == (False, False)


def _add_user_model(client: TestClient, provider_id: str, model_id: str, media_type: str) -> None:
    resp = client.post(f"/api/v1/providers/{provider_id}/models", json={"model_id": model_id, "media_type": media_type})
    assert resp.status_code == 201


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


@pytest.mark.parametrize("action", ["add", "patch", "enable", "batch", "sync"])
async def test_enabling_custom_media_fills_only_empty_defaults(
    models_client, db_factory, db_session, monkeypatch, action
):
    model = {"model_id": "canvas", "endpoint": "openai-images"}
    existing = [] if action in ("add", "sync") else [{**model, "display_name": "Canvas", "is_enabled": False}]
    db_id = await _custom_provider(db_factory, existing)
    path = f"/api/v1/providers/custom-{db_id}/models"
    svc = ConfigService(db_session)
    await svc.set_setting(FROZEN_SETTING_KEY, "[]")
    await db_session.commit()

    if action == "add":
        response = models_client.post(path, json=model)
    elif action == "patch":
        response = models_client.patch(f"{path}/canvas", json={"enabled": True})
    elif action == "enable":
        response = models_client.put(f"{path}/enabled", json={"model_id": "canvas", "enabled": True})
    elif action == "batch":
        response = models_client.post(f"{path}/batch", json={"action": "enable", "model_ids": ["canvas"]})
    else:
        discovery = provider_models.DiscoverProviderModelsResponse(
            models=[
                provider_models.DiscoveredModelItem(
                    **model, display_name="Canvas", media_type="image", recognized=False
                )
            ]
        )
        monkeypatch.setattr(provider_models, "discover_provider_models", AsyncMock(return_value=discovery))
        response = models_client.post(f"{path}/sync")
    assert response.is_success, response.text
    assert await svc.get_setting("default_image_backend") == f"custom-{db_id}/canvas"
    assert models_client.post(path, json={**model, "model_id": "another"}).status_code == 201
    assert await svc.get_setting("default_image_backend") == f"custom-{db_id}/canvas"


async def test_custom_model_rename_rewrites_and_remove_clears_references(
    models_client: TestClient, db_factory: async_sessionmaker[AsyncSession]
) -> None:
    db_id = await _custom_provider(
        db_factory,
        [
            {"model_id": "house-model", "display_name": "house-model", "endpoint": "openai-images", "is_enabled": True},
            {"model_id": "spare", "display_name": "spare", "endpoint": "openai-images", "is_enabled": True},
        ],
    )
    provider_id = f"custom-{db_id}"
    async with db_factory() as session:
        await ConfigService(session).set_setting("default_image_backend", f"{provider_id}/house-model")
        await session.commit()

    pm = get_project_manager()
    pm.create_project("demo")
    pm.create_project_metadata("demo", title="演示")
    pm.update_project("demo", lambda p: p.update({"image_provider_t2i": f"{provider_id}/house-model"}))

    refs = models_client.get(f"/api/v1/providers/{provider_id}/model-references", params={"model_id": "house-model"})
    assert refs.json() == {"settings": ["default_image_backend"], "projects": [{"name": "demo", "title": "演示"}]}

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
        assert await ConfigService(session).get_setting("default_image_backend", "") == f"{provider_id}/house-v2"
    assert pm.load_project("demo")["image_provider_t2i"] == f"{provider_id}/house-v2"

    assert models_client.delete(f"/api/v1/providers/{provider_id}/models/house-v2").status_code == 204
    async with db_factory() as session:
        assert await ConfigService(session).get_setting("default_image_backend", "") == ""
    assert "image_provider_t2i" not in pm.load_project("demo")

    assert models_client.delete(f"/api/v1/providers/{provider_id}/models/spare").status_code == 204
    assert set(_models(models_client, provider_id)) == set()


@pytest.mark.parametrize(
    ("mode", "items", "field", "backend"),
    [
        ("storyboard", "segments", "image_model", "openai-images"),
        ("storyboard", "segments", "video_model", "ark"),
        ("reference_video", "video_units", "video_model", "newapi-video"),
    ],
)
async def test_model_rename_updates_only_current_shot_selection(
    models_client: TestClient,
    db_factory: async_sessionmaker[AsyncSession],
    mode: str,
    items: str,
    field: str,
    backend: str,
) -> None:
    if backend == "ark":
        provider = "ark"
        _add_user_model(models_client, provider, "old", "video")
    else:
        db_id = await _custom_provider(
            db_factory, [{"model_id": "old", "display_name": "old", "endpoint": backend, "is_enabled": True}]
        )
        provider = f"custom-{db_id}"
    pm = get_project_manager()
    path = pm.create_project("demo")
    pm.create_project_metadata("demo", extras={"generation_mode": mode})
    script = make_reference_script() if mode == "reference_video" else narration_script()
    id_field, first, second = (
        ("unit_id", "E1U1", "E1U2") if items == "video_units" else ("segment_id", "E1S01", "E1S02")
    )
    script[items][0][field] = f"{provider}/old"
    script[items].append({**script[items][0], id_field: second, field: f"{provider}/old-v2"})
    pm.save_script("demo", script, "episode_1.json")
    before = pm.load_script("demo", "episode_1.json")
    unrelated = make_reference_script(2) if mode == "reference_video" else narration_script(episode=2)
    unrelated[items][0][field] = "another/old"
    pm.save_script("demo", unrelated, "episode_2.json")
    other_episode = pm.load_script("demo", "episode_2.json")
    project = pm.load_project("demo")

    url = f"/api/v1/providers/{provider}/models/old"
    invalid = models_client.patch(url, json={"model_id": "new model"})
    assert invalid.status_code == 422
    assert "old" in _models(models_client, provider)
    assert pm.load_script("demo", "episode_1.json") == before

    response = models_client.patch(url, json={"model_id": "new"})
    assert response.status_code == 200
    current = pm.load_script("demo", "episode_1.json")
    assert current[items] == [{**before[items][0], field: f"{provider}/new"}, before[items][1]]
    assert current["metadata"]["revision"] == 2
    store = RevisionStore(path, "script", "1")
    assert store.read(1).content == before
    assert store.read(2).changed_ids == (first,)
    assert pm.load_script("demo", "episode_2.json") == other_episode
    assert pm.load_project("demo") == project

    assert models_client.delete(f"/api/v1/providers/{provider}/models/new").status_code == 204
    assert pm.load_script("demo", "episode_1.json") == current


class TestModelRenameLockOrder:
    @pytest.fixture
    def db_factory(self, file_db_factory: async_sessionmaker[AsyncSession]) -> async_sessionmaker[AsyncSession]:
        return file_db_factory

    @pytest.mark.parametrize("builtin", [True, False])
    async def test_project_writer_can_still_write_runtime_db_while_rename_waits(
        self, models_client: TestClient, db_factory: async_sessionmaker[AsyncSession], monkeypatch, builtin: bool
    ) -> None:
        provider = "ark" if builtin else await _create_relay(db_factory)
        _add_user_model(models_client, provider, "old", "video")
        pm = get_project_manager()
        root = pm.create_project("demo")
        pm.create_project_metadata("demo", extras={"video_backend": f"{provider}/old"})
        project_lock = root / ".project.json.lock"
        waiting = threading.Event()
        acquire = portalocker.Lock.acquire

        def observe(lock, *args, **kwargs):
            if Path(lock.filename) == project_lock:
                waiting.set()
            return acquire(lock, *args, **kwargs)

        url = f"/api/v1/providers/{provider}/models/old"
        with ThreadPoolExecutor(max_workers=1) as pool:
            with portalocker.Lock(project_lock, flags=portalocker.LOCK_EX):
                monkeypatch.setattr(portalocker.Lock, "acquire", observe)
                rename = pool.submit(models_client.patch, url, json={"model_id": "new"})
                assert waiting.wait(5)
                # 图片保存已持有项目锁，此时登记正式对象必须还能取得同一运行库的写锁。
                with closing(sqlite3.connect(db_factory.kw["bind"].url.database, timeout=0)) as other:
                    other.execute("BEGIN IMMEDIATE")
            assert rename.result().status_code == 200
        assert pm.load_project("demo")["video_backend"] == f"{provider}/new"


def _seed_model_references(old: str) -> None:
    pm = get_project_manager()
    for project in ("first", "second"):
        pm.create_project(project)
        pm.create_project_metadata(
            project, extras={"video_backend": old, "model_settings": {old: {"resolution": "720p"}}}
        )
        script = narration_script()
        script["segments"][0]["video_model"] = old
        pm.save_script(project, script, "episode_1.json")


@contextmanager
def _block_journal_cleanup(engine: AsyncEngine, root: Path | None) -> Generator[None]:
    if root is None:
        yield
        return
    # COMMIT 开始后，项目卷既不能发布标记、还原原稿，也不能清空撤销记录。
    committing = threading.Event()
    event.listen(engine.sync_engine, "commit", lambda _connection: committing.set())
    replace = os.replace

    def deny_replace(src, dst, *args, **kwargs):
        if committing.is_set() and Path(src).parent == root / HISTORY_UNDO_RELATIVE_PATH:
            raise PermissionError("journal unavailable")
        return replace(src, dst, *args, **kwargs)

    with closing(sqlite3.connect(root / HISTORY_DB_RELATIVE_PATH)) as db, pytest.MonkeyPatch.context() as fault:
        fault.setattr(os, "replace", deny_replace)
        db.execute("CREATE TRIGGER refuse_cleanup BEFORE DELETE ON undo_file BEGIN SELECT RAISE(ABORT, 'busy'); END")
        yield
        assert committing.is_set()
        assert db.execute("SELECT 1 FROM undo_file").fetchone()
        db.execute("DROP TRIGGER refuse_cleanup")


async def _reject_rename_commit(session: AsyncSession) -> None:
    # 在运行库 COMMIT 时才拒绝改名，确保项目写入和全局设置更新都已执行。
    await session.execute(text("PRAGMA foreign_keys=ON"))
    await session.execute(text("CREATE TABLE guard (id REFERENCES system_setting(key) DEFERRABLE INITIALLY DEFERRED)"))
    await session.execute(
        text(
            "CREATE TRIGGER reject_rename AFTER UPDATE ON system_setting BEGIN INSERT INTO guard VALUES ('missing'); END"
        )
    )
    await session.commit()


@pytest.mark.invariant
@pytest.mark.parametrize("builtin", [True, False], ids=["builtin", "custom"])
@pytest.mark.parametrize("commit", [True, False], ids=["commit", "rollback"])
@pytest.mark.parametrize("blocked", [None, "first", "second"], ids=["clean", "block-first", "block-second"])
async def test_model_rename_matches_provider_after_journal_recovery(
    tmp_path, file_db_factory, builtin, commit, blocked
):
    directory = tmp_path / "data"
    sessions = file_db_factory
    with bind_project_manager(ProjectManager(directory)), _open_models_client(sessions) as client:
        provider = "ark" if builtin else await _create_relay(sessions)
        _add_user_model(client, provider, "old", "video")
        old = f"{provider}/old"
        _seed_model_references(old)
        pm = get_project_manager()
        original = {name: pm.load_script(name, "episode_1.json") for name in ("first", "second")}
        async with sessions() as session:
            await ConfigService(session).set_setting("default_video_backend", old)
            await session.commit()
            if not commit:
                await _reject_rename_commit(session)

        url = f"/api/v1/providers/{provider}/models/old"
        with _block_journal_cleanup(sessions.kw["bind"], pm.get_project_path(blocked) if blocked else None):
            if commit:
                assert client.patch(url, json={"model_id": "new"}).status_code == 200
            else:
                with pytest.raises((IntegrityError, PermissionError), match=r"FOREIGN KEY|journal unavailable"):
                    client.patch(url, json={"model_id": "new"})

        expected = "new" if commit else "old"
        assert _models(client, provider).keys() & {"old", "new"} == {expected}
        ref = f"{provider}/{expected}"
        async with sessions() as session:
            assert await ConfigService(session).get_setting("default_video_backend", "") == ref

        reopened = ProjectManager(directory)
        for name, before in original.items():
            reopened.update_project(name, lambda data: data.update(title="续写"))
            project = reopened.load_project(name)
            assert (project["title"], project["video_backend"]) == ("续写", ref)
            assert project["model_settings"] == {ref: {"resolution": "720p"}}
            script = reopened.load_script(name, "episode_1.json")
            assert script["segments"][0]["video_model"] == ref
            store = RevisionStore(reopened.get_project_path(name), "script", "1")
            assert [r.number for r in store.history()] == ([1, 2] if commit else [1])
            assert store.read(1).content == before
            assert store.read(2 if commit else 1).content == script


@pytest.mark.parametrize("builtin", [True, False])
async def test_model_rename_rolls_back_and_retries_against_current_selections(
    models_client: TestClient,
    db_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    builtin: bool,
) -> None:
    provider = "ark" if builtin else await _create_relay(db_factory)
    _add_user_model(models_client, provider, "old", "video")
    old = f"{provider}/old"
    async with db_factory() as session:
        await ConfigService(session).set_setting("default_video_backend", old)
        await session.commit()
    pm = get_project_manager()
    _seed_model_references(old)

    url = f"/api/v1/providers/{provider}/models/old"
    with monkeypatch.context() as fault:
        fail_project_json_write(fault, pm.get_project_path("second") / "project.json", after_write=True)
        failed = models_client.patch(url, json={"model_id": "new"})
    assert failed.status_code == 409
    assert "second" in failed.json()["detail"]
    assert "old" in _models(models_client, provider)
    async with db_factory() as session:
        assert await ConfigService(session).get_setting("default_video_backend", "") == old
    for project in ("first", "second"):
        assert pm.load_project(project)["video_backend"] == old
        assert pm.load_script(project, "episode_1.json")["segments"][0]["video_model"] == old
        assert [r.number for r in RevisionStore(pm.get_project_path(project), "script", "1").history()] == [1]

    with pm.locked_script("first", "episode_1.json") as edited:
        edited["segments"][0]["video_model"] = "another/choice"
    assert models_client.patch(url, json={"model_id": "new"}).status_code == 200
    assert pm.load_script("first", "episode_1.json")["segments"][0]["video_model"] == "another/choice"
    assert pm.load_script("second", "episode_1.json")["segments"][0]["video_model"] == f"{provider}/new"
    assert pm.load_project("first")["video_backend"] == f"{provider}/new"


def _flash_name() -> str:
    """官方数据里的 Gemini 3 Flash 条目显示名。期望值从它读，出厂快照随目录数据更新时测试不必改。"""
    entry = catalog.get_entry(EntryKey("google", "gemini-3-flash-preview", "text"))
    assert entry is not None
    return entry.display_name


def _model_list(*model_ids: str) -> dict:
    return {
        "object": "list",
        "data": [{"id": mid, "object": "model", "created": 0, "owned_by": "relay"} for mid in model_ids],
    }


async def _create_relay(db_factory: async_sessionmaker[AsyncSession]) -> str:
    return f"custom-{await _custom_provider(db_factory, [])}"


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


_DOT_SEGMENT_IDS = [".", "..", "a/../b", "a/./b"]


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


async def test_qwen_audio_next_stays_unassigned_and_sync_skips_only_it(models_client, db_factory):
    next_id = "qwen-audio-3.1-tts-next"
    flash = "qwen-audio-3.1-tts-flash"
    provider_id = await _create_relay(db_factory)
    path = f"/api/v1/providers/{provider_id}/models"
    with capture_http() as http:
        http.get("https://relay.example.com/v1/models").respond(json=_model_list(next_id, flash))
        discovered = models_client.post(f"{path}/discover")
        assert discovered.status_code == 200
        models = {m["model_id"]: m for m in discovered.json()["models"]}
        assert models[next_id]["media_type"] == "audio"
        assert not models[next_id]["is_default"]
        assert not models[next_id]["endpoint"]
        assert not models[next_id]["endpoint_by_media_type"]["audio"]
        synced = models_client.post(f"{path}/sync").json()
    assert synced["skipped"] == [next_id]
    assert synced["added"] == 1
    assert _models(models_client, provider_id)[flash]["endpoint"] == "dashscope-speech-synthesizer"
    for provider in (provider_id, "dashscope"):
        added = models_client.post(f"/api/v1/providers/{provider}/models", json={"model_id": next_id})
        assert added.status_code == 422
    explicit = models_client.post(path, json={"model_id": next_id, "endpoint": "openai-tts"})
    assert explicit.status_code == 201
    assert _models(models_client, provider_id)[next_id]["endpoint"] == "openai-tts"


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


@pytest.mark.parametrize("custom", [False, True])
@pytest.mark.parametrize("entry_limit", [0, 3])
async def test_image_reference_override_controls_api_candidates_and_execution(
    models_client, db_factory, monkeypatch, custom, entry_limit
):
    from lib.backends.generation_type_buckets import builtin_model_bucket_fit, custom_model_buckets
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
            else builtin_model_bucket_fit(
                provider, model_id, catalog.get_model(provider, model_id, media_type="image")
            ).buckets
        )
        assert ("i2i" in buckets) is bool(expected)
        await runtime(expected)


async def test_silent_dashscope_model_from_settings_to_billed_request(models_client, db_factory, tmp_path):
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
    model_4k_only = BuiltinProviderModel(
        api_model_name="doubao-seedance-4k-only",
        entry="bytedance/doubao-seedance-4k-only",
        endpoint="ark-seedance-2-5",
        resolutions=("480p",),
    )
    model_4k_aux = BuiltinProviderModel(
        api_model_name="doubao-seedance-4k-aux",
        entry="bytedance/doubao-seedance-4k-aux",
        endpoint="ark-seedance-2-5",
        resolutions=("480p",),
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
                        model_4k_only,
                        BuiltinProviderModel(
                            api_model_name="doubao-seedance-4k-free",
                            entry="bytedance/doubao-seedance-4k-only",
                            endpoint="ark-seedance-2-5",
                            resolutions=("480p",),
                            multiplier=0.0,
                        ),
                        model_4k_aux,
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
                        model_4k_only,
                        model_4k_aux,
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


@pytest.mark.parametrize(
    ("durations", "status"),
    [(list(range(6001, 7025)), 201), (list(range(1, 1026)), 422), ([2**53 - 1], 201), ([2**53], 422)],
    ids=["max-tiers", "too-many-tiers", "max-safe-seconds", "inexact-seconds"],
)
def test_manual_catalog_entry_duration_limits(models_client, durations, status):
    response = models_client.post(
        "/api/v1/catalog/entries",
        json={"maker": "relay", "name": "long-video", "media_type": "video", "facts": {"durations": durations}},
    )
    assert response.status_code == status
    if status == 422:
        assert "durations" in response.json()["detail"]


async def test_batch_custom_atomic_toggle_delete_and_sync(models_client, db_factory, monkeypatch):
    provider = await _custom_provider(
        db_factory,
        [
            {
                "model_id": "alpha",
                "display_name": "My alpha",
                "endpoint": "openai-chat",
                "is_default": True,
                "multiplier": 2.5,
            },
            {"model_id": "beta", "display_name": "beta", "endpoint": "openai-chat"},
        ],
    )
    pid = f"custom-{provider}"
    path = f"/api/v1/providers/{pid}/models"

    def batch(action, *ids):
        return models_client.post(f"{path}/batch", json={"action": action, "model_ids": ids})

    assert batch("disable", "alpha", "missing").status_code == 404
    assert _models(models_client, pid)["alpha"]["is_default"]
    assert batch("disable", "alpha", "beta").status_code == 204
    assert batch("enable", "beta", "beta").status_code == 204
    discovery = provider_models.DiscoverProviderModelsResponse(
        models=[
            provider_models.DiscoveredModelItem(
                model_id=mid, display_name=mid.upper(), media_type="text", endpoint="openai-chat", recognized=False
            )
            for mid in ("alpha", "beta", "gamma", "gamma")
        ]
    )
    monkeypatch.setattr(provider_models, "discover_provider_models", AsyncMock(return_value=discovery))
    assert models_client.post(f"{path}/sync").json() == {
        "added": 1,
        "updated": 1,
        "removed": 0,
        "warnings": [],
        "skipped": [],
    }
    assert models_client.post(f"{path}/sync").json()["added"] == 0
    models = _models(models_client, pid)
    assert models["beta"]["enabled"]
    assert models["beta"]["display_name"] == "BETA"
    assert not models["alpha"]["enabled"]
    assert not models["alpha"]["is_default"]
    async with db_factory() as session:
        row = await CustomProviderRepository(session).get_model_by_ids(provider, "alpha")
        assert (row.multiplier, row.display_name, row.endpoint) == (2.5, "My alpha", "openai-chat")
    assert batch("delete", "beta", "gamma").status_code == 204
    assert list(_models(models_client, pid)) == ["alpha"]


def test_batch_builtin_protection_and_sync_preserves_disabled(models_client, monkeypatch):
    path = "/api/v1/providers/agnes/models"
    official = "agnes-3.0-flash"
    discovery = provider_models.DiscoverProviderModelsResponse(
        models=[
            provider_models.DiscoveredModelItem(model_id=mid, display_name=mid, media_type="text", recognized=False)
            for mid in (official, "new-chat")
        ]
    )
    monkeypatch.setattr(provider_models, "discover_provider_models", AsyncMock(return_value=discovery))
    assert models_client.post(f"{path}/batch", json={"action": "disable", "model_ids": [official]}).status_code == 204
    assert models_client.post(f"{path}/sync").json()["added"] == 1
    assert not _models(models_client, "agnes")[official]["enabled"]
    ids = ["new-chat", official]
    assert models_client.post(f"{path}/batch", json={"action": "delete", "model_ids": ids}).status_code == 422
    assert models_client.post(f"{path}/batch", json={"action": "enable", "model_ids": ids}).status_code == 204
    enabled = _models(models_client, "agnes")
    assert all(enabled[mid]["enabled"] for mid in ids)
    assert models_client.post(f"{path}/batch", json={"action": "delete", "model_ids": ids[:1]}).status_code == 204
    assert "new-chat" not in _models(models_client, "agnes")


def test_first_decision_model_requires_a_declared_endpoint(models_client: TestClient) -> None:
    _add_user_model(models_client, "dashscope", "judge", "decision")
    url = "/api/v1/providers/dashscope/models/judge"
    detail = models_client.get(url).json()
    assert detail["endpoint"] == "systemone"
    assert detail["capabilities"]["effective"]["max_images_per_question"] == 4
    response = models_client.patch(url, json={"capability_overrides": {"max_images_per_question": 2}})
    assert response.status_code == 200
    model = catalog.get_model("dashscope", "judge", media_type="decision")
    assert model is not None
    assert model.decision is not None
    assert model.decision.max_images_per_question == 2
    resp = models_client.post("/api/v1/providers/ark/models", json={"model_id": "judge", "media_type": "decision"})
    assert resp.status_code == 422


def test_openai_builtin_decision_clamps_and_rejects_unsupported_inputs(models_client: TestClient) -> None:
    created = models_client.post(
        "/api/v1/providers/openai/models",
        json={"model_id": "judge-img", "media_type": "decision"},
    )
    assert created.status_code == 201, created.text
    url = "/api/v1/providers/openai/models/judge-img"
    detail = models_client.get(url).json()
    assert detail["endpoint"] == "openai-decisions"
    for key in ("video_input", "audio_input", "document_input"):
        assert key not in detail["capabilities"]["editable"]
        assert detail["capabilities"]["effective"][key] is False
    assert "image_input" in detail["capabilities"]["editable"]

    for key in ("video_input", "audio_input", "document_input"):
        rejected = models_client.patch(url, json={"capability_overrides": {key: True}})
        assert rejected.status_code == 422

    bound = models_client.patch(
        url,
        json={
            "new_entry": {
                "maker": "openai",
                "name": "judge-img-entry",
                "media_type": "decision",
                "facts": {"image_input": True, "video_input": True, "audio_input": True, "document_input": True},
            },
            "capability_overrides": {"max_questions_per_request": 12},
        },
    )
    assert bound.status_code == 200, bound.text
    caps = bound.json()["capabilities"]
    for key in ("video_input", "audio_input", "document_input"):
        assert key not in caps["editable"]
        assert caps["base"][key] is False
        assert caps["effective"][key] is False
    assert caps["effective"]["max_questions_per_request"] == 12


async def test_custom_decision_endpoint_switch_from_openai_does_not_resurrect_hidden_overrides(
    models_client: TestClient, db_factory
) -> None:
    async with db_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="Relay",
            discovery_format="openai",
            base_url="https://relay.test/v1",
            api_key="sk-relay",
            models=[
                {
                    "model_id": "judge-legacy",
                    "display_name": "Judge Legacy",
                    "endpoint": "openai-decisions",
                    "is_enabled": True,
                    "is_default": True,
                    "capability_overrides": {
                        "video_input": False,
                        "audio_input": False,
                        "max_questions_per_request": 5,
                    },
                }
            ],
        )
        pid = provider.provider_id
        await session.commit()

    url = f"/api/v1/providers/{pid}/models/judge-legacy"
    before = models_client.get(url)
    assert before.status_code == 200, before.text
    assert before.json()["capabilities"]["overrides"] == {"max_questions_per_request": 5}

    switched = models_client.patch(url, json={"endpoint": "gemini-decisions"})
    assert switched.status_code == 200, switched.text
    caps = switched.json()["capabilities"]
    assert caps["overrides"] == {"max_questions_per_request": 5}
    assert caps["effective"]["video_input"] is True
    assert caps["effective"]["audio_input"] is True


def test_add_and_list_priced_decision_model(models_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from arcreel_catalog_core import CatalogEntry, DecisionFacts, Meter, PriceRow, PriceTable
    from tests.catalog_support import catalog_of

    entry = CatalogEntry(
        maker="google",
        name="gemini-judge",
        media_type="decision",
        display_name="Gemini Judge",
        facts=DecisionFacts(image_input=True),
        price=PriceTable(
            currency="USD",
            meters=(Meter(meter="input_images", dims=(), rows=(PriceRow(when={}, price=0.01),)),),
        ),
    )
    install_catalog(monkeypatch, catalog_of((entry,), {"gemini-aistudio": ("google/gemini-judge",)}))
    response = models_client.post(
        "/api/v1/providers/gemini-aistudio/models", json={"model_id": "gemini-judge", "media_type": "decision"}
    )
    assert response.status_code == 201
    expected = {
        "currency": "USD",
        "items": [{"meter": "input_images", "min_price": 0.01, "max_price": 0.01, "per": 1}],
    }
    assert response.json()["model"]["price"] == expected
    assert _models(models_client, "gemini-aistudio")["gemini-judge"]["price"] == expected


async def test_only_changed_model_enablement_records_configuration(models_client, db_factory, monkeypatch):
    from collections import deque

    from lib.telemetry.client import telemetry

    async with db_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="private_label",
            discovery_format="openai",
            base_url="https://tenant.example.org/private",
            api_key="private_key",
            models=[{"model_id": "private_model", "display_name": "private", "endpoint": "openai-chat"}],
        )
        await session.commit()
        path = f"/api/v1/providers/{provider.provider_id}/models"
    monkeypatch.setattr(telemetry, "_enabled", True)
    monkeypatch.setattr(telemetry, "_queue", deque())
    for enabled in (True, False, False):
        assert (
            models_client.put(f"{path}/enabled", json={"model_id": "private_model", "enabled": enabled}).status_code
            == 200
        )
    for _ in range(2):
        assert (
            models_client.post(f"{path}/batch", json={"model_ids": ["private_model"], "action": "enable"}).status_code
            == 204
        )
    for _ in range(2):
        assert models_client.patch(f"{path}/private_model", json={"enabled": False}).status_code == 200
    assert [e["properties"]["has_enabled_model"] for e in telemetry._queue] == [False, True, False]
    assert "private" not in str(telemetry._queue)


def test_video_model_detail_preserves_draft_facts_across_edit(
    models_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from arcreel_catalog_core import (
        BuiltinProviderListing,
        BuiltinProviderModel,
        CatalogData,
        CatalogEntry,
        VideoDraftFacts,
        VideoFacts,
    )

    seedance_25 = CatalogEntry(
        maker="bytedance",
        name="doubao-seedance-2.5",
        media_type="video",
        display_name="Seedance 2.5",
        facts=VideoFacts(
            durations=(4, 5, 10),
            resolutions=("480p", "720p", "1080p", "4k"),
            draft=VideoDraftFacts(resolutions=("480p",), upgrade_resolutions=("1080p", "4k"), ttl_hours=336),
        ),
    )
    install_catalog(
        monkeypatch,
        CatalogData(
            dataset_version="2026-12-30T00:00:00Z",
            entries=(seedance_25,),
            builtin_providers={
                "ark": BuiltinProviderListing(
                    models=(
                        BuiltinProviderModel(
                            api_model_name="doubao-seedance-2-5-260628",
                            entry="bytedance/doubao-seedance-2.5",
                            endpoint="ark-seedance-2-5",
                        ),
                    ),
                    defaults={"video": "doubao-seedance-2-5-260628"},
                )
            },
        ),
    )

    expected_draft = {
        "resolutions": ["480p"],
        "upgrade_resolutions": ["1080p", "4k"],
        "ttl_hours": 336,
    }
    url = "/api/v1/providers/ark/models/doubao-seedance-2-5-260628"
    initial = models_client.get(url)
    assert initial.status_code == 200
    initial_entry = initial.json()["entry"]
    assert initial_entry["facts"]["draft"] == expected_draft

    patched = models_client.patch(
        url,
        json={
            "entry": {
                "maker": "bytedance",
                "name": "doubao-seedance-2.5",
                "media_type": "video",
                "display_name": "Seedance 2.5 Custom",
                "facts": initial_entry["facts"],
            }
        },
    )
    assert patched.status_code == 200
    patched_entry = patched.json()["entry"]
    assert patched_entry["display_name"] == "Seedance 2.5 Custom"
    assert patched_entry["facts"]["draft"] == expected_draft
    assert patched_entry["official"]["facts"]["draft"] == expected_draft
