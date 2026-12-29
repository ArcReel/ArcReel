"""DashScopeImageBackend — 阿里百炼图像生成后端（同步 multimodal 与异步 Vidu image-generation）。

同步端点走原生 ``multimodal-generation/generation``。Qwen 与 Wan 支持文生图和图生图，
Z-Image 仅支持单张文生图。
异步 Vidu 与可灵端点走原生 ``image-generation/generation``（带 ``X-DashScope-Async: enable``）与
``GET /tasks/{task_id}`` 轮询，各端点分别声明参考图与参数契约。
schema 依据 docs/api-docs/providers/dashscope.md 所列一手官方文档。
"""

import asyncio
import logging
from pathlib import Path
from typing import ClassVar
from urllib.parse import urlsplit

import httpx2
from PIL import Image

from arcreel_market_core.aspect_size import IMAGE_TIER_SHORT_EDGE, aspect_size, resolution_to_short_edge
from arcreel_market_core.dashscope_image_contract import (
    KLING_IMAGE_CONTRACT,
    VIDU_I25_IMAGE_CONTRACT,
    VIDU_IMAGE_CONTRACT,
    AsyncImageContract,
)
from lib.backends.artifact_download_guard import artifact_http_client
from lib.backends.backend_runtime import (
    SYNC_SUBMIT_TIMEOUT_SECONDS,
    poll_with_retry,
    read_reference_images,
    should_retry_poll,
    submit_post,
    with_artifact_retry,
)
from lib.backends.dashscope_shared import (
    dashscope_failure_reason,
    dashscope_headers,
    dashscope_native_base_url,
    extract_image_url,
    extract_image_url_or_none,
    extract_task_id,
    inspect_local_image_metadata,
    is_dashscope_expired,
    is_dashscope_terminal,
    resolve_dashscope_api_key,
    safe_body_for_log,
)
from lib.backends.external_image_inputs import (
    UrlImageInputMixin,
    external_image_extension_and_size,
    external_image_url_session,
)
from lib.backends.http_status_errors import raise_for_status_redacted
from lib.backends.image_backends.base import (
    BOTH_IMAGE_CAPABILITIES,
    ImageCapability,
    ImageCapabilityError,
    ImageGenerationRequest,
    ImageGenerationResult,
    ImageOutputMissingError,
    ImageRequestFacts,
    ImageTaskExpiredError,
    download_image_to_path,
    per_image_usage,
)
from lib.backends.input_limits import excess_image_names, reference_image_name
from lib.backends.providers import PROVIDER_DASHSCOPE
from lib.backends.transport_layer import TransportLayer
from lib.billing.metering import Usage
from lib.infra.logging_utils import format_kwargs_for_log

logger = logging.getLogger(__name__)

_IMAGE_ENDPOINT = "/services/aigc/multimodal-generation/generation"
ASYNC_IMAGE_ENDPOINT = "/services/aigc/image-generation/generation"

_DEFAULT_WAN_BUDGET = "2K"
_DEFAULT_SHORT_FUSION = 2048
_DEFAULT_SHORT_WAN = 1440
_DEFAULT_SHORT_EDIT = 2048

_STANDARD_PIXEL_BUDGET = 2048 * 2048
_FOURK_PIXEL_BUDGET = 4096 * 4096
_EDIT_MAX_LONG_EDGE = 2048
_DASHSCOPE_MAX_RATIO = 8.0
_EDIT_MAX_RATIO = 4.0

_ASYNC_POLL_INTERVAL_SECONDS = 5.0
_ASYNC_POLL_MAX_WAIT_SECONDS = 600.0


def _sent_async_resolution(image_size: str | None, contract: AsyncImageContract, model: str) -> str:
    raw = (image_size or "").strip() or contract.default_resolution
    value = raw.lower() if contract.lowercase_resolution else raw.upper()
    if contract.resolutions and value not in contract.resolutions:
        raise ImageCapabilityError(
            "image_resolution_not_supported", model=model, resolution=raw, supported=", ".join(contract.resolutions)
        )
    return value


