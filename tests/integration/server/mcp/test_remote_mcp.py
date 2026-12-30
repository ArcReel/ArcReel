import asyncio
import io
import logging
from pathlib import Path

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent

from lib.artifacts.artifact_activation import activate_artifact_target_state
from lib.generation.generation_batch import GenerationBatchRequestSnapshot
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_queue_client import submit_generation_batch
from lib.generation.generation_result import GenerationSelectionMode
from lib.infra.api_errors import ConflictError
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import (
    MIGRATION_FAILURE_CODE,
    record_migration_failure,
)
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from server.agent_toolset.declaration import ToolRisk
from server.agent_toolset.toolset import tool_risk
from server.http.auth import create_download_token, create_token
from server.http.cors_config import resolve_cors_policy
from server.mcp.remote_mcp import (
    ArcApiKeyVerifier,
    RemoteMCPHost,
    build_remote_mcp_server,
    mount_remote_mcp,
    remote_mcp_app,
)
from server.services.runtime import Services
from tests.factories import register_project_sources
from tests.fakes import FakeConfigResolver
from tests.integration.server.agent_tool_support import session_mcp_client


@pytest.fixture
def remote_projects(tmp_path: Path) -> ProjectManager:
    projects_root = tmp_path / "projects"
    manager = ProjectManager(tmp_path)
    manager.create_project("demo", content_mode="drama")
    manager.create_project_metadata("demo", "Demo", "", "drama")
    project_dir = projects_root / "demo"
    register_project_sources(manager, "demo", own_episodes=("第一集原文",))
    (project_dir / "scripts").mkdir(exist_ok=True)
    (project_dir / "scripts" / "episode_1.json").write_text('{"episode":1,"scenes":[]}', encoding="utf-8")
    activate_artifact_target_state(project_dir, bump_schema=False)

    return manager


@pytest.fixture
def remote_server(remote_projects: ProjectManager):

    async def verify_api_key(token: str):
        return {"sub": "apikey:test", "via": "apikey"} if token == "arc-valid" else None

    services = Services(
        projects=remote_projects,
        capabilities=FakeConfigResolver(image_backend_error=ValueError("image capability unavailable")),
    )
    return build_remote_mcp_server(
        projects=remote_projects, services=services, token_verifier=ArcApiKeyVerifier(verify_api_key)
    )


@pytest.fixture
def remote_batch_server(remote_projects: ProjectManager, db_factory, monkeypatch: pytest.MonkeyPatch):
    from tests.fakes import bind_session_factory

    bind_session_factory(monkeypatch, db_factory)

    async def verify_api_key(token: str):
        subjects = {
            "arc-valid": "apikey:test",
            "arc-user-a": "apikey:user-a",
            "arc-user-b": "apikey:user-b",
        }
        return {"sub": subjects[token], "via": "apikey"} if token in subjects else None

    queue = GenerationQueue(session_factory=db_factory, project_manager=remote_projects)
    services = Services(
        projects=remote_projects,
        capabilities=FakeConfigResolver(),
        queue=queue,
    )
    return (
        build_remote_mcp_server(
            projects=remote_projects,
            services=services,
            token_verifier=ArcApiKeyVerifier(verify_api_key),
        ),
        queue,
    )


def _mounted(server) -> FastAPI:
    app = FastAPI()
    mount_remote_mcp(app, remote_mcp_app(server))
    return app


