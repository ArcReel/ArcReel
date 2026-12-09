"""Agent config router tests (OAuth/local ACP direct connections, unified model-options, OAuth, defaults, guards)."""

import sys

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient

from lib.agent.cli_lifecycle import CliPathUnsafeError
from lib.config.repository import SystemSettingRepository
from lib.db import get_async_session
from lib.db.repositories.agent_connection_repo import AgentConnectionRepository
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from server.agent_runtime.driver import DriverRegistry
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver
from server.agent_runtime.fake_driver import FakeEngineDriver
from server.http.auth import EMBEDDED_AGENT_SUB, CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.agent import agent_config
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import bind_session_factory
from tests.unit.server.agent_runtime.cli_process_support import oauth_cli_process, set_effective_uid, stub_cli_spawn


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
async def test_legacy_preset_and_draft_test_routes_removed(agent_config_client) -> None:
    assert (await agent_config_client.get("/api/v1/agent/preset-providers")).status_code == 404
    assert (await agent_config_client.post("/api/v1/agent/test-connection", json={})).status_code == 404


@pytest.mark.asyncio
async def test_model_options_requires_auth(unauth_client) -> None:
    resp = await unauth_client.get("/api/v1/agent/model-options")
    assert resp.status_code in (401, 403)


@pytest.mark.asyncio
async def test_create_list_update_activate_delete_oauth_and_local_acp(agent_config_client) -> None:
    url = "/api/v1/agent/connections"
    first = await agent_config_client.post(
        url,
        json={"auth_mode": "oauth", "engine_kind": "claude_code", "display_name": "Claude Pro"},
    )
    assert first.status_code == 201
    c1 = first.json()
    assert c1["auth_mode"] == "oauth"
    assert c1["billing_mode"] == "subscription"
    assert c1["engine_kind"] == "claude_code"
    assert c1["is_active"] is True
    assert "api_key_masked" not in c1
    assert "tiers" not in c1

    second = await agent_config_client.post(
        url,
        json={"auth_mode": "oauth", "engine_kind": "codex", "display_name": "Codex Sub"},
    )
    assert second.status_code == 201
    c2 = second.json()
    assert c2["is_active"] is False

    activated = await agent_config_client.post(f"{url}/{c2['id']}/activate")
    assert activated.status_code == 200
    assert activated.json()["active_id"] == c2["id"]

    patched = await agent_config_client.patch(
        f"{url}/{c2['id']}", json={"display_name": "Codex Updated", "model": "gpt-5.4"}
    )
    assert patched.status_code == 200
    assert patched.json()["display_name"] == "Codex Updated"
    assert patched.json()["model"] == "gpt-5.4"

    deleted = await agent_config_client.delete(f"{url}/{c2['id']}")
    assert deleted.status_code == 204
    remaining = (await agent_config_client.get(url)).json()["connections"]
    assert [c["id"] for c in remaining] == [c1["id"]]


