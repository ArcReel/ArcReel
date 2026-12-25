"""Agent config router tests (OAuth/local ACP direct connections, unified model-options, OAuth, defaults, guards)."""

import asyncio
import json
import logging
import sys
from contextlib import asynccontextmanager

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import inspect
from starlette.requests import ClientDisconnect

from lib.agent.cli_lifecycle import CliPathInvalidError
from lib.config.repository import SystemSettingRepository
from lib.db import get_async_session
from lib.i18n.display_names import agent_provider_id
from lib.market.official_service import OfficialServiceGateway
from lib.telemetry import client as telemetry_client
from lib.telemetry.client import telemetry
from server.agent_runtime.driver import ApprovalRequest, DriverRegistry, EngineAuthProbe, EngineConnectionError
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver
from server.agent_runtime.fake_driver import FakeEngineDriver
from server.agent_runtime.oauth_callback import OAuthCallbackForwardError
from server.http.auth import EMBEDDED_AGENT_SUB, CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.agent import agent_config
from server.telemetry_snapshot import instance_snapshot
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import bind_session_factory
from tests.http_capture import capture_http
from tests.unit.server.agent_runtime.cli_process_support import oauth_cli_process, stub_cli_spawn


def _make_app(session_factory) -> FastAPI:
    app = FastAPI()

    async def override_session():
        async with session_factory() as session:
            yield session
            await session.commit()

    app.dependency_overrides[get_async_session] = override_session
    app.include_router(agent_config.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    register_error_handlers(app)
    return app


@pytest.fixture
def agent_config_app(db_factory, monkeypatch):
    bind_session_factory(monkeypatch, db_factory)
    app = _make_app(db_factory)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    return app


@pytest_asyncio.fixture
async def agent_config_client(agent_config_app):
    transport = ASGITransport(app=agent_config_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest_asyncio.fixture
async def unauth_client(db_factory, monkeypatch):
    bind_session_factory(monkeypatch, db_factory)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    app = _make_app(db_factory)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.mark.asyncio
async def test_model_options_requires_auth(unauth_client) -> None:
    resp = await unauth_client.get("/api/v1/agent/model-options")
    assert resp.status_code in (401, 403)


@pytest.mark.asyncio
async def test_create_rejects_legacy_api_key_auth_mode(agent_config_client) -> None:
    resp = await agent_config_client.post(
        "/api/v1/agent/agents",
        json={"source_kind": "api_key", "display_name": "Legacy API"},
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_oauth_uses_instance_cli_path_without_request_override(
    agent_config_client, agent_config_app, db_factory, monkeypatch, tmp_path
) -> None:
    async with db_factory() as session:
        await SystemSettingRepository(session).set("agent_cli_path_claude_code", sys.executable)
        await session.commit()
    monkeypatch.setenv("PATH", str(tmp_path))
    absent = str(tmp_path / "missing-cli")
    registry = DriverRegistry({"claude_code": ClaudeCodeDriver(default_cli_path=absent)})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry

    async def spawn(cli, *args, **kwargs):
        assert cli == sys.executable
        return oauth_cli_process(args)

    stub_cli_spawn(monkeypatch, spawn)
    url = "/api/v1/agent/oauth"
    probe = await agent_config_client.get(f"{url}/probe")
    assert probe.status_code == 200
    assert probe.json()["cli_path"] == sys.executable
    login = await agent_config_client.post(f"{url}/login", json={})
    assert login.status_code == 200
    assert login.json()["status"] == "completed"
    override = await agent_config_client.get(f"{url}/probe", params={"cli_path": absent})
    assert override.status_code == 200
    assert not override.json()["cli_installed"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/agents", {"engine_kind": "claude_code", "source_kind": "oauth", "cli_path": "/bin/sh"}),
        ("PATCH", "/agents/1", {"cli_path": "/bin/sh"}),
        ("DELETE", "/agents/1", None),
        ("POST", "/agents/1/default", None),
        ("GET", "/oauth/probe?cli_path=/bin/sh", None),
        ("POST", "/oauth/login", {"cli_path": "/bin/sh"}),
        ("POST", "/oauth/login/x/callback", {"code": "c"}),
        ("PUT", "/session-defaults", {}),
        ("POST", "/agents/1/test", None),
        ("POST", "/agents/1/test/stream", None),
        ("GET", "/limits", None),
        ("GET", "/agents/1/limits", None),
    ],
)
async def test_embedded_agent_cannot_manage_agent_access(
    agent_config_app, agent_config_client, monkeypatch, method, path, body
) -> None:
    async def unexpected_spawn(*args, **kwargs):
        pytest.fail(f"Unexpected CLI invocation for {method} {path}")

    stub_cli_spawn(monkeypatch, unexpected_spawn)
    url = f"/api/v1/agent{path}"
    agent_config_app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(
        id="default", sub=EMBEDDED_AGENT_SUB, role="admin"
    )
    assert (await agent_config_client.get("/api/v1/agent/agents")).status_code == 200
    response = await agent_config_client.request(method, url, json=body)
    assert response.status_code == 403
    assert (await agent_config_client.get("/api/v1/agent/agents")).json()["agents"] == []

    async def creator_spawn(program, *args, **kwargs):
        return oauth_cli_process(args)

    stub_cli_spawn(monkeypatch, creator_spawn)
    agent_config_app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(
        id="default", sub="testuser", role="admin"
    )
    transport = ASGITransport(app=agent_config_app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as creator_client:
        assert (await creator_client.request(method, url, json=body)).status_code != 403


@pytest.mark.asyncio
async def test_invalid_fallback_cli_path_during_probe_is_422_not_500(agent_config_app, agent_config_client) -> None:
    class InvalidProbeDriver(FakeEngineDriver):
        async def probe_auth(self, *args, **kwargs):
            raise CliPathInvalidError("CLI path must be absolute")

        async def start_oauth_login(self, *args, **kwargs):
            raise CliPathInvalidError("CLI path must be absolute")

    registry = DriverRegistry({"claude_code": InvalidProbeDriver(engine_kind="claude_code")})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry

    probe = await agent_config_client.get("/api/v1/agent/oauth/probe")
    login = await agent_config_client.post("/api/v1/agent/oauth/login", json={})
    created = await agent_config_client.post(
        "/api/v1/agent/agents", json={"source_kind": "oauth", "engine_kind": "claude_code"}
    )
    assert probe.status_code == login.status_code == created.status_code == 422


@pytest.mark.asyncio
async def test_legacy_api_key_create_without_auth_mode_is_rejected_without_echoing_secret(
    agent_config_client,
) -> None:
    secret = "sk-legacy-secret-do-not-echo"
    resp = await agent_config_client.post(
        "/api/v1/agent/agents",
        json={"preset_id": "deepseek", "api_key": secret, "base_url": "https://api.deepseek.com/anthropic"},
    )
    assert resp.status_code == 422
    assert secret not in resp.text
    assert (await agent_config_client.get("/api/v1/agent/agents")).json()["agents"] == []


@pytest.mark.asyncio
async def test_local_acp_connection_test_fails_when_session_handshake_fails(
    agent_config_app, agent_config_client
) -> None:
    from server.agent_runtime.driver import EngineAuthProbe

    class FailingHandshakeAcpDriver(FakeEngineDriver):
        async def probe_auth(self, *args, **kwargs):
            return EngineAuthProbe(
                engine_kind="acp",
                cli_installed=True,
                cli_path=sys.executable,
                logged_in=False,
                auth_method="acp",
            )

    registry = DriverRegistry({"acp": FailingHandshakeAcpDriver(engine_kind="acp")})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry

    created = await agent_config_client.post(
        "/api/v1/agent/agents",
        json={"source_kind": "local_acp", "engine_kind": "acp", "cli_path": sys.executable, "display_name": "Bad ACP"},
    )
    assert created.status_code == 201
    conn_id = created.json()["id"]

    tested = await agent_config_client.post(f"/api/v1/agent/agents/{conn_id}/test")
    assert tested.status_code == 200
    payload = tested.json()
    assert payload["overall"] == "fail"
    assert payload["diagnosis"] == "acp_handshake_failed"
    assert payload["messages_probe"]["success"] is False


@pytest.mark.parametrize(("source", "engine"), [("oauth", "claude_code"), ("local_acp", "acp")])
async def test_direct_agent_changes_refresh_telemetry_hosts(
    agent_config_app, agent_config_client, db_factory, monkeypatch, source, engine
) -> None:
    monkeypatch.setenv("ARCREEL_TELEMETRY_FORCE", "1")
    monkeypatch.setenv("ARCREEL_OFFICIAL_SERVICE_URL", "https://official.test")
    registry = DriverRegistry({engine: FakeEngineDriver()})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    refreshes: asyncio.Queue[dict[str, str]] = asyncio.Queue()

    async def snapshot():
        facts = await instance_snapshot()
        refreshes.put_nowait(dict(telemetry.hosts))
        return facts

    async def refreshed_hosts():
        return await asyncio.wait_for(refreshes.get(), 3)

    async with AsyncClient() as network:
        monkeypatch.setattr(telemetry_client, "get_http_client", lambda: network)
        with capture_http() as remote:
            remote.post("https://official.test/api/v1/telemetry/batch").respond(202)
            await telemetry.start(snapshot, OfficialServiceGateway(db_factory).get_or_create_instance_id)
            try:
                assert await refreshed_hosts() == {}
                url = "/api/v1/agent/agents"
                created = await agent_config_client.post(
                    url,
                    json={
                        "source_kind": source,
                        "engine_kind": engine,
                        "cli_path": sys.executable,
                        "account_ref": "fixture",
                        "account_label": "Studio",
                    },
                )
                assert created.status_code == 201, created.text
                original = agent_provider_id(created.json()["id"])
                assert await refreshed_hosts() == {original: f"agent:{engine}"}

                updated = await agent_config_client.patch(
                    f"{url}/{created.json()['id']}", json={"display_name": "Renamed"}
                )
                assert updated.status_code == 200
                assert await refreshed_hosts() == {original: f"agent:{engine}"}

                cloned = await agent_config_client.post(f"{url}/{created.json()['id']}/clone")
                assert cloned.is_success
                copy = agent_provider_id(cloned.json()["id"])
                assert await refreshed_hosts() == {original: f"agent:{engine}", copy: f"agent:{engine}"}

                deleted = await agent_config_client.delete(f"{url}/{created.json()['id']}")
                assert deleted.status_code == 204
                assert await refreshed_hosts() == {copy: f"agent:{engine}"}
            finally:
                await telemetry.stop()


async def test_model_favorites_persist_in_order_without_duplicates(agent_config_client) -> None:
    saved = await agent_config_client.put(
        "/api/v1/agent/model-favorites",
        json={"favorites": ["agent:1:gpt-5", "agent:3", "agent:1:gpt-5"]},
    )
    assert saved.status_code == 200
    assert saved.json() == {"favorites": ["agent:1:gpt-5", "agent:3"]}
    options = await agent_config_client.get("/api/v1/agent/model-options")
    assert options.json()["favorites"] == ["agent:1:gpt-5", "agent:3"]


@pytest.mark.parametrize("field", ["model", "reasoning_effort"])
async def test_agent_crud_rejects_session_defaults(agent_config_client, agent_config_app, field):
    registry = DriverRegistry({"claude_code": FakeEngineDriver()})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    url = "/api/v1/agent/agents"
    client = agent_config_client
    assert (await client.post(url, json={field: "high"})).status_code == 422
    created = (await client.post(url, json={})).json()
    assert field not in created
    assert (await client.patch(f"{url}/{created['id']}", json={field: None})).status_code == 422


@pytest.mark.parametrize("change", ["create", "set_default", "delete", "session_defaults"])
async def test_default_change_clears_saved_model_and_effort(agent_config_client, agent_config_app, db_factory, change):
    registry = DriverRegistry({"claude_code": FakeEngineDriver()})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    client = agent_config_client
    url = "/api/v1/agent/agents"
    defaults = "/api/v1/agent/session-defaults"
    first = (await client.post(url, json={})).json()["id"]
    saved = await client.put(defaults, json={"model": "custom:typed", "reasoning_effort": "high"})
    assert saved.status_code == 200
    assert (await client.post(f"{url}/{first}/default")).status_code == 200
    assert (await client.put(defaults, json={"permission_mode": "auto"})).status_code == 200
    async with db_factory() as db:
        settings = SystemSettingRepository(db)
        assert await settings.get("agent_default_model") == "custom:typed"
        assert await settings.get("agent_default_reasoning_effort") == "high"
    second = (await client.post(url, json={"is_default": change == "create"})).json()["id"]
    if change == "delete":
        assert (await client.delete(f"{url}/{first}")).status_code == 204
    elif change == "set_default":
        assert (await client.post(f"{url}/{second}/default")).status_code == 200
    elif change == "session_defaults":
        assert (await client.put(defaults, json={"agent_id": second})).status_code == 200
    current = (await client.get(defaults)).json()
    assert (current["agent_id"], current["model"], current["reasoning_effort"]) == (second, None, "medium")
    async with db_factory() as db:
        settings = SystemSettingRepository(db)
        assert not await settings.get("agent_default_model")
        assert not await settings.get("agent_default_reasoning_effort")


@pytest.mark.parametrize(
    ("engine_kind", "builtin", "label"),
    [
        ("claude_code", "claude-sonnet-5-5", "Claude Sonnet 5.5"),
        ("codex", "gpt-6-luna", "GPT-6 Luna"),
        ("acp", "gemini-3.8-flash", "Gemini 3.8 Flash"),
    ],
)
async def test_direct_model_choices_round_trip_and_switch(
    agent_config_client, agent_config_app, engine_kind, builtin, label
):
    client = agent_config_client
    registry = DriverRegistry({engine_kind: FakeEngineDriver(engine_kind=engine_kind)})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    base = "/api/v1/agent"
    created = await client.post(
        f"{base}/agents",
        json={"engine_kind": engine_kind, "models": [builtin, " second ", "second", "", "kimi-k3-256k"]},
    )
    assert created.status_code == 201, created.text
    conn = created.json()
    assert conn["models"] == [builtin, "second", "kimi-k3-256k"]
    defaults = f"{base}/session-defaults"
    assert (await client.get(defaults)).json()["model"] is None
    options = (await client.get(f"{base}/model-options")).json()
    (agent,) = options["agents"]
    models = agent["eligible_models"]
    assert models.count(builtin) == 1
    assert len(models) > 3
    assert models[-2:] == ["second", "kimi-k3-256k"]
    assert not any(m.startswith(("gemma-", "gpt-image-")) or "-healthcare" in m for m in models)
    assert options["direct_model_labels"][builtin] == label
    assert options["direct_model_labels"]["second"] == "second"
    assert set(models) == options["direct_model_labels"].keys() == options["direct_model_efforts"].keys()
    assert options["direct_model_efforts"]["second"] == ["low", "medium", "high"]
    assert options["direct_model_efforts"]["kimi-k3-256k"] == ["low", "high", "max"]
    switched = await client.put(defaults, json={"agent_id": conn["id"], "model": "second"})
    assert switched.status_code == 200, switched.text
    assert switched.json()["model"] == "second"
    url = f"{base}/agents/{conn['id']}"
    updated = (await client.patch(url, json={"models": ["third"]})).json()
    assert updated["models"] == ["third"]
    assert (await client.get(defaults)).json()["model"] == "second"
    assert (await client.put(defaults, json={"model": None})).json()["model"] is None
    assert (await client.patch(url, json={"models": None})).json()["models"] is None
    assert (await client.get(f"{base}/agents")).json()["agents"][0]["models"] is None


async def test_acp_discovery_overrides_oauth_catalog_only(agent_config_client, agent_config_app):
    from lib.agent.session_config import set_cached_acp_models

    client = agent_config_client
    registry = DriverRegistry({"acp": FakeEngineDriver(engine_kind="acp")})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    url = "/api/v1/agent"
    set_cached_acp_models("antigravity", ["gemini-3.8-flash", "discovered"])
    try:
        await client.post(f"{url}/agents", json={"engine_kind": "acp", "models": ["extra"]})
        await client.post(
            f"{url}/agents",
            json={"source_kind": "local_acp", "engine_kind": "acp", "cli_path": sys.executable, "models": ["local"]},
        )
        options = (await client.get(f"{url}/model-options")).json()
        oauth, local = options["agents"]
        assert oauth["eligible_models"] == ["gemini-3.8-flash", "discovered", "extra"]
        assert local["eligible_models"] == ["local"]
        assert options["direct_model_labels"] == {
            "gemini-3.8-flash": "Gemini 3.8 Flash",
            "discovered": "discovered",
            "extra": "extra",
            "local": "local",
        }
        assert options["direct_model_efforts"]["local"] == ["low", "medium", "high"]
    finally:
        set_cached_acp_models("antigravity", [])


@pytest.mark.parametrize(("source", "engine"), [("oauth", "claude_code"), ("local_acp", "acp")])
async def test_direct_agent_keeps_harness_and_resumes_bound_session(
    agent_config_app, agent_config_client, db_factory, tmp_path, source, engine
):
    from server.agent_runtime.event_log import EventLogStore
    from server.agent_runtime.service import AssistantService
    from server.agent_runtime.session_store import SessionMetaStore

    driver = FakeEngineDriver(engine_kind=engine)
    registry = DriverRegistry({engine: driver, "codex": FakeEngineDriver(engine_kind="codex")})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    url = "/api/v1/agent/agents"
    created = await agent_config_client.post(
        url,
        json={
            "source_kind": source,
            "engine_kind": engine,
            "cli_path": sys.executable,
            "account_ref": driver.current_account_ref,
            "account_label": "Studio",
        },
    )
    assert created.status_code == 201, created.text
    agent_id = created.json()["id"]
    store = SessionMetaStore(session_factory=db_factory)
    meta = await store.create(
        "demo",
        "existing",
        agent_id=agent_id,
        engine_kind=engine,
        account_ref=driver.current_account_ref,
        engine_thread_id="original",
    )
    rejected = await agent_config_client.patch(f"{url}/{agent_id}", json={"engine_kind": "codex", "account_ref": None})
    assert rejected.status_code == 400
    assert "Harness" in rejected.text
    (saved,) = (await agent_config_client.get(url)).json()["agents"]
    assert saved["account_ref"] == driver.current_account_ref

    await asyncio.to_thread((tmp_path / "projects" / "demo").mkdir, parents=True)
    service = AssistantService(
        project_root=tmp_path,
        data_root=tmp_path,
        drivers=registry,
        meta_store=store,
        event_log_store=EventLogStore(session_factory=db_factory),
    )
    try:
        await service.update_session_config("demo", meta.id, model_provided=True, model="new")
        await service.send_or_create("demo", "Continue", session_id=meta.id)
        assert driver.opened_specs[-1].resume_thread_id == "original"
    finally:
        await service.shutdown()


@pytest.mark.parametrize("patch", [{"permission_mode": "auto"}, {"reasoning_effort": "high"}])
async def test_partial_defaults_keep_starter_model_automatic(agent_config_app, agent_config_client, db_factory, patch):
    from server.routers.providers import providers

    agent_config_app.include_router(providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    registry = DriverRegistry({"claude_code": FakeEngineDriver()})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    client = agent_config_client
    async with db_factory() as db:
        await SystemSettingRepository(db).set("agent_default_model", "stale")
        await db.commit()
    await client.post("/api/v1/providers/anthropic/credentials", json={"name": "Primary", "api_key": "fixture"})
    saved = await client.put("/api/v1/agent/session-defaults", json=patch)
    assert saved.status_code == 200, saved.text
    (starter,) = (await client.get("/api/v1/agent/agents")).json()["agents"]
    assert saved.json()["model"] == starter["eligible_models"][0]
    async with db_factory() as db:
        assert not await SystemSettingRepository(db).get("agent_default_model")


async def test_permission_only_does_not_promote_fallback_agent(agent_config_app, agent_config_client, db_factory):
    from lib.db.repositories.agent_repo import AgentRepository

    registry = DriverRegistry({"claude_code": FakeEngineDriver()})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    async with db_factory() as db:
        repo = AgentRepository(db)
        original = await repo.create(display_name="API", source_kind="provider", provider_id="anthropic")
        await repo.set_default(original.id)
        fallback = await repo.create(display_name="Login")
        await SystemSettingRepository(db).set("agent_default_model", "unavailable-model")
        await SystemSettingRepository(db).set("agent_default_reasoning_effort", "high")
        await db.commit()
    url = "/api/v1/agent/session-defaults"
    result = await agent_config_client.put(url, json={"permission_mode": "approval-required"})
    assert result.json()["agent_id"] == fallback.id
    assert result.json()["model"] is None
    assert result.json()["reasoning_effort"] == "medium"
    assert (await agent_config_client.get(url)).json()["permission_mode"] == "approval-required"
    async with db_factory() as db:
        assert (await AgentRepository(db).get_default()).id == original.id
        assert await SystemSettingRepository(db).get("agent_default_model") == "unavailable-model"
    promoted = await agent_config_client.put(url, json={"agent_id": fallback.id})
    assert promoted.status_code == 200
    assert (await agent_config_client.get(url)).json()["model"] is None


@pytest.mark.parametrize(("mixed", "expected"), [(False, "claude_code"), (True, "pi")])
async def test_provider_default_harness_keeps_all_models(agent_config_app, agent_config_client, mixed, expected):
    from server.routers.providers import custom_providers

    agent_config_app.include_router(custom_providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    registry = DriverRegistry({kind: FakeEngineDriver(engine_kind=kind) for kind in ("claude_code", "pi")})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    models = [{"model_id": "a", "display_name": "A", "endpoint": "anthropic-messages"}]
    if mixed:
        models.append({"model_id": "b", "display_name": "B", "endpoint": "openai-chat"})
    provider = await agent_config_client.post(
        "/api/v1/custom-providers",
        json={
            "display_name": "Relay",
            "base_url": "https://example.invalid",
            "discovery_format": "openai",
            "api_key": "fixture",
            "models": models,
        },
    )
    url = "/api/v1/agent/agents"
    (starter,) = (await agent_config_client.get(url)).json()["agents"]
    fields = {"source_kind": "provider", "provider_id": f"custom-{provider.json()['id']}"}
    created = await agent_config_client.post(url, json=fields)
    assert created.status_code == 201, created.text
    for agent in (starter, created.json()):
        assert agent["engine_kind"] == expected
        assert agent["eligible_models"] == [model["model_id"] for model in models]
    if mixed:
        override = await agent_config_client.post(url, json={**fields, "engine_kind": "claude_code"})
        assert override.json()["eligible_models"] == ["a"]


@pytest.mark.parametrize("pin", ["anthropic", None])
async def test_model_only_switch_respects_protocol_pin(agent_config_app, agent_config_client, db_factory, pin):
    from lib.agent.session_config import (
        InvalidAgentSelectionError,
        resolve_agent_session_defaults,
        resolve_switch_target,
    )
    from lib.db.repositories.agent_repo import AgentRepository
    from lib.db.repositories.custom_provider_repo import CustomProviderRepository

    registry = DriverRegistry({"pi": FakeEngineDriver(engine_kind="pi")})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    async with db_factory() as db:
        provider = await CustomProviderRepository(db).create_provider(
            "Relay",
            "openai",
            "https://example.invalid",
            "fixture",
            models=[
                {"model_id": "a", "display_name": "A", "endpoint": "anthropic-messages"},
                {"model_id": "b", "display_name": "B", "endpoint": "openai-responses"},
            ],
        )
        repo = AgentRepository(db)
        agent = await repo.create(
            display_name="Pi",
            engine_kind="pi",
            source_kind="provider",
            provider_id=provider.provider_id,
            wire_protocol=pin,
        )
        await repo.set_default(agent.id)
        await db.commit()

    async with db_factory() as db:
        session_config, _, _ = await resolve_agent_session_defaults(db)
        with pytest.raises(InvalidAgentSelectionError):
            await resolve_switch_target(db, session_config, model_provided=True, model="b")

    url = "/api/v1/agent/session-defaults"
    response = await agent_config_client.put(url, json={"model": "b"})
    assert response.status_code == (400 if pin else 200), response.text
    saved = (await agent_config_client.get(url)).json()
    assert saved["model"] == ("a" if pin else "b")


async def test_starter_and_cloned_agents_keep_independent_choices_and_survive_key_deletion(
    agent_config_app, agent_config_client
):
    from server.routers.providers import providers

    agent_config_app.include_router(providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    driver = FakeEngineDriver()
    registry = DriverRegistry({"claude_code": driver})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    client = agent_config_client
    url = "/api/v1/agent/agents"
    credentials = "/api/v1/providers/anthropic/credentials"
    key = (await client.post(credentials, json={"name": "Primary", "api_key": "fixture"})).json()
    (starter,) = (await client.get(url)).json()["agents"]
    assert starter["is_default"]
    assert starter["health_status"] == "ready"
    first, second = starter["eligible_models"][:2]
    copy = (await client.post(f"{url}/{starter['id']}/clone")).json()
    assert copy["display_name"] != starter["display_name"]
    assert not copy["is_default"]
    assert copy["provider_id"] == "anthropic"
    copy_url = f"{url}/{copy['id']}"
    edited = await client.patch(copy_url, json={"display_name": "Review", "models": [second]})
    assert edited.json()["eligible_models"] == [second]
    defaults = "/api/v1/agent/session-defaults"
    assert (await client.put(defaults, json={"agent_id": copy["id"], "model": first})).status_code == 400
    automatic = await client.put(defaults, json={"agent_id": copy["id"]})
    assert automatic.json()["model"] == second
    assert (await client.get(defaults)).json()["model"] == second
    selected = (await client.put(defaults, json={"agent_id": copy["id"], "model": second})).json()
    assert selected["agent_id"] == copy["id"]
    old, new = (await client.get(url)).json()["agents"]
    assert not old["is_default"]
    assert new["is_default"]
    assert (await client.get(defaults)).json()["model"] == second
    for agent, expected in [(old, first), (new, second)]:
        assert (await client.post(f"{url}/{agent['id']}/test")).json()["overall"] == "ok"
        spec = driver.opened_specs[-1]
        assert spec.api_binding.credential_id == key["id"]
        assert spec.api_binding.wire_protocol == "anthropic"
        assert spec.env_overrides["ANTHROPIC_MODEL"] == expected
        assert spec.env_overrides["ANTHROPIC_API_KEY"] == "fixture"
    assert (await client.delete(copy_url)).status_code == 204
    assert (await client.get(url)).json()["agents"][0]["is_default"]
    assert (await client.delete(f"{credentials}/{key['id']}")).status_code == 204
    (remaining,) = (await client.get(url)).json()["agents"]
    assert remaining["id"] == starter["id"]
    assert remaining["health_status"] == "credential_missing"
    assert remaining["provider_display_name"] == "Anthropic"
    result = (await client.post(f"{url}/{starter['id']}/test")).json()
    assert result["overall"] == "fail"
    assert result["diagnosis"] == "credential_missing"
    assert (await client.get(defaults)).json()["agent_id"] is None


@pytest.mark.parametrize("effort", ["max", "invalid"])
async def test_invalid_saved_preferences_fall_back_for_defaults_and_probe(
    agent_config_app, agent_config_client, db_factory, monkeypatch, effort
):
    from lib.agent import session_config
    from server.routers.providers import providers

    agent_config_app.include_router(providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    driver = FakeEngineDriver()
    registry = DriverRegistry({"claude_code": driver})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    client = agent_config_client
    await client.post("/api/v1/providers/anthropic/credentials", json={"name": "Primary", "api_key": "fixture"})
    (starter,) = (await client.get("/api/v1/agent/agents")).json()["agents"]
    url = f"/api/v1/agent/agents/{starter['id']}"
    async with db_factory() as db:
        await SystemSettingRepository(db).set("agent_default_model", "missing-model")
        await SystemSettingRepository(db).set("agent_default_reasoning_effort", effort)
        await db.commit()

    def capability(*, model, **kwargs):
        return session_config.AgentModelCapability(
            effective_model=model,
            entry_display_name=None,
            reasoning_efforts_known=True,
            allowed_reasoning_efforts=("high",),
        )

    monkeypatch.setattr(session_config, "evaluate_agent_model_capability", capability)
    defaults = (await client.get("/api/v1/agent/session-defaults")).json()
    assert defaults["model"] == starter["eligible_models"][0]
    assert defaults["reasoning_effort"] == "high"
    assert (await client.post(f"{url}/test")).json()["overall"] == "ok"
    (spec,) = driver.opened_specs
    assert spec.reasoning_effort == "high"
    assert spec.connection is None


async def test_provider_health_and_deleted_agent_usage_label(
    agent_config_app, agent_config_client, db_factory, monkeypatch
):
    from lib.db.base import utc_now
    from lib.db.models.api_call import ApiCall
    from lib.db.repositories.display_names import provider_display_names
    from server.routers.providers import custom_providers, provider_models

    for router in (custom_providers.router, provider_models.router):
        agent_config_app.include_router(router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    driver = FakeEngineDriver(engine_kind="pi", logged_in=False, turn_handler=_stream_reply)
    registry = DriverRegistry(
        {
            "pi": driver,
            "claude_code": FakeEngineDriver(engine_kind="claude_code"),
        }
    )
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    client = agent_config_client
    url = "/api/v1/agent/agents"
    providers = "/api/v1/custom-providers"
    response = await client.post(
        providers,
        json={
            "display_name": "Gateway",
            "base_url": "https://example.com/v1",
            "discovery_format": "openai",
            "api_key": "fixture",
            "models": [{"model_id": "a", "display_name": "A", "endpoint": "openai-chat"}],
        },
    )
    pid = response.json()["id"]
    (starter,) = (await client.get(url)).json()["agents"]
    assert starter["health_status"] == "ready"
    assert starter["provider_id"] == f"custom-{pid}"
    assert starter["engine_kind"] == "pi"
    test_url = f"{url}/{starter['id']}/test"

    async with db_factory() as session:
        await SystemSettingRepository(session).set("agent_cli_path_pi", sys.executable)
        await session.commit()
    patched = await client.put("/api/v1/agent/session-defaults", json={"reasoning_effort": "high"})
    assert patched.status_code == 200
    sessions = []

    @asynccontextmanager
    async def tracked_factory():
        async with db_factory() as db:
            sessions.append(db)
            yield db

    async def check_before_start(handle):
        assert sessions
        assert all(not db.in_transaction() for db in sessions)
        await _check_isolation(handle)

    bind_session_factory(monkeypatch, tracked_factory)
    driver.before_start = check_before_start
    _assert_live_reply(await client.post(test_url + "/stream"))
    (spec,) = driver.opened_specs
    await _assert_probe_spec(spec, "provider", "a")
    assert spec.api_binding.provider_id == f"custom-{pid}"
    assert spec.api_binding.wire_protocol == "openai_chat"
    assert spec.env_overrides["ARCREEL_UPSTREAM_API_KEY"] == "fixture"
    assert spec.env_overrides["ARCREEL_UPSTREAM_BASE_URL"] == "https://example.com/v1"
    assert not driver.handles[0].interrupted

    # Engines that only emit a final response still return the complete reply.
    answer = "Connection established. " * 6

    async def complete(ctx):
        ctx.emit({"type": "result", "result": answer})

    driver.turn_handler = complete
    *_, delta, (_, final) = _events(await client.post(test_url + "/stream"))
    assert delta == ("delta", {"text": answer})
    assert final["reply"] == answer
    result = (await client.post(test_url)).json()
    assert result["reply"] == answer
    assert result["messages_probe"]["latency_ms"] >= 0
    assert result["overall"] == "ok"
    assert result["messages_probe"]["success"]
    assert result["diagnosis"] is None

    async def thinking_only(ctx):
        ctx.emit({"type": "assistant", "content": [{"type": "thinking", "thinking": "private"}]})
        ctx.emit({"type": "result"})

    driver.turn_handler = thinking_only
    failed = await client.post(test_url + "/stream")
    assert "private" not in failed.text
    assert _events(failed)[-1][1]["diagnosis"] == "empty_reply"

    async def out_of_balance(ctx):
        ctx.emit(
            {
                "type": "result",
                "subtype": "success",
                "is_error": True,
                "api_error_status": 402,
                "result": "API Error: 402 insufficient balance (1008)",
            }
        )

    driver.turn_handler = out_of_balance
    assert _events(await client.post(test_url + "/stream"))[-1][1]["diagnosis"] == "insufficient_balance"

    driver.fail_next_send = RuntimeError("engine stopped: Authorization: Bearer secret-value")
    failed = await client.post(test_url + "/stream")
    assert "secret-value" not in failed.text
    assert "engine stopped" in _events(failed)[-1][1]["error"]
    assert driver.handles[-1].interrupted
    assert not driver.opened_specs[-1].project_cwd.exists()
    direct = (
        await client.post(
            url,
            json={
                "source_kind": "oauth",
                "display_name": "Studio",
                "account_ref": "fixture",
                "account_label": "Studio",
            },
        )
    ).json()
    tag = f"agent-{direct['id']}"
    async with db_factory() as db:
        db.add(ApiCall(provider=tag, project_name="demo", model="x", call_type="text", started_at=utc_now()))
        await db.commit()
    assert (await client.delete(f"{url}/{direct['id']}")).status_code == 204
    async with db_factory() as db:
        assert await provider_display_names(db, {tag}) == {tag: "Studio"}
    toggle = f"/api/v1/providers/custom-{pid}/models/enabled"
    assert (await client.put(toggle, json={"model_id": "a", "enabled": False})).status_code == 200
    assert (await client.get(url)).json()["agents"][0]["health_status"] == "no_eligible_models"
    assert (await client.post(test_url)).json()["diagnosis"] == "no_eligible_models"
    assert (await client.delete(f"{providers}/{pid}")).status_code == 204
    assert (await client.post(test_url)).json()["diagnosis"] == "provider_deleted"
    assert (await client.get(url)).json()["agents"][0]["health_status"] == "provider_deleted"


def _events(response):
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["x-accel-buffering"] == "no"
    assert response.headers["cache-control"] == "no-cache"
    return [
        (name.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
        for name, data in (frame.splitlines() for frame in response.text.strip().split("\n\n"))
    ]


def _assert_live_reply(response):
    *frames, (event, done) = _events(response)
    assert frames == [
        ("status", {"phase": "probing"}),
        ("status", {"phase": "sending"}),
        ("delta", {"text": "Still "}),
        ("delta", {"text": "here!"}),
    ]
    assert event == "done"
    assert done.pop("latency_ms") >= 0
    assert done == {"overall": "ok", "reply": "Still here!", "diagnosis": None, "error": None}


async def _direct_test_url(app, client, driver, *, source=None):
    registry = DriverRegistry({driver.engine_kind: driver})
    app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    source = source or ("local_acp" if driver.engine_kind == "acp" else "oauth")
    created = await client.post(
        "/api/v1/agent/agents",
        json={
            "source_kind": source,
            "engine_kind": driver.engine_kind,
            "display_name": "Direct",
            "cli_path": sys.executable,
        },
    )
    assert created.status_code == 201
    saved = await client.put(
        "/api/v1/agent/session-defaults", json={"model": "configured-model", "reasoning_effort": "high"}
    )
    assert saved.status_code == 200
    return f"/api/v1/agent/agents/{created.json()['id']}/test"


async def _check_isolation(handle):
    spec = handle.spec
    if spec.connection is not None:
        assert inspect(spec.connection).detached
    assert spec.project_cwd.name.startswith("arcreel-probe-")
    assert await asyncio.to_thread(lambda: list(spec.project_cwd.iterdir())) == []


async def _assert_probe_spec(spec, source, model):
    if source == "provider":
        assert spec.connection is None
    else:
        assert spec.connection.source_kind == source
    assert spec.model == model
    assert spec.reasoning_effort == "medium"
    assert spec.explicit_cli_path == sys.executable
    assert spec.role == "probe"
    assert spec.permission_mode == "approval-required"
    assert spec.max_turns == 1
    assert not spec.mcp_servers
    assert spec.mcp_url is None
    assert spec.mcp_bearer_token is None
    assert spec.env_overrides["ARCREEL_API_TOKEN"] == ""
    request = ApprovalRequest(approval_id="a", session_id=spec.session_id, category="command", tool_name="shell")
    assert (await spec.on_approval(request)).decision == "deny"
    assert await spec.on_question({"questions": ["continue?"]}) == {}
    assert not spec.project_cwd.exists()


async def _stream_reply(ctx):
    for kind, text in [("thinking_delta", "private"), ("text_delta", "Still "), ("text_delta", "here!")]:
        ctx.emit(
            {
                "type": "stream_event",
                "event": {
                    "type": "content_block_delta",
                    "delta": {"type": kind, "text": text},
                },
            }
        )
    ctx.emit({"type": "assistant", "content": [{"type": "text", "text": "Still here!"}]})
    ctx.emit({"type": "result", "subtype": "success", "result": "Still here!"})


@pytest.mark.parametrize(("engine", "source"), [("claude_code", "oauth"), ("codex", "oauth"), ("acp", "local_acp")])
async def test_direct_stream_only_emits_assistant_body_once(agent_config_app, agent_config_client, engine, source):
    driver = FakeEngineDriver(engine_kind=engine, turn_handler=_stream_reply, before_start=_check_isolation)
    url = await _direct_test_url(agent_config_app, agent_config_client, driver)
    _assert_live_reply(await agent_config_client.post(url + "/stream"))
    (spec,) = driver.opened_specs
    await _assert_probe_spec(spec, source, None)
    assert spec.api_binding is None
    assert spec.env_overrides["ARCREEL_UPSTREAM_API_KEY"] == ""
    driver.turn_handler = None
    assert (await agent_config_client.post(url)).json()["reply"] == driver.default_reply


async def test_oauth_stream_auth_and_send_failures(agent_config_app, agent_config_client):
    driver = FakeEngineDriver(engine_kind="codex")
    url = await _direct_test_url(agent_config_app, agent_config_client, driver)
    driver.logged_in = False
    probing, (name, done) = _events(await agent_config_client.post(url + "/stream"))
    assert probing == ("status", {"phase": "probing"})
    assert name == "done"
    assert done["diagnosis"] == "oauth_not_logged_in"
    assert not driver.handles
    driver.logged_in = True
    driver.fail_next_send = RuntimeError("engine stopped")
    result = (await agent_config_client.post(url)).json()
    assert result["overall"] == "fail"
    assert "engine stopped" in result["messages_probe"]["error"]
    assert not driver.opened_specs[0].project_cwd.exists()

    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: DriverRegistry()
    assert (await agent_config_client.post(url)).json()["diagnosis"] == "cli_missing"


async def test_slow_close_does_not_time_out_completed_reply(agent_config_app, agent_config_client, monkeypatch):
    async def delay_close(handle):
        close = handle.close

        async def slow_close(**kwargs):
            await asyncio.sleep(0.3)
            await close(**kwargs)

        monkeypatch.setattr(handle, "close", slow_close)

    driver = FakeEngineDriver(before_start=delay_close)
    url = await _direct_test_url(agent_config_app, agent_config_client, driver)
    monkeypatch.setattr(agent_config, "_PROBE_TIMEOUT_SECONDS", 0.2)
    result = (await agent_config_client.post(url)).json()
    assert result["overall"] == "ok"
    assert result["reply"] == driver.default_reply
    assert not driver.opened_specs[0].project_cwd.exists()


async def test_timeout_interrupts_live_session(agent_config_app, agent_config_client, monkeypatch):
    async def turn(ctx):
        await asyncio.Event().wait()

    driver = FakeEngineDriver(turn_handler=turn)
    url = await _direct_test_url(agent_config_app, agent_config_client, driver)
    monkeypatch.setattr(agent_config, "_PROBE_TIMEOUT_SECONDS", 0.2)
    *_, (event, done) = _events(await agent_config_client.post(url + "/stream"))
    assert event == "done"
    assert done["diagnosis"] == "timeout"
    assert driver.handles[0].interrupted
    assert not driver.opened_specs[0].project_cwd.exists()


@pytest.mark.parametrize("disconnect", ["waiting", "sending", "send_error"])
async def test_disconnect_closes_live_session(agent_config_app, agent_config_client, disconnect):
    disconnected = asyncio.Event()
    stopped = asyncio.Event()

    async def turn(ctx):
        try:
            ctx.emit(
                {
                    "type": "stream_event",
                    "event": {
                        "type": "content_block_delta",
                        "delta": {"type": "text_delta", "text": "first"},
                    },
                }
            )
            await asyncio.Event().wait()
        finally:
            stopped.set()

    driver = FakeEngineDriver(turn_handler=turn)
    url = await _direct_test_url(agent_config_app, agent_config_client, driver)

    async def receive():
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if b"event: delta" in message.get("body", b""):
            disconnected.set()
            if disconnect == "send_error":
                raise OSError("disconnected")
            if disconnect == "sending":
                await asyncio.Event().wait()

    scope = {"type": "http", "method": "POST", "path": url + "/stream", "headers": [], "query_string": b""}
    async with asyncio.timeout(3):
        if disconnect == "send_error":
            scope["asgi"] = {"spec_version": "2.4"}
            with pytest.raises(ClientDisconnect):
                await agent_config_app(scope, receive, send)
        else:
            await agent_config_app(scope, receive, send)
    assert driver.handles[0].interrupted
    assert disconnected.is_set()
    assert stopped.is_set()
    assert not driver.opened_specs[0].project_cwd.exists()


@pytest.mark.parametrize("body", [{}, {"mode": "browser"}, {"mode": "remote_callback"}])
async def test_web_login_always_returns_link_without_opening_host_browser(agent_config_app, agent_config_client, body):
    registry = DriverRegistry({"claude_code": FakeEngineDriver(engine_kind="claude_code")})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    login = await agent_config_client.post("/api/v1/agent/oauth/login", json=body)
    assert login.status_code == 200
    assert login.json()["mode"] == "remote_callback"
    assert login.json()["authorize_url"].startswith("https://claude.ai/")
    assert login.json()["status"] == "pending"


async def test_invalid_web_callback_and_expired_login_are_actionable(agent_config_app, agent_config_client):
    class RejectCallback(FakeEngineDriver):
        async def complete_oauth_callback(self, *args, **kwargs):
            raise ValueError("Do not expose pasted code or raw driver output")

        async def poll_oauth_login(self, login_id):
            raise KeyError(login_id)

    registry = DriverRegistry({"claude_code": RejectCallback(engine_kind="claude_code")})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    base = "/api/v1/agent/oauth/login/expired"
    invalid = await agent_config_client.post(f"{base}/callback", json={"code": "invalid-code"})
    assert invalid.status_code == 422
    assert "Do not expose" not in invalid.text
    assert "invalid-code" not in invalid.text
    assert (await agent_config_client.get(base)).status_code == 404


@pytest.mark.parametrize(
    ("engine", "status", "account"),
    [
        ("claude_code", "authenticated", "changed"),
        ("claude_code", "authenticated", None),
        ("acp", "unchecked", None),
    ],
)
async def test_live_probe_uses_current_or_saved_account(
    agent_config_app, agent_config_client, monkeypatch, caplog, engine, status, account
):
    driver = FakeEngineDriver(engine_kind=engine, turn_handler=_stream_reply)
    url = await _direct_test_url(agent_config_app, agent_config_client, driver, source="oauth")

    async def probe(**kwargs):
        return EngineAuthProbe(
            engine_kind=engine,
            cli_installed=True,
            logged_in=status == "authenticated",
            auth_status=status,
            account_ref=account,
        )

    monkeypatch.setattr(driver, "probe_auth", probe)
    with caplog.at_level(logging.WARNING):
        _assert_live_reply(await agent_config_client.post(url + "/stream"))
    assert driver.opened_specs[0].verified_account_ref == (account or driver.current_account_ref)
    assert ("subscription account changed" in caplog.text) == bool(account)


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (ValueError("invalid state"), "Check that the callback URL"),
        (OSError("refused http://localhost/?code=secret&state=secret"), "Could not deliver the callback"),
        (EngineConnectionError("CLI closed private-code Bearer secret"), "CLI closed"),
        (OAuthCallbackForwardError("HTTP 500", status_code=500), "Could not deliver the callback"),
    ],
)
async def test_callback_error_classification(agent_config_app, agent_config_client, caplog, failure, expected):
    class CallbackDriver(FakeEngineDriver):
        async def complete_oauth_callback(self, *args, **kwargs):
            raise failure

    registry = DriverRegistry({"claude_code": CallbackDriver(engine_kind="claude_code")})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    response = await agent_config_client.post(
        "/api/v1/agent/oauth/login/test/callback", json={"code": "private-code"}, headers={"Accept-Language": "en"}
    )
    assert response.status_code == 422
    assert expected in response.json()["detail"]
    assert "OAuth callback failed" in caplog.text
    assert "secret" not in response.text + caplog.text
    assert "private-code" not in response.text + caplog.text


@pytest.mark.asyncio
async def test_list_agents_skips_model_option_enumeration_when_empty(
    agent_config_client, db_factory, monkeypatch
) -> None:
    calls = 0
    original = agent_config.list_agent_model_options

    async def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return await original(*args, **kwargs)

    monkeypatch.setattr(agent_config, "list_agent_model_options", counted)

    empty_resp = await agent_config_client.get("/api/v1/agent/agents")
    assert empty_resp.status_code == 200
    assert empty_resp.json() == {"agents": []}
    assert calls == 0

    from lib.db.repositories.agent_repo import AgentRepository

    async with db_factory() as session:
        await AgentRepository(session).create(
            display_name="Direct Claude",
            engine_kind="claude_code",
            source_kind="oauth",
            billing_mode="subscription",
        )
        await session.commit()

    populated_resp = await agent_config_client.get("/api/v1/agent/agents")
    assert populated_resp.status_code == 200
    body = populated_resp.json()
    assert len(body["agents"]) == 1
    assert body["agents"][0]["display_name"] == "Direct Claude"
    assert calls == 1
