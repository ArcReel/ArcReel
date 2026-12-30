"""Integration tests for session-scoped loopback Streamable HTTP MCP, delegate_task, and stdio bridge.

Covers:
- Loopback-only enforcement (client IP, Host header, X-Forwarded-For, bind host).
- Revocable Authorization: Bearer header auth (immediate revocation, rejects non-session tokens).
- Automatic diagnostic log redaction for session bearer tokens across regular & SDK loggers and tracebacks.
- Server-side project binding (no ``project`` param in schema) & unscoped tool session policy.
- Unified non-blocking async batch submission sharing the exact contract with external /mcp,
  while dry_run / preview / preflight refusals return synchronously without creating batches.
- Single-layer ``delegate_task`` (async via wakeup_delivery & wait), physical nested delegation block,
  and parent permission ceilings.
- Real loopback TCP listener + ultra-thin stdio-to-HTTP bridge.
"""

import asyncio
import json
import logging
import os
import signal
import sys
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any

import anyio
import httpx2
import pytest
from jsonschema import Draft202012Validator
from mcp import Client, ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client as spawn_stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.subscriptions import ToolsListChanged

from arcreel_catalog_core import CatalogEntry, DecisionFacts
from lib.config.service import ConfigService
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.db.repositories.wakeup_delivery_repo import WakeupDeliveryRepository
from lib.generation.generation_queue import GenerationQueue
from lib.infra.logging_config import setup_logging
from lib.infra.logging_utils import redact_diagnostic_text
from lib.project.project_manager import ProjectManager
from server.agent_runtime.authorization import SessionPermissions
from server.agent_runtime.delegated_runner import DriverDelegatedSessionRunner
from server.agent_runtime.delegation import (
    DELEGATE_TASK_TOOL_NAME,
    DelegatedExecutionOutcome,
    DelegatedSessionSpec,
    DelegatedTaskOrchestrator,
)
from server.agent_runtime.driver import ApprovalRequest, ApprovalResolution, DriverRegistry, EngineCapabilities
from server.agent_runtime.event_log import (
    ENTRY_SUBTYPE_AGENT_TURN_FAILURE,
    ENTRY_SUBTYPE_SUBAGENT_OUTCOME,
    EventLogStore,
)
from server.agent_runtime.fake_driver import FakeEngineDriver
from server.agent_runtime.keyed_locks import KeyedLocks
from server.agent_runtime.session_store import SessionMetaStore
from server.agent_runtime.wakeup_delivery import WakeupDeliveryCoordinator, WakeupDeliveryEnvelope
from server.agent_toolset.toolset import (
    SESSION_ALLOWED_TOOL_IDS,
    SESSION_DENIED_TOOL_IDS,
)
from server.http.auth import create_token
from server.mcp.remote_mcp import notify_tools_changed
from server.mcp.session_mcp import (
    SESSION_MCP_PATH,
    SessionMCPHost,
    SessionMCPLoopbackServer,
    SessionMCPTokenRegistry,
)
from server.mcp.session_mcp_stdio_bridge import (
    ENV_SESSION_MCP_TOKEN,
    ENV_SESSION_MCP_URL,
    build_stdio_bridge_server,
    validate_loopback_mcp_url,
)
from server.services import decision_service
from server.services.runtime import Services
from tests.catalog_support import catalog_of, install_catalog, set_catalog_today
from tests.factories import register_project_sources
from tests.fakes import FakeConfigResolver, bind_session_factory
from tests.integration.server.agent_runtime.test_acp_protocol import _antigravity_mcp
from tests.integration.server.agent_runtime.test_multi_engine_runtime import _wait_idle
from tests.integration.server.agent_runtime.test_session_delivery_consistency import wait_message

_REPO_ROOT = Path(__file__).resolve().parents[4]

_INIT_BODY = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "session-mcp-test", "version": "1"},
    },
}


def _seed_project(tmp_path: Path) -> ProjectManager:
    pm = ProjectManager(tmp_path)
    pm.create_project("demo", content_mode="drama")
    pm.create_project_metadata("demo", "Demo", "", "drama")
    project = pm.load_project("demo")
    project["characters"] = {"张三": {"description": "黑衣剑客"}}
    pm.save_project("demo", project)
    register_project_sources(pm, "demo", own_episodes=("第一集原文",))
    project_dir = pm.get_project_path("demo")
    (project_dir / "scripts").mkdir(exist_ok=True)
    (project_dir / "scripts" / "episode_1.json").write_text('{"episode":1,"scenes":[]}', encoding="utf-8")
    return pm


async def _connect_session_mcp(host: SessionMCPHost, token: str):
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=host),
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {token}"},
    )


async def test_loopback_enforcement_and_revocable_bearer_auth(tmp_path: Path) -> None:
    pm = _seed_project(tmp_path)
    registry = SessionMCPTokenRegistry()
    host = SessionMCPHost(
        registry=registry,
        services_factory=lambda _grant: Services(projects=pm, capabilities=FakeConfigResolver()),
    )
    issued = registry.issue(session_id="sess-auth", project_name="demo", data_root=pm.data_root, role="main")

    with pytest.raises(ValueError, match="non-loopback"):
        SessionMCPLoopbackServer(host, bind_host="0.0.0.0")

    async with host.run():
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=host), base_url="http://127.0.0.1") as client:
            anon = await client.post(
                SESSION_MCP_PATH,
                headers={"Accept": "application/json, text/event-stream"},
                json=_INIT_BODY,
            )
            assert anon.status_code == 401
            assert anon.headers["www-authenticate"].startswith("Bearer ")

            for wrong_token in ("arc-external-key", create_token("admin")):
                bad = await client.post(
                    SESSION_MCP_PATH,
                    headers={
                        "Accept": "application/json, text/event-stream",
                        "Authorization": f"Bearer {wrong_token}",
                    },
                    json=_INIT_BODY,
                )
                assert bad.status_code == 401

            forwarded = await client.post(
                SESSION_MCP_PATH,
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {issued.token}",
                    "X-Forwarded-For": "203.0.113.5",
                },
                json=_INIT_BODY,
            )
            assert forwarded.status_code == 403

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=host, client=("198.51.100.10", 54321)),
            base_url="http://127.0.0.1",
        ) as remote_client:
            rejected_ip = await remote_client.post(
                SESSION_MCP_PATH,
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {issued.token}",
                },
                json=_INIT_BODY,
            )
            assert rejected_ip.status_code == 403

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=host),
            base_url="http://evil.example.com",
        ) as evil_host_client:
            rejected_host = await evil_host_client.post(
                SESSION_MCP_PATH,
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {issued.token}",
                },
                json=_INIT_BODY,
            )
            assert rejected_host.status_code == 403

        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=host), base_url="http://127.0.0.1") as client:
            ok = await client.post(
                SESSION_MCP_PATH,
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {issued.token}",
                },
                json=_INIT_BODY,
            )
            assert ok.status_code == 200

            assert registry.revoke(issued.token) is True
            after_revoke = await client.post(
                SESSION_MCP_PATH,
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {issued.token}",
                },
                json=_INIT_BODY,
            )
            assert after_revoke.status_code == 401


