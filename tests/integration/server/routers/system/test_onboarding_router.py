"""Onboarding 引导状态路由测试。"""

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient

from lib.config.service import ConfigService
from lib.db import get_async_session
from server.http.auth import CurrentUserInfo, get_current_user
from server.routers.system import onboarding
from tests.auth_deps import AUTH_DEPENDENCIES


def _make_app(session_factory) -> FastAPI:
    app = FastAPI()

    async def override_session():
        async with session_factory() as session:
            yield session
            await session.commit()

    app.dependency_overrides[get_async_session] = override_session
    app.include_router(onboarding.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return app


@pytest_asyncio.fixture
async def onboarding_client(db_factory):
    app = _make_app(db_factory)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest_asyncio.fixture
async def unauth_client(db_factory, monkeypatch):
    """No dependency override → real auth applies → expects 401/403."""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    app = _make_app(db_factory)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.mark.asyncio
async def test_onboarding_status_mark_seen_idempotent_and_isolated_persistence(onboarding_client, db_factory) -> None:
    async with db_factory() as session:
        before = await ConfigService(session).get_all_settings()

    initial = await onboarding_client.get("/api/v1/onboarding/status")
    assert initial.status_code == 200
    assert initial.json() == {"seen": False}

    for _ in range(3):
        marked = await onboarding_client.post("/api/v1/onboarding/seen")
        assert marked.status_code == 200
        assert marked.json() == {"seen": True}

    after_status = await onboarding_client.get("/api/v1/onboarding/status")
    assert after_status.status_code == 200
    assert after_status.json() == {"seen": True}

    async with db_factory() as session:
        after = await ConfigService(session).get_all_settings()
    assert after[onboarding.ONBOARDING_SEEN_KEY] == "true"
    assert set(after) - set(before) == {onboarding.ONBOARDING_SEEN_KEY}
    assert {k: v for k, v in after.items() if k != onboarding.ONBOARDING_SEEN_KEY} == before


@pytest.mark.asyncio
async def test_onboarding_routes_reject_unauthenticated(unauth_client) -> None:
    assert (await unauth_client.get("/api/v1/onboarding/status")).status_code == 401
    assert (await unauth_client.post("/api/v1/onboarding/seen")).status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kwargs", "expected_action"),
    [
        ({"headers": {"Content-Type": "application/json"}}, "closed"),
        ({"json": {"action": "completed"}}, "completed"),
        ({"json": {"action": "skipped"}}, "skipped"),
    ],
)
async def test_onboarding_seen_records_exit_action_once(onboarding_client, kwargs, expected_action) -> None:
    from lib.telemetry.client import telemetry

    telemetry._enabled = True
    telemetry._queue.clear()
    try:
        resp = await onboarding_client.post("/api/v1/onboarding/seen", **kwargs)
        assert resp.status_code == 200
        assert (
            await onboarding_client.post("/api/v1/onboarding/seen", json={"action": "completed"})
        ).status_code == 200
        assert [e["properties"]["exit_action"] for e in telemetry._queue if e["event"] == "onboarding_closed"] == [
            expected_action
        ]
    finally:
        telemetry._queue.clear()
        telemetry._enabled = False
