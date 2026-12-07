"""Integration tests for dual-scope LLM Wiki memory tools across loopback session MCP and external /mcp."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.auth.provider import AccessToken, TokenVerifier

from lib.project.project_manager import ProjectManager
from server.remote_mcp import build_remote_mcp_server
from server.services.project.workflow_planner import WorkflowPlanner
from server.session_mcp import SESSION_MCP_PATH, SessionMCPHost, SessionMCPTokenRegistry
from server.tool_runtime import Services
from tests.fakes import FakeConfigResolver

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
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=host),
            base_url="http://127.0.0.1",
            headers={"Authorization": f"Bearer {token}"},
        ) as client,
        streamable_http_client(f"http://127.0.0.1{SESSION_MCP_PATH}", http_client=client) as (
            read_stream,
            write_stream,
            _,
        ),
        ClientSession(read_stream, write_stream) as mcp_session,
    ):
        await mcp_session.initialize()
        return await mcp_session.call_tool(tool, args)


async def test_dual_scope_memory_works_across_session_mcp_and_external_mcp_with_trash_and_review_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for env_key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(env_key, raising=False)

    pm = _seed_projects(tmp_path)
    services = Services(projects=pm, workflow_planner=WorkflowPlanner(pm), capabilities=FakeConfigResolver())
    registry = SessionMCPTokenRegistry()
    session_host = SessionMCPHost(registry=registry, services_factory=lambda _grant: services)
    tok_a = registry.issue(session_id="sess-a", project_name="proj-a", data_root=pm.data_root, role="main")
    tok_b = registry.issue(session_id="sess-b", project_name="proj-b", data_root=pm.data_root, role="main")
    tok_review = registry.issue(
        session_id="sess-review",
        project_name="proj-a",
        data_root=pm.data_root,
        role="review",
        parent_session_id="sess-a",
        parent_tool_call_id="toolu_1",
    )

    remote_server = build_remote_mcp_server(projects=pm, services=services, token_verifier=_AllowTestKey())
    remote_app = remote_server.streamable_http_app()

    async with session_host.run(), remote_server.session_manager.run():
        write_proj = await _call_session_mcp(
            session_host,
            tok_a.token,
            "write_project_memory",
            {
                "filename": "visual-style.md",
                "content": "---\nname: 视觉风格\ndescription: 青灰水墨\ntype: project\n---\n全片使用青灰水墨调，见 [[pacing]]。\n",
            },
        )
        assert not write_proj.isError
        assert write_proj.structuredContent["project_memory_file"]["links"] == ["pacing"]

        append_log = await _call_session_mcp(
            session_host,
            tok_a.token,
            "write_project_memory",
            {"filename": "log.md", "content": "- 2026-12-07 Ingest visual-style.md\n", "mode": "append"},
        )
        assert not append_log.isError

        write_user = await _call_session_mcp(
            session_host,
            tok_a.token,
            "write_user_memory",
            {
                "filename": "creator-prefs.md",
                "content": "---\nname: 节奏偏好\ndescription: 台词精炼\ntype: user\n---\n偏好紧凑台词与短镜头。\n",
            },
        )
        assert not write_user.isError

        search_user_from_b = await _call_session_mcp(
            session_host,
            tok_b.token,
            "search_user_memory",
            {"query": "紧凑台词"},
        )
        assert not search_user_from_b.isError
        assert [h["filename"] for h in search_user_from_b.structuredContent["user_memory_search"]["hits"]] == [
            "creator-prefs.md"
        ]

        search_proj_from_b = await _call_session_mcp(
            session_host,
            tok_b.token,
            "search_project_memory",
            {"query": "青灰水墨"},
        )
        assert search_proj_from_b.structuredContent["project_memory_search"]["hits"] == []

        review_read = await _call_session_mcp(
            session_host,
            tok_review.token,
            "search_project_memory",
            {"query": "青灰水墨"},
        )
        assert not review_read.isError
        assert [h["filename"] for h in review_read.structuredContent["project_memory_search"]["hits"]] == [
            "visual-style.md"
        ]

        review_write_proj = await _call_session_mcp(
            session_host,
            tok_review.token,
            "write_project_memory",
            {"filename": "forbidden.md", "content": "nope"},
        )
        assert review_write_proj.isError

        review_write_user = await _call_session_mcp(
            session_host,
            tok_review.token,
            "write_user_memory",
            {"filename": "forbidden.md", "content": "nope"},
        )
        assert review_write_user.isError

        async with (
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=remote_app),
                base_url="http://127.0.0.1",
                headers={"Authorization": "Bearer arc-test-key"},
            ) as remote_client,
            streamable_http_client("http://127.0.0.1/", http_client=remote_client) as (
                r_read,
                r_write,
                _,
            ),
            ClientSession(r_read, r_write) as remote_mcp,
        ):
            await remote_mcp.initialize()
            ext_search = await remote_mcp.call_tool("search_project_memory", {"project": "proj-a", "query": "青灰水墨"})
            assert not ext_search.isError
            assert [h["filename"] for h in ext_search.structuredContent["project_memory_search"]["hits"]] == [
                "visual-style.md"
            ]

            ext_user = await remote_mcp.call_tool("read_user_memory", {"filename": "creator-prefs.md"})
            assert not ext_user.isError
            assert "紧凑台词" in ext_user.structuredContent["user_memory_file"]["content"]

            ext_delete = await remote_mcp.call_tool(
                "delete_project_memory", {"project": "proj-a", "filename": "visual-style.md"}
            )
            assert not ext_delete.isError
            assert ext_delete.structuredContent["project_memory_file"]["moved_to_trash"] is True

            ext_after_delete = await remote_mcp.call_tool(
                "search_project_memory", {"project": "proj-a", "query": "青灰水墨"}
            )
            assert ext_after_delete.structuredContent["project_memory_search"]["hits"] == []

            trash_list = await remote_mcp.call_tool("list_trash_records", {"project": "proj-a"})
            record_id = trash_list.structuredContent["trash_records"]["records"][0]["id"]
            restored = await remote_mcp.call_tool("restore_trash_record", {"project": "proj-a", "record_id": record_id})
            assert not restored.isError

            ext_after_restore = await remote_mcp.call_tool(
                "search_project_memory", {"project": "proj-a", "query": "青灰水墨"}
            )
            assert [h["filename"] for h in ext_after_restore.structuredContent["project_memory_search"]["hits"]] == [
                "visual-style.md"
            ]