@pytest.mark.asyncio
async def test_create_rejects_legacy_api_key_auth_mode(agent_config_client) -> None:
    resp = await agent_config_client.post(
        "/api/v1/agent/connections",
        json={"auth_mode": "api_key", "display_name": "Legacy API"},
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_model_options_lists_direct_and_unified_providers_excluding_vertex(
    agent_config_client, db_factory
) -> None:
    async with db_factory() as db:
        await CredentialRepository(db).create(provider="anthropic", name="Main", api_key="sk-ant-1")
        await CredentialRepository(db).create(provider="gemini-vertex", name="Vertex", credentials_path="/tmp/v.json")
        await CustomProviderRepository(db).create_provider(
            display_name="My Relay",
            discovery_format="openai",
            base_url="https://relay.example/v1",
            api_key="sk-relay",
            models=[
                {
                    "model_id": "relay-gpt",
                    "display_name": "Relay GPT",
                    "endpoint": "openai-responses",
                    "is_default": True,
                    "is_enabled": True,
                }
            ],
        )
        await AgentConnectionRepository(db).create(
            display_name="Claude Sub", auth_mode="oauth", billing_mode="subscription", engine_kind="claude_code"
        )
        await db.commit()

    resp = await agent_config_client.get("/api/v1/agent/model-options")
    assert resp.status_code == 200
    data = resp.json()
    assert [c["display_name"] for c in data["direct_connections"]] == ["Claude Sub"]
    provider_ids = [g["provider_id"] for g in data["provider_groups"]]
    assert "anthropic" in provider_ids
    assert "gemini-vertex" not in provider_ids
    custom_groups = [g for g in data["provider_groups"] if g["credential_type"] == "custom"]
    assert len(custom_groups) == 1
    assert custom_groups[0]["models"][0]["model_id"] == "relay-gpt"
    assert custom_groups[0]["models"][0]["default_engine_kind"] == "codex"


@pytest.mark.asyncio
async def test_session_defaults_supports_unified_provider_and_clears_on_activate(
    agent_config_client, db_factory
) -> None:
    async with db_factory() as db:
        await CredentialRepository(db).create(provider="anthropic", name="Main", api_key="sk-ant-1")
        await db.commit()

    saved = await agent_config_client.put(
        "/api/v1/agent/session-defaults",
        json={
            "source_kind": "provider",
            "provider_id": "anthropic",
            "model": "claude-sonnet-4-6",
            "wire_protocol": "anthropic",
            "engine_kind": "claude_code",
            "reasoning_effort": "high",
            "permission_mode": "auto",
        },
    )
    assert saved.status_code == 200
    assert saved.json()["source_kind"] == "provider"
    assert saved.json()["provider_id"] == "anthropic"
    assert saved.json()["model"] == "claude-sonnet-4-6"

    cap = await agent_config_client.get(
        "/api/v1/agent/model-capabilities",
        params={"source_kind": "provider", "provider_id": "anthropic", "model": "claude-sonnet-4-6"},
    )
    assert cap.status_code == 200
    assert cap.json()["provider_id"] == "anthropic"

    first = await agent_config_client.post(
        "/api/v1/agent/connections",
        json={
            "auth_mode": "oauth",
            "engine_kind": "claude_code",
            "display_name": "First direct",
        },
    )
    assert first.status_code == 201
    assert first.json()["is_active"]
    preserved = (await agent_config_client.get("/api/v1/agent/session-defaults")).json()
    assert preserved == saved.json()
    active = (
        await agent_config_client.post(
            "/api/v1/agent/connections",
            json={"auth_mode": "oauth", "engine_kind": "claude_code", "display_name": "Sub", "activate": True},
        )
    ).json()
    defaults = (await agent_config_client.get("/api/v1/agent/session-defaults")).json()
    assert defaults["reasoning_effort"] is None
    assert defaults["permission_mode"] == "auto"
    assert defaults["source_kind"] == "direct"
    assert defaults["connection_id"] == active["id"]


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
        ("POST", "/connections", {"engine_kind": "claude_code", "auth_mode": "oauth", "cli_path": "/bin/sh"}),
        ("PATCH", "/connections/1", {"cli_path": "/bin/sh"}),
        ("DELETE", "/connections/1", None),
        ("POST", "/connections/1/activate", None),
        ("GET", "/oauth/probe?cli_path=/bin/sh", None),
        ("POST", "/oauth/login", {"cli_path": "/bin/sh"}),
        ("POST", "/oauth/login/x/callback", {"code": "c"}),
        ("PUT", "/session-defaults", {}),
        ("POST", "/connections/1/test", None),
        ("GET", "/limits", None),
        ("GET", "/connections/1/limits", None),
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
    assert (await agent_config_client.get("/api/v1/agent/connections")).status_code == 200
    response = await agent_config_client.request(method, url, json=body)
    assert response.status_code == 403
    assert (await agent_config_client.get("/api/v1/agent/connections")).json()["connections"] == []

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
async def test_unsafe_fallback_cli_path_during_probe_is_422_not_500(agent_config_app, agent_config_client) -> None:
    class UnsafeProbeDriver(FakeEngineDriver):
        async def probe_auth(self, *args, **kwargs):
            raise CliPathUnsafeError("Refusing executable inside project directory")

        async def start_oauth_login(self, *args, **kwargs):
            raise CliPathUnsafeError("Refusing executable inside project directory")

    registry = DriverRegistry({"claude_code": UnsafeProbeDriver(engine_kind="claude_code")})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry

    probe = await agent_config_client.get("/api/v1/agent/oauth/probe")
    login = await agent_config_client.post("/api/v1/agent/oauth/login", json={})
    created = await agent_config_client.post(
        "/api/v1/agent/connections", json={"auth_mode": "oauth", "engine_kind": "claude_code"}
    )
    assert probe.status_code == login.status_code == created.status_code == 422


@pytest.mark.asyncio
async def test_legacy_api_key_create_without_auth_mode_is_rejected_without_echoing_secret(
    agent_config_client,
) -> None:
    secret = "sk-legacy-secret-do-not-echo"
    resp = await agent_config_client.post(
        "/api/v1/agent/connections",
        json={"preset_id": "deepseek", "api_key": secret, "base_url": "https://api.deepseek.com/anthropic"},
    )
    assert resp.status_code == 422
    assert secret not in resp.text
    assert (await agent_config_client.get("/api/v1/agent/connections")).json()["connections"] == []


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
        "/api/v1/agent/connections",
        json={"auth_mode": "local_acp", "engine_kind": "acp", "cli_path": sys.executable, "display_name": "Bad ACP"},
    )
    assert created.status_code == 201
    conn_id = created.json()["id"]

    tested = await agent_config_client.post(f"/api/v1/agent/connections/{conn_id}/test")
    assert tested.status_code == 200
    payload = tested.json()
    assert payload["overall"] == "fail"
    assert payload["diagnosis"] == "acp_handshake_failed"
    assert payload["messages_probe"]["success"] is False


@pytest.mark.asyncio
async def test_session_defaults_show_available_claude_permission_modes(agent_config_client, monkeypatch) -> None:
    set_effective_uid(monkeypatch, 0)
    path = "/api/v1/agent/session-defaults"
    initial = await agent_config_client.get(path)
    updated = await agent_config_client.put(path, json={"permission_mode": "full-access"})
    for response in (initial, updated):
        assert response.status_code == 200
        body = response.json()
        assert body["permission_mode"] == "auto-accept-edits"
        assert body["capabilities"]["supported_permission_modes"] == ["approval-required", "auto-accept-edits"]
