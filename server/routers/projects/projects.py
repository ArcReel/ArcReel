"""项目管理路由入口：项目 CRUD、已删除项目与子路由聚合。"""

import asyncio
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

logger = logging.getLogger(__name__)

from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import (
    ConfigResolver,
    normalize_project_text_reasoning_effort,
)
from lib.db import async_session_factory
from lib.infra.api_errors import ApiError, BadRequestError, NotFoundError, UnprocessableError
from lib.infra.async_thread import (
    run_noninterruptible_async,
    run_sync_transaction,
)
from lib.infra.data_root_layout import DataRootLayout
from lib.material.formal_objects import release_holder
from lib.project import deleted_projects
from lib.project.asset_fingerprints import compute_asset_fingerprints
from lib.project.project_change_hints import project_change_source
from lib.project.project_manager import get_project_manager
from lib.project.project_migration_failure import UnsupportedProjectSchemaError
from lib.prompts.style_templates import is_known_template, resolve_template_prompt
from lib.script.script_references import annotate_derivative_references
from lib.speech.narration_config import (
    TTS_BACKEND_FIELD,
    TTS_SPEED_FIELD,
    TTS_VOICE_FIELD,
    NarrationConfigError,
)
from lib.speech.speech_rate import SPEECH_RATE_FIELD
from lib.workflow.workflow_state import (
    WorkflowStateService,
)
from server.http.auth import CurrentUser, reject_embedded_agent
from server.http.dependencies import ProjectReads, require_project_migration_ok
from server.http.i18n import Translator
from server.routers._validators import validate_backend_value
from server.routers.projects import (
    archive_routes,
    script_routes,
    source_overview_routes,
    workspace_routes,
)
from server.routers.projects.archive_routes import export_project_archive, get_archive_service
from server.routers.projects.schemas import (
    CreateProjectRequest,
    EpisodePatch,
    InsertScriptItemRequest,
    MoveScriptItemRequest,
    RegisteredCount,
    UpdateEpisodeRequest,
    UpdateEpisodeSourceRequest,
    UpdateOverviewRequest,
    UpdateProjectRequest,
    UpdateSceneRequest,
    UpdateSegmentRequest,
    UpdateShotRequest,
    WorkspaceEpisode,
    WorkspaceResponse,
    WorkspaceSummary,
    validate_project_text_reasoning,
    validated_episode_target_duration,
    validated_speech_rate,
)
from server.routers.projects.script_routes import (
    get_script_batch_editor,
    get_script_batch_editor_factory,
    preview_script_item_prompts,
    script_revision,
)
from server.routers.projects.workspace_routes import (
    WorkflowStateServiceDep,
    get_video_capabilities,
    get_workflow_state_service,
    merge_episode_summaries,
    project_status_payload,
)
from server.services.project.narration_settings import (
    NarrationSettingsInput,
    new_project_narration_fields,
)
from server.services.project.project_activity import project_last_activity_at
from server.services.project.project_cover import resolve_project_cover
from server.services.project.project_retirement import restore_retired_project, retiring_project

router = APIRouter()
self_auth_router = APIRouter()

router.include_router(archive_routes.router)
self_auth_router.include_router(archive_routes.self_auth_router)

_PROJECT_BACKEND_FIELDS = (
    "video_backend",
    "video_provider_i2v",
    "video_provider_r2v",
    "image_provider_t2i",
    "image_provider_i2i",
    "default_image_backend",
    "text_backend_simple",
    "text_backend_complex",
    "default_text_backend",
)


_PROJECT_TEXT_REASONING_FIELDS = (
    "text_reasoning_effort_simple",
    "text_reasoning_effort_complex",
)


_PROJECT_TEXT_VALIDATION_FIELDS = frozenset(
    {
        "default_text_backend",
        "text_backend_simple",
        "text_backend_complex",
        *_PROJECT_TEXT_REASONING_FIELDS,
    }
)


_NO_ACTIVITY = datetime.min.replace(tzinfo=UTC)


