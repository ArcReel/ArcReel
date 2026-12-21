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
from server.services.project import agent_memory
from server.services.runtime import CallerContext, ProjectScope, Services, ToolRequest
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
        if tool == "list":
            return {t.name for t in (await mcp_session.list_tools()).tools if t.name.startswith("memory_")}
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
        assert await _call_session_mcp(session_host, tok_a.token, "list", {}) == {
            "memory_save",
            "memory_search",
            "memory_forget",
        }
        assert await _call_session_mcp(session_host, tok_general.token, "list", {}) == {"memory_search"}
        args = {"text": "青灰水墨", "kind": "style", "scope": "project", "why": "雨季"}
        saved = await _call_session_mcp(session_host, tok_a.token, "memory_save", args)
        assert not saved.is_error
        result = saved.structured_content["memory"]
        assert result["action"] == "created"
        assert result["total_active"] == result["in_digest_count"] == 1
        assert result["overflow_count"] == 0
        assert "hint" not in result
        fact = result["fact"]
        assert fact["origin"] == "agent"
        revision = {**args, "id": fact["id"], "text": "青灰水墨夜景 35mm", "kind": "preference"}
        assert (
            await _call_session_mcp(session_host, tok_a.token, "memory_save", {**revision, "scope": "global"})
        ).is_error
        updated = await _call_session_mcp(session_host, tok_a.token, "memory_save", revision)
        assert updated.structured_content["memory"]["action"] == "updated"
        unchanged = await _call_session_mcp(session_host, tok_a.token, "memory_save", revision)
        assert unchanged.structured_content["memory"]["action"] == "unchanged"
        assert (await _call_session_mcp(session_host, tok_general.token, "memory_forget", {"id": fact["id"]})).is_error
        assert updated.structured_content["memory"]["fact"]["id"] == fact["id"]
        fact = updated.structured_content["memory"]["fact"]
        assert fact["previous"]["text"] == args["text"]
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

        for i in range(4):
            large = await _call_session_mcp(
                session_host, tok_a.token, "memory_save", {"kind": "fact", "text": str(i) + "z" * 499}
            )
            summary = large.structured_content["memory"]
            assert summary["total_active"] == i + 3
            assert summary["in_digest_count"] + summary["overflow_count"] == i + 3
            if i == 3:
                assert summary["overflow_count"] > 0
                assert summary["hint"]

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


def test_memory_prompt_disabled_empty_and_overflow(tmp_path):
    from lib.agent.memory_facts import FactInput
    from server.agent_runtime.session_models import build_append_system_prompt

    pm = _seed_projects(tmp_path)
    project = pm.get_project_path("proj-a")
    memory = SessionMemory(pm.layout, "default", project)

    def prompt():
        return build_append_system_prompt(project_name="proj-a", project_cwd=project, data_root=tmp_path, locale="en")

    empty = prompt()
    assert all(
        term in empty for term in ("Query:", "Ingest:", "Lint:", "memory_search", "memory_save", "memory_forget")
    )
    assert "Creative context" not in empty
    memory.global_store.set_enabled(False)
    off = prompt()
    assert "memory" not in off.lower().replace(str(project).lower(), "")
    memory.global_store.set_enabled(True)
    assert prompt() == empty
    for store in [memory.global_store, memory.project_store]:
        fact = store.save(FactInput(text="sensitive", kind="fact"), "user")
        assert f"(id={fact.id}) sensitive" in prompt()
        store.set_enabled(False)
        assert prompt() == off
        store.set_enabled(True)
    for i in range(4):
        memory.project_store.save(FactInput(text=str(i) + "x" * 499, kind="style"), "agent")
    full = prompt()
    assert full.startswith(empty)
    assert full.count("x" * 499) == 3
    assert "…" not in full
    assert "Additional memories via memory_search: 1" in full


def test_agent_limits_and_controls():
    from pydantic import ValidationError

    from server.services.project.agent_memory import SaveMemoryRequest

    assert SaveMemoryRequest(text="\x00test\x07", kind="fact", why="A\nB").text == "test"
    for extra in ({"text": "\x00"}, {"text": "a" * 501}, {"why": "a" * 241}, {"pinned": True}):
        with pytest.raises(ValidationError):
            SaveMemoryRequest.model_validate({"text": "test", "kind": "fact", **extra})


async def test_general_cannot_mutate_memory_via_service(tmp_path):
    pm = _seed_projects(tmp_path)
    services = Services(projects=pm, capabilities=FakeConfigResolver())
    scope = ProjectScope("proj-a", pm.data_root)
    caller = CallerContext(user_id="default", source="session_mcp", role="general")
    saved = await agent_memory.save(
        ToolRequest(agent_memory.SaveMemoryRequest(text="night", kind="style")), scope, caller, services
    )
    forgotten = await agent_memory.forget(
        ToolRequest(agent_memory.ForgetMemoryRequest(id="any")), scope, caller, services
    )
    for outcome in (saved, forgotten):
        assert outcome.problem is not None
        assert outcome.problem.code == "tool_not_found"
