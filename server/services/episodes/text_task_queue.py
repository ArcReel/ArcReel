"""持久化文本任务提交、异常问题映射与批服务上下文表。"""

import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from lib.backends.http_status_errors import TextWaitTimeout
from lib.backends.text_backends.base import TextOutputTruncatedError
from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError
from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import NoAvailableProviderError
from lib.generation.generation_batch import GenerationBatchRequestedItem, GenerationBatchRequestSnapshot
from lib.generation.generation_queue import (
    ActiveTaskRequestConflict,
    cleanup_fresh_generation_batch,
    text_task_request_facts,
)
from lib.generation.generation_queue_client import WorkerOfflineError, enqueue_task_only, wait_for_task
from lib.generation.generation_result import (
    GenerationAction,
    GenerationProblem,
    GenerationProblemCode,
    GenerationSelectionMode,
    enqueue_problem,
    problem_from_task_failure,
)
from lib.generation.task_failure_encoding import is_database_failure, is_provider_refusal
from lib.script.script_generator import ReferenceAuthoringFailed
from server.services.runtime import (
    CallerContext,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolProblem,
    model_not_in_catalog_problem,
    no_available_provider_problem,
    truncation_problem,
    unsupported_reasoning_effort_problem,
    video_facts_problem,
)
from server.text_generation import (
    AdScriptRejectedError,
    OperationNotAdmittedError,
    PromptAuthoringInputError,
    PromptOverwriteRequiredError,
    ReferenceAuthoringResult,
    ScriptOverwriteRequiredError,
    TextGenerationError,
    TextGenerationRequest,
    TextGenerationResult,
    UnexpectedTextGenerationError,
    VideoRequestFactsUnavailableError,
)

logger = logging.getLogger(__name__)

TEXT_EPISODE_SCRIPT = "text_episode_script"
TEXT_DRAMA_SCRIPT_PLAN = "text_drama_script_plan"
TEXT_NARRATION_SCRIPT_PLAN = "text_narration_script_plan"
TEXT_REFERENCE_SCRIPT_PLAN = "text_reference_script_plan"
TEXT_EPISODE_PLAN = "text_episode_plan"
TEXT_BATCH_SERVICES: dict[str, tuple[ProjectScope, Services]] = {}


def prompt_overwrite_problem(exc: PromptOverwriteRequiredError) -> ToolProblem:
    return ToolProblem("prompt_overwrite_required", str(exc), params={"prompt_overwrite": exc.overwrite})


def not_admitted_problem(exc: OperationNotAdmittedError) -> ToolProblem:
    """准入不成立的拒绝：``params.reason`` 与制作状态 ``operations`` 里同一操作的理由码一致。"""
    return ToolProblem(
        "operation_not_admitted",
        str(exc),
        action=GenerationAction.FIX_INPUT,
        params={"operation": exc.operation, "reason": exc.reason.value if exc.reason is not None else None},
    )


def script_overwrite_problem(exc: ScriptOverwriteRequiredError) -> ToolProblem:
    return ToolProblem("script_overwrite_required", str(exc), params={"script_overwrite": exc.overwrite})


def unexpected_text_failure_problem(detail: str, cause: BaseException) -> ToolProblem:
    """生成中的意外异常：供应商真正拒绝了内容或输入时归为拒绝（修改输入），其余按任务失败重试，与图片任务一致。"""
    if is_database_failure(cause):
        logger.error("文本生成数据库异常", exc_info=cause)
        return ToolProblem("internal_server_error", "internal_server_error", action=GenerationAction.RETRY)
    if is_provider_refusal(cause):
        return ToolProblem("generation_refused", detail)
    return ToolProblem(GenerationProblemCode.TASK_FAILED.value, detail, action=GenerationAction.RETRY)


