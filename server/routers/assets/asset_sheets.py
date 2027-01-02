"""项目资产图的读取视图与批量生成入口。

- 状态：每张资产图（含衍生）按产物清单判定的现状与是否缺描述，供卡片状态、画廊筛选与批量按钮计数；
  清单读不出时各图报告 blocked。
- 批量生成：画廊各类型页（类型范围）与集层下一步（集范围）共用一个服务命令
  （:mod:`server.services.admission.asset_sheet_batch`），与 Agent 的 ``submit_generation`` 同一份规划。
  预览只规划不建任务，供确认框列名单、跳过项与预估费用；提交不等待结果，返回成员任务供界面跟踪整批终态。
- 重生影响：单张重生一张过期资产图前，列出会随之过期的分镜图、视频与衍生资产图数量。
"""

import asyncio
from typing import Any, Literal, Self

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from lib.config.resolver import ConfigResolver
from lib.db import async_session_factory
from lib.generation.asset_admission import ASSET_RESOURCE_BUSY_CODE
from lib.generation.generation_queue import get_generation_queue
from lib.generation.spec import asset_settings
from lib.infra.api_errors import ApiError, NotFoundError
from lib.infra.async_thread import run_sync_transaction
from lib.project.asset_derivatives import split_derivative_artifact_id
from lib.project.asset_types import ASSET_SPECS
from lib.project.project_change_hints import project_change_source
from lib.project.project_manager import get_project_manager
from server.http.auth import CurrentUser
from server.http.conditional_json import json_etag_response
from server.http.dependencies import ProjectReads
from server.services.admission.asset_sheet_batch import (
    DERIVATIVE_OWNER_SHEET_MISSING,
    DESCRIPTION_REQUIRED_CODES,
    AssetBatchEpisodeNotFound,
    AssetSheetBatchPlan,
    AssetSheetScope,
    collect_asset_sheet_statuses,
    load_asset_sheet_batch_plan,
    submit_asset_sheet_batch,
)
from server.services.admission.cost_estimation import BatchCostEstimate, estimate_image_batch_cost
from server.services.assets.asset_sheets import KeepAssetSheetRequest, keep_asset_sheet
from server.services.currency.asset_regeneration_impact import asset_regeneration_impact

router = APIRouter()

AssetType = Literal["character", "scene", "prop", "product"]


class AssetSheetBatchRequest(BaseModel):
    """批量生成的范围：``asset_type``（画廊类型页）与 ``episode_id``（集层）二选一。"""

    model_config = ConfigDict(extra="forbid")

    asset_type: AssetType | None = None
    episode_id: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _one_scope(self) -> Self:
        if (self.asset_type is None) == (self.episode_id is None):
            raise ValueError("asset_type 与 episode_id 必须且只能给一个")
        return self

    def scope(self) -> AssetSheetScope:
        return AssetSheetScope(asset_type=self.asset_type, episode_id=self.episode_id)


def _unit_view(plan: AssetSheetBatchPlan, unit_id: str) -> dict[str, Any]:
    unit = plan.units.get(unit_id)
    if unit is None:
        asset_type, _, name = unit_id.partition("/")
        return {"unit_id": unit_id, "asset_type": asset_type, "name": name, "derivative": None}
    owner, derivative = split_derivative_artifact_id(unit.name) if unit.is_derivative else (unit.name, None)
    return {"unit_id": unit_id, "asset_type": unit.asset_type, "name": owner, "derivative": derivative}


def _skip_reason(code: str) -> str:
    if code == ASSET_RESOURCE_BUSY_CODE:
        return code
    if code in DESCRIPTION_REQUIRED_CODES:
        return "missing_description"
    if code == DERIVATIVE_OWNER_SHEET_MISSING:
        return "owner_sheet_missing"
    return "unavailable"


async def _plan(project_name: str, request: AssetSheetBatchRequest, user_id: str) -> tuple[dict, AssetSheetBatchPlan]:
    try:
        return await load_asset_sheet_batch_plan(
            get_project_manager(),
            get_generation_queue(),
            project_name=project_name,
            scope=request.scope(),
            user_id=user_id,
        )
    except AssetBatchEpisodeNotFound as exc:
        raise NotFoundError("episode_not_found", episode=exc.episode_id) from exc
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=project_name) from exc


@router.get("/projects/{project_name}/asset-sheets/status")
async def get_asset_sheet_status(
    project_name: str,
    request: Request,
    coalescer: ProjectReads,
    include: Literal["appearances"] | None = None,
):
    manager = get_project_manager()

    def _sync() -> list[dict[str, Any]]:
        try:
            _units, rows = collect_asset_sheet_statuses(
                manager,
                project_name,
                include_appearances=include is not None,
            )
        except FileNotFoundError as exc:
            raise NotFoundError("project_not_found", name=project_name) from exc
        return rows

    rows = await coalescer.run(
        ("asset-sheets-status", id(manager), project_name, include),
        lambda: asyncio.to_thread(_sync),
    )
    return json_etag_response(request, {"assets": rows})