def _resolve_async_aspect_ratio(aspect_ratio: str | None, model: str, contract: AsyncImageContract) -> str:
    raw = (aspect_ratio or "").strip() or "auto"
    normalized = raw.lower()
    if normalized not in contract.aspect_ratios:
        raise ImageCapabilityError(
            "image_aspect_ratio_not_supported",
            model=model,
            aspect_ratio=raw,
            supported=", ".join(contract.aspect_ratios),
        )
    return normalized


def _token_count(data: object, key: str) -> int | None:
    value = data.get(key) if isinstance(data, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _extract_async_image_count(payload: dict) -> int | None:
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return None
    raw = usage.get("image_count")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        return None
    return raw


def _extract_async_resolution_tier(payload: dict) -> str | None:
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return None
    raw = usage.get("SR")
    if isinstance(raw, str):
        cleaned = raw.strip().upper()
        if cleaned:
            return cleaned
    return None


class DashScopeImageBackend(UrlImageInputMixin):
    """阿里百炼图像后端（同步 multimodal 端点）。"""

    DEFAULT_MODEL: ClassVar[str] = "qwen-image-2.1-pro"
    CHANNEL_CAPABILITIES: ClassVar[frozenset[ImageCapability]] = BOTH_IMAGE_CAPABILITIES
    CHANNEL_REFERENCE_LIMIT: ClassVar[int | None] = None
    URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = frozenset({"reference_images"})

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        wan3_base_url: str | None = None,
        http_timeout: float = SYNC_SUBMIT_TIMEOUT_SECONDS,
        transport_layer: TransportLayer | None = None,
    ) -> None:
        self._api_key = resolve_dashscope_api_key(api_key)
        self._base_url = dashscope_native_base_url(base_url)
        cleaned_maas = (wan3_base_url or "").strip()
        self._wan3_base_url = dashscope_native_base_url(cleaned_maas) if cleaned_maas else None
        self._model = model or self.DEFAULT_MODEL
        self._http_timeout = http_timeout
        self._transport_layer = transport_layer

    @staticmethod
    def _exceeds_standard_budget(size: str) -> bool:
        """size 是否超出标准档总像素预算（2048×2048）。

        docs 口径：超出 2048×2048 的输出仅 wan2.7-image-pro 文生图支持（4K 档=4096×4096）。
        档位 "1K"/"2K" 在预算内、"4K" 超预算；像素值按"总像素 > 预算"判定，避免只认 "4K"
        字面而让 "4096*4096" / "3000*3000" 等数字写法绕过门控（这是按比例算总像素，
        故 "4096*512" 这类窄幅合法尺寸不会被误拒）。
        """
        normalized = size.strip().upper()
        if normalized in ("1K", "2K"):
            return False
        if normalized == "4K":
            return True
        for sep in ("*", "X", "×"):
            if sep in normalized:
                parts = normalized.split(sep, 1)
                try:
                    return int(parts[0]) * int(parts[1]) > _STANDARD_PIXEL_BUDGET
                except ValueError:
                    return False
        return False

    @property
    def name(self) -> str:
        return PROVIDER_DASHSCOPE

    @property
    def model(self) -> str:
        return self._model

    @property
    def capabilities(self) -> set[ImageCapability]:
        return set(self.CHANNEL_CAPABILITIES)

    async def reference_image_limit(self) -> int | None:
        return self.CHANNEL_REFERENCE_LIMIT

    @classmethod
    def estimate_usage(cls, facts: ImageRequestFacts) -> Usage:
        """预估只报张数：百炼图片按张统一价，尺寸不影响费用。"""
        return per_image_usage(output_images=1, input_images=facts.reference_count)

    def _build_parameters(self, request: ImageGenerationRequest, size: str) -> dict:
        parameters: dict = {
            "n": 1,
            "watermark": False,
            "prompt_extend": False,
            "size": size,
        }
        if request.seed is not None:
            parameters["seed"] = request.seed
        return parameters

    async def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        has_refs = bool(request.reference_images)
        if has_refs and ImageCapability.IMAGE_TO_IMAGE not in self.CHANNEL_CAPABILITIES:
            raise ImageCapabilityError("image_endpoint_mismatch_no_i2i", model=self._model)
        size = self._resolve_size(request, has_refs)
        parameters = self._build_parameters(request, size)

        async with external_image_url_session(task_id=request.task_id) as url_session:
            if has_refs and self.image_input_uses_url("reference_images"):
                content: list[dict] = [
                    {"image": await url_session.issue_url(Path(ref.path))} for ref in request.reference_images
                ]
                content.append({"text": request.prompt})
            else:
                content = await asyncio.to_thread(self._build_content, request, has_refs)

            payload = {
                "model": self._model,
                "input": {"messages": [{"role": "user", "content": content}]},
                "parameters": parameters,
            }

            logger.info(
                "调用 %s 图片 API model=%s body=%s",
                self.name,
                self._model,
                format_kwargs_for_log(safe_body_for_log(payload)),
            )
            url_session.mark_submitting()
            async with artifact_http_client(
                timeout=self._http_timeout, transport_layer=self._transport_layer
            ) as client:
                resp = await submit_post(
                    lambda: client.post(
                        f"{self._base_url}{_IMAGE_ENDPOINT}",
                        json=payload,
                        headers=dashscope_headers(self._api_key),
                    ),
                    provider=PROVIDER_DASHSCOPE,
                )
                url_session.mark_submitted()
                data = resp.json()
            url_session.mark_settled()

            url = extract_image_url(data)
            await with_artifact_retry(
                lambda: download_image_to_path(url, request.output_path),
                label="DashScope 图像",
            )
        logger.info("DashScope 图片生成完成: %s", request.output_path)

        return ImageGenerationResult(
            image_path=request.output_path,
            provider=PROVIDER_DASHSCOPE,
            model=self._model,
            image_uri=url,
            usage=per_image_usage(
                output_images=1,
                input_images=sum(1 for part in content if "image" in part),
                dimensions={"resolution": size},
            ),
        )

    def _resolve_size(self, request: ImageGenerationRequest, has_refs: bool) -> str:
        """按「比例优先、清晰度其次」算出 宽*高。

        比例永远来自 aspect_ratio；image_size（档位词 / 自定义 宽*高 / None）只决定清晰度短边，
        自定义值剥离其自带比例（取 min）。各族按自身像素约束精确收口：
          - wan 系：方式二像素值（接受任意、对齐 16），总像素 ≤ 标准 2048² / 4K 4096²；
            绝不下传档位词（wan 文生图会被强制输出正方形、丢比例）。
          - qwen-image-2.0 融合系列：总像素 ∈ [512², 2048²]，自由设宽高。
          - qwen-image-edit-plus / -max 编辑系列：宽高均 ∈ [512, 2048]。
        经典系列（qwen-image / -plus / -max）仅 5 固定档、不接受任意像素，未注册预设、不推荐，
        不在本机制覆盖内。
        """
        explicit = (request.image_size or "").strip()
        aspect = request.aspect_ratio

        short = resolution_to_short_edge(
            explicit or None, tier_map=IMAGE_TIER_SHORT_EDGE, default_short=_DEFAULT_SHORT_FUSION
        )
        w, h = aspect_size(
            aspect, short, round_to=16, max_total_pixels=_STANDARD_PIXEL_BUDGET, max_ratio=_DASHSCOPE_MAX_RATIO
        )
        return f"{w}*{h}"

    def _build_content(self, request: ImageGenerationRequest, has_refs: bool) -> list[dict]:
        content: list[dict] = []
        if has_refs:
            data_uris = [
                image.data_uri()
                for image in read_reference_images((ref.path for ref in request.reference_images), self.model)
            ]
            content.extend({"image": uri} for uri in data_uris)
        content.append({"text": request.prompt})
        return content


