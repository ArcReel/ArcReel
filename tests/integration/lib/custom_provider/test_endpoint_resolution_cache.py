"""Regression tests for bulk EndpointSpec resolution, read-only caching, invalidation, and SQL bounds."""

import copy
import json
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import delete, event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from lib.catalog import query as catalog
from lib.custom_provider import make_endpoint_key
from lib.custom_provider.endpoint_resolution import (
    derive_mirror_columns,
    resolve_endpoint_media_types_bulk,
    resolve_endpoint_spec,
    resolve_endpoint_specs_bulk,
)
from lib.db import get_async_session
from lib.db.base import Base
from lib.db.models.custom_endpoint import CustomEndpoint
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.project.project_manager import ProjectManager
from server.http.auth import CurrentUserInfo, get_current_user
from server.routers.providers import custom_providers as custom_providers_router
from server.routers.providers import provider_models as provider_models_router
from server.routers.system import system_config as system_config_router
from tests.factories import comfyui_endpoint_definition, custom_endpoint_definition, image_endpoint_definition
from tests.fakes import use_project_manager


async def _create_endpoint(session: AsyncSession, definition: dict) -> CustomEndpoint:
    mirror = derive_mirror_columns(definition)
    return await CustomEndpointRepository(session).create(
        definition=definition,
        kind=mirror.kind,
        schema_version=mirror.schema_version,
        media_type=mirror.media_type,
        display_name=mirror.display_name,
    )


async def test_cached_endpoint_spec_definition_is_readonly_and_json_compatible(session_factory):
    async with session_factory() as db:
        row = await _create_endpoint(db, comfyui_endpoint_definition())
        await db.commit()
        key = make_endpoint_key(row.id)

    async with session_factory() as db:
        specs = await resolve_endpoint_specs_bulk(db, [key])
        spec = specs[key]
        assert spec.definition is not None
        assert isinstance(spec.definition, dict)
        assert isinstance(spec.definition["bindings"]["prompt"], list)
        assert json.loads(json.dumps(spec.definition))["kind"] == "comfyui"

        with pytest.raises(TypeError, match="read-only"):
            spec.definition["kind"] = "mutated"  # type: ignore[index]
        with pytest.raises(TypeError, match="read-only"):
            spec.definition["bindings"]["prompt"].append("x")

        copied = copy.deepcopy(spec.definition)
        assert type(copied) is dict
        copied["kind"] = "mutated"
        assert spec.definition["kind"] == "comfyui"

        specs_again = await resolve_endpoint_specs_bulk(db, [key])
        assert specs_again[key] is spec


async def test_endpoint_spec_cache_invalidation_on_update_delete_and_uncommitted_isolation(concurrent_session_factory):
    v1 = custom_endpoint_definition(meta={"name": "Endpoint V1", "author": "ArcReel", "version": "0.1.0"})
    v2 = custom_endpoint_definition(meta={"name": "Endpoint V2", "author": "ArcReel", "version": "0.2.0"})
    v3 = custom_endpoint_definition(meta={"name": "Endpoint V3", "author": "ArcReel", "version": "0.3.0"})

    async with concurrent_session_factory() as db:
        row = await _create_endpoint(db, v1)
        await db.commit()
        eid = row.id
        key = make_endpoint_key(eid)

    async with concurrent_session_factory() as db:
        first = (await resolve_endpoint_specs_bulk(db, [key]))[key]
        assert first.display_name == "Endpoint V1"

    # Uncommitted update is visible inside the writing session, isolated from others, and reverted on rollback.
    async with concurrent_session_factory() as writer, concurrent_session_factory() as reader:
        mirror = derive_mirror_columns(v2)
        await CustomEndpointRepository(writer).update(
            eid,
            definition=v2,
            kind=mirror.kind,
            schema_version=mirror.schema_version,
            media_type=mirror.media_type,
            display_name=mirror.display_name,
        )
        writer_spec = (await resolve_endpoint_specs_bulk(writer, [key]))[key]
        reader_spec = (await resolve_endpoint_specs_bulk(reader, [key]))[key]
        assert writer_spec.display_name == "Endpoint V2"
        assert reader_spec.display_name == "Endpoint V1"
        await writer.rollback()

    async with concurrent_session_factory() as db:
        assert (await resolve_endpoint_specs_bulk(db, [key]))[key].display_name == "Endpoint V1"

    # Committed update immediately invalidates cache.
    async with concurrent_session_factory() as db:
        mirror = derive_mirror_columns(v3)
        await CustomEndpointRepository(db).update(
            eid,
            definition=v3,
            kind=mirror.kind,
            schema_version=mirror.schema_version,
            media_type=mirror.media_type,
            display_name=mirror.display_name,
        )
        await db.commit()

    async with concurrent_session_factory() as db:
        updated = (await resolve_endpoint_specs_bulk(db, [key]))[key]
        assert updated.display_name == "Endpoint V3"

    # Raw SQL delete (bypassing repository) is also detected immediately via PK verification.
    async with concurrent_session_factory() as db:
        await db.execute(delete(CustomEndpoint).where(CustomEndpoint.id == eid))
        await db.commit()

    async with concurrent_session_factory() as db:
        assert await resolve_endpoint_specs_bulk(db, [key]) == {}
        with pytest.raises(ValueError, match="unknown endpoint"):
            await resolve_endpoint_spec(key, CustomEndpointRepository(db).get)


