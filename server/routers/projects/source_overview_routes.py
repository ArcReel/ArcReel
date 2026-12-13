"""分集元数据、源文上传与项目概述生成/编辑路由。"""

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError

from lib.backends.http_status_errors import TextWaitTimeout
from lib.backends.text_backends.base import TextOutputTruncatedError
from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError
from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import (
    NoAvailableProviderError,
)
from lib.episode.episode_source_commands import (
    EpisodeSourceError,
    SourceEdit,
    cut_episodes,
    read_episode_source,
    read_remainder,
    set_episode_source_text,
)
from lib.infra.api_errors import ApiError, BadRequestError, NotFoundError, UnprocessableError
from lib.infra.async_thread import (
    run_sync_transaction,
)
from lib.infra.json_io import domain_error_on_value_error
from lib.project.project_change_hints import project_change_source
from lib.project.project_manager import EmptySourceError, EpisodeScriptReboundError, get_project_manager
from server.http.dependencies import require_project_migration_ok
from server.http.i18n import DisplayNamesCatalog, Translator
from server.routers.episodes._episode_source_errors import episode_source_http_error
from server.routers.projects._source_uploads import extract_uploaded_source_text, initial_overview
from server.routers.projects.schemas import (
    UpdateEpisodeRequest,
    UpdateOverviewRequest,
)
from server.services.runtime import truncation_problem

logger = logging.getLogger(__name__)
router = APIRouter()


@router.patch("/projects/{name}/episodes/{episode}", dependencies=[Depends(require_project_migration_ok)])
async def update_episode(name: str, episode: int, req: UpdateEpisodeRequest, _t: Translator):
    """更新分集顶层元数据（当前仅标题）。

    有剧本时以剧本 scripts/*.json 顶层 title 为唯一真相源：走 locked_episode_script 在
    「脚本锁 → 项目锁」临界区内改剧本 title，并内联 _apply_episode_sync 把镜像同步回
    project.json 的 episodes[].title，原子且无 TOCTOU。镜像由 PATCH /projects 改写的入口
    已移除（title 不在 EpisodePatch 上），杜绝第二真相源。

    还没有剧本的集（新建的空集、尚未规划脚本的集）标题只记在账本条目上；之后建出的剧本以它为初值。
    标题可以清空，空标题的集名由呈现层按播出位置派生。
    """
    title = req.title.strip()

    try:

        def _sync():
            manager = get_project_manager()

            def _resolve(project: dict) -> str:
                episodes = project.get("episodes") or []
                meta = next((e for e in episodes if e.get("episode") == episode), None)
                if meta is None or not meta.get("script_file"):
                    raise HTTPException(status_code=404, detail=_t("episode_not_found", episode=episode))
                return meta["script_file"]

            def _retitle_ledger_entry(project: dict) -> None:
                script_file = _resolve(project)
                script_path = (
                    manager.get_project_path(name) / "scripts" / manager.normalize_script_filename(script_file)
                )
                if script_path.is_file():
                    raise HTTPException(status_code=409, detail=_t("ref_script_rebound"))
                meta = next(e for e in project["episodes"] if e.get("episode") == episode)
                meta["title"] = title

            with project_change_source("webui"):
                try:
                    with manager.locked_episode_script(name, _resolve) as script:
                        script["title"] = title
                except FileNotFoundError as exc:
                    if not manager.project_exists(name):
                        raise NotFoundError("project_not_found", name=name) from exc
                    manager.update_project(name, _retitle_ledger_entry)
                except EpisodeScriptReboundError as exc:
                    logger.info("episode script rebound during title update: %s", exc)
                    raise HTTPException(status_code=409, detail=_t("ref_script_rebound")) from exc
                except ValueError as exc:
                    raise HTTPException(
                        status_code=422, detail=_t("script_validation_failed", details=str(exc))
                    ) from exc

            return {"success": True, "episode": {"episode": episode, "title": title}}

        return await run_sync_transaction(_sync)
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc


@router.get("/projects/{name}/episodes/{episode}/source")
async def get_episode_source(name: str, episode: int, _t: Translator):
    try:
        return await asyncio.to_thread(read_episode_source, get_project_manager(), name, episode)
    except EpisodeSourceError as exc:
        raise episode_source_http_error(exc, _t, episode=episode) from exc
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc


@router.put("/projects/{name}/episodes/{episode}/source", dependencies=[Depends(require_project_migration_ok)])
async def update_episode_source(name: str, episode: int, req: SourceEdit, _t: Translator, names: DisplayNamesCatalog):
    try:
        with project_change_source("webui"):
            manager = get_project_manager()
            result = await run_sync_transaction(set_episode_source_text, manager, name, episode, req, importing=True)
            extra = await initial_overview(manager, name, _t, names) if result.first_import else {}
            return {**result.model_dump(), **extra}
    except EpisodeSourceError as exc:
        raise episode_source_http_error(exc, _t, episode=episode) from exc
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc


