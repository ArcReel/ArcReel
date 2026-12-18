"""Integration tests for atomic memory tools across loopback session MCP and external /mcp."""

import asyncio
from pathlib import Path
from typing import Any

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.auth.provider import AccessToken, TokenVerifier

from lib.agent.memory_facts import SessionMemory
from lib.project.project_manager import ProjectManager
from server.agent_runtime.authorization import SessionPermissions
from server.mcp.remote_mcp import build_remote_mcp_server, remote_mcp_app
from server.mcp.session_mcp import SESSION_MCP_PATH, SessionMCPHost, SessionMCPTokenRegistry
from server.services.runtime import Services
from tests.fakes import FakeConfigResolver
from tests.integration.server.agent_tool_support import allow_once

pytestmark = pytest.mark.usefixtures("bound_db_factory")


class _AllowTestKey(TokenVerifier):
    async def verify_token(self, token: str) -> AccessToken | None:
        if token == "arc-test-key":
            return AccessToken(token=token, client_id="tester", scopes=["arcreel"])
        return None


def _seed_projects(tmp_path: Path) -> ProjectManager:
    pm = ProjectManager(tmp_path)
    for name in ("proj-a", "proj-b"):
        pm.create_project(name, content_mode="drama")
        pm.create_project_metadata(name, name.upper(), "", "drama")
    return pm


async def _call_session_mcp(host: SessionMCPHost, token: str, tool: str, args: dict[str, Any]) -> Any:
    async with (
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=host),
            base_url="http://127.0.0.1",
            headers={"Authorization": f"Bearer {token}"},
        ) as client,
        Client(streamable_http_client(f"http://127.0.0.1{SESSION_MCP_PATH}", http_client=client)) as mcp_session,
    ):
        return await mcp_session.call_tool(tool, args)


async def test_dual_scope_memory_works_across_session_mcp_and_external_mcp_with_general_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for env_key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(env_key, raising=False)

    pm = _seed_projects(tmp_path)
    services = Services(projects=pm, capabilities=FakeConfigResolver())
    registry = SessionMCPTokenRegistry()
    session_host = SessionMCPHost(registry=registry, services_factory=lambda _grant: services)
    tok_a = registry.issue(
        session_id="sess-a",
        project_name="proj-a",
        data_root=pm.data_root,
        role="main",
        permissions=SessionPermissions(prompt=allow_once),
    )
    tok_b = registry.issue(session_id="sess-b", project_name="proj-b", data_root=pm.data_root, role="main")
    tok_general = registry.issue(
        session_id="sess-general",
        project_name="proj-a",
        data_root=pm.data_root,
        role="general",
        parent_session_id="sess-a",
        parent_tool_call_id="toolu_1",
    )

    remote_server = build_remote_mcp_server(projects=pm, services=services, token_verifier=_AllowTestKey())
    remote_app = remote_mcp_app(remote_server)

    async with session_host.run(), remote_server.session_manager.run():
        memory = SessionMemory(pm.layout, "default", pm.layout.projects_dir / "proj-a")
        args = {"text": "青灰水墨", "kind": "style", "scope": "project", "why": "雨季"}
        saved = await _call_session_mcp(session_host, tok_a.token, "memory_save", args)
        assert not saved.is_error
        fact = saved.structured_content["memory"]
        assert fact["origin"] == "agent"
        updated = await _call_session_mcp(session_host, tok_a.token, "memory_save", {**args, "kind": "preference"})
        assert updated.structured_content["memory"]["id"] == fact["id"]
        fact = updated.structured_content["memory"]
        assert fact["kind"] == "preference"
        assert (await _call_session_mcp(session_host, tok_general.token, "memory_save", args)).is_error
        assert (
            await _call_session_mcp(session_host, tok_general.token, "memory_search", {"query": "雨季"})
        ).structured_content["memories"] == [fact]
        assert not (
            await _call_session_mcp(session_host, tok_a.token, "memory_save", {**args, "scope": "global"})
        ).is_error
        hits = (
            await _call_session_mcp(session_host, tok_b.token, "memory_search", {"query": "水墨"})
        ).structured_content["memories"]
        assert [h["scope"] for h in hits] == ["global"]

        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=session_host),
                base_url="http://127.0.0.1",
                headers={"Authorization": f"Bearer {tok_a.token}"},
            ) as client,
            Client(streamable_http_client(f"http://127.0.0.1{SESSION_MCP_PATH}", http_client=client)) as session,
        ):
            names = {"memory_save", "memory_search", "memory_forget"}
            assert {t.name for t in (await session.list_tools()).tools if "memory" in t.name} == names
            for store in (memory.project_store, memory.global_store):
                await asyncio.to_thread(store.set_enabled, False)
                assert not any("memory" in t.name for t in (await session.list_tools()).tools)
                for name, payload in [
                    ("memory_save", args),
                    ("memory_search", {"query": ""}),
                    ("memory_forget", {"id": fact["id"]}),
                ]:
                    assert (await session.call_tool(name, payload)).is_error
                await asyncio.to_thread(store.set_enabled, True)

        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=remote_app),
                base_url="http://127.0.0.1",
                headers={"Authorization": "Bearer arc-test-key"},
            ) as remote_client,
            Client(streamable_http_client("http://127.0.0.1/", http_client=remote_client)) as remote_mcp,
        ):
            query = {"project": "proj-a", "query": "青灰", "scope": "project", "limit": 1, "kind": "preference"}
            assert (await remote_mcp.call_tool("memory_search", query)).structured_content["memories"] == [fact]
            await asyncio.to_thread(memory.project_store.set_enabled, False)
            assert (await remote_mcp.call_tool("memory_search", query)).is_error
            await asyncio.to_thread(memory.project_store.set_enabled, True)
            deleted = await remote_mcp.call_tool("memory_forget", {"project": "proj-a", "id": fact["id"]})
            assert not deleted.is_error
            assert (await remote_mcp.call_tool("memory_search", query)).structured_content["memories"] == []
            await asyncio.to_thread(memory.global_store.set_enabled, False)
            assert not any("memory" in t.name for t in (await remote_mcp.list_tools()).tools)
            assert (await remote_mcp.call_tool("memory_search", query)).is_error


def test_disabled_startup_prompt_equals_empty_prompt(tmp_path):
    from lib.agent.memory_facts import FactInput
    from server.agent_runtime.session_models import build_append_system_prompt

    pm = _seed_projects(tmp_path)
    project = pm.get_project_path("proj-a")
    memory = SessionMemory(pm.layout, "default", project)

    def prompt():
        return build_append_system_prompt(project_name="proj-a", project_cwd=project, data_root=tmp_path, locale="en")

    empty = prompt()
    assert "memory" not in empty.lower().replace(str(project).lower(), "")
    for store in [memory.global_store, memory.project_store]:
        store.save(FactInput(text="sensitive", kind="fact"), "user")
        assert "sensitive" in prompt()
        store.set_enabled(False)
        assert prompt() == empty
        store.set_enabled(True)
