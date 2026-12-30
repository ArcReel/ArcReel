"""KlingModelPathVideoBackend — 可灵新版 API 的视频调用通道（端点 ``kling-video-model-path``）。

新版 API 把模型名写在路径里，只收 API Key（Bearer），出处见 ``docs/api-docs/endpoints/kling-video-model-path.md``：

- 文生视频 ``POST /text-to-video/<模型名>``：顶层 ``prompt`` 加 ``settings.{resolution,duration,aspect_ratio}``。
- 图生视频 ``POST /image-to-video/<模型名>``：``contents[]`` 放提示词（``prompt``）、首帧（``first_frame``）与可选的
  尾帧（``last_frame``），画面比例跟随首帧。多图参考走同一路径，用 1～9 个 ``refer_image`` 代替首尾帧，
  并在 ``settings`` 中传入 ``aspect_ratio``。
- 提交响应取 ``data.id``；``GET /tasks?task_ids=<id>`` 轮询到 ``status=succeeded``，取 ``outputs[type=video].url``，
  计费时长取 ``usage.output_duration``。

请求体没有音轨开关，成片固定有声（官方「音画同步与智能分镜无开关，默认开启。API 也同样默认开启」）。
本通道不接参考视频与主体（全能参考 ``/omni-video``）：带输入视频时官方按「输出×2」与「输入+输出」取大计费，
现有计量表达不了。各型号接受哪些输入、时长与分辨率记在模型条目上，与本通道的声明两侧求值（ADR 0015）。
"""

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from types import EllipsisType
from typing import ClassVar, Literal

import httpx2

from arcreel_catalog_core import CatalogEntry
from arcreel_market_core.video_backend_contract import (
    DraftExpiredError,
    VideoCapabilities,
    VideoCapabilityError,
    VideoDraftUpgradeRequest,
    VideoGenerationRequest,
    VideoGenerationResult,
)
from lib.backends.artifact_download_guard import artifact_http_client
from lib.backends.backend_runtime import (
    ProviderJobIdPersistenceMixin,
    download_resumable_video,
    read_video_images,
    recording_poll,
    resume_expiry_gate,
)
from lib.backends.external_image_inputs import (
    ExternalImageUrlSession,
    UrlImageInputMixin,
    external_image_url_session,
)
from lib.backends.http_status_errors import raise_for_status_redacted
from lib.backends.input_limits import excess_image_names
from lib.backends.kling_backend_base import KlingBackendBase
from lib.backends.kling_shared import (
    extract_kling_model_path_draft_output,
    extract_kling_model_path_video_url,
    is_kling_draft_expired_message,
    is_kling_model_path_terminal,
    kling_model_path_base_url,
    kling_model_path_failure_reason,
    kling_model_path_output_duration,
    kling_model_path_status,
    kling_model_path_task_id,
)
from lib.backends.providers import PROVIDER_KLING
from lib.backends.transport_layer import TransportLayer
from lib.backends.video_backends.metering import video_upgrade_usage, video_usage
from lib.backends.video_backends.name_family import EntryBoundCapabilities, capability_names
from lib.backends.video_capabilities import (
    VideoEndpointCapabilities,
    entry_video_facts,
    projected_video_capabilities,
    reference_image_limit,
    resolve_video_model,
)
from lib.billing.metering import Usage
from lib.capabilities.kernel import AudioProtocol, DraftProtocol, Endpoint
from lib.catalog import query as catalog

logger = logging.getLogger(__name__)

ENDPOINT_KEY = "kling-video-model-path"
DEFAULT_MODEL = "kling-4.0"

TEXT_TO_VIDEO = "text-to-video"
IMAGE_TO_VIDEO = "image-to-video"
DRAFT_TO_VIDEO = "draft-to-video"
TASKS_PATH = "tasks"

_JOB_ID_PREFIX = "tasks:"

_DEFAULT_RESOLUTION = "720p"
_MODEL_DEFAULT_RESOLUTIONS = {"kling-4.5-preview": "1080p"}
_DRAFT_CAPABLE_MODELS = frozenset({"kling-4.5-preview"})
_KLING_45_DRAFT_PROTOCOL = DraftProtocol(
    trigger="resolution",
    can_upgrade=True,
    draft_resolutions=("480p",),
    upgrade_resolutions=("1080p",),
    default_ttl_hours=336,
)
_MAX_REFERENCE_IMAGES = 9


