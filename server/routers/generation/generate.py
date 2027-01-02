"""
生成 API 路由

处理分镜图、视频、角色图、线索图的生成请求。
所有生成请求入队到 GenerationQueue，由 GenerationWorker 异步执行。

错误处理：路由函数体只保留 happy path。领域异常（``lib.infra.api_errors``）与 lib 层异常
（``FileNotFoundError`` / ``ScriptEditError`` / ``TaskSpecValidationError`` / 未预期异常）
由 app 级 exception handler 统一映射为 HTTP 响应并脱敏（见 ``server/http/error_handlers.py``）。
"""

import asyncio
import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import UploadFile

from lib.artifacts.artifact_activation import (
    active_artifact_currency_resolver,
    artifact_is_usable,
    resolve_artifact_episode,
    resolve_usable_storyboard_video_inputs,
)
from lib.artifacts.artifact_manifest import ArtifactKey
from lib.backends.image_errors import ImageCapabilityError
from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import (
    ConfigResolver,
    ImageBucketCapabilityError,
    NoAvailableProviderError,
    VideoGenerationType,
    video_bucket_for_generation_mode,
)
from lib.generation.asset_admission import AssetTarget, idle_asset_write
from lib.generation.generation_queue import get_generation_queue
from lib.generation.generation_queue_client import TaskSpec
from lib.generation.spec import resolve_target_settings
from lib.generation.video_request_facts import (
    VideoRequestFactsFailure,
    storyboard_duration_failure,
)
from lib.infra.api_errors import BadRequestError, ConflictError, NotFoundError, UnprocessableError
from lib.infra.async_thread import run_noninterruptible_sync, run_sync_transaction
from lib.infra.json_io import domain_error_on_value_error
from lib.infra.path_safety import safe_exists, safe_join
from lib.project.asset_derivatives import DERIVATIVE_TASK_TYPES, DerivativeSheetSource, resolve_derivative_sheet_source
from lib.project.asset_types import ASSET_SPECS, normalize_asset_name, resolve_asset_key, validate_asset_name
from lib.project.project_change_hints import project_change_source
from lib.project.project_manager import get_project_manager, is_reference_video_project
from lib.prompts.prompt_builders import build_derivative_prompt
from lib.script.script_editor import resolve_items
from lib.script.script_models import get_generated_assets, is_pending_authoring
from lib.script.script_skeleton import resolve_script_kind
from lib.script.storyboard_sequence import (
    EndFrameImageUnavailable,
    StoryboardImageUnavailable,
    find_storyboard_item,
    get_storyboard_items,
)
from lib.speech.narration_config import NarrationConfigError, TtsSynthesisSettings, tts_group_fields
from lib.speech.narration_delivery import canonical_narration_text
from lib.speech.speech_composition import SpeechMode, admit_script_unit
from lib.speech.voice_preview import REFERENCE_MAX_BYTES, discard_voice_upload
from lib.video_runtime.resolution import read_video_request_facts
from server.http.auth import CurrentUser
from server.http.i18n import Translator
from server.routers._validators import require_audio_switch_supported, require_video_bucket_capability
from server.services.admission.image_references import (
    check_asset_image_limit,
    check_storyboard_image_limit,
    reference_image_limit,
    require_i2i_external_image_supply_if_needed,
)
from server.services.admission.reference_admission import require_admitted_storyboard_references
from server.services.assets.voice_samples import VOICE_SAMPLE_TEXT_MAX_LENGTH as VOICE_SAMPLE_TEXT_MAX_LENGTH
from server.services.assets.voice_samples import (
    VoiceSampleInput,
    install_voice_sample,
    voice_sample_payload,
)
from server.services.media.batch_submission import submit_web_task, submit_web_tasks
from server.services.tasks.generation_context import AudioLaneRequest, resolve_generation_context
from server.services.tasks.image_edit_tasks import (
    EDITABLE_RESOURCE_TYPES,
    resolve_usable_image_edit_source,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _resolve_request_artifact_episode(
    project: dict,
    script: dict,
    script_file: str,
) -> int:
    """Validate the submitted script's live project binding before enqueue."""

    with domain_error_on_value_error(lambda _exc: BadRequestError("invalid_script_file", name=script_file)):
        return resolve_artifact_episode(
            project=project,
            script=script,
            script_filename=script_file,
        )


class GenerateStoryboardRequest(BaseModel):
    count: int = Field(default=1, ge=1, le=8, strict=True)
    prompt: str
    script_file: str


class GenerateVideoRequest(BaseModel):
    count: int = Field(default=1, ge=1, le=8, strict=True)
    model_config = ConfigDict(extra="forbid")

    prompt: str
    script_file: str
    duration_seconds: int | None = Field(default=None, gt=0)
    seed: int | None = None


class GenerateTtsRequest(BaseModel):
    script_file: str


class ConfirmVoiceSampleRequest(BaseModel):
    task_id: str


class EditImageRequest(BaseModel):
    resource_type: str
    resource_id: str
    instruction: str
    script_file: str | None = None


def _submission_message(result: dict, translate: Translator, submitted: str) -> str:
    if result["deduped"]:
        return translate("generation_task_existing")
    if not result["success"]:
        problem = result["generation_batch"].members[0].problem
        return translate(problem.code if problem else "generation_enqueue_failed")
    return submitted


@router.post("/projects/{project_name}/generate/storyboard/{segment_id}")
async def generate_storyboard(
    project_name: str,
    segment_id: str,
    req: GenerateStoryboardRequest,
    user: CurrentUser,
    _t: Translator,
):
    """
    提交分镜图生成任务到队列，立即返回 task_id。

    生成由 GenerationWorker 异步执行，状态通过 SSE 推送。
    """

    def _sync():
        pm_local = get_project_manager()
        project = pm_local.load_project(project_name)
        script = pm_local.load_script(project_name, req.script_file)
        _resolve_request_artifact_episode(project, script, req.script_file)
        items, id_field, _, _, _ = get_storyboard_items(script)
        resolved = find_storyboard_item(items, id_field, segment_id)
        if resolved is None:
            raise NotFoundError("segment_not_found", id=segment_id)
        if resolved[0].get("image_prompt") is None:
            raise ConflictError("script_prompt_pending", segment_id=segment_id)
        require_admitted_storyboard_references(project, [resolved[0]])

        return (
            resolve_target_settings(project, resolved[0]),
            resolved[0].get("shot_reference"),
            script,
            pm_local.get_project_path(project_name),
        )

    project, shot_reference, script, path = await run_sync_transaction(_sync)
    queue = get_generation_queue()
    maximum, model = await reference_image_limit(project_name, project, path)

    try:
        ref_count = await run_sync_transaction(
            check_storyboard_image_limit,
            project,
            script,
            path,
            resource_id=segment_id,
            limit=(maximum, model),
        )
    except ImageCapabilityError as exc:
        raise BadRequestError(exc.code, **exc.params).with_diagnostic({"code": exc.code, "params": exc.params}) from exc
    await require_i2i_external_image_supply_if_needed(project, has_references=ref_count > 0)

    spec = TaskSpec.from_request(
        task_type="storyboard",
        extra_payload={"shot_reference": shot_reference},
        media_type="image",
        resource_id=segment_id,
        prompt=req.prompt,
        script_file=req.script_file,
    )

    result = await submit_web_task(queue, project_name, user.id, spec, count=req.count)

    return {
        **result,
        "message": _submission_message(
            result,
            _t,
            _t("storyboard_task_submitted", segment_id=segment_id),
        ),
    }


@router.post("/projects/{project_name}/generate/video/{segment_id}")
async def generate_video(
    project_name: str,
    segment_id: str,
    req: GenerateVideoRequest,
    user: CurrentUser,
    _t: Translator,
):
    """
    提交视频生成任务到队列，立即返回 task_id。

    需要先有分镜图作为起始帧。生成由 GenerationWorker 异步执行。

    仅服务分镜图生视频：参考生视频没有分镜图这一步，在此拒绝并指引换入口。
    """

    def _sync() -> tuple[dict, dict]:
        pm_local = get_project_manager()
        project = pm_local.load_project(project_name)
        project_path = pm_local.get_project_path(project_name)

        if is_reference_video_project(project):
            raise ConflictError("video_route_is_reference_video")

        script = pm_local.load_script(project_name, req.script_file)
        artifact_episode = _resolve_request_artifact_episode(project, script, req.script_file)
        items, id_field, _, _, _ = get_storyboard_items(script)
        resolved = find_storyboard_item(items, id_field, segment_id)
        if resolved is None:
            raise NotFoundError("segment_not_found", id=segment_id)
        require_admitted_storyboard_references(project, [resolved[0]])
        admission = admit_script_unit(resolve_script_kind(script), resolved[0])
        if not admission.allowed:
            raise HTTPException(status_code=409, detail=admission.to_dict())
        if is_pending_authoring(resolved[0]) or resolved[0].get("video_prompt") is None:
            raise ConflictError("script_prompt_pending", segment_id=segment_id)
        try:
            resolve_usable_storyboard_video_inputs(
                project_path=project_path,
                project=project,
                episode=artifact_episode,
                resource_id=segment_id,
                item=resolved[0],
            )
        except EndFrameImageUnavailable:
            raise BadRequestError("invalid_end_frame_image_path", segment_id=segment_id) from None
        except StoryboardImageUnavailable:
            raise BadRequestError("generate_storyboard_first", segment_id=segment_id) from None
        except ValueError:
            raise BadRequestError("invalid_storyboard_image_path", segment_id=segment_id) from None
        return resolve_target_settings(project, resolved[0]), resolved[0]

    project, item = await run_sync_transaction(_sync)

    _video_bucket = video_bucket_for_generation_mode(project.get("generation_mode"))
    await require_video_bucket_capability(project, _video_bucket)
    await require_audio_switch_supported(project, _video_bucket)
    from lib.db import async_session_factory

    facts = await read_video_request_facts(
        project,
        route="storyboard",
        generation_type=_video_bucket,
        resolver=ConfigResolver(async_session_factory),
        uses_end_frame=bool(item.get("end_frame_image")),
    )
    if isinstance(facts, VideoRequestFactsFailure):
        if item.get("end_frame_image"):
            raise UnprocessableError(facts.code, **facts.parameters())
    else:
        duration = req.duration_seconds if req.duration_seconds is not None else item.get("duration_seconds")
        if duration is None:
            duration = project.get("default_duration")
        if (failure := storyboard_duration_failure(facts, duration)) is not None:
            raise UnprocessableError(failure.code, **failure.parameters())
    await _require_video_external_image_supply_if_needed(
        project,
        _video_bucket,
        has_end_image=bool(item.get("end_frame_image")),
    )

    extra_payload: dict[str, object] = {
        "seed": req.seed,
        "duration_seconds": req.duration_seconds,
    }
    if req.duration_seconds is not None:
        extra_payload["generation_options"] = {"media_type": "video", "duration_seconds": req.duration_seconds}
    spec = TaskSpec.from_request(
        task_type="video",
        media_type="video",
        resource_id=segment_id,
        prompt=req.prompt,
        script_file=req.script_file,
        extra_payload=extra_payload,
    )

    result = await submit_web_task(get_generation_queue(), project_name, user.id, spec, count=req.count)

    return {
        **result,
        "message": _submission_message(
            result,
            _t,
            _t("video_task_submitted", segment_id=segment_id),
        ),
    }


async def _require_audio_provider_configured(project: dict) -> str:
    """未配置任何 audio 供应商时直接 400，让用户在生成入口就看到清晰提示。

    解析失败（无全局默认且 auto-resolve 找不到 ready 的 audio 供应商）即视为未配置；
    解析成功但凭证失效等运行期错误与图片/视频一致，留给 worker 在任务面板暴露。
    返回解析出的 provider_id，入队时直接复用，避免每段重复解析。
    """
    from lib.db import async_session_factory
    from lib.video_runtime.audio import AudioRuntime

    try:
        resolved = await AudioRuntime(ConfigResolver(async_session_factory)).read_identity(project)
    except ModelNotInCatalogError:
        raise
    except NoAvailableProviderError as exc:
        raise BadRequestError("audio_default_model_not_set") from exc
    except ValueError as exc:
        raise BadRequestError("audio_provider_not_configured") from exc
    return resolved.provider_id


async def _require_project_tts(project: dict) -> TtsSynthesisSettings:
    """冻结当前项目生效的旁白执行组，单条与批量入队共用。"""

    try:
        from lib.db import async_session_factory

        return await ConfigResolver(async_session_factory).resolve_tts_synthesis_settings(project)
    except NarrationConfigError as exc:
        raise BadRequestError(exc.code) from exc


def _tts_spec(segment_id: str, script_file: str, settings: TtsSynthesisSettings) -> TaskSpec:
    spec = TaskSpec.from_request(
        task_type="tts",
        media_type="audio",
        resource_id=segment_id,
        script_file=script_file,
        extra_payload={"tts_settings": tts_group_fields(settings)},
    )
    spec.advisory_provider_id = settings.provider_id
    return spec


@router.post("/projects/{project_name}/generate/tts/{segment_id}")
async def generate_tts(
    project_name: str,
    segment_id: str,
    req: GenerateTtsRequest,
    user: CurrentUser,
    _t: Translator,
):
    """显式提交一个 narrator-owned unit 的旁白配音任务。"""

    def _sync() -> dict:
        pm_local = get_project_manager()
        _project = pm_local.load_project(project_name)
        script = pm_local.load_script(project_name, req.script_file)
        _resolve_request_artifact_episode(_project, script, req.script_file)
        items, id_field, kind = resolve_items(script)
        resolved = find_storyboard_item(items, id_field, segment_id)
        if resolved is None:
            raise NotFoundError("segment_not_found", id=segment_id)
        item = resolved[0]
        admission = admit_script_unit(kind, item)
        narration_text = canonical_narration_text(admission.preparation)
        if not admission.allowed:
            if not narration_text:
                raise BadRequestError("tts_narration_text_missing", segment_id=segment_id)
            raise HTTPException(status_code=409, detail=admission.to_dict())
        if admission.mode is not SpeechMode.NARRATOR_VOICEOVER or not narration_text:
            raise BadRequestError("tts_not_applicable", segment_id=segment_id)
        return _project

    project = await run_sync_transaction(_sync)

    settings = await _require_project_tts(project)

    result = await submit_web_task(
        get_generation_queue(),
        project_name,
        user.id,
        _tts_spec(segment_id, req.script_file, settings),
        provider_id=settings.provider_id,
    )
    return {
        **result,
        "message": _submission_message(
            result,
            _t,
            _t("tts_task_submitted", segment_id=segment_id),
        ),
    }


@router.post("/projects/{project_name}/generate/tts")
async def generate_tts_batch(
    project_name: str,
    req: GenerateTtsRequest,
    user: CurrentUser,
    _t: Translator,
):
    """批量提交旁白配音任务：只入队缺少 narration_audio 的 narrator-owned 单元。"""

    def _sync() -> tuple[dict, list[str]]:
        pm_local = get_project_manager()
        _project = pm_local.load_project(project_name)
        script = pm_local.load_script(project_name, req.script_file)
        items, id_field, kind = resolve_items(script)
        episode = _resolve_request_artifact_episode(_project, script, req.script_file)
        currency = active_artifact_currency_resolver(pm_local.get_project_path(project_name), _project)
        missing: list[str] = []
        for item in items:
            admission = admit_script_unit(kind, item)
            if not admission.allowed or admission.mode is not SpeechMode.NARRATOR_VOICEOVER:
                continue
            if not canonical_narration_text(admission.preparation):
                continue
            seg_id = item.get(id_field)
            if seg_id and not artifact_is_usable(
                currency,
                ArtifactKey.episode_audio(episode, str(seg_id)),
                get_generated_assets(item).get("narration_audio"),
            ):
                missing.append(str(seg_id))
        return _project, missing

    project, missing_ids = await run_sync_transaction(_sync)
    settings = await _require_project_tts(project)

    if not missing_ids:
        return {
            "success": True,
            "task_ids": [],
            "task_ids_by_segment": {},
            "deduped": False,
            "message": _t("tts_batch_none_missing"),
        }

    batch = await submit_web_tasks(
        get_generation_queue(),
        project_name,
        user.id,
        [_tts_spec(seg_id, req.script_file, settings) for seg_id in missing_ids],
    )
    task_ids_by_segment = {m.unit_id: m.task_id for m in batch.members if m.task_id}
    task_ids = list(task_ids_by_segment.values())
    failures = [f"{m.unit_id} · {_t(m.problem.code)}" for m in batch.members if m.problem]
    messages = [_t("tts_batch_submitted", count=len(task_ids))] if task_ids else []
    return {
        "success": not failures,
        "generation_batch": batch,
        "task_ids": task_ids,
        "task_ids_by_segment": task_ids_by_segment,
        "deduped": bool(task_ids) and all(m.deduped for m in batch.members),
        "message": "\n".join([*messages, *failures]),
    }


async def _voice_sample_input(request: Request) -> tuple[VoiceSampleInput, tuple[str, bytes] | None]:
    try:
        if not request.headers.get("content-type", "").startswith("multipart/form-data"):
            return VoiceSampleInput.model_validate(await request.json()), None
        async with request.form(max_files=1) as form:
            fields = dict(form)
            file = fields.pop("reference_audio", None)
            value = VoiceSampleInput.model_validate(fields)
            if not isinstance(file, UploadFile) or value.voice_source_kind != "reference":
                raise BadRequestError("voice_sample_reference_invalid")
            return value, (Path(file.filename or "").suffix.lower(), await file.read(REFERENCE_MAX_BYTES + 1))
    except ValueError as exc:
        raise BadRequestError("voice_sample_invalid") from exc


@router.get("/projects/{project_name}/audio-backend/voices")
async def get_audio_backend_voices(project_name: str, _t: Translator):
    """返回当前项目实际生效的 audio backend 音色枚举，供 TTS 试听弹窗选择音色。

    未配置任何 audio 供应商时返回 configured=false + 空列表，不 400——前端据此禁用
    生成入口而非报错，与角色卡「audio_backend 未配置该入口不可用」的口径一致。
    """
    project = await asyncio.to_thread(get_project_manager().load_project, project_name)
    try:
        await _require_audio_provider_configured(project)
    except BadRequestError:
        return {"configured": False, "provider_id": None, "model": None, "voices": []}

    ctx = await resolve_generation_context(
        project_name,
        None,
        project=project,
        audio=AudioLaneRequest(include_voices=True),
    )
    audio = ctx.audio
    return {
        "configured": True,
        "provider_id": audio.provider_model.provider_id,
        "model": audio.backend_model,
        "supported_voice_sources": sorted(audio.capabilities.supported_voice_sources),
        "supports_direction": audio.capabilities.supports_direction,
        "closed_voices": audio.capabilities.closed_voices,
        "voices_unavailable": audio.voices_unavailable,
        "voices": [
            {
                "id": v.id,
                "label": _t(v.label)
                if (not audio.capabilities.supports_dynamic_voices or audio.voices_unavailable)
                else v.label,
            }
            for v in audio.voices
        ],
    }


@router.post("/projects/{project_name}/characters/{name}/voice-sample")
async def generate_character_voice_sample(
    project_name: str,
    name: str,
    request: Request,
    user: CurrentUser,
    _t: Translator,
):
    """提交角色 TTS 试听样本生成任务：文本/音色显式传入，不落回全局旁白配置。

    生成产物是预览件，仅在 confirm 端点被显式提升为角色 reference_audio；本端点
    只负责入队，走既有 audio 生成通道（并发/限速/记账与旁白配音完全同一套）。
    """
    req, upload = await _voice_sample_input(request)

    def _sync() -> tuple[dict, str, Path]:
        pm_local = get_project_manager()
        project = pm_local.load_project(project_name)
        try:
            char_name = validate_asset_name(name)
        except ValueError as exc:
            raise BadRequestError("asset_invalid_name", name=name) from exc
        canonical = resolve_asset_key(project.get("characters"), char_name)
        if canonical is None:
            raise NotFoundError("character_not_found", name=char_name)
        return project, canonical, pm_local.get_project_path(project_name)

    project, char_name, project_dir = await asyncio.to_thread(_sync)
    provider_id = await _require_audio_provider_configured(project)

    payload = await voice_sample_payload(req, project["characters"][char_name], project_dir, upload)
    result = None
    try:
        spec = TaskSpec.from_request(
            task_type="voice_sample",
            media_type="audio",
            resource_id=char_name,
            prompt=req.text.strip() or char_name,
            extra_payload=payload,
            source="webui",
        )
        result = await submit_web_task(get_generation_queue(), project_name, user.id, spec, provider_id=provider_id)
    finally:
        if (not result or not result.get("task_id") or result.get("deduped")) and (
            staged := payload.get("reference_audio_path")
        ):
            await run_noninterruptible_sync(discard_voice_upload, project_dir, staged)
    return {
        **result,
        "message": _submission_message(
            result,
            _t,
            _t("voice_sample_task_submitted", name=char_name),
        ),
    }


@router.post("/projects/{project_name}/characters/{name}/voice-sample/confirm")
async def confirm_character_voice_sample(
    project_name: str,
    name: str,
    req: ConfirmVoiceSampleRequest,
    _t: Translator,
):
    """把已生成、已试听的 TTS 样本提升为角色 reference_audio；不确认不落资产。

    只信一个 task_id 指向的 voice_sample 任务结果，不接受客户端直传文件路径——
    产物已在执行层过一遍与上传同口径的格式/时长/大小校验（见
    ``execute_character_voice_sample_task``），此处只做「任务确属本角色、已成功」
    的归属校验后原样落盘，不重复校验。
    """
    try:
        char_name = validate_asset_name(name)
    except ValueError as exc:
        raise BadRequestError("asset_invalid_name", name=name) from exc
    queue = get_generation_queue()
    task = await queue.get_task(req.task_id)
    if (
        task is None
        or task.get("project_name") != project_name
        or task.get("task_type") != "voice_sample"
        or not isinstance(resource_id := task.get("resource_id"), str)
        or normalize_asset_name(resource_id) != char_name
    ):
        raise NotFoundError("task_not_found", id=req.task_id)
    if task.get("status") != "succeeded":
        raise BadRequestError("voice_sample_not_ready")

    result = task.get("result") or {}
    sample_rel = result.get("file_path")
    if not isinstance(sample_rel, str) or not sample_rel:
        raise BadRequestError("voice_sample_not_ready")

    def _sync() -> dict:
        pm_local = get_project_manager()
        project_dir = pm_local.get_project_path(project_name)
        if not safe_exists(project_dir, sample_rel):
            raise NotFoundError("voice_sample_file_missing")
        sample_abs = safe_join(project_dir, sample_rel)
        content = sample_abs.read_bytes()

        try:
            with project_change_source("webui"):
                return {"path": install_voice_sample(pm_local, project_name, char_name, content)}
        except KeyError as exc:
            raise NotFoundError("character_not_found", name=char_name) from exc

    async with idle_asset_write(project_name, AssetTarget("character", char_name, "voice")):
        saved = await run_sync_transaction(_sync)
    return {
        "success": True,
        "path": saved["path"],
        "url": f"/api/v1/files/{project_name}/{saved['path']}",
    }


_ASSET_GENERATE_I18N: dict[str, dict[str, str]] = {
    "character": {"not_found": "character_not_found", "submitted": "character_task_submitted"},
    "scene": {"not_found": "project_scene_not_found", "submitted": "scene_task_submitted"},
    "prop": {"not_found": "prop_not_found", "submitted": "prop_task_submitted"},
    "product": {"not_found": "product_not_found", "submitted": "product_task_submitted"},
}


async def _check_asset_limit(
    project_name: str, project: dict, asset_type: str, name: str, owner: str | None = None
) -> int:
    path = await asyncio.to_thread(get_project_manager().get_project_path, project_name)
    limit = await reference_image_limit(project_name, project, path)
    try:
        return await asyncio.to_thread(
            check_asset_image_limit, project, path, asset_type, name, owner=owner, limit=limit
        )
    except ImageCapabilityError as exc:
        raise BadRequestError(exc.code, **exc.params).with_diagnostic({"code": exc.code, "params": exc.params}) from exc


class AssetCount(BaseModel):
    count: int = Field(default=1, ge=1, le=8, strict=True)


async def _enqueue_asset_generation(
    *,
    asset_type: str,
    project_name: str,
    resource_name: str,
    count: int,
    user_id: str,
    _t: Translator,
) -> dict:
    """项目级资产（character / scene / prop / product）资产图生成共用入队逻辑。

    请求体没有 prompt：描述只取项目里存储的条目，执行时按当次的项目状态重读。
    """
    spec = ASSET_SPECS[asset_type]
    keys = _ASSET_GENERATE_I18N[asset_type]

    def _sync() -> tuple[dict, str]:
        project = get_project_manager().load_project(project_name)
        resolved = resolve_asset_key(project.get(spec.bucket_key), resource_name)
        if resolved is None:
            raise NotFoundError(keys["not_found"], name=resource_name)
        entry = project[spec.bucket_key][resolved]
        description = entry.get("description") if isinstance(entry, dict) else None
        if not isinstance(description, str) or not description.strip():
            raise BadRequestError("asset_description_required", name=resolved)
        return resolve_target_settings(project, entry), resolved

    project, resource_key = await asyncio.to_thread(_sync)
    if asset_type in {"product", "character"}:
        ref_count = await _check_asset_limit(project_name, project, asset_type, resource_key)
        await require_i2i_external_image_supply_if_needed(project, has_references=ref_count > 0)

    task_spec = TaskSpec.from_request(
        task_type=asset_type,
        media_type="image",
        resource_id=resource_key,
    )

    queue = get_generation_queue()
    result = await submit_web_task(queue, project_name, user_id, task_spec, count=count)

    return {
        **result,
        "message": _submission_message(
            result,
            _t,
            _t(keys["submitted"], name=resource_name),
        ),
    }


@router.post("/projects/{project_name}/generate/character/{char_name}")
async def generate_character(
    project_name: str,
    char_name: str,
    user: CurrentUser,
    _t: Translator,
    req: AssetCount | None = None,
):
    """提交角色资产图生成任务到队列，立即返回 task_id。"""
    return await _enqueue_asset_generation(
        asset_type="character",
        project_name=project_name,
        count=req.count if req else 1,
        resource_name=char_name,
        user_id=user.id,
        _t=_t,
    )


@router.post("/projects/{project_name}/generate/character/{char_name}/derivatives/{derivative_name}")
async def generate_character_derivative(
    project_name: str,
    char_name: str,
    derivative_name: str,
    user: CurrentUser,
    _t: Translator,
    req: AssetCount | None = None,
):
    return await _generate_derivative("character", project_name, char_name, derivative_name, user, _t, req)


@router.post("/projects/{project_name}/generate/scene/{scene_name}/derivatives/{derivative_name}")
async def generate_scene_derivative(
    project_name: str,
    scene_name: str,
    derivative_name: str,
    user: CurrentUser,
    _t: Translator,
    req: AssetCount | None = None,
):
    return await _generate_derivative("scene", project_name, scene_name, derivative_name, user, _t, req)


async def _generate_derivative(
    asset_type: str,
    project_name: str,
    owner_name: str,
    derivative_name: str,
    user: CurrentUser,
    _t: Translator,
    req: AssetCount | None,
):
    """提交衍生资产图生成任务到队列，立即返回 task_id。

    衍生图是对本体资产图的一次编辑，指令由衍生自己的变化描述加固定守卫构成，请求体
    因此没有 prompt——入队与执行都按当次的项目状态取，避免两侧各持一份指令。本体没有
    资产图、或衍生还没写变化描述时在此拒绝，不建任务。
    """

    def _sync() -> tuple[dict, DerivativeSheetSource]:
        project = get_project_manager().load_project(project_name)
        return project, resolve_derivative_sheet_source(project, asset_type, owner_name, derivative_name)

    try:
        project, source = await asyncio.to_thread(_sync)
    except KeyError as exc:
        raise NotFoundError(_ASSET_GENERATE_I18N[asset_type]["not_found"], name=owner_name) from exc

    from lib.generation.spec import asset_settings

    project = asset_settings(project, source.target.task_type, source.target.artifact_id)
    await _check_asset_limit(project_name, project, asset_type, source.derivative_key, source.owner_key)
    provider_id = await _require_i2i_image_provider_configured(project)

    spec = TaskSpec.from_request(
        task_type=source.target.task_type,
        media_type="image",
        resource_id=source.target.artifact_id,
        prompt=build_derivative_prompt(asset_type, source.description),
    )
    result = await submit_web_task(
        get_generation_queue(), project_name, user.id, spec, provider_id=provider_id, count=req.count if req else 1
    )
    return {
        **result,
        "message": _submission_message(
            result,
            _t,
            _t("derivative_task_submitted", name=source.target.derivative_key),
        ),
    }


@router.post("/projects/{project_name}/generate/scene/{scene_name}")
async def generate_scene(
    project_name: str,
    scene_name: str,
    user: CurrentUser,
    _t: Translator,
    req: AssetCount | None = None,
):
    """提交场景资产图生成任务到队列，立即返回 task_id。"""
    return await _enqueue_asset_generation(
        asset_type="scene",
        project_name=project_name,
        count=req.count if req else 1,
        resource_name=scene_name,
        user_id=user.id,
        _t=_t,
    )


@router.post("/projects/{project_name}/generate/prop/{prop_name}")
async def generate_prop(
    project_name: str,
    prop_name: str,
    user: CurrentUser,
    _t: Translator,
    req: AssetCount | None = None,
):
    """提交道具资产图生成任务到队列，立即返回 task_id。"""
    return await _enqueue_asset_generation(
        asset_type="prop",
        project_name=project_name,
        count=req.count if req else 1,
        resource_name=prop_name,
        user_id=user.id,
        _t=_t,
    )


@router.post("/projects/{project_name}/generate/product/{product_name}")
async def generate_product(
    project_name: str,
    product_name: str,
    user: CurrentUser,
    _t: Translator,
    req: AssetCount | None = None,
):
    """提交商品标准参考图（product sheet）生成任务到队列，立即返回 task_id。"""
    return await _enqueue_asset_generation(
        asset_type="product",
        project_name=project_name,
        count=req.count if req else 1,
        resource_name=product_name,
        user_id=user.id,
        _t=_t,
    )


async def _require_video_external_image_supply_if_needed(
    project: dict,
    bucket: VideoGenerationType,
    *,
    has_end_image: bool,
) -> None:
    """仅当本次视频请求实际存在需要外部图片 URL 的槽位时校验外部图片 URL 供给是否就绪。"""
    from lib.db import async_session_factory
    from lib.material.external_image_supply import ensure_external_image_supply_ready
    from lib.video_runtime.assembly import video_spec_uses_image_url
    from lib.video_runtime.resolution import VideoRuntime

    slots = ["start_image"]
    if has_end_image:
        slots.append("end_image")
    try:
        target = await VideoRuntime(ConfigResolver(async_session_factory)).bucket(project, bucket)
    except (ValueError, LookupError, RuntimeError) as exc:
        logger.debug("skipping video external image supply precheck for bucket=%s: %s", bucket, exc)
        return
    if any(video_spec_uses_image_url(target.spec, slot) for slot in slots):
        async with async_session_factory() as session:
            await ensure_external_image_supply_ready(session)


async def _require_i2i_image_provider_configured(project: dict) -> str:
    """项目 i2i 槽解析不出可用供应商时直接 400，不创建任务。

    图片编辑必然 i2i 且入队即知（唯一例外，见 ADR 0015 与 GLOSSARY.md「图片编辑」），
    故解析前置到入队；执行层 ``generate_image_async`` 的能力 gating 保留兜底。
    返回解析出的 provider_id，入队时直接复用（限流池路由按 i2i 槽精确记账）。
    """
    from lib.db import async_session_factory
    from lib.material.external_image_supply import ensure_external_image_supply_ready
    from lib.video_runtime.image_assembly import image_spec_uses_image_url
    from lib.video_runtime.image_resolution import ImageRuntime

    runtime = ImageRuntime(ConfigResolver(async_session_factory))
    try:
        snapshot = await runtime.read_bucket(project, "i2i")
    except ImageBucketCapabilityError as exc:
        raise BadRequestError(exc.code, **exc.params) from exc
    except ModelNotInCatalogError:
        raise
    except ValueError as exc:
        raise BadRequestError("image_edit_i2i_unavailable") from exc
    try:
        target = await runtime.resolve(project, None, bucket="i2i")
    except (ValueError, LookupError, RuntimeError) as exc:
        logger.debug("skipping i2i external image supply precheck: %s", exc)
        target = None
    if target is not None and image_spec_uses_image_url(target.spec, "reference_images"):
        async with async_session_factory() as session:
            await ensure_external_image_supply_ready(session)
    return snapshot.provider_id


@router.post("/projects/{project_name}/edit/image")
async def edit_image(
    project_name: str,
    req: EditImageRequest,
    user: CurrentUser,
    _t: Translator,
):
    """提交图片指令式编辑任务到队列，立即返回 task_id。

    以当前图为唯一参考图、编辑指令为唯一 prompt 走 i2i；新图覆盖 current、旧图自动进
    版本历史，原 image_prompt 不回写（编辑语义见 ADR 0012）。
    """
    if req.resource_type not in EDITABLE_RESOURCE_TYPES:
        raise BadRequestError("image_edit_resource_type_invalid", resource_type=req.resource_type)
    instruction = req.instruction.strip()
    if not instruction:
        raise BadRequestError("image_edit_instruction_required")
    is_storyboard = req.resource_type == "storyboard"
    script_file = req.script_file.strip() if req.script_file else None
    if is_storyboard and not script_file:
        raise BadRequestError("image_edit_script_file_required")

    def _sync() -> dict:
        pm_local = get_project_manager()
        project = pm_local.load_project(project_name)
        project_path = pm_local.get_project_path(project_name)
        script = pm_local.load_script(project_name, str(script_file)) if is_storyboard else None
        artifact_episode = None
        if script is not None:
            artifact_episode = _resolve_request_artifact_episode(project, script, str(script_file))
        try:
            source = resolve_usable_image_edit_source(
                project=project,
                project_path=project_path,
                resource_type=req.resource_type,
                resource_id=req.resource_id,
                script=script,
                artifact_episode=artifact_episode,
                resolver=active_artifact_currency_resolver(project_path, project),
            )
        except KeyError as exc:
            if is_storyboard:
                raise NotFoundError("segment_not_found", id=req.resource_id) from exc
            if req.resource_type == "character_view":
                raise NotFoundError("asset_not_found", name=req.resource_id) from exc
            if req.resource_type in DERIVATIVE_TASK_TYPES:
                raise NotFoundError("asset_derivative_not_found", name=req.resource_id) from exc
            raise NotFoundError(_ASSET_GENERATE_I18N[req.resource_type]["not_found"], name=req.resource_id) from exc
        if source is None:
            raise BadRequestError("image_edit_no_current_image", id=req.resource_id)
        return project

    project = await run_sync_transaction(_sync)

    provider_id = await _require_i2i_image_provider_configured(project)

    spec = TaskSpec.from_request(
        task_type="image_edit",
        media_type="image",
        resource_id=req.resource_id,
        prompt=instruction,
        script_file=script_file if is_storyboard else None,
        extra_payload={"resource_type": req.resource_type},
    )

    queue = get_generation_queue()
    result = await submit_web_task(queue, project_name, user.id, spec, provider_id=provider_id)

    return {
        **result,
        "message": _submission_message(
            result,
            _t,
            _t("image_edit_task_submitted", id=req.resource_id),
        ),
    }