async def test_mcp_hosts_publish_the_same_risks(remote_projects, remote_server) -> None:
    app = _mounted(remote_server)
    async with (
        remote_server.session_manager.run(),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": "Bearer arc-valid"}
        ) as http,
        Client(streamable_http_client("http://127.0.0.1/mcp", http_client=http)) as remote,
        session_mcp_client(project_name="demo", data_root=remote_projects.data_root) as session,
    ):
        external = {t.name: t for t in (await remote.list_tools()).tools}
        embedded = {t.name: t for t in (await session.list_tools()).tools}
        for name in ("list_projects", "create_project", "list_project_files", "read_project_file"):
            denied = await session.call_tool(name, {})
            assert denied.structured_content["problem"]["code"] == "tool_not_allowed_in_session"
        files = await remote.call_tool("list_project_files", {"project": "demo"})
        assert files.structured_content["project_files"]["content_digest"]
        result = await remote.call_tool("read_project_file", {"project": "demo", "path": "project.json"})
        file = result.structured_content["project_file"]
        assert file["content"]["title"] == "Demo"
        full = await remote.call_tool(
            "get_project_context", {"project": "demo", "section": "project", "detail": "full"}
        )
        context = full.structured_content["project_context"]
        assert context["project"] == file["content"]
        assert file["content_digest"] == context["content_digest"]
        assert file["content_digest"].startswith("sha256-v1:")
        assert "revision" not in file

    assert {
        "generate_videos",
        "manage_timeline",
        "get_project_content",
        "get_pending_items",
        "list_character_derivatives",
        "rename_character_derivative",
        "list_active_tasks",
        "get_generation_batch",
        "cancel_generation_batch",
        "cancel_task",
        "recheck_provider_asset_link",
        "release_provider_asset_link",
        "copy_timeline",
        "render_final_cut",
        "export_jianying_draft",
        "get_workflow_plan",
        "get_script_plan_content",
        "patch_script_plan",
        "generate_script_plan",
        "generate_episode_script",
        "confirm_script_review",
        "complete_script_plan_rebuild",
    }.isdisjoint(external)
    assert {
        "get_episode_script",
        "patch_episode_script",
        "read_source_window",
        "cut_episodes",
        "create_timeline",
        "delete_episode",
        "upsert_project_assets",
        "get_project_context",
        "export_timeline",
    } <= embedded.keys()
    assert {"write_script", "redo_script", "plan_episodes"}.isdisjoint(embedded.keys() | external.keys())
    assert embedded["patch_episode_script"].annotations.destructive_hint
    assert embedded["estimate_generation"].annotations.read_only_hint
    assert "付费生成" in embedded["submit_generation"].description
    assert not embedded["rename_timeline"].annotations.destructive_hint
    assert embedded["delete_timeline"].annotations.destructive_hint
    for name in ("estimate_generation", "submit_generation", "rename_timeline", "delete_timeline"):
        schema = embedded[name].input_schema
        assert schema["additionalProperties"] is False
        assert {"preview"}.isdisjoint(schema["properties"])
    assert external.keys() - embedded.keys() == {
        "list_projects",
        "create_project",
        "list_project_files",
        "read_project_file",
        "retry_project_migration",
    }
    for name, tool in external.items():
        assert isinstance(tool_risk(name), ToolRisk), name
        assert tool.annotations is not None, name
        assert tool.annotations.read_only_hint is not None, name
        assert tool.description
        assert MIGRATION_FAILURE_CODE not in tool.description, name
    for name, tool in embedded.items():
        assert tool.annotations == external[name].annotations, name
        if name in {"submit_generation", "export_timeline"}:
            assert "自动唤醒" in tool.description
            assert "poll_after_seconds" not in tool.description
            assert "自动唤醒" not in external[name].description
            assert "get_generation_status" in external[name].description
            assert "poll_after_seconds" in external[name].description
        else:
            assert tool.description == external[name].description, name
    assert embedded["query_provider_assets"].annotations.read_only_hint
    assert not embedded["update_provider_asset_link"].annotations.read_only_hint
    assert "user_requested" not in embedded["upload_to_provider_asset_library"].input_schema["properties"]
    assert tool_risk("upload_to_provider_asset_library") is ToolRisk.EDIT


async def test_session_rechecks_migration_on_discovery_and_invocation(remote_projects):
    project = remote_projects.get_project_path("demo")
    async with session_mcp_client(project_name="demo", data_root=remote_projects.data_root) as session:
        retry = "retry_project_migration"
        assert retry not in {tool.name for tool in (await session.list_tools()).tools}
        denied = await session.call_tool(retry, {})
        assert denied.structured_content["problem"]["code"] == "tool_not_found"
        record_migration_failure(project, ValueError("bad project"), schema_version=CURRENT_PROJECT_SCHEMA_VERSION)
        assert retry in {tool.name for tool in (await session.list_tools()).tools}
        for args in ({}, {"section": "pending_items"}, {"section": "assets"}):
            failed = await session.call_tool("get_project_context", args)
            assert failed.structured_content["problem"]["code"] == MIGRATION_FAILURE_CODE
            assert any(isinstance(block, TextContent) and retry in block.text for block in failed.content)
        repaired = await session.call_tool(retry, {})
        assert not repaired.is_error
        assert retry not in {tool.name for tool in (await session.list_tools()).tools}
        assert not (await session.call_tool("get_project_context", {})).is_error


