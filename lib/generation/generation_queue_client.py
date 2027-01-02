"""
Helper utilities for skills to enqueue-and-wait generation tasks.

All public functions are async wrappers around the async GenerationQueue.
Skill scripts that run outside the event loop should use asyncio.run().
"""

import asyncio
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from lib.db.base import DEFAULT_USER_ID
from lib.db.repositories.task_repo import TaskCommitGuard
from lib.edit_timeline.errors import EditTimelineError
from lib.generation.asset_admission import AssetResourceBusy
from lib.generation.generation_batch import (
    GenerationBatchBlockedItem,
    GenerationBatchReadModel,
    GenerationBatchRequestSnapshot,
)
from lib.generation.generation_queue import (
    TASK_POLL_INTERVAL_SEC,
    TASK_WORKER_LEASE_TTL_SEC,
    ActiveTaskRequestConflict,
    BatchEnqueueSpec,
    GenerationQueue,
    cleanup_fresh_generation_batch,
    get_generation_queue,
)
from lib.generation.generation_result import GenerationAction, GenerationProblem, GenerationSkippedItem, enqueue_problem
from lib.i18n import _ as translate_default
from lib.project.asset_derivatives import DERIVATIVE_ASSET_TYPES, derivative_resource_type, derivative_task_type
from lib.project.asset_types import ASSET_SPECS
from lib.project.resource_paths import resource_id_segments

logger = logging.getLogger(__name__)


class TargetNoLongerMissing(Exception):
    """提交前缺口已消失，缩小本次批次范围。"""


class WorkerOfflineError(RuntimeError):
    """Raised when queue worker is offline."""


class TaskWaitTimeoutError(TimeoutError):
    """Raised when queued task does not finish before timeout."""


DEFAULT_TASK_WAIT_TIMEOUT_SEC: float = 3600.0
DEFAULT_WORKER_OFFLINE_GRACE_SEC: float = max(20.0, float(TASK_WORKER_LEASE_TTL_SEC) * 2.0)


async def wait_for_task(
    task_id: str,
    poll_interval: float | None = None,
    *,
    timeout_seconds: float | None = None,
    lease_name: str = "default",
    worker_offline_grace_seconds: float | None = None,
    queue: GenerationQueue | None = None,
) -> dict[str, Any]:
    queue = queue or get_generation_queue()
    interval = poll_interval if poll_interval is not None else TASK_POLL_INTERVAL_SEC
    timeout = DEFAULT_TASK_WAIT_TIMEOUT_SEC if timeout_seconds is None else max(0.1, float(timeout_seconds))
    offline_grace = (
        DEFAULT_WORKER_OFFLINE_GRACE_SEC
        if worker_offline_grace_seconds is None
        else max(0.1, float(worker_offline_grace_seconds))
    )
    start = time.monotonic()
    offline_since: float | None = None

    while True:
        task = await queue.get_task(task_id)
        if not task:
            raise RuntimeError(f"task not found: {task_id}")

        status = task.get("status")
        if status in ("succeeded", "failed", "cancelled"):
            return task

        now = time.monotonic()
        if now - start >= timeout:
            raise TaskWaitTimeoutError(f"timed out waiting for task '{task_id}' after {timeout:.1f}s")

        if await queue.is_worker_online(name=lease_name):
            offline_since = None
        else:
            if offline_since is None:
                offline_since = now
            elif now - offline_since >= offline_grace:
                raise WorkerOfflineError(f"queue worker offline while waiting for task '{task_id}'")

        await asyncio.sleep(interval)


async def _require_worker_online(queue: GenerationQueue, lease_name: str = "default") -> None:
    if not await queue.is_worker_online(name=lease_name):
        raise WorkerOfflineError("queue worker is offline")


async def enqueue_task_only(
    *,
    project_name: str,
    task_type: str,
    media_type: str,
    resource_id: str,
    payload: dict[str, Any] | None = None,
    script_file: str | None = None,
    source: str = "skill",
    lease_name: str = "default",
    dependency_task_id: str | None = None,
    dependency_group: str | None = None,
    dependency_index: int | None = None,
    user_id: str = DEFAULT_USER_ID,
    batch_id: str | None = None,
    batch_unit_id: str | None = None,
    batch_unit_ids: tuple[str, ...] = (),
    advisory_provider_id: str | None = None,
    commit_guard: TaskCommitGuard | None = None,
    require_worker: bool = True,
    queue: GenerationQueue | None = None,
) -> dict[str, Any]:
    queue = queue or get_generation_queue()

    if require_worker:
        await _require_worker_online(queue, lease_name)

    raw_resource_type = (payload or {}).get("resource_type")
    resource_type = raw_resource_type if isinstance(raw_resource_type, str) and raw_resource_type else None

    return await queue.enqueue_task(
        project_name=project_name,
        task_type=task_type,
        media_type=media_type,
        resource_id=resource_id,
        payload=payload or {},
        script_file=script_file,
        resource_type=resource_type,
        source=source,
        dependency_task_id=dependency_task_id,
        dependency_group=dependency_group,
        dependency_index=dependency_index,
        user_id=user_id,
        batch_id=batch_id,
        batch_unit_id=batch_unit_id,
        batch_unit_ids=batch_unit_ids,
        provider_id=advisory_provider_id,
        commit_guard=commit_guard,
    )


