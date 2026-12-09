"""项目工作台、工作流状态、视频能力与 Agent Profile 路由。"""

import asyncio
import logging
from collections.abc import Callable
from time import perf_counter
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import (
    ConfigResolver,
    VideoBucketCapabilityError,
    caps_generation_mode,
    video_bucket_for_generation_mode,
)
from lib.db import async_session_factory
from lib.generation.video_request_facts import ResolutionOverride, VideoRequestFactsError
from lib.infra.api_errors import ApiError, BadRequestError, NotFoundError, UnprocessableError
from lib.infra.async_thread import (
    run_sync_transaction,
)
from lib.project.asset_fingerprints import compute_asset_fingerprints
from lib.project.project_manager import get_project_manager
from lib.project.project_migration_failure import UnsupportedProjectSchemaError
from lib.workflow.workflow_plan import WorkflowPlan, WorkflowPlanRequest
from lib.workflow.workflow_state import (
    EpisodeNextSteps,
    ProjectSummary,
    WorkflowRequestError,
    WorkflowStateService,
    WorkflowStatus,
)
from server.http.auth import CurrentUser
from server.http.dependencies import ProjectReads, require_project_migration_ok
from server.http.i18n import Translator
from server.routers._validators import split_video_backend_query
from server.routers.projects.schemas import (
    WorkspaceResponse,
    WorkspaceSummary,
)
from server.services.project import workflow_planner as workflow_plan_service
from server.services.project.episode_display import present_episode_diagnostics
from server.services.tasks.video_caps import resolve_project_video_capabilities

router = APIRouter()


def get_workflow_state_service() -> WorkflowStateService:
    return WorkflowStateService(get_project_manager())


WorkflowStateServiceDep = Annotated[WorkflowStateService, Depends(get_workflow_state_service)]


def project_status_payload(
    summary: ProjectSummary, project: dict[str, Any], translate: Callable[..., str]
) -> dict[str, Any]:
    """项目级状态负载：项目摘要去掉每集明细。

    列表与详情的 ``status`` 都只给项目粒度——修复标记、资产计数、分集汇总。摘要里的
    每集明细留在服务层，不让 N 个项目的列表驮上 N×集数 的对象；剧集粒度的消费方另经
    剧集接口取。
    """

    return present_episode_diagnostics(summary.model_dump(mode="json", exclude={"episodes"}), project, translate)


def merge_episode_summaries(project: dict[str, Any], summary: ProjectSummary) -> dict[str, Any]:
    """把项目摘要的每集明细并进 ``project["episodes"]``（读时计算，不写盘）。

    每集的脚本进度、产物计数与时长只有项目摘要一个来源，口径是产物清单：可用 = current ∪
    stale，stale 另计。剧集卡、剧集头与画布读到的数字因此与工作台同源。project.json 侧的
    字段（title / script_file / hook / outline……）原样保留。
    """

    per_episode = {item.episode: item for item in summary.episodes}
    episodes = []
    for entry in project.get("episodes", []):
        if not isinstance(entry, dict):
            continue
        merged = dict(entry)
        number = entry.get("episode")
        item = per_episode.get(number) if isinstance(number, int) else None
        if item is not None:
            merged.update(item.model_dump(mode="json", exclude={"episode"}))
        episodes.append(merged)
    project["episodes"] = episodes
    return project