def _supports_kling_draft(model: str, entry: CatalogEntry | None = None) -> bool:
    names = capability_names(model, entry) if entry is not None else (model,)
    return any(name.replace(":", "/").rsplit("/", 1)[-1].strip().lower() in _DRAFT_CAPABLE_MODELS for name in names)


@dataclass(frozen=True, slots=True)
class _ImageContentItem:
    content_type: Literal["first_frame", "last_frame", "refer_image"]
    path: Path


def _has_image(value: object) -> bool:
    return value is not None


def _resolve_resolution(model: str, requested: str | None, *, entry: CatalogEntry | EllipsisType | None = ...) -> str:
    if resolution := (requested or "").strip():
        return resolution.lower()
    resolved_entry = catalog.find_entry(model, media_type="video") if isinstance(entry, EllipsisType) else entry
    facts = entry_video_facts(resolved_entry)
    supported = [value.strip().lower() for value in facts.resolutions if value.strip()]
    if supported:
        if _DEFAULT_RESOLUTION in supported:
            return _DEFAULT_RESOLUTION
        return "1080p" if "1080p" in supported else supported[0]

    names = capability_names(model, resolved_entry) if resolved_entry is not None else (model,)
    for name in names:
        bare = name.replace(":", "/").rsplit("/", 1)[-1].strip().lower()
        if bare in _MODEL_DEFAULT_RESOLUTIONS:
            return _MODEL_DEFAULT_RESOLUTIONS[bare]
    return _DEFAULT_RESOLUTION


def encode_job_id(task_id: str) -> str:
    return f"{_JOB_ID_PREFIX}{task_id}"


def decode_job_id(job_id: str) -> str:
    """从持久化 job_id 复原新版 API 的任务 id；不是本通道写下的 job_id 时拒绝，不拿它去查询。"""
    task_id = job_id.removeprefix(_JOB_ID_PREFIX)
    if task_id == job_id or not task_id:
        raise ValueError(f"可灵新版 API 认不出这个任务 ID，它不是由本调用端点提交的: {job_id}")
    return task_id