def test_remote_mcp_accepts_source_upload_sized_requests(remote_server) -> None:
    remote_mcp_app(remote_server)
    assert remote_server.session_manager.max_request_body_size > 300 * 1024 * 1024


def test_remote_mcp_rejects_mismatched_projects_roots(tmp_path: Path) -> None:
    projects = ProjectManager(tmp_path / "scope-projects")
    services = Services(
        projects=ProjectManager(tmp_path / "service-projects"),
        capabilities=FakeConfigResolver(image_backend_error=ValueError("image capability unavailable")),
    )

    with pytest.raises(ValueError, match="同一项目根"):
        build_remote_mcp_server(projects=projects, services=services)


async def _post_initialize(app: FastAPI, token: str | None = None) -> httpx2.Response:
    headers = {"Accept": "application/json, text/event-stream"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://localhost", follow_redirects=True
    ) as client:
        return await client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            },
        )


@pytest.mark.parametrize("auth_enabled", ["true", "false"])
async def test_remote_mcp_always_rejects_anonymous(remote_server, monkeypatch, auth_enabled: str) -> None:
    monkeypatch.setenv("AUTH_ENABLED", auth_enabled)

    response = await _post_initialize(_mounted(remote_server))

    assert response.status_code == 401


async def test_stateless_remote_mcp_rejects_authenticated_get(remote_server) -> None:
    app = _mounted(remote_server)
    async with (
        remote_server.session_manager.run(),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://localhost") as client,
        asyncio.timeout(5),
    ):
        response = await client.get(
            "/mcp", headers={"Accept": "text/event-stream", "Authorization": "Bearer arc-valid"}
        )

    assert response.status_code == 405
    assert response.headers["allow"] == "POST"


@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
async def test_remote_mcp_serves_endpoint_without_redirect(remote_server, path: str) -> None:
    """规范端点 ``/mcp`` 与兼容入口 ``/mcp/`` 都直接处理：不跟随 POST 重定向的客户端也能接入。"""
    app = _mounted(remote_server)
    async with (
        remote_server.session_manager.run(),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://localhost") as client,
    ):
        response = await client.post(
            path,
            headers={"Accept": "application/json, text/event-stream", "Authorization": "Bearer arc-valid"},
            json=_INITIALIZE_REQUEST,
        )

    assert response.status_code == 200


@pytest.mark.parametrize(
    "metadata_path", ["/.well-known/oauth-protected-resource/mcp", "/mcp/.well-known/oauth-protected-resource"]
)
async def test_remote_mcp_does_not_advertise_oauth_discovery(remote_server, metadata_path: str) -> None:
    """只认静态 arc- API Key、没有授权服务器：401 是普通 Bearer challenge，也不提供受保护资源元数据。"""
    app = _mounted(remote_server)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://localhost") as client:
        challenge = await client.post(
            "/mcp", headers={"Accept": "application/json, text/event-stream"}, json=_INITIALIZE_REQUEST
        )
        metadata = await client.get(metadata_path)

    assert challenge.status_code == 401
    assert challenge.headers["www-authenticate"].startswith("Bearer ")
    assert "resource_metadata" not in challenge.headers["www-authenticate"]
    assert metadata.status_code == 404


_INITIALIZE_REQUEST = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}


async def test_remote_mcp_accepts_non_loopback_host_header(remote_server) -> None:
    """任意 Host 都能到达端点：边界由每请求强制的 arc- API Key 承担，不由 Host 白名单承担。"""
    app = _mounted(remote_server)
    async with (
        remote_server.session_manager.run(),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="https://arcreel.example.com",
            follow_redirects=True,
        ) as client,
    ):
        response = await client.post(
            "/mcp",
            headers={
                "Accept": "application/json, text/event-stream",
                "Authorization": "Bearer arc-valid",
            },
            json=_INITIALIZE_REQUEST,
        )

    assert response.status_code == 200


