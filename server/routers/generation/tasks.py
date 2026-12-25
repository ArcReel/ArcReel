"""
任务队列与 SSE 路由。
"""

import asyncio
from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

from lib.db.repositories.task_repo import TaskNotCancellableError
from lib.generation.generation_queue import get_generation_queue
from lib.generation.generation_worker import WorkerStoppingError
from lib.infra.api_errors import ApiError, BadRequestError, ConflictError, NotFoundError, ServiceUnavailableError
from lib.project.project_manager import get_project_manager
from server.http.auth import EMBEDDED_AGENT_SUB, CurrentUser, CurrentUserInfo
from server.http.conditional_json import json_etag_response
from server.http.i18n import DisplayNamesCatalog, Translator
from server.services.project.episode_item_refs import with_episode_item_refs
from server.services.tasks.task_localization import localize_task

router = APIRouter()

TASK_LOOKUP_LIMIT = 200


class TaskLookupRequest(BaseModel):
    task_ids: list[str]
    project_name: str | None = None


async def _with_resource_refs(tasks: list[dict[str, Any]], translate: Callable[..., str]) -> list[dict[str, Any]]:
    """附上 ``resource_ref``：条目所属集的标题与播出位置，界面据此显示「标题 · S01」。"""

    def _enrich() -> list[dict[str, Any]]:
        return with_episode_item_refs(
            tasks,
            id_field="resource_id",
            ref_field="resource_ref",
            projects=get_project_manager(),
            translate=translate,
        )

    return await asyncio.to_thread(_enrich)


@router.get("/tasks/stats")
async def get_task_stats(request: Request, user: CurrentUser, project_name: str | None = None):
    queue = get_generation_queue()
    stats = await queue.get_task_stats(
        project_name=project_name,
        user_id=user.id,
        scope_kind="project" if user.sub == EMBEDDED_AGENT_SUB else None,
    )
    return json_etag_response(request, {"stats": stats})


@router.get("/tasks")
async def list_tasks(
    request: Request,
    user: CurrentUser,
    _t: Translator,
    names: DisplayNamesCatalog,
    scope: Literal["project", "global"] | None = None,
    project_name: str | None = None,
    status: str | None = None,
    task_type: str | None = None,
    resource_id: str | None = None,
    source: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=500),
):
    if user.sub == EMBEDDED_AGENT_SUB:
        if scope == "global":
            raise ApiError("creator_only_operation", status_code=403)
        scope = "project"
    queue = get_generation_queue()
    result = await queue.list_tasks(
        scope_kind=scope,
        user_id=user.id,
        project_name=project_name,
        status=status,
        task_type=task_type,
        resource_id=resource_id,
        source=source,
        page=page,
        page_size=page_size,
    )
    result["items"] = await _with_resource_refs(
        [localize_task(task, _t, names) for task in result.get("items", [])], _t
    )
    return json_etag_response(request, result)


@router.get("/projects/{project_name}/tasks")
async def list_project_tasks(
    project_name: str,
    request: Request,
    _t: Translator,
    names: DisplayNamesCatalog,
    status: str | None = None,
    task_type: str | None = None,
    resource_id: str | None = None,
    source: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=500),
):
    queue = get_generation_queue()
    result = await queue.list_tasks(
        project_name=project_name,
        status=status,
        task_type=task_type,
        resource_id=resource_id,
        source=source,
        page=page,
        page_size=page_size,
    )
    result["items"] = await _with_resource_refs(
        [localize_task(task, _t, names) for task in result.get("items", [])], _t
    )
    return json_etag_response(request, result)


@router.get("/tasks/active")
async def get_active_tasks(
    request: Request, user: CurrentUser, _t: Translator, names: DisplayNamesCatalog, project_name: str | None = None
):
    worker = getattr(request.app.state, "generation_worker", None)
    queue = worker.queue if worker is not None else get_generation_queue()
    items, truncated = await queue.get_active_snapshot(project_name=project_name, user_id=user.id)
    if user.sub == EMBEDDED_AGENT_SUB:
        items = [row for row in items if row.get("scope_kind") != "global"]
    return json_etag_response(
        request,
        {
            "items": await _with_resource_refs([localize_task(item, _t, names) for item in items], _t),
            "truncated": truncated,
        },
    )


@router.get("/projects/{project_name}/tasks/active")
async def get_project_active_tasks(
    project_name: str, user: CurrentUser, request: Request, _t: Translator, names: DisplayNamesCatalog
):
    return await get_active_tasks(request, user, _t, names, project_name)