def test_session_bearer_token_is_automatically_redacted_in_diagnostic_logs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    registry = SessionMCPTokenRegistry()
    issued = registry.issue(session_id="sess-log", project_name="demo", data_root=Path("/tmp"))
    issued_value = issued.token

    assert issued_value not in redact_diagnostic_text(f"Authorization: Bearer {issued_value}")
    assert issued_value not in redact_diagnostic_text(f"leaked token={issued_value}")

    setup_logging(file=False)
    root_handler = next(h for h in logging.getLogger().handlers if isinstance(h, logging.StreamHandler) and h.filters)
    log_stream = io.StringIO()
    monkeypatch.setattr(root_handler, "stream", log_stream)
    for logger_name in ("server.mcp.session_mcp", "httpx2"):
        try:
            raise RuntimeError(f"upstream rejected Authorization: Bearer {issued_value} ({issued_value})")
        except RuntimeError as exc:
            record = logging.LogRecord(
                name=logger_name,
                level=logging.ERROR,
                pathname=__file__,
                lineno=1,
                msg="request failed with header %s",
                args=(f"Authorization: Bearer {issued_value}",),
                exc_info=(type(exc), exc, exc.__traceback__),
            )
            root_handler.handle(record)
    rendered = log_stream.getvalue()
    assert "request failed with header" in rendered
    assert issued_value not in rendered


async def test_session_script_schema_tracks_project_modes_and_falls_back(tmp_path: Path) -> None:
    project = ProjectManager(tmp_path).create_project("demo") / "project.json"
    host = SessionMCPHost()
    issued = host.registry.issue(session_id="sess-modes", project_name="demo", data_root=tmp_path)
    cases = [
        ("drama", "storyboard_image_to_video", {"characters_in_scene": []}),
        ("narration", "storyboard", {"characters_in_segment": [], "novel_text": "雨停了"}),
        ("ad", "storyboard", {"section": "hook", "voiceover_text": "新品"}),
        ("drama", "reference_video", {"text": "雨停了"}),
    ]
    async with (
        host.run(),
        await _connect_session_mcp(host, issued.token) as client,
        Client(streamable_http_client(f"http://127.0.0.1{SESSION_MCP_PATH}", http_client=client)) as session,
    ):
        for content, generation, expected in [*cases, (None, None, None)]:
            metadata = json.dumps({"content_mode": content, "generation_mode": generation}) if content else "{"
            await asyncio.to_thread(project.write_text, metadata)
            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            schema = tools["patch_episode_script"].input_schema
            validator = Draft202012Validator(schema)
            for _, _, shot in cases:
                for operation in (
                    {"op": "append", "items": [shot]},
                    {"op": "replace", "items": [shot]},
                    {"op": "insert", "item": shot},
                    {"op": "split", "id": "E1S01", "parts": [shot, shot]},
                    {"op": "update", "id": "E1S01", "fields": shot},
                ):
                    request = {"script": "episode_1.json", "base_revision": 1, "operations": [operation]}
                    assert validator.is_valid(request) == (expected is None or shot == expected), operation


async def test_session_mcp_binds_project_enforces_unscoped_policy_and_submits_async_batches(
    tmp_path: Path, db_factory, monkeypatch: pytest.MonkeyPatch, video_request_facts
) -> None:
    bind_session_factory(monkeypatch, db_factory)
    pm = _seed_project(tmp_path)
    queue = GenerationQueue(session_factory=db_factory, project_manager=pm)
    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="worker", ttl_seconds=60)
    registry = SessionMCPTokenRegistry()
    host = SessionMCPHost(
        registry=registry,
        services_factory=lambda _grant: Services(projects=pm, capabilities=FakeConfigResolver(), queue=queue),
    )
    issued = registry.issue(session_id="sess-work", project_name="demo", data_root=pm.data_root, role="main")

    async with (
        host.run(),
        await _connect_session_mcp(host, issued.token) as client,
        Client(streamable_http_client(f"http://127.0.0.1{SESSION_MCP_PATH}", http_client=client)) as session,
    ):
        listed = {tool.name: tool for tool in (await session.list_tools()).tools}

        assert set(listed) == set(SESSION_ALLOWED_TOOL_IDS) - {"evaluate_media", "retry_project_migration"}
        assert SESSION_DENIED_TOOL_IDS.isdisjoint(listed)
        assert "list_global_assets" in listed
        assert all("project" not in tool.input_schema["properties"] for tool in listed.values())
        timeline = Draft202012Validator(listed["edit_timeline"].input_schema)
        assert timeline.is_valid(_EDIT)
        operations = [
            {"op": "set_trim", "clip": "c1", "trim": {"source_in": 0, "source_out": 3}},
            {"op": "split", "clip": "c1", "source_at": 1},
        ]
        assert timeline.is_valid({**_EDIT, "operations": operations})
        assert not timeline.is_valid({**_EDIT, "operations": [{"op": "move"}]})
        for name in ("estimate_generation", "submit_generation"):
            generation = Draft202012Validator(listed[name].input_schema)
            assert generation.is_valid({**_GENERATE, "duration_seconds": None})
            assert not generation.is_valid({**_GENERATE, "duration_seconds": 0})

        denied = await session.call_tool("create_project", {"name": "sneaky"})
        assert denied.is_error is True
        assert denied.structured_content["problem"]["code"] == "tool_not_allowed_in_session"

        content = await session.call_tool("get_project_context", {})
        assert content.is_error is False
        assert content.structured_content["project_context"]["project"]["title"] == "Demo"

        assert content.structured_content["project_context"]["assets"]["characters"] == ["张三"]
        assert "characters" not in content.structured_content["project_context"]["project"]
        detailed = await session.call_tool("get_project_context", {"section": "assets", "detail": "full"})
        assert detailed.structured_content["project_context"] == {
            "assets": {"characters": pm.load_project("demo")["characters"], "scenes": {}, "props": {}, "products": {}}
        }

        assert {
            "generate_script_plan",
            "confirm_script_review",
            "get_workflow_plan",
            "generate_episode_script",
        }.isdisjoint(listed)

        submitted = await session.call_tool(
            "submit_generation",
            {"target": "asset_sheets", "force": True, "unit_ids": ["character/张三"]},
            meta={"claudecode/toolUseId": "toolu_engine_batch_1"},
        )
        assert submitted.is_error is False
        batch_data = submitted.structured_content["generation_batch"]
        assert batch_data["submission_state"] == "submitted"
        assert batch_data["done"] is False
        assert batch_data["members"][0]["unit_id"] == "character/张三"
        assert batch_data["members"][0]["status"] == "queued"

        active = await session.call_tool("get_generation_status", {})
        task_id = batch_data["members"][0]["task_id"]
        assert [item["task_id"] for item in active.structured_content["active_tasks"]["items"]] == [task_id]
        cancelled = await session.call_tool("cancel_generation", {"task_id": task_id})
        assert cancelled.structured_content["task_cancellation"]["task_id"] == task_id
        refreshed = await session.call_tool("get_generation_status", {"batch_id": batch_data["batch_id"]})
        assert refreshed.structured_content["generation_batch"]["members"][0]["status"] == "cancelled"

        pm.add_character("demo", "李四", "")
        blocked = await session.call_tool(
            "submit_generation", {"scope": "single", "action": "asset", "unit_ids": ["character/李四"]}
        )
        batch = blocked.structured_content["generation_batch"]
        assert batch["done"]
        assert batch["members"][0]["problem"]["code"] == "asset_description_required"
        assert blocked.is_error is True

    async with db_factory() as db:
        deliveries = await WakeupDeliveryRepository(db).list_by_batch(batch_data["batch_id"])
    assert len(deliveries) == 1
    assert deliveries[0].origin_session_id == "sess-work"
    assert deliveries[0].tool_call_id == "toolu_engine_batch_1"
    assert deliveries[0].status == "pending"