@pytest.mark.parametrize(
    ("origin", "allowed"),
    [("https://evil.example.com", False), ("https://arcreel.example.com", True)],
)
async def test_remote_mcp_mount_inherits_app_cors_allowlist(
    remote_server, monkeypatch, origin: str, allowed: bool
) -> None:
    """浏览器型客户端的跨源防护由应用级 CORSMiddleware 单点承担，``/mcp`` 挂载被一并覆盖。

    MCP 的 POST 带 Authorization 与 JSON body，浏览器必先发预检；不在 ``CORS_ORIGINS`` 里的
    Origin 在预检阶段即被拒，实际请求不会发出。
    """
    monkeypatch.setenv("CORS_ORIGINS", "https://arcreel.example.com")
    host = RemoteMCPHost(server_factory=lambda: remote_server)
    app = FastAPI()
    allow_origins, allow_credentials = resolve_cors_policy()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_credentials=allow_credentials,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    mount_remote_mcp(app, host)

    async with (
        host.run(),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="https://arcreel.example.com",
        ) as client,
    ):
        preflight = await client.options(
            "/mcp",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )

    assert (preflight.headers.get("access-control-allow-origin") == origin) is allowed
    assert (preflight.status_code == 200) is allowed


@pytest.mark.parametrize(
    "token_factory", [lambda: create_token("admin"), lambda: create_download_token("admin", "demo")]
)
async def test_remote_mcp_rejects_non_api_key_bearer_tokens(remote_server, token_factory) -> None:
    response = await _post_initialize(_mounted(remote_server), token_factory())

    assert response.status_code == 401


async def test_remote_media_submission_returns_complete_durable_batch_and_dedupes(
    remote_batch_server,
    remote_projects: ProjectManager,
) -> None:
    remote_batch_server, queue = remote_batch_server
    project = remote_projects.load_project("demo")
    project["characters"] = {
        "张三": {"description": "黑衣剑客"},
        "李四": {"description": ""},
    }
    remote_projects.save_project("demo", project)
    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="test-worker", ttl_seconds=60)

    app = _mounted(remote_batch_server)
    async with (
        remote_batch_server.session_manager.run(),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://localhost",
            headers={"Authorization": "Bearer arc-valid"},
            follow_redirects=True,
        ) as client,
        Client(streamable_http_client("http://localhost/mcp", http_client=client)) as session,
    ):
        arguments = {
            "project": "demo",
            "target": "asset_sheets",
            "force": True,
            "unit_ids": ["character/张三", "character/李四"],
        }
        estimate = await session.call_tool("estimate_generation", arguments)
        assert estimate.structured_content["submit_arguments"] == arguments
        first = await session.call_tool("submit_generation", estimate.structured_content["submit_arguments"])
        second = await session.call_tool("submit_generation", arguments)
        first_batch = first.structured_content["generation_batch"]
        second_batch = second.structured_content["generation_batch"]
        cancelled = await session.call_tool(
            "cancel_generation",
            {"project": "demo", "batch_id": second_batch["batch_id"]},
        )
        reread = await session.call_tool(
            "get_generation_status",
            {"project": "demo", "batch_id": first_batch["batch_id"]},
        )

    assert not first.is_error
    assert not second.is_error
    assert first_batch["batch_id"] != second_batch["batch_id"]
    assert first_batch["poll_after_seconds"] > 0
    assert [(member["unit_id"], member["status"]) for member in first_batch["members"]] == [
        ("character/张三", "queued"),
        ("character/李四", "blocked"),
    ]
    assert first_batch["members"][0]["task_id"] == second_batch["members"][0]["task_id"]
    assert second_batch["members"][0]["deduped"] is True
    assert len((await queue.list_tasks(project_name="demo"))["items"]) == 1
    assert not cancelled.is_error
    assert not reread.is_error
    assert reread.structured_content["generation_batch"]["members"][0]["status"] == "cancelled"


