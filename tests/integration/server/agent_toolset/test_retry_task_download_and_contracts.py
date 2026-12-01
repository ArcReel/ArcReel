"""高风险边界与新工具骨架契约测试（Issue #4252）。

锁定：
1. ``retry_task_download`` 严禁新建付费生成任务/ApiCall、强制拒绝跨项目 task_id、
   正确对接运行期 downloader（含 offline / stopping / 不合格任务自解释错误）且双宿主同形；
2. ``get_asset_sheet_status`` 全项目范围 vs 指定集范围清晰区分、双宿主同形；
3. 统一资源版本管理与统一提示词预览的多态契约与自解释错误；
4. 已整合/取代的旧工具名不再出现在 ``ARCREEL_MCP_TOOL_IDS`` 中（零兼容别名层）。
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from mcp import types
from sqlalchemy import func, select

from lib.backends.providers import CallStatus
from lib.config.resolver import ConfigResolver
from lib.db.base import DEFAULT_USER_ID, utc_now
from lib.db.models.api_call import ApiCall
from lib.db.models.task import Task
from lib.db.repositories.task_repo import TaskRepository
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_worker import WorkerStoppingError
from lib.generation.task_failure import encode_failure
from lib.project.project_manager import ProjectManager
from server.agent_toolset.declaration import invoke_declaration
from server.agent_toolset.embedded import embedded_server
from server.agent_toolset.generation_batches import RETRY_TASK_DOWNLOAD
from server.agent_toolset.media_generation import GET_ASSET_SHEET_STATUS
from server.agent_toolset.orientation import GET_PROMPT_PREVIEW
from server.agent_toolset.remote import remote_tool
from server.agent_toolset.resource_versions import LIST_RESOURCE_VERSIONS, RESTORE_RESOURCE_VERSION
from server.agent_toolset.toolset import ARCREEL_MCP_TOOL_IDS
from server.services.project.workflow_planner import WorkflowPlanner
from server.services.tasks.worker_runtime import get_active_generation_worker, register_active_generation_worker
from server.tool_runtime import CallerContext, ProjectScope, Services

pytestmark = pytest.mark.usefixtures("bound_db_factory")


async def _seed_task(
    db_factory,
    *,
    task_id: str,
    project_name: str,
    status: str = "failed",
    error_message: str | None = None,
    provider_id: str | None = "kling",
    provider_job_id: str | None = "job-remote-1",
    with_api_call: bool = True,
) -> None:
    now = utc_now()
    async with db_factory() as session:
        session.add(
            Task(
                task_id=task_id,
                task_type="video",
                media_type="video",
                project_name=project_name,
                resource_type="videos",
                resource_id="E1S01",
                status=status,
                error_message=error_message,
                provider_id=provider_id,
                provider_job_id=provider_job_id,
                queued_at=now,
                updated_at=now,
            )
        )
        if with_api_call:
            session.add(
                ApiCall(
                    user_id=DEFAULT_USER_ID,
                    project_name=project_name,
                    call_type="video",
                    provider=provider_id or "kling",
                    model="kling-v2",
                    task_id=task_id,
                    status=CallStatus.FAILED if status == "failed" else CallStatus.PENDING,
                    started_at=now,
                )
            )
        await session.commit()


def _make_services(tmp_path: Path, db_factory, *, worker: Any = None) -> tuple[ProjectManager, Services]:
    pm = ProjectManager(tmp_path / "data")
    pm.create_project("proj-a", content_mode="drama")
    pm.create_project_metadata("proj-a", "Project A", "", "drama")
    pm.create_project("proj-b", content_mode="drama")
    pm.create_project_metadata("proj-b", "Project B", "", "drama")
    services = Services(
        projects=pm,
        workflow_planner=WorkflowPlanner(pm),
        capabilities=ConfigResolver(db_factory),
        queue=GenerationQueue(session_factory=db_factory, project_manager=pm),
        sessions=db_factory,
        generation_worker=lambda: worker,
    )
    return pm, services


class _ReopeningWorker:
    """复用真实 TaskRepository.retry_artifact_download，但不启动真实后台网络轮询。"""

    def __init__(self, db_factory) -> None:
        self._db_factory = db_factory
        self.called_task_ids: list[str] = []

    async def retry_artifact_download(self, task_id: str) -> dict[str, Any]:
        self.called_task_ids.append(task_id)
        async with self._db_factory() as session:
            return await TaskRepository(session).retry_artifact_download(task_id)


async def test_retry_task_download_reopens_in_place_without_creating_paid_task_or_call(
    tmp_path: Path, db_factory
) -> None:
    """接续下载仅原地重开原任务与原 ApiCall，严禁新建 Task 或 ApiCall。"""
    task_id = "task-dl-fail-1"
    await _seed_task(
        db_factory,
        task_id=task_id,
        project_name="proj-a",
        status="failed",
        error_message=encode_failure("artifact_download_failed"),
    )
    worker = _ReopeningWorker(db_factory)
    pm, services = _make_services(tmp_path, db_factory, worker=worker)
    scope = ProjectScope(project_name="proj-a", data_root=pm.data_root)
    caller = CallerContext(user_id=DEFAULT_USER_ID, source="embedded")

    outcome = await invoke_declaration(RETRY_TASK_DOWNLOAD, {"task_id": task_id}, scope, caller, services)

    assert outcome.problem is None, outcome.problem
    assert outcome.value is not None
    assert outcome.value.task_id == task_id
    assert outcome.value.project_name == "proj-a"
    assert outcome.value.status == "running"
    assert worker.called_task_ids == [task_id]

    async with db_factory() as session:
        task_count = await session.scalar(select(func.count()).select_from(Task))
        call_count = await session.scalar(select(func.count()).select_from(ApiCall))
        reopened_call = await session.scalar(select(ApiCall).where(ApiCall.task_id == task_id))
    assert task_count == 1
    assert call_count == 1
    assert reopened_call is not None
    assert reopened_call.status == CallStatus.PENDING


async def test_retry_task_download_rejects_cross_project_task_id(tmp_path: Path, db_factory) -> None:
    """跨项目 task_id 必须在到达 worker 前被拒绝，不触发取件也不修改任务状态。"""
    task_id = "task-in-proj-b"
    await _seed_task(
        db_factory,
        task_id=task_id,
        project_name="proj-b",
        status="failed",
        error_message=encode_failure("artifact_download_failed"),
    )
    worker = _ReopeningWorker(db_factory)
    pm, services = _make_services(tmp_path, db_factory, worker=worker)
    scope = ProjectScope(project_name="proj-a", data_root=pm.data_root)
    caller = CallerContext(user_id=DEFAULT_USER_ID, source="mcp")

    outcome = await invoke_declaration(RETRY_TASK_DOWNLOAD, {"task_id": task_id}, scope, caller, services)

    assert outcome.value is None
    assert outcome.problem is not None
    assert outcome.problem.code == "task_not_found"
    assert outcome.problem.action == "check_task_id"
    assert worker.called_task_ids == []

    async with db_factory() as session:
        row = await session.scalar(select(Task).where(Task.task_id == task_id))
    assert row is not None
    assert row.status == "failed"


@pytest.mark.parametrize(
    ("status", "error_message", "expected_action"),
    [
        ("completed", None, "refresh_workflow_plan"),
        ("running", None, "wait_for_task"),
        ("queued", None, "wait_for_task"),
        ("failed", encode_failure("internal_server_error"), "inspect_task_failure"),
    ],
)
async def test_retry_task_download_rejects_ineligible_tasks_with_self_explanatory_action(
    tmp_path: Path,
    db_factory,
    status: str,
    error_message: str | None,
    expected_action: str,
) -> None:
    task_id = f"task-{status}"
    await _seed_task(
        db_factory,
        task_id=task_id,
        project_name="proj-a",
        status=status,
        error_message=error_message,
    )
    worker = _ReopeningWorker(db_factory)
    pm, services = _make_services(tmp_path, db_factory, worker=worker)
    scope = ProjectScope(project_name="proj-a", data_root=pm.data_root)
    caller = CallerContext(user_id=DEFAULT_USER_ID, source="embedded")

    outcome = await invoke_declaration(RETRY_TASK_DOWNLOAD, {"task_id": task_id}, scope, caller, services)

    assert outcome.value is None
    assert outcome.problem is not None
    assert outcome.problem.code == "task_retry_download_unavailable"
    assert outcome.problem.action == expected_action

    async with db_factory() as session:
        assert await session.scalar(select(func.count()).select_from(Task)) == 1
        assert await session.scalar(select(func.count()).select_from(ApiCall)) == 1


async def test_retry_task_download_handles_worker_offline_and_stopping(tmp_path: Path, db_factory) -> None:
    task_id = "task-worker-state"
    await _seed_task(
        db_factory,
        task_id=task_id,
        project_name="proj-a",
        status="failed",
        error_message=encode_failure("artifact_download_failed"),
    )
    pm, services = _make_services(tmp_path, db_factory, worker=None)
    scope = ProjectScope(project_name="proj-a", data_root=pm.data_root)
    caller = CallerContext(user_id=DEFAULT_USER_ID, source="embedded")

    offline = await invoke_declaration(RETRY_TASK_DOWNLOAD, {"task_id": task_id}, scope, caller, services)
    assert offline.problem is not None
    assert offline.problem.code == "task_retry_download_unavailable"
    assert offline.problem.action == "check_worker_status"

    class _StoppingWorker:
        async def retry_artifact_download(self, _task_id: str) -> dict[str, Any]:
            raise WorkerStoppingError

    stopping_services = replace(services, generation_worker=lambda: _StoppingWorker())
    stopping = await invoke_declaration(RETRY_TASK_DOWNLOAD, {"task_id": task_id}, scope, caller, stopping_services)
    assert stopping.problem is not None
    assert stopping.problem.code == "task_retry_download_server_stopping"
    assert stopping.problem.action == "retry_after_restart"


async def test_new_bypass_replacement_tools_match_across_embedded_and_remote_hosts(tmp_path: Path, db_factory) -> None:
    """retry_task_download 与 get_asset_sheet_status 在内嵌与远程 MCP 两侧返回相同结构化载荷。"""
    await _seed_task(
        db_factory,
        task_id="task-dual-cross",
        project_name="proj-b",
        status="failed",
        error_message=encode_failure("artifact_download_failed"),
    )
    worker = _ReopeningWorker(db_factory)
    pm, services = _make_services(tmp_path, db_factory, worker=worker)
    scope = ProjectScope(project_name="proj-a", data_root=pm.data_root)

    emb_config = embedded_server(
        (RETRY_TASK_DOWNLOAD, GET_ASSET_SHEET_STATUS),
        name="arcreel",
        version="1.0.0",
        scope=scope,
        caller=CallerContext(user_id=DEFAULT_USER_ID, source="embedded"),
        services=services,
    )
    emb_server = emb_config["instance"]
    call_handler = emb_server.request_handlers[types.CallToolRequest]

    async def call_embedded(name: str, args: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        result = await call_handler(
            types.CallToolRequest(
                method="tools/call",
                params=types.CallToolRequestParams(name=name, arguments=args),
            )
        )
        root = result.root
        assert isinstance(root, types.CallToolResult)
        if root.structuredContent is not None:
            return bool(root.isError), dict(root.structuredContent)
        payload_block = root.content[-1]
        assert isinstance(payload_block, types.TextContent)
        return bool(root.isError), json.loads(payload_block.text)

    remote_retry = remote_tool(
        RETRY_TASK_DOWNLOAD,
        projects=pm,
        services=services,
        caller=lambda: CallerContext(user_id=DEFAULT_USER_ID, source="mcp"),
    )
    remote_assets = remote_tool(
        GET_ASSET_SHEET_STATUS,
        projects=pm,
        services=services,
        caller=lambda: CallerContext(user_id=DEFAULT_USER_ID, source="mcp"),
    )

    emb_retry_err, emb_retry_payload = await call_embedded("retry_task_download", {"task_id": "task-dual-cross"})
    rem_retry_res = await remote_retry.run({"project": "proj-a", "task_id": "task-dual-cross"})
    assert emb_retry_err is True
    assert bool(rem_retry_res.isError) is True
    assert emb_retry_payload["problem"]["code"] == "task_not_found"
    assert rem_retry_res.structuredContent is not None
    assert rem_retry_res.structuredContent["problem"] == emb_retry_payload["problem"]

    emb_asset_err, emb_asset_payload = await call_embedded("get_asset_sheet_status", {})
    rem_asset_res = await remote_assets.run({"project": "proj-a"})
    assert emb_asset_err is False
    assert bool(rem_asset_res.isError) is False
    assert rem_asset_res.structuredContent == emb_asset_payload
    assert emb_asset_payload["asset_sheet_status"]["scope"] == "project"


def test_worker_runtime_registration_wires_into_services_defaults(tmp_path: Path) -> None:
    class _DummyWorker:
        async def retry_artifact_download(self, task_id: str) -> dict[str, Any]:
            return {"task_id": task_id}

    sentinel = _DummyWorker()
    previous = get_active_generation_worker()
    try:
        register_active_generation_worker(sentinel)
        pm = ProjectManager(tmp_path / "data")
        assert Services.defaults(pm).generation_worker() is sentinel
    finally:
        register_active_generation_worker(previous)


async def test_unified_prompt_preview_rejects_missing_script_for_script_item(tmp_path: Path, db_factory) -> None:
    pm, services = _make_services(tmp_path, db_factory)
    scope = ProjectScope(project_name="proj-a", data_root=pm.data_root)
    caller = CallerContext(user_id=DEFAULT_USER_ID, source="mcp")

    outcome = await invoke_declaration(
        GET_PROMPT_PREVIEW,
        {"target_type": "script_item", "target_id": "E1S01"},
        scope,
        caller,
        services,
    )

    assert outcome.problem is not None
    assert outcome.problem.code == "invalid_request"
    assert "script" in outcome.problem.detail


def test_no_retired_tool_aliases_remain_in_toolset() -> None:
    retired = {
        "select_video_version",
        "list_pending_assets",
        "list_source_files",
        "get_source_text",
        "get_image_capabilities",
        "get_video_capabilities",
        "get_provider_asset_links",
        "list_provider_library_assets",
        "create_timeline",
        "list_timelines",
        "read_timeline",
        "rename_timeline",
        "list_revisions",
        "restore_revision",
        "list_bgm",
    }
    registered = set(ARCREEL_MCP_TOOL_IDS)
    assert retired.isdisjoint(registered)
    assert {
        "get_model_capabilities",
        "get_prompt_preview",
        "get_asset_sheet_status",
        "retry_task_download",
        "list_resource_versions",
        "restore_resource_version",
        "query_provider_assets",
        "get_timeline",
        "manage_timeline",
    } <= registered
    assert LIST_RESOURCE_VERSIONS.name in registered
    assert RESTORE_RESOURCE_VERSION.name in registered
