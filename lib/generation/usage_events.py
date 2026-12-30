"""Usage events from committed queue transitions."""

import asyncio
from collections.abc import Mapping, Sequence
from contextlib import suppress
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from lib.db.base import as_utc
from lib.db.models.task import BatchTask, GenerationBatch
from lib.generation.failure_facts import observe_failure
from lib.generation.generation_result import GenerationProblemCode, decode_generation_problem
from lib.i18n import MESSAGES
from lib.project.sample import is_onboarding_sample_project
from lib.telemetry.client import FailureFacts, telemetry

if TYPE_CHECKING:
    from lib.project.project_manager import ProjectManager

resuming_task = ContextVar[str | None]("resuming_task", default=None)
failed_task_hint = ContextVar[tuple[str, FailureFacts] | None]("failed_task_hint", default=None)


async def record_batch(session: AsyncSession, batch_id: str, manager: ProjectManager | None = None) -> None:
    if not telemetry.enabled:
        return
    with suppress(Exception):
        batch = await session.get(GenerationBatch, batch_id)
        if batch is None:
            return
        submitted, last_index = (
            await session.execute(
                select(func.count(BatchTask.task_id), func.max(BatchTask.candidate_index)).where(
                    BatchTask.batch_id == batch_id, BatchTask.deduped.is_(False)
                )
            )
        ).one()
        requested = batch.requested_json
        problems = [(blocked["item"].get("problem") or {}) for blocked in batch.blocked_json]
        problems.extend(requested.get("enqueue_problems", {}).values())
        codes = list(dict.fromkeys(problem["code"] for problem in problems if problem.get("code")))
        storyboard_method = (
            "grid"
            if "grid" in batch.operation
            else ("single" if "storyboard" in batch.operation and "render" not in batch.operation else None)
        )
        telemetry.record(
            "batch_submitted",
            {
                "project_hash": telemetry.anon_ref(batch.project_name),
                "is_sample": await asyncio.to_thread(is_onboarding_sample_project, manager, batch.project_name)
                if batch.project_name
                else False,
                "operation": batch.operation,
                "source": batch.source,
                "storyboard_method": storyboard_method,
                "submitted_count": submitted,
                "blocked_count": len(problems),
                "skipped_count": len(requested.get("skipped", [])),
                "blocked_codes": codes[:10],
                "candidate_count": (last_index or 0) + 1,
            },
        )


async def record_terminal_tasks(tasks: Sequence[Mapping[str, Any]], manager: ProjectManager | None) -> None:
    samples: dict[str, bool] = {}
    for task in tasks:
        with suppress(Exception):
            name = task.get("project_name")
            if name and name not in samples:
                samples[name] = await asyncio.to_thread(is_onboarding_sample_project, manager, name)
            record_task(task, is_sample=samples[name] if name else False)


def record_task(task: Mapping[str, Any], *, is_sample: bool = False) -> None:
    with suppress(Exception):
        payload = task["payload_json"] if isinstance(task.get("payload_json"), dict) else {}
        identity = payload.get("_request_identity")
        checkpoint = task.get("execution_checkpoint_json") or {}
        model = checkpoint.get("provider_model_id") if isinstance(checkpoint, dict) else None
        if not model and isinstance(identity, list) and len(identity) >= 2:
            model = identity[1]
        spec = payload.get("spec")
        if not model and isinstance(spec, dict) and isinstance(spec.get("model"), str):
            model = spec["model"].partition("/")[2]
        model = model or payload.get("model_id") or payload.get("model")
        model = model if isinstance(model, str) else ""
        provider = task.get("provider_id") or ""
        default_kind = (
            "custom" if provider.startswith("custom-") else "builtin" if provider and provider != "render" else None
        )
        endpoint, slug, modified = telemetry.endpoints.get((provider, model), (default_kind, None, None))
        failure = None
        if task.get("status") == "failed":
            hint = failed_task_hint.get()
            problem = decode_generation_problem(task.get("error_message"))
            problem_code = None
            if problem and (problem.code in GenerationProblemCode or problem.code in MESSAGES["en"]):
                problem_code = problem.code
            failure = observe_failure(
                None,
                message=task.get("error_message"),
                problem_code=problem_code,
                submitted=bool(task.get("has_provider_job")),
                hint=hint[1] if hint and hint[0] == task.get("task_id") else None,
            )
        code = failure.failure_code if failure else None
        started_raw = task.get("started_at")
        finished_raw = task.get("finished_at")
        queued_raw = task.get("queued_at")
        started = as_utc(started_raw) if started_raw else None
        duration = round((as_utc(finished_raw) - started).total_seconds() * 1000) if started and finished_raw else None
        project_hash = telemetry.anon_ref(task.get("project_name"))
        task_type = task.get("task_type")
        status = task.get("status")
        telemetry.record(
            "task_finished",
            {
                "is_sample": is_sample,
                "project_hash": project_hash,
                "target_hash": telemetry.anon_ref(task.get("resource_id")),
                "candidate_group_hash": telemetry.anon_ref(task.get("candidate_group_id")),
                "task_type": task_type,
                "media_type": task.get("media_type"),
                "source": task.get("source"),
                "status": status,
                "provider_host": telemetry.provider_host(provider, task.get("submitted_base_url")),
                "endpoint_kind": endpoint,
                "market_slug": slug,
                "is_market_modified": modified,
                **telemetry.model_properties(model),
                **(failure.properties() if failure else {"failure_code": None}),
                "duration_ms": duration,
                "queue_wait_ms": (
                    round((started - as_utc(queued_raw)).total_seconds() * 1000) if started and queued_raw else None
                ),
                "resumed": resuming_task.get() == task.get("task_id"),
            },
        )
        kind = {
            "render_final_cut": "final_cut",
            "render_jianying_draft": "jianying_draft",
            "render_storyboard_export": payload.get("format"),
        }.get(str(task_type))
        if kind:
            result = task["result_json"] if isinstance(task.get("result_json"), dict) else {}
            raw_sec = (
                ((result.get("final_cut") or {}).get("acceptance") or {}).get("expected_duration")
                if task_type == "render_final_cut"
                else (result.get("jianying_draft") or {}).get("duration")
                if task_type == "render_jianying_draft"
                else None
            )
            timeline_sec = (
                round(float(raw_sec), 2) if isinstance(raw_sec, int | float) and not isinstance(raw_sec, bool) else None
            )
            telemetry.record(
                "delivery_completed",
                {
                    "is_sample": is_sample,
                    "project_hash": project_hash,
                    "kind": kind,
                    "step": "rendered",
                    "source": task.get("source") or "unknown",
                    "ok": status == "succeeded",
                    "failure_code": code,
                    "timeline_sec": timeline_sec,
                    "render_ms": duration,
                },
            )