@pytest.mark.parametrize("transient_outage", [False, True])
async def test_delegate_task_blocks_nested_orchestration_and_rejects_top_level_overrides(
    tmp_path: Path, db_factory, monkeypatch: pytest.MonkeyPatch, transient_outage
) -> None:
    bind_session_factory(monkeypatch, db_factory)
    pm = _seed_project(tmp_path)
    queue = GenerationQueue(session_factory=db_factory, project_manager=pm)
    meta_store = SessionMetaStore(session_factory=db_factory)
    event_log_store = EventLogStore(session_factory=db_factory)
    await meta_store.create("demo", "sess-main")

    wakeups: list[WakeupDeliveryEnvelope] = []

    class _WakeupRecorder:
        async def dispatch_wakeup(self, envelope: WakeupDeliveryEnvelope):
            wakeups.append(envelope)
            return "acknowledged"

    coordinator = WakeupDeliveryCoordinator(
        queue=queue,
        meta_store=meta_store,
        session_locks=KeyedLocks(),
        event_log_store=event_log_store,
        dispatcher=_WakeupRecorder(),
        session_factory=db_factory,
    )
    registry = SessionMCPTokenRegistry()
    host_box: list[SessionMCPHost] = []
    observed_child_checks: dict[str, Any] = {}
    orchestration = {"delegate_task", "orchestrator_capabilities", "task_status", "task_cancel"}

    class _ProbingRunner(DriverDelegatedSessionRunner):
        """Executes child session by calling the real SessionMCPHost with the issued child bearer token."""

        async def run_delegated_session(self, spec: DelegatedSessionSpec) -> DelegatedExecutionOutcome:
            observed_child_checks[f"{spec.role}:token"] = spec.mcp_bearer_token
            await spec.emit_event(
                {"type": "assistant", "message": {"role": "assistant", "content": f"working {spec.role}"}}
            )

            async with (
                await _connect_session_mcp(host_box[0], spec.mcp_bearer_token) as child_http,
                Client(
                    streamable_http_client(f"http://127.0.0.1{SESSION_MCP_PATH}", http_client=child_http)
                ) as child_mcp,
            ):
                child_listed = {t.name for t in (await child_mcp.list_tools()).tools}
                observed_child_checks[f"{spec.role}:listed"] = child_listed

                for name in orchestration:
                    nested = await child_mcp.call_tool(name, {})
                    observed_child_checks[name] = nested.structured_content["problem"]["code"]

            return DelegatedExecutionOutcome(status="completed", summary=f"{spec.role} 完成检查")

    orchestrator = DelegatedTaskOrchestrator(
        token_registry=registry,
        mcp_url_provider=lambda: f"http://127.0.0.1{SESSION_MCP_PATH}",
        runner=_ProbingRunner(drivers=DriverRegistry({"claude_code": FakeEngineDriver()}), meta_store=meta_store),
        wakeup_coordinator=coordinator,
        event_log_store=event_log_store,
        session_factory=db_factory,
    )
    host = SessionMCPHost(
        registry=registry,
        services_factory=lambda _grant: Services(projects=pm, capabilities=FakeConfigResolver(), queue=queue),
        orchestrator=orchestrator,
    )
    host_box.append(host)
    main_token = registry.issue(session_id="sess-main", project_name="demo", data_root=pm.data_root, role="main")

    async with (
        host.run(),
        await _connect_session_mcp(host, main_token.token) as client,
        Client(streamable_http_client(f"http://127.0.0.1{SESSION_MCP_PATH}", http_client=client)) as session,
    ):
        main_listed = {t.name: t for t in (await session.list_tools()).tools}
        delegate = main_listed[DELEGATE_TASK_TOOL_NAME]
        agy_declaration_bytes = delegate.model_dump_json(by_alias=True, exclude_none=True).encode()
        assert len(agy_declaration_bytes) <= 1800
        assert orchestration <= main_listed.keys()
        for name in orchestration:
            assert main_listed[name].annotations.read_only_hint == (name != "task_cancel")

        for invalid in ({"role": "review"}, {"agent_id": 72}, {"model": "other"}):
            rejected = await session.call_tool(DELEGATE_TASK_TOOL_NAME, {"task": "test", **invalid})
            assert rejected.is_error
        completed = await session.call_tool(DELEGATE_TASK_TOOL_NAME, {"task": "test", "mode": "wait"})
        assert completed.structured_content["delegated_task"]["status"] == "completed"

        if transient_outage:
            save = WakeupDeliveryRepository.save_terminal_payload
            failures = 4

            async def recover_after_fallback(repo, delivery_id, payload):
                nonlocal failures
                if failures:
                    failures -= 1
                    raise OSError("database temporarily unavailable")
                return await save(repo, delivery_id, payload)

            monkeypatch.setattr(WakeupDeliveryRepository, "save_terminal_payload", recover_after_fallback)

        general_res = await session.call_tool(
            DELEGATE_TASK_TOOL_NAME,
            {
                "role": "general",
                "task": "梳理长源文角色表",
                "mode": "async",
                "title": "源文梳理",
            },
        )
        assert general_res.is_error is False
        general_payload = general_res.structured_content["delegated_task"]
        assert general_payload["mode"] == "async"
        assert general_payload["status"] == "queued"
        assert general_payload["delivery_id"]

        await orchestrator.drain()

    assert orchestration.isdisjoint(observed_child_checks["general:listed"])
    assert {observed_child_checks[name] for name in orchestration} == {"nested_delegation_forbidden"}
    assert registry.resolve(observed_child_checks["general:token"]) is None

    assert len(wakeups) == 1
    assert wakeups[0].source_kind == "delegated_task"
    assert wakeups[0].terminal_payload["status"] == "completed"
    assert wakeups[0].terminal_payload["target_engine_kind"] == "claude_code"
    assert wakeups[0].terminal_payload["title"] == "源文梳理"
    async with db_factory() as db:
        rec = await WakeupDeliveryRepository(db).get(general_payload["delivery_id"])
    assert rec is not None
    assert rec.status == "acknowledged"

    parent_entries = await event_log_store.list_after("sess-main")
    outcomes = [e for e in parent_entries if e.get("subtype") == ENTRY_SUBTYPE_SUBAGENT_OUTCOME]
    assert len(outcomes) == 2
    assert all(e.get("tool_use_id") for e in outcomes)
    assert {e["task_status"] for e in outcomes} == {"completed"}


def test_stdio_bridge_url_validation_rejects_non_loopback_and_embedded_secrets() -> None:
    assert validate_loopback_mcp_url("http://127.0.0.1:41234/mcp") == "http://127.0.0.1:41234/mcp"
    for bad_url in (
        "http://192.168.1.10:1241/mcp",
        "https://arcreel.example.com/mcp",
        "http://127.0.0.1:41234/mcp?token=secret",
        "http://user:pass@127.0.0.1:41234/mcp",
    ):
        with pytest.raises(ValueError, match="session MCP"):
            validate_loopback_mcp_url(bad_url)


