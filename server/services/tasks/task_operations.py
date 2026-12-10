"""项目任务查询、取消、下载接续与项目费用统计服务。"""

import asyncio
import logging
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

from lib.db.repositories.display_names import build_display_names
from lib.db.repositories.task_repo import TaskNotCancellableError
from lib.db.repositories.usage_repo import UsageCursor, UsageCursorError, UsageFilters, UsageRepository
from lib.generation.generation_worker import WorkerStoppingError
from lib.generation.task_failure import parse_failure
from lib.i18n import DEFAULT_LOCALE
from lib.i18n import _ as i18n_message
from lib.infra.api_errors import ApiError
from lib.infra.async_thread import run_sync_transaction
from server.services.admission.cost_estimation import CostEstimationService
from server.services.project.episode_item_refs import with_episode_item_refs
from server.services.runtime import (
    CallerContext,
    NoArguments,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolProblem,
    ToolRequest,
)
from server.services.system.display_names import load_display_names_or_builtin
from server.services.system.usage_filters import multi, utc_instant
from server.services.tasks.task_localization import localize_task

logger = logging.getLogger(__name__)


def _zh(key: str, **kwargs: Any) -> str:
    return i18n_message(key, "zh", **kwargs)


class RetryTaskDownloadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    task_id: str = Field(
        min_length=1, description="下载中断的任务 ID（须属于当前项目且失败码为 artifact_download_failed）"
    )


class RetryTaskDownloadResult(BaseModel):
    task_id: str
    project_name: str
    status: str
    task_type: str | None = None
    resource_type: str | None = None
    resource_id: str | None = None
    provider_id: str | None = None
    provider_job_id: str | None = None
    batch_id: str | None = None


def _is_retry_download_eligible(task: Mapping[str, Any]) -> bool:
    """与 TaskRepository.retry_artifact_download 同口径的资格预检。"""
    if str(task.get("status") or "") != "failed":
        return False
    parsed = parse_failure(str(task.get("error_message") or ""))
    return (
        parsed is not None
        and parsed[0] == "artifact_download_failed"
        and bool(task.get("provider_job_id"))
        and bool(task.get("provider_id"))
    )


def _retry_download_ineligible_problem(task: Mapping[str, Any], task_id: str) -> ToolProblem:
    status = str(task.get("status") or "")
    if status == "succeeded":
        return ToolProblem(
            "task_retry_download_unavailable",
            f"任务「{task_id}」已完成，无需接续下载；请调用 get_workflow_plan 刷新最新产物状态",
            action="refresh_workflow_plan",
            params={"task_id": task_id, "status": status},
        )
    if status in {"queued", "running"}:
        return ToolProblem(
            "task_retry_download_unavailable",
            f"任务「{task_id}」当前为 {status}，正在排队或执行中；请等待完成后刷新状态，勿重复触发",
            action="wait_for_task",
            params={"task_id": task_id, "status": status},
        )
    parsed = parse_failure(str(task.get("error_message") or ""))
    failure_code = parsed[0] if parsed is not None else None
    return ToolProblem(
        "task_retry_download_unavailable",
        (
            f"任务「{task_id}」不满足接续下载条件（当前 status={status}、failure_code={failure_code or '无'}；"
            "仅支持 failed 且失败码为 artifact_download_failed 并保留供应商远端句柄的任务）。"
            "本工具严禁新建付费生成，请先核对失败原因再决定是否重新发起生成"
        ),
        action="inspect_task_failure",
        params={"task_id": task_id, "status": status, "failure_code": failure_code},
    )


