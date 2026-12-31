"""图片生成服务层核心接口定义。"""

import base64
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Protocol

from arcreel_market_core.video_backend_contract import IMAGE_MIME_TYPES, ProviderResponseStage
from lib.backends.artifact_download_guard import IMAGE_ARTIFACT_MAX_BYTES, artifact_http_client
from lib.backends.backend_runtime import stream_to_file
from lib.backends.data_uri import image_to_data_uri as _image_to_data_uri
from lib.backends.external_image_inputs import UrlImageInputMixin
from lib.backends.image_errors import ImageCapabilityError as ImageCapabilityError
from lib.billing.metering import Usage
from lib.infra.async_thread import run_noninterruptible_sync

if TYPE_CHECKING:
    from arcreel_catalog_core import CatalogEntry


def image_to_base64_data_uri(image_path: Path) -> str:
    """将本地图片转为 base64 data URI。"""
    return _image_to_data_uri(image_path, IMAGE_MIME_TYPES)


async def download_image_to_path(url: str, output_path: Path, *, timeout: int = 60) -> None:  # noqa: ASYNC109 -- 转交 httpx2 的 I/O 超时配置，非 async 取消 deadline
    """从 URL 异步流式下载图片到本地文件；目的地与体积受产物下载入口约束。"""
    async with artifact_http_client() as client:
        await stream_to_file(client, url, output_path, max_bytes=IMAGE_ARTIFACT_MAX_BYTES, timeout=timeout)


async def write_base64_image(b64: str | bytes, output_path: Path) -> None:
    """解码 base64 图片并写盘（解码 + 写盘 offload 到线程）。

    容忍少数中转返回 data URI（``data:image/...;base64,<payload>``）：剥前缀后再解码。
    """

    def _decode_and_save() -> None:
        payload = b64
        if isinstance(payload, str) and payload.startswith("data:") and "," in payload:
            payload = payload.split(",", 1)[1]
        image_bytes = base64.b64decode(payload)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(image_bytes)

    await run_noninterruptible_sync(_decode_and_save)


async def save_image_from_response_item(item, output_path: Path) -> None:
    """从 OpenAI 兼容响应的 ``response.data[i]`` 提取图片并写入本地路径。

    优先 ``b64_json``；为空降级到 ``url`` 下载；两者皆空抛 ``ValueError``。

    供应商响应已到手，解码与写盘属于落账段（见 ADR 0011 与 lib/infra/async_thread.py）：
    取消落在写盘期间时线程照常写完，取消随之消失，调用方后续的转码与产物提交照常执行。
    URL 路径的网络取件仍可中断，最终改名不可中断。
    """
    b64 = item.get("b64_json") if isinstance(item, dict) else getattr(item, "b64_json", None)
    if b64:
        await write_base64_image(b64, output_path)
        return
    url = item.get("url") if isinstance(item, dict) else getattr(item, "url", None)
    if url:
        await download_image_to_path(url, output_path)
        return
    raise ValueError("图片生成响应既无 b64_json 也无 url")


class ImageCapability(StrEnum):
    """图片后端支持的能力枚举。"""

    TEXT_TO_IMAGE = "text_to_image"
    IMAGE_TO_IMAGE = "image_to_image"


BOTH_IMAGE_CAPABILITIES: frozenset[ImageCapability] = frozenset(
    {ImageCapability.TEXT_TO_IMAGE, ImageCapability.IMAGE_TO_IMAGE}
)


class StaticImageBackend(UrlImageInputMixin):
    """能力与参考图上限仅由通道类声明的图片后端。"""

    CHANNEL_CAPABILITIES: ClassVar[frozenset[ImageCapability]]
    CHANNEL_REFERENCE_LIMIT: ClassVar[int | None]

    @property
    def capabilities(self) -> set[ImageCapability]:
        return set(self.CHANNEL_CAPABILITIES)

    async def reference_image_limit(self) -> int | None:
        return self.CHANNEL_REFERENCE_LIMIT


@dataclass
class ReferenceImage:
    """参考图片。参考图在 prompt 里按数组序位以「图N」指认，传输链只携带路径。"""

    path: str


@dataclass
class ImageGenerationRequest:
    """通用图片生成请求。各 Backend 忽略不支持的字段。"""

    prompt: str
    output_path: Path
    reference_images: list[ReferenceImage] = field(default_factory=list)
    aspect_ratio: str = "9:16"
    image_size: str | None = None
    quality: str | None = None
    project_name: str | None = None
    seed: int | None = None
    task_id: str | None = None
    on_provider_response: Callable[[ProviderResponseStage, object], Awaitable[None]] | None = None


