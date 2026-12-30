"""DashScopeVideoBackend — 阿里百炼视频生成后端（异步两步式）。

走原生 video-generation/video-synthesis 异步端点：submit 取 task_id → 轮询
GET /tasks/{id} 至 SUCCEEDED → 下载 video_url。覆盖 happyhorse-1.0 / happyhorse-1.1
与 wan2.7 系列的 t2v / i2v / r2v，以及单模型通吃三条路径的 wan3.0。
HappyWan、PixVerse 与可灵的独立协议及官方出处见 docs/api-docs/providers/dashscope.md。

schema 的确权程度按型号分两档：happyhorse 与 wan2.7 依据 docs/api-docs/providers/dashscope.md 所列一手
官方文档核实；wan3.0 无可用官方页面，其请求形态按 2.7 形状类推，出处与类推范围见 _WAN3_*
常量处的说明。

注：t2v/i2v 起始帧用 media[{type:"first_frame"}]（first_frame type 在 r2v media
枚举中确权）；尾帧 / 续写字段在一手 docs 未确权，故 happyhorse 与 wan2.7 的 i2v 仅
声明首帧能力，不臆造。wan3.0 的尾帧是上述类推档的一部分，不受这条约束。
"""

import asyncio
import logging
import re
from dataclasses import dataclass, replace
from pathlib import Path
from types import EllipsisType
from typing import ClassVar

import httpx2
from PIL import Image

from arcreel_catalog_core import CatalogEntry
from arcreel_market_core.video_backend_contract import (
    DraftExpiredError,
    ProviderDraftOutput,
    ReferenceAudioMode,
    ResumeExpiredError,
    VideoAudioMode,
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
    poll_with_retry,
    read_video_image_slots,
    read_video_images,
    recording_poll,
    resume_expiry_gate,
    should_retry_poll,
    submit_post,
)
from lib.backends.dashscope_model_names import (
    WAN3_MODEL_KEY,
    WAN27_PROFILE_KEYS,
    classify_wan_model,
    find_known_profile_key,
)
from lib.backends.dashscope_shared import (
    DASHSCOPE_URL_IMAGE_EXTENSIONS,
    DASHSCOPE_URL_IMAGE_FORMATS,
    DASHSCOPE_URL_IMAGE_SUPPORTED_TEXT,
    dashscope_failure_reason,
    dashscope_headers,
    dashscope_native_base_url,
    extract_billing_duration,
    extract_output_video_seconds,
    extract_task_id,
    extract_video_url,
    inspect_local_image_metadata,
    is_dashscope_expired,
    is_dashscope_terminal,
    resolve_dashscope_api_key,
    safe_body_for_log,
)
from lib.backends.data_uri import file_to_data_uri
from lib.backends.external_image_inputs import (
    ExternalImageUrlSession,
    UrlImageInputMixin,
    external_image_extension_and_size,
    external_image_url_session,
)
from lib.backends.http_status_errors import raise_for_status_redacted
from lib.backends.input_limits import excess_image_names, reference_image_name
from lib.backends.providers import PROVIDER_DASHSCOPE
from lib.backends.transport_layer import TransportLayer
from lib.backends.video_backends.dashscope_kling import DashScopeKlingVideoContract, validate_kling_images
from lib.backends.video_backends.metering import video_upgrade_usage, video_usage
from lib.backends.video_backends.name_family import EntryBoundCapabilities, match_by_names
from lib.backends.video_capabilities import (
    FRAME_AUDIO_EXCLUSIONS,
    VideoEndpointCapabilities,
    audio_protocol,
    reference_image_limit,
)
from lib.backends.video_frame_slots import gate_video_request
from lib.billing.metering import Usage
from lib.capabilities.kernel import DraftProtocol, Endpoint
from lib.infra.ffmpeg import FfmpegUnavailableError
from lib.infra.logging_utils import format_kwargs_for_log
from lib.infra.media_probe import MediaProbeError, probe_media
from lib.speech.audio_utils import probe_existing_media_duration_seconds

logger = logging.getLogger(__name__)


_REFERENCE_AUDIO_MIME_TYPES = {".wav": "audio/wav", ".mp3": "audio/mpeg"}


def _read_reference_audio_or_none(path: Path) -> str | None:
    """参考音频 → base64 data URI；文件缺失或 IO 失败返回 None（格式另由调用方先行拒绝）。"""
    mime = _REFERENCE_AUDIO_MIME_TYPES[path.suffix.lower()]
    if not path.is_file():
        return None
    try:
        return file_to_data_uri(path, mime)
    except OSError as exc:
        logger.warning("DashScope 参考音频读取失败: %s (%s)", path, exc)
        return None


DEFAULT_MODEL = "happyhorse-1.1-i2v"

_VIDEO_ENDPOINT = "/services/aigc/video-generation/video-synthesis"


_WAN27_MAX_PROMPT_CHARS = 5000

_WAN3_MAX_PROMPT_CHARS = 20000

_DEFAULT_PROTOCOL_SLOTS: frozenset[str] = frozenset(
    {"text_to_video", "first_frame", "last_frame", "reference_images", "reference_audio"}
)
_PIXVERSE_PROTOCOL_SLOTS: frozenset[str] = frozenset({"text_to_video", "first_frame"})
_PIXVERSE_ASPECT_RATIOS: tuple[str, ...] = ("16:9", "4:3", "1:1", "3:4", "9:16", "3:2", "2:3", "21:9")
_PIXVERSE_MAX_PROMPT_CHARS = 5000
_PIXVERSE_MAX_IMAGE_BYTES = 20 * 1024 * 1024
_PIXVERSE_MAX_IMAGE_EDGE = 10000


@dataclass(frozen=True)
class DashScopeVideoEndpoint:
    """同一异步 API 下不同的音轨、参考图、首帧形态与域名契约。"""

    audio_switch: bool = False
    reference_required: bool = False
    reference_audio_per_image: bool = False
    wan3_host: bool = False
    send_seed: bool = True
    output_seconds_fields: tuple[str, ...] = ()
    first_frame_media_type: str = "first_frame"
    aspect_ratio_param: str = "ratio"
    protocol_slots: frozenset[str] = _DEFAULT_PROTOCOL_SLOTS
    allowed_aspect_ratios: tuple[str, ...] | None = None
    default_max_prompt_chars: int | None = None
    first_frame_allowed_formats: frozenset[str] | None = None
    first_frame_max_bytes: int | None = None
    first_frame_max_edge: int | None = None

    @property
    def audio_track(self) -> VideoAudioMode:
        """音轨形态由请求是否下发 ``parameters.audio`` 决定：不下发时上游按默认出有声成片。

        百炼视频请求没有对所有型号通用的音轨开关，官方出处见 ``docs/api-docs/endpoints/dashscope-video.md``。
        能力声明、请求与计量都读这一位，不会各说一套。
        """
        return VideoAudioMode.CONTROLLABLE if self.audio_switch else VideoAudioMode.ALWAYS_ON


