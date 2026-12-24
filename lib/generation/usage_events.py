"""Usage events from committed queue transitions."""

from collections.abc import Mapping
from contextlib import suppress
from contextvars import ContextVar
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from lib.db.base import as_utc
from lib.db.models.task import BatchTask, GenerationBatch
from lib.generation.task_failure import (
    CAPABILITY_FAILURE_CODES,
    GENERATION_INPUT_FAILURE_CODES,
    REFERENCE_PROJECTION_FAILURE_CODES,
    VIDEO_REQUEST_FACTS_FAILURE_CODES,
    parse_failure,
)
from lib.telemetry.client import telemetry
from lib.telemetry.normalize import TaskFailure, normalize_model_id

resuming_task = ContextVar[str | None]("resuming_task", default=None)
failed_task_hint = ContextVar[tuple[str, TaskFailure] | None]("failed_task_hint", default=None)

_PREFLIGHT_CODES = (
    CAPABILITY_FAILURE_CODES
    | GENERATION_INPUT_FAILURE_CODES
    | REFERENCE_PROJECTION_FAILURE_CODES
    | VIDEO_REQUEST_FACTS_FAILURE_CODES
)


def _task_failure(task: Mapping[str, Any]) -> TaskFailure:
    hint = failed_task_hint.get()
    fallback = hint[1] if hint and hint[0] == task.get("task_id") else TaskFailure()
    parsed = parse_failure(task.get("error_message"))
    code = parsed[0] if parsed else fallback.code
    status = fallback.http_status
    if parsed and code == "provider_rejected" and status is None:
        raw = parsed[1].get("status")
        if type(raw) is int and 100 <= raw <= 599:
            status = raw

    stage = fallback.stage
    if code in _PREFLIGHT_CODES or code.endswith("_default_model_not_set"):
        stage = "preflight"
    elif code == "artifact_download_failed":
        stage = "download"
    elif code in {"declarative_response_extract_failed", "image_output_missing", "comfyui_output_missing"}:
        stage = "parse"
    elif code in {"comfyui_execution_error", "comfyui_job_lost", "comfyui_interrupted", "resume_expired_detail"}:
        stage = "poll"
    elif code in {"submit_ambiguous", "submit_gateway_ambiguous", "comfyui_node_errors"}:
        stage = "submit"
    elif stage is None and (code == "provider_rejected" or fallback.code != "internal_error"):
        stage = "poll" if task.get("has_provider_job") else "submit"
    return TaskFailure(code, status, stage or "unknown")


async def record_batch(session: AsyncSession, batch_id: str) -> None:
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


def record_task(task: Mapping[str, Any]) -> None:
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
        model_id, known = normalize_model_id(model)
        default_kind = (
            "custom" if provider.startswith("custom-") else "builtin" if provider and provider != "render" else None
        )
        endpoint, slug, modified = telemetry.endpoints.get((provider, model), (default_kind, None, None))
        failure = _task_failure(task) if task.get("status") == "failed" else None
        code = failure.code if failure else None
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
                "model_id": model_id,
                "model_known": known,
                "failure_code": code,
                "failure_stage": failure.stage if failure else None,
                "http_status": failure.http_status if failure else None,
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
                    "project_hash": project_hash,
                    "kind": kind,
                    "step": "rendered",
                    "ok": status == "succeeded",
                    "failure_code": code,
                    "timeline_sec": timeline_sec,
                    "render_ms": duration,
                },
            )
