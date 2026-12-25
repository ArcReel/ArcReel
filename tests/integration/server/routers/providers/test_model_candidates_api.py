"""任务类型桶候选模型过滤 API：GET /system/config/model-candidates。

只断言外部行为——给定 ready 供应商与自定义供应商模型，断言各桶候选列表的成员关系。
桶归属的真相源判定（registry 图片能力声明 / backend 视频能力 / endpoint 系统判定 ⊕ 覆盖）
在 lib.backends.generation_type_buckets 层单独覆盖。

dashscope 被选作内置侧的样本供应商：它同时提供 i2v-only、t2v-only、r2v 三类视频模型与
t2i+i2i 图片模型。出厂目录里仍可用的 i2i-only 图片模型只有 Vidu 的 viduq1，图片桶的用例另把 vidu 设为 ready。
"""

from contextlib import asynccontextmanager
from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete

from lib.catalog import query as catalog
from lib.catalog.errors import ModelDiscontinuedError
from lib.db import get_async_session
from lib.db.base import Base
from lib.db.models.config import SystemSetting
from lib.db.models.credential import ProviderCredential
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.generation.task_failure import failure_message_key
from lib.i18n import SUPPORTED_LOCALES, render_message
from lib.i18n import _ as translate_message
from server.http.auth import CurrentUserInfo, get_current_user
from server.routers.system import system_config as system_config_router
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.catalog_support import (
    install_catalog,
    set_catalog_today,
    with_entry_changes,
    with_min_app_version,
)
from tests.factories import make_display_names
from tests.fakes import use_project_manager

CANDIDATES_URL = "/api/v1/system/config/model-candidates"


def _custom_option(body: dict, model_id: str) -> str:
    """从响应里取自定义供应商那一项的 "provider/model"。

    provider_names 同时含内置 ready 供应商，故按 custom- 前缀挑，不能取第一个键。
    """
    return next(pid for pid in body["provider_names"] if pid.startswith("custom-")) + f"/{model_id}"


DS_I2V_ONLY = "dashscope/wan2.7-i2v"
DS_T2V_ONLY = "dashscope/wan2.7-t2v"
DS_R2V = "dashscope/wan2.7-r2v"
DS_IMAGE_BOTH = "dashscope/qwen-image-2.0"
DS_IMAGE_I2I_ONLY = "vidu/viduq1"


@pytest.fixture
def session_factory_and_engine(db_engine, db_factory):
    return db_factory, db_engine