@router.get("/projects/{name}/video-capabilities")
async def get_video_capabilities(
    name: str,
    _t: Translator,
    video_backend: Annotated[str | None, Query()] = None,
    resolution: Annotated[str | None, Query()] = None,
    uses_reference_images: Annotated[bool | None, Query()] = None,
):
    """解析当前项目视频模型能力 + 用户项目偏好。

    三级模型选择（项目 > 系统设置 > 系统默认）后，读 model 的 `supported_durations`
    并派生 `max_duration`；同时带回 `project.json.default_duration`（用户偏好）。
    两条生成模式（storyboard/reference_video）都可复用。

    `video_backend`（"provider/model"）用于设置表单里尚未保存的候选模型：不带该参数时按已
    落盘配置解析，带上则按候选模型 × 本项目的生成模式解析，使 voice_consistency 等二维派生值
    对应用户当前选中的模型而非上一次保存的模型；候选身份先过所属桶能力闸。裸 provider（无 "/"）报
    `video_backend_malformed`，不按目录推荐补模型。

    `resolution` / `uses_reference_images` 是表单里编辑中的未保存值：`uses_reference_images` 决定
    按哪个任务类型桶解析（缺省按项目生成模式），`resolution` 作为「覆盖分辨率」交给该桶的视频请求
    事实求值，响应里的 `duration_constraints` 即这次求值的收窄结果与成因。缺省按项目已保存档位求值
    （工作台）；`resolution` 传空串表示表单里选了「自动」：不回退到已保存档位，按项目未存档位解析
    （自定义供应商仍取模型默认档）。

    能力按项目生成模式定轴、全项目同一口径，故无需集号：生成模式创建即定、之后不可更改。
    """
    resolver = ConfigResolver(async_session_factory)
    resolution_override = None if resolution is None else ResolutionOverride(resolution or None)
    try:
        project = await asyncio.to_thread(get_project_manager().load_project, name)
        generation_type = (
            ("r2v" if uses_reference_images else "i2v")
            if uses_reference_images is not None
            else video_bucket_for_generation_mode(caps_generation_mode(project))
        )
        if video_backend:
            provider_id, model_id = split_video_backend_query(video_backend)
            project = {**project, f"video_provider_{generation_type}": f"{provider_id}/{model_id}"}
        return await resolve_project_video_capabilities(
            project,
            generation_type=generation_type,
            config_resolver=resolver,
            resolution_override=resolution_override,
            include_planning=True,
        )
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc
    except VideoBucketCapabilityError as exc:
        raise BadRequestError(exc.code, **exc.params) from exc
    except VideoRequestFactsError as exc:
        raise UnprocessableError(exc.code, **exc.params) from exc
    except ModelNotInCatalogError:
        raise
    except ValueError as exc:
        logger.warning("项目 '%s' 视频模型能力解析失败: %s", name, exc)
        raise HTTPException(
            status_code=422,
            detail=_t("video_capabilities_unresolved", name=name),
        ) from exc


@router.get("/projects/{name}/workflow-status", response_model=WorkflowStatus)
async def get_workflow_status(
    name: str,
    _t: Translator,
    current_user: CurrentUser,
    reads: ProjectReads,
    episode: Annotated[int | None, Query(ge=1)] = None,
):
    """Return the authenticated, server-authoritative project workflow status."""

    try:
        manager = get_project_manager()
        read = await reads.run(
            ("workflow-status-v3", id(manager), name, current_user.id, current_user.role, episode),
            lambda: asyncio.to_thread(WorkflowStateService(manager).read_status, name, episode),
        )
        return present_episode_diagnostics(read.value, read.require_project(), _t)
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc
    except WorkflowRequestError as exc:
        raise BadRequestError("request_invalid") from exc


@router.get("/projects/{name}/workflow-status/episodes", response_model=EpisodeNextSteps)
async def get_episode_next_steps(
    name: str,
    _t: Translator,
    reads: ProjectReads,
    current_user: CurrentUser,
    episodes: Annotated[list[int] | None, Query()] = None,
    cursor: str | None = None,
):
    """按账本顺序返回最多 32 集。可重复传 episodes 指定集号，或传上一页的 next_cursor 续读。已完成集的 next_action 为 null。"""

    try:
        manager = get_project_manager()
        read = await reads.run(
            (
                "workflow-episodes-v3",
                id(manager),
                name,
                current_user.id,
                current_user.role,
                tuple(sorted(episodes)) if episodes is not None else None,
                cursor,
            ),
            lambda: asyncio.to_thread(WorkflowStateService(manager).read_episode_next_steps, name, episodes, cursor),
        )
        return present_episode_diagnostics(read.value, read.require_project(), _t)
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc
    except WorkflowRequestError as exc:
        raise BadRequestError("request_invalid") from exc


@router.post("/projects/{name}/workflow-plan", response_model=WorkflowPlan)
async def get_workflow_plan(
    name: str, request: WorkflowPlanRequest, current_user: CurrentUser, _t: Translator, reads: ProjectReads
):
    """Return the side-effect-free plan for one transient workflow request."""

    try:
        manager = get_project_manager()
        read = await workflow_plan_service.get_workflow_planner(manager, reads).read_plan(
            name,
            request,
            user_id=current_user.id,
            visibility=current_user.role,
        )
        return present_episode_diagnostics(read.value, read.require_project(), _t)
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc
    except WorkflowRequestError as exc:
        raise BadRequestError("request_invalid") from exc