_MODEL_PROFILES = {
    **dict.fromkeys(WAN27_PROFILE_KEYS, _WAN27_MAX_PROMPT_CHARS),
    WAN3_MODEL_KEY: _WAN3_MAX_PROMPT_CHARS,
}


def _sent_resolution(request: VideoGenerationRequest) -> str:
    """百炼的分辨率参数使用大写，未指定时下发 720P。"""
    return (request.resolution or "720p").upper()


def _match_profile_key(model: str) -> str | None:
    """按名字解析请求形态档的 key：先精确命中，再容忍代理中转的前后缀装饰；认不得时为 ``None``。

    infer_endpoint 用 classify_wan_model 的同一结论路由到 百炼异步视频端点，故此处也须
    子串容忍，否则 "proxy/happyhorse-1.0-r2v" / "wan2.7-r2v-0715" 这类装饰名会退回通道声明、丢掉 r2v 的请求形态，_build_media 据此构造出错误 payload。
    仅带系列名而无变体后缀（如裸 "happyhorse"）无法判别 t2v/i2v/r2v，按设计认不得。
    """
    normalized = (model or "").strip().lower()
    if not normalized:
        return None
    if normalized in _MODEL_PROFILES:
        return normalized
    classification = classify_wan_model(normalized)
    if not classification.has_known_modality:
        return None
    if classification.profile_key is not None:
        normalized = classification.profile_key
    return find_known_profile_key(normalized, _MODEL_PROFILES)


def _profile_key_for_model(model: str | None, entry: CatalogEntry | None = None) -> str | None:
    """model 的请求形态档 key：名字按 name_family 的规则逐个解析（``entry`` 是对应的条目），都认不得时为 ``None``。"""
    return match_by_names(model or "", _match_profile_key, entry=entry)