_ORIGINAL_ENQUEUE_TASK_ONLY = enqueue_task_only


async def get_active_tasks_for_resources(
    *,
    project_name: str,
    task_type: str,
    resource_ids: list[str],
    script_file: str | None = None,
    user_id: str = DEFAULT_USER_ID,
    queue: GenerationQueue | None = None,
) -> list[dict[str, Any]]:
    """查询命中入队去重键、当前处于活动态（queued/running）的任务。

    match 条件与 ``GenerationQueue.enqueue_task`` 的唯一索引去重口径一致（``resource_type``
    固定 None——调用方均非 image_edit 任务，不占用该维度）。供调用方在真正入队前探测冲突并
    拒绝，不消费也不影响任务本身的去重状态。
    """
    queue = queue or get_generation_queue()
    return await queue.get_active_tasks_for_resources(
        project_name=project_name,
        task_type=task_type,
        resource_ids=resource_ids,
        script_file=script_file,
        user_id=user_id,
    )


_TTS_TASK_TYPES = frozenset({"tts"})
_ASSET_SHEET_TASK_TYPES = frozenset(ASSET_SPECS)


def _validate_prompt(task_type: str, prompt: object) -> None:
    """Structural prompt validation, provider-agnostic and keyed by task type.

    Mirrors (and now owns) the rules that previously lived inline in the WebUI
    routes, so WebUI and SDK enqueue paths can't diverge. Raises
    :class:`TaskSpecValidationError` with an i18n message code on failure.
    """
    if task_type in _ASSET_SHEET_TASK_TYPES:
        if prompt is not None:
            raise ValueError(f"{task_type} tasks read the stored description and take no prompt")
        return

    if task_type in _TTS_TASK_TYPES:
        if prompt is None:
            return
        if isinstance(prompt, str):
            if not prompt.strip():
                raise TaskSpecValidationError("prompt_text_empty")
            return
        raise TaskSpecValidationError("tts_prompt_must_be_string_or_null")

    if not isinstance(prompt, str) or not prompt.strip():
        raise TaskSpecValidationError("prompt_text_empty")


class TaskSpecValidationError(ValueError):
    """Raised when a request fails the structural validation in ``TaskSpec.from_request``.

    Carries an i18n message *code* (matching keys in the ``errors`` namespace) plus
    optional format params, so routers can translate it to a 4xx without re-deriving
    which rule failed. Agent-facing callers may just render ``str(self)``.
    """

    def __init__(self, code: str, **params: Any) -> None:
        super().__init__(code)
        self.code = code
        self.params = params


_HIERARCHICAL_RESOURCE_ID_SEGMENTS: dict[str, int] = {
    derivative_task_type(t): resource_id_segments(derivative_resource_type(t)) for t in DERIVATIVE_ASSET_TYPES
}


def _expected_resource_id_segments(task_type: str, extra_payload: Mapping[str, Any] | None) -> int:
    """该请求的 resource_id 应有几段。

    ``image_edit`` 跨多类资源共用一个 task_type，寻址的资源由 ``payload.resource_type``
    指明；其余任务类型自身即资源类型。
    """
    resource = str((extra_payload or {}).get("resource_type") or "") if task_type == "image_edit" else task_type
    if resource in ("character_view", "character_view_pack"):
        return resource_id_segments("character_views")
    return _HIERARCHICAL_RESOURCE_ID_SEGMENTS.get(resource, 1)


