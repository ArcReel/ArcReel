"""后台队列文本任务统一执行入口（由 generation_tasks 调度）。"""

import asyncio
from dataclasses import asdict, is_dataclass
from typing import Any

from pydantic import BaseModel

from lib.episode.episode_planner import EpisodePlanner
from lib.generation.generation_queue import TaskType
from lib.generation.generation_result import QueuedGenerationError
from lib.infra.data_root_layout import DataRootLayout
from lib.project.project_manager import ProjectManager
from server.services.episodes.planning import (
    PlanEpisodesRequest,
    PlanningChain,
    clear_stopped_planning_window,
    execute_plan_episodes,
)
from server.services.episodes.text_task_queue import (
    TEXT_EPISODE_PLAN,
    queued_generation_problem,
)
from server.services.episodes.writing import execute_writing
from server.services.runtime import ProjectScope, Services, ToolRequest

# 写稿按镜提交并保存断点，只有这类流可以在执行期间停止。由 worker 完成终态写入，
# 等待中的脚本事务仍会完成；绝不能先把任务标为已取消，再让旧流继续写入。
_active_writers: dict[tuple[str, str], asyncio.Task[Any]] = {}


async def stop_script_writer(project_name: str, task_id: str) -> bool:
    writer = _active_writers.get((project_name, task_id))
    if writer is None or writer is asyncio.current_task():
        return False
    if not writer.cancelling():
        writer.cancel()
    await asyncio.wait({writer})
    return writer.cancelled()


async def execute_queued_text_task(
    task: dict[str, Any],
    *,
    planner_cls: type[EpisodePlanner] = EpisodePlanner,
    services: Services | None = None,
) -> dict[str, Any]:
    """任务只依赖持久化请求和执行时的数据根，不需要提交进程继续在线。"""
    payload = task.get("payload") or {}
    if services is None:
        root = await asyncio.to_thread(DataRootLayout.current)
        services = await asyncio.to_thread(lambda: Services.defaults(ProjectManager(root.root)))
    scope = ProjectScope(project_name=str(task["project_name"]), data_root=services.projects.data_root)
    task_type = task["task_type"]
    if task_type == TaskType.TEXT_SCRIPT_WRITING:
        key = (scope.project_name, task["task_id"])
        writer = asyncio.current_task()
        assert writer is not None
        _active_writers[key] = writer
        try:
            outcome = await execute_writing(task, scope, services)
        finally:
            _active_writers.pop(key, None)
    elif task_type == TEXT_EPISODE_PLAN and "replan" not in payload and "gap" not in payload:
        try:
            outcome = await execute_plan_episodes(
                ToolRequest(PlanEpisodesRequest(instructions=payload.get("instructions"))),
                scope,
                services,
                planner_cls=planner_cls,
                chain=PlanningChain(task=task, services=services) if payload.get("continue_to_end") else None,
            )
        finally:
            clear_stopped_planning_window(str(task["task_id"]))
    else:
        raise ValueError(f"unsupported text task_type: {task_type}")
    if outcome.problem is not None:
        raise QueuedGenerationError(queued_generation_problem(outcome.problem))
    value = outcome.value
    if isinstance(value, dict):
        return value
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    raise RuntimeError("text task returned no result")


__all__ = ["execute_queued_text_task", "stop_script_writer"]