@pytest.mark.local_port
async def test_decision_model_sunset_notifies_subscribed_clients(tmp_path, db_factory, monkeypatch):
    shutdown = date(2027, 1, 1)
    entry = CatalogEntry(
        "openai", "judge", "decision", "Judge", DecisionFacts(image_input=True), shutdown_date=shutdown
    )
    medialess = CatalogEntry("openai", "text-judge", "decision", "Text Judge", DecisionFacts())
    install_catalog(monkeypatch, catalog_of((entry, medialess), {}))
    set_catalog_today(monkeypatch, date(2026, 12, 31))
    async with db_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            "Relay",
            "openai",
            "https://relay.test/v1",
            "test-key",
            [
                {"model_id": "judge", "display_name": "Judge", "endpoint": "systemone"},
                {"model_id": "text-judge", "display_name": "Text Judge", "endpoint": "systemone"},
            ],
        )
        await ConfigService(session).set_setting("default_decision_backend", f"{provider.provider_id}/text-judge")
        await session.commit()
    service = decision_service.DecisionService(db_factory, on_change=notify_tools_changed)
    assert await service.current_target()
    monkeypatch.setattr(decision_service, "active", service)
    host = SessionMCPHost()
    token = host.registry.issue(session_id="sunset", project_name="demo", data_root=tmp_path)
    async with (
        SessionMCPLoopbackServer(host).run() as loopback,
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token.token}"}, trust_env=False) as http,
        Client(streamable_http_client(loopback.url, http_client=http)) as client,
        client.listen(tools_list_changed=True) as events,
    ):
        assert "evaluate_media" not in {tool.name for tool in (await client.list_tools()).tools}
        async with db_factory() as session:
            await ConfigService(session).set_setting("default_decision_backend", f"{provider.provider_id}/judge")
            await session.commit()
        service.invalidate()
        assert isinstance(await asyncio.wait_for(anext(events), 5), ToolsListChanged)
        assert "evaluate_media" in {tool.name for tool in (await client.list_tools()).tools}
        set_catalog_today(monkeypatch, shutdown)
        assert await service.current_target() is None
        assert isinstance(await asyncio.wait_for(anext(events), 5), ToolsListChanged)
        assert "evaluate_media" not in {tool.name for tool in (await client.list_tools()).tools}


@pytest.mark.local_port
async def test_real_loopback_tcp_listener_and_stdio_bridge_roundtrip(tmp_path: Path) -> None:
    pm = _seed_project(tmp_path)
    registry = SessionMCPTokenRegistry()
    host = SessionMCPHost(
        registry=registry,
        services_factory=lambda _grant: Services(projects=pm, capabilities=FakeConfigResolver()),
    )
    issued = registry.issue(
        session_id="sess-tcp",
        project_name="demo",
        data_root=pm.data_root,
        role="general",
        permissions=SessionPermissions(mode="approval-required"),
    )
    loopback = SessionMCPLoopbackServer(host, bind_host="127.0.0.1", bind_port=0)
    handlers_before = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}

    async with loopback.run():
        assert {sig: signal.getsignal(sig) for sig in handlers_before} == handlers_before
        assert loopback.url.startswith("http://127.0.0.1:")
        assert issued.token not in loopback.url

        async with (
            httpx2.AsyncClient(headers={"Authorization": f"Bearer {issued.token}"}) as http_client,
            Client(streamable_http_client(loopback.url, http_client=http_client)) as remote_session,
        ):
            bridge = build_stdio_bridge_server(remote_session)
            c2s_send, c2s_recv = anyio.create_memory_object_stream(16)
            s2c_send, s2c_recv = anyio.create_memory_object_stream(16)

            async with anyio.create_task_group() as tg:
                tg.start_soon(bridge.run, c2s_recv, s2c_send, bridge.create_initialization_options())
                async with ClientSession(s2c_recv, c2s_send) as stdio_client:
                    await stdio_client.initialize()
                    tools = {t.name for t in (await stdio_client.list_tools()).tools}
                    assert tools == set(SESSION_ALLOWED_TOOL_IDS) - {
                        "evaluate_media",
                        "memory_save",
                        "memory_forget",
                        "retry_project_migration",
                    }
                    ok = await stdio_client.call_tool("get_project_context", {})
                    assert ok.is_error is False
                    assert ok.structured_content["project_context"]["project"]["title"] == "Demo"
                    refused = await stdio_client.call_tool("patch_project", {"overview": {"synopsis": "no"}})
                    assert refused.is_error is True
                    assert refused.structured_content["problem"]["code"] == "permission_denied"
                tg.cancel_scope.cancel()

        bridge_process = StdioServerParameters(
            command=sys.executable,
            args=["-m", "server.mcp.session_mcp_stdio_bridge"],
            env={**os.environ, ENV_SESSION_MCP_URL: loopback.url, ENV_SESSION_MCP_TOKEN: issued.token},
            cwd=_REPO_ROOT,
        )
        with anyio.fail_after(60):
            async with (
                spawn_stdio_client(bridge_process) as (proc_read, proc_write),
                ClientSession(proc_read, proc_write) as proc_client,
            ):
                await proc_client.initialize()
                tools = {t.name for t in (await proc_client.list_tools()).tools}
                assert tools == set(SESSION_ALLOWED_TOOL_IDS) - {
                    "evaluate_media",
                    "memory_save",
                    "memory_forget",
                    "retry_project_migration",
                }


async def test_stdio_bridge_forwards_meta_call_id_to_declared_handler(tmp_path: Path) -> None:
    """经 SessionMCPHost(declarations=...) 注入声明，验证 stdio 桥接透传 _meta.callId 到 CallerContext.tool_call_id。"""
    from pydantic import BaseModel

    from server.agent_toolset.declaration import Exempt, ToolDeclaration, ToolRisk
    from server.services.runtime import CallerContext, ProjectScope, ToolOutcome

    class _EchoCallIdRequest(BaseModel):
        pass

    async def _echo_handler(
        _req: _EchoCallIdRequest, _scope: ProjectScope, caller: CallerContext, _services: Services
    ) -> ToolOutcome[dict[str, str | None]]:
        return ToolOutcome(value={"tool_call_id": caller.tool_call_id})

    echo_declaration = ToolDeclaration(
        name="echo_tool_call_id",
        risk=ToolRisk.READ_ONLY,
        description="Echo caller tool_call_id.",
        request_model=_EchoCallIdRequest,
        migration=Exempt("test"),
        domain_key="echo",
        handler=_echo_handler,
    )
    pm = _seed_project(tmp_path)
    registry = SessionMCPTokenRegistry()
    host = SessionMCPHost(
        registry=registry,
        declarations=(echo_declaration,),
        services_factory=lambda _grant: Services(projects=pm, capabilities=FakeConfigResolver()),
    )
    issued = registry.issue(session_id="sess-meta", project_name="demo", data_root=pm.data_root, role="main")

    async with (
        host.run(),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=host),
            base_url="http://127.0.0.1",
            headers={"Authorization": f"Bearer {issued.token}"},
        ) as http_client,
        Client(streamable_http_client(f"http://127.0.0.1{SESSION_MCP_PATH}", http_client=http_client)) as remote,
    ):
        bridge = build_stdio_bridge_server(remote)
        c2s_send, c2s_recv = anyio.create_memory_object_stream(16)
        s2c_send, s2c_recv = anyio.create_memory_object_stream(16)

        async with anyio.create_task_group() as tg:
            tg.start_soon(bridge.run, c2s_recv, s2c_send, bridge.create_initialization_options())
            async with ClientSession(s2c_recv, c2s_send) as stdio_client:
                await stdio_client.initialize()
                ok = await stdio_client.call_tool("echo_tool_call_id", {}, meta={"callId": "call_stdio_bridge_1"})
                assert ok.is_error is False
                assert ok.structured_content == {"echo": {"tool_call_id": "call_stdio_bridge_1"}}
            tg.cancel_scope.cancel()


