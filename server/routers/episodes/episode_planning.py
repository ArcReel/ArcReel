"""AI 分集规划的 Web 入口。

从上次切分位置逐窗规划到整本源文结尾，每一窗是一个排队的文本任务。提交后立即返回首窗的
生成批次，进度经任务事件与项目快照呈现。附加指令随任务传递，不写进项目。
"""

import asyncio
import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field

from lib.infra.api_errors import ConflictError, UnprocessableError
from lib.project.project_manager import get_project_manager
from lib.project.project_migration_failure import MIGRATION_FAILURE_CODE
from server.http.auth import CurrentUser
from server.http.i18n import Translator
from server.services.episodes.planning import (
    MAX_INSTRUCTIONS_LEN,
    PlanEpisodesRequest,
    start_episode_planning,
    stop_episode_planning,
)
from server.services.episodes.writing import RedoScriptRequest, WriteScriptRequest, write_script
from server.services.runtime import CallerContext, ProjectScope, Services, ToolProblem, ToolRequest, json_value
from server.services.tasks.text_tasks import stop_script_writer

logger = logging.getLogger(__name__)

router = APIRouter()


class EpisodePlanningRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instructions: Annotated[str, Field(max_length=MAX_INSTRUCTIONS_LEN)] | None = Field(
        default=None, description="附加指令原文；空白视同未传"
    )


def _raise_problem(problem: ToolProblem, _t: Translator) -> None:
    params = problem.params or {}
    if problem.code == "generation_active_task_conflict":
        raise ConflictError("episode_planning_task_active").with_diagnostic(params)
    raise UnprocessableError("episode_planning_refused", reason=problem.detail).with_diagnostic(problem.detail)


async def _context(project_name: str, user_id: str) -> tuple[ProjectScope, CallerContext, Services]:
    pm = await asyncio.to_thread(get_project_manager)
    return (
        ProjectScope(project_name=project_name, data_root=pm.data_root),
        CallerContext(user_id=user_id, source="webui"),
        Services.defaults(pm),
    )


class ConfirmedRedo(RedoScriptRequest):
    confirmed: Literal[True] = Field(exclude=True)


@router.post("/projects/{project_name}/script-writing")
async def submit_script_writing(project_name: str, req: WriteScriptRequest | ConfirmedRedo, user: CurrentUser):
    scope, caller, services = await _context(project_name, user.id)
    outcome = await write_script(ToolRequest(req), scope, caller, services)
    if problem := outcome.problem:
        if problem.code == "generation_active_task_conflict":
            raise ConflictError(problem.code).with_diagnostic(problem.params or {})
        if problem.code == MIGRATION_FAILURE_CODE:
            raise UnprocessableError(problem.code, name=project_name, reason=problem.detail).with_diagnostic(
                problem.detail
            )
        raise UnprocessableError(problem.code).with_diagnostic(problem.detail)
    return {"batch": json_value(outcome.value)}


@router.post("/projects/{project_name}/script-writing/{task_id}/stop", status_code=204)
async def stop_script_writing(project_name: str, task_id: str, user: CurrentUser):
    """停止本实例上的写稿流，保留已提交的镜头。排队任务沿用普通取消入口。"""
    if not await stop_script_writer(project_name, task_id):
        raise ConflictError("task_running_not_cancellable", id=task_id)
    return Response(status_code=204)


@router.post("/projects/{project_name}/episode-planning")
async def plan_episodes_to_end(project_name: str, req: EpisodePlanningRequest, user: CurrentUser, _t: Translator):
    """提交 AI 分集规划，从规划起点逐窗规划到整本源文结尾，返回首窗的生成批次。"""
    scope, caller, services = await _context(project_name, user.id)
    outcome = await start_episode_planning(
        ToolRequest(PlanEpisodesRequest(instructions=req.instructions)),
        scope,
        caller,
        services,
    )
    if outcome.problem is not None:
        _raise_problem(outcome.problem, _t)
    return {"batch": json_value(outcome.value)}


@router.post("/projects/{project_name}/episode-planning/stop")
async def stop_planning(project_name: str, user: CurrentUser):
    """停止分集规划：取消排队中的窗口；执行中的那一窗照常完成，已切出的集保留。"""
    scope, caller, services = await _context(project_name, user.id)
    result = await stop_episode_planning(scope, caller, services)
    return {"cancelled": result.cancelled, "running": result.running}
