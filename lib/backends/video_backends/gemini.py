"""GeminiVideoBackend — 从 GeminiClient 提取的视频生成逻辑。"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import shutil
import time
import urllib.error
import urllib.request
from collections.abc import Buffer, Callable
from pathlib import Path
from typing import Any, BinaryIO, ClassVar

from arcreel_catalog_core import CatalogEntry
from arcreel_market_core.video_backend_contract import (
    ResumeExpiredError,
    VideoAudioMode,
    VideoCapabilities,
    VideoCapabilityError,
    VideoGenerationRequest,
    VideoGenerationResult,
)
from lib.backends.backend_runtime import (
    ARTIFACT_DOWNLOAD_MAX_WAIT_SECONDS,
    ProviderJobIdPersistenceMixin,
    faststart_video_artifact,
    is_retryable_http_status,
    poll_with_retry,
    read_video_images,
    should_retry_poll,
    submit_sdk,
    with_artifact_retry,
)
from lib.backends.external_image_inputs import UrlImageInputMixin
from lib.backends.gemini_shared import (
    GEMINI_DEFAULT_VIDEO_MODEL,
    GEMINI_TRANSPORT_ERRORS,
    OFFICIAL_GOOGLE_AISTUDIO_BASE_URL,
    RateLimiter,
    create_gemini_client,
    gemini_http_options,
    get_shared_rate_limiter,
    load_vertex_credentials,
    resolve_gemini_api_key,
    resolve_google_vertex_base_url,
)
from lib.backends.providers import PROVIDER_GEMINI
from lib.backends.transport_layer import TransportLayer
from lib.backends.video_backends.metering import video_usage
from lib.backends.video_backends.name_family import EntryBoundCapabilities
from lib.backends.video_capabilities import VideoEndpointCapabilities, audio_protocol
from lib.billing.metering import Usage
from lib.capabilities.kernel import Endpoint
from lib.config.url_utils import normalize_base_url
from lib.infra.async_thread import run_noninterruptible_sync, run_sync_transaction
from lib.infra.logging_utils import format_kwargs_for_log
from lib.infra.retry import retry_async

logger = logging.getLogger(__name__)

_DOWNLOAD_IO_TIMEOUT_SECONDS = 120.0
_DOWNLOAD_CHUNK_BYTES = 1024 * 1024


class GeminiVideoBackend(
    UrlImageInputMixin, VideoEndpointCapabilities, EntryBoundCapabilities, ProviderJobIdPersistenceMixin
):
    """Gemini (Veo) 视频生成后端（内联字节输入，不支持外部图片 URL）。"""

    audio_track: ClassVar[VideoAudioMode] = VideoAudioMode.ALWAYS_ON
    default_backend_type: ClassVar[str] = "aistudio"
    default_model: ClassVar[str] = GEMINI_DEFAULT_VIDEO_MODEL
    URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = frozenset()

    def __init__(
        self,
        *,
        backend_type: str | None = None,
        api_key: str | None = None,
        rate_limiter: RateLimiter | None = None,
        video_model: str | None = None,
        base_url: str | None = None,
        credentials_path: str | None = None,
        transport_layer: TransportLayer | None = None,
    ):
        from google.genai import types as _types

        self._types = _types
        self._rate_limiter = rate_limiter or get_shared_rate_limiter()
        self._backend_type = (backend_type or self.default_backend_type).strip().lower()
        self._credentials = None
        self._project_id = None
        self._api_key: str | None = None
        self._base_url: str | None = None
        self._transport_layer = transport_layer
        self._http_options: _types.HttpOptions | _types.HttpOptionsDict | None = None

        self._video_model = video_model or self.default_model

        if self._backend_type == "vertex":
            self._project_id, self._credentials = load_vertex_credentials(credentials_path)
            self._http_options = gemini_http_options(resolve_google_vertex_base_url("global"), transport_layer)
            self._client = create_gemini_client(
                backend_type="vertex",
                project_id=self._project_id,
                credentials=self._credentials,
                http_options=self._http_options,
            )
        else:
            self._api_key = resolve_gemini_api_key(api_key)
            self._base_url = normalize_base_url(base_url)
            self._http_options = gemini_http_options(
                self._base_url or OFFICIAL_GOOGLE_AISTUDIO_BASE_URL,
                transport_layer,
            )
            self._client = create_gemini_client(
                backend_type="aistudio",
                api_key=self._api_key,
                base_url=self._base_url,
                http_options=self._http_options,
            )

    async def _close_injected_http_clients(self) -> None:
        # SDK 的 close/aclose 跳过外部传入的 httpx 客户端
        options = self._http_options
        if self._transport_layer is None or not isinstance(options, self._types.HttpOptions):
            return
        if options.httpx_async_client is not None:
            await options.httpx_async_client.aclose()
        if options.httpx_client is not None:
            options.httpx_client.close()

    @property
    def name(self) -> str:
        return f"gemini-{self._backend_type}"

    @property
    def model(self) -> str:
        return self._video_model

    @staticmethod
    def metered_usage(
        model: str,
        request: VideoGenerationRequest,
        result: VideoGenerationResult | None = None,
        *,
        entry: CatalogEntry | None = None,
    ) -> Usage:
        """这次请求的计量（见 :mod:`lib.backends.video_backends.metering`）。

        计费音频档使用请求求值时的决策；AI Studio 的出账规则由供应商声明。
        """
        del model, entry
        return video_usage(
            request,
            result,
            seconds=request.duration_seconds,
            resolution=request.resolution,
            audio=request.generate_audio,
        )

    @classmethod
    def describe_video_endpoint(cls, model: str, entry: CatalogEntry | None = None) -> Endpoint:
        return Endpoint(
            "video",
            frozenset({"text_to_video", "first_frame", "last_frame", "reference_images"}),
            audio=audio_protocol(cls.audio_track),
        )

    @property
    def video_capabilities(self) -> VideoCapabilities:
        caps = self.video_capabilities_for_model(self._video_model)
        if self._backend_type == "vertex":
            from dataclasses import replace

            return replace(caps, audio_track=VideoAudioMode.CONTROLLABLE)
        return caps

    @property
    def _request_base_url(self) -> str | None:
        """AI Studio 请求实际发往的域名（未配置即 SDK 缺省域名）；Vertex 域名不随用户配置变化，为 None。"""
        if self._backend_type == "vertex":
            return None
        return self._base_url or OFFICIAL_GOOGLE_AISTUDIO_BASE_URL

    async def generate(self, request: VideoGenerationRequest) -> VideoGenerationResult:
        """生成视频。任务创建和轮询阶段分离重试，避免瞬态错误导致重建任务。"""
        if request.reference_audio_files:
            raise VideoCapabilityError("video_reference_audio_unsupported", provider=self.name, model=self._video_model)
        if (
            not request.generate_audio
            and self._backend_type != "vertex"
            and (request.video_capabilities or self.video_capabilities)
            .audio_track_for_route("r2v" if request.reference_images else "i2v")
            .has_audio_track
        ):
            raise VideoCapabilityError("video_audio_switch_not_supported", provider=self.name, model=self._video_model)
        operation = await self._create_task(request)
        op_name = getattr(operation, "name", None)
        if not op_name:
            raise RuntimeError("Gemini 提交成功但未返回 operation.name，无法持久化 provider_job_id")
        await self._persist_provider_job_id(request, op_name, provider=PROVIDER_GEMINI, endpoint=self._request_base_url)
        done_operation = await self._poll_until_done(operation, request)
        return await self._collect_video(done_operation, request)

    async def resume_video(self, job_id: str, request: VideoGenerationRequest) -> VideoGenerationResult:
        """接续已 submit 的 Gemini 任务：按任务 ID 轮询并取件（见 :meth:`_resume_on_current_client`）。

        过期判定只覆盖按 job_id 查询 operation 的阶段：远端 GC 了 LRO 时，初次
        ``operations.get`` 与 mid-poll 的查询都会收到 NOT_FOUND，归类为 ResumeExpiredError
        让 worker finally 走 ``[resume_expired]``。operation 完成之后的取件失败（产物 URL 404 等）
        说明远端任务已成功、只是成片没取到，按取件失败原样上抛，不归过期。

        operation 只在提交它的域名上可查：AI Studio 续跑且提交域名与当下配置不同时，按同一份凭据
        另建绑定提交域名的实例接续（轮询与取件都走它），用完关闭其连接池。
        """
        submitted = normalize_base_url(request.submitted_base_url)
        if submitted and self._backend_type != "vertex" and submitted != self._request_base_url:
            replay = type(self)(
                backend_type=self._backend_type,
                api_key=self._api_key,
                rate_limiter=self._rate_limiter,
                video_model=self._video_model,
                base_url=submitted,
                transport_layer=self._transport_layer,
            )
            try:
                return await replay.resume_video(job_id, request)
            finally:
                await replay._client.aio.aclose()
                replay._client.close()
                await replay._close_injected_http_clients()
        return await self._resume_on_current_client(job_id, request)

    async def _resume_on_current_client(self, job_id: str, request: VideoGenerationRequest) -> VideoGenerationResult:
        """在当前客户端上按 ``job_id`` 轮询并取件；提交域名的回放由 :meth:`resume_video` 处理。

        用 name 重建 GenerateVideosOperation：Operation 是 ABC，不可实例化；具体 LRO 子类通过
        Pydantic v2 ``model_validate`` 接收 dict 构造（pyright 对 Pydantic 多继承的字段推断不全，用 model_validate 绕开）。
        """
        op = self._types.GenerateVideosOperation.model_validate({"name": job_id, "done": False})
        try:
            refreshed = await retry_async(
                lambda: self._client.aio.operations.get(op), retry_if=_should_retry_gemini_poll
            )
            done_operation = await self._poll_until_done(refreshed, request)
        except Exception as exc:
            if _is_gemini_not_found(exc):
                raise ResumeExpiredError(job_id=job_id, provider=PROVIDER_GEMINI) from exc
            raise
        return await self._collect_video(done_operation, request)

    async def _create_task(self, request: VideoGenerationRequest) -> Any:
        """创建 Gemini 视频生成任务（按共享提交语义重试，SDK 内建/隐式重试已关闭）。"""
        duration_str = str(request.duration_seconds)

        config_params: dict = {
            "aspect_ratio": request.aspect_ratio,
            "duration_seconds": duration_str,
        }
        if request.resolution is not None:
            config_params["resolution"] = request.resolution
        if self._backend_type == "vertex":
            config_params["generate_audio"] = request.generate_audio

        loaded = await asyncio.to_thread(read_video_images, request, self._video_model)

        def image_param(path: Path):
            image = loaded[Path(path)]
            return self._types.Image(image_bytes=image.content, mime_type=image.mime)

        if request.end_image is not None:
            config_params["last_frame"] = image_param(request.end_image)

        if request.reference_images:
            prepared_refs = [image_param(path) for path in request.reference_images]
            config_params["reference_images"] = [
                self._types.VideoGenerationReferenceImage(
                    image=prepared,
                    reference_type=self._types.VideoGenerationReferenceType.ASSET,
                )
                for prepared in prepared_refs
            ]

        config = self._types.GenerateVideosConfig(**config_params)

        source = self._types.GenerateVideosSource(
            prompt=request.prompt, image=image_param(request.start_image) if request.start_image else None
        )

        logger.info(
            "调用 %s 视频 SDK payload=%s",
            self.name,
            format_kwargs_for_log(
                {
                    "model": self._video_model,
                    "prompt": request.prompt,
                    "config": config_params,
                    "has_start_image": request.start_image is not None,
                    "reference_image_count": len(request.reference_images) if request.reference_images else 0,
                }
            ),
        )

        async def _submit_once() -> Any:
            if self._rate_limiter:
                await self._rate_limiter.acquire_async(self._video_model)
            return await self._client.aio.models.generate_videos(model=self._video_model, source=source, config=config)

        operation = await submit_sdk(
            _submit_once,
            on_resubmit_unsafe=request.on_provider_resubmit_unsafe,
            transport_errors=GEMINI_TRANSPORT_ERRORS,
        )
        op_name = getattr(operation, "name", "unknown")
        logger.info("视频生成已提交, operation=%s", op_name)
        return operation

    async def _poll_until_done(self, operation: Any, request: VideoGenerationRequest) -> Any:
        """轮询任务状态直到完成并返回完成态 operation，瞬态错误仅重试当次轮询请求。"""
        op_name = getattr(operation, "name", "unknown")
        logger.info("开始轮询 operation=%s ...", op_name)

        if not operation.done:
            operation = await poll_with_retry(
                poll_fn=lambda: self._client.aio.operations.get(operation),
                is_done=lambda op: op.done,
                is_failed=lambda op: None,
                max_wait=request.poll_timeout_seconds,
                label="Gemini",
                retry_if=_should_retry_gemini_poll,
                on_progress=lambda op, elapsed: logger.info(
                    "视频生成中... 已等待 %.0f 秒 (operation=%s)", elapsed, op_name
                ),
            )

        logger.info("视频生成完成 (operation=%s)", op_name)
        return operation

    async def _collect_video(self, operation: Any, request: VideoGenerationRequest) -> VideoGenerationResult:
        """校验完成态 operation 的产出，取件落盘并组装结果。"""
        op_name = getattr(operation, "name", "unknown")
        if not operation.response or not operation.response.generated_videos:
            error_detail = getattr(operation, "error", None)
            metadata = getattr(operation, "metadata", None)
            logger.error(
                "视频生成返回空结果: operation=%s, error=%s, metadata=%s",
                op_name,
                error_detail,
                metadata,
            )
            if error_detail:
                raise RuntimeError(f"视频生成失败: {error_detail}")
            raise RuntimeError("视频生成失败: API 返回空结果")

        generated_video = operation.response.generated_videos[0]
        video_ref = generated_video.video
        video_uri = video_ref.uri if video_ref else None

        await run_noninterruptible_sync(request.output_path.parent.mkdir, parents=True, exist_ok=True)
        await self._download_video_with_retry(video_ref, request.output_path)
        await faststart_video_artifact(request.output_path)

        return VideoGenerationResult(
            video_path=request.output_path,
            provider=PROVIDER_GEMINI,
            model=self._video_model,
            duration_seconds=request.duration_seconds,
            video_uri=video_uri,
            generate_audio=(request.video_capabilities or self.video_capabilities)
            .audio_track_for_route("r2v" if request.reference_images else "i2v")
            .output_audio(request.generate_audio),
        )

    async def _download_video_with_retry(self, video_ref, output_path: Path) -> None:
        """下载视频，重试走共用的产物下载预算。

        SDK 取件抛的不是 ``HTTPStatusError``，故退到按 ``retryable_errors`` 判定。
        """
        if self._backend_type == "vertex" and video_ref and getattr(video_ref, "video_bytes", None):
            await run_noninterruptible_sync(
                write_atomically, output_path, lambda target: target.write_bytes(video_ref.video_bytes)
            )
            return
        deadline = time.monotonic() + ARTIFACT_DOWNLOAD_MAX_WAIT_SECONDS
        await with_artifact_retry(
            lambda: run_sync_transaction(self._download_video, video_ref, output_path, deadline=deadline),
            label="Gemini",
            retry_if=_should_retry_gemini_download,
            max_wait=ARTIFACT_DOWNLOAD_MAX_WAIT_SECONDS,
        )

    def _download_video(self, video_ref, output_path: Path, *, deadline: float) -> None:
        """下载视频到本地文件 — 提取自 GeminiClient。

        三条落盘路径都经 ``write_atomically``：先写同目录 ``.part``，成功后原子改名，
        失败时 output_path 上不会出现被当作成品的残片（已有的旧成片也保持原样）。
        两条网络路径都设 I/O 超时并逐块比对 ``deadline``（``time.monotonic()`` 时刻），
        到期抛 ``TimeoutError``，线程不会比取件预算活得更久。
        """
        if self._backend_type == "vertex":
            if video_ref and hasattr(video_ref, "video_bytes") and video_ref.video_bytes:
                video_bytes = video_ref.video_bytes
                write_atomically(output_path, lambda target: target.write_bytes(video_bytes))
            elif video_ref and hasattr(video_ref, "uri") and video_ref.uri:
                uri = video_ref.uri
                write_atomically(output_path, lambda target: _fetch_uri(uri, target, deadline))
            else:
                raise RuntimeError("视频生成成功但无法获取视频数据")
        else:

            def write(target: Path) -> None:
                timeout_ms = int(_io_timeout(deadline) * 1000)
                with open(target, "wb") as handle:
                    self._client.files.download(
                        file=video_ref,
                        destination=_DeadlineWriter(handle, deadline),
                        config={"http_options": {"timeout": timeout_ms}},
                    )

            write_atomically(output_path, write)


class _DeadlineWriter(io.RawIOBase):
    """写入前比对墙钟期限的文件包装，期限已过即抛 ``TimeoutError``。

    I/O 超时只约束单次读取停滞，持续慢速出数据的下载由逐块比对期限结束。
    继承 ``RawIOBase`` 以满足 SDK ``destination`` 的 ``IOBase`` 类型。
    """

    def __init__(self, handle: BinaryIO, deadline: float) -> None:
        super().__init__()
        self._handle = handle
        self._deadline = deadline
        self.written = 0

    def writable(self) -> bool:
        return True

    def write(self, b: Buffer, /) -> int:
        if time.monotonic() >= self._deadline:
            raise TimeoutError("Gemini 成片下载超出取件预算")
        written = self._handle.write(b)
        self.written += written
        return written


def _io_timeout(deadline: float) -> float:
    """单次网络读写的超时：不超过 I/O 超时上限，也不越过期限；期限已过则直接抛 ``TimeoutError``。"""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Gemini 成片下载超出取件预算")
    return min(_DOWNLOAD_IO_TIMEOUT_SECONDS, remaining)


def _fetch_uri(uri: str, target: Path, deadline: float) -> None:
    """带 I/O 超时与期限检查，流式下载 ``uri`` 到 ``target``。

    HTTP 错误由 ``urlopen`` 抛 ``HTTPError``；正文短于 Content-Length 时抛
    ``ContentTooShortError``，截断文件不会被当成成片。
    """
    with urllib.request.urlopen(uri, timeout=_io_timeout(deadline)) as response, open(target, "wb") as handle:
        sink = _DeadlineWriter(handle, deadline)
        shutil.copyfileobj(response, sink, _DOWNLOAD_CHUNK_BYTES)
        expected = response.headers.get("Content-Length")
        if expected is not None and sink.written < int(expected):
            raise urllib.error.ContentTooShortError(
                f"retrieval incomplete: got only {sink.written} out of {expected} bytes",
                (str(target), response.headers),
            )


def write_atomically(output_path: Path, write: Callable[[Path], object]) -> None:
    """让 ``write`` 把内容写进同目录 ``<name>.part``，成功后 ``os.replace`` 改名为 output_path。

    各写入方都以 "wb" 直开目标路径，中途失败会留下截断文件；写 ``.part``
    可保证失败时 output_path 不被覆盖，``BaseException`` 时清掉残片。
    """
    partial_path = output_path.with_name(f"{output_path.name}.part")
    try:
        write(partial_path)
        os.replace(partial_path, output_path)
    except BaseException:
        partial_path.unlink(missing_ok=True)  # hard-delete: temp -- 原子写的 .part 文件
        raise


def _should_retry_gemini_poll(exc: Exception) -> bool:
    """Gemini 轮询重试谓词：复用共享轮询谓词，404 视为 operation 已过期不重试。"""
    return should_retry_poll(exc, retry_not_found=False, transport_errors=GEMINI_TRANSPORT_ERRORS)


def _should_retry_gemini_download(exc: Exception) -> bool:
    """Gemini 视频取件重试谓词：覆盖 urllib、httpx 与 SDK 状态/传输异常，确定性 4xx 快速失败。"""
    if isinstance(exc, urllib.error.HTTPError):
        return is_retryable_http_status(exc.code, retry_not_found=False)
    if isinstance(exc, (urllib.error.URLError, urllib.error.ContentTooShortError)):
        return True
    return should_retry_poll(exc, retry_not_found=False, transport_errors=GEMINI_TRANSPORT_ERRORS)


def _is_gemini_not_found(exc: BaseException) -> bool:
    """识别 Gemini operations.get 「operation 不存在 / 已过期」响应。

    只认 SDK ``APIError`` 携带的 HTTP 状态码 404：异常文本里的 "not found" / "expired"
    可能来自与 operation 存续无关的环节（传输层报错、上游失败原因），按子串判定会把它们
    误归过期。INVALID_ARGUMENT（400）同样不归过期：Gemini 用它表达入参不合法（如非法
    operation 格式），归过期会把客户端 bug 当成幽灵任务静默吞掉。
    """
    from google.genai import errors as genai_errors

    return isinstance(exc, genai_errors.APIError) and exc.code == 404


class VertexVideoBackend(GeminiVideoBackend):
    """以 Vertex 服务账号调用 Veo，可控制音轨。"""

    audio_track = VideoAudioMode.CONTROLLABLE
    default_backend_type = "vertex"