def _make_app(
    ready_providers: list[str],
    engine,
    factory,
) -> FastAPI:
    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as session:
            await session.execute(delete(ProviderCredential))
            await session.execute(delete(SystemSetting))
            cred_repo = CredentialRepository(session)
            for name in ready_providers:
                await cred_repo.create(provider=name, name="default", api_key="test-key")
            await session.commit()
        yield
        await engine.dispose()

    app = FastAPI(lifespan=_lifespan)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")

    async def _override_session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_async_session] = _override_session
    app.include_router(system_config_router.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return app


@pytest.fixture
def make_client(session_factory_and_engine):
    factory, engine = session_factory_and_engine

    def _make(
        ready_providers: list[str] | None = None,
    ) -> TestClient:
        return TestClient(_make_app(ready_providers or [], engine, factory))

    return _make


async def _seed_custom_models(factory, models: list[dict]) -> None:
    async with factory() as session:
        repo = CustomProviderRepository(session)
        await repo.create_provider(
            display_name="Relay",
            discovery_format="openai",
            base_url="https://relay.test/v1",
            api_key="sk-relay",
            models=models,
        )
        await session.commit()


class TestBuiltinBucketFiltering:
    def test_r2v_only_lists_models_with_reference_image_slots(self, make_client):
        with make_client(["dashscope"]) as client:
            body = client.get(CANDIDATES_URL).json()
        r2v = body["video"]["buckets"]["r2v"]
        assert DS_R2V in r2v
        assert DS_I2V_ONLY not in r2v
        assert DS_T2V_ONLY not in r2v

    def test_i2v_excludes_text_only_video_models(self, make_client):
        with make_client(["dashscope"]) as client:
            body = client.get(CANDIDATES_URL).json()
        i2v = body["video"]["buckets"]["i2v"]
        assert DS_I2V_ONLY in i2v
        assert DS_R2V in i2v
        assert DS_T2V_ONLY not in i2v

    def test_image_buckets_split_by_declared_capabilities(self, make_client):
        with make_client(["dashscope", "vidu"]) as client:
            body = client.get(CANDIDATES_URL).json()
        assert DS_IMAGE_BOTH in body["image"]["buckets"]["t2i"]
        assert DS_IMAGE_BOTH in body["image"]["buckets"]["i2i"]
        assert DS_IMAGE_I2I_ONLY in body["image"]["buckets"]["i2i"]
        assert DS_IMAGE_I2I_ONLY not in body["image"]["buckets"]["t2i"]

    def test_hidden_models_absent_from_every_list(self, make_client, monkeypatch):
        hidden_id = DS_R2V.split("/", 1)[1]
        install_catalog(
            monkeypatch, with_entry_changes(catalog.factory_snapshot(), "dashscope", hidden_id, discontinued=True)
        )
        with make_client(["dashscope"]) as client:
            body = client.get(CANDIDATES_URL).json()
        assert DS_R2V not in body["video"]["default"]
        assert DS_R2V not in body["video"]["buckets"]["r2v"]
        assert DS_R2V not in body["video"]["buckets"]["i2v"]

    def test_version_gated_models_absent_from_every_list(self, make_client, monkeypatch):
        """最低应用版本高于当前版本的模型不进默认层与任何任务类型桶。"""
        gated_id = DS_R2V.split("/", 1)[1]
        install_catalog(monkeypatch, with_min_app_version(catalog.factory_snapshot(), "dashscope", gated_id, "999.0.0"))
        with make_client(["dashscope"]) as client:
            body = client.get(CANDIDATES_URL).json()
        assert DS_I2V_ONLY in body["video"]["default"]
        assert DS_R2V not in body["video"]["default"]
        assert DS_R2V not in body["video"]["buckets"]["r2v"]
        assert DS_R2V not in body["video"]["buckets"]["i2v"]
        assert all(item["option"] != DS_R2V for items in body["video"]["filtered"].values() for item in items)


class TestCustomProviderBucketFiltering:
    async def test_custom_model_leaves_every_candidate_list_once_its_entry_is_discontinued(
        self, make_client, session_factory_and_engine, monkeypatch
    ):
        """自定义模型所绑定的条目跨过关停日期：默认层与各任务类型桶都不再列出它，同供应商其余模型不受影响。"""
        factory, _engine = session_factory_and_engine
        model_id = DS_R2V.split("/", 1)[1]
        install_catalog(
            monkeypatch,
            with_entry_changes(catalog.factory_snapshot(), "dashscope", model_id, shutdown_date=date(2026, 11, 24)),
        )
        entry = catalog.provider_model_entry("dashscope", model_id, "video")
        assert entry is not None
        set_catalog_today(monkeypatch, date(2026, 11, 23))
        with make_client([]) as client:
            await _seed_custom_models(
                factory,
                [
                    {
                        "model_id": "relay-wan",
                        "display_name": "Relay Wan",
                        "endpoint": "openai-video",
                        "is_enabled": True,
                        "is_default": True,
                        "entry_binding": entry.key.ref,
                    },
                    {
                        "model_id": "relay-video",
                        "display_name": "Relay",
                        "endpoint": "openai-video",
                        "is_enabled": True,
                    },
                ],
            )
            before = client.get(CANDIDATES_URL).json()
            set_catalog_today(monkeypatch, date(2026, 11, 24))
            after = client.get(CANDIDATES_URL).json()
        retired, live = _custom_option(before, "relay-wan"), _custom_option(before, "relay-video")
        assert retired in before["video"]["default"]
        assert retired in before["video"]["buckets"]["i2v"]
        assert retired not in after["video"]["default"]
        assert all(retired not in options for options in after["video"]["buckets"].values())
        assert live in after["video"]["default"]
        assert live in after["video"]["buckets"]["i2v"]

    async def test_disabled_custom_models_absent(self, make_client, session_factory_and_engine):
        factory, _engine = session_factory_and_engine
        with make_client([]) as client:
            await _seed_custom_models(
                factory,
                [{"model_id": "relay-sora", "display_name": "Sora 2", "endpoint": "openai-video", "is_enabled": False}],
            )
            body = client.get(CANDIDATES_URL).json()
        assert body["video"]["default"] == []


def _entry_ref(option: str, media_type: str = "video") -> str:
    provider_id, model_id = option.split("/", 1)
    entry = catalog.provider_model_entry(provider_id, model_id, media_type)
    assert entry is not None
    return entry.key.ref


def _retire(monkeypatch, option: str, *, successor: str | None, shutdown: date = date(2026, 11, 24)) -> None:
    """让 ``option`` 所引的条目在 2026-11-24 关停、后继为 ``successor``，今天取关停前一天。"""
    provider_id, model_id = option.split("/", 1)
    data = with_entry_changes(
        catalog.factory_snapshot(), provider_id, model_id, shutdown_date=shutdown, successor=successor
    )
    install_catalog(monkeypatch, data)
    set_catalog_today(monkeypatch, date(2026, 11, 23))


class TestLifecycleNotices:
    """``lifecycle``：引用处内联提示的数据源。切换目标是同一供应商下、对应条目为后继、且在该引用位置候选里的供应商模型。"""

    @pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
    def test_calling_the_discontinued_model_names_the_successor_as_the_notice_does(
        self, make_client, monkeypatch, locale
    ):
        """调用已下线模型的报错与引用处的提示对后继写法一致：都是条目显示名，不是条目引用。"""
        successor = _entry_ref(DS_R2V)
        _retire(monkeypatch, DS_I2V_ONLY, successor=successor, shutdown=date(2026, 11, 1))
        with make_client(["dashscope"]) as client:
            notice = client.get(CANDIDATES_URL).json()["lifecycle"][DS_I2V_ONLY]
        provider_id, model_id = DS_I2V_ONLY.split("/", 1)
        with pytest.raises(ModelDiscontinuedError) as excinfo:
            catalog.require_callable(provider_id, model_id, "video")

        exc = excinfo.value
        message = render_message(
            failure_message_key(exc.code, exc.params),
            exc.params,
            lambda key, **params: translate_message(key, locale=locale, **params),
            make_display_names(locale),
        )
        assert notice["successor_name"]
        assert notice["successor_name"] in message
        assert successor not in message


def _seed_projects(tmp_path, monkeypatch, projects: dict[str, dict]) -> None:
    """用真实 ProjectManager 在磁盘上建项目并绑定全局单测入口。"""
    from lib.project.project_manager import ProjectManager

    pm = ProjectManager(tmp_path / "projects")
    for name, overrides in projects.items():
        pm.create_project(name)
        pm.create_project_metadata(name, overrides.get("title", name))
        meta = pm.load_project(name)
        meta.update(overrides)
        pm.save_project(name, meta)
    use_project_manager(monkeypatch, pm)


class TestUnlistedReferenceNotices:
    """设置与项目里引用了清单之外的模型：按被引用的值对应本地保留的条目给提示，对应不上已下线条目的提示不可用。"""

    @pytest.mark.parametrize(
        ("model_name", "has_entry"),
        [
            pytest.param(lambda: "wan-retired-preview", False, id="no-entry"),
            pytest.param(lambda: catalog.default_model("ark", "video"), True, id="available-entry"),
        ],
    )
    def test_reference_without_a_discontinued_entry_is_unavailable(
        self, make_client, monkeypatch, tmp_path, model_name, has_entry
    ):
        model_id = model_name()
        assert model_id is not None
        assert catalog.get_model("dashscope", model_id) is None
        assert (catalog.referenced_entry("dashscope", model_id, "video") is not None) is has_entry
        option = f"dashscope/{model_id}"
        assert catalog.get_model("dashscope", model_id) is None
        _seed_projects(tmp_path, monkeypatch, {"p1": {"video_backend": option}})
        with make_client(["dashscope"]) as client:
            notice = client.get(CANDIDATES_URL).json()["lifecycle"][option]
        assert notice == {
            "status": "unavailable",
            "shutdown_date": None,
            "successor": None,
            "successor_name": None,
            "switch_targets": {"default": None, "i2v": None, "r2v": None},
        }


class TestBrokenCustomEndpointResilience:
    @pytest.mark.asyncio
    async def test_unresolvable_endpoint_skips_broken_model_without_dropping_later_models(
        self, make_client, session_factory_and_engine, caplog
    ):
        factory, _engine = session_factory_and_engine
        await _seed_custom_models(
            factory,
            [
                {
                    "model_id": "broken-model",
                    "display_name": "Broken Model",
                    "endpoint": "ce-999999",
                    "is_enabled": True,
                },
                {
                    "model_id": "healthy-model",
                    "display_name": "Healthy Model",
                    "endpoint": "openai-video",
                    "is_enabled": True,
                },
            ],
        )

        with caplog.at_level("WARNING", logger="server.routers.system.system_config"), make_client([]) as client:
            response = client.get(CANDIDATES_URL)

        assert response.status_code == 200
        body = response.json()
        healthy_option = _custom_option(body, "healthy-model")
        assert healthy_option in body["video"]["default"]
        assert all("broken-model" not in opt for opt in body["video"]["default"])
        assert any("ce-999999" in rec.message for rec in caplog.records)


async def test_auxiliary_custom_model_with_internal_space(make_client, session_factory_and_engine):
    factory, _ = session_factory_and_engine
    await _seed_custom_models(
        factory, [{"model_id": "local model", "display_name": "Local", "endpoint": "openai-chat", "is_enabled": True}]
    )
    with make_client([]) as client:
        url = "/api/v1/system/config"
        options = client.get(url).json()["options"]["auxiliary_text_models"]
        value = next(t["value"] for t in options if t["model_id"] == "local model")
        for save in (client.patch, client.put):
            assert save(url, json={"text_generation_model": value}).status_code == 200
            assert client.get(url).json()["settings"]["text_generation_model"] == value


def test_auxiliary_text_config_round_trip(make_client):
    with make_client(["anthropic"]) as client:
        url = "/api/v1/system/config"
        current = client.get(url).json()
        assert current["settings"]["text_generation_model"] == ""
        choice = next(t for t in current["options"]["auxiliary_text_models"] if t["kind"] == "http")
        assert choice["value"] == f"http:anthropic/{choice['model_id']}"
        assert client.put(url, json={"text_generation_model": choice["value"]}).status_code == 200
        assert client.get(url).json()["settings"]["text_generation_model"] == choice["value"]
        assert client.patch(url, json={"text_generation_model": "agent:1:gpt-6"}).status_code == 200
        assert client.patch(url, json={"text_generation_model": "agent:bad"}).status_code == 422


async def test_get_all_providers_status_include_models_false_parity(session_factory_and_engine):
    from dataclasses import replace

    from lib.config.service import ConfigService
    from server.services.model_candidates import enumerate_candidates

    factory, _ = session_factory_and_engine
    async with factory() as session:
        await CredentialRepository(session).create(provider="dashscope", name="default", api_key="sk-test")
        await session.commit()

    async with factory() as session:
        svc = ConfigService(session)
        full = await svc.get_all_providers_status(include_models=True)
        slim = await svc.get_all_providers_status(include_models=False)

        assert len(full) == len(slim)
        for f, s in zip(full, slim, strict=True):
            assert f.models is not None
            assert s.models is None
            assert replace(f, models=None) == s

        candidates, provider_names = await enumerate_candidates(svc, session)
        assert any(c.option == DS_I2V_ONLY for c in candidates)
        assert "dashscope" in provider_names
