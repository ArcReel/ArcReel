"""后台队列文本任务统一执行入口（由 generation_tasks 调度）。"""

import asyncio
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
    planning_gap,
)
from server.services.episodes.text_task_queue import (
    TEXT_BATCH_SERVICES,
    TEXT_EPISODE_PLAN,
    queued_generation_problem,
)
from server.services.runtime import ProjectScope, Services, ToolRequest


async def execute_queued_text_task(
    task: dict[str, Any],
    *,
    planner_cls: type[EpisodePlanner] = EpisodePlanner,
    services: Services | None = None,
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
    if task_type != TEXT_EPISODE_PLAN or "replan" in payload:
        raise ValueError(f"unsupported text task_type: {task_type}")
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
    if outcome.problem is not None:
        raise QueuedGenerationError(queued_generation_problem(outcome.problem))
    value = outcome.value
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    raise RuntimeError("text task returned no result")


__all__ = ["execute_queued_text_task"]