async def test_remote_asset_batch_keeps_busy_reason_through_terminal_read(remote_batch_server, remote_projects):
    server, queue = remote_batch_server
    project = remote_projects.load_project("demo")
    project["characters"] = {name: {"description": name} for name in ("Before", "Busy", "After")}
    remote_projects.save_project("demo", project)
    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="test-worker", ttl_seconds=60)
    await queue.enqueue_task(
        project_name="demo",
        task_type="image_edit",
        resource_type="character",
        resource_id="Busy",
        media_type="image",
        provider_id="test",
    )

    app = _mounted(server)
    async with (
        server.session_manager.run(),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://localhost",
            headers={"Authorization": "Bearer arc-valid"},
            follow_redirects=True,
        ) as client,
        Client(streamable_http_client("http://localhost/mcp", http_client=client)) as session,
    ):
        submitted = await session.call_tool(
            "submit_generation",
            {
                "project": "demo",
                "target": "asset_sheets",
                "force": True,
                "unit_ids": ["character/Before", "character/Busy", "character/After"],
            },
        )
        assert not submitted.is_error
        assert submitted.structured_content is not None
        batch = submitted.structured_content["generation_batch"]
        members = {member["unit_id"]: member for member in batch["members"]}
        assert {unit_id for unit_id, member in members.items() if member["task_id"]} == {
            "character/Before",
            "character/After",
        }
        busy = members["character/Busy"]
        assert busy["status"] == "blocked"
        assert busy["problem"]["code"] == "asset_resource_busy"
        assert busy["problem"]["detail"] == "资产有生成任务正在排队或执行，当前无法操作，任务结束后再试。"
        assert busy["problem"]["action"] == "wait_for_task"

        batch_args = {"project": "demo", "batch_id": batch["batch_id"]}
        cancelled = await session.call_tool("cancel_generation", batch_args)
        assert not cancelled.is_error
        reread = await session.call_tool("get_generation_status", batch_args)

    assert not reread.is_error
    assert reread.structured_content is not None
    final_batch = reread.structured_content["generation_batch"]
    assert final_batch["done"]
    final_members = {member["unit_id"]: member for member in final_batch["members"]}
    final_items = {item["unit_id"]: item for item in final_batch["generation_result"]["items"]}
    assert final_members["character/Busy"]["problem"] == busy["problem"]
    assert final_items["character/Busy"]["problem"] == busy["problem"]


async def test_remote_batch_submission_reads_migration_verdict_from_fixture_root(
    remote_batch_server,
    remote_projects: ProjectManager,
) -> None:
    _server, queue = remote_batch_server
    record_migration_failure(
        remote_projects.get_project_path("demo"),
        RuntimeError("blocked in fixture root"),
        schema_version=CURRENT_PROJECT_SCHEMA_VERSION,
    )

    with pytest.raises(ConflictError) as raised:
        await submit_generation_batch(
            project_name="demo",
            operation="generate_assets",
            requested=GenerationBatchRequestSnapshot(
                selection=GenerationSelectionMode.MISSING_ONLY,
                requested=[],
            ),
            blocked=[],
            specs=[],
            source="mcp",
            queue=queue,
        )

    assert raised.value.key == MIGRATION_FAILURE_CODE


async def test_remote_api_keys_share_the_persisted_single_operator_owner(
    remote_batch_server,
    remote_projects: ProjectManager,
) -> None:
    remote_batch_server, queue = remote_batch_server
    project = remote_projects.load_project("demo")
    project["characters"] = {"张三": {"description": "黑衣剑客"}}
    remote_projects.save_project("demo", project)
    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="test-worker", ttl_seconds=60)

    app = _mounted(remote_batch_server)

    async def call_as(token: str, tool: str, args: dict[str, object]):
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url="http://localhost",
                headers={"Authorization": f"Bearer {token}"},
                follow_redirects=True,
            ) as client,
            Client(streamable_http_client("http://localhost/mcp", http_client=client)) as session,
        ):
            return await session.call_tool(tool, args)

    async with remote_batch_server.session_manager.run():
        first = await call_as(
            "arc-user-a",
            "submit_generation",
            {"project": "demo", "target": "asset_sheets", "force": True, "unit_ids": ["character/张三"]},
        )
        first_batch = first.structured_content["generation_batch"]
        foreign_read = await call_as(
            "arc-user-b",
            "get_generation_status",
            {"project": "demo", "batch_id": first_batch["batch_id"]},
        )
        second = await call_as(
            "arc-user-b",
            "submit_generation",
            {"project": "demo", "target": "asset_sheets", "force": True, "unit_ids": ["character/张三"]},
        )
        foreign_cancel = await call_as(
            "arc-user-b",
            "cancel_generation",
            {"project": "demo", "batch_id": first_batch["batch_id"]},
        )

    second_batch = second.structured_content["generation_batch"]
    assert not first.is_error
    assert not second.is_error
    assert not foreign_read.is_error
    assert not foreign_cancel.is_error
    assert first_batch["members"][0]["deduped"] is False
    assert second_batch["members"][0]["deduped"] is True
    assert first_batch["members"][0]["task_id"] == second_batch["members"][0]["task_id"]
    assert len((await queue.list_tasks(project_name="demo"))["items"]) == 1