async def run_text_generation(
    operation: str,
    call: Awaitable[TextGenerationResult],
) -> ToolOutcome[TextGenerationResult]:
    try:
        return ToolOutcome(value=await call)
    except ScriptOverwriteRequiredError as exc:
        return ToolOutcome(problem=script_overwrite_problem(exc))
    except AdScriptRejectedError as exc:
        return ToolOutcome(
            problem=ToolProblem(
                "ad_script_rejected",
                str(exc),
                action=GenerationAction.FIX_INPUT,
                params={"details": "；".join(exc.problems)},
            )
        )
    except PromptOverwriteRequiredError as exc:
        return ToolOutcome(problem=prompt_overwrite_problem(exc))
    except OperationNotAdmittedError as exc:
        return ToolOutcome(problem=not_admitted_problem(exc))
    except TextWaitTimeout as exc:
        return ToolOutcome(problem=ToolProblem(exc.code, str(exc)))
    except TextOutputTruncatedError as exc:
        return ToolOutcome(problem=truncation_problem(exc))
    except VideoRequestFactsUnavailableError as exc:
        return ToolOutcome(problem=video_facts_problem(exc.failure, str(exc)))
    except ReferenceAuthoringFailed as exc:
        return ToolOutcome(
            problem=ToolProblem(
                GenerationProblemCode.TASK_FAILED.value,
                str(exc),
                action=GenerationAction.RETRY,
                params={"written_ids": [], "failed_units": exc.failed_units},
            )
        )
    except PromptAuthoringInputError as exc:
        return ToolOutcome(
            problem=ToolProblem(exc.code, str(exc), action=GenerationAction.FIX_INPUT, params=dict(exc.params))
        )
    except UnexpectedTextGenerationError as exc:
        return ToolOutcome(problem=unexpected_text_failure_problem(str(exc), exc))
    except TextGenerationError as exc:
        return ToolOutcome(problem=ToolProblem("generation_refused", str(exc)))
    except NoAvailableProviderError as exc:
        return ToolOutcome(problem=no_available_provider_problem(exc))
    except UnsupportedReasoningEffortError as exc:
        return ToolOutcome(problem=unsupported_reasoning_effort_problem(exc))
    except ModelNotInCatalogError as exc:
        return ToolOutcome(problem=model_not_in_catalog_problem(exc))
    except Exception as exc:
        return ToolOutcome(problem=unexpected_text_failure_problem(f"{operation} 失败: {exc}", exc))


def queued_generation_problem(problem: ToolProblem) -> GenerationProblem:
    try:
        action = GenerationAction(problem.action) if problem.action is not None else GenerationAction.RETRY
    except ValueError:
        action = GenerationAction.RETRY
    if problem.code == "generation_refused" and problem.action is None:
        action = GenerationAction.FIX_INPUT
    return GenerationProblem(code=problem.code, detail=problem.detail, action=action, params=problem.params or {})


async def execute_text_handler(
    operation: str,
    handler: Callable[..., Awaitable[TextGenerationResult]],
    request: TextGenerationRequest,
    scope: ProjectScope,
    services: Services,
) -> ToolOutcome[TextGenerationResult]:
    return await run_text_generation(
        operation,
        handler(
            request,
            project_name=scope.project_name,
            projects=services.projects,
            config_resolver=services.capabilities,
        ),
    )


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
    result_adapter: Callable[[dict[str, Any]], Any] | None = None,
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
    )
    registered_batch = caller.blocks_for_completion
    if registered_batch:
        TEXT_BATCH_SERVICES[batch_id] = (scope, services)
    try:
        try:
            enqueue = await enqueue_task_only(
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
            if not caller.blocks_for_completion:
                return ToolOutcome(value=batch)
            task = await wait_for_task(enqueue["task_id"], queue=services.queue)
        finally:
            if registered_batch:
                TEXT_BATCH_SERVICES.pop(batch_id, None)
        if task["status"] == "cancelled":
            problem = problem_from_task_failure(task.get("error_message"), cancelled=True)
            return ToolOutcome(problem=ToolProblem(**problem.model_dump(mode="json")))
        if task["status"] == "failed":
            problem = problem_from_task_failure(task.get("error_message"))
            return ToolOutcome(problem=ToolProblem(**problem.model_dump(mode="json")))
        result = task.get("result") or {}
        if result_adapter is not None:
            return ToolOutcome(value=result_adapter(result))
        if task_type == TEXT_EPISODE_SCRIPT and "outcome" in result:
            return ToolOutcome(value=ReferenceAuthoringResult(**result))
        return ToolOutcome(value=TextGenerationResult(**result))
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


__all__ = [
    "TEXT_BATCH_SERVICES",
    "TEXT_DRAMA_SCRIPT_PLAN",
    "TEXT_EPISODE_PLAN",
    "TEXT_EPISODE_SCRIPT",
    "TEXT_NARRATION_SCRIPT_PLAN",
    "TEXT_REFERENCE_SCRIPT_PLAN",
    "execute_text_handler",
    "not_admitted_problem",
    "prompt_overwrite_problem",
    "queued_generation_problem",
    "run_text_generation",
    "script_overwrite_problem",
    "submit_text_task",
    "unexpected_text_failure_problem",
]
