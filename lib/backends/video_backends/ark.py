"""ArkVideoBackend — 火山方舟 Ark 视频生成后端。"""

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import httpx2

from arcreel_catalog_core import CatalogEntry
from arcreel_market_core.video_backend_contract import (
    DraftExpiredError,
    ProviderDraftOutput,
    ResumeExpiredError,
    VideoCapabilities,
    VideoCapabilityError,
    VideoDraftUpgradeRequest,
    VideoGenerationRequest,
    VideoGenerationResult,
)
from lib.backends.ark_shared import (
    ARK_JSON_HEADERS,
    ARK_TASKS_PATH,
    ark_base_url,
    ark_http_client,
    encode_ark_json_body,
    resolve_ark_api_key,
)
from lib.backends.backend_runtime import (
    ProviderJobIdPersistenceMixin,
    classify_video_download_errors,
    download_video,
    poll_with_retry,
    read_video_image_slots,
    reference_audio_to_data_uri,
    should_retry_download,
    should_retry_poll,
    submit_post,
    summarize_provider_reason,
)
from lib.backends.external_image_inputs import (
    ExternalImageUrlSession,
    UrlImageInputMixin,
    external_image_url_session,
)
from lib.backends.http_status_errors import ProviderRejectedError, raise_for_status_redacted
from lib.backends.provider_assets import (
    REFERENCE_IMAGE_ROLE,
    InferenceCredentialRef,
    InputImageRejectionCode,
    ProviderInputImageRejectedError,
    is_input_image_rejection,
)
from lib.backends.providers import PROVIDER_ARK
from lib.backends.transport_layer import TransportLayer
from lib.backends.video_backends.drafts import is_draft_expired, upgrade_poll_request
from lib.backends.video_backends.metering import video_upgrade_usage, video_usage
from lib.backends.video_capabilities import FRAME_AUDIO_EXCLUSIONS, VideoEndpointCapabilities
from lib.billing.metering import Usage
from lib.capabilities.kernel import AudioProtocol, DraftProtocol, Endpoint
from lib.infra.logging_utils import format_kwargs_for_log

logger = logging.getLogger(__name__)

_REFERENCE_AUDIO_MIME_TYPES = {".wav": "audio/wav", ".mp3": "audio/mp3"}

_SEEDANCE_FPS = 24
_SEEDANCE_DEFAULT_RESOLUTION = "720p"
_SEEDANCE_2_PIXELS: dict[tuple[str, str], tuple[int, int]] = {
    ("480p", "16:9"): (864, 496),
    ("480p", "4:3"): (752, 560),
    ("480p", "1:1"): (640, 640),
    ("480p", "3:4"): (560, 752),
    ("480p", "9:16"): (496, 864),
    ("480p", "21:9"): (992, 432),
    ("720p", "16:9"): (1280, 720),
    ("720p", "4:3"): (1112, 834),
    ("720p", "1:1"): (960, 960),
    ("720p", "3:4"): (834, 1112),
    ("720p", "9:16"): (720, 1280),
    ("720p", "21:9"): (1470, 630),
    ("1080p", "16:9"): (1920, 1080),
    ("1080p", "4:3"): (1664, 1248),
    ("1080p", "1:1"): (1440, 1440),
    ("1080p", "3:4"): (1248, 1664),
    ("1080p", "9:16"): (1080, 1920),
    ("1080p", "21:9"): (2206, 946),
    ("4k", "16:9"): (3840, 2160),
    ("4k", "4:3"): (3326, 2494),
    ("4k", "1:1"): (2880, 2880),
    ("4k", "3:4"): (2494, 3326),
    ("4k", "9:16"): (2160, 3840),
    ("4k", "21:9"): (4398, 1886),
}
_SEEDANCE_2_5_PIXELS: dict[tuple[str, str], tuple[int, int]] = {
    **_SEEDANCE_2_PIXELS,
    ("480p", "16:9"): (854, 480),
    ("480p", "9:16"): (480, 854),
}

_CATALOG_SERVICE_TIERS = {"default": "standard"}