class DashScopeVideoBackend(
    UrlImageInputMixin, VideoEndpointCapabilities, EntryBoundCapabilities, ProviderJobIdPersistenceMixin
):
    """阿里百炼视频后端（异步 video-synthesis 端点）；本类即通用端点 ``dashscope-video``，不下发音轨开关、固定有声。"""

    endpoint: ClassVar[DashScopeVideoEndpoint] = DashScopeVideoEndpoint()
    URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = frozenset({"start_image", "end_image", "reference_images"})

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        wan3_base_url: str | None = None,
        http_timeout: float = 60.0,
        transport_layer: TransportLayer | None = None,
    ) -> None:
        self._api_key = resolve_dashscope_api_key(api_key)
        self._base_url = dashscope_native_base_url(base_url)
        cleaned_maas = (wan3_base_url or "").strip()
        self._wan3_base_url = dashscope_native_base_url(cleaned_maas) if cleaned_maas else None
        self._model = model or DEFAULT_MODEL
        self._http_timeout = http_timeout
        self._transport_layer = transport_layer

    @property
    def name(self) -> str:
        return PROVIDER_DASHSCOPE

    @property
    def model(self) -> str:
        return self._model

    @classmethod
    def describe_video_endpoint(cls, model: str, entry: CatalogEntry | EllipsisType | None = ...) -> Endpoint:
        if cls.endpoint.default_max_prompt_chars is not None:
            max_prompt_chars: int | None = cls.endpoint.default_max_prompt_chars
        else:
            if entry is None:
                profile = _match_profile_key(model)
            else:
                profile = _profile_key_for_model(model, None if isinstance(entry, EllipsisType) else entry)
            max_prompt_chars = _MODEL_PROFILES.get(profile or "")
        return Endpoint(
            "video",
            cls.endpoint.protocol_slots,
            audio=audio_protocol(cls.endpoint.audio_track),
            exclusive_inputs=tuple(group for group in FRAME_AUDIO_EXCLUSIONS if group <= cls.endpoint.protocol_slots),
            defaults={
                "reference_audio_per_image": cls.endpoint.reference_audio_per_image,
                "max_prompt_chars": max_prompt_chars,
            },
        )

    @property
    def video_capabilities(self) -> VideoCapabilities:
        return self.video_capabilities_for_model(self._model, self._binding)

    @property
    def _request_base_url(self) -> str:
        """本型号请求实际走的域名。

        提交与轮询共用同一个：任务 id 只在创建它的 endpoint 上可查，两者分家会让 wan3.0
        任务提交成功后轮询到 404。
        """
        if self._wan3_base_url and self.endpoint.wan3_host:
            return self._wan3_base_url
        return self._base_url

    async def generate(self, request: VideoGenerationRequest) -> VideoGenerationResult:
        async with external_image_url_session(task_id=request.task_id) as url_session:
            if any(self.image_input_uses_url(slot) for slot in ("start_image", "end_image", "reference_images")):
                payload = await self._build_payload_async(request, url_session)
            else:
                payload = await asyncio.to_thread(self._build_payload, request)
            logger.info(
                "调用 %s 视频 API model=%s body=%s",
                self.name,
                self._model,
                format_kwargs_for_log(safe_body_for_log(payload)),
            )
            async with artifact_http_client(
                timeout=self._http_timeout, transport_layer=self._transport_layer
            ) as client:
                url_session.mark_submitting()
                task_id = await self._create_task(client, payload, request)
                url_session.mark_submitted()
                logger.info("DashScope 视频任务已创建: task_id=%s model=%s", task_id, self._model)
                await self._persist_provider_job_id(
                    request, task_id, provider=PROVIDER_DASHSCOPE, endpoint=self._request_base_url
                )
                return await self._poll_and_build(client, task_id, request, is_resume=False, url_session=url_session)

    async def resume_video(self, job_id: str, request: VideoGenerationRequest) -> VideoGenerationResult:
        """接续已 submit 的 DashScope task：仅 poll + 下载（ADR 0011）。"""
        async with artifact_http_client(timeout=self._http_timeout, transport_layer=self._transport_layer) as client:
            return await self._poll_and_build(client, job_id, request, is_resume=True)

    @classmethod
    def metered_usage(
        cls,
        model: str,
        request: VideoGenerationRequest,
        result: VideoGenerationResult | None = None,
        *,
        entry: CatalogEntry | None = None,
    ) -> Usage:
        """这次请求的计量（见 :mod:`lib.backends.video_backends.metering`）。

        分辨率取实际下发的档位（未指定时下发 720P）；结算的输出秒数取 ``usage.duration``。音轨取请求的计费档。参考图张数按执行闸门的生效上限计量。
        """
        caps = request.video_capabilities or cls.video_capabilities_for_model(model, entry)
        image_limit = reference_image_limit(caps)
        provided = [r for r in (request.reference_images or []) if r] if image_limit.accepts_input else []
        bound = image_limit.clamp_bound()
        return video_usage(
            request,
            result,
            seconds=request.duration_seconds,
            resolution=_sent_resolution(request),
            audio=request.generate_audio if cls.endpoint.audio_switch else True,
            reference_images=len(provided) if bound is None else min(len(provided), bound),
        )

    def _validate_first_frame_constraints(self, path: Path) -> None:
        allowed_formats = self.endpoint.first_frame_allowed_formats
        max_bytes = self.endpoint.first_frame_max_bytes
        max_edge = self.endpoint.first_frame_max_edge
        if allowed_formats is None and max_bytes is None and max_edge is None:
            return
        name = reference_image_name(path)
        if not path.is_file():
            extension, size_bytes = external_image_extension_and_size(path)
            if allowed_formats is not None and extension and extension not in DASHSCOPE_URL_IMAGE_EXTENSIONS:
                raise VideoCapabilityError(
                    "video_start_image_format_unsupported",
                    model=self._model,
                    name=name,
                    supported=DASHSCOPE_URL_IMAGE_SUPPORTED_TEXT,
                )
            if max_bytes is not None and size_bytes is not None and size_bytes > max_bytes:
                raise VideoCapabilityError(
                    "video_start_image_too_large", model=self._model, name=name, max_mb=max_bytes // (1024 * 1024)
                )
            return
        try:
            metadata = inspect_local_image_metadata(path)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
            raise VideoCapabilityError("video_start_image_unreadable", model=self._model, name=name) from exc
        if metadata is None:
            return
        fmt, width, height, size_bytes = metadata
        if allowed_formats is not None and fmt not in allowed_formats:
            raise VideoCapabilityError(
                "video_start_image_format_unsupported",
                model=self._model,
                name=name,
                supported=DASHSCOPE_URL_IMAGE_SUPPORTED_TEXT,
            )
        if max_bytes is not None and size_bytes > max_bytes:
            raise VideoCapabilityError(
                "video_start_image_too_large",
                model=self._model,
                name=name,
                max_mb=max_bytes // (1024 * 1024),
            )
        if max_edge is not None and (width > max_edge or height > max_edge):
            raise VideoCapabilityError(
                "video_start_image_dimensions_exceeded",
                model=self._model,
                name=name,
                width=width,
                height=height,
                max_edge=max_edge,
            )

    def _validate_request_before_issue(self, request: VideoGenerationRequest) -> None:
        caps = request.video_capabilities or self.video_capabilities
        if request.start_image and not caps.first_frame:
            raise VideoCapabilityError("video_first_frame_unsupported", provider=self.name, model=self._model)
        if request.end_image and not caps.last_frame:
            raise VideoCapabilityError("video_last_frame_unsupported", provider=self.name, model=self._model)
        provided = request.reference_images or []
        if not provided and self.endpoint.reference_required:
            raise VideoCapabilityError("video_reference_images_required", model=self._model)
        image_limit = reference_image_limit(caps)
        if not image_limit.accepts_input and provided:
            raise VideoCapabilityError("video_reference_images_unsupported", model=self._model)
        bound = image_limit.clamp_bound()
        if bound is not None and len(provided) > bound:
            raise VideoCapabilityError(
                "video_reference_images_exceeded",
                names=excess_image_names(bound, len(provided), provided),
                model=self.model,
                limit=bound,
                count=len(provided),
            )
        has_any_media = bool(
            request.start_image or request.end_image or provided or (request.reference_audio_files or [])
        )
        if not has_any_media and not caps.text_to_video:
            raise VideoCapabilityError("video_capability_missing_t2v", provider=self.name, model=self._model)
        if not self.endpoint.audio_switch and (
            not request.generate_audio
            and caps.audio_track_for_route("r2v" if request.reference_images else "i2v").has_audio_track
        ):
            raise VideoCapabilityError("video_audio_switch_not_supported", provider=self.name, model=self._model)
        if (
            request.aspect_ratio
            and request.start_image is None
            and self.endpoint.allowed_aspect_ratios is not None
            and request.aspect_ratio not in self.endpoint.allowed_aspect_ratios
        ):
            raise VideoCapabilityError(
                "video_aspect_ratio_not_supported",
                model=self._model,
                aspect_ratio=request.aspect_ratio,
                supported=", ".join(self.endpoint.allowed_aspect_ratios),
            )

    def _assemble_payload(self, request: VideoGenerationRequest, media: list[dict]) -> dict:
        input_block: dict = {"prompt": request.prompt}
        if media:
            input_block["media"] = media
        parameters: dict = {
            "resolution": _sent_resolution(request),
            "duration": request.duration_seconds,
            "watermark": False,
        }
        has_first_frame = any(m.get("type") == self.endpoint.first_frame_media_type for m in media)
        if request.aspect_ratio and not has_first_frame:
            parameters[self.endpoint.aspect_ratio_param] = request.aspect_ratio
        if request.seed is not None and self.endpoint.send_seed:
            parameters["seed"] = request.seed
        if self.endpoint.audio_switch:
            parameters["audio"] = request.generate_audio
        return {"model": self._model, "input": input_block, "parameters": parameters}

    async def _build_payload_async(self, request: VideoGenerationRequest, url_session: ExternalImageUrlSession) -> dict:
        """URL 传图路径：先完成能力、输入规格与音频校验，再按需签发外部图片 URL 并组装请求体。"""
        self._validate_request_before_issue(request)
        if request.start_image is not None:
            await asyncio.to_thread(self._validate_first_frame_constraints, Path(request.start_image))

        provided = request.reference_images or []
        start_uses_url = request.start_image is not None and self.image_input_uses_url("start_image")
        end_uses_url = request.end_image is not None and self.image_input_uses_url("end_image")
        refs_use_url = bool(provided) and self.image_input_uses_url("reference_images")

        inline_start = None if start_uses_url else request.start_image
        inline_end = None if end_uses_url else request.end_image
        inline_refs = [] if refs_use_url else provided
        inline_images = (
            await asyncio.to_thread(read_video_image_slots, inline_start, inline_end, inline_refs, self.model)
            if (inline_start is not None or inline_end is not None or inline_refs)
            else {}
        )

        media: list[dict] = []
        if request.start_image is not None:
            start_uri = (
                await url_session.issue_url(Path(request.start_image))
                if start_uses_url
                else inline_images[Path(request.start_image)].data_uri()
            )
            media.append({"type": self.endpoint.first_frame_media_type, "url": start_uri})
        if request.end_image is not None:
            end_uri = (
                await url_session.issue_url(Path(request.end_image))
                if end_uses_url
                else inline_images[Path(request.end_image)].data_uri()
            )
            media.append({"type": "last_frame", "url": end_uri})
        if refs_use_url:
            reference_items: list[dict] = [
                {"type": "reference_image", "url": await url_session.issue_url(Path(p))} for p in provided
            ]
        else:
            reference_items = [{"type": "reference_image", "url": inline_images[Path(p)].data_uri()} for p in provided]

        standalone_audio_items: list[dict] = []
        if self.endpoint.reference_audio_per_image:
            await asyncio.to_thread(self._attach_reference_voices, reference_items, request)
        else:
            standalone_audio_items = await asyncio.to_thread(self._build_reference_audio_items, request)
        media.extend(reference_items)
        media.extend(standalone_audio_items)
        return self._assemble_payload(request, media)

    def _build_payload(self, request: VideoGenerationRequest) -> dict:
        self._validate_request_before_issue(request)
        if request.start_image is not None:
            self._validate_first_frame_constraints(Path(request.start_image))
        media = self._build_media(request)
        return self._assemble_payload(request, media)

    def _build_media(self, request: VideoGenerationRequest) -> list[dict]:
        media: list[dict] = []
        provided = request.reference_images or []
        images = read_video_images(request, self.model)
        for role, path in (
            (self.endpoint.first_frame_media_type, request.start_image),
            ("last_frame", request.end_image),
        ):
            if path is not None:
                media.append({"type": role, "url": images[Path(path)].data_uri()})
        reference_items = [{"type": "reference_image", "url": images[Path(p)].data_uri()} for p in provided]
        standalone_audio_items: list[dict] = []
        if self.endpoint.reference_audio_per_image:
            self._attach_reference_voices(reference_items, request)
        else:
            standalone_audio_items = self._build_reference_audio_items(request)
        media.extend(reference_items)
        media.extend(standalone_audio_items)
        return media

    def _build_reference_audio_items(self, request: VideoGenerationRequest) -> list[dict]:
        """把参考音频转成 media 数组里的独立 ``reference_audio`` 条目（wan3.0 形态）。

        与逐段挂载形态的差别只在落点：这里每段音频自成一个 media 条目，不占参考素材槽位，
        因而没有 slots 对齐一说。解码与 fail-loud 口径见 :meth:`_decode_reference_audio_uris`。
        """
        return [{"type": "reference_audio", "url": uri} for uri in self._decode_reference_audio_uris(request)]

    def _decode_reference_audio_uris(self, request: VideoGenerationRequest) -> list[str]:
        """把请求里的参考音频逐段读成 data URI，顺序与入参一一对应。

        两种挂载形态（独立 media 条目与逐段 ``reference_voice``）共用本方法，解码口径因而只有
        一处：能力档不支持音频、扩展名不在受支持格式内、任一段读不出来，都在此 fail-loud。
        不跳过任何一段——顺序即 prompt 中「音频N」的指认契约，静默少发一段会让该角色的音色
        声明无声失效且照常计费。段数与总时长上限由 ``gate_video_request`` 在付费前校验。
        """
        audio_files = list(request.reference_audio_files or [])
        if not audio_files:
            return []
        if (request.video_capabilities or self.video_capabilities).reference_audio_mode == ReferenceAudioMode.NONE:
            raise VideoCapabilityError("video_reference_audio_unsupported", provider=self.name, model=self._model)
        uris: list[str] = []
        unreadable: list[str] = []
        for audio in audio_files:
            path = Path(audio)
            if path.suffix.lower() not in _REFERENCE_AUDIO_MIME_TYPES:
                raise VideoCapabilityError(
                    "video_reference_audio_format_unsupported",
                    name=path.name,
                    supported=", ".join(sorted(_REFERENCE_AUDIO_MIME_TYPES)),
                )
            uri = _read_reference_audio_or_none(path)
            if uri is None:
                unreadable.append(path.name)
            else:
                uris.append(uri)
        if unreadable:
            raise VideoCapabilityError(
                "video_reference_audio_unreadable", model=self._model, names=", ".join(unreadable)
            )
        return uris

    def _attach_reference_voices(self, reference_items: list[dict], request: VideoGenerationRequest) -> None:
        """把参考音频逐段挂到参考素材项的 ``reference_voice`` 字段上（就地修改）。

        对齐优先用 ``request.reference_audio_targets``（第 i 段音频对应 ``reference_items``
        的哪个下标）——参考音频的顺序是台词 speaker 首现顺序，参考图的顺序是 mention 首现
        顺序，两者独立派生，编排层（``reference_video`` 渲染管线）已算出「谁的声音配哪张图」
        的映射，此处不得自行按位置重新猜测。``reference_audio_targets`` 为 ``None`` 时回退
        按位置对齐（第 N 段音频挂第 N 个参考素材）——两侧同序本身不是契约，回退仅服务未经
        编排层填充的调用方（如手写测试）。

        音频段数多于可挂载的参考素材时硬失败而非丢弃多余段：丢弃会让某个角色的音色声明无声
        失效，用户直到成片才发现该角色声音仍是随机的，且已照常扣费。``reference_audio_targets``
        携带越界下标同样按此硬失败——那意味着编排层算出的映射与实际随请求发出的参考图对不上，
        必须暴露而非静默吞掉。
        """
        audio_files = list(request.reference_audio_files or [])
        if not audio_files:
            return
        if (request.video_capabilities or self.video_capabilities).reference_audio_mode == ReferenceAudioMode.NONE:
            raise VideoCapabilityError("video_reference_audio_unsupported", provider=self.name, model=self._model)

        targets = request.reference_audio_targets
        if targets is not None:
            valid = (
                len(targets) == len(audio_files)
                and len(set(targets)) == len(targets)
                and all(0 <= t < len(reference_items) for t in targets)
            )
        else:
            valid = len(audio_files) <= len(reference_items)
        if not valid:
            raise VideoCapabilityError(
                "video_reference_audio_slots_insufficient",
                provider=self.name,
                model=self._model,
                slots=len(reference_items),
                count=len(audio_files),
            )
        uris = self._decode_reference_audio_uris(request)
        if targets is not None:
            for idx, uri in zip(targets, uris, strict=True):
                reference_items[idx]["reference_voice"] = uri
        else:
            for item, uri in zip(reference_items, uris, strict=False):
                item["reference_voice"] = uri

    async def _create_task(
        self, client: httpx2.AsyncClient, payload: dict, request: VideoGenerationRequest | None = None
    ) -> str:
        resp = await submit_post(
            lambda: client.post(
                f"{self._request_base_url}{_VIDEO_ENDPOINT}",
                json=payload,
                headers=dashscope_headers(self._api_key, async_mode=True),
            ),
            provider=PROVIDER_DASHSCOPE,
            request=request,
        )
        return extract_task_id(resp.json())

    async def _poll_once(self, client: httpx2.AsyncClient, task_id: str, base_url: str) -> dict:
        resp = await client.get(
            f"{base_url}/tasks/{task_id}",
            headers=dashscope_headers(self._api_key),
        )
        raise_for_status_redacted(resp)
        return resp.json()

    def _extract_draft_output(self, final: dict, request: VideoGenerationRequest) -> ProviderDraftOutput | None:
        del final, request
        return None

    async def _poll_and_build(
        self,
        client: httpx2.AsyncClient,
        task_id: str,
        request: VideoGenerationRequest,
        *,
        is_resume: bool,
        url_session: ExternalImageUrlSession | None = None,
        capture_draft: bool = True,
    ) -> VideoGenerationResult:
        base_url = request.submitted_base_url or self._request_base_url

        async def poll_once() -> dict:
            payload = await self._poll_once(client, task_id, base_url)
            if url_session is not None and is_dashscope_terminal(payload):
                url_session.mark_settled()
            return payload

        gated_poll = resume_expiry_gate(
            recording_poll(poll_once, request),
            resume_job_id=task_id if is_resume else None,
            provider=PROVIDER_DASHSCOPE,
        )

        final = await poll_with_retry(
            poll_fn=gated_poll,
            is_done=is_dashscope_terminal,
            is_failed=dashscope_failure_reason,
            max_wait=request.poll_timeout_seconds,
            retry_if=should_retry_poll,
            label="DashScope",
            on_progress=lambda v, elapsed: logger.info(
                "DashScope 视频生成中... status=%s elapsed=%ds",
                (v.get("output") or {}).get("task_status"),
                int(elapsed),
            ),
        )
        if is_dashscope_expired(final):
            if is_resume:
                raise ResumeExpiredError(
                    job_id=task_id,
                    provider=PROVIDER_DASHSCOPE,
                    message=f"DashScope task expired: {task_id}",
                )
            raise RuntimeError(f"DashScope task expired during generate: {task_id}")

        video_url = extract_video_url(final)
        await download_resumable_video(video_url, request.output_path, label="DashScope")
        logger.info("DashScope 视频下载完成: %s", request.output_path)

        output_seconds = None
        duration_field = "duration"
        for duration_field in self.endpoint.output_seconds_fields:
            output_seconds = extract_output_video_seconds(final, field=duration_field)
            if output_seconds is not None:
                break
        billing_duration = extract_billing_duration(final, field=duration_field)
        return VideoGenerationResult(
            video_path=request.output_path,
            provider=PROVIDER_DASHSCOPE,
            model=self._model,
            duration_seconds=billing_duration if billing_duration is not None else request.duration_seconds,
            usage_output_seconds=output_seconds,
            video_uri=video_url,
            task_id=task_id,
            generate_audio=(request.video_capabilities or self.video_capabilities)
            .audio_track_for_route("r2v" if request.reference_images else "i2v")
            .output_audio(request.generate_audio),
            draft_output=self._extract_draft_output(final, request) if capture_draft else None,
        )


