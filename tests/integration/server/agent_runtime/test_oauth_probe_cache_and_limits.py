"""Integration tests for OAuth probe caching, invalidation, and parallel /limits."""

import asyncio
import sys
from pathlib import Path

import pytest

from lib.db.repositories.agent_repo import AgentRepository
from lib.project.project_manager import ProjectManager
from server.agent_runtime.cli_manager import CliLifecycleManager
from server.agent_runtime.driver import AccountLimitWindow, DriverRegistry, EngineAuthProbe, EngineConnectionError
from server.agent_runtime.event_log import EventLogStore
from server.agent_runtime.fake_driver import FakeEngineDriver
from server.agent_runtime.service import AssistantService
from server.agent_runtime.session_store import SessionMetaStore
from server.routers.agent import agent_cli, agent_config
from tests.fakes import bind_session_factory
from tests.integration.server.routers.router_app_support import async_router_client, build_router_app


def _make_service(tmp_path: Path, driver: FakeEngineDriver, db_factory) -> AssistantService:
    data_root = tmp_path / "data"
    (data_root / "projects").mkdir(parents=True, exist_ok=True)
    ProjectManager(data_root).create_project("demo")
    return AssistantService(
        project_root=data_root / "projects",
        data_root=data_root,
        meta_store=SessionMetaStore(session_factory=db_factory),
        event_log_store=EventLogStore(session_factory=db_factory),
        drivers=DriverRegistry({driver.engine_kind: driver}),
    )


async def _wait_idle(service: AssistantService, session_id: str) -> None:
    if (await service.session_manager.get_status(session_id)) != "running":
        return
    async with asyncio.timeout(5), service.session_manager.stream_messages(session_id) as stream:
        if (await service.session_manager.get_status(session_id)) != "running":
            return
        async for event in stream:
            if (
                getattr(event, "message", None)
                and event.message.get("type") == "runtime_status"
                and event.message.get("status") != "running"
            ):
                return