@dataclass
class TaskSpec:
    """Specification for a single enqueue request (single-task or batch member).

    Construct via :meth:`from_request`, the single guard point that owns a request's
    structural validity. Validation is provider-agnostic:
    capability checks such as ``duration ↔ supported_durations`` live in each route's
    provider-aware request projection and are rechecked when execution materializes the request.
    """

    task_type: str
    media_type: str
    resource_id: str
    payload: dict[str, Any] | None = None
    script_file: str | None = None
    source: str = "skill"
    dependency_resource_id: str | None = None
    dependency_group: str | None = None
    dependency_index: int | None = None
    unit_id: str | None = None
    batch_unit_ids: tuple[str, ...] = ()
    advisory_provider_id: str | None = None
    commit_guard: TaskCommitGuard | None = None

    @classmethod
    def from_request(
        cls,
        *,
        task_type: str,
        media_type: str,
        resource_id: str,
        prompt: str | None = None,
        script_file: str | None = None,
        source: str = "skill",
        extra_payload: dict[str, Any] | None = None,
        dependency_resource_id: str | None = None,
        dependency_group: str | None = None,
        dependency_index: int | None = None,
        unit_id: str | None = None,
        batch_unit_ids: tuple[str, ...] = (),
    ) -> TaskSpec:
        """Validate a request structurally and build a :class:`TaskSpec`.

        Single source of truth for "is this enqueue request structurally legal" —
        both the WebUI routes and the SDK spec builders construct through here so the
        rules can't diverge. Raises :class:`TaskSpecValidationError` on invalid input.
        """
        if not resource_id.strip():
            raise TaskSpecValidationError("resource_id_required")
        expected_segments = _expected_resource_id_segments(task_type, extra_payload)
        segments = resource_id.split("/") if expected_segments > 1 else [resource_id]
        if len(segments) != expected_segments or any(
            not segment.strip() or any(sep in segment for sep in ("/", "\\", "\x00")) or segment.strip(".") == ""
            for segment in segments
        ):
            raise TaskSpecValidationError("invalid_resource_id", resource_id=resource_id)
        _validate_prompt(task_type, prompt)

        reserved = {"prompt", "script_file"}
        if task_type in _TTS_TASK_TYPES:
            reserved = reserved | {"text"}
        if extra_payload and (conflict := reserved & extra_payload.keys()):
            raise ValueError(f"extra_payload contains reserved keys: {', '.join(sorted(conflict))}")

        payload: dict[str, Any] = dict(extra_payload) if extra_payload else {}
        if task_type != "reference_video" and task_type not in _ASSET_SHEET_TASK_TYPES:
            payload["prompt"] = prompt
        if script_file is not None:
            payload["script_file"] = script_file

        return cls(
            task_type=task_type,
            media_type=media_type,
            resource_id=resource_id,
            payload=payload,
            script_file=script_file,
            source=source,
            dependency_resource_id=dependency_resource_id,
            dependency_group=dependency_group,
            dependency_index=dependency_index,
            unit_id=unit_id,
            batch_unit_ids=batch_unit_ids,
        )


@dataclass
class BatchTaskResult:
    """Result of a single task after batch execution.

    ``task`` carries the finished task row so callers can report the provider
    submission checkpoint separately from the queue status; it is ``None`` only
    when the wait itself failed and no terminal row was ever read.

    ``enqueue_interrupted`` marks a target that never reached the queue because
    the sequential enqueue stopped earlier in the batch. It is reported apart
    from an ordinary enqueue failure: nothing about this target itself was
    refused, so the follow-up is simply to queue it again.
    """

    resource_id: str
    task_id: str
    status: str
    result: dict[str, Any] | None = None
    error: str | None = None
    task: dict[str, Any] | None = None
    enqueue_interrupted: bool = False
    enqueue_problem: GenerationProblem | None = None
    batch_unit_ids: tuple[str, ...] = ()


def _task_result_from_finished(task: dict[str, Any], resource_id: str, task_id: str) -> BatchTaskResult:
    if task.get("status") == "failed":
        return BatchTaskResult(
            resource_id=resource_id,
            task_id=task_id,
            status="failed",
            error=task.get("error_message") or "task failed",
            task=task,
        )
    if task.get("status") == "cancelled":
        return BatchTaskResult(
            resource_id=resource_id,
            task_id=task_id,
            status="cancelled",
            error="task cancelled",
            task=task,
        )
    return BatchTaskResult(
        resource_id=resource_id,
        task_id=task_id,
        status="succeeded",
        result=task.get("result") or {},
        task=task,
    )


@dataclass(frozen=True, slots=True)
class EnqueuedTask:
    """One queued member of a batch, and whether this call is what created it."""

    resource_id: str
    task_id: str
    deduped: bool
    unit_id: str | None = None
    original_batch_id: str | None = None


