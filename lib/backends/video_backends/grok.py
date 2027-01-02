"""GrokVideoBackend — xAI Grok 视频生成后端。"""

import asyncio
import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any, ClassVar

from arcreel_catalog_core import CatalogEntry
from arcreel_market_core.video_backend_contract import (
    VideoCapabilities,
    VideoCapabilityError,
    VideoGenerationRequest,
    VideoGenerationResult,
)
from lib.backends.backend_runtime import (
    VIDEO_POLL_INTERVAL_SECONDS,
    download_video,
    poll_with_retry,
    read_video_images,
    should_retry_poll,
    submit_sdk,
)
from lib.backends.external_image_inputs import (
    ExternalImageUrlSession,
    UrlImageInputMixin,
    external_image_url_session,
)
from lib.backends.grok_shared import create_grok_client
from lib.backends.providers import PROVIDER_GROK
from lib.backends.video_backends.metering import video_usage
from lib.backends.video_backends.name_family import EntryBoundCapabilities
from lib.backends.video_capabilities import VideoEndpointCapabilities
from lib.billing.metering import Usage
from lib.capabilities.kernel import AudioProtocol, Endpoint, PathRestriction
from lib.db.repositories.usage_repo import MAX_BILLED_DURATION_SECONDS
from lib.infra.logging_utils import format_kwargs_for_log

_GROK_POLL_RPC_TIMEOUT_SECONDS = 60.0

logger = logging.getLogger(__name__)


_REFERENCE_ROUTE_MAX_RESOLUTION = "720p"
_REFERENCE_ROUTE_BLOCKED_RESOLUTION = "1080p"


