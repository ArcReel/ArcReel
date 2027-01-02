"""路由集成测试共用的 FastAPI 应用组装与客户端辅助函数。"""

from collections.abc import AsyncGenerator, Generator, Sequence
from contextlib import asynccontextmanager, contextmanager
from typing import Any

import httpx2
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from lib.db import get_async_session
from server.http.error_handlers import register_error_handlers
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.fakes import use_project_manager


def build_router_app(
    *routers: APIRouter,
    session_factory: Any = None,
    public_routers: Sequence[APIRouter] = (),
    prefix: str = "/api/v1",
    auth: bool = True,
    commit_session: bool = False,
) -> FastAPI:
    """组装挂载受保护（及可选公开）路由的测试 FastAPI 应用。"""
    app = FastAPI()
    if session_factory is not None:

        async def _override_session():
            async with session_factory() as session:
                yield session
                if commit_session:
                    await session.commit()

        app.dependency_overrides[get_async_session] = _override_session
    if auth:
        override_auth(app)
    for router in routers:
        app.include_router(router, prefix=prefix, dependencies=AUTH_DEPENDENCIES)
    for router in public_routers:
        app.include_router(router, prefix=prefix)
    register_error_handlers(app)
    return app


def build_router_client(
    *routers: APIRouter,
    monkeypatch: Any = None,
    pm: Any = None,
    session_factory: Any = None,
    public_routers: Sequence[APIRouter] = (),
    prefix: str = "/api/v1",
    auth: bool = True,
    commit_session: bool = False,
    raise_server_exceptions: bool = True,
) -> TestClient:
    """构造同步 ``TestClient``；传入 ``monkeypatch`` 与 ``pm`` 时同步绑定项目管理器。"""
    if pm is not None:
        assert monkeypatch is not None, "monkeypatch is required when binding pm"
        use_project_manager(monkeypatch, pm)
    app = build_router_app(
        *routers,
        session_factory=session_factory,
        public_routers=public_routers,
        prefix=prefix,
        auth=auth,
        commit_session=commit_session,
    )
    return TestClient(app, raise_server_exceptions=raise_server_exceptions)


@contextmanager
def router_test_client(
    *routers: APIRouter,
    session_factory: Any = None,
    public_routers: Sequence[APIRouter] = (),
    prefix: str = "/api/v1",
    auth: bool = True,
    commit_session: bool = False,
    raise_server_exceptions: bool = True,
) -> Generator[TestClient]:
    """作为上下文管理器提供同步 ``TestClient``，供 pytest yield fixture 复用。"""
    with build_router_client(
        *routers,
        session_factory=session_factory,
        public_routers=public_routers,
        prefix=prefix,
        auth=auth,
        commit_session=commit_session,
        raise_server_exceptions=raise_server_exceptions,
    ) as client:
        yield client


@asynccontextmanager
async def async_router_client(app: FastAPI) -> AsyncGenerator[httpx2.AsyncClient]:
    """在内存 ASGI 传输上提供异步 ``httpx2.AsyncClient``。"""
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
        yield client
