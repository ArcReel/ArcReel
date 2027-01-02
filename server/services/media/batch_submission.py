"""媒体生成批次提交、查询、取消与结果信封构造。"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver, active_artifact_currency_resolver
from lib.generation.generation_batch import (
    GenerationBatchReadModel,
    build_generation_batch_admission,
)
from lib.generation.generation_queue import GenerationBatchNotFound, GenerationQueue, cleanup_fresh_generation_batch
from lib.generation.generation_queue_client import (
    BatchTaskResult,
    TaskSpec,
    save_generation_batch_enqueue_problems,
    submit_generation_batch,
)
from lib.generation.generation_result import (
    GenerationBatchResult,
    GenerationProblem,
    GenerationProblemCode,
    GenerationResultBuilder,
    GenerationSelectionMode,
    GenerationTargetState,
    render_generation_result,
)
from lib.generation.task_failure import CASCADE_FAILURE_CODE
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import ProjectMigrationError
from server.services.runtime import (
    CallerContext,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolProblem,
    ToolRequest,
    json_value,
)

type GenerationToolValue = GenerationBatchReadModel | dict[str, Any]
"""生成类工具的成功值：远程即返的批次句柄，或 :func:`generation_result_outcome` 给出的终态结果。"""


def generation_result_outcome(
    result: GenerationBatchResult,
    log: list[str] | None = None,
    **extra: Any,
) -> ToolOutcome[Any]:
    """Return one generation batch contract for host adapters to encode."""
    payload: dict[str, Any] = {
        "generation_result": result,
        "summary": render_generation_result(result, log=log or ()),
        **extra,
    }
    return ToolOutcome(value=payload)


def generation_batch_submission_outcome(result: GenerationBatchReadModel) -> ToolOutcome[GenerationBatchReadModel]:
    return ToolOutcome(value=result)


def estimate_skip(unit_id: str, reason: GenerationProblem | str) -> dict[str, Any]:
    """估算保留问题参数，供各宿主按自己的语言显示跳过原因。"""
    if isinstance(reason, str):
        return {"unit_id": unit_id, "reason": reason}
    row: dict[str, Any] = {"unit_id": unit_id, "reason": reason.code}
    if reason.params:
        row["params"] = reason.params
    return row


def unpriced_preview(
    preflight: GenerationBatchResult, targets: list[dict[str, str]]
) -> ToolOutcome[GenerationToolValue]:
    return ToolOutcome(
        value={
            "targets": targets,
            "skipped": [estimate_skip(item.unit_id, item.problem) for item in preflight.items if item.problem]
            + [estimate_skip(item.unit_id, "reuse") for item in preflight.skipped],
            "estimated_cost": None,
            "unpriced_count": len(targets),
        }
    )


def generation_structured(value: GenerationToolValue) -> dict[str, Any]:
    """生成类工具成功值的结构化结果。

    批次句柄放在 ``generation_batch`` 下；终态结果把 ``generation_result`` 与附带字段平铺在顶层，
    其中 ``generation_result`` 与批次终态查询附带的生成结果同形。``summary`` 只作摘要文本。
    """
    if isinstance(value, GenerationBatchReadModel):
        return {"generation_batch": json_value(value)}
    payload = json_value(value)
    payload.pop("summary", None)
    return payload


def generation_summary(value: GenerationToolValue) -> str | None:
    return None if isinstance(value, GenerationBatchReadModel) else value.get("summary")


def _failed_generation_result(value: GenerationToolValue) -> GenerationBatchResult | None:
    if isinstance(value, dict):
        admission = value.get("batch_admission")
        if isinstance(admission, dict) and admission.get("decision") == "confirmation_required":
            return None
        batch = value.get("generation_batch")
        if not isinstance(batch, GenerationBatchReadModel):
            result = value.get("generation_result")
            return result if isinstance(result, GenerationBatchResult) and not result.ok else None
        value = batch
    result = value.generation_result
    return result if value.done and result is not None and not result.ok else None


def generation_is_error(value: GenerationToolValue) -> bool:
    return _failed_generation_result(value) is not None


def generation_error_code(value: GenerationToolValue) -> str | None:
    result = _failed_generation_result(value)
    if result is None:
        return None
    secondary = {
        GenerationProblemCode.BATCH_ADMISSION_WITHHELD,
        GenerationProblemCode.DEPENDENCY_FAILED,
        CASCADE_FAILURE_CODE,
    }
    first = None
    for item in result.items:
        if item.problem is not None:
            code = item.problem.code
            if code not in secondary:
                return code
            first = first or code
    return first or "tool_error"


class GenerationBatchToolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    batch_id: str = Field(min_length=1, description="生成批次 id，取自生成工具返回的 generation_batch.batch_id")


@dataclass(frozen=True, slots=True)
class MediaGenerationSubmission:
    batch: GenerationBatchReadModel
    successes: list[BatchTaskResult] | None = None
    failures: list[BatchTaskResult] | None = None


async def submit_media_generation(
    *,
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
    operation: str,
    preflight: GenerationBatchResult,
    pending_ids: list[str],
    specs: list[TaskSpec],
    states: dict[str, GenerationTargetState] | None = None,
    admission: dict[str, dict[str, Any]] | None = None,
    dependencies: Mapping[str, str] | None = None,
) -> MediaGenerationSubmission:
    """提交一批媒体生成：远程调用方即返批次句柄，内嵌调用方经 ``caller.batch_waiter`` 等到批次终态。"""
    requested, blocked = build_generation_batch_admission(
        preflight=preflight,
        pending_ids=pending_ids,
        states=states,
        admission=admission,
        dependencies=dependencies,
    )
    waiter = caller.batch_waiter
    if waiter is None:
        batch, _enqueued, _enqueue_failures = await submit_generation_batch(
            project_name=scope.project_name,
            operation=operation,
            requested=requested,
            blocked=blocked,
            specs=specs,
            source=caller.source,
            user_id=caller.user_id,
            origin_session_id=caller.session_id,
            origin_tool_call_id=caller.tool_call_id,
            origin_input_command=caller.input_command,
            queue=services.queue,
        )
        return MediaGenerationSubmission(batch=batch)
    batch_id = await services.queue.create_generation_batch(
        project_name=scope.project_name,
        operation=operation,
        requested=requested,
        blocked=blocked,
        source=caller.source,
        user_id=caller.user_id,
        origin_session_id=caller.session_id,
        origin_tool_call_id=caller.tool_call_id,
        origin_input_command=caller.input_command,
    )
    try:
        if specs:
            successes, failures = await waiter(
                project_name=scope.project_name,
                specs=specs,
                batch_id=batch_id,
                queue=services.queue,
                user_id=caller.user_id,
            )
        else:
            successes, failures = [], []
        await save_generation_batch_enqueue_problems(
            services.queue,
            project_name=scope.project_name,
            batch_id=batch_id,
            requested=requested,
            failures=failures,
            user_id=caller.user_id,
        )
        await services.queue.mark_generation_batch_submitted(
            project_name=scope.project_name,
            batch_id=batch_id,
            user_id=caller.user_id,
        )
        settled = await services.queue.get_generation_batch(
            project_name=scope.project_name,
            batch_id=batch_id,
            user_id=caller.user_id,
        )
        return MediaGenerationSubmission(batch=settled, successes=successes, failures=failures)
    except BaseException as failure:
        await cleanup_fresh_generation_batch(
            services.queue,
            project_name=scope.project_name,
            batch_id=batch_id,
            user_id=caller.user_id,
            failure=failure,
        )
        raise


async def submit_web_tasks(
    queue: GenerationQueue,
    project_name: str,
    user_id: str,
    specs: list[TaskSpec],
    *,
    preflight: GenerationBatchResult | None = None,
    count: int = 1,
) -> GenerationBatchReadModel:
    """已通过专用 HTTP 准入的请求也使用持久批次与逐目标回执。"""
    for spec in specs:
        if count > 1:
            spec.payload = {**(spec.payload or {}), "count": count}
        spec.source = "webui"
    operation = specs[0].task_type
    requested, blocked = build_generation_batch_admission(
        preflight=preflight or GenerationResultBuilder(operation, GenerationSelectionMode.EXPLICIT).build(),
        pending_ids=[spec.unit_id or spec.resource_id for spec in specs],
    )
    batch, _, _ = await submit_generation_batch(
        project_name=project_name,
        user_id=user_id,
        operation=operation,
        source="webui",
        requested=requested,
        blocked=blocked,
        specs=specs,
        queue=queue,
    )
    return batch


async def submit_web_task(
    queue: GenerationQueue,
    project_name: str,
    user_id: str,
    spec: TaskSpec,
    *,
    provider_id: str | None = None,
    count: int = 1,
) -> dict[str, Any]:
    spec.advisory_provider_id = provider_id
    batch = await submit_web_tasks(queue, project_name, user_id, [spec], count=count)
    member = batch.members[0]
    return {
        **(
            {
                "tasks": [m.task for m in batch.members],
                "candidate_group_id": (member.task or {}).get("candidate_group_id"),
                "batch_id": batch.batch_id,
            }
            if count > 1
            else {}
        ),
        "generation_batch": batch,
        "task_id": member.task_id,
        "deduped": member.deduped,
        "receipt": member.receipt,
        "success": member.task_id is not None,
    }


def _batch_currency_resolver(projects: ProjectManager, project_name: str) -> ArtifactCurrencyResolver | None:
    try:
        project = projects.load_project(project_name)
        return active_artifact_currency_resolver(projects.get_project_path(project_name), project)
    except ProjectMigrationError:
        return None


async def get_generation_batch(
    request: ToolRequest[GenerationBatchToolRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[Any]:
    try:
        resolver = await asyncio.to_thread(_batch_currency_resolver, services.projects, scope.project_name)
        result = await services.queue.get_generation_batch(
            project_name=scope.project_name,
            batch_id=request.value.batch_id,
            user_id=_caller.user_id,
            resolver=resolver,
        )
    except GenerationBatchNotFound as exc:
        return ToolOutcome(problem=ToolProblem("generation_batch_not_found", str(exc)))
    except Exception as exc:
        return ToolOutcome(problem=ToolProblem("internal_error", f"get_generation_status 失败: {exc}"))
    return ToolOutcome(value=result)


async def cancel_generation_batch(
    request: ToolRequest[GenerationBatchToolRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[Any]:
    try:
        result = await services.queue.cancel_generation_batch(
            project_name=scope.project_name,
            batch_id=request.value.batch_id,
            user_id=_caller.user_id,
        )
    except GenerationBatchNotFound as exc:
        return ToolOutcome(problem=ToolProblem("generation_batch_not_found", str(exc)))
    except Exception as exc:
        return ToolOutcome(problem=ToolProblem("internal_error", f"cancel_generation 失败: {exc}"))
    return ToolOutcome(value=result)


__all__ = [
    "GenerationBatchToolRequest",
    "GenerationToolValue",
    "MediaGenerationSubmission",
    "cancel_generation_batch",
    "estimate_skip",
    "generation_batch_submission_outcome",
    "generation_error_code",
    "generation_is_error",
    "generation_result_outcome",
    "generation_structured",
    "generation_summary",
    "get_generation_batch",
    "submit_media_generation",
]
