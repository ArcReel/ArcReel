"""Integration tests for dual-scope LLM Wiki memory tools across loopback session MCP and external /mcp."""

from pathlib import Path
from typing import Any

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.auth.provider import AccessToken, TokenVerifier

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


async def test_dual_scope_memory_works_across_session_mcp_and_external_mcp_with_trash_and_general_boundary(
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
        write_proj = await _call_session_mcp(
            session_host,
            tok_a.token,
            "write_project_memory",
            {
                "filename": "visual-style.md",
                "content": "---\nname: 视觉风格\ndescription: 青灰水墨\ntype: project\n---\n全片使用青灰水墨调，见 [[pacing]]。\n",
            },
        )
        assert not write_proj.is_error
        assert write_proj.structured_content["project_memory_file"]["links"] == ["pacing"]

        append_log = await _call_session_mcp(
            session_host,
            tok_a.token,
            "write_project_memory",
            {"filename": "log.md", "content": "- 2026-12-07 Ingest visual-style.md\n", "mode": "append"},
        )
        assert not append_log.is_error

        write_user = await _call_session_mcp(
            session_host,
            tok_a.token,
            "write_user_memory",
            {
                "filename": "creator-prefs.md",
                "content": "---\nname: 节奏偏好\ndescription: 台词精炼\ntype: user\n---\n偏好紧凑台词与短镜头。\n",
            },
        )
        assert not write_user.is_error

        search_user_from_b = await _call_session_mcp(
            session_host,
            tok_b.token,
            "search_user_memory",
            {"query": "紧凑台词"},
        )
        assert not search_user_from_b.is_error
        assert [h["filename"] for h in search_user_from_b.structured_content["user_memory_search"]["hits"]] == [
            "creator-prefs.md"
        ]

        search_proj_from_b = await _call_session_mcp(
            session_host,
            tok_b.token,
            "search_project_memory",
            {"query": "青灰水墨"},
        )
        assert search_proj_from_b.structured_content["project_memory_search"]["hits"] == []

        general_read = await _call_session_mcp(
            session_host,
            tok_general.token,
            "search_project_memory",
            {"query": "青灰水墨"},
        )
        assert not general_read.is_error
        assert [h["filename"] for h in general_read.structured_content["project_memory_search"]["hits"]] == [
            "visual-style.md"
        ]

        general_write_proj = await _call_session_mcp(
            session_host,
            tok_general.token,
            "write_project_memory",
            {"filename": "forbidden.md", "content": "nope"},
        )
        assert general_write_proj.is_error

        general_write_user = await _call_session_mcp(
            session_host,
            tok_general.token,
            "write_user_memory",
            {"filename": "forbidden.md", "content": "nope"},
        )
        assert general_write_user.is_error

        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=remote_app),
                base_url="http://127.0.0.1",
                headers={"Authorization": "Bearer arc-test-key"},
            ) as remote_client,
            Client(streamable_http_client("http://127.0.0.1/", http_client=remote_client)) as remote_mcp,
        ):
            ext_search = await remote_mcp.call_tool("search_project_memory", {"project": "proj-a", "query": "青灰水墨"})
            assert not ext_search.is_error
            assert [h["filename"] for h in ext_search.structured_content["project_memory_search"]["hits"]] == [
                "visual-style.md"
            ]

            ext_user = await remote_mcp.call_tool("read_user_memory", {"filename": "creator-prefs.md"})
            assert not ext_user.is_error
            assert "紧凑台词" in ext_user.structured_content["user_memory_file"]["content"]

            ext_delete = await remote_mcp.call_tool(
                "delete_project_memory", {"project": "proj-a", "filename": "visual-style.md"}
            )
            assert not ext_delete.is_error
            assert ext_delete.structured_content["project_memory_file"]["moved_to_trash"] is True

            ext_after_delete = await remote_mcp.call_tool(
                "search_project_memory", {"project": "proj-a", "query": "青灰水墨"}
            )
            assert ext_after_delete.structured_content["project_memory_search"]["hits"] == []

            trash_list = await remote_mcp.call_tool("list_trash_records", {"project": "proj-a"})
            record_id = trash_list.structured_content["trash_records"]["records"][0]["id"]
            restored = await remote_mcp.call_tool("restore_trash_record", {"project": "proj-a", "record_id": record_id})
            assert not restored.is_error

            ext_after_restore = await remote_mcp.call_tool(
                "search_project_memory", {"project": "proj-a", "query": "青灰水墨"}
            )
            assert [h["filename"] for h in ext_after_restore.structured_content["project_memory_search"]["hits"]] == [
                "visual-style.md"
            ]
