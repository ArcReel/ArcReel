from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.agent.session_config import DEFAULT_MODEL_SETTING_KEY
from lib.config.repository import SystemSettingRepository
from lib.db import get_async_session
from lib.db.repositories.agent_repo import AgentRepository
from server.http.error_handlers import register_error_handlers
from server.routers.providers import providers
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth


def builtin_provider_client(db_factory) -> TestClient:
    app = FastAPI()
    register_error_handlers(app)

    async def _override_session():
        async with db_factory() as session:
            yield session

    app.dependency_overrides[get_async_session] = _override_session
    override_auth(app)
    app.include_router(providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return TestClient(app)


@asynccontextmanager
async def concurrent_starter_seed(db_factory, monkeypatch):
    """Replay the empty read just before a competing default committed, keeping the real unique index."""
    async with db_factory() as session:
        repo = AgentRepository(session)
        winner = await repo.create(display_name="winner")
        await repo.set_default(winner.id)
        await SystemSettingRepository(session).set(DEFAULT_MODEL_SETTING_KEY, "saved-model")
        await session.commit()

    with monkeypatch.context() as race:
        race.setattr(AgentRepository, "list_for_user", AsyncMock(return_value=[]))
        yield

    async with db_factory() as session:
        agents = await AgentRepository(session).list_for_user()
        assert [(a.id, a.is_default) for a in agents] == [(winner.id, True)]
        assert await SystemSettingRepository(session).get(DEFAULT_MODEL_SETTING_KEY) == "saved-model"
