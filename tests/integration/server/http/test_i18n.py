"""请求级显示名目录：路由依赖加载失败时退回内置名称，不改变路由自身的响应。"""

from collections.abc import AsyncIterator

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from lib.db import get_async_session
from lib.i18n import _
from server.http.i18n import DisplayNamesCatalog


async def test_catalog_query_failure_falls_back_to_builtin_names(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/missing/db.sqlite")
    sessions = async_sessionmaker(engine)

    async def _unavailable_session() -> AsyncIterator[AsyncSession]:
        async with sessions() as session:
            yield session

    app = FastAPI()
    app.dependency_overrides[get_async_session] = _unavailable_session

    @app.get("/names")
    async def _names(names: DisplayNamesCatalog) -> dict[str, str]:
        return {"builtin": names.provider("gemini-aistudio"), "custom": names.provider("custom-1")}

    try:
        response = TestClient(app).get("/names", headers={"Accept-Language": "en"})

        assert response.status_code == 200
        assert response.json()["custom"] == _("deleted_provider_display_name", locale="en")
        assert response.json()["builtin"] == _("provider_name_gemini-aistudio", locale="en")
    finally:
        await engine.dispose()


async def test_display_names_follow_autoflush_and_rollback(session_factory):
    from lib.db.repositories.custom_provider_repo import CustomProviderRepository
    from lib.db.repositories.display_names import load_display_names

    async with session_factory() as db:
        provider = await CustomProviderRepository(db).create_provider(
            display_name="Studio Alpha", discovery_format="openai", base_url="https://example.com", api_key="k"
        )
        await db.commit()
        tag = provider.provider_id
        assert (await load_display_names(db, "zh")).provider(tag) == "Studio Alpha"
        provider.display_name = "Uncommitted"
        assert (await load_display_names(db, "zh")).provider(tag) == "Uncommitted"
        await db.rollback()

    async with session_factory() as db:
        assert (await load_display_names(db, "zh")).provider(tag) == "Studio Alpha"


async def test_display_names_use_latest_historical_label_per_deleted_agent(session_factory):
    from lib.db.base import utc_now
    from lib.db.models.api_call import ApiCall
    from lib.db.repositories.display_names import load_display_names, provider_display_names

    async with session_factory() as db:
        for tag, name in [("agent-1", "Old"), ("agent-2", "Other"), ("agent-1", "Latest"), ("agent-1", None)]:
            db.add(ApiCall(provider=tag, provider_display_name=name, call_type="text", model="m", started_at=utc_now()))
        names = await load_display_names(db, "zh")
        assert names.provider("agent-1") == "Latest"
        assert names.provider("agent-2") == "Other"
        assert await provider_display_names(db, {"agent-1"}) == {"agent-1": "Latest"}


async def test_display_names_cache_hit_invalidation_and_engine_isolation(tmp_path):
    from sqlalchemy import event

    from lib.db.base import Base
    from lib.db.repositories.agent_repo import AgentRepository
    from lib.db.repositories.custom_provider_repo import CustomProviderRepository
    from lib.db.repositories.display_names import load_display_names

    engine_a = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/names_a.sqlite")
    engine_b = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/names_b.sqlite")
    sql_a = [0]

    def _count_a(*_args) -> None:
        sql_a[0] += 1

    try:
        for eng in (engine_a, engine_b):
            async with eng.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
        sf_a = async_sessionmaker(engine_a, expire_on_commit=False)
        sf_b = async_sessionmaker(engine_b, expire_on_commit=False)

        async with sf_a() as db_a, sf_b() as db_b:
            p_a = await CustomProviderRepository(db_a).create_provider(
                display_name="Alpha Studio",
                discovery_format="openai",
                base_url="https://a.example.com",
                api_key="k",
                models=[{"model_id": "m1", "display_name": "Alpha Model", "endpoint": "openai-chat"}],
            )
            p_b = await CustomProviderRepository(db_b).create_provider(
                display_name="Beta Studio",
                discovery_format="openai",
                base_url="https://b.example.com",
                api_key="k",
            )
            agent_a = await AgentRepository(db_a).create(
                display_name="Agent One", engine_kind="claude_code", source_kind="oauth"
            )
            await db_a.commit()
            await db_b.commit()
            assert p_a.provider_id == p_b.provider_id == "custom-1"
            agent_tag = f"agent-{agent_a.id}"

        event.listen(engine_a.sync_engine, "before_cursor_execute", _count_a)

        # Cold load populates cache; warm load hits cache with 0 SQL and returns immutable mappings.
        async with sf_a() as db_a:
            sql_a[0] = 0
            first = await load_display_names(db_a, "zh")
            assert first.provider("custom-1") == "Alpha Studio"
            assert first.model("m1", provider_id="custom-1") == "Alpha Model"
            assert first.provider(agent_tag) == "Agent One"
            assert sql_a[0] > 0

        async with sf_a() as db_a:
            sql_a[0] = 0
            second = await load_display_names(db_a, "zh")
            assert second is first
            assert sql_a[0] == 0

        # Independent engine does not see engine_a's cached display names.
        async with sf_b() as db_b:
            names_b = await load_display_names(db_b, "zh")
            assert names_b.provider("custom-1") == "Beta Studio"

        # Updating a custom provider or agent invalidates engine_a's cache immediately on commit.
        async with sf_a() as db_a:
            await CustomProviderRepository(db_a).update_provider(1, display_name="Alpha Renamed")
            await AgentRepository(db_a).update(agent_a.id, display_name="Agent Renamed")
            await db_a.commit()

        async with sf_a() as db_a:
            refreshed = await load_display_names(db_a, "zh")
            assert refreshed.provider("custom-1") == "Alpha Renamed"
            assert refreshed.provider(agent_tag) == "Agent Renamed"

        # Deleting provider invalidates immediately on commit.
        async with sf_a() as db_a:
            await CustomProviderRepository(db_a).delete_provider(1)
            await db_a.commit()

        async with sf_a() as db_a:
            after_delete = await load_display_names(db_a, "zh")
            assert after_delete.provider("custom-1") == _("deleted_provider_display_name", locale="zh")
    finally:
        if event.contains(engine_a.sync_engine, "before_cursor_execute", _count_a):
            event.remove(engine_a.sync_engine, "before_cursor_execute", _count_a)
        await engine_a.dispose()
        await engine_b.dispose()
