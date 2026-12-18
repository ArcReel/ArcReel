"""单动作、批量与导出补片共用的 HTTP 入口。"""

from typing import Any

from fastapi import APIRouter, Body, Depends

from lib.config.resolver import ConfigResolver
from lib.db import async_session_factory
from lib.generation.generation_queue import GenerationBatchNotFound, get_generation_queue
from lib.generation.generation_result import GenerationProblemCode
from lib.infra.api_errors import ApiError
from lib.project.project_manager import get_project_manager
from server.http.auth import CurrentUser, reject_embedded_agent
from server.services.media.batch_submission import generation_structured
from server.services.media.generation import (
    GenerationRequest,
    estimate_generation,
    submit_generation,
)
from server.services.runtime import CallerContext, ProjectScope, Services, ToolRequest

router = APIRouter(prefix="/projects/{project_name}/generation", dependencies=[Depends(reject_embedded_agent)])


async def _run(project_name: str, user_id: str, request: GenerationRequest, *, preview: bool) -> dict[str, Any]:
    projects = get_project_manager()
    services = Services(projects, ConfigResolver(async_session_factory), get_generation_queue(), async_session_factory)
    handler = estimate_generation if preview else submit_generation
    result = await handler(
        ToolRequest(request),
        ProjectScope(project_name, projects.data_root),
        CallerContext(user_id, "webui"),
        services,
    )
    if problem := result.problem:
        status = (
            404
            if problem.code.endswith("_not_found")
            else 409
            if problem.code
            in {"generation_active_task_conflict", "video_route_is_reference_video", "edit_timeline_revision_conflict"}
            else 400
        )
        raise ApiError(problem.code, status_code=status, **(problem.params or {}))
    assert result.value is not None
    return generation_structured(result.value)


@router.post("/estimate")
async def estimate(project_name: str, request: GenerationRequest, user: CurrentUser):
    return await _run(project_name, user.id, request, preview=True)


@router.post("/submit")
async def submit(project_name: str, request: GenerationRequest, user: CurrentUser):
    if request.scope == "export" and (not request.unit_ids or request.revision is None):
        raise ApiError("request_invalid", status_code=422)
    return await _run(project_name, user.id, request, preview=False)


@router.post("/batches")
async def batches_for_tasks(
    project_name: str, user: CurrentUser, task_ids: list[str] = Body(embed=True, max_length=200)
):
    """任务终态只作唤醒。按成员关系取回每次提交的进度，不暴露准入快照和供应商结果。"""
    queue = get_generation_queue()
    summaries = []
    for batch_id in await queue.list_batch_ids_for_tasks(task_ids):
        try:
            batch = await queue.get_generation_batch(project_name=project_name, user_id=user.id, batch_id=batch_id)
        except GenerationBatchNotFound:
            continue
        deleted = {
            item.unit_id
            for item in (batch.generation_result.items if batch.generation_result else [])
            if item.problem and item.problem.code == GenerationProblemCode.TARGET_DELETED
        }
        summaries.append(
            {
                "batch_id": batch_id,
                "submission_state": batch.submission_state,
                "done": batch.done,
                "counts": batch.counts,
                "members": [
                    {
                        "unit_id": member.unit_id,
                        "status": member.status,
                        "target_deleted": member.unit_id in deleted,
                        "task": member.task,
                        "failed_units": [row["unit_id"] for row in member.failed_units or [] if row.get("unit_id")],
                        "written_count": len(member.written_ids or []),
                    }
                    for member in batch.members
                    if member.task
                ],
            }
        )
    return summaries