@router.get("/projects")
async def list_projects(summaries: WorkflowStateServiceDep, _t: Translator):
    """列出所有项目，最近有活动的在前。"""

    def _sync():
        manager = get_project_manager()
        projects = []
        last_activity: dict[str, datetime] = {}
        for name in manager.list_projects():
            try:
                if manager.project_exists(name):
                    project = manager.load_project(name)
                    preloaded_scripts: dict[str, dict] = {}
                    for ep in project.get("episodes") or []:
                        script_file = ep.get("script_file")
                        if not script_file:
                            continue
                        try:
                            preloaded_scripts[script_file] = manager.load_script(name, script_file)
                        except (FileNotFoundError, OSError, json.JSONDecodeError, ValueError) as load_err:
                            logger.debug(
                                "list_projects 预加载剧本失败 project=%s script=%s err=%s",
                                name,
                                script_file,
                                load_err,
                            )

                    thumbnail = resolve_project_cover(manager, name, project, preloaded_scripts=preloaded_scripts)

                    status = project_status_payload(
                        summaries.get_project_summary(
                            name,
                            preloaded_scripts=preloaded_scripts,
                            currency="registered",
                        ),
                        project,
                        _t,
                    )

                    activity = project_last_activity_at(
                        manager.get_project_path(name), project, preloaded_scripts.values()
                    )
                    if activity is not None:
                        last_activity[name] = activity

                    raw_title = project.get("title")
                    projects.append(
                        {
                            "name": name,
                            "title": raw_title if isinstance(raw_title, str) else "",
                            "style": project.get("style", ""),
                            "style_template_id": project.get("style_template_id"),
                            "style_image": project.get("style_image"),
                            "thumbnail": thumbnail,
                            "status": status,
                            "last_activity_at": activity.isoformat() if activity is not None else None,
                        }
                    )
            except Exception as e:
                logger.warning("加载项目 '%s' 元数据失败: %s", name, e)
                projects.append(
                    {"name": name, "title": "", "style": "", "thumbnail": None, "status": {}, "last_activity_at": None}
                )

        projects.sort(key=lambda p: last_activity.get(p["name"], _NO_ACTIVITY), reverse=True)
        return {"projects": projects}

    return await run_sync_transaction(_sync)


@router.post("/projects")
async def create_project(
    req: CreateProjectRequest,
    _t: Translator,
):
    """创建新项目"""
    try:
        try:
            narration_fields = await new_project_narration_fields(
                NarrationSettingsInput(
                    delivery=req.narration_delivery,
                    audio_backend=req.audio_backend,
                    narration_voice=req.narration_voice,
                    narration_speed=req.narration_speed,
                    provided=frozenset(req.model_fields_set & {TTS_BACKEND_FIELD, TTS_VOICE_FIELD, TTS_SPEED_FIELD}),
                ),
                resolver=ConfigResolver(async_session_factory),
            )
        except NarrationConfigError as exc:
            raise UnprocessableError(exc.code) from exc

        normalized_reasoning: dict[str, str] = {}
        for field_name in _PROJECT_TEXT_REASONING_FIELDS:
            if field_name in req.model_fields_set:
                try:
                    normalized = normalize_project_text_reasoning_effort(getattr(req, field_name))
                except ValueError as exc:
                    raise UnprocessableError("reasoning_effort_invalid", value=getattr(req, field_name)) from exc
                if normalized is not None:
                    normalized_reasoning[field_name] = normalized

        if req.model_fields_set & _PROJECT_TEXT_VALIDATION_FIELDS:
            candidate_project: dict[str, object] = {
                field: value
                for field in ("default_text_backend", "text_backend_simple", "text_backend_complex")
                if (value := getattr(req, field))
            }
            candidate_project.update(normalized_reasoning)
            await validate_project_text_reasoning(candidate_project)

        def _sync():
            manager = get_project_manager()
            title = (req.title or "").strip()
            manual_name = (req.name or "").strip()
            if not title and not manual_name:
                raise HTTPException(status_code=400, detail=_t("title_required"))
            project_name = manual_name or manager.generate_project_name(title)

            style_prompt = req.style or ""
            if req.style_template_id:
                if not is_known_template(req.style_template_id):
                    raise HTTPException(
                        status_code=400,
                        detail=_t("unknown_style_template", template_id=req.style_template_id),
                    )
                style_prompt = resolve_template_prompt(req.style_template_id)

            content_mode = req.content_mode or "narration"
            if content_mode == "ad":
                if req.default_duration is not None:
                    raise HTTPException(status_code=400, detail=_t("ad_no_default_duration"))
                if req.episode_target_duration is not None:
                    raise HTTPException(status_code=400, detail=_t("ad_no_episode_target_duration"))
                if req.grid_storyboard:
                    raise HTTPException(status_code=400, detail=_t("ad_grid_not_supported"))
            else:
                if req.target_duration is not None:
                    raise HTTPException(status_code=400, detail=_t("ad_only_field", field="target_duration"))
                if req.brief is not None:
                    raise HTTPException(status_code=400, detail=_t("ad_only_field", field="brief"))

            for field_name in _PROJECT_BACKEND_FIELDS:
                value = getattr(req, field_name)
                if value:
                    validate_backend_value(value, field_name)

            speech_rate = (
                None
                if req.speech_rate_units_per_second is None
                else validated_speech_rate(req.speech_rate_units_per_second, _t)
            )
            episode_target_duration = (
                None
                if req.episode_target_duration is None
                else validated_episode_target_duration(req.episode_target_duration, _t)
            )

            extras = {field: value for field in _PROJECT_BACKEND_FIELDS if (value := getattr(req, field))}
            extras.update(normalized_reasoning)
            if req.model_settings is not None:
                extras["model_settings"] = req.model_settings
            extras["generation_mode"] = req.generation_mode
            extras["grid_storyboard"] = req.grid_storyboard
            if speech_rate is not None:
                extras[SPEECH_RATE_FIELD] = speech_rate
            try:
                with (
                    manager.creating_project(project_name, content_mode=req.content_mode or "narration", publish=False),
                    project_change_source("webui"),
                ):
                    project = manager.create_project_metadata(
                        project_name,
                        title or manual_name,
                        style_prompt,
                        req.content_mode,
                        aspect_ratio=req.aspect_ratio,
                        default_duration=req.default_duration,
                        episode_target_duration=episode_target_duration,
                        style_template_id=req.style_template_id,
                        extras=extras or None,
                        target_duration=req.target_duration,
                        brief=req.brief,
                        narration=narration_fields,
                    )
            except FileExistsError as exc:
                raise HTTPException(status_code=400, detail=_t("project_exists", name=project_name)) from exc
            return {"success": True, "name": project_name, "project": project}

        return await run_sync_transaction(_sync)
    except ModelNotInCatalogError:
        raise
    except ValueError as e:
        logger.warning("创建项目参数错误: name=%s (%s)", req.name or req.title, e)
        raise BadRequestError("project_config_invalid") from e
    except HTTPException, ApiError:
        raise


