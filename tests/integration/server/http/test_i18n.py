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
        assert response.json()["builtin"] != _("deleted_provider_display_name", locale="en")
    finally:
        await engine.dispose()


async def test_display_names_cache_hits_zero_sql_and_invalidates_immediately_on_mutations(db_engine, db_factory):
    """Per-engine per-locale cache serves warm reads with 0 SQL and invalidates immediately on mutations."""
    from datetime import UTC, datetime

    from sqlalchemy import event

    from lib.backends.providers import CallPurpose, CallStatus
    from lib.db.models.api_call import ApiCall
    from lib.db.repositories.agent_repo import AgentRepository
    from lib.db.repositories.custom_provider_repo import CustomProviderRepository
    from lib.db.repositories.display_names import display_names_epoch, load_display_names
    from lib.i18n.display_names import agent_provider_id

    sql_count = 0

    def _count_sql(*_args) -> None:
        nonlocal sql_count
        sql_count += 1

    event.listen(db_engine.sync_engine, "before_cursor_execute", _count_sql)
    try:
        async with db_factory() as s:
            cp = await CustomProviderRepository(s).create_provider(
                display_name="Studio Alpha",
                discovery_format="openai",
                base_url="https://example.com",
                api_key="k",
                models=[{"model_id": "m1", "display_name": "Alpha Model 1", "endpoint": "openai_chat"}],
            )
            agent = await AgentRepository(s).create(display_name="Direct Claude A")
            provider_tag = cp.provider_id
            agent_tag = agent_provider_id(agent.id)
            s.add(
                ApiCall(
                    project_name="demo",
                    call_type="text",
                    model="claude-sonnet-4-6",
                    provider=agent_tag,
                    status=CallStatus.SUCCESS,
                    purpose=CallPurpose.ASSISTANT_SESSION,
                    started_at=datetime(2026, 3, 1, 12, 0, tzinfo=UTC),
                )
            )
            await s.commit()

        # Cold load populates cache
        sql_count = 0
        async with db_factory() as s:
            zh_names = await load_display_names(s, "zh")
        assert sql_count > 0
        assert zh_names.provider(provider_tag) == "Studio Alpha"
        assert zh_names.model("m1", provider_id=provider_tag) == "Alpha Model 1"
        assert zh_names.provider(agent_tag) == "Direct Claude A"

        # Warm load hits cache with 0 SQL
        sql_count = 0
        async with db_factory() as s:
            zh_cached = await load_display_names(s, "zh")
        assert sql_count == 0
        assert zh_cached is zh_names

        # Different locale populates separately and caches independently
        sql_count = 0
        async with db_factory() as s:
            en_names = await load_display_names(s, "en")
        assert sql_count > 0
        assert en_names.deleted_provider != zh_names.deleted_provider
        sql_count = 0
        async with db_factory() as s:
            assert await load_display_names(s, "en") is en_names
        assert sql_count == 0

        # Renaming custom provider + replacing model immediately invalidates cache after commit
        epoch_before = display_names_epoch()
        async with db_factory() as s:
            repo = CustomProviderRepository(s)
            await repo.update_provider(cp.id, display_name="Studio Beta")
            await repo.replace_models(
                cp.id, [{"model_id": "m1", "display_name": "Beta Model 1", "endpoint": "openai_chat"}]
            )
            # Inside the uncommitted mutating session, caller sees new names immediately without poisoning cache
            in_tx_names = await load_display_names(s, "zh")
            assert in_tx_names.provider(provider_tag) == "Studio Beta"
            assert in_tx_names.model("m1", provider_id=provider_tag) == "Beta Model 1"
            await s.commit()
        assert display_names_epoch() > epoch_before

        async with db_factory() as s:
            refreshed = await load_display_names(s, "zh")
        assert refreshed.provider(provider_tag) == "Studio Beta"
        assert refreshed.model("m1", provider_id=provider_tag) == "Beta Model 1"

        # Rollback must not bump epoch or leak uncommitted rename
        epoch_before_rb = display_names_epoch()
        async with db_factory() as s:
            await CustomProviderRepository(s).update_provider(cp.id, display_name="Ghost Name")
            await s.flush()
            await s.rollback()
        assert display_names_epoch() == epoch_before_rb
        async with db_factory() as s:
            assert (await load_display_names(s, "zh")).provider(provider_tag) == "Studio Beta"

        # Renaming then deleting Agent (which backfills api_calls.provider_display_name) reflects immediately
        async with db_factory() as s:
            await AgentRepository(s).update(agent.id, display_name="Renamed Claude")
            await s.commit()
        async with db_factory() as s:
            assert (await load_display_names(s, "zh")).provider(agent_tag) == "Renamed Claude"

        async with db_factory() as s:
            assert await AgentRepository(s).delete(agent.id) is True
            await s.commit()
        async with db_factory() as s:
            assert (await load_display_names(s, "zh")).provider(agent_tag) == "Renamed Claude"
    finally:
        event.remove(db_engine.sync_engine, "before_cursor_execute", _count_sql)
