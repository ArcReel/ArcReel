"""把一个本地渲染任务作为单成员生成批次提交到 ``render`` 车道。

外部 MCP 宿主用 ``get_generation_status`` 查询批次，内嵌会话由终态唤醒。
成片与剪映草稿的工具共用这一入口。
"""

from dataclasses import dataclass
from typing import Any

from lib.generation.generation_batch import (
    GenerationBatchReadModel,
    GenerationBatchRequestedItem,
    GenerationBatchRequestSnapshot,
)
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_queue_client import TaskSpec, WorkerOfflineError, submit_generation_batch, wait_for_task
from lib.generation.generation_result import (
    GenerationSelectionMode,
    enqueue_problem,
    problem_from_task_failure,
)
from server.services.runtime import CallerContext, ProjectScope, Services, ToolProblem
from server.services.tasks.render_tasks import RenderTaskRequest


@dataclass(frozen=True, slots=True)
class RenderSubmission:
    """提交结果：外部调用方只有 ``batch``；内嵌调用方另有成功任务的结果，失败时为 ``problem``。"""

    batch: GenerationBatchReadModel
    result: dict[str, Any] | None = None
    problem: ToolProblem | None = None


def _problem(problem: Any) -> ToolProblem:
    return ToolProblem(**problem.model_dump(mode="json"))


async def enqueue_render_batch(
    request: RenderTaskRequest,
    *,
    project_name: str,
    operation: str,
    caller: CallerContext,
    queue: GenerationQueue,
) -> GenerationBatchReadModel:
    snapshot = GenerationBatchRequestSnapshot(
        selection=GenerationSelectionMode.EXPLICIT,
        requested=[
            GenerationBatchRequestedItem(
                unit_id=request.resource_id,
                artifact_key=request.artifact_key,
                artifact_path=request.artifact_path,
            )
        ],
    )
    batch, _, _ = await submit_generation_batch(
        project_name=project_name,
        operation=operation,
        requested=snapshot,
        blocked=[],
        specs=[TaskSpec(**request.enqueue_fields(), source=caller.source)],
        source=caller.source,
        user_id=caller.user_id,
        origin_session_id=caller.session_id,
        origin_tool_call_id=caller.tool_call_id,
        origin_input_command=caller.input_command,
        require_worker=caller.blocks_for_completion,
        queue=queue,
    )
    return batch


async def submit_render_task(
    request: RenderTaskRequest,
    *,
    operation: str,
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> RenderSubmission | ToolProblem:
    try:
        batch = await enqueue_render_batch(
            request, project_name=scope.project_name, operation=operation, caller=caller, queue=services.queue
        )
    except WorkerOfflineError as exc:
        return _problem(enqueue_problem(str(exc)))
    (member,) = batch.members
    if not caller.blocks_for_completion:
        return RenderSubmission(batch=batch)
    if not member.task_id:
        assert member.problem
        return RenderSubmission(batch=batch, problem=_problem(member.problem))
    task = await wait_for_task(member.task_id, queue=services.queue)
    batch = await services.queue.get_generation_batch(
        project_name=scope.project_name, batch_id=batch.batch_id, user_id=caller.user_id
    )
    if task["status"] in {"failed", "cancelled"}:
        problem = problem_from_task_failure(task.get("error_message"), cancelled=task["status"] == "cancelled")
        return RenderSubmission(batch=batch, problem=_problem(problem))
    return RenderSubmission(batch=batch, result=task.get("result") or {})


__all__ = ["RenderSubmission", "enqueue_render_batch", "submit_render_task"]