async def _enqueue_sequentially(
    *,
    project_name: str,
    specs: list[TaskSpec],
    stop_on_failure: bool,
    require_worker: bool,
    user_id: str = DEFAULT_USER_ID,
    batch_id: str | None = None,
    queue: GenerationQueue | None = None,
    migration_checked: bool = False,
    known_batch_units: tuple[frozenset[str], frozenset[str]] | None = None,
) -> tuple[list[EnqueuedTask], list[BatchTaskResult]]:
    """Queue *specs* in order, resolving each dependency against its predecessor.

    One spec's enqueue failure never takes down what the loop already created:
    a queued task is a fully admitted, billable unit and runs to completion. Each
    target that did not reach the queue is captured as its own
    ``BatchTaskResult`` (``task_id=""`` marks "never queued", distinct from a
    queued task that later failed) so every requested ID ends up accounted for
    and the next missing-only sweep re-creates exactly those.

    Without ``stop_on_failure`` every spec still gets its own queue attempt.
    With it, the first failure ends the loop and the remaining specs are reported
    as interrupted — a repeated systemic failure (queue or DB down) would
    otherwise be retried once per remaining member.
    """
    if not specs:
        return [], []

    resolved_queue = queue or get_generation_queue()
    can_use_batch = (
        enqueue_task_only is _ORIGINAL_ENQUEUE_TASK_ONLY
        and isinstance(resolved_queue, GenerationQueue)
        and type(resolved_queue).enqueue_task is GenerationQueue.enqueue_task
        and "enqueue_task" not in resolved_queue.__dict__
    )
    if can_use_batch:
        if require_worker:
            try:
                await _require_worker_online(resolved_queue)
            except Exception as exc:
                first_spec = specs[0]
                failures = [
                    BatchTaskResult(
                        resource_id=first_spec.unit_id or first_spec.resource_id,
                        task_id="",
                        status="failed",
                        error=str(exc),
                        enqueue_interrupted=stop_on_failure,
                        batch_unit_ids=first_spec.batch_unit_ids,
                    )
                ]
                if stop_on_failure:
                    failures.extend(
                        BatchTaskResult(
                            resource_id=pending.unit_id or pending.resource_id,
                            task_id="",
                            status="failed",
                            error=f"batch enqueue stopped at '{first_spec.resource_id}'; this target was never queued",
                            enqueue_interrupted=True,
                            batch_unit_ids=pending.batch_unit_ids,
                        )
                        for pending in specs[1:]
                    )
                    return [], failures
                # Without stop_on_failure, match legacy per-spec failure reporting.
                failures.extend(
                    BatchTaskResult(
                        resource_id=pending.unit_id or pending.resource_id,
                        task_id="",
                        status="failed",
                        error=str(exc),
                        enqueue_interrupted=False,
                        batch_unit_ids=pending.batch_unit_ids,
                    )
                    for pending in specs[1:]
                )
                return [], failures

        batch_specs = [
            BatchEnqueueSpec(
                task_type=spec.task_type,
                media_type=spec.media_type,
                resource_id=spec.resource_id,
                payload=spec.payload,
                script_file=spec.script_file,
                resource_type=(
                    raw_rt
                    if isinstance((raw_rt := (spec.payload or {}).get("resource_type")), str) and raw_rt
                    else None
                ),
                source=spec.source,
                dependency_resource_id=spec.dependency_resource_id,
                dependency_group=spec.dependency_group,
                dependency_index=spec.dependency_index,
                unit_id=spec.unit_id,
                batch_unit_ids=spec.batch_unit_ids,
                advisory_provider_id=spec.advisory_provider_id,
                commit_guard=spec.commit_guard,
            )
            for spec in specs
        ]
        try:
            outcomes = await resolved_queue.enqueue_batch(
                project_name=project_name,
                specs=batch_specs,
                stop_on_failure=stop_on_failure,
                user_id=user_id,
                batch_id=batch_id,
                migration_checked=migration_checked,
                known_batch_units=known_batch_units,
            )
        except Exception as exc:
            from lib.infra.api_errors import ConflictError

            if isinstance(exc, (ConflictError, EditTimelineError)):
                raise
            first_spec = specs[0]
            failures = [
                BatchTaskResult(
                    resource_id=first_spec.unit_id or first_spec.resource_id,
                    task_id="",
                    status="failed",
                    error=str(exc),
                    enqueue_interrupted=stop_on_failure,
                    batch_unit_ids=first_spec.batch_unit_ids,
                )
            ]
            if stop_on_failure:
                failures.extend(
                    BatchTaskResult(
                        resource_id=pending.unit_id or pending.resource_id,
                        task_id="",
                        status="failed",
                        error=f"batch enqueue stopped at '{first_spec.resource_id}'; this target was never queued",
                        enqueue_interrupted=True,
                        batch_unit_ids=pending.batch_unit_ids,
                    )
                    for pending in specs[1:]
                )
            else:
                for pending in specs[1:]:
                    failures.append(
                        BatchTaskResult(
                            resource_id=pending.unit_id or pending.resource_id,
                            task_id="",
                            status="failed",
                            error=str(exc),
                            enqueue_interrupted=False,
                            batch_unit_ids=pending.batch_unit_ids,
                        )
                    )
            return [], failures

        enqueued_fast: list[EnqueuedTask] = []
        failures_fast: list[BatchTaskResult] = []
        busy_error_fast: AssetResourceBusy | None = None
        non_busy_error_fast = False
        stopped_at_resource: str | None = None

        for outcome in outcomes:
            spec = specs[outcome.index]
            if outcome.receipt is not None:
                enqueue_result = outcome.receipt
                enqueued_fast.append(
                    EnqueuedTask(
                        resource_id=spec.resource_id,
                        task_id=enqueue_result["task_id"],
                        deduped=bool(enqueue_result.get("deduped")),
                        original_batch_id=(
                            enqueue_result.get("batch_id") if enqueue_result.get("candidate_group_id") else None
                        ),
                        unit_id=spec.unit_id,
                    )
                )
                continue
            if outcome.dependency_failed_resource_id is not None:
                failures_fast.append(
                    BatchTaskResult(
                        resource_id=spec.unit_id or spec.resource_id,
                        task_id="",
                        status="failed",
                        error=f"dependency {outcome.dependency_failed_resource_id} failed to enqueue",
                        batch_unit_ids=spec.batch_unit_ids,
                    )
                )
                continue
            if outcome.interrupted:
                failures_fast.append(
                    BatchTaskResult(
                        resource_id=spec.unit_id or spec.resource_id,
                        task_id="",
                        status="failed",
                        error=(
                            f"batch enqueue stopped at '{stopped_at_resource}'; this target was never queued"
                            if stopped_at_resource
                            else "batch enqueue stopped; this target was never queued"
                        ),
                        enqueue_interrupted=True,
                        batch_unit_ids=spec.batch_unit_ids,
                    )
                )
                continue
            exc = outcome.error
            if isinstance(exc, TargetNoLongerMissing):
                failures_fast.append(
                    BatchTaskResult(resource_id=spec.unit_id or spec.resource_id, task_id="", status="skipped")
                )
                continue
            if isinstance(exc, ActiveTaskRequestConflict):
                from lib.generation.generation_queue import candidate_count
                from lib.infra.api_errors import ConflictError

                existing = await resolved_queue.get_task(exc.existing_task_id)
                if not enqueued_fast and (
                    candidate_count.get() > 1
                    or (spec.payload or {}).get("count", 1) > 1
                    or (existing and (existing.get("payload") or {}).get("count", 1) > 1)
                ):
                    raise ConflictError("generation_active_task_conflict", task_id=exc.existing_task_id) from exc
                non_busy_error_fast = True
                code = "generation_active_task_conflict"
                problem = GenerationProblem(
                    code=code,
                    detail=translate_default(code),
                    action=GenerationAction.WAIT_FOR_TASK,
                    params={"task_id": exc.existing_task_id},
                )
                failures_fast.append(
                    BatchTaskResult(
                        resource_id=spec.unit_id or spec.resource_id,
                        task_id="",
                        status="failed",
                        error=problem.detail,
                        enqueue_problem=problem,
                        batch_unit_ids=spec.batch_unit_ids,
                    )
                )
                continue
            if isinstance(exc, AssetResourceBusy):
                busy_error_fast = busy_error_fast or exc
                detail = translate_default(exc.key)
                failures_fast.append(
                    BatchTaskResult(
                        resource_id=spec.unit_id or spec.resource_id,
                        task_id="",
                        status="failed",
                        error=detail,
                        enqueue_problem=GenerationProblem(
                            code=exc.key,
                            detail=detail,
                            action=GenerationAction.WAIT_FOR_TASK,
                        ),
                        batch_unit_ids=spec.batch_unit_ids,
                    )
                )
                continue
            if isinstance(exc, EditTimelineError) and not enqueued_fast:
                raise exc
            non_busy_error_fast = True
            stopped_at_resource = spec.resource_id
            failures_fast.append(
                BatchTaskResult(
                    resource_id=spec.unit_id or spec.resource_id,
                    task_id="",
                    status="failed",
                    error=str(exc),
                    enqueue_interrupted=stop_on_failure,
                    batch_unit_ids=spec.batch_unit_ids,
                )
            )
        if not enqueued_fast and busy_error_fast is not None and not non_busy_error_fast:
            raise busy_error_fast
        return enqueued_fast, failures_fast

    enqueued: list[EnqueuedTask] = []
    task_ids: dict[str, str] = {}
    failures: list[BatchTaskResult] = []
    failed_resource_ids: set[str] = set()
    busy_error: AssetResourceBusy | None = None
    non_busy_error = False
    for index, spec in enumerate(specs):
        if spec.dependency_resource_id and spec.dependency_resource_id in failed_resource_ids:
            failures.append(
                BatchTaskResult(
                    resource_id=spec.unit_id or spec.resource_id,
                    task_id="",
                    status="failed",
                    error=f"dependency {spec.dependency_resource_id} failed to enqueue",
                    batch_unit_ids=spec.batch_unit_ids,
                )
            )
            failed_resource_ids.add(spec.resource_id)
            continue
        dep_task_id: str | None = None
        if spec.dependency_resource_id:
            dep_task_id = task_ids.get(spec.dependency_resource_id)

        try:
            enqueue_result = await enqueue_task_only(
                project_name=project_name,
                task_type=spec.task_type,
                media_type=spec.media_type,
                resource_id=spec.resource_id,
                payload=spec.payload,
                script_file=spec.script_file,
                source=spec.source,
                advisory_provider_id=spec.advisory_provider_id,
                commit_guard=spec.commit_guard,
                require_worker=require_worker,
                dependency_task_id=dep_task_id,
                dependency_group=spec.dependency_group,
                dependency_index=spec.dependency_index,
                user_id=user_id,
                batch_id=batch_id,
                batch_unit_ids=(
                    tuple(dict.fromkeys((spec.unit_id or spec.resource_id, *spec.batch_unit_ids)))
                    if batch_id is not None
                    else ()
                ),
                queue=queue,
            )
        except TargetNoLongerMissing:
            failures.append(BatchTaskResult(resource_id=spec.unit_id or spec.resource_id, task_id="", status="skipped"))
            continue
        except ActiveTaskRequestConflict as exc:
            from lib.generation.generation_queue import candidate_count
            from lib.infra.api_errors import ConflictError

            existing = await (queue or get_generation_queue()).get_task(exc.existing_task_id)
            if not enqueued and (
                candidate_count.get() > 1
                or (spec.payload or {}).get("count", 1) > 1
                or (existing and (existing.get("payload") or {}).get("count", 1) > 1)
            ):
                raise ConflictError("generation_active_task_conflict", task_id=exc.existing_task_id) from exc
            non_busy_error = True
            code = "generation_active_task_conflict"
            problem = GenerationProblem(
                code=code,
                detail=translate_default(code),
                action=GenerationAction.WAIT_FOR_TASK,
                params={"task_id": exc.existing_task_id},
            )
            failures.append(
                BatchTaskResult(
                    resource_id=spec.unit_id or spec.resource_id,
                    task_id="",
                    status="failed",
                    error=problem.detail,
                    enqueue_problem=problem,
                    batch_unit_ids=spec.batch_unit_ids,
                )
            )
            failed_resource_ids.add(spec.resource_id)
            continue
        except AssetResourceBusy as exc:
            busy_error = busy_error or exc
            detail = translate_default(exc.key)
            failures.append(
                BatchTaskResult(
                    resource_id=spec.unit_id or spec.resource_id,
                    task_id="",
                    status="failed",
                    error=detail,
                    enqueue_problem=GenerationProblem(
                        code=exc.key,
                        detail=detail,
                        action=GenerationAction.WAIT_FOR_TASK,
                    ),
                    batch_unit_ids=spec.batch_unit_ids,
                )
            )
            failed_resource_ids.add(spec.resource_id)
            continue
        except Exception as exc:
            # 首项冲突可撤销空批次；已有回执时保留已提交项，余项按中断处理。
            if isinstance(exc, EditTimelineError) and not enqueued:
                raise
            non_busy_error = True
            failures.append(
                BatchTaskResult(
                    resource_id=spec.unit_id or spec.resource_id,
                    task_id="",
                    status="failed",
                    error=str(exc),
                    enqueue_interrupted=stop_on_failure,
                    batch_unit_ids=spec.batch_unit_ids,
                )
            )
            failed_resource_ids.add(spec.resource_id)
            if stop_on_failure:
                failures.extend(
                    BatchTaskResult(
                        resource_id=pending.unit_id or pending.resource_id,
                        task_id="",
                        status="failed",
                        error=f"batch enqueue stopped at '{spec.resource_id}'; this target was never queued",
                        enqueue_interrupted=True,
                        batch_unit_ids=pending.batch_unit_ids,
                    )
                    for pending in specs[index + 1 :]
                )
                break
            continue
        deduped = bool(enqueue_result.get("deduped"))
        task_ids[spec.resource_id] = enqueue_result["task_id"]
        enqueued.append(
            EnqueuedTask(
                resource_id=spec.resource_id,
                task_id=enqueue_result["task_id"],
                deduped=deduped,
                original_batch_id=enqueue_result.get("batch_id") if enqueue_result.get("candidate_group_id") else None,
                unit_id=spec.unit_id,
            )
        )
    if not enqueued and busy_error is not None and not non_busy_error:
        raise busy_error
    return enqueued, failures