_SEEDANCE_2_5_DRAFT_PROTOCOL = DraftProtocol(
    trigger="flag",
    draft_resolutions=("480p",),
    upgrade_resolutions=("1080p", "4k"),
    default_ttl_hours=336,
)


@dataclass(frozen=True)
class SeedanceEndpoint:
    """一个 Seedance 内置调用端点的请求结构与计量（通道事实，与型号名无关）。

    Seedance 1、2、2.5 共用同一个创建任务与轮询接口，差别在请求体、计量和素材引用的契约上，各是一个调用端点。
    同一端点下各型号接受哪些输入是模型事实，记在模型条目上（``lib.backends.video_capabilities``）。
    """

    key: str
    sends_service_tier: bool
    token_pixels: Mapping[tuple[str, str], tuple[int, int]] | None
    reference_image_asset: bool
    first_frame_ratio_adaptive_only: bool
    draft_protocol: DraftProtocol | None = None


SEEDANCE_1 = SeedanceEndpoint(
    key="ark-seedance-1",
    sends_service_tier=True,
    token_pixels=None,
    reference_image_asset=False,
    first_frame_ratio_adaptive_only=False,
)
SEEDANCE_2 = SeedanceEndpoint(
    key="ark-seedance-2",
    sends_service_tier=False,
    token_pixels=_SEEDANCE_2_PIXELS,
    reference_image_asset=True,
    first_frame_ratio_adaptive_only=False,
)
SEEDANCE_2_5 = SeedanceEndpoint(
    key="ark-seedance-2-5",
    sends_service_tier=False,
    token_pixels=_SEEDANCE_2_5_PIXELS,
    reference_image_asset=True,
    first_frame_ratio_adaptive_only=True,
    draft_protocol=_SEEDANCE_2_5_DRAFT_PROTOCOL,
)


def _draft_resolution(requested: str | None, protocol: DraftProtocol) -> str:
    return (requested or "").strip().lower() or protocol.draft_resolutions[0]


def _retry_ark_download(exc: Exception) -> bool:
    """产物下载共用谓词 ⊕ Ark 特有的「任务已成功但产物未就绪」形态（400 video_not_ready）。"""
    if (
        isinstance(exc, httpx2.HTTPStatusError)
        and exc.response.status_code == 400
        and "video_not_ready" in str(exc.response.text)
    ):
        return True
    return should_retry_download(exc)


def _safe_create_params_for_log(create_params: dict[str, Any]) -> dict[str, Any]:
    """请求参数的安全日志视图：content 数组按条目类型折叠成计数，不展开内嵌素材。

    content 里的图片与音频都是 base64 data URI。``format_kwargs_for_log`` 只截断长字符串、
    不认识这层结构，直接交给它会把每个素材的 base64 前缀写进 info 日志（音频还可能带上
    mp3 文件头的 ID3 元数据）。dashscope / vidu / minimax 三家各有同名的安全视图，同为
    对齐 CodeQL clear-text-logging。

    prompt 是用户文本、不是素材，仍按 ``format_kwargs_for_log`` 的既有截断规则输出，
    以保留排查生成效果时最常用的那一项。
    """
    view = {key: value for key, value in create_params.items() if key != "content"}
    content = create_params.get("content")
    if isinstance(content, list):
        counts: dict[str, int] = {}
        for item in content:
            kind = item.get("type", "unknown") if isinstance(item, dict) else "unknown"
            counts[kind] = counts.get(kind, 0) + 1
        view["content"] = "<" + ", ".join(f"{n} {kind}" for kind, n in sorted(counts.items())) + ">"
        prompt = next(
            (item.get("text") for item in content if isinstance(item, dict) and item.get("type") == "text"), None
        )
        if isinstance(prompt, str):
            view["prompt"] = prompt
    return view