class KlingModelPathVideoBackend(
    UrlImageInputMixin,
    VideoEndpointCapabilities,
    EntryBoundCapabilities,
    KlingBackendBase,
    ProviderJobIdPersistenceMixin,
):
    """可灵新版 API 视频后端（Bearer API Key，异步轮询）。"""

    _media_label = "视频"
    endpoint_key = ENDPOINT_KEY
    URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = frozenset({"start_image", "end_image", "reference_images"})

    def __init__(
        self,
        *,
        auth_mode: str = "bearer",
        access_key: str | None = None,
        secret_key: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        http_timeout: float = 60.0,
        transport_layer: TransportLayer | None = None,
    ) -> None:
        resolved_model = model or DEFAULT_MODEL
        if auth_mode == "jwt":
            raise VideoCapabilityError("video_kling_api_key_required", model=resolved_model)
        if auth_mode != "bearer":
            raise ValueError(f"未知 Kling auth_mode: {auth_mode}")
        super().__init__(
            auth_mode=auth_mode,
            access_key=access_key,
            secret_key=secret_key,
            api_key=api_key,
            model=resolved_model,
            base_url=base_url,
            http_timeout=http_timeout,
            transport_layer=transport_layer,
        )
        self._base_url = kling_model_path_base_url(base_url)

    @classmethod
    def describe_video_endpoint(cls, model: str, entry: CatalogEntry | None = None) -> Endpoint:
        return Endpoint(
            "video",
            frozenset({"text_to_video", "first_frame", "last_frame", "reference_images"}),
            audio=AudioProtocol.NO_SWITCH,
            limits={"max_reference_images": _MAX_REFERENCE_IMAGES},
            exclusive_inputs=(
                frozenset({"first_frame", "reference_images"}),
                frozenset({"last_frame", "reference_images"}),
            ),
            draft=_KLING_45_DRAFT_PROTOCOL if _supports_kling_draft(model, entry) else None,
        )

    @classmethod
    def effective_generate_audio_for_model(cls, model: str, entry: CatalogEntry | None = None) -> bool:
        return True

    @property
    def video_capabilities(self) -> VideoCapabilities:
        entry = self._request_entry(self._model)
        if entry is None:
            return self.video_capabilities_for_model(self._model, self._catalog_entry)
        endpoint = self.describe_video_endpoint(self._model, entry)
        return projected_video_capabilities(resolve_video_model(endpoint, entry_video_facts(entry)))

    @classmethod
    def metered_usage(
        cls,
        model: str,
        request: VideoGenerationRequest,
        result: VideoGenerationResult | None = None,
        *,
        entry: CatalogEntry | EllipsisType | None = ...,
    ) -> Usage:
        """这次请求的计量（见 :mod:`lib.backends.video_backends.metering`）。

        分辨率取实际下发的 ``settings.resolution``，成片固定有声；结算的输出秒数取
        ``usage.output_duration``，缺失时取下发的时长。
        """
        resolved = (
            "480p"
            if request.draft and not (request.resolution or "").strip()
            else _resolve_resolution(model, request.resolution, entry=entry)
        )
        return video_usage(
            request,
            result,
            seconds=request.duration_seconds,
            resolution=resolved,
            audio=True,
        )

    @classmethod
    def metered_upgrade_usage(
        cls,
        model: str,
        request: VideoDraftUpgradeRequest,
        result: VideoGenerationResult | None = None,
        *,
        entry: CatalogEntry | EllipsisType | None = ...,
    ) -> Usage:
        del model, entry
        return video_upgrade_usage(
            request,
            result,
            resolution=request.target_resolution.strip().lower(),
            audio=True,
        )

    def _task_id_from(self, submit_payload: dict) -> str:
        return kling_model_path_task_id(submit_payload)

    def _task_status(self, payload: dict) -> str | None:
        return kling_model_path_status(payload)

    def _is_terminal(self, payload: dict) -> bool:
        return is_kling_model_path_terminal(payload)

    def _failure_reason(self, payload: dict) -> str | None:
        return kling_model_path_failure_reason(payload)

    def _prepare_payload(
        self, request: VideoGenerationRequest
    ) -> tuple[str, dict, list[_ImageContentItem], VideoCapabilities]:
        if request.reference_audio_files:
            raise VideoCapabilityError("video_reference_audio_unsupported", provider=self.name, model=self._model)
        if request.reference_images and (_has_image(request.start_image) or _has_image(request.end_image)):
            raise VideoCapabilityError("video_reference_images_with_frames_unsupported", model=self._model)

        caps = request.video_capabilities or self.video_capabilities
        if (
            not request.generate_audio
            and caps.audio_track_for_route("r2v" if request.reference_images else "i2v").has_audio_track
        ):
            raise VideoCapabilityError("video_audio_switch_not_supported", provider=self.name, model=self._model)

        resolved_res = (
            "480p"
            if request.draft and not (request.resolution or "").strip()
            else _resolve_resolution(self._model, request.resolution, entry=self._request_entry(self._model))
        )
        settings: dict = {
            "resolution": resolved_res,
            "duration": int(request.duration_seconds),
        }
        if request.reference_images:
            limit = reference_image_limit(caps)
            if not limit.accepts_input:
                raise VideoCapabilityError("video_reference_images_unsupported", model=self._model)
            count = len(request.reference_images)
            if (bound := limit.clamp_bound()) is not None and count > bound:
                raise VideoCapabilityError(
                    "video_reference_images_exceeded",
                    names=excess_image_names(bound, count, request.reference_images),
                    model=self._model,
                    count=count,
                    limit=bound,
                )
            settings["aspect_ratio"] = request.aspect_ratio
            items = [_ImageContentItem("refer_image", Path(path)) for path in request.reference_images]
        elif request.start_image is not None:
            items = [_ImageContentItem("first_frame", Path(request.start_image))]
            if request.end_image is not None:
                items.append(_ImageContentItem("last_frame", Path(request.end_image)))
        else:
            if not caps.text_to_video:
                raise VideoCapabilityError("video_capability_missing_t2v", provider=self.name, model=self._model)
            if _has_image(request.end_image):
                raise VideoCapabilityError("video_end_image_requires_start_image", model=self._model)
            settings["aspect_ratio"] = request.aspect_ratio
            return f"{TEXT_TO_VIDEO}/{self._model}", {"prompt": request.prompt, "settings": settings}, [], caps

        contents = [{"type": "prompt", "text": request.prompt}] if request.prompt else []
        return f"{IMAGE_TO_VIDEO}/{self._model}", {"contents": contents, "settings": settings}, items, caps

    def _validate_last_frame(self, request: VideoGenerationRequest, caps: VideoCapabilities) -> None:
        if _has_image(request.end_image) and not caps.last_frame:
            raise VideoCapabilityError("video_last_frame_unsupported", provider=self.name, model=self._model)

    @staticmethod
    def _assemble_payload(
        model_path: str, payload: dict, items: list[_ImageContentItem], images: list[str]
    ) -> tuple[str, dict]:
        for item, value in zip(items, images, strict=True):
            payload["contents"].append({"type": item.content_type, "url": value})
        return model_path, payload

    async def _build_payload_async(
        self, request: VideoGenerationRequest, url_session: ExternalImageUrlSession
    ) -> tuple[str, dict]:
        model_path, payload, items, caps = self._prepare_payload(request)
        self._validate_last_frame(request, caps)
        images = [await url_session.issue_url(item.path) for item in items]
        return self._assemble_payload(model_path, payload, items, images)

    def _build_payload(self, request: VideoGenerationRequest) -> tuple[str, dict]:
        model_path, payload, items, caps = self._prepare_payload(request)
        images = read_video_images(request, self.model) if items else {}
        encoded = [images[item.path].base64() for item in items]
        # Inline reads retain their error precedence; URL inputs validate before signing.
        self._validate_last_frame(request, caps)
        return self._assemble_payload(model_path, payload, items, encoded)

    @staticmethod
    def _safe_log_view(path: str, payload: dict) -> dict:
        raw_settings = payload.get("settings")
        settings: dict = raw_settings if isinstance(raw_settings, dict) else {}
        raw_contents = payload.get("contents")
        contents: list = raw_contents if isinstance(raw_contents, list) else []
        frame_types = [c.get("type") for c in contents if isinstance(c, dict) and c.get("type") != "prompt"]
        prompt = payload.get("prompt")
        if not isinstance(prompt, str):
            prompt = next((c.get("text") for c in contents if isinstance(c, dict) and c.get("type") == "prompt"), "")
        return {
            "endpoint": path,
            "resolution": settings.get("resolution"),
            "duration": settings.get("duration"),
            "aspect_ratio": settings.get("aspect_ratio", ""),
            "frames": ",".join(str(t) for t in frame_types),
            "prompt_len": len(prompt) if isinstance(prompt, str) else 0,
        }

    async def generate(self, request: VideoGenerationRequest) -> VideoGenerationResult:
        async with external_image_url_session(task_id=request.task_id) as url_session:
            if self.prefer_image_url:
                path, payload = await self._build_payload_async(request, url_session)
            else:
                path, payload = await asyncio.to_thread(self._build_payload, request)
            logger.info("调用 Kling 新版视频 API payload=%s", self._safe_log_view(path, payload))
            async with artifact_http_client(
                timeout=self._http_timeout, transport_layer=self._transport_layer
            ) as client:
                url_session.mark_submitting()
                task_id = await self._submit_task(client, path, payload, request)
                url_session.mark_submitted()
                logger.info("Kling 视频任务已创建: task_id=%s model=%s", task_id, self._model)
                await self._persist_provider_job_id(
                    request, encode_job_id(task_id), provider=PROVIDER_KLING, endpoint=self._base_url
                )
                return await self._poll_and_build(client, task_id, request)

    async def upgrade_draft(self, request: VideoDraftUpgradeRequest) -> VideoGenerationResult:
        """调用 Kling 4.5 ``POST /draft-to-video/{model}`` 将 480p 样片转为 1080p 正片。"""
        entry = self._request_entry(self._model)
        if not _supports_kling_draft(self._model, entry):
            raise NotImplementedError(f"Kling model {self._model!r} does not support draft-to-video upgrade")
        target_res = request.target_resolution.strip().lower()
        if target_res not in _KLING_45_DRAFT_PROTOCOL.upgrade_resolutions:
            raise VideoCapabilityError(
                "video_resolution_not_supported",
                model=self._model,
                resolution=request.target_resolution,
                supported=", ".join(_KLING_45_DRAFT_PROTOCOL.upgrade_resolutions),
            )
        path = f"{DRAFT_TO_VIDEO}/{self._model}"
        payload = {
            "draft_id": request.provider_draft_id,
            "settings": {"resolution": target_res},
        }
        logger.info("调用 Kling 样片转正片 API path=%s resolution=%s", path, target_res)
        poll_request = VideoGenerationRequest(
            prompt="",
            output_path=request.output_path,
            aspect_ratio=request.aspect_ratio,
            duration_seconds=request.duration_seconds,
            resolution=target_res,
            generate_audio=request.generate_audio,
            poll_timeout_seconds=request.poll_timeout_seconds,
            project_name=request.project_name,
            task_id=request.task_id,
            on_provider_resubmit_unsafe=request.on_provider_resubmit_unsafe,
            on_provider_response=request.on_provider_response,
            execution_endpoint=request.execution_endpoint,
            submitted_base_url=request.submitted_base_url,
            service_tier=request.service_tier,
            billed_audio=True,
        )
        async with artifact_http_client(timeout=self._http_timeout, transport_layer=self._transport_layer) as client:
            try:
                task_id = await self._submit_task(client, path, payload, poll_request)
            except Exception as exc:
                if is_kling_draft_expired_message(exc):
                    raise DraftExpiredError(str(exc)) from exc
                raise
            logger.info("Kling 样片转正片任务已创建: task_id=%s model=%s", task_id, self._model)
            await self._persist_provider_job_id(
                poll_request, encode_job_id(task_id), provider=PROVIDER_KLING, endpoint=self._base_url
            )
            try:
                return await self._poll_and_build(client, task_id, poll_request, capture_draft=False)
            except Exception as exc:
                if is_kling_draft_expired_message(exc):
                    raise DraftExpiredError(str(exc)) from exc
                raise

    async def resume_video(self, job_id: str, request: VideoGenerationRequest) -> VideoGenerationResult:
        """接续已提交的任务：只轮询、取件，不重新提交（ADR 0011）。"""
        task_id = decode_job_id(job_id)
        async with artifact_http_client(timeout=self._http_timeout, transport_layer=self._transport_layer) as client:
            return await self._poll_and_build(client, task_id, request, resume_job_id=job_id)

    async def _query_task(self, client: httpx2.AsyncClient, task_id: str, *, base_url: str) -> dict:
        resp = await client.get(f"{base_url}/{TASKS_PATH}", params={"task_ids": task_id}, headers=self._headers())
        raise_for_status_redacted(resp)
        return resp.json()

    async def _poll_and_build(
        self,
        client: httpx2.AsyncClient,
        task_id: str,
        request: VideoGenerationRequest,
        *,
        resume_job_id: str | None = None,
        capture_draft: bool = True,
    ) -> VideoGenerationResult:
        base_url = (request.submitted_base_url or self._base_url).rstrip("/")
        gated_poll = resume_expiry_gate(
            recording_poll(lambda: self._query_task(client, task_id, base_url=base_url), request),
            resume_job_id=resume_job_id,
            provider=PROVIDER_KLING,
        )
        final = await self._poll_until_terminal(gated_poll, max_wait=request.poll_timeout_seconds)

        download_url = extract_kling_model_path_video_url(final)
        await download_resumable_video(download_url, request.output_path, label="Kling")
        logger.info("Kling 视频下载完成: %s", request.output_path)

        billed_seconds = kling_model_path_output_duration(final)
        entry = self._request_entry(self._model)
        resolved_res = (
            "480p"
            if request.draft and not (request.resolution or "").strip()
            else _resolve_resolution(self._model, request.resolution, entry=entry)
        )
        draft_output = (
            extract_kling_model_path_draft_output(final, resolution=resolved_res)
            if capture_draft
            and _supports_kling_draft(self._model, entry)
            and (request.draft or resolved_res in _KLING_45_DRAFT_PROTOCOL.draft_resolutions)
            else None
        )
        return VideoGenerationResult(
            video_path=request.output_path,
            provider=PROVIDER_KLING,
            model=self._model,
            duration_seconds=billed_seconds if billed_seconds is not None else request.duration_seconds,
            video_uri=download_url,
            task_id=task_id,
            generate_audio=(request.video_capabilities or self.video_capabilities)
            .audio_track_for_route("r2v" if request.reference_images else "i2v")
            .output_audio(request.generate_audio),
            draft_output=draft_output,
        )
