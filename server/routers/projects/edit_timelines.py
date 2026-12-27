"""剪辑时间线的 HTTP 入口：列表、读取、预览素材层、新建、复制、改名、修订历史、回滚、删除、一集的剪辑概况，
以及成片与剪映草稿的提交、现状与下载。

行为全部在 lib 层剪辑时间线命令、成片服务与剪映草稿服务里；渲染作为 ``render`` 车道任务入队。
"""

import asyncio
import logging
import tempfile
from collections.abc import Awaitable, Callable, Iterator
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

import jwt
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi import Path as PathParam
from fastapi.responses import FileResponse
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from lib.artifacts.manifest_types import StoryboardFormat
from lib.artifacts.version_manager import VersionManager
from lib.edit_timeline import (
    EditTimelineError,
    EditTimelineReadout,
    EditTimelineService,
    EditTimelineWriteResult,
    RevisionAuthor,
    RevisionHistory,
    TimelineSummary,
)
from lib.edit_timeline.errors import edit_timeline_message
from lib.edit_timeline.operations import SetTrim, TrimSpec
from lib.final_cut.basis import FinalCutVariant, SubtitleMode, final_cut_download_url
from lib.final_cut.errors import FinalCutError
from lib.final_cut.overview import EpisodeEditOverview, episode_edit_overview
from lib.final_cut.service import FinalCutService, FinalCutStatus
from lib.generation.generation_batch import GenerationBatchReadModel
from lib.generation.generation_queue import GenerationQueue, get_generation_queue
from lib.i18n import _
from lib.infra.api_errors import ApiError, BadRequestError
from lib.infra.async_thread import run_sync_transaction
from lib.jianying_draft.basis import DraftNarration
from lib.jianying_draft.errors import JianyingDraftError
from lib.jianying_draft.results import JianyingDraftStatus
from lib.project.project_change_hints import project_change_source
from lib.project.project_manager import get_project_manager
from lib.telemetry.client import telemetry
from server.http.auth import DOWNLOAD_TOKEN_EXPIRY_SECONDS, CurrentUser, verify_download_token
from server.http.dependencies import require_project_migration_ok
from server.http.i18n import Locale, Translator
from server.http.render_downloads import (
    BoardDownload,
    CutDownload,
    DraftDownload,
    RenderDownload,
    consume_render_token,
    issue_render_token,
)
from server.services.media.render_submission import enqueue_render_batch
from server.services.presentation.edit_timelines import EditTimelineBody, RestoreTimelineBody
from server.services.presentation.storyboard_export import StoryboardExport, prepare_export
from server.services.presentation.timeline_preview import TimelinePreviewMedia, TimelinePreviewService
from server.services.runtime import CallerContext
from server.services.tasks.render_tasks import (
    RENDER_STORYBOARD_TASK_TYPE,
    RenderTaskRequest,
    final_cut_task_request,
    jianying_draft_task_request,
    timeline_render_resource_ids,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from server.services.presentation.timeline_jianying_draft import TimelineJianyingDraftService

router = APIRouter(dependencies=[Depends(require_project_migration_ok)])

self_auth_router = APIRouter()


GenerationQueueDep = Annotated[GenerationQueue, Depends(get_generation_queue)]


def get_edit_timeline_service(queue: GenerationQueueDep) -> EditTimelineService:
    return EditTimelineService(get_project_manager(), queue=queue)


EditTimelineServiceDep = Annotated[EditTimelineService, Depends(get_edit_timeline_service)]


def get_timeline_preview_service() -> TimelinePreviewService:
    return TimelinePreviewService(get_project_manager())


TimelinePreviewServiceDep = Annotated[TimelinePreviewService, Depends(get_timeline_preview_service)]


def get_final_cut_service() -> FinalCutService:
    return FinalCutService(get_project_manager())


FinalCutServiceDep = Annotated[FinalCutService, Depends(get_final_cut_service)]
EpisodeEditOverviewReader = Callable[[str, int], Awaitable[EpisodeEditOverview]]


def get_episode_edit_overview() -> EpisodeEditOverviewReader:
    return partial(episode_edit_overview, get_project_manager())


EpisodeEditOverviewDep = Annotated[EpisodeEditOverviewReader, Depends(get_episode_edit_overview)]


def get_jianying_draft_service() -> TimelineJianyingDraftService:
    from server.services.presentation.timeline_jianying_draft import TimelineJianyingDraftService

    return TimelineJianyingDraftService(get_project_manager())


JianyingDraftServiceDep = Annotated[Any, Depends(get_jianying_draft_service)]

_ERROR_STATUS: dict[str, int] = {
    "project_not_found": 404,
    "episode_not_found": 404,
    "timeline_not_found": 404,
    "revision_not_found": 404,
    "revision_unchanged": 409,
    "revision_conflict": 409,
    "video_version_conflict": 409,
    "recommendation_conflict": 409,
    "operation_invalid": 422,
    "revision_summary_invalid": 422,
    "edit_timeline_render_in_progress": 409,
    "timeline_name_conflict": 409,
    "timeline_name_invalid": 422,
    "script_invalid": 422,
    "duration_missing": 422,
    "timeline_invalid": 422,
}


def edit_timeline_api_error(exc: EditTimelineError) -> ApiError:
    message = edit_timeline_message(exc.code, exc.params)
    if message is None:
        raise exc
    key, params = message
    return ApiError(key, status_code=_ERROR_STATUS[exc.code], **params).with_diagnostic(
        {"code": exc.code, **exc.params}
    )


_FINAL_CUT_STATUS: dict[str, int] = {
    "final_cut_narration_unavailable": 422,
    "final_cut_blocked": 409,
    "final_cut_video_version_corrupted": 409,
    "final_cut_narration_version_corrupted": 409,
    "storyboard_export_missing": 409,
    "final_cut_empty": 422,
    "final_cut_ffmpeg_unavailable": 503,
    "final_cut_path_too_long": 500,
    "final_cut_render_failed": 500,
    "final_cut_acceptance_failed": 500,
}


def _blocked_sources(issues: list[dict[str, Any]]) -> str:
    return "、".join(
        dict.fromkeys(
            str(key)
            for issue in issues
            if (key := issue.get("unit_id") or (issue.get("params") or {}).get("material_id"))
        )
    )


def final_cut_api_error(exc: FinalCutError) -> ApiError:
    """成片错误的摘要列出阻断的镜头和素材；结构化的问题清单与片段 ID 挂在诊断上。"""
    params = exc.params
    issues = params.get("issues") or []
    units = _blocked_sources(issues)
    values = {key: value for key, value in params.items() if key != "issues"}
    error = ApiError(exc.code, status_code=_FINAL_CUT_STATUS[exc.code], **values, units=units)
    if params:
        error.with_diagnostic(params)
    return error


class CreateEditTimelineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    source: Literal["script"] = Field(alias="from")
    name: str


class CopyEditTimelineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    revision: int | None = Field(default=None, ge=1, description="被复制的修订号；省略时复制最新修订")


class RenameEditTimelineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str


class RenderFinalCutBody(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    revision: int | None = Field(default=None, ge=1)
    narration: DraftNarration | None = None
    subtitles: SubtitleMode | None = None


class RenderSubmission(BaseModel):
    task_id: str | None
    deduped: bool
    artifact_path: str
    generation_batch: GenerationBatchReadModel


async def _submit_render(
    request: RenderTaskRequest, project_name: str, operation: str, user_id: str, queue: GenerationQueue
) -> RenderSubmission:
    batch = await enqueue_render_batch(
        request, project_name=project_name, operation=operation, caller=CallerContext(user_id, "webui"), queue=queue
    )
    (member,) = batch.members
    return RenderSubmission(
        task_id=member.task_id, deduped=member.deduped, artifact_path=request.artifact_path, generation_batch=batch
    )


class FinalCutStatusResponse(FinalCutStatus):
    download_url: str | None


class EditTimelineListResponse(BaseModel):
    timelines: tuple[TimelineSummary, ...]


@router.get("/projects/{project_name}/edit-timelines")
async def list_edit_timelines(
    project_name: str,
    service: EditTimelineServiceDep,
    episode: int | None = Query(None, ge=1),
) -> EditTimelineListResponse:
    try:
        return EditTimelineListResponse(timelines=await service.list_timelines(project_name, episode=episode))
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc


@router.post("/projects/{project_name}/episodes/{episode}/edit-timelines", status_code=201)
async def create_edit_timeline(
    project_name: str,
    episode: Annotated[int, PathParam(ge=1)],
    body: CreateEditTimelineRequest,
    service: EditTimelineServiceDep,
    user: CurrentUser,
) -> EditTimelineReadout:
    """按本集正式脚本新建，允许片段暂缺视频。"""
    try:
        with project_change_source("webui"):
            result = await service.create_from_script(
                project_name,
                episode=episode,
                name=body.name,
                author=RevisionAuthor(kind="creator", user_id=user.id),
            )
            if telemetry.enabled:
                await asyncio.to_thread(_record_retained_picks, project_name, result)
            return result
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc


def _record_retained_picks(project_name: str, timeline: EditTimelineReadout) -> None:
    try:
        vm = VersionManager(get_project_manager().get_project_path(project_name))
        current = vm.get_current_records_bulk(
            (kind, clip.unit_id)
            for clip in timeline.clips
            if clip.unit_id and clip.video_version
            for kind in ("videos", "reference_videos")
        )
        for row in current.values():
            if (row.get("evaluation") or {}).get("auto_selected"):
                telemetry.media_evaluation(auto_pick_kept=True)
    except Exception:
        logger.warning("Could not read timeline selection feedback")


@router.get("/projects/{project_name}/episodes/{episode}/edit-overview")
async def read_episode_edit_overview(
    project_name: str,
    episode: Annotated[int, PathParam(ge=1)],
    read_overview: EpisodeEditOverviewDep,
) -> EpisodeEditOverview:
    """一集的剪辑概况：剪辑时间线条数、最近修改那条的问题数，以及成片已落后的几条。"""
    try:
        return await read_overview(project_name, episode)
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc


@router.get("/projects/{project_name}/edit-timelines/{timeline_id}")
async def read_edit_timeline(
    project_name: str,
    timeline_id: str,
    service: EditTimelineServiceDep,
    revision: int | None = Query(None, ge=1),
) -> EditTimelineReadout:
    try:
        return await service.read(project_name, timeline_id, revision=revision)
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc


@router.post("/projects/{project_name}/edit-timelines/{timeline_id}/copy", status_code=201)
async def copy_edit_timeline(
    project_name: str,
    timeline_id: str,
    body: CopyEditTimelineRequest,
    service: EditTimelineServiceDep,
    user: CurrentUser,
) -> EditTimelineReadout:
    """把指定修订（缺省为最新修订）复制成同一集的新剪辑时间线，返回新时间线的第一个修订。"""
    try:
        with project_change_source("webui"):
            return await service.copy(
                project_name,
                timeline_id,
                name=body.name,
                revision=body.revision,
                author=RevisionAuthor(kind="creator", user_id=user.id),
            )
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc


@router.patch("/projects/{project_name}/edit-timelines/{timeline_id}")
async def rename_edit_timeline(
    project_name: str,
    timeline_id: str,
    body: RenameEditTimelineRequest,
    service: EditTimelineServiceDep,
) -> TimelineSummary:
    """改显示名：不产生修订，成片与剪映草稿不因此过期。"""
    try:
        with project_change_source("webui"):
            return await service.rename(project_name, timeline_id, name=body.name)
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc


@router.get("/projects/{project_name}/edit-timelines/{timeline_id}/revisions")
async def list_edit_timeline_revisions(
    project_name: str,
    timeline_id: str,
    service: EditTimelineServiceDep,
) -> RevisionHistory:
    try:
        return await service.list_revisions(project_name, timeline_id)
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc


class TrimRescueBody(BaseModel):
    resource_type: Literal["videos", "reference_videos"]
    resource_id: str
    expected_video_version: int = Field(
        ge=1, strict=True, validation_alias=AliasChoices("expected_video_version", "version")
    )
    use_recommended_out: Literal[True] = True
    base_revision: int = Field(ge=1)


@router.post("/projects/{project_name}/edit-timelines/{timeline_id}/trim-rescue")
async def trim_rescue(
    project_name: str, timeline_id: str, body: TrimRescueBody, service: EditTimelineServiceDep, user: CurrentUser
) -> EditTimelineWriteResult:
    target = (body.resource_type, body.resource_id, body.expected_video_version)
    vm = VersionManager(await asyncio.to_thread(get_project_manager().get_project_path, project_name))
    evaluation = await asyncio.to_thread(vm.get_evaluation, *target)
    try:
        if (
            not evaluation
            or evaluation.dismissed
            or evaluation.verdict != "trim_recoverable"
            or not evaluation.recommended_out_sec
        ):
            raise EditTimelineError("recommendation_conflict", "当前版本没有裁尾建议", action="reread_timeline")
        out = evaluation.recommended_out_sec
        read = await service.read(project_name, timeline_id)
        operations = []
        for clip in read.clips:
            if clip.source_kind != "shot" or clip.unit_id != body.resource_id:
                continue
            if clip.video_resource_type != body.resource_type or clip.video_version != body.expected_video_version:
                raise EditTimelineError("video_version_conflict", "视频版本已变更", action="reread_timeline")
            start = clip.trim.source_in if clip.trim else 0.0
            end = clip.trim.source_out if clip.trim else clip.source_duration
            if start >= out:
                raise BadRequestError("trim_rescue_split_tail", clip=clip.id)
            if end and out < end:
                operations.append(
                    SetTrim(
                        op="set_trim",
                        clip=clip.id,
                        expected_video_version=body.expected_video_version,
                        use_recommended_out=True,
                        trim=TrimSpec(source_in=start, source_out=out),
                    )
                )
        if not operations:
            raise EditTimelineError("recommendation_conflict", "没有可收紧的片段", action="reread_timeline")
        with project_change_source("webui"):
            result = await service.edit(
                project_name,
                timeline_id,
                base_revision=body.base_revision,
                summary=f"裁尾至 {out} 秒",
                operations=operations,
                author=RevisionAuthor(kind="creator", user_id=user.id),
            )
        telemetry.media_evaluation(trim_rescue_applied=True)
        return result
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc


@router.post("/projects/{project_name}/edit-timelines/{timeline_id}/edit")
async def edit_timeline(
    project_name: str,
    timeline_id: str,
    body: EditTimelineBody,
    service: EditTimelineServiceDep,
    user: CurrentUser,
) -> EditTimelineWriteResult:
    try:
        with project_change_source("webui"):
            return await body.apply(service, project_name, timeline_id, RevisionAuthor(kind="creator", user_id=user.id))
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc


@router.post("/projects/{project_name}/edit-timelines/{timeline_id}/restore")
async def restore_edit_timeline_revision(
    project_name: str,
    timeline_id: str,
    body: RestoreTimelineBody,
    service: EditTimelineServiceDep,
    user: CurrentUser,
) -> EditTimelineWriteResult:
    """回滚：以旧修订的内容追加一个新修订，历史不改写。"""
    try:
        with project_change_source("webui"):
            result = await service.restore(
                project_name,
                timeline_id,
                base_revision=body.base_revision,
                revision=body.revision,
                author=RevisionAuthor(kind="creator", user_id=user.id),
            )
        telemetry.rework("timeline_restore", project_name, timeline_id)
        return result
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc


@router.delete("/projects/{project_name}/edit-timelines/{timeline_id}", status_code=204)
async def delete_edit_timeline(
    project_name: str,
    timeline_id: str,
    service: EditTimelineServiceDep,
    queue: GenerationQueueDep,
    user: CurrentUser,
) -> Response:
    """删除剪辑时间线及其成片与剪映草稿；仍有渲染任务在排队或执行时拒绝，等任务结束后再删。"""
    for task_type, resource_ids in timeline_render_resource_ids(timeline_id).items():
        active = await queue.get_active_tasks_for_resources(
            project_name=project_name, task_type=task_type, resource_ids=resource_ids, user_id=user.id
        )
        if active:
            raise ApiError("edit_timeline_render_in_progress", status_code=409, task_id=active[0]["task_id"])
    try:
        with project_change_source("webui"):
            await service.delete(project_name, timeline_id)
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc
    return Response(status_code=204)


@router.get("/projects/{project_name}/edit-timelines/{timeline_id}/preview-media")
async def read_edit_timeline_preview_media(
    project_name: str,
    timeline_id: str,
    service: TimelinePreviewServiceDep,
    revision: int | None = None,
) -> TimelinePreviewMedia:
    try:
        return await service.media(project_name, timeline_id, revision=revision)
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc


@router.post("/projects/{project_name}/edit-timelines/{timeline_id}/final-cut", status_code=202)
async def render_final_cut(
    project_name: str,
    timeline_id: str,
    service: FinalCutServiceDep,
    queue: GenerationQueueDep,
    user: CurrentUser,
    body: RenderFinalCutBody | None = None,
) -> RenderSubmission:
    """先按所选版本检查阻断问题再入队；``revision`` 省略时渲染提交时的最新修订。"""
    request_body = body or RenderFinalCutBody()
    try:
        check = await service.check(
            project_name,
            timeline_id,
            revision=request_body.revision,
            narration=request_body.narration,
            subtitles=request_body.subtitles,
        )
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc
    except FinalCutError as exc:
        raise final_cut_api_error(exc) from exc
    request = final_cut_task_request(
        episode=check.episode, timeline_id=check.timeline_id, revision=check.revision, variant=check.variant
    )
    return await _submit_render(request, project_name, "render_final_cut", user.id, queue)


@router.get("/projects/{project_name}/edit-timelines/{timeline_id}/final-cut")
async def read_final_cut(
    project_name: str,
    timeline_id: str,
    service: FinalCutServiceDep,
    narration: DraftNarration | None = Query(None, description="旁白版本；省略时按项目取默认版本"),
    subtitles: SubtitleMode | None = Query(None, description="字幕方式；省略时为烧入字幕"),
) -> FinalCutStatusResponse:
    """成片现状；stale 的成片仍可下载，``download_url`` 只在文件存在时给出。"""
    try:
        status = await service.status(project_name, timeline_id, narration=narration, subtitles=subtitles)
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc
    download_url = (
        final_cut_download_url(project_name, status.artifact_path, status.version)
        if status.version is not None
        else None
    )
    return FinalCutStatusResponse(**status.model_dump(), download_url=download_url)


@router.post("/projects/{project_name}/edit-timelines/{timeline_id}/download/token")
def create_render_token(
    project_name: str, timeline_id: str, body: RenderDownload, locale: Locale, user: CurrentUser, response: Response
) -> dict[str, str | int]:
    """签发一次下载所选文件的凭证。"""
    response.headers["Cache-Control"] = "no-store"
    return {
        "download_token": issue_render_token(project_name, timeline_id, body, locale),
        "expires_in": DOWNLOAD_TOKEN_EXPIRY_SECONDS,
    }


def _download_directory() -> Iterator[Path]:
    # 请求结束（含发送中断）后再释放快照。
    with tempfile.TemporaryDirectory(prefix="arcreel-render-") as directory:
        yield Path(directory)


@self_auth_router.get("/projects/{project_name}/edit-timelines/{timeline_id}/final-cut/download")
async def download_final_cut(
    project_name: str,
    timeline_id: str,
    service: FinalCutServiceDep,
    directory: Annotated[Path, Depends(_download_directory, scope="request")],
    narration: DraftNarration,
    subtitles: SubtitleMode,
    download_token: str,
    _t: Translator,
    version: int = Query(ge=1),
) -> FileResponse:
    file = CutDownload(kind="final_cut", version=version, narration=narration, subtitles=subtitles)
    await _check_download_token(download_token, project_name, timeline_id, file, _t)
    try:
        result = await run_sync_transaction(
            service.snapshot,
            project_name,
            timeline_id,
            directory,
            variant=FinalCutVariant(narration, subtitles),
            version=version,
        )
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc
    if result is None:
        raise HTTPException(status_code=404)
    path, filename = result
    telemetry.record(
        "delivery_completed",
        {"project_hash": telemetry.anon_ref(project_name), "kind": "final_cut", "step": "downloaded", "ok": True},
    )
    return FileResponse(path, media_type="video/mp4", filename=filename, headers={"Cache-Control": "no-store"})


class ExportJianyingDraftBody(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    revision: int | None = Field(default=None, ge=1)
    narration: DraftNarration | None = None


_JIANYING_DRAFT_STATUS: dict[str, int] = {
    "jianying_draft_narration_unavailable": 422,
    "jianying_draft_blocked": 409,
    "jianying_draft_empty": 422,
    "jianying_draft_not_exported": 404,
    "jianying_draft_invalid": 409,
}


def jianying_draft_api_error(exc: JianyingDraftError) -> ApiError:
    """剪映草稿错误的摘要列出阻断的镜头和素材；结构化的问题清单挂在诊断上。"""
    params = dict(exc.params)
    issues = params.pop("issues", None)
    if issues is not None:
        params["units"] = _blocked_sources(issues)
    error = ApiError(exc.code, status_code=_JIANYING_DRAFT_STATUS[exc.code], **params)
    if issues is not None:
        error.with_diagnostic({"issues": issues})
    return error


@router.post("/projects/{project_name}/edit-timelines/{timeline_id}/jianying-draft", status_code=202)
async def export_jianying_draft(
    project_name: str,
    timeline_id: str,
    service: JianyingDraftServiceDep,
    queue: GenerationQueueDep,
    user: CurrentUser,
    body: ExportJianyingDraftBody | None = None,
) -> RenderSubmission:
    """先检查阻断问题再入队；``revision`` 省略时导出提交时的最新修订。"""
    request_body = body or ExportJianyingDraftBody()
    try:
        check = await service.check(
            project_name, timeline_id, narration=request_body.narration, revision=request_body.revision
        )
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc
    except JianyingDraftError as exc:
        raise jianying_draft_api_error(exc) from exc
    request = jianying_draft_task_request(
        episode=check.episode,
        timeline_id=check.timeline_id,
        revision=check.revision,
        narration=check.narration,
    )
    return await _submit_render(request, project_name, "export_jianying_draft", user.id, queue)


@router.get("/projects/{project_name}/edit-timelines/{timeline_id}/jianying-draft")
async def read_jianying_draft(
    project_name: str,
    timeline_id: str,
    service: JianyingDraftServiceDep,
    narration: DraftNarration | None = Query(None, description="旁白版本；省略时按项目取默认版本"),
) -> JianyingDraftStatus:
    """剪映草稿现状：current、stale（已落后于剪辑时间线，仍可下载）或 missing（还没导出过）。"""
    try:
        return await service.status(project_name, timeline_id, narration=narration)
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc


def _draft_root(value: str, _t: Translator) -> str:
    if not value or not value.strip():
        raise HTTPException(status_code=422, detail=_t("jianying_path_invalid"))
    if len(value) > 1024:
        raise HTTPException(status_code=422, detail=_t("jianying_path_too_long"))
    if any(ord(character) < 32 for character in value):
        raise HTTPException(status_code=422, detail=_t("jianying_path_illegal"))
    return value.strip()


@self_auth_router.get("/projects/{project_name}/edit-timelines/{timeline_id}/jianying-draft/download")
async def download_jianying_draft(
    project_name: str,
    timeline_id: str,
    _t: Translator,
    service: JianyingDraftServiceDep,
    directory: Annotated[Path, Depends(_download_directory, scope="request")],
    download_token: str,
    draft_path: str = Query(..., description="用户本机的剪映草稿目录"),
    version: int | None = Query(None, ge=1, description="下载时预期的草稿文件版号"),
    jianying_version: Literal["5", "6"] = Query("6", description="剪映版本：6 表示 6 及以上，5 表示 5.x"),
    narration: DraftNarration | None = Query(None, description="旁白版本；省略时按项目取默认版本"),
) -> FileResponse:
    """下载已登记的剪映草稿：本机草稿目录与剪映版本在此代入，过期的草稿照常可下载。"""
    file = None
    if version is not None:
        if narration is None:
            raise HTTPException(status_code=422)
        file = DraftDownload(
            kind="jianying_draft",
            version=version,
            narration=narration,
            draft_path=draft_path,
            jianying_version=jianying_version,
        )
    locale = await _check_download_token(download_token, project_name, timeline_id, file, _t)
    root = _draft_root(draft_path, _t)
    try:
        package, name = await service.package_download(
            project_name,
            timeline_id,
            narration=narration,
            directory=directory,
            version=version,
            draft_root=root,
            jianying_version=jianying_version,
            translate=partial(_, locale=locale) if locale else _t,
        )
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc
    except JianyingDraftError as exc:
        raise jianying_draft_api_error(exc) from exc
    telemetry.record(
        "delivery_completed",
        {"project_hash": telemetry.anon_ref(project_name), "kind": "jianying_draft", "step": "downloaded", "ok": True},
    )
    return FileResponse(
        package, media_type="application/zip", filename=f"{name}.zip", headers={"Cache-Control": "no-store"}
    )


async def _check_download_token(
    download_token: str, project_name: str, timeline_id: str, file: RenderDownload | None, _t: Translator
) -> str | None:
    try:
        if file is None:
            # 仅旧客户端的无版号剪映下载沿用项目凭证。
            verify_download_token(download_token, project_name)
            return None
        return await run_sync_transaction(consume_render_token, download_token, project_name, timeline_id, file)
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(status_code=401, detail=_t("download_expired")) from exc
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=_t("download_token_mismatch")) from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(status_code=401, detail=_t("download_token_invalid")) from exc


async def _storyboards(
    project_name: str, timeline_id: str, kind: StoryboardFormat, revision: int | None = None
) -> StoryboardExport:
    try:
        return await prepare_export(get_project_manager(), project_name, timeline_id, revision, kind)
    except EditTimelineError as exc:
        raise edit_timeline_api_error(exc) from exc


@router.get("/projects/{project_name}/edit-timelines/{timeline_id}/storyboards/{kind}")
async def storyboard_status(
    project_name: str, timeline_id: str, kind: StoryboardFormat, revision: int | None = Query(None, ge=1)
) -> dict[str, Any]:
    export = await _storyboards(project_name, timeline_id, kind, revision)
    return await asyncio.to_thread(export.status)


@router.post("/projects/{project_name}/edit-timelines/{timeline_id}/storyboards/{kind}", status_code=202)
async def export_storyboards(
    project_name: str,
    timeline_id: str,
    kind: StoryboardFormat,
    queue: GenerationQueueDep,
    user: CurrentUser,
    revision: int = Query(ge=1),
) -> RenderSubmission:
    export = await _storyboards(project_name, timeline_id, kind, revision)
    try:
        export.check()
    except FinalCutError as exc:
        raise final_cut_api_error(exc) from exc
    request = RenderTaskRequest(
        task_type=RENDER_STORYBOARD_TASK_TYPE,
        resource_id=f"{timeline_id}.{kind}",
        artifact_key=export.key.encode(),
        artifact_path=export.path,
        payload={
            "timeline_id": timeline_id,
            "revision": revision,
            "format": kind.value,
            "basis_digest": export.basis.digest,
        },
    )
    return await _submit_render(request, project_name, RENDER_STORYBOARD_TASK_TYPE, user.id, queue)


@self_auth_router.get("/projects/{project_name}/edit-timelines/{timeline_id}/storyboards/{kind}/download")
async def download_storyboards(
    project_name: str,
    timeline_id: str,
    kind: StoryboardFormat,
    download_token: str,
    _t: Translator,
    version: Annotated[int, Query(ge=1)],
    directory: Annotated[Path, Depends(_download_directory, scope="request")],
    revision: int | None = Query(None, ge=1),
) -> FileResponse:
    file = BoardDownload(kind=kind, version=version, revision=revision)
    await _check_download_token(download_token, project_name, timeline_id, file, _t)
    export = await _storyboards(project_name, timeline_id, kind)
    path = await run_sync_transaction(export.snapshot, directory, version=version, revision=revision)
    if path is None:
        raise HTTPException(status_code=404)
    telemetry.record(
        "delivery_completed",
        {"project_hash": telemetry.anon_ref(project_name), "kind": kind, "step": "downloaded", "ok": True},
    )
    return await asyncio.to_thread(FileResponse, path, filename=path.name, headers={"Cache-Control": "no-store"})