async def test_wait_timeout_preserves_recent_assistant_text_in_problem_and_timeline(tmp_path: Path, db_factory):
    from server.agent_runtime.delegation import DelegateTaskRequest
    from server.services.runtime import CallerContext, ProjectScope

    class TimedOutRunner(DriverDelegatedSessionRunner):
        async def run_delegated_session(self, spec: DelegatedSessionSpec) -> DelegatedExecutionOutcome:
            await spec.emit_event({"type": "assistant", "content": [{"type": "text", "text": "早" * 2100}]})
            await spec.emit_event({"type": "assistant", "message": {"content": "已写完第一段"}})
            await spec.emit_event({"type": "assistant", "content": [{"type": "thinking", "thinking": "内部"}]})
            await spec.emit_event({"type": "user", "content": "用户输入"})
            raise TimeoutError

    await SessionMetaStore(session_factory=db_factory).create("demo", "sess-main")
    store = EventLogStore(session_factory=db_factory)
    orchestrator = DelegatedTaskOrchestrator(
        token_registry=SessionMCPTokenRegistry(),
        mcp_url_provider=lambda: "http://127.0.0.1:1/mcp",
        runner=TimedOutRunner(
            drivers=DriverRegistry({"claude_code": FakeEngineDriver()}),
            meta_store=SessionMetaStore(session_factory=db_factory),
        ),
        session_factory=db_factory,
        event_log_store=store,
    )
    outcome = await orchestrator.delegate(
        DelegateTaskRequest(task="写剧本", mode="wait"),
        scope=ProjectScope(project_name="demo", data_root=tmp_path),
        caller=CallerContext(user_id="u1", source="session_mcp", session_id="sess-main"),
    )
    assert outcome.problem is not None
    assert outcome.problem.code == "delegated_task_timeout"
    assert outcome.problem.params is not None
    summary = outcome.problem.params["partial_summary"]
    assert summary == ("早" * 2100 + "\n已写完第一段")[-2000:]
    terminal = (await store.list_after("sess-main"))[-1]
    assert terminal["task_status"] == "timeout"
    assert terminal["summary"] == summary


async def test_delegated_runner_failure_is_redacted_before_reaching_tool_output(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, db_factory
) -> None:
    """执行器异常进入日志、工具响应与事件日志前脱敏：不带原始凭据。"""
    from server.agent_runtime.delegation import DelegateTaskRequest
    from server.services.runtime import CallerContext, ProjectScope

    fake_key = "sk-ant-" + "x" * 24

    meta_store = SessionMetaStore(session_factory=db_factory)
    await meta_store.create("demo", "sess-main")

    class _FailingRunner(DriverDelegatedSessionRunner):
        async def run_delegated_session(self, spec: DelegatedSessionSpec) -> DelegatedExecutionOutcome:
            raise RuntimeError(f"upstream rejected Authorization: Bearer {fake_key}")

    orchestrator = DelegatedTaskOrchestrator(
        token_registry=SessionMCPTokenRegistry(),
        mcp_url_provider=lambda: "http://127.0.0.1:1/mcp",
        runner=_FailingRunner(drivers=DriverRegistry({"claude_code": FakeEngineDriver()}), meta_store=meta_store),
        session_factory=db_factory,
    )
    caplog.set_level(logging.ERROR, logger="server.agent_runtime.delegation")
    outcome = await orchestrator.delegate(
        DelegateTaskRequest(role="general", task="审图", mode="wait"),
        scope=ProjectScope(project_name="demo", data_root=tmp_path),
        caller=CallerContext(user_id="u1", source="session_mcp", session_id="sess-main", tool_call_id="call-1"),
    )

    assert outcome.value is not None
    assert outcome.value.summary is not None
    assert outcome.value.status == "failed"
    assert fake_key not in outcome.value.summary
    assert fake_key not in (outcome.value.error or "")
    assert outcome.value.summary.startswith("RuntimeError: ")
    assert "同步委派子任务执行失败" in caplog.text
    assert fake_key not in caplog.text


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        ({"claudecode/toolUseId": "toolu_1"}, "toolu_1"),
        ({"callId": "call_codex_1"}, "call_codex_1"),
        ({"callId": "  "}, None),
        ({}, None),
    ],
)
async def test_session_mcp_records_engine_tool_use_id_on_wakeup_delivery(
    tmp_path: Path,
    db_factory,
    monkeypatch: pytest.MonkeyPatch,
    video_request_facts,
    meta: types.RequestParamsMeta,
    expected: str | None,
) -> None:
    """Claude Code / Codex 经 _meta 携带工具调用 id 时批次唤醒据此回挂，缺失或空白则自动生成回退 id。"""
    bind_session_factory(monkeypatch, db_factory)
    pm = _seed_project(tmp_path)
    queue = GenerationQueue(session_factory=db_factory, project_manager=pm)
    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="worker", ttl_seconds=60)
    registry = SessionMCPTokenRegistry()
    host = SessionMCPHost(
        registry=registry,
        services_factory=lambda _grant: Services(projects=pm, capabilities=FakeConfigResolver(), queue=queue),
    )
    issued = registry.issue(session_id="sess-meta", project_name="demo", data_root=pm.data_root, role="main")

    async with (
        host.run(),
        await _connect_session_mcp(host, issued.token) as client,
        Client(streamable_http_client(f"http://127.0.0.1{SESSION_MCP_PATH}", http_client=client)) as session,
    ):
        submitted = await session.call_tool(
            "submit_generation", {"target": "asset_sheets", "force": True, "unit_ids": ["character/张三"]}, meta=meta
        )

    assert submitted.is_error is False
    batch_id = submitted.structured_content["generation_batch"]["batch_id"]
    async with db_factory() as db:
        deliveries = await WakeupDeliveryRepository(db).list_by_batch(batch_id)
    assert len(deliveries) == 1
    if expected is not None:
        assert deliveries[0].tool_call_id == expected
    else:
        assert deliveries[0].tool_call_id.startswith("call-")


_MOVE = {"op": "move", "clip": "c1", "after": None}
_EDIT = {"timeline": "tl-1", "summary": "move", "base_revision": 1, "operations": [_MOVE]}
_MIXED = {**_EDIT, "operations": [_MOVE, {"op": "delete_audio", "clip": "b1"}]}
_GENERATE = {"target": "asset_sheets", "force": True, "unit_ids": ["character/A", "character/B"]}