@router.post("/tasks/lookup")
async def lookup_tasks(body: TaskLookupRequest, user: CurrentUser, _t: Translator, names: DisplayNamesCatalog):
    task_ids = list(dict.fromkeys(body.task_ids))
    if len(task_ids) > TASK_LOOKUP_LIMIT:
        raise BadRequestError("task_lookup_too_many_ids", limit=TASK_LOOKUP_LIMIT)
    tasks_by_id = await get_generation_queue().get_tasks_by_id(task_ids, project_name=body.project_name)
    tasks_by_id = {
        k: t
        for k, t in tasks_by_id.items()
        if t.get("scope_kind") != "global" or (user.sub != EMBEDDED_AGENT_SUB and t.get("user_id") == user.id)
    }
    items = [localize_task(tasks_by_id[task_id], _t, names) for task_id in task_ids if task_id in tasks_by_id]
    return {
        "items": await _with_resource_refs(items, _t),
        "missing_ids": [task_id for task_id in task_ids if task_id not in tasks_by_id],
    }


async def _check_global_owner(task_id: str, user: CurrentUserInfo) -> None:
    task = await get_generation_queue().get_task(task_id)
    if task and task.get("scope_kind") == "global":
        if user.sub == EMBEDDED_AGENT_SUB:
            raise ApiError("creator_only_operation", status_code=403)
        if task["user_id"] != user.id:
            raise NotFoundError("task_not_found", id=task_id)


@router.get("/tasks/{task_id}/cancel-preview")
async def cancel_preview(task_id: str, user: CurrentUser, _t: Translator, names: DisplayNamesCatalog):
    queue = get_generation_queue()
    await _check_global_owner(task_id, user)
    try:
        preview = await queue.get_cancel_preview(task_id)
    except TaskNotCancellableError as e:
        raise ConflictError("task_running_not_cancellable", id=task_id) from e
    except ValueError as e:
        raise BadRequestError("task_not_found", id=task_id) from e
    [task, *cascaded] = await _with_resource_refs(
        [localize_task(task, _t, names) for task in [preview["task"], *preview["cascaded"]]], _t
    )
    return {**preview, "task": task, "cascaded": cascaded}


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str, user: CurrentUser, _t: Translator, names: DisplayNamesCatalog):
    queue = get_generation_queue()
    await _check_global_owner(task_id, user)
    try:
        result = await queue.cancel_task(task_id)
    except TaskNotCancellableError as e:
        raise ConflictError("task_running_not_cancellable", id=task_id) from e
    except ValueError as e:
        raise BadRequestError("task_not_found", id=task_id) from e
    for key in ("cancelled", "skipped_terminal"):
        result[key] = await _with_resource_refs([localize_task(task, _t, names) for task in result.get(key, [])], _t)
    return result


@router.post("/tasks/{task_id}/retry-download")
async def retry_artifact_download(
    task_id: str, user: CurrentUser, request: Request, _t: Translator, names: DisplayNamesCatalog
):
    worker = getattr(request.app.state, "generation_worker", None)
    await _check_global_owner(task_id, user)
    if worker is None:
        raise BadRequestError("task_retry_download_unavailable", id=task_id)
    try:
        task = await worker.retry_artifact_download(task_id)
    except WorkerStoppingError as exc:
        raise ServiceUnavailableError("task_retry_download_server_stopping") from exc
    except ValueError as exc:
        raise BadRequestError("task_retry_download_unavailable", id=task_id) from exc
    [task] = await _with_resource_refs([localize_task(task, _t, names)], _t)
    return {"task": task}


@router.get("/projects/{project_name}/tasks/cancel-all-preview")
async def cancel_all_preview(project_name: str):
    queue = get_generation_queue()
    queued_count = await queue.get_cancel_all_preview(project_name)
    return {"queued_count": queued_count}


@router.post("/projects/{project_name}/tasks/cancel-all")
async def cancel_all_queued(project_name: str):
    queue = get_generation_queue()
    return await queue.cancel_all_queued(project_name)


@router.get("/tasks/{task_id}")
async def get_task(
    task_id: str,
    user: CurrentUser,
    _t: Translator,
    names: DisplayNamesCatalog,
):
    queue = get_generation_queue()
    task = await queue.get_task(task_id)
    if not task:
        raise NotFoundError("task_not_found", id=task_id)
    if task.get("scope_kind") == "global":
        if user.sub == EMBEDDED_AGENT_SUB:
            raise ApiError("creator_only_operation", status_code=403)
        if task["user_id"] != user.id:
            raise NotFoundError("task_not_found", id=task_id)
    [localized] = await _with_resource_refs([localize_task(task, _t, names)], _t)
    return {"task": localized}