class GrokVideoBackend(UrlImageInputMixin, VideoEndpointCapabilities, EntryBoundCapabilities):
    """xAI Grok 视频生成后端。"""

    endpoint_key = "grok-video-classic"
    mixed_frames_and_references = False
    URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = frozenset({"start_image", "end_image", "reference_images"})

    DEFAULT_MODEL = "grok-imagine-video"

    _poll_rpc_timeout: Callable[[float], AbstractAsyncContextManager[Any]] = staticmethod(asyncio.timeout)

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        poll_rpc_timeout: Callable[[float], AbstractAsyncContextManager[Any]] | None = None,
    ):
        self._client = create_grok_client(api_key=api_key)
        self._model = model or self.DEFAULT_MODEL
        if poll_rpc_timeout is not None:
            self._poll_rpc_timeout = poll_rpc_timeout

    @property
    def name(self) -> str:
        return PROVIDER_GROK

    @property
    def model(self) -> str:
        return self._model

    @classmethod
    def describe_video_endpoint(cls, model: str, entry: CatalogEntry | None = None) -> Endpoint:
        return Endpoint(
            "video",
            frozenset({"text_to_video", "first_frame", "last_frame", "reference_images"}),
            audio=AudioProtocol.SWITCH,
            exclusive_inputs=()
            if cls.mixed_frames_and_references
            else (frozenset({"first_frame", "reference_images"}),),
            paths=tuple(
                PathRestriction(
                    resolutions=frozenset({_REFERENCE_ROUTE_BLOCKED_RESOLUTION}),
                    required_inputs=frozenset({slot}),
                    disabled_slots=frozenset({slot}),
                )
                for slot in ("last_frame", "reference_images")
            ),
        )

    @property
    def video_capabilities(self) -> VideoCapabilities:
        return self.video_capabilities_for_model(self._model, self._catalog_entry)

    @staticmethod
    def metered_usage(
        model: str,
        request: VideoGenerationRequest,
        result: VideoGenerationResult | None = None,
        *,
        entry: CatalogEntry | None = None,
    ) -> Usage:
        """这次请求的计量（见 :mod:`lib.backends.video_backends.metering`）；结算的输出秒数取 xAI 回报的时长。

        各型号按同一组请求字段计量，不按型号或条目区分。
        """
        del model, entry
        return video_usage(
            request,
            result,
            seconds=request.duration_seconds,
            resolution=request.resolution,
            audio=request.generate_audio,
        )

    async def resume_video(self, job_id: str, request: VideoGenerationRequest) -> VideoGenerationResult:
        raise NotImplementedError("GrokVideoBackend 不支持 resume_video（同步型 API）")

    async def generate(self, request: VideoGenerationRequest) -> VideoGenerationResult:
        """生成视频：提交经共享执行器单层重试，轮询与下载各自独立重试，绝不触发重提。"""
        if request.reference_audio_files:
            raise VideoCapabilityError("video_reference_audio_unsupported", provider=self.name, model=self._model)
        self._check_reference_route_resolution(request)
        self._check_classic_first_frame_with_references(request)
        async with external_image_url_session(task_id=request.task_id) as url_session:
            request_id = await self._start_video(request, url_session=url_session)
            response = await self._poll_video(request_id, poll_timeout_seconds=request.poll_timeout_seconds)
            url_session.mark_settled()

            video_url = response.url
            raw_duration = getattr(response, "duration", None)
            actual_duration = request.duration_seconds
            try:
                if raw_duration is not None:
                    parsed = float(raw_duration)
                    if 0 < parsed <= MAX_BILLED_DURATION_SECONDS:
                        rounded = int(parsed + 0.5)
                        if rounded > 0:
                            actual_duration = rounded
            except TypeError, ValueError, OverflowError:
                logger.debug("Grok 回报的 duration 无法解析: %r，回落请求时长 %s 秒", raw_duration, actual_duration)

            await download_video(video_url, request.output_path, label="Grok")
            logger.info("Grok 视频下载完成: %s", request.output_path)

        return VideoGenerationResult(
            video_path=request.output_path,
            provider=PROVIDER_GROK,
            model=self._model,
            duration_seconds=actual_duration,
            video_uri=video_url,
            generate_audio=request.generate_audio,
        )

    def _check_reference_route_resolution(self, request: VideoGenerationRequest) -> None:
        """参考生视频路径超出 720p 上限时在付费调用前拒绝，不交给供应商报错或静默降档。"""
        resolution = (request.resolution or "").strip().lower()
        if resolution != _REFERENCE_ROUTE_BLOCKED_RESOLUTION:
            return
        if request.reference_images or request.end_image:
            raise VideoCapabilityError(
                "video_reference_resolution_unsupported",
                model=self._model,
                resolution=resolution,
                max_resolution=_REFERENCE_ROUTE_MAX_RESOLUTION,
            )

    def _check_classic_first_frame_with_references(self, request: VideoGenerationRequest) -> None:
        """classic 模型拒收首帧与参考图并存（参考生视频页「Classic grok-imagine-video ... rejects combining
        ``image`` with reference inputs」），在付费调用前拒绝，而不是两者一并下发后由供应商判失败。

        是否允许混用由所选调用端点声明，与型号名及条目无关。"""
        if not self.mixed_frames_and_references and request.start_image and request.reference_images:
            raise VideoCapabilityError("video_reference_images_with_frames_unsupported", model=self._model)

    async def _start_video(
        self,
        request: VideoGenerationRequest,
        *,
        url_session: ExternalImageUrlSession | None = None,
    ) -> str:
        """提交 Grok 异步视频任务并返回 ``request_id``（经共享提交执行器单层重试）。"""
        start_kwargs: dict[str, Any] = {
            "prompt": request.prompt,
            "model": self._model,
            "duration": request.duration_seconds,
            "aspect_ratio": request.aspect_ratio,
            "generate_audio": request.generate_audio,
        }
        if request.resolution is not None:
            start_kwargs["resolution"] = request.resolution

        if self.prefer_image_url and url_session is not None:
            url_targets: list[tuple[str, Path]] = []
            if request.start_image:
                url_targets.append(("image_url", Path(request.start_image)))
            if request.end_image:
                url_targets.append(("last_frame_url", Path(request.end_image)))
            if request.reference_images:
                url_targets.extend(("ref", Path(p)) for p in request.reference_images)
            issued_urls = await url_session.issue_urls([path for _slot, path in url_targets])
            ref_urls: list[str] = []
            for (slot, _path), url in zip(url_targets, issued_urls, strict=True):
                if slot == "ref":
                    ref_urls.append(url)
                else:
                    start_kwargs[slot] = url
            if request.reference_images:
                start_kwargs["reference_image_urls"] = ref_urls
        else:
            start_kwargs.update(await asyncio.to_thread(self._encode_image_inputs, request))

        logger.info("Grok 视频生成开始: model=%s, duration=%ds", self._model, request.duration_seconds)
        logger.info("调用 %s 视频 SDK kwargs=%s", self.name, format_kwargs_for_log(start_kwargs))
        if url_session is not None:
            url_session.mark_submitting()
        started = await submit_sdk(
            lambda: self._client.video.start(**start_kwargs), on_resubmit_unsafe=request.on_provider_resubmit_unsafe
        )
        if url_session is not None:
            url_session.mark_submitted()
        if request.on_provider_resubmit_unsafe is not None:
            request.on_provider_resubmit_unsafe()
        return started.request_id

    async def _poll_video(self, request_id: str, *, poll_timeout_seconds: int) -> Any:
        """轮询 Grok 异步视频任务直到终态，瞬态 gRPC 错误仅在轮询预算内重试。"""
        from xai_sdk.proto import deferred_pb2, video_pb2
        from xai_sdk.video import VideoResponse

        def _failed_reason(result: Any) -> str | None:
            if result.status == deferred_pb2.DeferredStatus.EXPIRED:
                return "Deferred request expired."
            if result.status != deferred_pb2.DeferredStatus.FAILED:
                return None
            if isinstance(result, video_pb2.GetDeferredVideoResponse):
                if result.HasField("response") and result.response.HasField("error"):
                    err = result.response.error
                    return f"[{err.code}] {err.message}"
                return "Video generation failed with no error details."
            response = getattr(result, "response", None)
            err = getattr(response, "error", None)
            if err is not None:
                return f"[{getattr(err, 'code', 'UNKNOWN')}] {getattr(err, 'message', '')}"
            return "Video generation failed with no error details."

        async def get_video() -> Any:
            async with self._poll_rpc_timeout(_GROK_POLL_RPC_TIMEOUT_SECONDS):
                return await self._client.video.get(request_id)

        final: Any = await poll_with_retry(
            poll_fn=get_video,
            is_done=lambda r: r.status == deferred_pb2.DeferredStatus.DONE,
            is_failed=_failed_reason,
            poll_interval=VIDEO_POLL_INTERVAL_SECONDS,
            max_wait=poll_timeout_seconds,
            label="Grok 视频",
            retry_if=lambda exc: should_retry_poll(exc, retry_not_found=False),
        )
        if isinstance(final, video_pb2.GetDeferredVideoResponse):
            if not final.HasField("response"):
                raise RuntimeError("Deferred request completed but no response was returned.")
            return VideoResponse(final.response)
        response = getattr(final, "response", None)
        if response is None:
            raise RuntimeError("Deferred request completed but no response was returned.")
        return VideoResponse(response) if isinstance(response, video_pb2.VideoResponse) else response

    def _encode_image_inputs(self, request: VideoGenerationRequest) -> dict[str, Any]:
        """首帧 / 尾帧 / 参考图 → SDK 的 data URI 参数（同步：读本地图片，调用方放线程里跑）。"""
        images = read_video_images(request, self._model)
        kwargs: dict[str, Any] = {}
        if request.start_image:
            kwargs["image_url"] = images[Path(request.start_image)].data_uri()
        if request.end_image:
            kwargs["last_frame_url"] = images[Path(request.end_image)].data_uri()
        if request.reference_images:
            kwargs["reference_image_urls"] = [images[Path(p)].data_uri() for p in request.reference_images]
        return kwargs


class GrokClassicVideoBackend(GrokVideoBackend):
    """经典协议拒绝首帧与参考图混用。"""


class GrokMixedVideoBackend(GrokVideoBackend):
    """允许首帧与参考图混用的请求契约。"""

    endpoint_key = "grok-video-mixed"
    mixed_frames_and_references = True


GROK_BACKENDS = {backend.endpoint_key: backend for backend in (GrokClassicVideoBackend, GrokMixedVideoBackend)}