class DashScopeAlwaysOnVideoBackend(DashScopeVideoBackend):
    """没有音轨开关且固定有声的异步视频请求（HappyHorse 与 wan2.7 的文生、图生）。

    请求契约与通用端点相同；端点名分开保留，供已知型号的预填与已记下端点的模型沿用。
    """

    endpoint = DashScopeVideoEndpoint()


class DashScopeReferenceVideoBackend(DashScopeVideoBackend):
    """参考生视频请求必须携带参考图。"""

    endpoint = DashScopeVideoEndpoint(reference_required=True)


class DashScopeReferenceVoiceVideoBackend(DashScopeVideoBackend):
    """参考生视频的音色逐项挂在参考图上。"""

    endpoint = DashScopeVideoEndpoint(reference_required=True, reference_audio_per_image=True)


class DashScopeWan3VideoBackend(DashScopeVideoBackend):
    """Wan3：可切换音轨、独立音频条目与 MaaS 域名。"""

    endpoint = DashScopeVideoEndpoint(audio_switch=True, wan3_host=True)


class DashScopeHappyWanVideoBackend(DashScopeVideoBackend):
    """HappyWan 公共生成协议；端点独立于具体型号和代理别名。"""

    endpoint = DashScopeVideoEndpoint(
        audio_switch=True,
        wan3_host=True,
        send_seed=False,
        output_seconds_fields=("output_video_duration",),
        allowed_aspect_ratios=("adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"),
        default_max_prompt_chars=25000,
    )

    @classmethod
    def describe_video_endpoint(cls, model: str, entry: CatalogEntry | EllipsisType | None = ...) -> Endpoint:
        endpoint = super().describe_video_endpoint(model, entry)
        return replace(
            endpoint,
            limits={
                "max_reference_images": 50,
                "max_reference_audio_count": 10,
                "max_reference_audio_total_seconds": 45,
                "max_prompt_chars": 25000,
            },
            defaults={**endpoint.defaults, "first_frame_ratio_adaptive_only": True},
            exclusive_inputs=(
                *endpoint.exclusive_inputs,
                frozenset({"first_frame", "reference_images"}),
                frozenset({"last_frame", "reference_images"}),
            ),
        )

    def _assemble_payload(self, request: VideoGenerationRequest, media: list[dict]) -> dict:
        payload = super()._assemble_payload(request, media)
        has_frames = bool(request.start_image or request.end_image)
        payload["parameters"]["reference_task_type"] = "reference" if media and not has_frames else "auto"
        if has_frames:
            payload["parameters"]["ratio"] = "adaptive"
        return payload

    async def generate(self, request: VideoGenerationRequest) -> VideoGenerationResult:
        self._validate_request_before_issue(request)
        await asyncio.to_thread(self._validate_local_media, request)
        total = 0.0
        known = True
        for path in request.reference_audio_files or ():
            duration = await probe_existing_media_duration_seconds(Path(path))
            if duration is None:
                known = False
            else:
                if not 2 <= duration <= 45:
                    raise VideoCapabilityError("audio_duration_out_of_range", min_seconds=2, max_seconds=45)
                total += duration
        caps = request.video_capabilities or self.video_capabilities
        total_limit = caps.max_reference_audio_total_seconds
        gate_video_request(
            caps=caps,
            provider=self.name,
            model=self.model,
            has_image=bool(
                request.start_image or request.end_image or request.reference_images or request.reference_audio_files
            ),
            reference_audio_files=request.reference_audio_files,
            reference_audio_total_seconds=(
                total if (known or (total_limit is not None and total > total_limit)) else None
            ),
        )
        return await super().generate(request)

    def _validate_local_media(self, request: VideoGenerationRequest) -> None:
        image_slots: list[tuple[str, Path]] = []
        if request.start_image is not None:
            image_slots.append(("start", Path(request.start_image)))
        if request.end_image is not None:
            image_slots.append(("end", Path(request.end_image)))
        image_slots.extend(("reference", Path(path)) for path in (request.reference_images or ()))
        for role, path in image_slots:
            name = reference_image_name(path)
            try:
                metadata = inspect_local_image_metadata(path)
            except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
                if role == "start":
                    raise VideoCapabilityError("video_start_image_unreadable", model=self.model, name=name) from exc
                if role == "end":
                    raise VideoCapabilityError("video_end_image_unreadable", model=self.model, name=name) from exc
                raise VideoCapabilityError("video_reference_images_unreadable", model=self.model, names=name) from exc
            if metadata is None:
                _, remote_size = external_image_extension_and_size(path)
                if remote_size is not None and remote_size > 30 * 1024 * 1024:
                    raise VideoCapabilityError("video_image_constraints_invalid", model=self.model, name=name)
                continue
            _, width, height, size = metadata
            if (
                min(width, height) < 240
                or max(width, height) > 8000
                or max(width, height) > min(width, height) * 8
                or size > 30 * 1024 * 1024
            ):
                raise VideoCapabilityError("video_image_constraints_invalid", model=self.model, name=name)
        for path in request.reference_audio_files or ():
            if Path(path).is_file() and Path(path).stat().st_size > 15 * 1024 * 1024:
                raise VideoCapabilityError("upload_too_large", max_mb=15)

    def _validate_request_before_issue(self, request: VideoGenerationRequest) -> None:
        if (request.start_image or request.end_image) and (request.reference_images or request.reference_audio_files):
            raise VideoCapabilityError("video_reference_images_with_frames_unsupported", model=self.model)
        super()._validate_request_before_issue(
            replace(request, aspect_ratio="adaptive") if request.start_image or request.end_image else request
        )
        if type(request.duration_seconds) is not int:
            raise VideoCapabilityError("video_duration_invalid", duration=request.duration_seconds)
        if not 2 <= request.duration_seconds <= 45:
            raise VideoCapabilityError(
                "video_duration_not_supported", duration=request.duration_seconds, supported="2–45"
            )
        if _sent_resolution(request) not in ("480P", "720P", "1080P"):
            raise VideoCapabilityError(
                "video_resolution_not_supported",
                model=self.model,
                resolution=request.resolution,
                supported="480p, 720p, 1080p",
            )
        if (
            not (request.start_image or request.end_image)
            and request.aspect_ratio
            and request.aspect_ratio not in (self.endpoint.allowed_aspect_ratios or ())
        ):
            raise VideoCapabilityError(
                "video_aspect_ratio_not_supported",
                model=self.model,
                aspect_ratio=request.aspect_ratio,
                supported=", ".join(self.endpoint.allowed_aspect_ratios or ()),
            )
        gate_video_request(
            caps=request.video_capabilities or self.video_capabilities,
            provider=self.name,
            model=self.model,
            prompt=request.prompt,
            has_image=bool(
                request.start_image or request.end_image or request.reference_images or request.reference_audio_files
            ),
            has_first_frame=bool(request.start_image),
            end_image=request.end_image,
            reference_images=request.reference_images,
            reference_audio_files=request.reference_audio_files,
        )