class DashScopeWanImageBackend(DashScopeImageBackend):
    """Wan 任意像素请求，带参考图时只用标准像素预算。"""

    def _resolve_size(self, request: ImageGenerationRequest, has_refs: bool) -> str:
        explicit = (request.image_size or "").strip()
        aspect = request.aspect_ratio
        budget_word = explicit or _DEFAULT_WAN_BUDGET
        exceeds = self._exceeds_standard_budget(budget_word)
        if exceeds and has_refs:
            raise ImageCapabilityError("image_dashscope_4k_t2i_only", model=self._model)
        max_total = _FOURK_PIXEL_BUDGET if exceeds else _STANDARD_PIXEL_BUDGET
        short = resolution_to_short_edge(
            explicit or None, tier_map=IMAGE_TIER_SHORT_EDGE, default_short=_DEFAULT_SHORT_WAN
        )
        w, h = aspect_size(aspect, short, round_to=16, max_total_pixels=max_total, max_ratio=_DASHSCOPE_MAX_RATIO)
        return f"{w}*{h}"


class DashScopeQwenEditImageBackend(DashScopeImageBackend):
    """Qwen 编辑请求：宽高均不超过 2048。"""

    def _resolve_size(self, request: ImageGenerationRequest, has_refs: bool) -> str:
        explicit = (request.image_size or "").strip()
        aspect = request.aspect_ratio
        short = resolution_to_short_edge(
            explicit or None, tier_map=IMAGE_TIER_SHORT_EDGE, default_short=_DEFAULT_SHORT_EDIT
        )
        w, h = aspect_size(aspect, short, round_to=16, max_long_edge=_EDIT_MAX_LONG_EDGE, max_ratio=_EDIT_MAX_RATIO)
        return f"{w}*{h}"