async def test_remote_mcp_host_initializes_first_request_and_can_restart() -> None:
    async def verify_api_key(token: str):
        return {"sub": "apikey:test", "via": "apikey"} if token == "arc-valid" else None

    host = RemoteMCPHost(lambda: build_remote_mcp_server(token_verifier=ArcApiKeyVerifier(verify_api_key)))
    app = FastAPI()
    mount_remote_mcp(app, host)

    for _ in range(2):
        async with host.run():
            response = await _post_initialize(app, "arc-valid")
            assert response.status_code == 200


async def test_remote_mcp_redacts_unexpected_tool_exception(remote_server, monkeypatch: pytest.MonkeyPatch) -> None:
    """远程工具未捕获异常走 MCPServer 的 UnexpectedToolError 边界，响应与 MCP 异常日志均不泄露凭据。"""
    from lib.infra.logging_config import setup_logging
    from server.agent_toolset import remote as remote_toolset

    async def _crash(*_args, **_kwargs):
        raise RuntimeError("boom token=sk-secret-999 path=/srv/arcreel/private.db")

    monkeypatch.setattr(remote_toolset, "invoke_declaration", _crash)
    setup_logging(file=False)
    root_handler = next(h for h in logging.getLogger().handlers if isinstance(h, logging.StreamHandler) and h.filters)
    log_stream = io.StringIO()
    monkeypatch.setattr(root_handler, "stream", log_stream)
    app = _mounted(remote_server)
    async with (
        remote_server.session_manager.run(),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://localhost",
            headers={"Authorization": "Bearer arc-valid"},
            follow_redirects=True,
        ) as client,
        Client(streamable_http_client("http://localhost/mcp", http_client=client)) as session,
    ):
        result = await session.call_tool("get_project_context", {"project": "demo"})

    assert result.is_error is True
    rendered = "".join(block.text for block in result.content if isinstance(block, TextContent))
    assert "Error executing tool get_project_context" in rendered
    assert "sk-secret-999" not in rendered
    assert "/srv/arcreel/private.db" not in rendered

    formatted_logs = log_stream.getvalue()
    assert "UnexpectedToolError: Error executing tool get_project_context" in formatted_logs
    assert "sk-secret-999" not in formatted_logs
    assert "token=••••" in formatted_logs


async def test_remote_script_hash_error_points_to_integer_revision(remote_server):
    app = _mounted(remote_server)
    async with (
        remote_server.session_manager.run(),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": "Bearer arc-valid"}
        ) as http,
        Client(streamable_http_client("http://127.0.0.1/mcp", http_client=http)) as remote,
    ):
        result = await remote.call_tool(
            "patch_episode_script",
            {
                "project": "demo",
                "script": "episode_1.json",
                "base_revision": "f" * 64,
                "operations": [{"op": "append", "items": [{"characters_in_scene": []}]}],
            },
        )
    assert result.is_error
    assert "get_episode_script" in str(result.content)
    assert "整数 revision" in str(result.content)


def test_batch_risk_includes_deletions_regardless_of_position() -> None:

    timeline = {"timeline": "tl-1", "summary": "调整片段", "base_revision": 1}
    move = {"op": "move", "clip": "c1", "after": None}
    split = {"op": "split", "clip": "c1", "source_at": 1.5}
    delete = {"op": "delete_audio", "clip": "b1"}
    assert tool_risk("edit_timeline", {**timeline, "operations": [move, split]}) is ToolRisk.EDIT
    for operations in ([delete, move], [move, delete]):
        assert tool_risk("edit_timeline", {**timeline, "operations": operations}) is ToolRisk.DESTRUCTIVE
    assert tool_risk("edit_timeline") is ToolRisk.DESTRUCTIVE
    script = {"script": "episode_1.json", "base_revision": 1}
    update = {"op": "update", "id": "E1S01", "fields": {"duration_seconds": 6}}
    assert tool_risk("patch_episode_script", {**script, "operations": [update]}) is ToolRisk.EDIT
    mixed = {**script, "operations": [update, {"op": "remove", "id": "E1S02"}]}
    assert tool_risk("patch_episode_script", mixed) is ToolRisk.DESTRUCTIVE
    assert tool_risk("generate_videos") is None
    assert tool_risk("manage_timeline") is None