@router.get("/projects/{name}")
async def get_project(
    name: str,
    _t: Translator,
    summaries: WorkflowStateServiceDep,
    current_user: CurrentUser,
    coalescer: ProjectReads,
):
    """获取项目详情（含实时计算字段）。"""
    try:
        manager = get_project_manager()

        def _sync():
            if not manager.project_exists(name):
                raise NotFoundError("project_not_found", name=name)

            project = manager.load_project(name)

            preloaded: dict[str, dict[str, Any] | None] = {}
            summary = summaries.get_project_summary(name, project=project, detail_scripts=preloaded)
            scripts = {}
            for ep in project.get("episodes", []):
                script_file = ep.get("script_file")
                if not script_file:
                    continue
                if script_file not in preloaded:
                    try:
                        preloaded[script_file] = manager.load_script(name, script_file)
                    except FileNotFoundError:
                        preloaded[script_file] = None
                if (script := preloaded[script_file]) is not None:
                    scripts[script_file.removeprefix("scripts/")] = script
            project = merge_episode_summaries(project, summary)
            project = annotate_derivative_references(project, scripts.values())

            project_path = manager.get_project_path(name)
            fingerprints = compute_asset_fingerprints(project_path)

            return summary, {
                "project": project,
                "scripts": scripts,
                "asset_fingerprints": fingerprints,
            }

        summary, result = await coalescer.run(
            (
                "project-detail-verified",
                id(manager),
                name,
                current_user.id,
                current_user.role,
                id(summaries.pm if type(summaries) is WorkflowStateService else summaries),
            ),
            lambda: run_sync_transaction(_sync),
        )
        project = result["project"]
        return {**result, "project": {**project, "status": project_status_payload(summary, project, _t)}}
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc
    except HTTPException, ApiError:
        raise