async def test_endpoint_spec_cache_isolated_across_engines(tmp_path):
    engine_a = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/a.sqlite")
    engine_b = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/b.sqlite")
    try:
        for eng in (engine_a, engine_b):
            async with eng.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
        sf_a = async_sessionmaker(engine_a, expire_on_commit=False)
        sf_b = async_sessionmaker(engine_b, expire_on_commit=False)

        def_a = custom_endpoint_definition(meta={"name": "Engine A Video", "author": "ArcReel", "version": "0.1.0"})
        def_b = image_endpoint_definition(meta={"name": "Engine B Image", "author": "ArcReel", "version": "0.1.0"})

        async with sf_a() as sa, sf_b() as sb:
            row_a = await _create_endpoint(sa, def_a)
            row_b = await _create_endpoint(sb, def_b)
            await sa.commit()
            await sb.commit()
            assert row_a.id == row_b.id == 1

        key = make_endpoint_key(1)
        async with sf_a() as sa, sf_b() as sb:
            spec_a = (await resolve_endpoint_specs_bulk(sa, [key]))[key]
            spec_b = (await resolve_endpoint_specs_bulk(sb, [key]))[key]
            assert spec_a.display_name == "Engine A Video"
            assert spec_a.media_type == "video"
            assert spec_b.display_name == "Engine B Image"
            assert spec_b.media_type == "image"
    finally:
        await engine_a.dispose()
        await engine_b.dispose()


async def test_bulk_endpoint_resolution_and_routes_avoid_n_plus_1_queries(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/scale.sqlite")
    sql_count = [0]

    def _on_sql(*_args) -> None:
        sql_count[0] += 1

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sf = async_sessionmaker(engine, expire_on_commit=False)

        async with sf() as db:
            await CredentialRepository(db).create(provider="openai", name="default", api_key="sk-test")
            await CredentialRepository(db).create(provider="dashscope", name="default", api_key="sk-test")
            ep_keys: list[str] = []
            for idx in range(30):
                defn = (
                    image_endpoint_definition(meta={"name": f"Img {idx}", "author": "ArcReel", "version": "0.1.0"})
                    if idx % 2 == 0
                    else custom_endpoint_definition(
                        meta={"name": f"Vid {idx}", "author": "ArcReel", "version": "0.1.0"}
                    )
                )
                row = await _create_endpoint(db, defn)
                ep_keys.append(make_endpoint_key(row.id))

            cp_repo = CustomProviderRepository(db)
            for p_idx in range(8):
                models = [
                    {
                        "model_id": f"m-{p_idx}-{m_idx}",
                        "display_name": f"Model {p_idx}-{m_idx}",
                        "endpoint": ep_keys[(p_idx * 15 + m_idx) % len(ep_keys)],
                        "is_default": m_idx == 0,
                        "is_enabled": True,
                    }
                    for m_idx in range(15)
                ]
                await cp_repo.create_provider(
                    display_name=f"Provider {p_idx}",
                    discovery_format="openai",
                    base_url=f"https://p{p_idx}.example.com",
                    api_key="sk-custom",
                    models=models,
                )
            await db.commit()

        event.listen(engine.sync_engine, "before_cursor_execute", _on_sql)

        async with sf() as db:
            sql_count[0] = 0
            media_types = await resolve_endpoint_media_types_bulk(db, ep_keys * 4)
            assert len(media_types) == 30
            assert sql_count[0] == 1

            sql_count[0] = 0
            specs_cold = await resolve_endpoint_specs_bulk(db, ep_keys * 4)
            assert len(specs_cold) == 30
            assert sql_count[0] == 1

            sql_count[0] = 0
            specs_warm = await resolve_endpoint_specs_bulk(db, ep_keys * 4)
            assert specs_warm == specs_cold
            assert sql_count[0] == 1

        projects_dir = tmp_path / "projects"
        projects_dir.mkdir()
        use_project_manager(monkeypatch, ProjectManager(projects_dir))
        app = FastAPI()
        app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="test", role="admin")

        async def _override_session() -> AsyncIterator[AsyncSession]:
            async with sf() as session:
                yield session

        app.dependency_overrides[get_async_session] = _override_session
        app.include_router(system_config_router.router, prefix="/api/v1")
        app.include_router(provider_models_router.router, prefix="/api/v1")
        app.include_router(custom_providers_router.router, prefix="/api/v1")

        openai_model_id = next(iter(catalog.list_models("openai")))
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for url, max_sql in [
                ("/api/v1/system/config/model-candidates", 12),
                ("/api/v1/system/config", 10),
                (f"/api/v1/providers/openai/models/{openai_model_id}", 10),
                ("/api/v1/custom-providers", 5),
            ]:
                sql_count[0] = 0
                resp = await client.get(url)
                assert resp.status_code == 200, f"{url} failed: {resp.text[:200]}"
                assert sql_count[0] <= max_sql, f"{url} ran {sql_count[0]} SQL queries (expected <= {max_sql})"
    finally:
        if event.contains(engine.sync_engine, "before_cursor_execute", _on_sql):
            event.remove(engine.sync_engine, "before_cursor_execute", _on_sql)
        await engine.dispose()
