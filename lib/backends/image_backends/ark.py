"""ArkImageBackend — 火山方舟 Seedream 图片生成后端。"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import ClassVar

from lib.backends.ark_shared import (
    ARK_JSON_HEADERS,
    ark_base_url,
    ark_http_client,
    encode_ark_json_body,
    resolve_ark_api_key,
)
from lib.backends.backend_runtime import read_reference_images, submit_post, with_artifact_retry
from lib.backends.external_image_inputs import UrlImageInputMixin, external_image_url_session
from lib.backends.image_backends.base import (
    BOTH_IMAGE_CAPABILITIES,
    ImageCapability,
    ImageGenerationRequest,
    ImageGenerationResult,
    ImageRequestFacts,
    per_image_usage,
    save_image_from_response_item,
)
from lib.backends.providers import PROVIDER_ARK
from lib.backends.transport_layer import TransportLayer
from lib.billing.metering import Usage
from lib.infra.async_thread import run_noninterruptible_sync
from lib.infra.logging_utils import format_kwargs_for_log

logger = logging.getLogger(__name__)

_SEEDREAM_2K_SIZE_MAP: dict[str, str] = {
    "1:1": "2048x2048",
    "4:3": "2304x1728",
    "3:4": "1728x2304",
    "16:9": "2848x1600",
    "9:16": "1600x2848",
    "3:2": "2496x1664",
    "2:3": "1664x2496",
    "21:9": "3136x1344",
}
_SEEDREAM_1K_SIZE_MAP: dict[str, str] = {
    "1:1": "1024x1024",
    "4:3": "1152x864",
    "3:4": "864x1152",
    "16:9": "1280x720",
    "9:16": "720x1280",
    "3:2": "1248x832",
    "2:3": "832x1248",
    "21:9": "1512x648",
}


class ArkImageBackend(UrlImageInputMixin):
    """Ark (火山方舟) Seedream 图片生成后端。"""

    CHANNEL_CAPABILITIES: ClassVar[frozenset[ImageCapability]] = BOTH_IMAGE_CAPABILITIES
    CHANNEL_REFERENCE_LIMIT: ClassVar[int | None] = None
    URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = frozenset({"reference_images"})

    SIZE_MAP: ClassVar[dict[str, str]] = _SEEDREAM_2K_SIZE_MAP
    DEFAULT_SIZE = "2K"

    DEFAULT_MODEL = "doubao-seedream-5-5-261028"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        transport_layer: TransportLayer | None = None,
    ):
        self._api_key = resolve_ark_api_key(api_key)
        self._base_url = ark_base_url(base_url)
        self._transport_layer = transport_layer
        self._model = model or self.DEFAULT_MODEL

    @property
    def name(self) -> str:
        return PROVIDER_ARK

    @property
    def model(self) -> str:
        return self._model

    @property
    def capabilities(self) -> set[ImageCapability]:
        return set(self.CHANNEL_CAPABILITIES)

    async def reference_image_limit(self) -> int | None:
        return self.CHANNEL_REFERENCE_LIMIT

    @classmethod
    def _size(cls, image_size: str | None, aspect_ratio: str) -> str:
        return image_size or cls.SIZE_MAP.get(aspect_ratio, cls.DEFAULT_SIZE)

    @classmethod
    def estimate_usage(cls, facts: ImageRequestFacts) -> Usage:
        return per_image_usage(
            output_images=1,
            input_images=facts.reference_count,
            dimensions={"resolution": cls._size(facts.image_size, facts.aspect_ratio)},
        )

    async def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        """异步生成图片（T2I / I2I）。"""
        kwargs: dict = {
            "model": self._model,
            "prompt": request.prompt,
        }

        kwargs["size"] = self._size(request.image_size, request.aspect_ratio)
        reference_count = 0

        async with external_image_url_session(task_id=request.task_id) as url_session:
            if request.reference_images:
                if self.image_input_uses_url("reference_images"):
                    image_values = [await url_session.issue_url(Path(ref.path)) for ref in request.reference_images]
                else:
                    image_values = await asyncio.to_thread(
                        lambda: [
                            image.data_uri()
                            for image in read_reference_images(
                                (ref.path for ref in request.reference_images), self.model
                            )
                        ]
                    )
                reference_count = len(image_values)
                kwargs["image"] = image_values[0] if len(image_values) == 1 else image_values

            if request.seed is not None:
                kwargs["seed"] = request.seed

            logger.info("调用 %s 图片请求参数=%s", self.name, format_kwargs_for_log(kwargs))
            body = await asyncio.to_thread(encode_ark_json_body, kwargs)
            url_session.mark_submitting()
            async with ark_http_client(self._base_url, self._api_key, self._transport_layer) as client:
                response = await submit_post(
                    lambda: client.post("/images/generations", content=body, headers=ARK_JSON_HEADERS),
                    provider=self.name,
                    log_response_body=False,
                )
            url_session.mark_submitted()
            payload = await run_noninterruptible_sync(response.json)
            if not isinstance(payload, dict):
                raise ValueError(f"Ark 图片生成响应不是 JSON 对象: {type(payload).__name__}")
            url_session.mark_settled()

            data = payload.get("data") or []
            if not data:
                raise RuntimeError(
                    f"Ark 图片生成响应 data 为空 (model={self._model})，可能触发内容安全过滤或上游服务异常"
                )
            await with_artifact_retry(
                lambda: save_image_from_response_item(data[0], request.output_path),
                label="Ark 图像",
            )

        return ImageGenerationResult(
            image_path=request.output_path,
            provider=PROVIDER_ARK,
            model=self._model,
            usage=per_image_usage(
                output_images=len(data), input_images=reference_count, dimensions={"resolution": kwargs["size"]}
            ),
        )


class ArkSeedream3ImageBackend(ArkImageBackend):
    """Seedream 3 的 1K 默认尺寸约定。"""

    SIZE_MAP = _SEEDREAM_1K_SIZE_MAP
    DEFAULT_SIZE = "1K"
    DEFAULT_MODEL = "doubao-seedream-3-0-t2i-250415"


SEEDREAM_BACKENDS = {
    "ark-seedream-3": ArkSeedream3ImageBackend,
    "ark-seedream-4": ArkImageBackend,
}