@router.patch("/projects/{name}", dependencies=[Depends(require_project_migration_ok)])
async def update_project(name: str, req: UpdateProjectRequest, _t: Translator):
    """更新项目元数据"""
    from server.services.project.project_settings_patch import patch_project_settings

    try:
        patch = req.model_dump(exclude_unset=True, exclude={"episodes"})
        episodes_patch = req.episodes if "episodes" in req.model_fields_set else None
        result = await patch_project_settings(
            manager=get_project_manager(),
            project_name=name,
            patch=patch,
            episodes_patch=episodes_patch,
            change_source="webui",
            brief_null_as_empty=True,
        )
        return {"success": True, "project": result.project}
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc
    except (BadRequestError, UnprocessableError) as exc:
        if exc.diagnostic is not None:
            raise
        raise HTTPException(status_code=exc.status_code, detail=_t(exc.key, **exc.params)) from exc
    except HTTPException, ApiError, ModelNotInCatalogError, UnsupportedProjectSchemaError:
        raise


@router.delete("/projects/{name}")
async def delete_project(name: str, _t: Translator):
    """删除项目：整体移入「已删除项目」，保留期内可以恢复"""
    try:
        manager = get_project_manager()
        project_dir = await asyncio.to_thread(manager.get_project_path, name)
        tombstone: str | None = None
        try:
            async with retiring_project(async_session_factory, project_dir) as tombstone:
                await run_sync_transaction(deleted_projects.move_in, manager.layout, project_dir, tombstone)
        except BaseException:
            if tombstone is not None:
                await run_sync_transaction(deleted_projects.move_back, manager.layout, project_dir, tombstone)
            raise
        return {"success": True, "message": _t("project_deleted", name=name)}
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc
    except HTTPException, ApiError:
        raise


@router.get("/deleted-projects")
async def list_deleted_projects():
    """已删除项目，最近删除的在前"""
    entries = await asyncio.to_thread(deleted_projects.list_entries, get_project_manager().layout)
    return {
        "projects": [entry.to_dict() for entry in entries],
        "retention_days": deleted_projects.RETENTION.days,
    }


@router.post("/deleted-projects/{deleted_id}/restore")
async def restore_deleted_project(deleted_id: str):
    """整体恢复已删除项目：原名被占用时加后缀，记录改回恢复后的名字，再走启动时的迁移链"""
    project_dir = await run_noninterruptible_async(_restore_deleted_project(get_project_manager().layout, deleted_id))
    return {"name": project_dir.name}


async def _restore_deleted_project(layout: DataRootLayout, deleted_id: str) -> Path:
    project_dir = await run_sync_transaction(deleted_projects.move_out, layout, deleted_id)
    try:
        await restore_retired_project(async_session_factory, deleted_id, project_dir)
    except BaseException:
        await run_sync_transaction(deleted_projects.move_in, layout, project_dir, deleted_id)
        raise
    await run_sync_transaction(
        deleted_projects.migrate_restored,
        project_dir,
    )
    return project_dir


@router.delete("/deleted-projects/{deleted_id}", dependencies=[Depends(reject_embedded_agent)])
async def purge_deleted_project(deleted_id: str):
    """彻底删除已删除项目（只开放给创作者，不给 Agent 工具）"""
    await run_sync_transaction(deleted_projects.purge, get_project_manager().layout, deleted_id)
    try:
        await release_holder(deleted_id)
    except Exception:
        logger.warning("撤下已删除项目的正式对象引用失败 deleted=%s", deleted_id, exc_info=True)
    return {"success": True}


router.include_router(workspace_routes.router)
router.include_router(script_routes.router)
router.include_router(source_overview_routes.router)

__all__ = [
    "CreateProjectRequest",
    "EpisodePatch",
    "InsertScriptItemRequest",
    "MoveScriptItemRequest",
    "RegisteredCount",
    "UpdateEpisodeRequest",
    "UpdateEpisodeSourceRequest",
    "UpdateOverviewRequest",
    "UpdateProjectRequest",
    "UpdateSceneRequest",
    "UpdateSegmentRequest",
    "UpdateShotRequest",
    "WorkspaceEpisode",
    "WorkspaceResponse",
    "WorkspaceSummary",
    "export_project_archive",
    "get_archive_service",
    "get_script_batch_editor",
    "get_script_batch_editor_factory",
    "get_video_capabilities",
    "get_workflow_state_service",
    "preview_script_item_prompts",
    "purge_deleted_project",
    "router",
    "script_revision",
    "self_auth_router",
]