class DashScopePixVerseVideoBackend(DashScopeVideoBackend):
    """百炼 PixVerse 视频（文生/首帧图生）：aspect_ratio 比例、image_url 外部 URL 首帧、可选音轨与 MaaS 域名。"""

    URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = frozenset({"start_image"})
    REQUIRED_URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = frozenset({"start_image"})
    endpoint = DashScopeVideoEndpoint(
        audio_switch=True,
        wan3_host=True,
        first_frame_media_type="image_url",
        aspect_ratio_param="aspect_ratio",
        protocol_slots=_PIXVERSE_PROTOCOL_SLOTS,
        allowed_aspect_ratios=_PIXVERSE_ASPECT_RATIOS,
        default_max_prompt_chars=_PIXVERSE_MAX_PROMPT_CHARS,
        first_frame_allowed_formats=DASHSCOPE_URL_IMAGE_FORMATS,
        first_frame_max_bytes=_PIXVERSE_MAX_IMAGE_BYTES,
        first_frame_max_edge=_PIXVERSE_MAX_IMAGE_EDGE,
    )


class DashScopeKlingVideoBackend(DashScopeVideoBackend):
    """百炼可灵直出。提交、任务断点与取件沿用百炼异步视频流程。"""

    endpoint = DashScopeVideoEndpoint(
        wan3_host=True, send_seed=False, output_seconds_fields=("output_video_duration", "duration")
    )
    contract: ClassVar[DashScopeKlingVideoContract]

    @classmethod
    def describe_video_endpoint(cls, model: str, entry: CatalogEntry | EllipsisType | None = ...) -> Endpoint:
        return cls.contract.describe()

    @classmethod
    def metered_usage(
        cls,
        model: str,
        request: VideoGenerationRequest,
        result: VideoGenerationResult | None = None,
        *,
        entry: CatalogEntry | None = None,
    ) -> Usage:
        caps = request.video_capabilities or cls.video_capabilities_for_model(model, entry)
        has_audio = caps.audio_track_for_route("r2v" if request.reference_images else "i2v").has_audio_track
        return video_usage(
            request,
            result,
            seconds=request.duration_seconds,
            resolution=cls.contract.resolution(request).upper(),
            audio=has_audio,
        )

    async def _build_payload_async(self, request: VideoGenerationRequest, url_session: ExternalImageUrlSession) -> dict:
        for caps in (self.video_capabilities, request.video_capabilities):
            if caps is None:
                continue
            gate_video_request(
                caps=caps,
                provider=self.name,
                model=self.model,
                prompt=request.prompt,
                has_image=bool(request.start_image or request.end_image or request.reference_images),
                has_first_frame=bool(request.start_image),
                end_image=request.end_image,
                reference_images=request.reference_images,
                reference_audio_files=request.reference_audio_files,
            )
        effective_caps = request.video_capabilities or self.video_capabilities
        if (
            not request.generate_audio
            and effective_caps.audio_track_for_route("r2v" if request.reference_images else "i2v").has_audio_track
        ):
            raise VideoCapabilityError("video_audio_switch_not_supported", provider=self.name, model=self.model)
        self.contract.validate_inputs(request, self.model)
        parameters = self.contract.parameters(request, self.model)
        images: list[tuple[str, Path]] = []
        if request.start_image:
            images.append(("first_frame", request.start_image))
        if request.end_image:
            images.append(("last_frame", request.end_image))
        images.extend(("refer", path) for path in request.reference_images or ())
        inputs: dict = {}
        if request.prompt.strip():
            inputs["prompt"] = request.prompt
        if images:
            await asyncio.to_thread(validate_kling_images, images, self.model)
            inputs["media"] = [{"type": role, "url": await url_session.issue_url(path)} for role, path in images]
        return {"model": self.model, "input": inputs, "parameters": parameters}


