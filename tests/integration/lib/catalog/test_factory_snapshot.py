"""出厂快照：随代码打包、过校验器，且与注册表登记的供应商一级代码事实对得上。

发版 PR 更新出厂快照依赖 ``arcreel-catalog-data``，这里只核对与具体模型和取值无关的约定：快照能通过校验、
能被目录查询完整读出，快照里的内置供应商就是注册表登记的那些，供应商在某个媒体类型下有模型时，代码里登记了
这一媒体类型的调用通道，各推荐模型均未下线且能完成装配。模型级内容（有哪些模型、取什么值）由目录数据仓库按
``arcreel_catalog_core`` 的构建侧校验把关，这里不断言。
"""

import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import arcreel_catalog_data
import httpx2
import pytest

from arcreel_catalog_core import (
    CATALOG_FILENAME,
    MANIFEST_FILENAME,
    check_catalog_files,
    dump_entry,
    make_manifest,
    parse_entry,
)
from lib.backends.backend_assembly.assembler import load_builtin_config
from lib.backends.backend_assembly.specs import builtin_model_spec, get_provider_spec
from lib.catalog import official_sync
from lib.catalog import query as catalog
from lib.catalog.composition import merge_official
from lib.catalog.query import factory_snapshot
from lib.config.registry import PROVIDER_REGISTRY
from lib.config.resolver import ConfigResolver
from lib.config.service import ConfigService
from lib.db.models.catalog_official_sync import CatalogOfficialSync
from lib.video_runtime.builtin import (
    build_builtin_audio,
    build_builtin_image,
    build_builtin_text,
    build_builtin_video,
    declarative_definition,
)
from tests.catalog_support import set_catalog_today
from tests.fakes import captured_vertex_credentials
from tests.http_capture import capture_http


@pytest.fixture(autouse=True)
def read_factory_snapshot(monkeypatch):
    """根 conftest 让目录查询读测试目录数据；本文件换回出厂快照。模块导入早于任何替换，``factory_snapshot`` 是原函数。"""
    monkeypatch.setattr(catalog, "factory_snapshot", factory_snapshot)
    set_catalog_today(monkeypatch, datetime.fromisoformat(factory_snapshot().dataset_version).date())


def test_snapshot_passes_build_side_check():
    manifest = arcreel_catalog_data.read_manifest_bytes()
    data = arcreel_catalog_data.read_catalog_bytes()

    assert check_catalog_files(manifest, data) == []
    assert catalog.factory_snapshot().dataset_version == json.loads(manifest)["dataset_version"]


def test_explicit_snapshot_directory_overrides_package(tmp_path: Path):
    data = b'{"dataset_version":"2099-01-01T00:00:00Z","entries":[],"builtin_providers":{}}'
    (tmp_path / CATALOG_FILENAME).write_bytes(data)
    (tmp_path / MANIFEST_FILENAME).write_text(json.dumps(make_manifest(data)), encoding="utf-8")

    with catalog.bind_catalog_runtime(catalog.CatalogRuntime(snapshot_dir=tmp_path)):
        assert catalog.factory_snapshot().dataset_version == "2099-01-01T00:00:00Z"


def test_newer_sync_replaces_provider_listings_but_retains_entries():
    snapshot = factory_snapshot()
    synced = replace(snapshot, dataset_version="2099-01-01T00:00:00Z", builtin_providers={}, entries=())

    merged = merge_official(snapshot, synced)

    assert merged.builtin_providers == {}
    assert merged.entries == snapshot.entries


async def test_official_sync_and_startup_reject_dataset_missing_registered_provider(db_factory):
    raw_catalog = json.loads(arcreel_catalog_data.read_catalog_bytes())
    raw_catalog["dataset_version"] = "2099-01-01T00:00:00Z"
    raw_catalog["builtin_providers"].pop("agnes")
    incomplete = json.dumps(raw_catalog, ensure_ascii=False).encode()
    manifest = json.dumps(make_manifest(incomplete)).encode()

    with capture_http() as http:
        http.get(official_sync.MANIFEST_URL).respond(200, content=manifest)
        http.get(official_sync.CATALOG_URL).respond(200, content=incomplete)
        with catalog.bind_catalog_runtime(), official_sync.bind_official_sync_state():
            async with httpx2.AsyncClient() as client:
                await official_sync.sync_once(db_factory, http_client=lambda: client)
            assert catalog.synced_data() is None
            assert "agnes" in catalog.official_data().builtin_providers
            assert "agnes" in (official_sync.sync_status().last_error or "")

    async with db_factory() as session:
        await session.merge(CatalogOfficialSync(id=1, dataset_version="2099-01-01T00:00:00Z", catalog=incomplete))
        await session.commit()
    with catalog.bind_catalog_runtime(), official_sync.bind_official_sync_state():
        async with db_factory() as session:
            await official_sync.load_synced_data(session)
        assert catalog.synced_data() is None
        assert "agnes" in catalog.official_data().builtin_providers