def _overview_media_paths(project: dict[str, Any]) -> set[str]:
    if project.get("content_mode") != "ad":
        return set()
    products = project.get("products")
    if not isinstance(products, dict):
        return set()
    paths: set[str] = set()
    for item in products.values():
        if not isinstance(item, dict):
            continue
        sheet = item.get("product_sheet")
        if isinstance(sheet, str) and sheet:
            paths.add(sheet)
            continue
        refs = item.get("reference_images")
        if isinstance(refs, list) and refs and isinstance(refs[0], str) and refs[0]:
            paths.add(refs[0])
    return paths


@router.get("/projects/{name}/workspace", response_model=WorkspaceResponse)
async def get_workspace(
    name: str,
    _t: Translator,
    summaries: WorkflowStateServiceDep,
    current_user: CurrentUser,
    coalescer: ProjectReads,
    episodes: Annotated[list[int] | None, Query()] = None,
    include_episodes: Annotated[bool, Query()] = True,
):
    if not include_episodes and episodes is not None:
        raise BadRequestError("request_invalid")
    manager = get_project_manager()

    def read():
        try:
            project = manager.load_project(name)
        except FileNotFoundError as exc:
            raise NotFoundError("project_not_found", name=name) from exc
        start = perf_counter()
        if episodes is not None:
            media_paths: set[str] | None = set()
        elif not include_episodes:
            media_paths = _overview_media_paths(project)
        else:
            media_paths = None
        try:
            summary = summaries.get_project_summary(
                name,
                project=project,
                currency="registered",
                workspace=True,
                episode_numbers=episodes,
                include_episodes=include_episodes,
                media_paths=media_paths,
            )
        except WorkflowRequestError as exc:
            raise BadRequestError("request_invalid") from exc
        summarized = perf_counter()
        fingerprints = compute_asset_fingerprints(manager.get_project_path(name), media_paths)
        scanned = perf_counter()
        return (
            project,
            WorkspaceSummary.model_validate(summary, from_attributes=True),
            fingerprints,
            summarized - start,
            scanned - summarized,
        )

    key = (
        "workspace",
        "registered",
        1,
        id(manager),
        name,
        current_user.id,
        current_user.role,
        None if episodes is None else tuple(sorted(episodes)),
        include_episodes,
    )
    project, data, fingerprints, summary_time, fingerprint_time = await coalescer.run(
        key, lambda: run_sync_transaction(read)
    )

    def present():
        start = perf_counter()
        summary = data.model_dump()
        if episodes is not None or not include_episodes:
            summary["episodes_summary"] = None
        if data.repair_reason:
            summary["repair_reason"] = present_episode_diagnostics(data.repair_reason, project, _t)
        response = JSONResponse({"project": project, "summary": summary, "asset_fingerprints": fingerprints})
        logger.info(
            "workspace %s summary=%.4fs fingerprints=%.4fs serialization=%.4fs",
            name,
            summary_time,
            fingerprint_time,
            perf_counter() - start,
        )
        return response

    return await run_sync_transaction(present)


@router.get("/projects/{name}/agent-profile")
async def get_agent_profile_status(name: str, _t: Translator):
    """Return project-local Agent Profile customizations."""

    def _sync():
        manager = get_project_manager()
        try:
            project_dir = manager.get_project_path(name)
        except ValueError as exc:
            raise BadRequestError("invalid_project_name", name=name) from exc
        return manager.get_agent_profile_status(project_dir)

    try:
        return await asyncio.to_thread(_sync)
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc
    except ApiError:
        raise


@router.post("/projects/{name}/agent-profile/reset", dependencies=[Depends(require_project_migration_ok)])
async def reset_agent_profile(name: str, _t: Translator):
    """Destructively restore the project Agent Profile to current built-ins."""

    def _sync():
        manager = get_project_manager()
        try:
            project_dir = manager.get_project_path(name)
        except ValueError as exc:
            raise BadRequestError("invalid_project_name", name=name) from exc
        stats = manager.force_resync_profile(project_dir)
        if stats.get("errors"):
            raise RuntimeError(f"profile reset completed with {stats['errors']} file errors")
        return {"customized": False, "customized_files": []}

    try:
        return await run_sync_transaction(_sync)
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc
    except ApiError, UnsupportedProjectSchemaError:
        raise


__all__ = [
    "WorkflowStateServiceDep",
    "get_workflow_state_service",
    "merge_episode_summaries",
    "project_status_payload",
    "router",
]