def _reference_asset_uris(request: VideoGenerationRequest) -> list[str | None]:
    """与参考图等长同序的素材引用；请求没有给出时全部为 None。"""
    refs = request.reference_images or []
    uris = request.reference_image_asset_uris
    if uris is None:
        return [None] * len(refs)
    if len(uris) != len(refs):
        raise ValueError("reference_image_asset_uris must align with reference_images")
    return list(uris)


class ArkVideoBackend(UrlImageInputMixin, VideoEndpointCapabilities, ProviderJobIdPersistenceMixin):
    """Ark (火山方舟) 视频生成后端：Seedance 各代端点的公共实现，请求结构与计量的差异由 :attr:`endpoint` 给出。

    三个端点各是一个子类（:class:`Seedance1VideoBackend` 等），注册表、能力声明与计量按子类认定端点，不按型号名。
    """

    endpoint: ClassVar[SeedanceEndpoint]
    URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = frozenset({"start_image", "end_image", "reference_images"})

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        transport_layer: TransportLayer | None = None,
        inference_credential: InferenceCredentialRef | None = None,
    ):
        self._transport_layer = transport_layer
        self._api_key = resolve_ark_api_key(api_key)
        self._base_url = ark_base_url(base_url)
        if not model:
            raise ValueError("ArkVideoBackend 需要指定模型")
        self._model = model
        self._inference_credential = inference_credential

    @property
    def name(self) -> str:
        return PROVIDER_ARK

    @property
    def inference_credential(self) -> InferenceCredentialRef | None:
        """本实例发请求实际使用的推理凭证，素材库按它的绑定选用供应商素材；装配时没有给出则为 None。"""
        return self._inference_credential

    @property
    def provider_asset_roles(self) -> frozenset[str]:
        """可以用 ``asset://`` 素材引用代替图片内容的槽位，由端点声明（见 :attr:`SeedanceEndpoint.reference_image_asset`）。

        首帧、尾帧没有官方契约，不声明；未声明的槽位照常发送图片内容。
        """
        return frozenset({REFERENCE_IMAGE_ROLE}) if self.endpoint.reference_image_asset else frozenset()

    @property
    def model(self) -> str:
        return self._model

    @classmethod
    def estimate_video_tokens(cls, *, resolution: str | None, ratio: str, seconds: int) -> float | None:
        """按官方公式估算一次请求的视频 token；端点不按视频 token 计量、宽高比为 ``adaptive`` 或档位不在像素表里时为 ``None``。

        内置调用通道不发送输入视频，输入视频时长恒为 0。
        """
        pixels = cls.endpoint.token_pixels
        if pixels is None:
            return None
        size = pixels.get(((resolution or _SEEDANCE_DEFAULT_RESOLUTION).lower(), ratio))
        if size is None:
            return None
        width, height = size
        return seconds * width * height * _SEEDANCE_FPS / 1024

    @classmethod
    def metered_usage(
        cls,
        model: str,
        request: VideoGenerationRequest,
        result: VideoGenerationResult | None = None,
        *,
        entry: CatalogEntry | None = None,
    ) -> Usage:
        """这次请求的计量（见 :mod:`lib.backends.video_backends.metering`），按端点认定，与型号名和条目无关。

        视频 token 结算取供应商回报的 ``completion_tokens``（``result.usage_tokens``），预估按
        :meth:`estimate_video_tokens` 换算。服务档只在请求体带它的端点上上报，与请求构造同一判定。
        ``model`` 与 ``entry`` 是计量契约的统一入参，本通道不读。
        """
        del model, entry
        if request.draft and cls.endpoint.draft_protocol is not None:
            resolution: str | None = _draft_resolution(request.resolution, cls.endpoint.draft_protocol)
        else:
            resolution = request.resolution.lower() if request.resolution is not None else None
        tokens = (
            result.usage_tokens
            if result is not None
            else cls.estimate_video_tokens(
                resolution=resolution, ratio=request.aspect_ratio, seconds=request.duration_seconds
            )
        )
        tier = request.service_tier
        return video_usage(
            request,
            result,
            seconds=request.duration_seconds,
            resolution=resolution,
            audio=request.generate_audio,
            video_tokens=tokens,
            dimensions=(
                {"service_tier": _CATALOG_SERVICE_TIERS.get(tier, tier)} if cls.endpoint.sends_service_tier else None
            ),
        )

    @classmethod
    def describe_video_endpoint(cls, model: str, entry: CatalogEntry | None = None) -> Endpoint:
        return Endpoint(
            "video",
            frozenset({"text_to_video", "first_frame", "last_frame", "reference_images", "reference_audio"}),
            audio=AudioProtocol.SWITCH,
            # 仅确认参考生视频可用参考音频，首尾帧与音频混用尚未验证。
            exclusive_inputs=FRAME_AUDIO_EXCLUSIONS,
            defaults={"first_frame_ratio_adaptive_only": cls.endpoint.first_frame_ratio_adaptive_only},
            draft=cls.endpoint.draft_protocol,
        )

    @property
    def video_capabilities(self) -> VideoCapabilities:
        return self.video_capabilities_for_model(self._model)

    def _raise_for_input_image_rejection(self, request: VideoGenerationRequest, error: object) -> None:
        """方舟不报告被拒图片的位置。按实发槽位与素材引用选择指引，只有单张参考图可以点名。"""
        if not isinstance(error, dict) or not is_input_image_rejection(error.get("code")):
            return
        asset_uris = _reference_asset_uris(request)
        all_assets = bool(asset_uris) and all(uri is not None for uri in asset_uris)
        reference_index = None
        if request.start_image is not None or request.end_image is not None:
            code = InputImageRejectionCode.FRAME
        elif asset_uris and (all_assets or REFERENCE_IMAGE_ROLE in self.provider_asset_roles):
            code = InputImageRejectionCode.ASSET if all_assets else InputImageRejectionCode.REFERENCE
            reference_index = 0 if len(asset_uris) == 1 else None
        else:
            code = InputImageRejectionCode.PLAIN
        raise ProviderInputImageRejectedError(
            provider_code=error["code"],
            provider_reason=summarize_provider_reason(error.get("message")),
            reference_index=reference_index,
            code=code,
        )

    def _task_failure(self, task: dict, request: VideoGenerationRequest, *, resume_job_id: str | None) -> str | None:
        """输入图片被拒、续跑任务过期时抛结构化错误，其余失败返回原因文本。"""
        status = task["status"]
        if status not in ("failed", "expired"):
            return None
        error = task.get("error")
        self._raise_for_input_image_rejection(request, error)
        if resume_job_id is not None and (status == "expired" or _ark_task_missing(str(error))):
            raise ResumeExpiredError(job_id=resume_job_id, provider=PROVIDER_ARK)
        return f"Ark 视频生成失败(status={status}): {error or 'Unknown error'}"

    async def generate(self, request: VideoGenerationRequest) -> VideoGenerationResult:
        """生成视频。任务创建和轮询阶段分离重试，避免瞬态错误导致重建任务。"""
        async with external_image_url_session(task_id=request.task_id) as url_session:
            image_content = await self._build_image_content_async(request, url_session)
            url_session.mark_submitting()
            provider_task_id = await self._create_task(request, image_content=image_content)
            url_session.mark_submitted()
            await self._persist_provider_job_id(
                request, provider_task_id, provider=PROVIDER_ARK, endpoint=self._base_url
            )
            return await self._poll_until_done(provider_task_id, request, url_session=url_session)

    async def resume_video(self, job_id: str, request: VideoGenerationRequest) -> VideoGenerationResult:
        """只轮询已提交的任务并下载，任务失效的判断限于轮询阶段。"""
        return await self._poll_until_done(job_id, request, is_resume=True)

    async def _create_task(
        self,
        request: VideoGenerationRequest,
        *,
        image_content: list[dict[str, Any]],
    ) -> str:
        """创建 Ark 视频生成任务（按共享提交语义重试）。"""
        content: list[dict[str, Any]] = [{"type": "text", "text": request.prompt}, *image_content]

        if request.reference_audio_files:
            audio_data_uris = await asyncio.gather(
                *[
                    asyncio.to_thread(
                        reference_audio_to_data_uri,
                        Path(audio_path),
                        model=self._model,
                        mime_types=_REFERENCE_AUDIO_MIME_TYPES,
                    )
                    for audio_path in request.reference_audio_files
                ]
            )
            content.extend(
                {
                    "type": "audio_url",
                    "audio_url": {"url": data_uri},
                    "role": "reference_audio",
                }
                for data_uri in audio_data_uris
            )

        create_params: dict[str, Any] = {
            "model": self._model,
            "content": content,
            "ratio": request.aspect_ratio,
            "duration": request.duration_seconds,
            "generate_audio": request.generate_audio,
            "watermark": False,
        }
        if request.draft:
            if self.endpoint.draft_protocol is None:
                raise VideoCapabilityError("video_draft_unsupported", provider=self.name, model=self._model)
            draft_res = _draft_resolution(request.resolution, self.endpoint.draft_protocol)
            if draft_res not in self.endpoint.draft_protocol.draft_resolutions:
                raise VideoCapabilityError(
                    "video_draft_resolution_unsupported",
                    model=self._model,
                    resolution=request.resolution,
                    supported=", ".join(self.endpoint.draft_protocol.draft_resolutions),
                )
            create_params["draft"] = True
            create_params["resolution"] = draft_res
        elif request.resolution is not None:
            create_params["resolution"] = request.resolution.lower()
        if self.endpoint.sends_service_tier:
            create_params["service_tier"] = request.service_tier
        if request.seed is not None:
            create_params["seed"] = request.seed

        logger.info(
            "调用 %s 视频请求参数=%s", self.name, format_kwargs_for_log(_safe_create_params_for_log(create_params))
        )
        task_id = await self._submit_task(create_params, request)
        logger.info("Ark 任务已创建: %s", task_id)
        return task_id

    async def _submit_task(
        self, create_params: dict[str, Any], request: VideoGenerationRequest | VideoDraftUpgradeRequest
    ) -> str:
        body = await asyncio.to_thread(encode_ark_json_body, create_params)
        async with ark_http_client(self._base_url, self._api_key, self._transport_layer) as client:
            try:
                response = await submit_post(
                    lambda: client.post(ARK_TASKS_PATH, content=body, headers=ARK_JSON_HEADERS),
                    provider=self.name,
                    on_resubmit_unsafe=request.on_provider_resubmit_unsafe,
                    log_response_body=False,
                )
            except Exception as exc:
                if isinstance(request, VideoDraftUpgradeRequest):
                    if is_draft_expired(exc, extra_markers=("tasknotfound",)):
                        raise DraftExpiredError(str(exc)) from exc
                elif isinstance(exc, ProviderRejectedError):
                    self._raise_for_input_image_rejection(request, _ark_error_details(exc.response))
                raise
        if request.on_provider_resubmit_unsafe is not None:
            request.on_provider_resubmit_unsafe()
        payload = response.json()
        task_id = payload.get("id") if isinstance(payload, dict) else None
        if not isinstance(task_id, str) or not task_id:
            operation = "样片转正片" if isinstance(request, VideoDraftUpgradeRequest) else "视频创建"
            raise ValueError(f"Ark {operation}响应缺少任务 ID")
        return task_id

    @staticmethod
    async def _download_video_with_retry(video_url: str, output_path) -> None:
        """单独重试视频下载，避免下载失败导致重新生成视频而浪费额度。

        Ark 的视频 URL 在任务 succeeded 后可能仍未就绪，此时返回的是 400 video_not_ready
        而非产物通道常见的 403/404，故在共用谓词之上补这一条。
        """
        await download_video(video_url, output_path, label="Ark", retry_if=_retry_ark_download)

    async def _build_image_content_async(
        self, request: VideoGenerationRequest, url_session: ExternalImageUrlSession
    ) -> list[dict[str, Any]]:
        """首帧 / 尾帧 / 参考图 → image_url 条目；保持 ``asset://`` 优先于外部图片 URL。"""
        ref_urls = _reference_asset_uris(request)
        if any(ref_urls) and REFERENCE_IMAGE_ROLE not in self.provider_asset_roles:
            raise ValueError(f"model {self._model} does not accept provider asset references")
        start, end = request.start_image, request.end_image
        refs = list(request.reference_images or ())
        url_targets: list[tuple[str, int | None, Path]] = []
        if start is not None and self.image_input_uses_url("start_image"):
            url_targets.append(("start", None, Path(start)))
        if end is not None and self.image_input_uses_url("end_image"):
            url_targets.append(("end", None, Path(end)))
        if self.image_input_uses_url("reference_images"):
            for index, path in enumerate(refs):
                if ref_urls[index] is None:
                    url_targets.append(("ref", index, Path(path)))
        issued_urls = await url_session.issue_urls([path for _slot, _idx, path in url_targets])
        start_url: str | None = None
        end_url: str | None = None
        for (slot, index, _path), url in zip(url_targets, issued_urls, strict=True):
            if slot == "start":
                start_url = url
            elif slot == "end":
                end_url = url
            elif index is not None:
                ref_urls[index] = url

        def build_content() -> list[dict[str, Any]]:
            images = read_video_image_slots(
                start if start_url is None else None,
                end if end_url is None else None,
                refs,
                self._model,
                remote_indices=frozenset(i for i, uri in enumerate(ref_urls, 1) if uri is not None),
            )
            content = []
            for role, path, uri in (
                ("first_frame", start, start_url),
                ("last_frame", end, end_url),
                *(("reference_image", path, uri) for path, uri in zip(refs, ref_urls, strict=True)),
            ):
                if path is not None:
                    url = uri or images[Path(path)].data_uri()
                    content.append({"type": "image_url", "image_url": {"url": url}, "role": role})
            return content

        return await asyncio.to_thread(build_content)

    async def _poll_until_done(
        self,
        task_id: str,
        request: VideoGenerationRequest,
        *,
        url_session: ExternalImageUrlSession | None = None,
        is_resume: bool = False,
    ) -> VideoGenerationResult:
        """轮询任务状态直到完成，瞬态错误仅重试当次轮询请求。"""
        base_url = ark_base_url(request.submitted_base_url or self._base_url)
        async with ark_http_client(base_url, self._api_key, self._transport_layer) as client:

            async def poll() -> dict:
                response = await client.get(f"{ARK_TASKS_PATH}/{task_id}")
                if response.is_client_error:
                    self._raise_for_input_image_rejection(request, _ark_error_details(response))
                if is_resume and (
                    response.status_code == 404
                    or (
                        response.is_client_error
                        and response.status_code not in (401, 403)
                        and _ark_task_missing(response.text)
                    )
                ):
                    raise ResumeExpiredError(job_id=task_id, provider=PROVIDER_ARK)
                raise_for_status_redacted(response)
                task = response.json()
                if url_session is not None and task["status"] in ("succeeded", "failed", "expired"):
                    url_session.mark_settled()
                return task

            result = await poll_with_retry(
                poll_fn=poll,
                is_done=lambda r: r["status"] == "succeeded",
                is_failed=lambda r: self._task_failure(r, request, resume_job_id=task_id if is_resume else None),
                max_wait=request.poll_timeout_seconds,
                retry_if=_should_retry_ark_poll,
                label="Ark",
                on_progress=lambda r, elapsed: logger.info(
                    "Ark 视频生成中... 状态: %s, 已等待 %d 秒", r["status"], int(elapsed)
                ),
            )

        video_url = result["content"]["video_url"]
        with classify_video_download_errors():
            await self._download_video_with_retry(video_url, request.output_path)

        draft_output = (
            ProviderDraftOutput(
                provider_draft_id=task_id,
                draft_resolution=_draft_resolution(request.resolution, self.endpoint.draft_protocol),
                expires_at=None,
                expires_at_source="unknown",
            )
            if request.draft and self.endpoint.draft_protocol is not None
            else None
        )
        return VideoGenerationResult(
            video_path=request.output_path,
            provider=PROVIDER_ARK,
            model=self._model,
            duration_seconds=request.duration_seconds,
            video_uri=video_url,
            seed=result.get("seed"),
            usage_tokens=(result.get("usage") or {}).get("completion_tokens"),
            task_id=task_id,
            generate_audio=request.generate_audio,
            draft_output=draft_output,
        )


