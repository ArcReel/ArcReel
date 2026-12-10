"""后台队列文本任务统一执行入口（由 generation_tasks 调度）。"""

import asyncio
import functools
from collections.abc import Callable
from dataclasses import asdict, is_dataclass
from typing import Any

from pydantic import BaseModel

from lib.episode.episode_planner import EpisodePlanner
from lib.generation.generation_result import QueuedGenerationError
from lib.infra.data_root_layout import DataRootLayout
from lib.project.project_manager import ProjectManager
from server.services.episodes.planning import (
    PlanEpisodesRequest,
    PlanningChain,
    clear_stopped_planning_window,
    execute_plan_episodes,
    execute_replan_window,
    planning_gap,
)
from server.services.episodes.text_task_queue import (
    TEXT_BATCH_SERVICES,
    TEXT_DRAMA_SCRIPT_PLAN,
    TEXT_EPISODE_PLAN,
    TEXT_EPISODE_SCRIPT,
    TEXT_NARRATION_SCRIPT_PLAN,
    TEXT_REFERENCE_SCRIPT_PLAN,
    execute_text_handler,
    queued_generation_problem,
)
from server.services.runtime import ProjectScope, Services, ToolRequest
from server.text_generation import (
    ReferenceAuthoringResult,
    TextGenerationRequest,
    TextGenerationResult,
    generate_drama_script_plan,
    generate_narration_script_plan,
    generate_reference_script_plan,
)
from server.text_generation import (
    generate_episode_script as generate_episode_script_handler,
)


def _text_result_payload(value: TextGenerationResult) -> dict[str, Any]:
    """任务结果里的文本回执：``warnings``、``new_assets`` 与 ``no_pending_authoring`` 只在非空时写入，读侧按 ``result.warnings`` 渲染。"""
    payload: dict[str, Any] = {"message": value.message}
    if value.warnings:
        payload["warnings"] = list(value.warnings)
    if value.new_assets:
        payload["new_assets"] = list(value.new_assets)
    if isinstance(value, ReferenceAuthoringResult):
        payload.update(outcome=value.outcome, written_ids=value.written_ids, failed_units=value.failed_units)
    if value.blocking_issues:
        payload["blocking_issues"] = value.blocking_issues
    if value.no_pending_authoring:
        payload["no_pending_authoring"] = True
    return payload


async def execute_queued_text_task(
    task: dict[str, Any],
    *,
    planner_cls: type[EpisodePlanner] = EpisodePlanner,
    services: Services | None = None,
    before_script_plan_register: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Execute one durable text task through the same host-independent handlers.

    ``services`` 缺省时按当前配置解析（全局生成队列）；嵌入式宿主登记过的任务沿用提交方的协作者。
    """
    payload = task.get("payload") or {}
    batch_id = task.get("batch_id")
    registered = TEXT_BATCH_SERVICES.pop(batch_id, None) if isinstance(batch_id, str) and batch_id else None
    if registered is not None:
        scope, services = registered
    else:
        scope = ProjectScope(project_name=str(task["project_name"]), data_root=DataRootLayout.current().root)
        services = services or Services.defaults(await asyncio.to_thread(ProjectManager, scope.data_root))
    task_type = task["task_type"]
    if task_type == TEXT_EPISODE_PLAN and isinstance(payload.get("replan"), str):
        outcome = await execute_replan_window(
            str(payload["replan"]),
            payload.get("instructions"),
            scope,
            services,
            planner_cls=planner_cls,
            chain=PlanningChain(task=task, services=services),
        )
    elif task_type == TEXT_EPISODE_PLAN:
        try:
            outcome = await execute_plan_episodes(
                ToolRequest(PlanEpisodesRequest(instructions=payload.get("instructions"))),
                scope,
                services,
                planner_cls=planner_cls,
                chain=PlanningChain(task=task, services=services) if payload.get("continue_to_end") else None,
                gap=planning_gap(payload.get("gap")),
            )
        finally:
            clear_stopped_planning_window(str(task["task_id"]))
    else:
        request = TextGenerationRequest(
            episode=payload["episode"],
            source=payload.get("source"),
            instructions=payload.get("instructions"),
            dry_run=bool(payload.get("dry_run")),
            entry_ids=tuple(payload.get("entry_ids") or ()),
            rewrite=bool(payload.get("rewrite")),
            overwrite_revision=payload.get("overwrite_revision"),
            regenerate=bool(payload.get("regenerate")),
        )
        handlers = {
            TEXT_EPISODE_SCRIPT: ("generate_episode_script", generate_episode_script_handler),
            TEXT_DRAMA_SCRIPT_PLAN: ("generate_script_plan", generate_drama_script_plan),
            TEXT_NARRATION_SCRIPT_PLAN: ("generate_script_plan", generate_narration_script_plan),
            TEXT_REFERENCE_SCRIPT_PLAN: ("generate_script_plan", generate_reference_script_plan),
        }
        try:
            operation, handler = handlers[task_type]
        except KeyError as exc:
            raise ValueError(f"unsupported text task_type: {task_type}") from exc
        if before_script_plan_register is not None and task_type in {
            TEXT_DRAMA_SCRIPT_PLAN,
            TEXT_NARRATION_SCRIPT_PLAN,
            TEXT_REFERENCE_SCRIPT_PLAN,
        }:
            handler = functools.partial(handler, before_register=before_script_plan_register)
        outcome = await execute_text_handler(operation, handler, request, scope, services)
    if outcome.problem is not None:
        raise QueuedGenerationError(queued_generation_problem(outcome.problem))
    value = outcome.value
    if isinstance(value, TextGenerationResult):
        return _text_result_payload(value)
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    raise RuntimeError("text task returned no result")


__all__ = ["execute_queued_text_task"]