@pytest.fixture
async def authorized_host(tmp_path):
    from dataclasses import replace

    from server.agent_toolset.toolset import AGENT_TOOLSET
    from server.services.runtime import ToolOutcome, ToolProblem
    from tests.integration.server.agent_runtime.test_multi_engine_runtime import _make_env

    driver = FakeEngineDriver()
    engine, factory, service, _, root = await _make_env(tmp_path, driver)
    manager = service.session_manager
    effects = []
    projects = ProjectManager(root)
    projects.create_project("work", content_mode="drama")
    projects.create_project_metadata("work", "Work", "", "drama")

    async def record(request, scope, caller, services):
        effects.append(request)
        return ToolOutcome(problem=ToolProblem("recorded", "Reached the test service"))

    tools = {"get_project_context", "edit_timeline", "rename_timeline", "submit_generation", "patch_episode_script"}
    host = SessionMCPHost(
        declarations=[replace(d, handler=record) for d in AGENT_TOOLSET if d.name in tools],
        services_factory=lambda _: Services(projects=projects, capabilities=FakeConfigResolver()),
    )
    manager.configure_session_mcp(host.registry, lambda: "http://127.0.0.1/mcp")
    host.set_orchestrator(
        DelegatedTaskOrchestrator(
            token_registry=host.registry,
            mcp_url_provider=lambda: "http://127.0.0.1/mcp",
            event_log_store=service.event_log_store,
            runner=DriverDelegatedSessionRunner(
                drivers=manager.drivers, meta_store=service.meta_store, session_factory=factory
            ),
            session_factory=factory,
        )
    )
    try:
        yield service, driver, host, effects
    finally:
        await service.shutdown()
        await engine.dispose()


@asynccontextmanager
async def _tools(host, spec):
    async with (
        await _connect_session_mcp(host, spec.mcp_bearer_token) as client,
        Client(streamable_http_client(spec.mcp_url, http_client=client)) as session,
    ):
        yield session


@pytest.mark.parametrize("engine", ["claude_code", "codex", "pi", "acp"])
async def test_engine_permission_matrix(authorized_host, engine):
    from server.agent_runtime.drivers.acp import negotiate_acp_capabilities
    from server.agent_runtime.drivers.claude_code import CLAUDE_CODE_CAPABILITIES
    from server.agent_runtime.drivers.codex import CODEX_CAPABILITIES
    from server.agent_runtime.drivers.pi import PI_CAPABILITIES

    service, driver, host, effects = authorized_host
    manager = service.session_manager
    driver.engine_kind = engine
    manager.drivers.register(driver)
    driver.capabilities = {
        "claude_code": CLAUDE_CODE_CAPABILITIES,
        "codex": CODEX_CAPABILITIES,
        "pi": PI_CAPABILITIES,
        "acp": negotiate_acp_capabilities({}, {"modes": {"availableModes": [{"id": "manual"}, {"id": "acceptEdits"}]}})[
            0
        ],
    }[engine]
    actions = [
        ("get_project_context", {}, "read_only"),
        ("edit_timeline", _EDIT, "edit"),
        ("submit_generation", _GENERATE, "generate"),
        ("edit_timeline", _MIXED, "destructive"),
    ]
    # Native auto engines elected to run all four calls. Pi must still ask about deletion.
    for mode, allowed in [
        ("approval-required", 1),
        ("auto-accept-edits", 2),
        ("auto", 3 if engine == "pi" else 4),
        ("full-access", 4),
    ]:
        sid = await manager.send_new_session("work", "work", engine_kind=engine, permission_mode=mode)
        fallback = engine == "acp" and mode in ("auto", "full-access")
        meta = await service.get_session(sid)
        assert meta.permission_mode == ("auto-accept-edits" if fallback else mode)
        assert meta.engine_kind == engine
        assert bool(meta.permission_fallback_reason) == fallback
        async with (
            asyncio.timeout(5),
            host.run(),
            _tools(host, driver.opened_specs[-1]) as session,
            manager.stream_messages(sid) as stream,
        ):
            if mode == "auto":
                # A native reviewer can also choose to ask. Static engines defer to tools/call.
                callback = driver.opened_specs[-1].on_approval
                decision = asyncio.create_task(
                    callback(
                        ApprovalRequest(
                            approval_id="native",
                            session_id=sid,
                            category="mcp_elicitation",
                            tool_name="mcp__arcreel__edit_timeline",
                            tool_input=_MIXED,
                        )
                    )
                )
                if engine in ("claude_code", "codex"):
                    prompt = (await wait_message(stream, "approval"))["approval"]
                    assert prompt["category"] == "destructive"
                    await service.respond_approval(sid, prompt["approval_id"], ApprovalResolution(decision="deny"))
                    assert (await decision).decision == "deny"
                else:
                    assert (await decision).decision == "allow_once"
            for index, (name, args, risk) in enumerate(actions):
                effects.clear()
                call = asyncio.create_task(session.call_tool(name, args))
                if index >= (2 if fallback else allowed):
                    prompt = (await wait_message(stream, "approval"))["approval"]
                    assert prompt["category"] == risk
                    if name == "submit_generation":
                        assert prompt["estimate_request"] == {**args, "scope": "batch", "action": "asset"}
                    await service.respond_approval(sid, prompt["approval_id"], ApprovalResolution(decision="deny"))
                    assert (await call).structured_content["problem"]["code"] == "permission_denied"
                    assert not effects
                else:
                    assert (await call).structured_content["problem"]["code"] == "recorded"
                    assert len(effects) == 1
        await manager.close_session(sid)


@pytest.mark.parametrize(
    ("mode", "calls", "expected_prompts"),
    [
        ("auto-accept-edits", [("get_project_context", {}), ("edit_timeline", _EDIT)], []),
        (
            "auto-accept-edits",
            [("submit_generation", _GENERATE)],
            [("mcp__arcreel__submit_generation", "generate", _GENERATE)],
        ),
        (
            "approval-required",
            [("edit_timeline", _EDIT), ("rename_timeline", {"timeline": "tl-1", "name": "new"})],
            [("mcp__arcreel__edit_timeline", "edit", _EDIT)],
        ),
    ],
    ids=["read-and-edit", "generate-once", "session-edit-grant"],
)
async def test_antigravity_mcp_prompts_once_per_required_approval(
    tmp_path, authorized_host, mode, calls, expected_prompts
):
    service, driver, host, _ = authorized_host
    manager = service.session_manager
    sid = await manager.send_new_session("work", "first", permission_mode=mode)
    await _wait_idle(service, sid)
    spec = driver.opened_specs[-1]
    prompts = []

    async def approve(stream):
        while True:
            prompt = (await wait_message(stream, "approval"))["approval"]
            prompts.append((prompt["tool_name"], prompt["category"], prompt["tool_input"]))
            decision = "allow_session" if prompt["category"] == "edit" else "allow_once"
            await service.respond_approval(sid, prompt["approval_id"], ApprovalResolution(decision=decision))

    async with (
        asyncio.timeout(10),
        host.run(),
        _tools(host, spec) as session,
        _antigravity_mcp(tmp_path, mode, spec.on_approval) as request,
        manager.stream_messages(sid) as stream,
        asyncio.TaskGroup() as tasks,
    ):
        responder = tasks.create_task(approve(stream))
        for index, (name, args) in enumerate(calls):
            call_id = f"tc-{index}"
            outcome, _ = await request(call_id, {"ServerName": "arcreel", "ToolName": name, "Arguments": args})
            assert outcome == {"outcome": "selected", "optionId": "opt-allow_once"}
            result = await session.call_tool(name, args, meta={"callId": call_id})
            assert result.structured_content["problem"]["code"] == "recorded"
        responder.cancel()

    assert prompts == expected_prompts


