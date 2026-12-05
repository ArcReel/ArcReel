"""
OpenAI 共享工具模块

供 text_backends / image_backends / video_backends / providers 复用。

包含：
- OPENAI_RETRYABLE_ERRORS — 可重试错误类型
- create_openai_client — AsyncOpenAI 客户端工厂
- OPENAI_IMAGE_QUALITY_MAP — image_size 档位 → quality 映射，供 image_backends.openai 消费。
  尺寸不再用静态 (image_size, aspect_ratio) → "WxH" 表，改由 arcreel_market_core.aspect_size 按比例精确计算
  （比例优先、清晰度其次），见 docs/adr/0011。
"""

from __future__ import annotations

import logging

import httpx
from openai import AsyncOpenAI, DefaultAsyncHttpxClient

from lib.backends.transport_layer import TransportLayer, layer_async_client
from lib.config.url_utils import OFFICIAL_OPENAI_BASE_URL

logger = logging.getLogger(__name__)

OPENAI_RETRYABLE_ERRORS: tuple[type[Exception], ...] = ()
OPENAI_TRANSPORT_ERRORS: tuple[type[Exception], ...] = ()

OPENAI_IMAGE_QUALITY_MAP: dict[str, str] = {
    "512px": "low",
    "1K": "medium",
    "2K": "high",
    "4K": "high",
}

try:
    from openai import (
        APIConnectionError,
        APITimeoutError,
        InternalServerError,
        RateLimitError,
    )

    OPENAI_RETRYABLE_ERRORS = (
        APIConnectionError,
        APITimeoutError,
        InternalServerError,
        RateLimitError,
    )
    OPENAI_TRANSPORT_ERRORS = (APIConnectionError,)
except ImportError:
    pass


def create_openai_client(
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    timeout: httpx.Timeout | None = None,
    transport_layer: TransportLayer | None = None,
) -> AsyncOpenAI:
    """创建 AsyncOpenAI 客户端，统一处理 api_key、base_url 与重试关闭。

    ``openai`` SDK 默认 ``max_retries=2``（共 3 次尝试），会在 ``408``/``409``/``429``/``5xx``
    与超时上隐式重试。本工厂一律显式设为 ``max_retries=0``，确保生成调用只在共享提交执行器
    （``submit_sdk``）或文本流式运行时保留唯一一层重试。

    base_url 为空（None/空白）时显式回填官方端点：AsyncOpenAI 对空 base_url
    会回落读取 OPENAI_BASE_URL 环境变量，环境残留将静默覆盖 DB 配置。base_url
    的唯一来源是 DB，此处兜死显式值断掉该回落路径。``transport_layer`` 叠在 SDK 默认客户端之上。
    """
    kwargs: dict = {
        "base_url": (base_url or "").strip() or OFFICIAL_OPENAI_BASE_URL,
        "max_retries": 0,
    }
    if api_key:
        kwargs["api_key"] = api_key
    if timeout is not None:
        kwargs["timeout"] = timeout
    if transport_layer is not None:
        kwargs["http_client"] = layer_async_client(DefaultAsyncHttpxClient(), transport_layer)
    return AsyncOpenAI(**kwargs)
