"""分集元数据、源文上传与项目概述生成/编辑路由。"""

import asyncio
import json
import logging
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi import Path as FastAPIPath
from pydantic import ValidationError as PydanticValidationError

logger = logging.getLogger(__name__)

from lib.backends.http_status_errors import TextWaitTimeout
from lib.backends.text_backends.base import TextOutputTruncatedError
from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError
from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import (
    NoAvailableProviderError,
)
from lib.episode.episode_ledger import is_derived_episode_name
from lib.episode.episode_source_commands import (
    EpisodeSourceError,
    register_whole_source_file,
    set_episode_source_text,
)
from lib.generation.task_failure import failure_message_key
from lib.i18n import render_message
from lib.infra.api_errors import ApiError, BadRequestError, NotFoundError, UnprocessableError
from lib.infra.async_thread import (
    run_sync_transaction,
)
from lib.infra.json_io import atomic_write_bytes, domain_error_on_value_error
from lib.project.project_change_hints import project_change_source
from lib.project.project_manager import EmptySourceError, EpisodeScriptReboundError, get_project_manager
from server.http.dependencies import require_project_migration_ok
from server.http.i18n import DisplayNamesCatalog, Translator
from server.routers.episodes._episode_source_errors import episode_source_http_error
from server.routers.projects.schemas import (
    UpdateEpisodeRequest,
    UpdateEpisodeSourceRequest,
    UpdateOverviewRequest,
)
from server.services.runtime import truncation_problem

router = APIRouter()


def _restore_source_file(path: Path, previous: bytes | None) -> None:
    if previous is None:
        path.unlink(missing_ok=True)  # hard-delete: rollback -- 撤销失败的源文上传
    else:
        atomic_write_bytes(path, previous, journal=False)


def _write_source_file_with_undo(target: Path, text: str, undo: Any) -> None:
    previous = target.read_bytes() if target.exists() else None
    undo.callback(_restore_source_file, target, previous)
    atomic_write_bytes(target, text.encode("utf-8"), journal=False)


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


@router.put("/projects/{name}/episodes/{episode}/source", dependencies=[Depends(require_project_migration_ok)])
async def update_episode_source(name: str, episode: int, req: UpdateEpisodeSourceRequest, _t: Translator):
    """集页填写或改写本集原文：无原文的集填上后转为自带原文的集。切出集的原文由分集规划派生，这里拒绝。

    改类型会让本集已有的脚本规划判 stale 而 ``confirm`` 为 false 时，原文与类型都不写入，返回
    ``needs_confirmation`` 与受影响的集 ID（``affected_episodes``）。
    """

    def _sync() -> dict[str, Any]:
        manager = get_project_manager()
        if not manager.project_exists(name):
            raise NotFoundError("project_not_found", name=name)
        with project_change_source("webui"):
            written = set_episode_source_text(
                manager, name, episode, req.text, source_kind=req.source_kind, confirm=req.confirm
            )
        return {
            "success": True,
            "episode": episode,
            "source_origin": written.origin.value,
            "applied": written.applied,
            "needs_confirmation": not written.applied,
            "affected_episodes": written.affected_episodes,
        }

    try:
        return await run_sync_transaction(_sync)
    except EpisodeSourceError as exc:
        raise episode_source_http_error(exc, _t, episode=episode) from exc


@router.post("/projects/{name}/source", dependencies=[Depends(require_project_migration_ok)])
async def set_project_source(
    name: Annotated[str, FastAPIPath(pattern=r"^[a-zA-Z0-9_-]+$")],
    _t: Translator,
    names: DisplayNamesCatalog,
    generate_overview: Annotated[bool, Form()] = True,
    content: Annotated[str | None, Form()] = None,
    file: Annotated[UploadFile | None, File()] = None,
):
    """上传小说源文件或直接提交文本内容，可选触发 AI 概述生成。

    两种输入方式（互斥，均使用 multipart/form-data）：
    - file：上传 .txt/.md 文件，文件名取自上传文件
    - content：直接提交文本内容，自动命名为 novel.txt

    最大 200000 字符（约 10 万汉字）。
    """
    MAX_CHARS = 200_000
    ALLOWED_SUFFIXES = {".txt", ".md"}

    if not content and not file:
        raise HTTPException(status_code=400, detail=_t("content_or_file_required"))
    if content and file:
        raise HTTPException(status_code=400, detail=_t("one_of_content_or_file"))

    try:
        manager = get_project_manager()

        raw: bytes | None = None
        original_name: str = "novel.txt"
        if file:
            original_name = file.filename or "novel.txt"
            suffix = Path(original_name).suffix.lower()
            if suffix not in ALLOWED_SUFFIXES:
                raise HTTPException(status_code=400, detail=_t("unsupported_file_type", name=suffix))
            if file.size is not None and file.size > MAX_CHARS * 4:
                raise HTTPException(status_code=400, detail=_t("file_too_large", max_chars=MAX_CHARS))
            raw = await file.read()
        text_content: str = content or ""

        def _sync_write():
            if not manager.project_exists(name):
                raise HTTPException(status_code=404, detail=_t("project_not_found", name=name))
            with manager.locked_source_registration(name) as (source_dir, project, undo):
                if raw is not None:
                    safe_filename = Path(original_name).name
                    if is_derived_episode_name(safe_filename):
                        raise HTTPException(status_code=400, detail=_t("source_name_reserved"))
                    try:
                        text = raw.decode("utf-8")
                    except UnicodeDecodeError as exc:
                        raise HTTPException(status_code=400, detail=_t("invalid_encoding")) from exc
                    if len(text) > MAX_CHARS:
                        raise HTTPException(status_code=400, detail=_t("file_too_large", max_chars=MAX_CHARS))
                    _write_source_file_with_undo(source_dir / safe_filename, text, undo)
                    register_whole_source_file(project, f"source/{safe_filename}")
                    return safe_filename, len(text)
                if len(text_content) > MAX_CHARS:
                    raise HTTPException(status_code=400, detail=_t("file_too_large", max_chars=MAX_CHARS))
                safe_filename = "novel.txt"
                _write_source_file_with_undo(source_dir / safe_filename, text_content, undo)
                register_whole_source_file(project, f"source/{safe_filename}")
                return safe_filename, len(text_content)

        with project_change_source("webui"):
            safe_filename, chars = await run_sync_transaction(_sync_write)

        result: dict = {"success": True, "filename": safe_filename, "chars": chars}

        if generate_overview:
            try:
                with project_change_source("webui"):
                    overview = await manager.generate_overview(name)
                result["overview"] = overview
            except TextWaitTimeout as exc:
                result["overview"] = None
                result["overview_error"] = _t(exc.code)
            except UnsupportedReasoningEffortError as ov_err:
                logger.warning("上传后概览生成失败：推理强度不受支持 (%s)", ov_err)
                result["overview"] = None
                result["overview_error"] = _t(ov_err.code, **ov_err.params)
            except ModelNotInCatalogError as ov_err:
                logger.warning("上传后概览生成失败：模型不在清单中 (%s)", ov_err)
                result["overview"] = None
                result["overview_error"] = render_message(
                    failure_message_key(ov_err.code, ov_err.params), ov_err.params, _t, names
                )
            except Exception as ov_err:
                logger.exception("上传后概览生成失败")
                result["overview"] = None
                result["overview_error"] = (
                    _t("overview_ai_response_invalid")
                    if isinstance(ov_err, PydanticValidationError)
                    else _t("overview_generation_failed")
                )

        return result
    finally:
        if file:
            await file.close()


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