_DASHSCOPE_KLING_V45_DRAFT_PROTOCOL = DraftProtocol(
    trigger="resolution",
    draft_resolutions=("480p",),
    upgrade_resolutions=("1080p",),
    default_ttl_hours=336,
)


def _is_dashscope_draft_expired(exc: BaseException) -> bool:
    parts = [str(exc).lower()]
    resp = getattr(exc, "response", None)
    if resp is not None:
        text = getattr(resp, "text", None)
        if isinstance(text, str):
            parts.append(text.lower())
    haystack = " ".join(parts)
    if "draft" not in haystack and "样片" not in haystack:
        return False
    return any(
        token in haystack
        for token in (
            "expired",
            "not found",
            "not_found",
            "not exist",
            "does not exist",
            "deleted",
            "过期",
            "不存在",
            "失效",
        )
    )


class DashScopeKlingV45VideoBackend(DashScopeKlingVideoBackend):
    URL_IMAGE_SLOTS = REQUIRED_URL_IMAGE_SLOTS = frozenset({"start_image", "end_image"})
    contract = DashScopeKlingVideoContract(
        slots=frozenset({"text_to_video", "first_frame", "last_frame"}),
        resolutions=("1080p", "480p"),
        mode=None,
        ratios=("21:9", "16:9", "9:16", "1:1", "4:3", "3:4"),
        max_duration=45,
        max_english=52000,
        max_non_english=22000,
        draft_protocol=_DASHSCOPE_KLING_V45_DRAFT_PROTOCOL,
    )

    @classmethod
    def metered_upgrade_usage(
        cls,
        model: str,
        request: VideoDraftUpgradeRequest,
        result: VideoGenerationResult | None = None,
        *,
        entry: CatalogEntry | None = None,
    ) -> Usage:
        caps = cls.video_capabilities_for_model(model, entry)
        has_audio = caps.audio_track_for_route("i2v").has_audio_track
        return video_upgrade_usage(
            request,
            result,
            resolution=request.target_resolution.strip().upper(),
            audio=has_audio,
        )

    def _extract_draft_output(self, final: dict, request: VideoGenerationRequest) -> ProviderDraftOutput | None:
        resolved_res = self.contract.resolution(request)
        if not (request.draft or resolved_res in _DASHSCOPE_KLING_V45_DRAFT_PROTOCOL.draft_resolutions):
            return None
        output = final.get("output")
        if not isinstance(output, dict):
            return None
        raw_id = output.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            return None
        raw_expires = output.get("expires_at")
        expires_at = raw_expires.strip() if isinstance(raw_expires, str) and raw_expires.strip() else None
        return ProviderDraftOutput(
            provider_draft_id=raw_id.strip(),
            draft_resolution=resolved_res,
            expires_at=expires_at,
            expires_at_source="provider" if expires_at is not None else "unknown",
        )

    async def upgrade_draft(self, request: VideoDraftUpgradeRequest) -> VideoGenerationResult:
        """百炼可灵 V4.5 样片转 1080p 正片：仅传 model 与 input.draft_id，省略提示词、素材与参数。"""
        target_res = request.target_resolution.strip().lower()
        if target_res not in _DASHSCOPE_KLING_V45_DRAFT_PROTOCOL.upgrade_resolutions:
            raise VideoCapabilityError(
                "video_resolution_not_supported",
                model=self._model,
                resolution=request.target_resolution,
                supported=", ".join(_DASHSCOPE_KLING_V45_DRAFT_PROTOCOL.upgrade_resolutions),
            )
        payload = {"model": self._model, "input": {"draft_id": request.provider_draft_id}}
        logger.info("调用 DashScope 可灵样片转正片 model=%s resolution=%s", self._model, target_res)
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
        )
        async with artifact_http_client(timeout=60.0, transport_layer=self._transport_layer) as client:
            try:
                task_id = await self._create_task(client, payload, poll_request)
            except Exception as exc:
                if _is_dashscope_draft_expired(exc):
                    raise DraftExpiredError(str(exc)) from exc
                raise
            logger.info("DashScope 可灵样片转正片任务已创建: task_id=%s", task_id)
            await self._persist_provider_job_id(
                poll_request, task_id, provider=PROVIDER_DASHSCOPE, endpoint=self._request_base_url
            )
            try:
                return await self._poll_and_build(client, task_id, poll_request, is_resume=False, capture_draft=False)
            except Exception as exc:
                if _is_dashscope_draft_expired(exc):
                    raise DraftExpiredError(str(exc)) from exc
                raise