class Seedance1VideoBackend(ArkVideoBackend):
    """``ark-seedance-1``：Seedance 1.x 的请求结构与计量。"""

    endpoint = SEEDANCE_1


class Seedance2VideoBackend(ArkVideoBackend):
    """``ark-seedance-2``：Seedance 2.0 的请求结构与计量。"""

    endpoint = SEEDANCE_2


class Seedance25VideoBackend(ArkVideoBackend):
    """``ark-seedance-2-5``：Seedance 2.5 的请求结构、计量与样片转正片协议。"""

    endpoint = SEEDANCE_2_5

    @classmethod
    def metered_upgrade_usage(
        cls,
        model: str,
        request: VideoDraftUpgradeRequest,
        result: VideoGenerationResult | None = None,
        *,
        entry: CatalogEntry | None = None,
    ) -> Usage:
        del model, entry
        target_res = request.target_resolution.strip().lower()
        tokens = (
            result.usage_tokens
            if result is not None
            else cls.estimate_video_tokens(
                resolution=target_res, ratio=request.aspect_ratio, seconds=request.duration_seconds
            )
        )
        return video_upgrade_usage(
            request,
            result,
            resolution=target_res,
            audio=request.generate_audio,
            video_tokens=tokens,
        )

    async def upgrade_draft(self, request: VideoDraftUpgradeRequest) -> VideoGenerationResult:
        """方舟 Seedance 2.5 样片转正片：提交 draft_task 引用与目标 resolution，不重传提示词或素材。"""
        target_res = request.target_resolution.strip().lower()
        if target_res not in _SEEDANCE_2_5_DRAFT_PROTOCOL.upgrade_resolutions:
            raise VideoCapabilityError(
                "video_resolution_not_supported",
                model=self._model,
                resolution=request.target_resolution,
                supported=", ".join(_SEEDANCE_2_5_DRAFT_PROTOCOL.upgrade_resolutions),
            )
        create_params: dict[str, Any] = {
            "model": self._model,
            "content": [{"type": "draft_task", "draft_task": {"id": request.provider_draft_id}}],
            "resolution": target_res,
            "watermark": False,
        }
        logger.info(
            "调用 %s 样片转正片参数=%s", self.name, format_kwargs_for_log(_safe_create_params_for_log(create_params))
        )
        poll_request = upgrade_poll_request(request, target_res)
        task_id = await self._submit_task(create_params, request)
        logger.info("Ark 样片转正片任务已创建: %s", task_id)
        await self._persist_provider_job_id(poll_request, task_id, provider=PROVIDER_ARK, endpoint=self._base_url)
        return await self._poll_until_done(task_id, poll_request)


SEEDANCE_BACKENDS: Mapping[str, type[ArkVideoBackend]] = {
    backend.endpoint.key: backend for backend in (Seedance1VideoBackend, Seedance2VideoBackend, Seedance25VideoBackend)
}


def _ark_error_details(response: httpx2.Response) -> dict:
    try:
        payload = response.json()
    except ValueError:
        return {}
    if isinstance(payload, dict):
        error = payload.get("error", payload)
        if isinstance(error, dict):
            return error
    return {}


def _should_retry_ark_poll(exc: Exception) -> bool:
    return should_retry_poll(exc, retry_not_found=False)


def _ark_task_missing(message: str) -> bool:
    """仅识别任务本身失效，避免把凭证或输入 URL 过期当作任务过期。"""
    text = message.lower()
    return any(
        token in text
        for token in (
            "task_not_found",
            "tasknotfound",
            "task_expired",
            "taskexpired",
            "task expired",
            "task has expired",
        )
    )