async def test_session_grants_follow_request_risk_and_expire_on_tightening(authorized_host):
    service, driver, host, _ = authorized_host
    manager = service.session_manager
    sid = await manager.send_new_session("work", "first", permission_mode="approval-required")
    await _wait_idle(service, sid)
    async with (
        asyncio.timeout(5),
        host.run(),
        _tools(host, driver.opened_specs[-1]) as session,
        manager.stream_messages(sid) as stream,
    ):

        async def respond(name, args, category, decision="deny"):
            call = asyncio.create_task(session.call_tool(name, args))
            prompt = (await wait_message(stream, "approval"))["approval"]
            assert prompt["category"] == category
            if category in {"destructive", "generate"}:
                with pytest.raises(ValueError, match="allow_session"):
                    await service.respond_approval(
                        sid, prompt["approval_id"], ApprovalResolution(decision="allow_session")
                    )
                assert manager.sessions[sid].session_allowed_rules == {"edit"}
            await service.respond_approval(sid, prompt["approval_id"], ApprovalResolution(decision=decision))
            await call

        rename = {"timeline": "tl-1", "name": "new"}
        await respond("edit_timeline", _EDIT, "edit", "allow_session")
        assert (await session.call_tool("rename_timeline", rename)).structured_content["problem"]["code"] == "recorded"
        await respond("submit_generation", _GENERATE, "generate")
        await respond("edit_timeline", _MIXED, "destructive")
        await respond(
            "patch_episode_script",
            {"script": "episode_1.json", "base_revision": 1, "operations": [{"op": "undo", "revision": 1}]},
            "destructive",
        )
        for mode in ("auto-accept-edits", "approval-required"):
            await service.update_session_config("work", sid, permission_mode_provided=True, permission_mode=mode)
        await respond("rename_timeline", rename, "edit")


@pytest.mark.parametrize(
    ("arguments", "scope"),
    [
        (_GENERATE, {"unit_ids": ["character/A", "character/B"], "force": True}),
        ({"target": "asset_sheets"}, {"force": False}),
        ({"target": "asset_sheets", "asset_type": "character"}, {"asset_type": "character", "force": False}),
    ],
)
async def test_only_child_generation_needs_parent_approval(authorized_host, arguments, scope):
    service, driver, host, effects = authorized_host
    manager = service.session_manager
    sid = await manager.send_new_session("work", "first", permission_mode="auto-accept-edits", locale="en")
    await _wait_idle(service, sid)

    async def generate(ctx):
        async with _tools(host, ctx.spec) as child:
            result = await child.call_tool("submit_generation", arguments)
            ctx.emit({"type": "result", "result": result.structured_content["problem"]["code"]})

    driver.turn_handler = generate
    async with (
        asyncio.timeout(5),
        host.run(),
        _tools(host, driver.opened_specs[-1]) as session,
        manager.stream_messages(sid) as stream,
    ):
        call = asyncio.create_task(
            session.call_tool(
                "delegate_task", {"role": "general", "task": "generate", "mode": "wait"}, meta={"callId": "task-1"}
            )
        )
        prompt = (await wait_message(stream, "approval"))["approval"]
        assert prompt["category"] == "generate"
        assert prompt["session_id"] == sid
        assert prompt["tool_name"].endswith("submit_generation")
        assert prompt["estimate_request"]["action"] == "asset"
        assert all(prompt["estimate_request"][k] == v for k, v in scope.items())
        await service.respond_approval(sid, prompt["approval_id"], ApprovalResolution(decision="deny"))
        result = (await call).structured_content["delegated_task"]
        child = driver.opened_specs[-1]
        assert child.permission_mode == "auto-accept-edits"
        assert child.locale == "en"
        assert "Preferred user response locale: `en`" in child.append_system_prompt
        assert prompt["delegated_session_id"] == result["delegated_session_id"]
        assert prompt["parent_tool_use_id"] == "task-1"
        assert result["summary"] == "permission_denied"
        assert not effects


async def test_delegated_driver_records_failure_on_parent_timeline(authorized_host):
    service, driver, host, _ = authorized_host
    sid = await service.session_manager.send_new_session("work", "first", permission_mode="full-access")
    await _wait_idle(service, sid)

    async def fail(ctx):
        ctx.emit({"type": "result", "is_error": True, "api_error_status": 503, "result": "unavailable"})

    driver.turn_handler = fail
    async with host.run(), _tools(host, driver.opened_specs[-1]) as session:
        response = await session.call_tool("delegate_task", {"task": "write", "mode": "wait"})
    child = response.structured_content["delegated_task"]
    assert child["status"] == "failed"
    entries = await service.event_log_store.list_after(sid)
    [failure] = [entry for entry in entries if entry.get("subtype") == ENTRY_SUBTYPE_AGENT_TURN_FAILURE]
    assert failure["delegated_session_id"] == child["delegated_session_id"]
    assert failure["failure"]["summary"]["status"] == 503


async def test_delegated_driver_flushes_pending_assistant_error_when_stream_ends_before_result(authorized_host):
    service, driver, host, _ = authorized_host
    sid = await service.session_manager.send_new_session("work", "first", permission_mode="full-access")
    await _wait_idle(service, sid)

    async def partial_error(ctx):
        ctx.emit(
            {
                "type": "assistant",
                "error": "rate_limit",
                "content": [{"type": "text", "text": "upstream 429 before result"}],
            }
        )

    driver.turn_handler = partial_error
    async with host.run(), _tools(host, driver.opened_specs[-1]) as session:
        response = await session.call_tool("delegate_task", {"task": "write", "mode": "wait", "timeout_seconds": 0.2})
    problem = response.structured_content["problem"]
    assert problem["code"] == "delegated_task_timeout"
    entries = await service.event_log_store.list_after(sid)
    failures = [entry for entry in entries if entry.get("subtype") == ENTRY_SUBTYPE_AGENT_TURN_FAILURE]
    assert len(failures) == 1
    assert failures[0]["delegated_session_id"] == problem["params"]["delegated_session_id"]
    assert "429" in str(failures[0])