async def batch_enqueue_only(
    *,
    project_name: str,
    specs: list[TaskSpec],
    require_worker: bool = True,
    user_id: str = DEFAULT_USER_ID,
    batch_id: str | None = None,
    queue: GenerationQueue | None = None,
    migration_checked: bool = False,
    known_batch_units: tuple[frozenset[str], frozenset[str]] | None = None,
) -> tuple[list[EnqueuedTask], list[BatchTaskResult]]:
    """Create the batch's tasks without waiting for their results.

    The entry that already admitted the batch as a whole uses this. Tasks
    created before an interruption keep running — they are complete, paid-for
    units — and the targets that never reached the queue come back as failures
    for the caller to report per ID.
    """

    return await _enqueue_sequentially(
        project_name=project_name,
        specs=specs,
        stop_on_failure=True,
        require_worker=require_worker,
        user_id=user_id,
        batch_id=batch_id,
        queue=queue,
        migration_checked=migration_checked,
        known_batch_units=known_batch_units,
    )


async def save_generation_batch_enqueue_problems(
    queue: GenerationQueue,
    *,
    project_name: str,
    batch_id: str,
    requested: GenerationBatchRequestSnapshot,
    failures: list[BatchTaskResult],
    user_id: str,
) -> None:
    enqueue_problems: dict[str, GenerationProblem] = {}
    for failure in failures:
        if failure.enqueue_problem is not None or failure.enqueue_interrupted:
            problem = failure.enqueue_problem or enqueue_problem(None, interrupted=True)
            for unit_id in dict.fromkeys((failure.resource_id, *failure.batch_unit_ids)):
                enqueue_problems[unit_id] = problem
    removed = {failure.resource_id for failure in failures if failure.status == "skipped"}
    if enqueue_problems or removed:
        remaining = []
        skipped = list(requested.skipped)
        for item in requested.requested:
            if item.unit_id in removed:
                skipped.append(GenerationSkippedItem(unit_id=item.unit_id, reason="no_longer_missing"))
            else:
                remaining.append(item)
        await queue.save_generation_batch_snapshot(
            project_name=project_name,
            batch_id=batch_id,
            requested=requested.model_copy(
                update={"enqueue_problems": enqueue_problems, "requested": remaining, "skipped": skipped}
            ),
            user_id=user_id,
        )