def test_snapshot_lists_exactly_the_registry_providers():
    assert set(catalog.factory_snapshot().builtin_providers) == set(PROVIDER_REGISTRY)


@pytest.mark.parametrize("provider_id", list(PROVIDER_REGISTRY))
def test_every_listed_model_resolves_to_an_entry(provider_id: str):
    snapshot = catalog.factory_snapshot()
    listing = snapshot.builtin_providers[provider_id]
    models = catalog.list_models(provider_id)
    assert len(models) == len(listing.models)
    # 同一个 API 名可同时提供图像与视频模型，目录键也可能保留旧别名。
    resolved = {
        (model.api_model_name or key, model.media_type): catalog.provider_model_entry(
            provider_id, key, model.media_type
        )
        for key, model in models.items()
    }
    for listed in listing.models:
        entry = snapshot.entry_of(listed)
        assert entry is not None
        assert resolved[listed.api_model_name, entry.media_type] == entry


@pytest.mark.parametrize("provider_id", list(PROVIDER_REGISTRY))
def test_every_listed_media_type_has_a_call_channel(provider_id: str):
    for media_type in catalog.provider_media_types(provider_id):
        assert get_provider_spec(provider_id, media_type).provider_id == provider_id


def test_every_listed_model_with_a_price_table_is_priceable():
    data = catalog.factory_snapshot()
    unpriceable = [
        f"{provider_id}/{model.api_model_name}"
        for provider_id, listing in data.builtin_providers.items()
        for model in listing.models
        if (entry := data.entry_of(model)) is not None and entry.price is not None and not entry.price.is_priceable
    ]
    assert unpriceable == []


def test_every_entry_survives_a_user_copy_round_trip():
    for entry in catalog.factory_snapshot().entries:
        assert parse_entry(dump_entry(entry)) == entry, entry.key


def test_new_catalog_runtime_reloads_snapshot_and_index():
    before = catalog.factory_snapshot()
    provider_id = next(pid for pid in PROVIDER_REGISTRY if catalog.list_models(pid))
    models = catalog.list_models(provider_id)

    with catalog.bind_catalog_runtime():
        assert catalog.factory_snapshot() is not before
        assert catalog.list_models(provider_id) == models


async def test_every_recommended_model_is_callable_and_assembles(db_factory, tmp_path: Path):
    credentials = tmp_path / "vertex.json"
    credentials.write_text('{"project_id": "factory-project"}', encoding="utf-8")
    async with db_factory() as session:
        config = ConfigService(session)
        for provider_id in PROVIDER_REGISTRY:
            for key, value in (
                ("api_key", "test-key"),
                ("access_key", "ak-test"),
                ("secret_key", "sk-test"),
                ("credentials_path", str(credentials)),
                ("gcs_bucket", "factory-bucket"),
            ):
                await config.set_provider_config(provider_id, key, value)
        await session.commit()

    resolver = ConfigResolver(db_factory)
    checked = 0
    with captured_vertex_credentials() as load:
        load.return_value.token = "test-token"
        load.return_value.valid = True
        load.return_value.quota_project_id = None
        for provider_id in sorted(PROVIDER_REGISTRY):
            for media_type in catalog.provider_media_types(provider_id):
                model = catalog.default_model(provider_id, media_type)
                if model is None:
                    continue
                catalog.callable_model_view(provider_id, model, media_type, submitted=False)
                spec = builtin_model_spec(provider_id, media_type, model)
                loaded = await load_builtin_config(resolver, provider_id, None)
                if media_type == "text":
                    backend = build_builtin_text(
                        loaded, model, spec.provider_id, spec.registry_backend, endpoint=spec.endpoint
                    )
                elif media_type == "audio":
                    backend = build_builtin_audio(loaded, model, spec.provider_id, spec.registry_backend)
                elif media_type == "image":
                    model_info = catalog.get_model(provider_id, model, media_type="image")
                    backend = build_builtin_image(
                        loaded,
                        model,
                        spec.provider_id,
                        spec.registry_backend,
                        api_model_name=model_info.api_model_name if model_info is not None else None,
                    )
                else:
                    backend = build_builtin_video(
                        loaded, model, spec.provider_id, spec.registry_backend, declarative_definition(spec)
                    )
                assert backend.model == model
                checked += 1

    assert checked > 0