async def retry_task_download(
    request: ToolRequest[RetryTaskDownloadRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[RetryTaskDownloadResult]:
    """接续下载供应商侧已完成但未落盘的任务产物；严禁新建付费生成，严格校验任务归属当前项目。"""
    task_id = request.value.task_id
    try:
        task = await services.queue.get_task(task_id)
        if task is None or task.get("project_name") != scope.project_name:
            return ToolOutcome(
                problem=ToolProblem(
                    "task_not_found",
                    f"任务「{task_id}」不存在或不属于当前项目「{scope.project_name}」；"
                    "请先从 get_workflow_plan 或 get_generation_batch 核对 task_id",
                    action="check_task_id",
                    params={"task_id": task_id},
                )
            )
        if not _is_retry_download_eligible(task):
            return ToolOutcome(problem=_retry_download_ineligible_problem(task, task_id))
        worker = services.generation_worker()
        if worker is None:
            return ToolOutcome(
                problem=ToolProblem(
                    "task_retry_download_unavailable",
                    "后台下载服务未运行，当前无法接续下载；请确认服务端生成 worker 已启动后重试",
                    action="check_worker_status",
                    params={"task_id": task_id},
                )
            )
        try:
            retried = await worker.retry_artifact_download(task_id)
        except WorkerStoppingError:
            return ToolOutcome(
                problem=ToolProblem(
                    "task_retry_download_server_stopping",
                    "服务端正在关停，暂不可接续下载；服务重启后可重试本工具",
                    action="retry_after_restart",
                    params={"task_id": task_id},
                )
            )
        except ValueError:
            latest = await services.queue.get_task(task_id)
            return ToolOutcome(problem=_retry_download_ineligible_problem(latest or task, task_id))
        return ToolOutcome(
            value=RetryTaskDownloadResult(
                task_id=str(retried["task_id"]),
                project_name=str(retried["project_name"]),
                status=str(retried["status"]),
                task_type=retried.get("task_type"),
                resource_type=retried.get("resource_type"),
                resource_id=retried.get("resource_id"),
                provider_id=retried.get("provider_id"),
                provider_job_id=retried.get("provider_job_id"),
                batch_id=retried.get("batch_id"),
            )
        )
    except Exception as exc:
        return ToolOutcome(problem=ToolProblem("internal_error", f"retry_task_download 失败: {exc}"))


def retry_task_download_summary(result: RetryTaskDownloadResult) -> str:
    target = (
        f"{result.resource_type}/{result.resource_id}"
        if result.resource_type and result.resource_id
        else result.task_id
    )
    return (
        f"✅ 已提交任务 {result.task_id}（{target}）接续下载（未新建付费生成）；请稍后刷新 get_workflow_plan 确认落盘"
    )


class ActiveTasksResult(BaseModel):
    items: list[dict[str, Any]]
    truncated: bool = False


class CancelTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    task_id: str = Field(min_length=1, description="要取消的单个排队任务 ID（必须归属当前项目）")

    @field_validator("task_id")
    @classmethod
    def _strip_task_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("task_id 不能为空")
        return cleaned


class CancelTaskResult(BaseModel):
    task_id: str
    cancelled: list[dict[str, Any]]
    skipped_terminal: list[dict[str, Any]]


ProjectCostView = Literal["estimate", "usage"]


class ProjectCostRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    view: ProjectCostView = Field(
        default="estimate",
        description="查询视图：estimate 项目费用估算与实际汇总（默认）；usage 项目调用与计费明细分页",
    )
    usage_view: Literal["generation", "agent"] | SkipJsonSchema[None] = Field(
        default=None,
        description="仅 view=usage 可选：generation（生成调用，默认）或 agent（Agent 会话调用）",
    )
    provider: str | SkipJsonSchema[None] = Field(default=None, description="仅 view=usage 可选：供应商 ID，逗号分隔")
    model: str | SkipJsonSchema[None] = Field(default=None, description="仅 view=usage 可选：模型 ID，逗号分隔")
    media_type: str | SkipJsonSchema[None] = Field(
        default=None, description="仅 view=usage 可选：媒体类型（image/video/text/audio），逗号分隔"
    )
    status: str | SkipJsonSchema[None] = Field(default=None, description="仅 view=usage 可选：调用状态，逗号分隔")
    segment_id: str | SkipJsonSchema[None] = Field(default=None, description="仅 view=usage 可选：分镜 ID，逗号分隔")
    since: str | SkipJsonSchema[None] = Field(
        default=None, description="仅 view=usage 可选：起始时间（含，ISO 8601，无时区按 UTC）"
    )
    until: str | SkipJsonSchema[None] = Field(
        default=None, description="仅 view=usage 可选：结束时间（不含，ISO 8601，无时区按 UTC）"
    )
    limit: int | SkipJsonSchema[None] = Field(
        default=None, ge=1, le=200, description="仅 view=usage 可选：每页条数（1-200，默认 20）"
    )
    cursor: str | SkipJsonSchema[None] = Field(default=None, description="仅 view=usage 可选：上一页返回的 next_cursor")

    @model_validator(mode="after")
    def _validate_view_fields(self) -> Self:
        if self.view == "estimate" and any(
            field is not None
            for field in (
                self.usage_view,
                self.provider,
                self.model,
                self.media_type,
                self.status,
                self.segment_id,
                self.since,
                self.until,
                self.limit,
                self.cursor,
            )
        ):
            raise ValueError("view='estimate' 不接受 usage 筛选参数")
        return self


class ProjectCostResult(BaseModel):
    view: ProjectCostView
    estimate: dict[str, Any] | None = None
    usage: dict[str, Any] | None = None


async def _localize_project_tasks(tasks: list[dict[str, Any]], services: Services) -> list[dict[str, Any]]:
    try:
        async with services.sessions() as session:
            names = await load_display_names_or_builtin(session, DEFAULT_LOCALE)
    except Exception:
        logger.warning("加载任务显示名目录失败，回退至内置名称", exc_info=True)
        names = build_display_names(DEFAULT_LOCALE, custom_providers={}, custom_models={})
    localized = [localize_task(task, _zh, names) for task in tasks]
    return await asyncio.to_thread(
        with_episode_item_refs,
        localized,
        id_field="resource_id",
        ref_field="resource_ref",
        projects=services.projects,
        translate=_zh,
    )


async def list_active_tasks(
    _request: ToolRequest[NoArguments],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[ActiveTasksResult]:
    """查询当前项目排队与执行中的活跃任务。"""
    try:
        worker = services.generation_worker()
        worker_queue = getattr(worker, "queue", None) if worker is not None else None
        queue = worker_queue if worker_queue is not None else services.queue
        items, truncated = await queue.get_active_snapshot(project_name=scope.project_name)
        text_progress = getattr(worker, "text_progress", None) if worker is not None else None
        if isinstance(text_progress, dict):
            for row in items:
                if row.get("status") == "running" and (progress := text_progress.get(row["task_id"])):
                    row["progress"] = progress
        localized = await _localize_project_tasks(items, services)
        return ToolOutcome(value=ActiveTasksResult(items=localized, truncated=truncated))
    except Exception as exc:
        return ToolOutcome(problem=ToolProblem("internal_error", f"list_active_tasks 失败: {exc}"))


def list_active_tasks_summary(result: ActiveTasksResult) -> str:
    if not result.items:
        return "当前项目没有活跃任务。"
    running = sum(1 for item in result.items if item.get("status") == "running")
    queued = sum(1 for item in result.items if item.get("status") == "queued")
    suffix = "（列表已截断）" if result.truncated else ""
    return f"当前项目共 {len(result.items)} 条活跃任务（执行中 {running}、排队中 {queued}）{suffix}。"


async def cancel_task(
    request: ToolRequest[CancelTaskRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[CancelTaskResult]:
    """取消归属当前项目的单个排队任务；拒绝跨项目任务 ID 与运行中任务。"""
    task_id = request.value.task_id
    try:
        task = await services.queue.get_task(task_id)
        if task is None or task.get("project_name") != scope.project_name:
            return ToolOutcome(
                problem=ToolProblem(
                    "task_not_found",
                    f"任务「{task_id}」不存在或不属于当前项目「{scope.project_name}」；"
                    "请先用 list_active_tasks 或 get_generation_batch 核对 task_id",
                    action="check_task_id",
                    params={"task_id": task_id},
                )
            )
        try:
            result = await services.queue.cancel_task(task_id)
        except TaskNotCancellableError:
            return ToolOutcome(
                problem=ToolProblem(
                    "task_running_not_cancellable",
                    _zh("task_running_not_cancellable", id=task_id),
                    action="wait_for_running_task",
                    params={"task_id": task_id},
                )
            )
        except ValueError:
            return ToolOutcome(
                problem=ToolProblem(
                    "task_not_found",
                    f"任务「{task_id}」不存在或已不可取消",
                    action="check_task_id",
                    params={"task_id": task_id},
                )
            )
        cancelled = await _localize_project_tasks(result.get("cancelled", []), services)
        skipped_terminal = await _localize_project_tasks(result.get("skipped_terminal", []), services)
        return ToolOutcome(
            value=CancelTaskResult(
                task_id=task_id,
                cancelled=cancelled,
                skipped_terminal=skipped_terminal,
            )
        )
    except Exception as exc:
        return ToolOutcome(problem=ToolProblem("internal_error", f"cancel_task 失败: {exc}"))


def cancel_task_summary(result: CancelTaskResult) -> str:
    return f"已取消 {len(result.cancelled)} 条排队任务，跳过已终结 {len(result.skipped_terminal)} 条。"


def _parse_iso_datetime(value: str | None) -> datetime | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = f"{cleaned[:-1]}+00:00"
    try:
        return datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(f"时间格式无效（需 ISO 8601）：{value!r}") from exc


async def get_project_cost(
    request: ToolRequest[ProjectCostRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[ProjectCostResult]:
    """查询当前项目费用估算与使用记录（只读，严格限定在当前项目内）。"""
    value = request.value
    try:
        if value.view == "estimate":

            def _load() -> tuple[dict[str, Any], dict[str, dict[str, Any]], Path]:
                if not services.projects.project_exists(scope.project_name):
                    raise FileNotFoundError(scope.project_name)
                project_data = services.projects.load_project(scope.project_name)
                scripts: dict[str, dict[str, Any]] = {}
                for ep in project_data.get("episodes", []):
                    script_file = ep.get("script_file", "")
                    if script_file:
                        try:
                            scripts[script_file] = services.projects.load_script_readonly(
                                scope.project_name, script_file
                            )
                        except FileNotFoundError:
                            continue
                return project_data, scripts, services.projects.get_project_path(scope.project_name)

            project_data, scripts, project_path = await run_sync_transaction(_load)
            service = CostEstimationService(
                services.capabilities,
                services.sessions,
                project_path=project_path,
            )
            estimate = await service.compute(project_data, scripts, project_name=scope.project_name)
            return ToolOutcome(value=ProjectCostResult(view="estimate", estimate=dict(estimate)))

        try:
            decoded_cursor = UsageCursor.decode(value.cursor) if value.cursor else None
        except UsageCursorError:
            return ToolOutcome(problem=ToolProblem("invalid_request", _zh("usage_cursor_invalid")))

        since_dt = utc_instant(_parse_iso_datetime(value.since))
        until_dt = utc_instant(_parse_iso_datetime(value.until))
        usage_view = value.usage_view or "generation"

        async with services.sessions() as session:
            page = await UsageRepository(session).list_records(
                filters=UsageFilters(
                    project_name=scope.project_name,
                    providers=multi(value.provider),
                    models=multi(value.model),
                    media_types=multi(value.media_type),
                    since=since_dt,
                    until=until_dt,
                    agent=(usage_view == "agent"),
                ),
                statuses=multi(value.status),
                segment_ids=multi(value.segment_id),
                limit=value.limit or 20,
                cursor=decoded_cursor,
            )
        items = await asyncio.to_thread(
            with_episode_item_refs,
            page["items"],
            id_field="segment_id",
            ref_field="segment_ref",
            projects=services.projects,
            translate=_zh,
        )
        return ToolOutcome(
            value=ProjectCostResult(
                view="usage",
                usage={
                    "items": items,
                    "next_cursor": page.get("next_cursor"),
                    "total": page.get("total", len(items)),
                },
            )
        )
    except FileNotFoundError as exc:
        return ToolOutcome(problem=ToolProblem("project_not_found", f"项目未找到: {exc}"))
    except (ValueError, ApiError) as exc:
        detail = _zh(exc.key, **exc.params) if isinstance(exc, ApiError) else str(exc)
        return ToolOutcome(problem=ToolProblem("invalid_request", detail))
    except Exception as exc:
        return ToolOutcome(problem=ToolProblem("internal_error", f"get_project_cost 失败: {exc}"))


def get_project_cost_summary(result: ProjectCostResult) -> str:
    if result.view == "estimate":
        return "已获取当前项目费用估算与实际消费汇总。"
    usage = result.usage or {}
    items = usage.get("items", [])
    total = usage.get("total", len(items))
    return f"已查询项目使用记录：本页 {len(items)} 条（共 {total} 条）。"


__all__ = [
    "ActiveTasksResult",
    "CancelTaskRequest",
    "CancelTaskResult",
    "ProjectCostRequest",
    "ProjectCostResult",
    "ProjectCostView",
    "RetryTaskDownloadRequest",
    "RetryTaskDownloadResult",
    "cancel_task",
    "cancel_task_summary",
    "get_project_cost",
    "get_project_cost_summary",
    "list_active_tasks",
    "list_active_tasks_summary",
    "retry_task_download",
    "retry_task_download_summary",
]