async def submit_generation_batch(
    *,
    project_name: str,
    operation: str,
    requested: GenerationBatchRequestSnapshot,
    blocked: list[GenerationBatchBlockedItem],
    specs: list[TaskSpec],
    source: str,
    user_id: str = DEFAULT_USER_ID,
    origin_session_id: str | None = None,
    origin_tool_call_id: str | None = None,
    origin_input_command: str | None = None,
    require_worker: bool = False,
    queue: GenerationQueue | None = None,
) -> tuple[GenerationBatchReadModel, list[EnqueuedTask], list[BatchTaskResult]]:
    """Persist one admission result, enqueue its members, mark submitted, and return the durable read model."""

    queue = queue or get_generation_queue()
    await queue.assert_project_migration_ok(project_name)
    batch_id = await queue.create_generation_batch(
        project_name=project_name,
        operation=operation,
        requested=requested,
        blocked=blocked,
        source=source,
        user_id=user_id,
        origin_session_id=origin_session_id,
        origin_tool_call_id=origin_tool_call_id,
        origin_input_command=origin_input_command,
    )
    try:
        # 即返的持久批次可等 Worker 上线。同步渲染在建批后、入队前检查，离线时清理空批次。
        if require_worker:
            await _require_worker_online(queue)
        enqueued, failures = await batch_enqueue_only(
            require_worker=False,
            project_name=project_name,
            specs=specs,
            user_id=user_id,
            batch_id=batch_id,
            queue=queue,
            migration_checked=True,
            known_batch_units=(
                frozenset(item.unit_id for item in requested.requested),
                frozenset(item.item.unit_id for item in blocked),
            ),
        )
        if enqueued and not failures and not origin_session_id and all(item.deduped for item in enqueued):
            owners = {item.original_batch_id for item in enqueued}
            if len(owners) == 1 and (owner := owners.pop()):
                original = await queue.get_generation_batch(project_name=project_name, batch_id=owner, user_id=user_id)
                if (
                    original.operation == operation
                    and not blocked
                    and not requested.skipped
                    and not original.skipped
                    and {m.unit_id for m in original.members} == {r.unit_id for r in requested.requested}
                ):
                    await queue.discard_duplicate_batch(project_name=project_name, batch_id=batch_id, user_id=user_id)
                    members = [m.model_copy(update={"deduped": True, "receipt": "existing"}) for m in original.members]
                    return original.model_copy(update={"members": members}), enqueued, failures
        await save_generation_batch_enqueue_problems(
            queue,
            project_name=project_name,
            batch_id=batch_id,
            requested=requested,
            failures=failures,
            user_id=user_id,
        )
        await queue.mark_generation_batch_submitted(
            project_name=project_name,
            batch_id=batch_id,
            user_id=user_id,
        )
        return (
            await queue.get_generation_batch(project_name=project_name, batch_id=batch_id, user_id=user_id),
            enqueued,
            failures,
        )
    except BaseException as failure:
        await cleanup_fresh_generation_batch(
            queue,
            project_name=project_name,
            batch_id=batch_id,
            user_id=user_id,
            failure=failure,
        )
        raise