class DashScopeKlingFlashVideoBackend(DashScopeKlingVideoBackend):
    URL_IMAGE_SLOTS = REQUIRED_URL_IMAGE_SLOTS = frozenset({"start_image"})
    contract = DashScopeKlingVideoContract(slots=frozenset({"text_to_video", "first_frame"}))


class DashScopeKlingOmniVideoBackend(DashScopeKlingVideoBackend):
    URL_IMAGE_SLOTS = REQUIRED_URL_IMAGE_SLOTS = frozenset({"start_image", "end_image", "reference_images"})
    contract = DashScopeKlingVideoContract(
        slots=frozenset({"text_to_video", "first_frame", "last_frame", "reference_images"}),
        standalone_last_frame=True,
        prompt_required_with_frames=True,
        ratio_with_first_frame=True,
    )


def _pixverse_reference_prompt(request: VideoGenerationRequest) -> tuple[str, set[str]]:
    """只给提示词点名的素材设置 ref_name。百炼要求 @引用 后有空格，ArcReel 常紧接中文标点。"""
    if type(request.prompt) is not str or not request.prompt.strip():
        raise VideoCapabilityError("prompt_text_empty")
    names: set[str] = set()
    counts = {"图片": len(request.reference_images or ()), "音频": len(request.reference_audio_files or ())}

    def bind(match: re.Match[str]) -> str:
        kind = "图片" if match[1] == "图" else match[1]
        if int(match[2]) > counts[kind]:
            return match[0]
        name = kind + match[2]
        names.add(name)
        return f"@{name}" + ("" if request.prompt.startswith(" ", match.end()) else " ")

    prompt = re.sub(r"@(图片?|音频)([1-9][0-9]?)(?![0-9])", bind, request.prompt)
    return prompt, names


