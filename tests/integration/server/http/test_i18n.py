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
