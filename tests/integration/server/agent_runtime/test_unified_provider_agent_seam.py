"""High-value Seam 1: Unified API provider Agent cutover, isolation, delegation, and least-privilege auth guards."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from lib.agent.session_config import MissingAgentConnectionError
from lib.config.env_keys import PROVIDER_SECRET_KEYS
from lib.db import get_async_session
from lib.db.base import Base
from lib.db.repositories.agent_connection_repo import AgentConnectionRepository
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.db.repositories.wakeup_delivery_repo import WakeupDeliveryRepository
from server.agent_runtime.delegation import DelegateTaskRequest
from server.agent_runtime.driver import DriverRegistry, EngineCapabilities
from server.agent_runtime.event_log import EventLogStore
from server.agent_runtime.fake_driver import FakeEngineDriver
from server.agent_runtime.service import AssistantService
from server.agent_runtime.session_store import SessionMetaStore
from server.agent_runtime.wakeup_delivery import ENTRY_SUBTYPE_WAKEUP_TERMINAL_RESULT
from server.auth import EMBEDDED_AGENT_SUB, CurrentUserInfo, create_token, get_current_user
from server.error_handlers import register_error_handlers
from server.routers import (
    agent_config,
    custom_endpoints,
    custom_providers,
    endpoint_tests,
    provider_models,
    providers,
    system_config,
)
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import bind_session_factory


async def _make_db(tmp_path: Path):
    db_path = tmp_path / "seam1.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _wait_idle(service: AssistantService, session_id: str) -> None:
    for _ in range(120):
        meta = await service.meta_store.get(session_id)
        if meta is not None and meta.status in ("idle", "completed", "error", "interrupted"):
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"session {session_id} did not settle to idle")


@pytest.mark.asyncio
async def test_unified_provider_agent_routing_isolation_and_delegation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, factory = await _make_db(tmp_path)
    bind_session_factory(monkeypatch, factory)
    data_root = tmp_path / "data"
    proj_dir = data_root / "projects" / "demo"
    proj_dir.mkdir(parents=True)
    (proj_dir / "project.json").write_text('{"name":"demo","title":"Demo"}', encoding="utf-8")

    claude = FakeEngineDriver(
        engine_kind="claude_code",
        capabilities=EngineCapabilities(engine_kind="claude_code", supports_cold_resume=True),
    )
    codex = FakeEngineDriver(
        engine_kind="codex",
        capabilities=EngineCapabilities(engine_kind="codex", supports_cold_resume=True, supports_native_fork=False),
    )
    pi = FakeEngineDriver(
        engine_kind="pi",
        capabilities=EngineCapabilities(engine_kind="pi", supports_cold_resume=True, supports_native_fork=False),
    )
    registry = DriverRegistry({"claude_code": claude, "codex": codex, "pi": pi})
    service = AssistantService(
        project_root=tmp_path,
        data_root=data_root,
        drivers=registry,
        meta_store=SessionMetaStore(session_factory=factory),
        event_log_store=EventLogStore(session_factory=factory),
    )

    try:
        async with factory() as db:
            cred_repo = CredentialRepository(db)
            ant_cred_a = await cred_repo.create(provider="anthropic", name="Ant A", api_key="sk-ant-key-A")
            ds_cred = await cred_repo.create(provider="deepseek", name="DS Main", api_key="sk-ds-secret")
            await cred_repo.create(provider="ark", name="Ark Payg", api_key="sk-ark-payg", billing_mode="metered")
            await cred_repo.create(
                provider="ark-coding-plan", name="Ark Coding", api_key="sk-ark-coding", billing_mode="subscription"
            )
            await cred_repo.create(
                provider="gemini-vertex", name="Vertex", credentials_path=str(tmp_path / "vertex.json")
            )
            cp = await CustomProviderRepository(db).create_provider(
                display_name="Relay",
                discovery_format="openai",
                base_url="https://relay.example/v1",
                api_key="sk-relay-secret",
                models=[
                    {
                        "model_id": "relay-resp-model",
                        "display_name": "Relay Resp",
                        "endpoint": "openai-responses",
                        "is_default": True,
                        "is_enabled": True,
                    }
                ],
            )
            oauth_conn = await AgentConnectionRepository(db).create(
                display_name="Claude OAuth", auth_mode="oauth", billing_mode="subscription", engine_kind="claude_code"
            )
            await db.commit()
            ant_cred_a_id = ant_cred_a.id
            ds_cred_id = ds_cred.id
            cp_provider_id = f"custom-{cp.id}"
            oauth_id = oauth_conn.id

        app = FastAPI()
        register_error_handlers(app)
        app.include_router(agent_config.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
        app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="admin", role="admin")
        app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry

        async def _override_db():
            async with factory() as session:
                yield session

        app.dependency_overrides[get_async_session] = _override_db

        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
            opts_resp = await client.get("/api/v1/agent/model-options")
        assert opts_resp.status_code == 200
        opts = opts_resp.json()
        pids = [g["provider_id"] for g in opts["provider_groups"]]
        assert "gemini-vertex" not in pids
        assert {"anthropic", "deepseek", "ark", "ark-coding-plan", cp_provider_id}.issubset(set(pids))
        assert [c["id"] for c in opts["direct_connections"]] == [oauth_id]

        ark_coding_group = next(g for g in opts["provider_groups"] if g["provider_id"] == "ark-coding-plan")
        assert ark_coding_group["billing_mode"] == "subscription"
        ark_model = ark_coding_group["models"][0]
        assert {r["engine_kind"] for r in ark_model["engine_options"]} == {"claude_code", "pi"}

        r_ds = await service.send_or_create(
            "demo",
            "hello deepseek",
            source_kind_provided=True,
            source_kind="provider",
            provider_id_provided=True,
            provider_id="deepseek",
            model_provided=True,
            model="deepseek-v4-pro",
            wire_protocol_provided=True,
            wire_protocol="anthropic",
            engine_kind_provided=True,
            engine_kind="claude_code",
        )
        await _wait_idle(service, r_ds["session_id"])
        ds_spec = claude.opened_specs[-1]
        assert ds_spec.api_binding is not None
        assert ds_spec.api_binding.state_namespace == f"cred-b-{ds_cred_id}"
        assert ds_spec.env_overrides["ANTHROPIC_API_KEY"] == "sk-ds-secret"
        assert ds_spec.env_overrides["ANTHROPIC_MODEL"] == "deepseek-v4-pro"
        assert ds_spec.env_overrides["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "deepseek-v4-pro"
        assert ds_spec.env_overrides["CLAUDE_CODE_SUBAGENT_MODEL"] == "deepseek-v4-pro"
        for other_secret in PROVIDER_SECRET_KEYS - {"ANTHROPIC_API_KEY"}:
            assert ds_spec.env_overrides.get(other_secret, "") == ""

        r_pi = await service.send_or_create(
            "demo",
            "hello pi override",
            source_kind_provided=True,
            source_kind="provider",
            provider_id_provided=True,
            provider_id=cp_provider_id,
            model_provided=True,
            model="relay-resp-model",
            wire_protocol_provided=True,
            wire_protocol="openai_responses",
            engine_kind_provided=True,
            engine_kind="pi",
        )
        await _wait_idle(service, r_pi["session_id"])
        assert len(pi.opened_specs) == 1
        assert pi.opened_specs[-1].api_binding is not None
        assert pi.opened_specs[-1].api_binding.api_key == "sk-relay-secret"

        r_ant = await service.send_or_create(
            "demo",
            "hello anthropic A",
            source_kind_provided=True,
            source_kind="provider",
            provider_id_provided=True,
            provider_id="anthropic",
            model_provided=True,
            model="claude-sonnet-4-6",
            wire_protocol_provided=True,
            wire_protocol="anthropic",
            engine_kind_provided=True,
            engine_kind="claude_code",
        )
        ant_sid = r_ant["session_id"]
        await _wait_idle(service, ant_sid)
        ant_spec_a = claude.opened_specs[-1]
        assert ant_spec_a.env_overrides["ANTHROPIC_API_KEY"] == "sk-ant-key-A"
        assert ant_spec_a.env_overrides.get("ANTHROPIC_DEFAULT_HAIKU_MODEL", "") == ""

        async with factory() as db:
            cred_repo = CredentialRepository(db)
            ant_cred_b = await cred_repo.create(provider="anthropic", name="Ant B", api_key="sk-ant-key-B")
            await cred_repo.activate(ant_cred_b.id, "anthropic")
            await db.commit()
            ant_cred_b_id = ant_cred_b.id

        await service.session_manager.close_session(ant_sid, reason="cold resume test")
        await service.send_or_create("demo", "still on A", session_id=ant_sid)
        await _wait_idle(service, ant_sid)
        assert claude.opened_specs[-1].api_binding is not None
        assert claude.opened_specs[-1].api_binding.credential_id == ant_cred_a_id
        assert claude.opened_specs[-1].api_binding.api_key == "sk-ant-key-A"

        r_ant_b = await service.send_or_create(
            "demo",
            "new session on B",
            source_kind_provided=True,
            source_kind="provider",
            provider_id_provided=True,
            provider_id="anthropic",
            model_provided=True,
            model="claude-sonnet-4-6",
        )
        await _wait_idle(service, r_ant_b["session_id"])
        assert claude.opened_specs[-1].api_binding is not None
        assert claude.opened_specs[-1].api_binding.credential_id == ant_cred_b_id
        assert claude.opened_specs[-1].api_binding.api_key == "sk-ant-key-B"

        async with factory() as db:
            await CredentialRepository(db).update(ant_cred_a_id, api_key="sk-ant-key-A-rotated")
            await db.commit()
        await service.session_manager.close_session(ant_sid, reason="rotated key resume")
        await service.send_or_create("demo", "after rotation", session_id=ant_sid)
        await _wait_idle(service, ant_sid)
        assert claude.opened_specs[-1].api_binding is not None
        assert claude.opened_specs[-1].api_binding.api_key == "sk-ant-key-A-rotated"

        from lib.db.base import DEFAULT_USER_ID
        from server.agent_runtime.delegation import DelegatedTaskOrchestrator
        from server.agent_runtime.session_manager import DriverDelegatedSessionRunner
        from server.session_mcp import (
            SessionMCPHost,
            SessionMCPLoopbackServer,
            SessionMCPTokenRegistry,
        )
        from server.tool_runtime import CallerContext, ProjectScope

        token_registry = SessionMCPTokenRegistry()
        host = SessionMCPHost(registry=token_registry)
        loopback = SessionMCPLoopbackServer(host, bind_host="127.0.0.1", bind_port=0)
        runner = DriverDelegatedSessionRunner(
            drivers=service.session_manager.drivers,
            meta_store=service.meta_store,
            session_factory=factory,
        )
        orchestrator = DelegatedTaskOrchestrator(
            token_registry=token_registry,
            mcp_url_provider=lambda: loopback.url,
            runner=runner,
            wakeup_coordinator=service.wakeup_coordinator,
            event_log_store=service.event_log_store,
            session_factory=factory,
            on_subtimeline_entry=service.session_manager.broadcast_external_entry,
        )
        host.set_orchestrator(orchestrator)
        caller = CallerContext(
            user_id=DEFAULT_USER_ID,
            source="session_mcp",
            session_id=ant_sid,
            tool_call_id="toolu_seam_1",
            role="main",
        )
        scope = ProjectScope(project_name="demo", data_root=data_root)
        async with loopback.run():
            delegated_default = await orchestrator.delegate(
                DelegateTaskRequest(role="review", task="check script", mode="async", title="Default review"),
                scope=scope,
                caller=caller,
            )
            assert delegated_default.problem is None
            delegated_codex = await orchestrator.delegate(
                DelegateTaskRequest(
                    role="review",
                    task="check via codex",
                    mode="async",
                    title="Codex review",
                    provider_id=cp_provider_id,
                    model="relay-resp-model",
                    wire_protocol="openai_responses",
                    engine_kind="codex",
                ),
                scope=scope,
                caller=CallerContext(
                    user_id=DEFAULT_USER_ID,
                    source="session_mcp",
                    session_id=ant_sid,
                    tool_call_id="toolu_seam_2",
                    role="main",
                ),
            )
            assert delegated_codex.problem is None
            await orchestrator.drain()
            await service.wakeup_coordinator.drain()

        assert any(
            spec.role == "review" and spec.api_binding is not None and spec.api_binding.credential_id == ant_cred_a_id
            for spec in claude.opened_specs
        )
        assert any(
            spec.role == "review" and spec.api_binding is not None and spec.api_binding.provider_id == cp_provider_id
            for spec in codex.opened_specs
        )

        await service.session_manager.close_session(ant_sid, reason="pre-delete")
        async with factory() as db:
            cred_repo = CredentialRepository(db)
            await cred_repo.delete(ant_cred_a_id)
            ant_cred_c = await cred_repo.create(provider="anthropic", name="Ant C", api_key="sk-ant-key-C")
            await db.commit()
            assert ant_cred_c.id > ant_cred_b_id > ant_cred_a_id

        with pytest.raises(MissingAgentConnectionError):
            await service.send_or_create("demo", "must fail after delete", session_id=ant_sid)

        async with factory() as db:
            delivery = await WakeupDeliveryRepository(db).create(
                origin_session_id=ant_sid,
                project_name="demo",
                operation="delegate_task:review",
                source_kind="delegated_task",
                delegated_session_id="sub-deleted-cred",
                user_id=DEFAULT_USER_ID,
            )
            await db.commit()
        outcome = await service.wakeup_coordinator.on_delegated_task_terminal(
            delivery.delivery_id,
            {"kind": "delegated_task", "status": "completed", "summary": "done"},
        )
        assert outcome == "suppressed"
        entries = await service.event_log.list_entries(ant_sid)
        wakeup_entries = [e for e in entries if e.get("subtype") == ENTRY_SUBTYPE_WAKEUP_TERMINAL_RESULT]
        assert wakeup_entries[-1]["reason"] == "connection_deleted"
    finally:
        await service.shutdown()
        await engine.dispose()


@pytest.mark.asyncio
async def test_embedded_agent_auth_guards_block_provider_writes_but_allow_adapt_custom_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, factory = await _make_db(tmp_path)
    bind_session_factory(monkeypatch, factory)
    monkeypatch.setenv("AUTH_PASSWORD", "creator-pass")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "secret-key-for-testing-32-bytes!!")
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(tmp_path / "data"))

    app = FastAPI()
    register_error_handlers(app)
    for mod in (providers, provider_models, custom_providers, system_config, custom_endpoints, endpoint_tests):
        app.include_router(mod.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)

    async def _override_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_async_session] = _override_db
    embedded_headers = {"Authorization": f"Bearer {create_token(EMBEDDED_AGENT_SUB)}"}
    creator_headers = {"Authorization": f"Bearer {create_token('admin')}"}

    try:
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
            blocked: list[tuple[str, str, dict[str, Any] | None]] = [
                ("PATCH", "/api/v1/providers/anthropic/config", {"image_rpm": "10"}),
                ("PUT", "/api/v1/providers/anthropic/multiplier", {"multiplier": 1.2}),
                ("GET", "/api/v1/providers/anthropic/credentials", None),
                ("POST", "/api/v1/providers/anthropic/credentials", {"name": "x", "api_key": "sk-x"}),
                ("PATCH", "/api/v1/providers/anthropic/credentials/1", {"name": "y"}),
                ("DELETE", "/api/v1/providers/anthropic/credentials/1", None),
                ("POST", "/api/v1/providers/anthropic/credentials/1/activate", None),
                ("POST", "/api/v1/providers/anthropic/test", None),
                (
                    "PUT",
                    "/api/v1/providers/anthropic/models/enabled",
                    {"model_id": "claude-sonnet-4-6", "enabled": False},
                ),
                ("POST", "/api/v1/providers/anthropic/models", {"model_id": "custom-m", "media_type": "text"}),
                ("POST", "/api/v1/providers/anthropic/models/discover", None),
                ("POST", "/api/v1/providers/anthropic/models/test", {"model_id": "claude-sonnet-4-6"}),
                ("DELETE", "/api/v1/providers/anthropic/models/custom-m", None),
                ("PATCH", "/api/v1/providers/anthropic/models/claude-sonnet-4-6", {"enabled": True}),
                (
                    "POST",
                    "/api/v1/custom-providers",
                    {
                        "display_name": "X",
                        "discovery_format": "openai",
                        "base_url": "https://x.test/v1",
                        "api_key": "sk",
                    },
                ),
                ("PATCH", "/api/v1/custom-providers/1", {"display_name": "Y"}),
                (
                    "PUT",
                    "/api/v1/custom-providers/1",
                    {"display_name": "Y", "base_url": "https://x.test/v1"},
                ),
                ("DELETE", "/api/v1/custom-providers/1", None),
                (
                    "POST",
                    "/api/v1/custom-providers/discover",
                    {"discovery_format": "openai", "base_url": "https://x.test/v1", "api_key": "sk"},
                ),
                (
                    "POST",
                    "/api/v1/custom-providers/test",
                    {"discovery_format": "openai", "base_url": "https://x.test/v1", "api_key": "sk"},
                ),
                ("POST", "/api/v1/custom-providers/1/test", None),
                ("POST", "/api/v1/system/text-model-test", {"backend": "anthropic/claude-sonnet-4-6"}),
            ]
            for method, path, payload in blocked:
                resp = await client.request(method, path, headers=embedded_headers, json=payload)
                assert resp.status_code == 403, (
                    f"Expected 403 for embedded agent on {method} {path}, got {resp.status_code}"
                )

            assert (
                await client.post("/api/v1/custom-providers/discover-anthropic", headers=creator_headers, json={})
            ).status_code in (404, 405)

            ep_list = await client.get("/api/v1/custom-endpoints", headers=embedded_headers)
            assert ep_list.status_code == 200
            ep_preview = await client.post("/api/v1/endpoint-tests/preview", headers=embedded_headers, json={})
            assert ep_preview.status_code != 403
    finally:
        await engine.dispose()