@router.post("/projects/{name}/source/preview", dependencies=[Depends(require_project_migration_ok)])
async def preview_source(name: str, file: UploadFile, _t: Translator):
    return {"text": await run_sync_transaction(extract_uploaded_source_text, file, _t)}


@router.get("/projects/{name}/whole-source")
async def whole_source(name: str, _t: Translator):
    try:
        return await asyncio.to_thread(read_remainder, get_project_manager(), name)
    except EpisodeSourceError as exc:
        raise episode_source_http_error(exc, _t) from exc
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc


class SplitRequest(BaseModel):
    revision: str
    end: int = Field(gt=0, strict=True)
    title: str = Field(default="", max_length=200)


@router.post("/projects/{name}/whole-source/cut", dependencies=[Depends(require_project_migration_ok)])
async def cut_source(name: str, req: SplitRequest, _t: Translator):
    try:
        with project_change_source("webui"):
            ids, cursor, exhausted, _ = await run_sync_transaction(
                cut_episodes, get_project_manager(), name, req.revision, [(req.end, {"title": req.title.strip()})]
            )
        return {"episode": ids[0], "cursor": cursor, "source_exhausted": exhausted}
    except EpisodeSourceError as exc:
        raise episode_source_http_error(exc, _t) from exc


@router.post("/projects/{name}/generate-overview", dependencies=[Depends(require_project_migration_ok)])
async def generate_overview(name: str, _t: Translator):
    """使用 AI 生成项目概述"""
    try:
        await asyncio.to_thread(get_project_manager().get_project_path, name)
    except ValueError as e:
        raise BadRequestError("invalid_project_name", name=name) from e
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc

    def _provider_not_configured(exc: ValueError) -> BadRequestError:
        logger.warning("生成概述配置错误: name=%s (%s)", name, exc)
        return BadRequestError("text_provider_not_configured")

    try:
        with (
            project_change_source("webui"),
            domain_error_on_value_error(
                _provider_not_configured,
                extra_passthrough=(
                    EmptySourceError,
                    PydanticValidationError,
                    ModelNotInCatalogError,
                    NoAvailableProviderError,
                    UnsupportedReasoningEffortError,
                ),
            ),
        ):
            overview = await get_project_manager().generate_overview(name)
        return {"success": True, "overview": overview}
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc
    except PydanticValidationError as exc:
        logger.exception("概述生成响应解析失败")
        raise HTTPException(status_code=400, detail=_t("overview_ai_response_invalid")) from exc
    except TextWaitTimeout as exc:
        raise ApiError(exc.code, status_code=504).with_diagnostic({"code": exc.code}) from exc
    except TextOutputTruncatedError as exc:
        logger.warning("概述生成输出被截断: name=%s (%s)", name, exc)
        raise UnprocessableError(
            "text_output_truncated", provider_id=exc.provider_id or exc.provider, model=exc.model
        ).with_diagnostic(truncation_problem(exc).model_dump()) from exc
    except EmptySourceError as e:
        logger.warning("生成概述参数错误: name=%s (%s)", name, e)
        raise BadRequestError("overview_source_empty") from e
    except NoAvailableProviderError as exc:
        logger.warning("生成概述缺少文本默认模型: name=%s", name)
        raise BadRequestError("text_default_model_not_set") from exc
    except json.JSONDecodeError as exc:
        logger.exception("生成概述失败：项目数据损坏 name=%s", name)
        raise HTTPException(status_code=500, detail=_t("internal_server_error")) from exc


@router.patch("/projects/{name}/overview", dependencies=[Depends(require_project_migration_ok)])
async def update_overview(name: str, req: UpdateOverviewRequest, _t: Translator):
    """更新项目概述（手动编辑）"""
    try:

        def _sync():
            manager = get_project_manager()
            captured: dict[str, Any] = {}

            def _mutate(project: dict) -> None:
                if "overview" not in project:
                    project["overview"] = {}
                if req.synopsis is not None:
                    project["overview"]["synopsis"] = req.synopsis
                if req.genre is not None:
                    project["overview"]["genre"] = req.genre
                if req.theme is not None:
                    project["overview"]["theme"] = req.theme
                if req.world_setting is not None:
                    project["overview"]["world_setting"] = req.world_setting
                captured["overview"] = project["overview"]

            with project_change_source("webui"):
                manager.update_project(name, _mutate)
            return {"success": True, "overview": captured["overview"]}

        return await run_sync_transaction(_sync)
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc
