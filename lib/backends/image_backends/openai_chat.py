"""OpenAIChatImageBackend — 经 Chat Completions 出图（``modalities`` 含 ``image``）的图片后端。

与文本的 ``openai-chat`` 打同一个 API：提示词与参考图作为一条多段 user 消息发出，参考图是
``image_url`` 内容段（data URI）。出图位置各中转站不一：OpenRouter 约定在
``choices[0].message.images[].image_url.url``，也有中转站把图以 Markdown 内联在 ``content`` 里，
两处都认；图片本身可以是 data URI 或可下载的 URL。
"""

import asyncio
import base64
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from arcreel_market_core.aspect_size import IMAGE_TIER_SHORT_EDGE
from lib.backends.backend_runtime import read_reference_images, submit_sdk, with_artifact_retry
from lib.backends.external_image_inputs import UrlImageInputMixin, external_image_url_session
from lib.backends.image_backends.base import (
    BOTH_IMAGE_CAPABILITIES,
    ImageCapability,
    ImageGenerationRequest,
    ImageGenerationResult,
    ImageRequestFacts,
    download_image_to_path,
    per_image_usage,
)
from lib.backends.providers import PROVIDER_OPENAI
from lib.backends.transport_layer import TransportLayer
from lib.billing.metering import Usage
from lib.infra.async_thread import run_noninterruptible_sync

logger = logging.getLogger(__name__)

_IMAGE_SIZE_TIERS = {k.lower(): k for k in IMAGE_TIER_SHORT_EDGE}
_MARKDOWN_IMAGE = re.compile(r"!\[[^\]]*\]\(\s*([^)\s]+)\s*\)")


if TYPE_CHECKING:
    from openai.types.chat import ChatCompletion, ChatCompletionContentPartImageParam, ChatCompletionContentPartParam


def _image_config(request: ImageGenerationRequest | ImageRequestFacts) -> dict[str, str]:
    config = {"aspect_ratio": request.aspect_ratio}
    tier = _IMAGE_SIZE_TIERS.get((request.image_size or "").strip().lower())
    if tier:
        config["image_size"] = tier
    return config


def _extract_image_url(message: Any) -> str | None:
    """从 assistant 消息里取第一张图的地址：先看 ``images``，再看 ``content`` 里的 Markdown 图片。"""
    for item in getattr(message, "images", None) or []:
        image_url = item.get("image_url") if isinstance(item, dict) else getattr(item, "image_url", None)
        url = image_url.get("url") if isinstance(image_url, dict) else getattr(image_url, "url", None)
        if url:
            return url
    content = getattr(message, "content", None)
    if isinstance(content, str):
        match = _MARKDOWN_IMAGE.search(content)
        if match:
            return match.group(1)
    return None


async def _save_image(url: str, output_path: Path) -> None:
    if not url.startswith("data:"):
        await with_artifact_retry(lambda: download_image_to_path(url, output_path), label="Chat Completions 图像")
        return

    def _decode_and_save() -> None:
        _, _, payload = url.partition(",")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(base64.b64decode(payload))

    await run_noninterruptible_sync(_decode_and_save)


class OpenAIChatImageBackend(UrlImageInputMixin):
    """经 Chat Completions 出图，支持文生图与图生图。"""

    CHANNEL_CAPABILITIES: ClassVar[frozenset[ImageCapability]] = BOTH_IMAGE_CAPABILITIES
    CHANNEL_REFERENCE_LIMIT: ClassVar[int | None] = None
    URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = frozenset({"reference_images"})

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str,
        base_url: str | None = None,
        transport_layer: TransportLayer | None = None,
        provider_name: str = PROVIDER_OPENAI,
    ):
        from lib.backends.openai_shared import create_openai_client

        self._client = create_openai_client(api_key=api_key, base_url=base_url, transport_layer=transport_layer)
        self._model = model
        self._provider_name = provider_name

    @property
    def name(self) -> str:
        return self._provider_name

    @property
    def model(self) -> str:
        return self._model

    @property
    def capabilities(self) -> set[ImageCapability]:
        return set(self.CHANNEL_CAPABILITIES)

    async def reference_image_limit(self) -> int | None:
        return self.CHANNEL_REFERENCE_LIMIT

    @staticmethod
    def estimate_usage(facts: ImageRequestFacts) -> Usage:
        config = _image_config(facts)
        return per_image_usage(
            output_images=1,
            input_images=facts.reference_count,
            dimensions={"resolution": config["image_size"]} if "image_size" in config else None,
        )

    async def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        content: list[ChatCompletionContentPartParam] = [{"type": "text", "text": request.prompt}]
        async with external_image_url_session(task_id=request.task_id) as url_session:
            if request.reference_images and self.image_input_uses_url("reference_images"):
                for ref in request.reference_images:
                    url = await url_session.issue_url(Path(ref.path))
                    content.append({"type": "image_url", "image_url": {"url": url}})
            else:
                content.extend(await asyncio.to_thread(self._reference_parts, request))
            url_session.mark_submitting()
            response = await self._complete(content, request)
            url_session.mark_submitted()
            url_session.mark_settled()
            message = response.choices[0].message if response.choices else None
            url = _extract_image_url(message) if message is not None else None
            if not url:
                raise RuntimeError(
                    f"Chat Completions 出图响应中没有图片 (model={self._model})，可能触发内容安全过滤或模型不支持出图"
                )
            await _save_image(url, request.output_path)
            logger.info("Chat Completions 出图完成: %s", request.output_path)

        usage = response.usage
        return ImageGenerationResult(
            image_path=request.output_path,
            provider=self._provider_name,
            model=self._model,
            usage=self.estimate_usage(
                ImageRequestFacts(
                    model=self._model,
                    aspect_ratio=request.aspect_ratio,
                    image_size=request.image_size,
                    reference_count=sum(part["type"] == "image_url" for part in content),
                )
            ),
            text_input_tokens=usage.prompt_tokens if usage is not None else None,
            image_output_tokens=usage.completion_tokens if usage is not None else None,
        )

    async def _complete(
        self, content: list[ChatCompletionContentPartParam], request: ImageGenerationRequest
    ) -> ChatCompletion:
        from lib.backends.openai_shared import OPENAI_TRANSPORT_ERRORS

        return await submit_sdk(
            lambda: self._client.chat.completions.create(
                model=self._model,
                messages=[{"role": "user", "content": content}],
                modalities=["image", "text"],  # type: ignore[list-item]  # SDK 类型只列 text / audio
                extra_body={"image_config": _image_config(request)},
            ),
            transport_errors=OPENAI_TRANSPORT_ERRORS,
        )

    def _reference_parts(self, request: ImageGenerationRequest) -> list[ChatCompletionContentPartImageParam]:
        return [
            {"type": "image_url", "image_url": {"url": image.data_uri()}}
            for image in read_reference_images((ref.path for ref in request.reference_images), self.model)
        ]
