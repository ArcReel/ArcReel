"""Agent config 路由测试。"""

from __future__ import annotations

import sys

import httpx2
import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient

from lib.agent.cli_lifecycle import CliPathUnsafeError
from lib.config.repository import SystemSettingRepository
from lib.db import get_async_session
from lib.db.repositories.agent_connection_repo import AgentConnectionRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from server.agent_runtime.driver import DriverRegistry
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver
from server.agent_runtime.fake_driver import FakeEngineDriver
from server.auth import EMBEDDED_AGENT_SUB, CurrentUserInfo, get_current_user
from server.error_handlers import register_error_handlers
from server.routers import agent_config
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
    """No dependency override → real auth applies → expects 401/403."""
    bind_session_factory(monkeypatch, db_factory)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    app = _make_app(db_factory)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.mark.asyncio
async def test_list_preset_providers_returns_catalog(agent_config_client) -> None:
    resp = await agent_config_client.get("/api/v1/agent/preset-providers")
    assert resp.status_code == 200
    data = resp.json()
    assert "providers" in data
    assert "custom_sentinel_id" in data
    assert data["custom_sentinel_id"] == "__custom__"
    ids = [p["id"] for p in data["providers"]]
    assert "deepseek" in ids
    assert "anthropic-official" in ids
    deepseek = next(p for p in data["providers"] if p["id"] == "deepseek")
    assert deepseek["messages_url"] == "https://api.deepseek.com/anthropic"
    assert deepseek["discovery_url"] == "https://api.deepseek.com"
    assert deepseek["default_model"] == "deepseek-v4-pro"
    assert deepseek["icon_key"] == "DeepSeek"
    arcreel = next(p for p in data["providers"] if p["id"] == "arcreel")
    assert arcreel["is_recommended"] is True
    assert arcreel["api_key_url"] == "https://api.arc-reel.com/"


@pytest.mark.asyncio
async def test_list_preset_providers_requires_auth(unauth_client) -> None:
    resp = await unauth_client.get("/api/v1/agent/preset-providers")
    assert resp.status_code in (401, 403)


@pytest.mark.asyncio
async def test_list_credentials_initially_empty(agent_config_client) -> None:
    resp = await agent_config_client.get("/api/v1/agent/connections")
    assert resp.status_code == 200
    assert resp.json() == {"connections": []}


@pytest.mark.asyncio
async def test_create_with_preset(agent_config_client) -> None:
    body = {"preset_id": "deepseek", "api_key": "sk-testkey12345"}
    resp = await agent_config_client.post("/api/v1/agent/connections", json=body)
    assert resp.status_code == 201
    cred = resp.json()
    assert cred["preset_id"] == "deepseek"
    assert cred["base_url"] == "https://api.deepseek.com/anthropic"
    assert cred["model"] == "deepseek-v4-pro"
    assert cred["display_name"] == "DeepSeek"
    assert cred["api_key_masked"].startswith("sk-")
    assert cred["icon_key"] == "DeepSeek"
    assert cred["is_active"] is True


@pytest.mark.asyncio
async def test_create_custom_requires_base_url(agent_config_client) -> None:
    body = {"preset_id": "__custom__", "api_key": "sk"}
    resp = await agent_config_client.post("/api/v1/agent/connections", json=body)
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_create_custom_with_base_url(agent_config_client) -> None:
    body = {
        "preset_id": "__custom__",
        "display_name": "My Proxy",
        "base_url": "https://proxy.example.com/anthropic",
        "api_key": "sk",
        "model": "claude-sonnet-4",
    }
    resp = await agent_config_client.post("/api/v1/agent/connections", json=body)
    assert resp.status_code == 201
    assert resp.json()["base_url"] == "https://proxy.example.com/anthropic"
    assert resp.json()["icon_key"] in (None, "claude")


@pytest.mark.asyncio
async def test_create_normalizes_full_messages_endpoint(agent_config_client) -> None:
    """预设凭证覆盖 base_url 时，整条 messages 端点归一为调用根后入库。"""
    body = {
        "preset_id": "deepseek",
        "base_url": "https://proxy.internal/anthropic/v1/messages",
        "api_key": "sk",
    }
    resp = await agent_config_client.post("/api/v1/agent/connections", json=body)
    assert resp.status_code == 201
    assert resp.json()["base_url"] == "https://proxy.internal/anthropic"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "base_url",
    [
        "https://relay.example.com/anthropic?api_key=sk-x",
        "https://x/a#frag",
        "https://u:p@x/a",
        "x.example.com",
    ],
)
async def test_create_rejects_unsupported_base_url(agent_config_client, base_url: str) -> None:
    """保存入口拒绝带 query / fragment / userinfo 或缺 scheme 的地址，文案不回显 query 值。"""
    resp = await agent_config_client.post(
        "/api/v1/agent/connections",
        json={"preset_id": "__custom__", "base_url": base_url, "api_key": "sk"},
    )
    assert resp.status_code == 422
    assert "sk-x" not in resp.text


