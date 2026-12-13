"""持久化文本任务提交与异常问题映射。"""

from collections.abc import Sequence
from typing import Any

from lib.generation.generation_batch import GenerationBatchRequestedItem, GenerationBatchRequestSnapshot
from lib.generation.generation_queue import (
    ActiveTaskRequestConflict,
    cleanup_fresh_generation_batch,
    text_task_request_facts,
)
from lib.generation.generation_queue_client import WorkerOfflineError, enqueue_task_only
from lib.generation.generation_result import (
    GenerationAction,
    GenerationProblem,
    GenerationSelectionMode,
    enqueue_problem,
)
from server.services.runtime import (
    CallerContext,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolProblem,
)

TEXT_EPISODE_PLAN = "text_episode_plan"


def queued_generation_problem(problem: ToolProblem) -> GenerationProblem:
    try:
        action = GenerationAction(problem.action) if problem.action is not None else GenerationAction.RETRY
    except ValueError:
        action = GenerationAction.RETRY
    if problem.code == "generation_refused" and problem.action is None:
        action = GenerationAction.FIX_INPUT
    return GenerationProblem(code=problem.code, detail=problem.detail, action=action, params=problem.params or {})


async def submit_text_task(
    *,
    task_type: str,
    operation: str,
    unit_id: str,
    payload: dict[str, Any],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
    conflict_resource_ids: Sequence[str] = (),
) -> ToolOutcome[Any]:
    """提交一个文本任务。``conflict_resource_ids`` 是与 ``unit_id`` 互斥的其他占用槽：其中有在途任务时一律冲突；
    ``unit_id`` 上的在途任务只在请求事实不同时冲突，相同时并入它。"""
    active = await services.queue.get_active_tasks_for_resources(
        project_name=scope.project_name,
        task_type=task_type,
        resource_ids=list(dict.fromkeys([unit_id, *conflict_resource_ids])),
        user_id=caller.user_id,
    )
    conflicting = next(
        (
            task
            for task in active
            if task.get("resource_id") != unit_id
            or text_task_request_facts(task.get("payload")) != text_task_request_facts(payload)
        ),
        None,
    )
    if conflicting is not None:
        return ToolOutcome(
            problem=ToolProblem(
                "generation_active_task_conflict",
                "generation_active_task_conflict",
                action=GenerationAction.WAIT_FOR_TASK,
                params={"task_id": conflicting["task_id"], "status": conflicting["status"]},
            )
        )
    snapshot = GenerationBatchRequestSnapshot(
        selection=GenerationSelectionMode.EXPLICIT,
        requested=[GenerationBatchRequestedItem(unit_id=unit_id)],
    )
    batch_id = await services.queue.create_generation_batch(
        project_name=scope.project_name,
        operation=operation,
        requested=snapshot,
        blocked=[],
        source=caller.source,
        user_id=caller.user_id,
        origin_session_id=caller.session_id,
        origin_tool_call_id=caller.tool_call_id,
        origin_input_command=caller.input_command,
    )
    try:
        await enqueue_task_only(
            project_name=scope.project_name,
            task_type=task_type,
            media_type="text",
            resource_id=unit_id,
            payload=payload,
            source=caller.source,
            user_id=caller.user_id,
            batch_id=batch_id,
            batch_unit_id=unit_id,
            queue=services.queue,
        )
        await services.queue.mark_generation_batch_submitted(
            project_name=scope.project_name,
            batch_id=batch_id,
            user_id=caller.user_id,
        )
        batch = await services.queue.get_generation_batch(
            project_name=scope.project_name, batch_id=batch_id, user_id=caller.user_id
        )
        return ToolOutcome(value=batch)
    except BaseException as exc:
        await cleanup_fresh_generation_batch(
            services.queue,
            project_name=scope.project_name,
            batch_id=batch_id,
            user_id=caller.user_id,
            failure=exc,
        )
        if isinstance(exc, WorkerOfflineError):
            return ToolOutcome(problem=ToolProblem(**enqueue_problem(str(exc)).model_dump(mode="json")))
        if isinstance(exc, ActiveTaskRequestConflict):
            return ToolOutcome(
                problem=ToolProblem(
                    "generation_active_task_conflict",
                    "generation_active_task_conflict",
                    action=GenerationAction.WAIT_FOR_TASK,
                    params={"task_id": exc.existing_task_id},
                )
            )
        raise