@pytest.mark.asyncio
async def test_repeated_oauth_opens_resumes_and_offline_switches_hit_probe_cache(
    tmp_path: Path, file_db_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    bind_session_factory(monkeypatch, file_db_factory)
    probe_calls = 0

    class CountingDriver(FakeEngineDriver):
        async def probe_auth(self, *, cli_path: str | None = None, state_dir: str | None = None) -> EngineAuthProbe:
            nonlocal probe_calls
            probe_calls += 1
            return await super().probe_auth(cli_path=cli_path, state_dir=state_dir)

    driver = CountingDriver(engine_kind="claude_code")
    service = _make_service(tmp_path, driver, file_db_factory)
    try:
        async with file_db_factory() as db:
            conn = await AgentRepository(db).create(
                display_name="Claude Sub",
                source_kind="oauth",
                billing_mode="subscription",
                engine_kind="claude_code",
                account_ref=driver.current_account_ref,
            )
            await db.commit()
            agent_id = conn.id

        # 3 fresh session opens + 1 cold resume + 1 offline config switch -> only 1 probe_auth call.
        sids: list[str] = []
        for idx in range(3):
            res = await service.send_or_create("demo", f"turn-{idx}", agent_id_provided=True, agent_id=agent_id)
            sid = res["session_id"]
            sids.append(sid)
            await _wait_idle(service, sid)
            await service.session_manager.close_session(sid, reason="close for next test")

        # Cold resume of first session
        await service.send_or_create("demo", "resume-turn", session_id=sids[0])
        await _wait_idle(service, sids[0])
        await service.session_manager.close_session(sids[0], reason="offline config switch")

        # Offline config switch on non-resident session
        await service.update_session_config("demo", sids[0], reasoning_effort_provided=True, reasoning_effort="high")

        assert probe_calls == 1
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_concurrent_oauth_opens_deduplicate_probe_single_flight(
    tmp_path: Path, file_db_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    bind_session_factory(monkeypatch, file_db_factory)
    probe_calls = 0
    probe_started = asyncio.Event()
    probe_release = asyncio.Event()

    class SlowProbeDriver(FakeEngineDriver):
        async def probe_auth(self, *, cli_path: str | None = None, state_dir: str | None = None) -> EngineAuthProbe:
            nonlocal probe_calls
            probe_calls += 1
            probe_started.set()
            await probe_release.wait()
            return await super().probe_auth(cli_path=cli_path, state_dir=state_dir)

    driver = SlowProbeDriver(engine_kind="claude_code")
    service = _make_service(tmp_path, driver, file_db_factory)
    try:
        async with file_db_factory() as db:
            conn = await AgentRepository(db).create(
                display_name="Claude Sub",
                source_kind="oauth",
                billing_mode="subscription",
                engine_kind="claude_code",
                account_ref=driver.current_account_ref,
            )
            await db.commit()
            agent_id = conn.id

        async def open_one(i: int) -> str:
            res = await service.send_or_create("demo", f"hello-{i}", agent_id_provided=True, agent_id=agent_id)
            return res["session_id"]

        tasks = [asyncio.create_task(open_one(i)) for i in range(4)]
        await asyncio.wait_for(probe_started.wait(), timeout=3)
        # Let all 4 tasks hit the single-flight slot before releasing.
        await asyncio.sleep(0.02)
        probe_release.set()
        sids = await asyncio.gather(*tasks)
        for sid in sids:
            await _wait_idle(service, sid)
        assert probe_calls == 1
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_router_cache_invalidation_and_fresh_oauth_probe(
    db_factory, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bind_session_factory(monkeypatch, db_factory)
    probe_calls = 0

    class CountingDriver(FakeEngineDriver):
        async def probe_auth(self, *, cli_path: str | None = None, state_dir: str | None = None) -> EngineAuthProbe:
            nonlocal probe_calls
            probe_calls += 1
            return await super().probe_auth(cli_path=cli_path, state_dir=state_dir)

    driver = CountingDriver(engine_kind="claude_code", current_account_ref="acct-v1", current_account_label="v1")
    registry = DriverRegistry({"claude_code": driver})
    cli_manager = CliLifecycleManager(data_root=tmp_path)

    app = build_router_app(agent_config.router, session_factory=db_factory, commit_session=True)
    app.include_router(agent_cli.router, prefix="/api/v1")
    app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    app.dependency_overrides[agent_cli.get_cli_manager] = lambda: cli_manager

    async with async_router_client(app) as client:
        # 1. Explicit GET /oauth/probe always runs fresh and populates the cache.
        r1 = await client.get("/api/v1/agent/oauth/probe", params={"engine_kind": "claude_code"})
        assert r1.status_code == 200
        assert r1.json()["account_ref"] == "acct-v1"
        assert probe_calls == 1

        # 2. Creating an OAuth agent right after /oauth/probe reuses the warm cache.
        created = await client.post(
            "/api/v1/agent/agents",
            json={"source_kind": "oauth", "engine_kind": "claude_code"},
        )
        assert created.status_code == 201
        agent_id = created.json()["id"]
        assert created.json()["account_ref"] == "acct-v1"
        assert probe_calls == 1

        # 3. Explicit GET /oauth/probe bypasses warm cache and refreshes it.
        driver.current_account_ref = "acct-v2"
        r2 = await client.get("/api/v1/agent/oauth/probe", params={"engine_kind": "claude_code"})
        assert r2.status_code == 200
        assert r2.json()["account_ref"] == "acct-v2"
        assert probe_calls == 2

        # 4. OAuth login invalidates the cache.
        login = await client.post("/api/v1/agent/oauth/login", json={"engine_kind": "claude_code"})
        assert login.status_code == 200
        driver.current_account_ref = "acct-v3"
        from server.agent_runtime.auth_probe_cache import probe_driver_auth

        assert (await probe_driver_auth(registry, driver)).account_ref == "acct-v3"
        assert probe_calls == 3

        # 5. Agent PATCH invalidates the cache.
        patch = await client.patch(f"/api/v1/agent/agents/{agent_id}", json={"display_name": "Updated Sub"})
        assert patch.status_code == 200
        driver.current_account_ref = "acct-v4"
        assert (await probe_driver_auth(registry, driver)).account_ref == "acct-v4"
        assert probe_calls == 4

        # 6. Explicit CLI path update invalidates the cache.
        put_path = await client.put("/api/v1/agent/cli/claude_code/path", json={"cli_path": sys.executable})
        assert put_path.status_code == 200
        driver.current_account_ref = "acct-v5"
        assert (await probe_driver_auth(registry, driver, cli_path=sys.executable)).account_ref == "acct-v5"
        assert probe_calls == 5

        # 7. Agent DELETE invalidates the cache.
        deleted = await client.delete(f"/api/v1/agent/agents/{agent_id}")
        assert deleted.status_code == 204
        driver.current_account_ref = "acct-v6"
        assert (await probe_driver_auth(registry, driver, cli_path=sys.executable)).account_ref == "acct-v6"
        assert probe_calls == 6


@pytest.mark.asyncio
async def test_get_all_limits_runs_in_parallel_preserving_order_and_isolating_errors(
    db_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    bind_session_factory(monkeypatch, db_factory)

    entered = 0
    all_entered = asyncio.Event()

    class BarrierLimitsDriver(FakeEngineDriver):
        def __init__(self, *, engine_kind: str, should_fail: bool = False, **kwargs) -> None:
            super().__init__(engine_kind=engine_kind, **kwargs)
            self._should_fail = should_fail

        async def get_account_limits(
            self,
            *,
            account_ref: str | None = None,
            cli_path: str | None = None,
            state_dir: str | None = None,
        ) -> list[AccountLimitWindow]:
            nonlocal entered
            del cli_path, state_dir
            entered += 1
            if entered == 3:
                all_entered.set()
            # Would time out if GET /limits ran connections sequentially.
            await asyncio.wait_for(all_entered.wait(), timeout=2.0)
            if self._should_fail:
                raise EngineConnectionError("disconnected")
            return [
                AccountLimitWindow(
                    window_id=f"{self.engine_kind}-5h",
                    label="5h",
                    utilization_percent=25.0,
                    status="ok",
                    account_ref=account_ref,
                )
            ]

    registry = DriverRegistry(
        {
            "claude_code": BarrierLimitsDriver(engine_kind="claude_code", current_account_ref="acct-claude"),
            "codex": BarrierLimitsDriver(engine_kind="codex", should_fail=True, current_account_ref="acct-codex"),
            "acp": BarrierLimitsDriver(engine_kind="acp", current_account_ref="acct-acp"),
        }
    )

    async with db_factory() as db:
        repo = AgentRepository(db)
        a1 = await repo.create(
            display_name="First Claude",
            source_kind="oauth",
            billing_mode="subscription",
            engine_kind="claude_code",
            account_ref="acct-claude",
        )
        a2 = await repo.create(
            display_name="Second Codex (Failing)",
            source_kind="oauth",
            billing_mode="subscription",
            engine_kind="codex",
            account_ref="acct-codex",
        )
        a3 = await repo.create(
            display_name="Third ACP",
            source_kind="oauth",
            billing_mode="subscription",
            engine_kind="acp",
            account_ref="acct-acp",
        )
        # Non-oauth agent must be excluded cleanly.
        await repo.create(
            display_name="Local ACP",
            source_kind="local_acp",
            billing_mode="subscription",
            engine_kind="acp",
        )
        await db.commit()
        expected_ids = [a1.id, a2.id, a3.id]

    app = build_router_app(agent_config.router, session_factory=db_factory, commit_session=True)
    app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry

    async with async_router_client(app) as client:
        resp = await client.get("/api/v1/agent/limits")
        assert resp.status_code == 200
        accounts = resp.json()["accounts"]

    assert [a["agent_id"] for a in accounts] == expected_ids
    assert [a["engine_kind"] for a in accounts] == ["claude_code", "codex", "acp"]
    assert [w["window_id"] for w in accounts[0]["windows"]] == ["claude_code-5h"]
    # Failing connection is isolated to empty windows without breaking healthy siblings.
    assert accounts[1]["windows"] == []
    assert [w["window_id"] for w in accounts[2]["windows"]] == ["acp-5h"]


@pytest.mark.asyncio
async def test_failed_oauth_probe_is_not_cached_and_recovers_immediately(
    tmp_path: Path, file_db_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    bind_session_factory(monkeypatch, file_db_factory)
    probe_calls = 0

    class RecoveringDriver(FakeEngineDriver):
        async def probe_auth(self, *, cli_path: str | None = None, state_dir: str | None = None) -> EngineAuthProbe:
            nonlocal probe_calls
            probe_calls += 1
            return await super().probe_auth(cli_path=cli_path, state_dir=state_dir)

    driver = RecoveringDriver(engine_kind="claude_code", logged_in=False, current_account_ref="acct-recovered")
    service = _make_service(tmp_path, driver, file_db_factory)
    try:
        async with file_db_factory() as db:
            conn = await AgentRepository(db).create(
                display_name="Recovering Sub",
                source_kind="oauth",
                billing_mode="subscription",
                engine_kind="claude_code",
                account_ref="acct-recovered",
            )
            await db.commit()

        # First probe sees logged_in=False -> returns None, must NOT be cached.
        ref1 = await service.session_manager._lifecycle.resolve_live_account_ref(driver, conn, None)
        assert ref1 is None
        assert probe_calls == 1

        # Once user logs back in, next call retries immediately and succeeds.
        driver.logged_in = True
        ref2 = await service.session_manager._lifecycle.resolve_live_account_ref(driver, conn, None)
        assert ref2 == "acct-recovered"
        assert probe_calls == 2

        # Subsequent call hits cache.
        ref3 = await service.session_manager._lifecycle.resolve_live_account_ref(driver, conn, None)
        assert ref3 == "acct-recovered"
        assert probe_calls == 2
    finally:
        await service.shutdown()