@pytest.mark.asyncio
async def test_update_normalizes_full_messages_endpoint(agent_config_client) -> None:
    """PATCH 的 base_url 与 POST 走同一归一：整条 messages 端点入库为调用根。"""
    cred = (
        await agent_config_client.post(
            "/api/v1/agent/connections",
            json={"preset_id": "deepseek", "api_key": "sk"},
        )
    ).json()
    resp = await agent_config_client.patch(
        f"/api/v1/agent/connections/{cred['id']}",
        json={"base_url": "https://proxy.internal/anthropic/v1/messages/"},
    )
    assert resp.status_code == 200
    assert resp.json()["base_url"] == "https://proxy.internal/anthropic"


@pytest.mark.asyncio
async def test_update_rejects_unsupported_base_url(agent_config_client) -> None:
    cred = (
        await agent_config_client.post(
            "/api/v1/agent/connections",
            json={"preset_id": "deepseek", "api_key": "sk"},
        )
    ).json()
    resp = await agent_config_client.patch(
        f"/api/v1/agent/connections/{cred['id']}",
        json={"base_url": "https://relay.example.com/anthropic?api_key=sk-x"},
    )
    assert resp.status_code == 422
    assert "sk-x" not in resp.text


@pytest.mark.asyncio
async def test_test_connection_rejects_unsupported_base_url(agent_config_client) -> None:
    """测试连接入口同样在探测前 422，不发任何出站请求。"""
    resp = await agent_config_client.post(
        "/api/v1/agent/test-connection",
        json={"preset_id": "__custom__", "api_key": "sk", "base_url": "https://x/a?api_key=sk-x"},
    )
    assert resp.status_code == 422
    assert "sk-x" not in resp.text


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["openai_chat", "openai_responses", "gemini"])
async def test_non_anthropic_test_connection_rejects_metadata_destination(agent_config_client, protocol) -> None:
    """非 Anthropic 协议的测试连接经出站守卫：落在云元数据地址的 base_url 在发出前 422。"""
    resp = await agent_config_client.post(
        "/api/v1/agent/test-connection",
        json={"protocol": protocol, "api_key": "sk-meta", "base_url": "http://169.254.169.254/v1"},
    )
    assert resp.status_code == 422
    assert "sk-meta" not in resp.text


@pytest.mark.asyncio
@pytest.mark.parametrize("base_url", ["https://relay.example.com:99999/v1", "https://relay.example.com:abc/v1"])
async def test_non_anthropic_base_url_with_malformed_port_is_rejected(agent_config_client, base_url: str) -> None:
    """非法端口在解析阶段就以 422 拒绝，不落成 500。"""
    resp = await agent_config_client.post(
        "/api/v1/agent/test-connection",
        json={"protocol": "openai_chat", "api_key": "sk-port", "base_url": base_url},
    )
    assert resp.status_code == 422
    assert "sk-port" not in resp.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("base_url", "expected"),
    [
        ("https://generativelanguage.googleapis.com", "https://generativelanguage.googleapis.com/v1beta/models"),
        ("https://relay.example.com/gemini/v1beta", "https://relay.example.com/gemini/v1beta/models"),
        ("https://relay.example.com/v1", "https://relay.example.com/v1/models"),
    ],
)
async def test_gemini_probe_targets_the_versioned_models_endpoint(
    agent_config_client, monkeypatch, base_url: str, expected: str
) -> None:
    """Gemini 探测与 SDK 对齐：根地址补 /v1beta，已带版本段的地址不重复追加。"""
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(str(request.url))
        return httpx2.Response(200, json={"models": []})

    monkeypatch.setattr(
        agent_config, "artifact_http_client", lambda **kw: httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    )
    await agent_config_client.post(
        "/api/v1/agent/test-connection",
        json={"protocol": "gemini", "api_key": "sk-gem", "base_url": base_url},
    )
    assert seen == [expected]


async def _seed_custom_provider(db_factory, *, base_url: str, api_key: str) -> int:
    async with db_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="Relay",
            discovery_format="anthropic",
            base_url=base_url,
            api_key=api_key,
        )
        await session.commit()
        return provider.id


async def _stored_credential(db_factory, cred_id: int):
    async with db_factory() as session:
        cred = await AgentConnectionRepository(session).get(cred_id)
        assert cred is not None
        return cred