async def test_discover_and_delegate_to_another_engine_under_parent_ceiling(authorized_host):
    from lib.db.repositories.agent_repo import AgentRepository

    service, driver, host, _ = authorized_host
    manager = service.session_manager
    sid = await manager.send_new_session("work", "first", permission_mode="auto-accept-edits")
    await _wait_idle(service, sid)
    other = FakeEngineDriver(
        engine_kind="codex",
        capabilities=EngineCapabilities(
            engine_kind="codex", supported_permission_modes=["approval-required", "full-access"]
        ),
    )
    manager.drivers.register(other)
    async with service.meta_store._session_factory() as db:
        agents = AgentRepository(db)
        ready = await agents.create(display_name="Reviewer", engine_kind="codex", models=["review-model"])
        await agents.create(display_name="Offline", engine_kind="acp")
        await agents.create(display_name="Other user", user_id="someone-else")
        provider = await CustomProviderRepository(db).create_provider(
            display_name="Relay",
            discovery_format="openai",
            base_url="https://relay.example/v1",
            api_key="sk-relay-secret",
            models=[
                {
                    "model_id": "text-relay",
                    "display_name": "Text",
                    "endpoint": "openai-responses",
                    "is_enabled": True,
                    "is_default": True,
                }
            ],
        )
        await db.commit()

    async with host.run(), _tools(host, driver.opened_specs[-1]) as session:
        listing = await session.call_tool("orchestrator_capabilities", {})
        options = listing.structured_content["orchestrator_capabilities"]
        assert options["inherited"]["engine_kind"] == "claude_code"
        assert options["inherited"]["permission_mode"] == "auto-accept-edits"
        assert [a["name"] for a in options["agents"]] == ["Reviewer"]
        assert options["agents"][0]["supported_permission_modes"] == ["approval-required", "full-access"]
        assert "sk-relay-secret" not in str(listing)
        found = await session.call_tool("orchestrator_capabilities", {"search": "TEXT-relay"})
        filtered = found.structured_content["orchestrator_capabilities"]
        assert not filtered["agents"]
        assert filtered["providers"] == [
            {
                "engine_kind": "codex",
                "wire_protocol": "openai_responses",
                "provider_id": f"custom-{provider.id}",
                "credential_type": "custom",
                "credential_id": provider.id,
                "models": ["text-relay"],
                "supported_permission_modes": ["approval-required", "full-access"],
            }
        ]

        args = {
            "task": "Check continuity",
            "mode": "wait",
            "title": "Continuity",
            "target": json.dumps({"agent_id": ready.id, "model": "review-model", "reasoning_effort": "high"}),
        }
        escalation = await session.call_tool("delegate_task", {**args, "permission_mode": "full-access"})
        assert escalation.structured_content["problem"]["code"] == "permission_mode_escalation_denied"
        unsupported = await session.call_tool("delegate_task", {**args, "permission_mode": "auto-accept-edits"})
        assert unsupported.structured_content["problem"]["code"] == "invalid_request"
        assert "approval-required" in unsupported.structured_content["problem"]["detail"]
        for invalid in (
            "bad json",
            {"agent_id": ready.id, "engine_kind": "pi"},
            {"provider_id": f"custom-{provider.id}", "credential_id": provider.id + 1},
        ):
            rejected = await session.call_tool("delegate_task", {**args, "target": invalid})
            assert rejected.structured_content["problem"]["code"] == "invalid_request"
        assert not other.opened_specs

        async def negotiate(handle):
            other.capabilities = other.capabilities.without_permission_mode("auto-accept-edits")

        other.capabilities = EngineCapabilities(engine_kind="codex")
        other.before_start = negotiate
        unsupported = await session.call_tool("delegate_task", {**args, "permission_mode": "auto-accept-edits"})
        assert unsupported.structured_content["problem"]["code"] == "invalid_request"
        assert not other.handles[-1].sent_messages
        response = await session.call_tool("delegate_task", args)
        child = response.structured_content["delegated_task"]
        assert (child["engine_kind"], child["model"], child["title"]) == ("codex", "review-model", "Continuity")
        assert child["status"] == "completed"
        assert child["work_state"] == "result_available"
        spec = other.opened_specs[-1]
        assert spec.connection.id == ready.id
        assert spec.permission_mode == "approval-required"
        assert spec.reasoning_effort == "high"
        assert spec.model == "review-model"
        entries = await service.event_log_store.list_after(sid)
        outcome = next(
            e
            for e in entries
            if e.get("subtype") == ENTRY_SUBTYPE_SUBAGENT_OUTCOME and e["delegated_session_id"] == child["task_id"]
        )
        assert (outcome["target_engine_kind"], outcome["target_model"], outcome["title"]) == (
            "codex",
            "review-model",
            "Continuity",
        )


async def test_delegated_destructive_tool_requires_parent_approval(authorized_host):
    service, driver, host, effects = authorized_host
    manager = service.session_manager
    sid = await manager.send_new_session("work", "first", permission_mode="auto-accept-edits")
    await _wait_idle(service, sid)

    async def edit(ctx):
        async with _tools(host, ctx.spec) as child:
            result = await child.call_tool("edit_timeline", _MIXED)
            ctx.emit({"type": "result", "result": result.structured_content["problem"]["code"]})

    driver.turn_handler = edit
    async with (
        asyncio.timeout(5),
        host.run(),
        _tools(host, driver.opened_specs[-1]) as session,
        manager.stream_messages(sid) as stream,
    ):
        call = asyncio.create_task(session.call_tool("delegate_task", {"task": "edit", "mode": "wait"}))
        prompt = (await wait_message(stream, "approval"))["approval"]
        assert prompt["category"] == "destructive"
        assert prompt["session_id"] == sid
        await service.respond_approval(sid, prompt["approval_id"], ApprovalResolution(decision="deny"))
        assert (await call).structured_content["delegated_task"]["summary"] == "permission_denied"
        assert not effects


async def test_delegated_task_retry_status_and_cancellation(authorized_host):
    service, driver, host, _ = authorized_host
    manager = service.session_manager
    sid = await manager.send_new_session("work", "first", permission_mode="auto-accept-edits")
    await _wait_idle(service, sid)
    running = asyncio.Event()

    async def hold(ctx):
        running.set()
        await asyncio.Event().wait()

    driver.turn_handler = hold
    args = {"task": "Review", "client_request_id": "retry", "title": "Continuity"}
    async with asyncio.timeout(5), host.run(), _tools(host, driver.opened_specs[-1]) as session:
        first, retry = await asyncio.gather(*(session.call_tool("delegate_task", args) for _ in range(2)))
        accepted = first.structured_content["delegated_task"]
        assert retry.structured_content["delegated_task"]["task_id"] == accepted["task_id"]
        await running.wait()
        assert len(driver.opened_specs) == 2
        token = driver.opened_specs[-1].mcp_bearer_token
        assert host.registry.resolve(token)
        task = {"task_id": accepted["task_id"]}
        status = (await session.call_tool("task_status", task)).structured_content["delegated_task"]
        assert status["status"] == "running"
        assert status["work_state"] == "working"
        assert "Do not poll" in status["next"]
        assert status["started_at"]
        cancelled = (await session.call_tool("task_cancel", task)).structured_content["delegated_task"]
        assert cancelled["status"] == "cancelled"
        assert cancelled["work_state"] == "result_available"
        assert cancelled["completed_at"]
        assert not cancelled["next"]
        assert driver.handles[-1].interrupted
        assert host.registry.resolve(token) is None
        for name in ("task_cancel", "task_status"):
            assert (await session.call_tool(name, task)).structured_content["delegated_task"] == cancelled
        assert (await session.call_tool("delegate_task", args)).structured_content["delegated_task"] == cancelled
        assert len(driver.opened_specs) == 2

    factory = service.meta_store._session_factory
    async with factory() as db:
        delivery = await WakeupDeliveryRepository(db).get(accepted["delivery_id"])
        assert delivery
        assert delivery.status == "suppressed"
        assert delivery.terminal_payload
        assert delivery.terminal_payload["status"] == "cancelled"
    await service.wakeup_coordinator.reconcile_on_startup()
    assert len(driver.handles[0].sent_messages) == 1
    restarted = DelegatedTaskOrchestrator(
        token_registry=host.registry, mcp_url_provider=lambda: "", session_factory=factory
    )
    restored = await restarted.task_status(sid, task["task_id"])
    assert restored.value
    assert restored.value.model_dump() == cancelled
    missing = await restarted.task_cancel("different-session", task["task_id"])
    assert missing.problem
    assert missing.problem.code == "task_not_found"
