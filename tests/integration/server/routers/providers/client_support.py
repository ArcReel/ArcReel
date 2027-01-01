from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.db import get_async_session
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