@router.post("/projects/{project_name}/asset-sheets/keep")
async def keep_sheet(project_name: str, request: KeepAssetSheetRequest):
    try:
        with project_change_source("webui"):
            if not await run_sync_transaction(keep_asset_sheet, get_project_manager(), project_name, request):
                raise ApiError("asset_sheet_changed", status_code=409)
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=project_name) from exc
    return {"unit_id": request.unit_id}


@router.post("/projects/{project_name}/asset-sheets/batch/preview")
async def preview_asset_sheet_batch(project_name: str, request: AssetSheetBatchRequest, user: CurrentUser):
    """规划一批但不建任务：要生成的名单、跳过项与已定价部分的预估费用及未定价项数。"""

    project, plan = await _plan(project_name, request, user.id)
    new_ids = plan.new_task_ids
    skipped = [
        {**_unit_view(plan, unit_id), "reason": "generating"}
        for unit_id in plan.target_ids
        if unit_id in plan.generating
    ]
    skipped.extend(
        {**_unit_view(plan, item.unit_id), "reason": _skip_reason(item.problem.code if item.problem else "")}
        for item in plan.preflight.items
    )
    estimates = {}
    total: dict[str, float] = {}
    unpriced = 0
    for key in new_ids:
        unit = plan.units[key]
        effective = asset_settings(project, unit.task_type, unit.name)
        ratio = ASSET_SPECS[unit.asset_type].primary_canvas_ratio
        lane = "i2i" if unit.image_to_image else "t2i"
        group = (lane, ratio, effective.get(f"image_provider_{lane}"), effective.get("_target_image_resolution"))
        if group not in estimates:
            estimates[group] = await estimate_image_batch_cost(
                effective,
                [lane],
                asset=True,
                aspect_ratio=ratio,
                resolver=ConfigResolver(async_session_factory),
                session_factory=async_session_factory,
            )
        estimate = estimates[group]
        unpriced += estimate.unpriced_count
        for currency, amount in estimate.total.items():
            total[currency] = round(total.get(currency, 0) + amount, 6)
    estimated = BatchCostEstimate(total=total, unpriced_count=unpriced)
    return {
        "targets": [{**_unit_view(plan, unit_id), "depends_on": plan.dependencies.get(unit_id)} for unit_id in new_ids],
        "skipped": skipped,
        **estimated.to_payload(),
    }


@router.post("/projects/{project_name}/asset-sheets/batch")
async def submit_asset_sheet_batch_route(project_name: str, request: AssetSheetBatchRequest, user: CurrentUser):
    """提交一批，立即返回；成员任务的终态由界面按任务跟踪，整批汇总成一条通知。"""

    _project, plan = await _plan(project_name, request, user.id)
    batch, enqueued = await submit_asset_sheet_batch(
        plan,
        project_name=project_name,
        queue=get_generation_queue(),
        source="webui",
        user_id=user.id,
    )
    task_by_unit = {task.unit_id: task for task in enqueued if task.unit_id is not None}
    return {
        "generation_batch": batch,
        "batch_id": batch.batch_id,
        "members": [
            {
                **_unit_view(plan, member.unit_id),
                "task_id": task_by_unit[member.unit_id].task_id if member.unit_id in task_by_unit else None,
                "deduped": member.deduped,
                "status": member.status,
                "problem_code": member.problem.code if member.problem is not None else None,
            }
            for member in batch.members
        ],
    }


@router.get("/projects/{project_name}/asset-sheets/{asset_type}/{name}/regeneration-impact")
async def get_asset_regeneration_impact(
    project_name: str, asset_type: AssetType, name: str, derivative_name: str | None = None
):
    """这张资产图此刻是否过期，以及重生它会让多少件现行产物转为过期。"""

    def _sync() -> dict[str, bool | int]:
        try:
            impact = asset_regeneration_impact(
                get_project_manager(), project_name, asset_type, name, derivative_name=derivative_name
            )
        except KeyError as exc:
            raise NotFoundError(
                f"{'project_scene' if asset_type == 'scene' else asset_type}_not_found", name=name
            ) from exc
        except FileNotFoundError as exc:
            raise NotFoundError("project_not_found", name=project_name) from exc
        return {
            "stale": impact.stale,
            "storyboards": impact.storyboards,
            "videos": impact.videos,
            "derivatives": impact.derivatives,
            "views": impact.views,
        }

    return await asyncio.to_thread(_sync)


__all__ = ["router"]