async def test_pending_items_are_shared_advice_and_never_gate_saves(remote_projects, remote_server, monkeypatch):
    from tests.integration.server.routers.projects_router_support import build_projects_client

    remote_projects.save_script("demo", {"episode": 1, "title": "开篇", "scenes": []}, "episode_1.json")
    remote_projects.add_character("demo", "阿岚", "修表匠")
    register_project_sources(remote_projects, "demo", own_episodes=("第二集",))
    base = "/api/v1/projects/demo"
    with build_projects_client(monkeypatch, remote_projects) as client:
        before = client.get(f"{base}/pending-items")
        assert before.status_code == 200, before.text
        assert [item["reason"] for item in before.json()["pending_items"][:2]] == ["empty_script", "missing_script"]
        saved = client.post(f"{base}/script-items", json={"base_revision": 1, "script_file": "episode_1.json"})
        assert saved.status_code == 200, saved.text
        data = client.get(f"{base}/pending-items").json()

    items = data["pending_items"]
    assert [item["stage"] for item in items] == ["script", "assets", "shots", "shots", "edit"]
    assert items[0]["target"]["episode_id"] == 2
    assert items[1]["target"]["asset_id"] == "阿岚"
    assert items[2]["target"]["shot_id"] == items[2]["shot_number"] == "E1S01"
    assert items[3]["action"] == "add_video"
    assert items[4]["target"]["episode_id"] == 1
    app = _mounted(remote_server)
    async with (
        remote_server.session_manager.run(),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"Authorization": "Bearer arc-valid"}
        ) as http,
        Client(streamable_http_client("http://127.0.0.1/mcp", http_client=http)) as remote,
        session_mcp_client(project_name="demo", data_root=remote_projects.data_root, role="general") as child,
    ):
        for host, args in ((remote, {"project": "demo"}), (child, {})):
            tool = next(t for t in (await host.list_tools()).tools if t.name == "get_project_context")
            assert tool.annotations.read_only_hint
            result = await host.call_tool(tool.name, {**args, "section": "pending_items"})
            assert not result.is_error
            assert result.structured_content == {"project_context": data}


async def test_material_ticket_bound_to_project_and_bearer(remote_projects, remote_batch_server, monkeypatch):
    import wave

    from server.http import auth
    from server.routers import materials
    from tests.fakes import use_project_manager

    use_project_manager(monkeypatch, remote_projects)
    monkeypatch.setenv("AUTH_ENABLED", "true")

    async def verify(token):
        return {"sub": "apikey:user-a", "via": "apikey"} if token == "arc-user-a" else None

    monkeypatch.setattr(auth, "verify_api_key", verify)
    remote_projects.create_project("other", content_mode="drama")
    remote_projects.create_project_metadata("other", "Other", "", "drama")
    server, _ = remote_batch_server
    app = _mounted(server)
    app.include_router(materials.router, prefix="/api/v1")
    audio = io.BytesIO()
    with wave.open(audio, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        wav.writeframes(b"\0\0" * 8000)
    url = "/api/v1/projects/demo/materials/upload-ticket"
    async with (
        server.session_manager.run(),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://localhost") as client,
    ):
        files = {"file": ("voice.wav", audio.getvalue(), "audio/wav")}
        assert (await client.post(url, files=files)).status_code == 401
        monkeypatch.setenv("AUTH_ENABLED", "false")
        assert (await client.post(url, files=files, headers={"Authorization": "Bearer arc-invalid"})).status_code == 401
        response = await client.post(url, files=files, headers={"Authorization": "Bearer arc-user-a"})
        assert response.status_code == 200, response.text
        ticket = response.json()["upload_ticket"]
        directory = remote_projects.data_root / "runtime" / "material-upload-tickets"
        assert (directory / ticket / "upload.wav").is_file()

        async def call(token, project, **args):
            async with (
                httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=app),
                    headers={"Authorization": f"Bearer {token}"},
                    follow_redirects=True,
                ) as http,
                Client(streamable_http_client("http://localhost/mcp", http_client=http)) as mcp,
            ):
                return await mcp.call_tool("import_material", {"project": project, **args})

        assert (await call("arc-user-a", "other", upload_ticket=ticket)).is_error
        assert (await call("arc-user-b", "demo", upload_ticket=ticket)).is_error
        assert (await call("arc-user-a", "demo", local_path="voice.wav")).is_error
        imported = await call("arc-user-a", "demo", upload_ticket=ticket, purpose="soundtrack")
        assert not imported.is_error, imported
        item = imported.structured_content["material"]
        assert item["source_kind"] == "import"
        assert item["media_type"] == "audio"
        assert item["source_detail"] == {"original_filename": "voice.wav", "purpose": "soundtrack"}
        assert not list(directory.iterdir())
        assert (await call("arc-user-a", "demo", upload_ticket=ticket)).is_error
