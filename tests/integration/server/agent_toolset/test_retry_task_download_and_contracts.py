"""高风险边界与新工具骨架契约测试（Issue #4252）。

锁定：
1. ``retry_task_download`` 严禁新建付费生成任务/ApiCall、强制拒绝跨项目 task_id、
   正确对接运行期 downloader（含 offline / stopping / 不合格任务自解释错误）且双宿主同形；
2. ``get_asset_sheet_status`` 全项目范围 vs 指定集范围清晰区分、双宿主同形；
3. 统一资源版本管理与统一提示词预览的多态契约与自解释错误；
4. 已整合/取代的旧工具名不再出现在 ``ARCREEL_MCP_TOOL_IDS`` 中（零兼容别名层）。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from mcp import types
from sqlalchemy import func, select

from lib.artifacts.artifact_manifest import ArtifactBasis, compose_video_artifact_basis
from lib.artifacts.video_artifact_facts import VideoArtifactCurrencyFacts
from lib.backends.providers import CallStatus
from lib.config.resolver import ConfigResolver
from lib.db.base import DEFAULT_USER_ID, utc_now
from lib.db.models.api_call import ApiCall
from lib.db.models.task import Task
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_worker import GenerationWorker
from lib.generation.task_failure import encode_failure
from lib.project.project_manager import ProjectManager
from lib.script.reference_video.execution_checkpoint import (
    StagedProviderMedia,
    StoryboardSubmissionCheckpoint,
)
from server.agent_toolset.declaration import invoke_declaration
from server.agent_toolset.generation_batches import RETRY_TASK_DOWNLOAD
from server.agent_toolset.media_generation import GET_ASSET_SHEET_STATUS
from server.agent_toolset.orientation import GET_PROMPT_PREVIEW
from server.agent_toolset.remote import remote_tool
from server.agent_toolset.resource_versions import LIST_RESOURCE_VERSIONS, RESTORE_RESOURCE_VERSION
from server.agent_toolset.toolset import ARCREEL_MCP_TOOL_IDS
from server.services.project.workflow_planner import WorkflowPlanner
from server.services.tasks.worker_runtime import get_active_generation_worker, register_active_generation_worker
from server.session_mcp import _CURRENT_SESSION_GRANT, SessionMCPTokenGrant, build_session_mcp_server
from server.tool_runtime import CallerContext, ProjectScope, Services

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _video_checkpoint_json(task_id: str, *, project_name: str, provider_id: str) -> str:
    visual = ArtifactBasis.build(
        "artifact-visual/video-storyboard",
        kind_version=1,
        inputs={
            "resource_id": "E1S01",
            "visual_prompt": {"action": "Run.", "camera_motion": "Static"},
            "canvas": {"aspect_ratio": "9:16"},
            "frames": [{"role": "storyboard", "sha256": "a" * 64}],
        },
    )
    speech = ArtifactBasis.build("artifact-speech/video", kind_version=1, inputs={"mode": "silent"})
    duration = ArtifactBasis.build(
        "artifact-speech/video-duration",
        kind_version=1,
        inputs={"request_duration_seconds": 8},
    )
    return StoryboardSubmissionCheckpoint.create(
        task_id=task_id,
        project_name=project_name,
        script_file="scripts/episode_1.json",
        unit_id="E1S01",
        generation_type="i2v",
        provider_id=provider_id,
        provider_model_id="kling-v2",
        backend_model_id="kling-v2",
        endpoint_guard=None,
        prompt="frozen",
        duration_seconds=8,
        aspect_ratio="9:16",
        resolution="1080p",
        generate_audio=True,
        service_tier="default",
        seed=None,
        visual_basis_digest="a" * 64,
        artifact_currency=VideoArtifactCurrencyFacts(
            episode=1,
            request_duration_seconds=8,
            visual_basis=visual,
            speech_basis=speech,
            duration_basis=duration,
            video_basis=compose_video_artifact_basis(visual=visual, speech=speech, duration=duration),
            voice_style_speakers=(),
            duration_tiers=(8,),
            reference_image_limit=None,
            parent_version=0,
        ),
        media=(
            StagedProviderMedia(
                index=0,
                role="start_image",
                logical_type="storyboard",
                logical_name="E1S01",
                kind="storyboard",
                source_locator="storyboards/E1S01.png",
                staged_locator=f".arcreel/tasks/{task_id}/provider_media/000-start_image.png",
                sha256="b" * 64,
                size_bytes=5,
            ),
        ),
        reference_audio_targets=None,
    ).to_json()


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
    with_checkpoint: bool = True,
) -> None:
    now = utc_now()
    checkpoint_json = (
        _video_checkpoint_json(task_id, project_name=project_name, provider_id=provider_id)
        if with_checkpoint and provider_id
        else None
    )
    async with db_factory() as session:
        session.add(
            Task(
                task_id=task_id,
                task_type="video",
                media_type="video",
                project_name=project_name,
                resource_type="videos",
                resource_id="E1S01",
                script_file="scripts/episode_1.json",
                status=status,
                error_message=error_message,
                provider_id=provider_id,
                provider_job_id=provider_job_id,
                execution_checkpoint_json=checkpoint_json,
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
    queue = GenerationQueue(session_factory=db_factory, project_manager=pm)
    services = Services(
        projects=pm,
        workflow_planner=WorkflowPlanner(pm),
        capabilities=ConfigResolver(db_factory),
        queue=queue,
        sessions=db_factory,
        generation_worker=lambda: worker,
    )
    return pm, services


def _make_real_worker(
    queue: GenerationQueue,
    *,
    paid_create_calls: list[dict[str, Any]],
    resumed_calls: list[tuple[str, str]],
    resume_entered: asyncio.Event | None = None,
    resume_release: asyncio.Event | None = None,
) -> GenerationWorker:
    """构造真实 GenerationWorker，仅在出站执行边界替换 executor 与 resume_executor。"""

    async def forbid_execute(task: dict[str, Any], *, claimed_provider_id: str) -> dict[str, Any]:
        del claimed_provider_id
        paid_create_calls.append(task)
        raise AssertionError(f"retry_task_download 严禁触发付费创建 executor: {task.get('task_id')}")

    async def capture_resume(task: dict[str, Any], *, job_id: str) -> dict[str, Any]:
        resumed_calls.append((str(task["task_id"]), job_id))
        if resume_entered is not None:
            resume_entered.set()
        if resume_release is not None:
            await resume_release.wait()
        return {"job_id": job_id}

    return GenerationWorker(queue=queue, executor=forbid_execute, resume_executor=capture_resume)


async def test_retry_task_download_reopens_in_place_without_creating_paid_task_or_call(
    tmp_path: Path, db_factory
) -> None:
    """接续下载经真实 GenerationWorker 仅进入下载续传链路，严禁新建 Task/ApiCall 或发起付费创建。"""
    task_id = "task-dl-fail-1"
    await _seed_task(
        db_factory,
        task_id=task_id,
        project_name="proj-a",
        status="failed",
        error_message=encode_failure("artifact_download_failed"),
    )
    paid_create_calls: list[dict[str, Any]] = []
    resumed_calls: list[tuple[str, str]] = []
    resume_entered = asyncio.Event()
    resume_release = asyncio.Event()
    pm, services = _make_services(tmp_path, db_factory)
    worker = _make_real_worker(
        services.queue,
        paid_create_calls=paid_create_calls,
        resumed_calls=resumed_calls,
        resume_entered=resume_entered,
        resume_release=resume_release,
    )
    services = replace(services, generation_worker=lambda: worker)
    scope = ProjectScope(project_name="proj-a", data_root=pm.data_root)
    caller = CallerContext(user_id=DEFAULT_USER_ID, source="session_mcp")

    try:
        outcome = await invoke_declaration(RETRY_TASK_DOWNLOAD, {"task_id": task_id}, scope, caller, services)

        assert outcome.problem is None, outcome.problem
        assert outcome.value is not None
        assert outcome.value.task_id == task_id
        assert outcome.value.project_name == "proj-a"
        assert outcome.value.status == "running"

        await asyncio.wait_for(resume_entered.wait(), timeout=3)
        assert paid_create_calls == []
        assert resumed_calls == [(task_id, "job-remote-1")]

        async with db_factory() as session:
            task_count = await session.scalar(select(func.count()).select_from(Task))
            call_count = await session.scalar(select(func.count()).select_from(ApiCall))
            reopened_call = await session.scalar(select(ApiCall).where(ApiCall.task_id == task_id))
        assert task_count == 1
        assert call_count == 1
        assert reopened_call is not None
        assert reopened_call.status == CallStatus.PENDING
    finally:
        resume_release.set()
        await asyncio.wait_for(worker.stop(), timeout=5)

    async with db_factory() as session:
        settled = await session.scalar(select(Task).where(Task.task_id == task_id))
    assert settled is not None
    assert settled.status == "succeeded"
    assert paid_create_calls == []

    offline_retry = await invoke_declaration(
        RETRY_TASK_DOWNLOAD,
        {"task_id": task_id},
        scope,
        caller,
        replace(services, generation_worker=lambda: None),
    )
    assert offline_retry.problem is not None
    assert offline_retry.problem.code == "task_retry_download_unavailable"
    assert offline_retry.problem.action == "refresh_workflow_plan"
    assert offline_retry.problem.params == {"task_id": task_id, "status": "succeeded"}

    stopping_retry = await invoke_declaration(RETRY_TASK_DOWNLOAD, {"task_id": task_id}, scope, caller, services)
    assert stopping_retry.problem is not None
    assert stopping_retry.problem.code == "task_retry_download_unavailable"
    assert stopping_retry.problem.action == "refresh_workflow_plan"
    assert stopping_retry.problem.params == {"task_id": task_id, "status": "succeeded"}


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
    paid_create_calls: list[dict[str, Any]] = []
    resumed_calls: list[tuple[str, str]] = []
    pm, services = _make_services(tmp_path, db_factory)
    worker = _make_real_worker(services.queue, paid_create_calls=paid_create_calls, resumed_calls=resumed_calls)
    services = replace(services, generation_worker=lambda: worker)
    scope = ProjectScope(project_name="proj-a", data_root=pm.data_root)
    caller = CallerContext(user_id=DEFAULT_USER_ID, source="mcp")

    try:
        outcome = await invoke_declaration(RETRY_TASK_DOWNLOAD, {"task_id": task_id}, scope, caller, services)

        assert outcome.value is None
        assert outcome.problem is not None
        assert outcome.problem.code == "task_not_found"
        assert outcome.problem.action == "check_task_id"
        assert paid_create_calls == []
        assert resumed_calls == []
    finally:
        await asyncio.wait_for(worker.stop(), timeout=5)

    async with db_factory() as session:
        row = await session.scalar(select(Task).where(Task.task_id == task_id))
    assert row is not None
    assert row.status == "failed"


@pytest.mark.parametrize(
    ("status", "error_message", "expected_action"),
    [
        ("succeeded", None, "refresh_workflow_plan"),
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
    paid_create_calls: list[dict[str, Any]] = []
    resumed_calls: list[tuple[str, str]] = []
    pm, services = _make_services(tmp_path, db_factory)
    worker = _make_real_worker(services.queue, paid_create_calls=paid_create_calls, resumed_calls=resumed_calls)
    stopping_worker = _make_real_worker(
        services.queue, paid_create_calls=paid_create_calls, resumed_calls=resumed_calls
    )
    stopping_worker.stop_admission()
    scope = ProjectScope(project_name="proj-a", data_root=pm.data_root)
    caller = CallerContext(user_id=DEFAULT_USER_ID, source="session_mcp")

    try:
        for candidate_worker in (worker, None, stopping_worker):
            outcome = await invoke_declaration(
                RETRY_TASK_DOWNLOAD,
                {"task_id": task_id},
                scope,
                caller,
                replace(services, generation_worker=lambda w=candidate_worker: w),
            )
            assert outcome.value is None
            assert outcome.problem is not None
            assert outcome.problem.code == "task_retry_download_unavailable"
            assert outcome.problem.action == expected_action
            assert outcome.problem.params is not None
            assert outcome.problem.params["status"] == status
        assert paid_create_calls == []
        assert resumed_calls == []
    finally:
        await asyncio.wait_for(worker.stop(), timeout=5)
        await asyncio.wait_for(stopping_worker.stop(), timeout=5)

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
    caller = CallerContext(user_id=DEFAULT_USER_ID, source="session_mcp")

    offline = await invoke_declaration(RETRY_TASK_DOWNLOAD, {"task_id": task_id}, scope, caller, services)
    assert offline.problem is not None
    assert offline.problem.code == "task_retry_download_unavailable"
    assert offline.problem.action == "check_worker_status"

    paid_create_calls: list[dict[str, Any]] = []
    resumed_calls: list[tuple[str, str]] = []
    stopping_worker = _make_real_worker(
        services.queue, paid_create_calls=paid_create_calls, resumed_calls=resumed_calls
    )
    stopping_worker.stop_admission()
    try:
        stopping_services = replace(services, generation_worker=lambda: stopping_worker)
        stopping = await invoke_declaration(RETRY_TASK_DOWNLOAD, {"task_id": task_id}, scope, caller, stopping_services)
        assert stopping.problem is not None
        assert stopping.problem.code == "task_retry_download_server_stopping"
        assert stopping.problem.action == "retry_after_restart"
        assert paid_create_calls == []
        assert resumed_calls == []
    finally:
        await asyncio.wait_for(stopping_worker.stop(), timeout=5)


async def test_new_bypass_replacement_tools_match_across_embedded_and_remote_hosts(tmp_path: Path, db_factory) -> None:
    """retry_task_download 与 get_asset_sheet_status 在内嵌与远程 MCP 两侧返回相同结构化载荷。"""
    await _seed_task(
        db_factory,
        task_id="task-dual-cross",
        project_name="proj-b",
        status="failed",
        error_message=encode_failure("artifact_download_failed"),
    )
    paid_create_calls: list[dict[str, Any]] = []
    resumed_calls: list[tuple[str, str]] = []
    pm, services = _make_services(tmp_path, db_factory)
    worker = _make_real_worker(services.queue, paid_create_calls=paid_create_calls, resumed_calls=resumed_calls)
    services = replace(services, generation_worker=lambda: worker)
    scope = ProjectScope(project_name="proj-a", data_root=pm.data_root)

    try:
        emb_server = build_session_mcp_server(
            declarations=(RETRY_TASK_DOWNLOAD, GET_ASSET_SHEET_STATUS),
            services_factory=lambda _g: services,
        )
        grant = SessionMCPTokenGrant(
            token_hash="test",
            session_id="sess-test",
            project_name=scope.project_name,
            data_root=scope.data_root,
            user_id=DEFAULT_USER_ID,
            role="main",
        )
        call_handler = emb_server.request_handlers[types.CallToolRequest]

        async def call_embedded(name: str, args: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
            token = _CURRENT_SESSION_GRANT.set(grant)
            try:
                result = await call_handler(
                    types.CallToolRequest(
                        method="tools/call",
                        params=types.CallToolRequestParams(name=name, arguments=args),
                    )
                )
            finally:
                _CURRENT_SESSION_GRANT.reset(token)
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
    finally:
        await asyncio.wait_for(worker.stop(), timeout=5)


def test_worker_runtime_registration_wires_into_services_defaults(tmp_path: Path, db_factory) -> None:
    pm = ProjectManager(tmp_path / "data")
    queue = GenerationQueue(session_factory=db_factory, project_manager=pm)
    sentinel = _make_real_worker(queue, paid_create_calls=[], resumed_calls=[])
    previous = get_active_generation_worker()
    try:
        register_active_generation_worker(sentinel)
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