class DashScopeZImageBackend(DashScopeImageBackend):
    """Z-Image 同步文生图，每次只生成一张图片。"""

    DEFAULT_MODEL = "z-image-turbo"
    CHANNEL_CAPABILITIES = frozenset({ImageCapability.TEXT_TO_IMAGE})
    CHANNEL_REFERENCE_LIMIT = 0
    URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = frozenset()

    def _build_parameters(self, request: ImageGenerationRequest, size: str) -> dict:
        width, height = map(int, size.split("*"))
        if not 512 * 512 <= width * height <= _STANDARD_PIXEL_BUDGET:
            raise ImageCapabilityError(
                "image_resolution_not_supported", model=self._model, resolution=size, supported="512² ≤ W×H ≤ 2048²"
            )
        parameters: dict = {"prompt_extend": False, "size": size}
        if request.seed is not None:
            parameters["seed"] = request.seed
        return parameters


class DashScopeAsyncImageBackend(DashScopeImageBackend):
    """百炼异步图片执行流程；参数与输入约束由端点契约提供。"""

    CHANNEL_CAPABILITIES: ClassVar[frozenset[ImageCapability]] = BOTH_IMAGE_CAPABILITIES
    CONTRACT: ClassVar[AsyncImageContract] = VIDU_IMAGE_CONTRACT
    CHANNEL_REFERENCE_LIMIT: ClassVar[int | None] = VIDU_IMAGE_CONTRACT.max_references
    CHANNEL_REFERENCE_LIMIT_HARD: ClassVar[bool] = True
    URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = frozenset({"reference_images"})
    REQUIRED_URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = frozenset({"reference_images"})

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
        super().__init__(
            api_key=api_key,
            model=model or self.CONTRACT.default_model,
            base_url=base_url,
            wan3_base_url=wan3_base_url,
            http_timeout=http_timeout,
            transport_layer=transport_layer,
        )

    @property
    def _request_base_url(self) -> str:
        """业务空间专属 MaaS 地址优先，留空时回落通用 base_url。"""
        if self._wan3_base_url:
            return self._wan3_base_url
        return self._base_url

    @classmethod
    def estimate_usage(cls, facts: ImageRequestFacts) -> Usage:
        """按实际发送的分辨率档位与参考图张数预估；非法画幅比例或超限参考图保持未定价。"""
        try:
            resolution = _sent_async_resolution(facts.image_size, cls.CONTRACT, facts.model)
            _resolve_async_aspect_ratio(facts.aspect_ratio, facts.model, cls.CONTRACT)
        except ImageCapabilityError:
            return Usage()
        if facts.reference_count is not None and facts.reference_count > cls.CONTRACT.max_references:
            return Usage()
        return per_image_usage(
            output_images=1,
            input_images=facts.reference_count,
            dimensions={"resolution": resolution.upper()},
        )

    def _validate_reference_constraints(self, paths: list[Path]) -> None:
        total_bytes = 0
        for path in paths:
            name = reference_image_name(path)
            if not path.is_file():
                extension, size_bytes = external_image_extension_and_size(path)
                if extension and extension not in self.CONTRACT.image_extensions:
                    raise ImageCapabilityError(
                        "image_reference_image_format_unsupported",
                        model=self._model,
                        name=name,
                        supported=", ".join(self.CONTRACT.image_formats),
                    )
                self._validate_image_bytes(size_bytes or 0)
                total_bytes += size_bytes or 0
                continue
            try:
                metadata = inspect_local_image_metadata(path)
            except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
                raise ImageCapabilityError("image_reference_images_unreadable", model=self._model, names=name) from exc
            if metadata is None:
                continue
            fmt, width, height, size_bytes = metadata
            if fmt not in self.CONTRACT.image_formats:
                raise ImageCapabilityError(
                    "image_reference_image_format_unsupported",
                    model=self._model,
                    name=name,
                    supported=", ".join(self.CONTRACT.image_formats),
                )
            if (
                width <= 0
                or height <= 0
                or width > self.CONTRACT.max_input_ratio * height
                or (height > self.CONTRACT.max_input_ratio * width)
            ):
                raise ImageCapabilityError(
                    "image_reference_image_aspect_ratio_out_of_range",
                    model=self._model,
                    name=name,
                    min_ratio=f"1:{self.CONTRACT.max_input_ratio:g}",
                    max_ratio=f"{self.CONTRACT.max_input_ratio:g}:1",
                )
            if min(width, height) < self.CONTRACT.min_input_edge:
                raise ImageCapabilityError(
                    "image_reference_image_too_small",
                    model=self._model,
                    name=name,
                    min_edge=self.CONTRACT.min_input_edge,
                )
            self._validate_image_bytes(size_bytes)
            total_bytes += size_bytes
        if self.CONTRACT.max_total_bytes is not None and total_bytes > self.CONTRACT.max_total_bytes:
            raise ImageCapabilityError(
                "image_reference_images_total_size_exceeded",
                model=self._model,
                max_mb=self.CONTRACT.max_total_bytes // (1024 * 1024),
            )

    def _validate_image_bytes(self, size_bytes: int) -> None:
        limit = self.CONTRACT.max_image_bytes
        if limit is not None and size_bytes > limit:
            raise ImageCapabilityError(
                "image_reference_image_size_exceeded", model=self._model, max_mb=limit // (1024 * 1024)
            )

    def _validate_and_size(self, request: ImageGenerationRequest) -> dict[str, str]:
        return {
            "resolution": _sent_async_resolution(request.image_size, self.CONTRACT, self._model),
            "aspect_ratio": _resolve_async_aspect_ratio(request.aspect_ratio, self._model, self.CONTRACT),
        }

    def _build_async_payload(
        self, request: ImageGenerationRequest, size_parameters: dict[str, str], reference_urls: list[str]
    ) -> dict:
        content: list[dict[str, str]] = [{"text": request.prompt}]
        content.extend({"image": url} for url in reference_urls)

        parameters: dict[str, object] = {**size_parameters, "n": 1, "watermark": False}
        if self.CONTRACT.send_seed and request.seed is not None:
            parameters["seed"] = request.seed

        return {
            "model": self._model,
            "input": {"messages": [{"role": "user", "content": content}]},
            "parameters": parameters,
        }

    async def _create_task(self, client: httpx2.AsyncClient, payload: dict) -> str:
        resp = await submit_post(
            lambda: client.post(
                f"{self._request_base_url}{ASYNC_IMAGE_ENDPOINT}",
                json=payload,
                headers=dashscope_headers(self._api_key, async_mode=True),
            ),
            provider=PROVIDER_DASHSCOPE,
        )
        return extract_task_id(resp.json())

    async def _poll_once(self, client: httpx2.AsyncClient, task_id: str) -> dict:
        resp = await client.get(
            f"{self._request_base_url}/tasks/{task_id}",
            headers=dashscope_headers(self._api_key),
        )
        raise_for_status_redacted(resp)
        return resp.json()

    async def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        size_parameters = self._validate_and_size(request)
        refs = request.reference_images
        if len(refs) > self.CONTRACT.max_references:
            raise ImageCapabilityError(
                "image_reference_images_exceeded",
                names=excess_image_names(self.CONTRACT.max_references, len(refs), (ref.path for ref in refs)),
                model=self._model,
                limit=self.CONTRACT.max_references,
                count=len(refs),
            )
        ref_paths = [Path(ref.path) for ref in refs]
        if ref_paths:
            await asyncio.to_thread(self._validate_reference_constraints, ref_paths)

        async with external_image_url_session(task_id=request.task_id) as url_session:
            reference_urls = [await url_session.issue_url(path) for path in ref_paths]
            payload = self._build_async_payload(request, size_parameters, reference_urls)
            logger.info(
                "调用 %s 异步图像 API model=%s body=%s",
                self.name,
                self._model,
                format_kwargs_for_log(safe_body_for_log(payload)),
            )
            async with artifact_http_client(
                timeout=self._http_timeout, transport_layer=self._transport_layer
            ) as client:
                url_session.mark_submitting()
                task_id = await self._create_task(client, payload)
                url_session.mark_submitted()
                logger.info("DashScope 图像任务已创建: task_id=%s model=%s", task_id, self._model)

                async def poll_once() -> dict:
                    payload = await self._poll_once(client, task_id)
                    if is_dashscope_terminal(payload):
                        url_session.mark_settled()
                    return payload

                final = await poll_with_retry(
                    poll_fn=poll_once,
                    is_done=is_dashscope_terminal,
                    is_failed=dashscope_failure_reason,
                    poll_interval=_ASYNC_POLL_INTERVAL_SECONDS,
                    max_wait=_ASYNC_POLL_MAX_WAIT_SECONDS,
                    retry_if=should_retry_poll,
                    label="DashScope 图像",
                    on_progress=lambda v, elapsed: logger.info(
                        "DashScope 图像生成中... status=%s elapsed=%ds",
                        (v.get("output") or {}).get("task_status"),
                        int(elapsed),
                    ),
                )

            if is_dashscope_expired(final):
                raise ImageTaskExpiredError(model=self._model, task_id=task_id)

            url = extract_image_url_or_none(final)
            if url is None:
                reason = dashscope_failure_reason(final)
                if reason is not None:
                    raise RuntimeError(reason)
                raise ImageOutputMissingError(model=self._model)

            await with_artifact_retry(
                lambda: download_image_to_path(url, request.output_path),
                label="DashScope 图像",
            )
            logger.info("DashScope 异步图像下载完成: %s", request.output_path)

        return self._async_result(request.output_path, url, final, size_parameters, len(ref_paths))

    def _async_result(
        self, output_path: Path, url: str, final: dict, size_parameters: dict[str, str], input_images: int
    ) -> ImageGenerationResult:
        output_images = _extract_async_image_count(final) or 1
        billed_resolution = _extract_async_resolution_tier(final) or size_parameters["resolution"]
        return ImageGenerationResult(
            image_path=output_path,
            provider=PROVIDER_DASHSCOPE,
            model=self._model,
            image_uri=url,
            usage=per_image_usage(
                output_images=output_images,
                input_images=_extract_input_image_count(final, input_images)
                if self.CONTRACT.report_input_count
                else input_images,
                dimensions={"resolution": billed_resolution.upper()},
            ),
        )