class DashScopePixVerseReferenceVideoBackend(DashScopeVideoBackend):
    """百炼 PixVerse V7 参考生视频，参考图片和音频均通过公网 URL 提交。"""

    URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = frozenset({"reference_images"})
    REQUIRED_URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = URL_IMAGE_SLOTS
    requires_reference_audio_url: ClassVar[bool] = True
    endpoint = DashScopeVideoEndpoint(
        audio_switch=True,
        wan3_host=True,
        aspect_ratio_param="aspect_ratio",
        protocol_slots=frozenset({"reference_images", "reference_audio"}),
        allowed_aspect_ratios=("auto", *_PIXVERSE_ASPECT_RATIOS),
    )

    @classmethod
    def describe_video_endpoint(cls, model: str, entry: CatalogEntry | EllipsisType | None = ...) -> Endpoint:
        return Endpoint(
            "video",
            cls.endpoint.protocol_slots,
            audio=audio_protocol(cls.endpoint.audio_track),
            limits={
                "max_reference_images": 30,
                "max_reference_audio_count": 5,
                "max_reference_audio_total_seconds": 30,
                "max_prompt_chars": 20000,
            },
        )

    @classmethod
    def metered_usage(
        cls,
        model: str,
        request: VideoGenerationRequest,
        result: VideoGenerationResult | None = None,
        *,
        entry: CatalogEntry | None = None,
    ) -> Usage:
        return video_usage(
            request,
            result,
            seconds=request.duration_seconds,
            resolution=_sent_resolution(request),
            audio=request.generate_audio,
            reference_to_video=True,
        )

    def _validate_reference_images(self, paths: list[Path]) -> None:
        for path in paths:
            name = reference_image_name(path)
            try:
                metadata = inspect_local_image_metadata(path)
            except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
                raise VideoCapabilityError("video_reference_images_unreadable", model=self.model, names=name) from exc
            if metadata is None:
                extension, size = external_image_extension_and_size(path)
                supported = not extension or extension in DASHSCOPE_URL_IMAGE_EXTENSIONS
            else:
                fmt, width, height, size = metadata
                supported = fmt in DASHSCOPE_URL_IMAGE_FORMATS
                if max(width, height) > _PIXVERSE_MAX_IMAGE_EDGE:
                    raise VideoCapabilityError(
                        "video_reference_image_dimensions_exceeded",
                        model=self.model,
                        name=name,
                        max_edge=_PIXVERSE_MAX_IMAGE_EDGE,
                    )
            if not supported:
                raise VideoCapabilityError(
                    "image_reference_image_format_unsupported",
                    model=self.model,
                    name=name,
                    supported=DASHSCOPE_URL_IMAGE_SUPPORTED_TEXT,
                )
            if size is not None and size > 10 * 1024 * 1024:
                raise VideoCapabilityError("image_reference_image_size_exceeded", model=self.model, max_mb=10)

    async def _reference_audio_seconds(self, path: Path) -> float:
        suffix = path.suffix.lower()
        if suffix not in (".mp3", ".m4a", ".wav"):
            raise VideoCapabilityError(
                "video_reference_audio_format_unsupported", name=path.name, supported="MP3, M4A, WAV"
            )
        try:
            if (await asyncio.to_thread(path.stat)).st_size > 15 * 1024 * 1024:
                raise VideoCapabilityError("upload_too_large", max_mb=15)
            probe = await probe_media(path)
        except (OSError, FfmpegUnavailableError, MediaProbeError) as exc:
            raise VideoCapabilityError("video_reference_audio_unreadable", model=self.model, names=path.name) from exc
        if probe.first_stream("audio") is None or probe.duration_seconds is None:
            raise VideoCapabilityError("video_reference_audio_unreadable", model=self.model, names=path.name)
        if suffix[1:] not in probe.container_formats:
            raise VideoCapabilityError(
                "video_reference_audio_format_unsupported", name=path.name, supported="MP3, M4A, WAV"
            )
        if not 3 <= probe.duration_seconds <= 30:
            raise VideoCapabilityError("audio_duration_out_of_range", min_seconds=3, max_seconds=30)
        return probe.duration_seconds

    async def _build_payload_async(self, request: VideoGenerationRequest, url_session: ExternalImageUrlSession) -> dict:
        self._validate_request_before_issue(request)
        if type(request.duration_seconds) is not int:
            raise VideoCapabilityError("video_duration_invalid", duration=request.duration_seconds)
        if not 3 <= request.duration_seconds <= 60:
            raise VideoCapabilityError(
                "video_duration_not_supported", duration=request.duration_seconds, supported="3–60"
            )
        if _sent_resolution(request) not in ("480P", "720P", "1080P", "2K"):
            raise VideoCapabilityError(
                "video_resolution_not_supported",
                model=self.model,
                resolution=request.resolution,
                supported="480P, 720P, 1080P, 2K",
            )
        prompt, names = _pixverse_reference_prompt(request)
        images = request.reference_images or []
        audio = request.reference_audio_files or []
        caps = request.video_capabilities or self.video_capabilities
        gate_video_request(
            caps=caps,
            provider=self.name,
            model=self.model,
            prompt=prompt,
            has_image=bool(images or audio),
            reference_audio_files=audio,
        )
        await asyncio.to_thread(self._validate_reference_images, images)
        total = 0.0
        for path in audio:
            total += await self._reference_audio_seconds(path)
        limit = caps.max_reference_audio_total_seconds
        if limit is not None and total > limit:
            raise VideoCapabilityError(
                "video_reference_audio_duration_exceeded",
                provider=self.name,
                model=self.model,
                limit=limit,
                total=total,
            )

        media = []
        for kind, label, paths in (("image_url", "图片", images), ("audio_url", "音频", audio)):
            for index, path in enumerate(paths, 1):
                item = {"type": kind, "url": await url_session.issue_url(path)}
                name = f"{label}{index}"
                if name in names:
                    item["ref_name"] = name
                media.append(item)
        return self._assemble_payload(replace(request, prompt=prompt), media)


DASHSCOPE_VIDEO_BACKENDS = {
    "dashscope-video": DashScopeVideoBackend,
    "dashscope-always-on-video": DashScopeAlwaysOnVideoBackend,
    "dashscope-reference-video": DashScopeReferenceVideoBackend,
    "dashscope-reference-voice-video": DashScopeReferenceVoiceVideoBackend,
    "dashscope-wan3-video": DashScopeWan3VideoBackend,
    "dashscope-happywan-video": DashScopeHappyWanVideoBackend,
    "dashscope-kling-v45-video": DashScopeKlingV45VideoBackend,
    "dashscope-kling-flash-video": DashScopeKlingFlashVideoBackend,
    "dashscope-kling-omni-video": DashScopeKlingOmniVideoBackend,
    "dashscope-pixverse-reference-video": DashScopePixVerseReferenceVideoBackend,
    "dashscope-pixverse-video": DashScopePixVerseVideoBackend,
}