async def batch_enqueue_and_wait(
    *,
    project_name: str,
    specs: list[TaskSpec],
    on_success: Callable[[BatchTaskResult], None] | None = None,
    on_failure: Callable[[BatchTaskResult], None] | None = None,
    stop_on_failure: bool = False,
    batch_id: str | None = None,
    queue: GenerationQueue | None = None,
    user_id: str = DEFAULT_USER_ID,
    on_enqueued: Callable[[], None] | None = None,
) -> tuple[list[BatchTaskResult], list[BatchTaskResult]]:
    """Async: enqueue sequentially, then gather-wait all tasks.

    Runs entirely within a single event loop, so all asyncpg connections
    are bound to the same loop — no cross-loop errors.

    ``stop_on_failure`` ends the sequential enqueue at the first spec that
    cannot be queued. Whatever it already created keeps running; the targets
    that never reached the queue come back among the failures as interrupted.

    ``on_enqueued`` runs after the enqueue phase and before any waiting; an empty
    ``specs`` returns without calling it.

    Returns ``(successes, failures)`` — two lists of ``BatchTaskResult``.
    """
    if not specs:
        return [], []
    enqueued, enqueue_failures = await _enqueue_sequentially(
        project_name=project_name,
        specs=specs,
        stop_on_failure=stop_on_failure,
        require_worker=True,
        user_id=user_id,
        batch_id=batch_id,
        queue=queue,
    )
    if on_enqueued is not None:
        on_enqueued()
    task_ids = {item.unit_id or item.resource_id: item.task_id for item in enqueued}

    enqueued_specs = [spec for spec in specs if (spec.unit_id or spec.resource_id) in task_ids]

    async def _wait_one(spec: TaskSpec) -> BatchTaskResult:
        unit_id = spec.unit_id or spec.resource_id
        tid = task_ids[unit_id]
        try:
            task = await wait_for_task(tid, queue=queue)
            return _task_result_from_finished(task, unit_id, tid)
        except (TaskWaitTimeoutError, WorkerOfflineError) as exc:
            return BatchTaskResult(
                resource_id=unit_id,
                task_id=tid,
                status="interrupted",
                error=str(exc),
            )
        except Exception as exc:
            return BatchTaskResult(
                resource_id=unit_id,
                task_id=tid,
                status="failed",
                error=str(exc),
            )

    results = await asyncio.gather(*[_wait_one(s) for s in enqueued_specs])

    successes: list[BatchTaskResult] = []
    failures: list[BatchTaskResult] = []
    for br in results:
        if br.status == "succeeded":
            successes.append(br)
            if on_success:
                on_success(br)
        else:
            failures.append(br)
            if on_failure:
                on_failure(br)

    for br in enqueue_failures:
        failures.append(br)
        if on_failure:
            on_failure(br)

    return successes, failures