class DashScopeViduImageBackend(DashScopeAsyncImageBackend):
    """百炼 Vidu 异步图片端点。"""


class DashScopeViduI25ImageBackend(DashScopeAsyncImageBackend):
    """百炼 Vidu I2.5 按项目比例发送像素尺寸，完成后才有 token 用量。"""

    CONTRACT = VIDU_I25_IMAGE_CONTRACT
    CHANNEL_REFERENCE_LIMIT = VIDU_I25_IMAGE_CONTRACT.max_references

    @classmethod
    def estimate_usage(cls, facts: ImageRequestFacts) -> Usage:
        return Usage()

    def _validate_and_size(self, request: ImageGenerationRequest) -> dict[str, str]:
        if len(request.prompt) > 32_000:
            raise ImageCapabilityError(
                "image_prompt_too_long", model=self.model, limit=32_000, count=len(request.prompt)
            )
        if request.seed is not None and (type(request.seed) is not int or not 0 <= request.seed <= 2_147_483_647):
            raise ImageCapabilityError("image_seed_out_of_range", model=self.model, maximum=2_147_483_647)
        short = resolution_to_short_edge(
            request.image_size,
            tier_map=IMAGE_TIER_SHORT_EDGE,
            default_short=IMAGE_TIER_SHORT_EDGE[self.CONTRACT.default_resolution],
        )
        try:
            w, h = aspect_size(
                request.aspect_ratio,
                short,
                round_to=16,
                max_long_edge=3840,
                min_total_pixels=655_360,
                max_total_pixels=8_294_400,
                max_ratio=3.0,
                strict=True,
            )
        except ValueError as exc:
            raise ImageCapabilityError(
                "image_aspect_ratio_not_supported",
                model=self.model,
                aspect_ratio=request.aspect_ratio,
                supported="1:3 ~ 3:1",
            ) from exc
        return {"size": f"{w}*{h}"}

    def _build_async_payload(
        self, request: ImageGenerationRequest, size_parameters: dict[str, str], reference_urls: list[str]
    ) -> dict:
        for ref, url in zip(request.reference_images, reference_urls, strict=True):
            try:
                parsed = urlsplit(url)
                if parsed.scheme not in ("http", "https") or not parsed.hostname:
                    raise ValueError
            except ValueError:
                raise ImageCapabilityError(
                    "image_reference_images_unreadable", model=self.model, names=reference_image_name(Path(ref.path))
                ) from None
        return super()._build_async_payload(request, size_parameters, reference_urls)

    def _async_result(
        self, output_path: Path, url: str, final: dict, size_parameters: dict[str, str], input_images: int
    ) -> ImageGenerationResult:
        usage = final.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        inputs = usage.get("input_tokens_details")
        outputs = usage.get("output_tokens_details")
        text_in = _token_count(inputs, "text_tokens")
        image_in = _token_count(inputs, "image_tokens")
        text_out = _token_count(outputs, "text_tokens")
        image_out = _token_count(outputs, "image_tokens")
        # 只有缺少整组明细时才用总数计量，原始明细仍保留未知。
        quantities = {
            key: value
            for key, value in (
                ("uncached_input_tokens", text_in if inputs is not None else _token_count(usage, "input_tokens")),
                ("uncached_image_input_tokens", image_in),
                ("output_tokens", text_out if outputs is not None else _token_count(usage, "output_tokens")),
                ("image_output_tokens", image_out),
                ("input_images", input_images),
                ("output_images", _extract_async_image_count(final) or 1),
            )
            if value is not None
        }
        size = usage.get("size")
        size = size.strip() if isinstance(size, str) else ""
        if not size or size.lower() == "auto":
            size = size_parameters["size"]
        return ImageGenerationResult(
            image_path=output_path,
            provider=self.name,
            model=self.model,
            image_uri=url,
            text_input_tokens=text_in,
            image_input_tokens=image_in,
            text_output_tokens=text_out,
            image_output_tokens=image_out,
            usage_tokens=_token_count(usage, "total_tokens"),
            usage=Usage(quantities=quantities, dimensions={"resolution": size}),
        )


class DashScopeKlingImageBackend(DashScopeAsyncImageBackend):
    """百炼可灵普通单图端点；不启用组图与长图语义。"""

    CONTRACT = KLING_IMAGE_CONTRACT
    CHANNEL_REFERENCE_LIMIT = KLING_IMAGE_CONTRACT.max_references


DASHSCOPE_ASYNC_IMAGE_BACKENDS = {
    "dashscope-vidu-image": DashScopeViduImageBackend,
    "dashscope-vidu-i25-image": DashScopeViduI25ImageBackend,
    "dashscope-kling-image": DashScopeKlingImageBackend,
}


def _extract_input_image_count(payload: dict, fallback: int) -> int:
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return fallback
    count = usage.get("input_image_count")
    return count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else fallback


DASHSCOPE_IMAGE_BACKENDS = {
    "dashscope-qwen-image": DashScopeImageBackend,
    "dashscope-wan-image": DashScopeWanImageBackend,
    "dashscope-qwen-image-edit": DashScopeQwenEditImageBackend,
    "dashscope-z-image": DashScopeZImageBackend,
}