@dataclass(frozen=True)
class ImageRequestFacts:
    """提交前可知的请求事实，供调用通道推出预估用量（见各内置调用通道的 ``estimate_usage``）。

    ``reference_count`` 是参考图张数；整批预估只知道走图生图、不知道几张时为 ``None``。``entry`` 是模型对应的条目
    （对应不上时为 ``None``），调用通道从它读估算要用的模型事实，例如输出 token 的估算基数；由预估入口
    :func:`lib.backends.image_usage.estimate_builtin_image_usage` 与
    :meth:`lib.custom_provider.metering.CustomPriceSource.image_usage` 按与执行时同一个来源填入。
    """

    model: str
    aspect_ratio: str
    image_size: str | None = None
    reference_count: int | None = 0
    entry: CatalogEntry | None = None
    quality: str | None = None


ImageUsageEstimator = Callable[[ImageRequestFacts], Usage]


@dataclass
class ImageGenerationResult:
    """通用图片生成结果。

    ``usage`` 是调用通道按用量契约上报的这次请求的计量项与选择维度（ADR 0016）：选择维度取自真正发给供应商
    的请求字段，计量项只报实际发生的。内置调用通道都上报；自定义供应商的包装层在被包装的通道不报时按通用口径补上（见 :mod:`lib.custom_provider.metering`）。
    """

    image_path: Path
    provider: str
    model: str
    image_uri: str | None = None
    seed: int | None = None
    usage_tokens: int | None = None
    image_input_tokens: int | None = None
    image_output_tokens: int | None = None
    text_input_tokens: int | None = None
    text_output_tokens: int | None = None
    usage: Usage | None = None


def per_image_usage(
    *,
    output_images: int | None,
    input_images: int | None,
    dimensions: dict[str, object] | None = None,
) -> Usage:
    """按张计价的调用通道上报的用量：输出张数、参考图张数与选择维度。

    参考图张数为 0 也照报：预估时缺一项用量就无从估算。``None`` 表示不知道几张（只出现在预估中），不报。
    """
    quantities: dict[str, float] = {}
    if output_images is not None:
        quantities["output_images"] = output_images
    if input_images is not None:
        quantities["input_images"] = input_images
    return Usage(quantities=quantities, dimensions=dict(dimensions or {}))


class ImageBackend(Protocol):
    """图片生成后端协议。"""

    @property
    def name(self) -> str: ...
    @property
    def model(self) -> str: ...
    @property
    def capabilities(self) -> set[ImageCapability]:
        """这条调用通道实现了文生图还是图生图（通道事实，不含模型事实）。"""
        ...

    async def reference_image_limit(self) -> int | None:
        """这条调用通道单请求可携带的参考图上限（通道事实）；``None`` = 通道本身不限张数。

        内置调用通道在类属性 ``CHANNEL_REFERENCE_LIMIT`` 上静态声明，这里返回同一个值；模型本身的上限记在条目上，
        不在调用通道里按型号名区分。生效值由两侧取较小值得出（``lib.backends.image_capabilities``），编排层据此在
        渲染「图N」编号前校验完整参考图序列（见 ``lib.prompts.reference_image_numbering.require_reference_image_limit``）。
        异步：上限可能要向供应商的模型目录查询才知道（如 OpenRouter 按模型声明的 ``input_references``）。
        """
        ...

    async def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult: ...


class ImageOutputMissingError(RuntimeError):
    """供应商成功响应却没有带回图片（常见于内容安全过滤命中或上游异常）。

    与 :class:`ImageCapabilityError` 一样只带稳定 code 与 params，文案由读侧按语言渲染。
    """

    code = "image_output_missing"

    def __init__(self, *, model: str) -> None:
        self.params = {"model": model}
        super().__init__(f"{self.code}: model={model}")


class ImageOutputFormatError(RuntimeError):
    """供应商返回的图片格式无法作为位图产物使用（如矢量 SVG），携带稳定 code 与 params。"""

    code = "image_output_format_unsupported"

    def __init__(self, *, model: str, media_type: str) -> None:
        self.params = {"model": model, "media_type": media_type}
        super().__init__(f"{self.code}: model={model} media_type={media_type}")


class ImageTaskExpiredError(RuntimeError):
    """供应商异步图片任务在轮询期间已过期，携带稳定 code 与 params。"""

    code = "image_task_expired"

    def __init__(self, *, model: str, task_id: str | None = None) -> None:
        self.params = {"model": model}
        detail = f" task_id={task_id}" if task_id else ""
        super().__init__(f"{self.code}: model={model}{detail}")