@pytest.mark.asyncio
async def test_create_from_custom_provider_copies_its_key_and_base_url(agent_config_client, db_factory) -> None:
    """从自定义供应商导入：服务端复制该供应商的 base_url 与 api_key，响应只含掩码。"""
    provider_id = await _seed_custom_provider(
        db_factory, base_url="https://relay.example.com/anthropic", api_key="sk-provider-secret"
    )
    resp = await agent_config_client.post(
        "/api/v1/agent/connections",
        json={"preset_id": "__custom__", "from_custom_provider_id": provider_id},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["base_url"] == "https://relay.example.com/anthropic"
    assert "sk-provider-secret" not in resp.text
    stored = await _stored_credential(db_factory, body["id"])
    assert stored.api_key == "sk-provider-secret"
    assert stored.base_url == "https://relay.example.com/anthropic"


@pytest.mark.asyncio
async def test_create_from_custom_provider_prefers_request_base_url(agent_config_client, db_factory) -> None:
    """请求显式给出 base_url 时以请求为准，密钥仍取自供应商。"""
    provider_id = await _seed_custom_provider(db_factory, base_url="https://relay.example.com", api_key="sk-p")
    resp = await agent_config_client.post(
        "/api/v1/agent/connections",
        json={
            "preset_id": "__custom__",
            "from_custom_provider_id": provider_id,
            "base_url": "https://relay.example.com/anthropic/v1/messages",
        },
    )
    assert resp.status_code == 201
    stored = await _stored_credential(db_factory, resp.json()["id"])
    assert stored.base_url == "https://relay.example.com/anthropic"
    assert stored.api_key == "sk-p"


@pytest.mark.asyncio
async def test_create_from_custom_provider_rejects_explicit_api_key(agent_config_client, db_factory) -> None:
    provider_id = await _seed_custom_provider(db_factory, base_url="https://relay.example.com", api_key="sk-p")
    resp = await agent_config_client.post(
        "/api/v1/agent/connections",
        json={"preset_id": "__custom__", "from_custom_provider_id": provider_id, "api_key": "sk-other"},
    )
    assert resp.status_code == 422
    listing = (await agent_config_client.get("/api/v1/agent/connections")).json()
    assert listing == {"connections": []}


@pytest.mark.asyncio
async def test_create_without_api_key_or_provider_rejected(agent_config_client) -> None:
    resp = await agent_config_client.post(
        "/api/v1/agent/connections",
        json={"preset_id": "__custom__", "base_url": "https://relay.example.com"},
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_create_from_unknown_custom_provider_returns_404(agent_config_client) -> None:
    resp = await agent_config_client.post(
        "/api/v1/agent/connections",
        json={"preset_id": "__custom__", "from_custom_provider_id": 99999},
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_create_from_custom_provider_without_key_rejected(agent_config_client, db_factory) -> None:
    """未配置密钥的供应商不能作为 Agent 凭据来源。"""
    provider_id = await _seed_custom_provider(db_factory, base_url="https://relay.example.com", api_key="")
    resp = await agent_config_client.post(
        "/api/v1/agent/connections",
        json={"preset_id": "__custom__", "from_custom_provider_id": provider_id},
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_create_unknown_preset_rejected(agent_config_client) -> None:
    resp = await agent_config_client.post(
        "/api/v1/agent/connections",
        json={"preset_id": "nonexistent", "api_key": "sk"},
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_patch_credential(agent_config_client) -> None:
    created = (
        await agent_config_client.post(
            "/api/v1/agent/connections",
            json={"preset_id": "deepseek", "api_key": "sk1"},
        )
    ).json()
    cid = created["id"]
    resp = await agent_config_client.patch(
        f"/api/v1/agent/connections/{cid}",
        json={"display_name": "Renamed", "api_key": "sk2"},
    )
    assert resp.status_code == 200
    assert resp.json()["display_name"] == "Renamed"


def _tiers(cred: dict) -> dict[str, dict]:
    return {tier["tier"]: {k: v for k, v in tier.items() if k != "tier"} for tier in cred["tiers"]}


async def test_saved_credential_reports_multiplier_and_the_pricing_status_of_each_tier(agent_config_client) -> None:
    resp = await agent_config_client.post(
        "/api/v1/agent/connections",
        json={"preset_id": "deepseek", "api_key": "sk", "haiku_model": "my-private-llm", "multiplier": 0},
    )
    assert resp.status_code == 201

    (cred,) = (await agent_config_client.get("/api/v1/agent/connections")).json()["connections"]
    assert cred["multiplier"] == 0
    main = {
        "model_name": "deepseek-v4-pro",
        "entry_display_name": "DeepSeek V4 Pro",
        "manually_bound": False,
        "binding_stale": False,
        "priced": True,
    }
    assert _tiers(cred) == {
        "model": main,
        "haiku": {
            "model_name": "my-private-llm",
            "entry_display_name": None,
            "manually_bound": False,
            "binding_stale": False,
            "priced": False,
        },
        "sonnet": main,
        "opus": main,
        "subagent": main,
    }


async def test_official_preset_leaves_blank_tiers_to_the_cli(agent_config_client) -> None:
    resp = await agent_config_client.post(
        "/api/v1/agent/connections",
        json={"preset_id": "anthropic-official", "api_key": "sk", "model": "claude-sonnet-4-6"},
    )

    tiers = _tiers(resp.json())
    assert tiers["model"]["entry_display_name"] == "Claude Sonnet 4.6"
    assert tiers["haiku"] == {
        "model_name": None,
        "entry_display_name": None,
        "manually_bound": False,
        "binding_stale": False,
        "priced": False,
    }


async def test_a_tier_binding_takes_precedence_over_the_model_name(agent_config_client, db_factory) -> None:
    created = (
        await agent_config_client.post(
            "/api/v1/agent/connections",
            json={"preset_id": "__custom__", "base_url": "https://gw.example.com", "api_key": "sk", "model": "gw-llm"},
        )
    ).json()
    async with db_factory() as session:
        await AgentConnectionRepository(session).update(
            created["id"], tier_bindings={"model": "anthropic/claude-haiku-4-5", "opus": "acme/gone"}
        )
        await session.commit()

    (cred,) = (await agent_config_client.get("/api/v1/agent/connections")).json()["connections"]
    tiers = _tiers(cred)
    assert tiers["model"] == {
        "model_name": "gw-llm",
        "entry_display_name": "Claude Haiku 4.5",
        "manually_bound": True,
        "binding_stale": False,
        "priced": True,
    }
    assert tiers["opus"]["manually_bound"] is False
    assert tiers["opus"]["binding_stale"] is True


async def _create_gateway_credential(client, **extra) -> dict:
    resp = await client.post(
        "/api/v1/agent/connections",
        json={
            "preset_id": "__custom__",
            "base_url": "https://gw.example.com",
            "api_key": "sk",
            "model": "gw-llm",
            **extra,
        },
    )
    assert resp.status_code == 201
    return resp.json()


async def test_create_connection_rejects_relative_state_dir(agent_config_client):
    url = "/api/v1/agent/connections"
    response = await agent_config_client.post(
        url, json={"auth_mode": "subscription", "state_dir": "profiles/demo", "account_ref": "a", "account_label": "A"}
    )
    assert response.status_code == 422
    assert (await agent_config_client.get(url)).json()["connections"] == []


@pytest.mark.parametrize(("method", "endpoint", "field"), [("POST", "login", "json"), ("GET", "probe", "params")])
async def test_oauth_rejects_relative_state_dir_before_spawning_cli(
    agent_config_app, agent_config_client, monkeypatch, method, endpoint, field
):
    async def unexpected_spawn(*args, **kwargs):
        pytest.fail(f"Unexpected CLI invocation for {endpoint}")

    stub_cli_spawn(monkeypatch, unexpected_spawn)
    registry = DriverRegistry({"claude_code": ClaudeCodeDriver(default_cli_path=sys.executable)})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    response = await agent_config_client.request(
        method, f"/api/v1/agent/oauth/{endpoint}", **{field: {"state_dir": "profiles/demo"}}
    )
    assert response.status_code == 422


async def test_relative_update_preserves_home_relative_state_dir(agent_config_client):
    created = await _create_gateway_credential(agent_config_client, state_dir="~/profiles/demo")
    assert created["state_dir"] == "~/profiles/demo"
    url = "/api/v1/agent/connections"
    response = await agent_config_client.patch(f"{url}/{created['id']}", json={"state_dir": "profiles/other"})
    assert response.status_code == 422
    (stored,) = (await agent_config_client.get(url)).json()["connections"]
    assert stored["state_dir"] == created["state_dir"]


async def test_api_key_subscription_does_not_report_host_oauth_limits(agent_config_client, agent_config_app):
    registry = DriverRegistry({"claude_code": FakeEngineDriver(engine_kind="claude_code")})
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    gateway = await _create_gateway_credential(agent_config_client, billing_mode="subscription")

    accounts = await agent_config_client.get("/api/v1/agent/limits")
    individual = await agent_config_client.get(f"/api/v1/agent/connections/{gateway['id']}/limits")

    assert accounts.status_code == individual.status_code == 200
    (account,) = accounts.json()["accounts"]
    assert account["connection_id"] == gateway["id"]
    assert account["windows"] == individual.json()["windows"] == []


async def test_binding_a_catalog_entry_prices_an_unpriced_tier_and_unbinding_reverts_it(agent_config_client) -> None:
    created = await _create_gateway_credential(agent_config_client)
    assert _tiers(created)["model"]["priced"] is False

    bound = await agent_config_client.put(
        f"/api/v1/agent/connections/{created['id']}/tiers/model/binding",
        json={"entry_binding": "anthropic/claude-haiku-4-5"},
    )

    assert bound.status_code == 200
    tiers = _tiers(bound.json())
    assert tiers["model"] == {
        "model_name": "gw-llm",
        "entry_display_name": "Claude Haiku 4.5",
        "manually_bound": True,
        "binding_stale": False,
        "priced": True,
    }
    assert tiers["haiku"]["manually_bound"] is False
    assert tiers["haiku"]["priced"] is False
    (listed,) = (await agent_config_client.get("/api/v1/agent/connections")).json()["connections"]
    assert _tiers(listed)["model"]["priced"] is True

    unbound = await agent_config_client.delete(f"/api/v1/agent/connections/{created['id']}/tiers/model/binding")

    assert unbound.status_code == 200
    assert _tiers(unbound.json())["model"] == {
        "model_name": "gw-llm",
        "entry_display_name": None,
        "manually_bound": False,
        "binding_stale": False,
        "priced": False,
    }


async def test_binding_an_entry_missing_from_the_catalog_is_rejected_and_stores_nothing(agent_config_client) -> None:
    created = await _create_gateway_credential(agent_config_client)

    for ref in ("acme/gone", "not-a-binding", " "):
        resp = await agent_config_client.put(
            f"/api/v1/agent/connections/{created['id']}/tiers/model/binding", json={"entry_binding": ref}
        )
        assert resp.status_code == 422

    (listed,) = (await agent_config_client.get("/api/v1/agent/connections")).json()["connections"]
    assert not any(t["manually_bound"] or t["binding_stale"] for t in listed["tiers"])


async def test_binding_endpoints_return_404_for_an_unknown_credential(agent_config_client) -> None:
    put = await agent_config_client.put(
        "/api/v1/agent/connections/999/tiers/model/binding", json={"entry_binding": "anthropic/claude-haiku-4-5"}
    )
    delete = await agent_config_client.delete("/api/v1/agent/connections/999/tiers/model/binding")

    assert (put.status_code, delete.status_code) == (404, 404)


async def test_saving_a_credential_can_submit_tier_bindings(agent_config_client) -> None:
    created = await _create_gateway_credential(
        agent_config_client,
        tier_bindings={"model": "anthropic/claude-haiku-4-5", "opus": "anthropic/claude-sonnet-4-6", "haiku": None},
    )
    tiers = _tiers(created)
    assert tiers["model"]["entry_display_name"] == "Claude Haiku 4.5"
    assert tiers["opus"]["entry_display_name"] == "Claude Sonnet 4.6"
    assert tiers["haiku"]["manually_bound"] is False

    resp = await agent_config_client.patch(
        f"/api/v1/agent/connections/{created['id']}",
        json={"tier_bindings": {"opus": None, "sonnet": "anthropic/claude-haiku-4-5"}},
    )

    assert resp.status_code == 200
    tiers = _tiers(resp.json())
    assert tiers["model"]["manually_bound"] is True
    assert tiers["opus"]["manually_bound"] is False
    assert tiers["sonnet"]["entry_display_name"] == "Claude Haiku 4.5"


async def test_saving_a_credential_with_an_unknown_binding_is_rejected_without_creating_it(agent_config_client) -> None:
    resp = await agent_config_client.post(
        "/api/v1/agent/connections",
        json={"preset_id": "deepseek", "api_key": "sk", "tier_bindings": {"model": "acme/gone"}},
    )

    assert resp.status_code == 422
    assert (await agent_config_client.get("/api/v1/agent/connections")).json()["connections"] == []


async def test_a_stale_binding_to_a_delisted_entry_can_still_be_unbound(agent_config_client, db_factory) -> None:
    created = await _create_gateway_credential(agent_config_client)
    async with db_factory() as session:
        await AgentConnectionRepository(session).update(created["id"], tier_bindings={"model": "acme/gone"})
        await session.commit()

    (listed,) = (await agent_config_client.get("/api/v1/agent/connections")).json()["connections"]
    assert _tiers(listed)["model"]["manually_bound"] is False
    assert _tiers(listed)["model"]["binding_stale"] is True

    assert (
        await agent_config_client.patch(f"/api/v1/agent/connections/{created['id']}", json={"multiplier": 2})
    ).status_code == 200

    resp = await agent_config_client.delete(f"/api/v1/agent/connections/{created['id']}/tiers/model/binding")

    assert resp.status_code == 200
    assert _tiers(resp.json())["model"]["binding_stale"] is False
    async with db_factory() as session:
        assert (await AgentConnectionRepository(session).get(created["id"])).tier_bindings is None


async def test_patch_updates_the_multiplier_and_rejects_negative_values(agent_config_client) -> None:
    cid = (
        await agent_config_client.post("/api/v1/agent/connections", json={"preset_id": "deepseek", "api_key": "sk"})
    ).json()["id"]

    assert (
        await agent_config_client.patch(f"/api/v1/agent/connections/{cid}", json={"multiplier": -1})
    ).status_code == 422
    resp = await agent_config_client.patch(f"/api/v1/agent/connections/{cid}", json={"multiplier": 0.6})
    assert resp.status_code == 200
    assert resp.json()["multiplier"] == 0.6


@pytest.mark.asyncio
async def test_delete_active_blocked(agent_config_client) -> None:
    created = (
        await agent_config_client.post(
            "/api/v1/agent/connections",
            json={"preset_id": "deepseek", "api_key": "sk"},
        )
    ).json()
    resp = await agent_config_client.delete(f"/api/v1/agent/connections/{created['id']}")
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_delete_nonexistent_returns_404(agent_config_client) -> None:
    resp = await agent_config_client.delete("/api/v1/agent/connections/9999")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_delete_inactive_returns_204(agent_config_client) -> None:
    await agent_config_client.post(
        "/api/v1/agent/connections",
        json={"preset_id": "deepseek", "api_key": "sk-A"},
    )
    second = (
        await agent_config_client.post(
            "/api/v1/agent/connections",
            json={"preset_id": "kimi", "api_key": "sk-B", "activate": False},
        )
    ).json()
    resp = await agent_config_client.delete(f"/api/v1/agent/connections/{second['id']}")
    assert resp.status_code == 204


@pytest.mark.asyncio
async def test_activate_credential_switches(agent_config_client, monkeypatch) -> None:
    a = (
        await agent_config_client.post(
            "/api/v1/agent/connections",
            json={"preset_id": "deepseek", "api_key": "sk-A"},
        )
    ).json()
    b = (
        await agent_config_client.post(
            "/api/v1/agent/connections",
            json={"preset_id": "kimi", "api_key": "sk-B", "activate": False},
        )
    ).json()
    assert a["is_active"] is True
    assert b["is_active"] is False

    resp = await agent_config_client.post(f"/api/v1/agent/connections/{b['id']}/activate")
    assert resp.status_code == 200
    assert resp.json() == {"active_id": b["id"]}

    listing = (await agent_config_client.get("/api/v1/agent/connections")).json()["connections"]
    flags = {c["id"]: c["is_active"] for c in listing}
    assert flags[a["id"]] is False
    assert flags[b["id"]] is True


@pytest.mark.asyncio
async def test_activate_unknown_id(agent_config_client) -> None:
    resp = await agent_config_client.post("/api/v1/agent/connections/99999/activate")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_test_connection_draft_calls_run_test(agent_config_client, monkeypatch) -> None:
    """POST /agent/test-connection 调 run_test 并把结果序列化为 JSON。"""
    from unittest.mock import AsyncMock

    from lib.config import anthropic_probe as probe_mod

    expected = probe_mod.TestConnectionResponse(
        overall="ok",
        messages_probe=probe_mod.ProbeResult(success=True, status_code=200, latency_ms=10, error=None),
        diagnosis=None,
        suggestion=None,
        messages_url="https://api.deepseek.com/anthropic/v1/messages",
    )
    fake = AsyncMock(return_value=expected)
    monkeypatch.setattr("server.routers.agent_config.run_test", fake)

    resp = await agent_config_client.post(
        "/api/v1/agent/test-connection",
        json={"preset_id": "deepseek", "api_key": "sk", "model": None, "base_url": None},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["overall"] == "ok"
    assert body["messages_probe"]["success"] is True
    assert body["messages_url"] == "https://api.deepseek.com/anthropic/v1/messages"
    assert "discovery_probe" not in body
    assert "derived_discovery_root" not in body
    fake.assert_awaited_once()


@pytest.mark.asyncio
async def test_test_credential_uses_stored(agent_config_client, monkeypatch) -> None:
    from unittest.mock import AsyncMock

    from lib.config import anthropic_probe as probe_mod

    expected = probe_mod.TestConnectionResponse(
        overall="fail",
        messages_probe=probe_mod.ProbeResult(success=False, status_code=401, latency_ms=12, error="bad"),
        diagnosis=probe_mod.DiagnosisCode.AUTH_FAILED,
        suggestion=None,
        messages_url="https://api.deepseek.com/anthropic/v1/messages",
    )
    fake = AsyncMock(return_value=expected)
    monkeypatch.setattr("server.routers.agent_config.run_test", fake)

    cred = (
        await agent_config_client.post(
            "/api/v1/agent/connections",
            json={"preset_id": "deepseek", "api_key": "sk-stored"},
        )
    ).json()
    resp = await agent_config_client.post(f"/api/v1/agent/connections/{cred['id']}/test")
    assert resp.status_code == 200
    body = resp.json()
    assert body["overall"] == "fail"
    assert body["diagnosis"] == "auth_failed"
    fake.assert_awaited_once()
    kwargs = fake.await_args.kwargs
    assert kwargs["api_key"] == "sk-stored"
    assert kwargs["preset_id"] == "deepseek"


@pytest.mark.asyncio
async def test_session_defaults_and_model_capabilities_endpoints(agent_config_client) -> None:
    cred_a = (
        await agent_config_client.post(
            "/api/v1/agent/connections",
            json={"preset_id": "deepseek", "api_key": "sk-a", "model": "deepseek-v4-pro"},
        )
    ).json()
    cred_b = (
        await agent_config_client.post(
            "/api/v1/agent/connections",
            json={"preset_id": "anthropic-official", "api_key": "sk-b", "model": "claude-sonnet-4-6"},
        )
    ).json()

    initial = await agent_config_client.get("/api/v1/agent/session-defaults")
    assert initial.status_code == 200
    assert initial.json()["connection_id"] == cred_a["id"]
    assert initial.json()["model"] == "deepseek-v4-pro"
    assert initial.json()["reasoning_effort"] is None

    updated = await agent_config_client.put(
        "/api/v1/agent/session-defaults",
        json={"connection_id": cred_b["id"], "model": "custom-unlisted", "reasoning_effort": "xhigh"},
    )
    assert updated.status_code == 200
    assert updated.json()["connection_id"] == cred_b["id"]
    assert updated.json()["model"] == "custom-unlisted"
    assert updated.json()["reasoning_effort"] == "xhigh"

    creds = (await agent_config_client.get("/api/v1/agent/connections")).json()["connections"]
    active_ids = [c["id"] for c in creds if c["is_active"]]
    assert active_ids == [cred_a["id"]]

    cap = await agent_config_client.get(
        "/api/v1/agent/model-capabilities",
        params={"connection_id": cred_b["id"], "model": "custom-unlisted"},
    )
    assert cap.status_code == 200
    cap_body = cap.json()
    assert cap_body["effective_model"] == "custom-unlisted"
    assert cap_body["reasoning_efforts_known"] is False
    assert cap_body["allowed_reasoning_efforts"] == ["off", "low", "medium", "high", "xhigh", "max"]
    assert cap_body["hide_reasoning_effort"] is False

    bad_effort = await agent_config_client.put(
        "/api/v1/agent/session-defaults",
        json={"connection_id": cred_b["id"], "model": "custom-unlisted", "reasoning_effort": "ultra"},
    )
    assert bad_effort.status_code == 422

    null_cred = await agent_config_client.put(
        "/api/v1/agent/session-defaults",
        json={"connection_id": None, "model": "custom-unlisted"},
    )
    assert null_cred.status_code == 400

    reactivate_same = await agent_config_client.post(f"/api/v1/agent/connections/{cred_a['id']}/activate")
    assert reactivate_same.status_code == 200
    after_same_activate = await agent_config_client.get("/api/v1/agent/session-defaults")
    assert after_same_activate.status_code == 200
    assert after_same_activate.json()["connection_id"] == cred_b["id"]
    assert after_same_activate.json()["model"] == "custom-unlisted"
    assert after_same_activate.json()["reasoning_effort"] == "xhigh"

    act = await agent_config_client.post(f"/api/v1/agent/connections/{cred_b['id']}/activate")
    assert act.status_code == 200
    after_activate = await agent_config_client.get("/api/v1/agent/session-defaults")
    assert after_activate.status_code == 200
    assert after_activate.json()["connection_id"] == cred_b["id"]
    assert after_activate.json()["model"] == "claude-sonnet-4-6"
    assert after_activate.json()["reasoning_effort"] is None


@pytest.mark.asyncio
async def test_protocols_engines_and_subscription_connection_endpoints(agent_config_client) -> None:
    protos = await agent_config_client.get("/api/v1/agent/protocols")
    assert protos.status_code == 200
    routes = protos.json()["protocols"]
    assert any(r["protocol"] == "anthropic" and r["default_engine_kind"] == "claude_code" for r in routes)

    engines = await agent_config_client.get("/api/v1/agent/engines")
    assert engines.status_code == 200
    assert any(e["engine_kind"] == "claude_code" for e in engines.json()["engines"])

    sub = await agent_config_client.post(
        "/api/v1/agent/connections",
        json={
            "auth_mode": "subscription",
            "engine_kind": "claude_code",
            "display_name": "Claude Subscription",
            "account_ref": "claude.ai:org-demo:acct-demo",
            "account_label": "Demo account",
        },
    )
    assert sub.status_code == 201
    body = sub.json()
    assert body["auth_mode"] == "subscription"
    assert body["billing_mode"] == "subscription"
    assert body["account_ref"] == "claude.ai:org-demo:acct-demo"


@pytest.mark.parametrize(("protocol", "engine_kind"), [("openai_chat", "claude_code"), ("openai_responses", None)])
async def test_create_rejects_unrunnable_engine(agent_config_client, agent_config_app, protocol, engine_kind):
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: DriverRegistry(
        {"claude_code": ClaudeCodeDriver()}
    )
    url = "/api/v1/agent/connections"
    response = await agent_config_client.post(
        url,
        json={
            "protocol": protocol,
            "engine_kind": engine_kind,
            "base_url": "https://example.com",
            "api_key": "sk",
        },
    )
    assert response.status_code == 422
    assert (await agent_config_client.get(url)).json()["connections"] == []


@pytest.mark.parametrize(("protocol", "engine_kind"), [("openai_chat", "claude_code"), ("openai_responses", "codex")])
async def test_existing_unrunnable_connection_rejected_on_edit_and_activate(
    agent_config_client, agent_config_app, db_factory, protocol, engine_kind
):
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: DriverRegistry(
        {"claude_code": ClaudeCodeDriver()}
    )
    url = "/api/v1/agent/connections"
    active = (await agent_config_client.post(url, json={"preset_id": "deepseek", "api_key": "sk"})).json()
    async with db_factory() as db:
        existing = await AgentConnectionRepository(db).create(
            display_name="Inactive", protocol=protocol, engine_kind=engine_kind
        )
        await db.commit()
        connection_id = existing.id
    edited = await agent_config_client.patch(f"{url}/{connection_id}", json={"display_name": "Edited"})
    assert edited.status_code == 422
    activated = await agent_config_client.post(f"{url}/{connection_id}/activate")
    assert activated.status_code == 422
    rows = (await agent_config_client.get(url)).json()["connections"]
    assert [c["id"] for c in rows if c["is_active"]] == [active["id"]]
    assert next(c["display_name"] for c in rows if c["id"] == connection_id) == "Inactive"


async def test_patch_rejects_incompatible_engine_override(agent_config_client):
    url = "/api/v1/agent/connections"
    conn = (await agent_config_client.post(url, json={"preset_id": "deepseek", "api_key": "sk"})).json()
    edited = await agent_config_client.patch(f"{url}/{conn['id']}", json={"engine_kind": "pi"})
    assert edited.status_code == 422
    assert (await agent_config_client.get(url)).json()["connections"][0]["engine_kind"] == "claude_code"


@pytest.mark.parametrize("value", ["", None])
async def test_patch_empty_engine_resets_to_protocol_default(agent_config_client, value):
    url = "/api/v1/agent/connections"
    conn = (await agent_config_client.post(url, json={"preset_id": "deepseek", "api_key": "sk"})).json()
    response = await agent_config_client.patch(f"{url}/{conn['id']}", json={"engine_kind": value})
    assert response.status_code == 200
    assert response.json()["engine_kind"] == "claude_code"
    assert response.json()["engine_override"] is False


async def test_patch_rejects_null_api_key_base_url(agent_config_client):
    url = "/api/v1/agent/connections"
    conn = (await agent_config_client.post(url, json={"preset_id": "deepseek", "api_key": "sk"})).json()
    response = await agent_config_client.patch(f"{url}/{conn['id']}", json={"base_url": None})
    assert response.status_code == 422
    assert (await agent_config_client.get(url)).json()["connections"][0]["base_url"] == conn["base_url"]


async def test_create_and_activate_clears_previous_session_defaults(agent_config_client):
    url = "/api/v1/agent/connections"
    first = (await agent_config_client.post(url, json={"preset_id": "deepseek", "api_key": "sk"})).json()
    defaults_url = "/api/v1/agent/session-defaults"
    saved = await agent_config_client.put(defaults_url, json={"connection_id": first["id"], "model": "previous"})
    assert saved.status_code == 200
    active = (
        await agent_config_client.post(
            url, json={"preset_id": "anthropic-official", "api_key": "sk", "model": "new-model", "activate": True}
        )
    ).json()
    defaults = (await agent_config_client.get(defaults_url)).json()
    assert defaults["connection_id"] == active["id"]
    assert defaults["model"] == active["model"]


async def test_registered_supported_override_can_be_reset_to_protocol_default(agent_config_client, agent_config_app):
    registry = DriverRegistry(
        {"codex": FakeEngineDriver(engine_kind="codex"), "pi": FakeEngineDriver(engine_kind="pi")}
    )
    agent_config_app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    url = "/api/v1/agent/connections"
    response = await agent_config_client.post(
        url,
        json={
            "protocol": "openai_responses",
            "engine_kind": "pi",
            "base_url": "https://example.com",
            "api_key": "sk",
        },
    )
    assert response.status_code == 201
    connection = response.json()
    assert connection["engine_kind"] == "pi"
    assert connection["engine_override"] is True
    reset = await agent_config_client.patch(f"{url}/{connection['id']}", json={"engine_kind": None})
    assert reset.status_code == 200
    assert reset.json()["engine_kind"] == "codex"
    assert reset.json()["engine_override"] is False


async def test_oauth_uses_instance_cli_path_without_request_override(
    agent_config_client, agent_config_app, db_factory, monkeypatch, tmp_path
):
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


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/connections", {"engine_kind": "claude_code", "auth_mode": "subscription", "cli_path": "/bin/sh"}),
        ("PATCH", "/connections/1", {"cli_path": "/bin/sh"}),
        ("PUT", "/connections/1/tiers/default/binding", {"model": "m"}),
        ("DELETE", "/connections/1/tiers/default/binding", None),
        ("DELETE", "/connections/1", None),
        ("POST", "/connections/1/activate", None),
        ("GET", "/oauth/probe?cli_path=/bin/sh", None),
        ("POST", "/oauth/login", {"cli_path": "/bin/sh"}),
        ("POST", "/oauth/login/x/callback", {"code": "c"}),
        ("PUT", "/session-defaults", {}),
        ("POST", "/test-connection", {"preset_id": "anthropic", "api_key": "k"}),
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


async def test_unsafe_fallback_cli_path_during_probe_is_422_not_500(agent_config_app, agent_config_client):
    """探测时回落到的 CLI 落在不安全目录：/oauth/probe、/oauth/login 与创建连接都返回 422。"""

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
        "/api/v1/agent/connections", json={"auth_mode": "subscription", "engine_kind": "claude_code"}
    )
    assert probe.status_code == login.status_code == created.status_code == 422


async def test_session_defaults_show_available_claude_permission_modes(agent_config_client, monkeypatch):
    set_effective_uid(monkeypatch, 0)
    path = "/api/v1/agent/session-defaults"
    initial = await agent_config_client.get(path)
    updated = await agent_config_client.put(path, json={"permission_mode": "full-access"})
    for response in (initial, updated):
        assert response.status_code == 200
        body = response.json()
        assert body["permission_mode"] == "auto-accept-edits"
        assert body["capabilities"]["supported_permission_modes"] == ["approval-required", "auto-accept-edits"]
