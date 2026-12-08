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

import httpx2
from openai import AsyncOpenAI, DefaultAsyncHttpxClient

from lib.backends.transport_layer import TransportLayer, layer_async_client
from lib.config.url_utils import OFFICIAL_OPENAI_BASE_URL
from lib.infra.httpx_shared import default_ssl_context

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


def enforce_openai_auth_header(request: httpx2.Request, *, cleaned_key: str) -> None:
    """隔离宿主机 ``OPENAI_CUSTOM_HEADERS`` 并保留跨源重定向安全语义：

    - 有密钥且请求已携带 ``Authorization`` 头时重写为所选凭证：
      - 保留 ``httpx2`` 在跨源重定向前主动剥除 ``Authorization`` 的安全行为（不再重新附加）；
      - 同时兼容 ``AsyncOpenAI.with_options(base_url=...)`` 共享同一底层 ``http_client``
        向历史 ``submitted_base_url`` 续跑轮询的场景（此类合法请求仍携带 SDK 写入的 ``Authorization`` 头）；
    - 无密钥时一律剥除占位头及宿主机注入的 ``Authorization`` 头。
    """
    if cleaned_key:
        if "authorization" in request.headers:
            request.headers["Authorization"] = f"Bearer {cleaned_key}"
    else:
        request.headers.pop("authorization", None)


def _make_auth_header_hook(cleaned_key: str):
    async def _enforce_auth_header(request: httpx2.Request) -> None:
        enforce_openai_auth_header(request, cleaned_key=cleaned_key)

    return _enforce_auth_header


def create_openai_client(
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    timeout: httpx2.Timeout | None = None,
    transport_layer: TransportLayer | None = None,
) -> AsyncOpenAI:
    """创建 AsyncOpenAI 客户端，统一处理 api_key、base_url 与重试关闭。

    ``openai`` SDK 默认 ``max_retries=2``（共 3 次尝试），会在 ``408``/``409``/``429``/``5xx``
    与超时上隐式重试。本工厂一律显式设为 ``max_retries=0``，确保生成调用只在共享提交执行器
    （``submit_sdk``）或文本流式运行时保留唯一一层重试。

    ``base_url`` 与 ``api_key`` 的唯一来源均是 DB 配置：
    - ``base_url`` 为空（None/空白）时显式回填官方端点，断掉 ``OPENAI_BASE_URL`` 回落路径；
    - ``api_key`` 为空（None/空白，如本地免鉴权自托管网关）时填入非空占位值阻断 SDK 回落读取
      ``OPENAI_API_KEY``，并在底层 httpx2 请求钩子中剥除 ``Authorization`` 头；
    - 有密钥时同样在请求钩子中固定写入所选凭证，防止宿主机 ``OPENAI_CUSTOM_HEADERS`` 覆盖。
    ``transport_layer`` 叠在 SDK 默认客户端之上。
    """
    cleaned_key = (api_key or "").strip()
    effective_base = (base_url or "").strip() or OFFICIAL_OPENAI_BASE_URL
    base_client = DefaultAsyncHttpxClient(
        verify=default_ssl_context(),
        event_hooks={"request": [_make_auth_header_hook(cleaned_key)]},
    )
    kwargs: dict = {
        "base_url": effective_base,
        "max_retries": 0,
        "api_key": cleaned_key or "no-key",
        "http_client": layer_async_client(base_client, transport_layer) if transport_layer is not None else base_client,
    }
    if timeout is not None:
        kwargs["timeout"] = timeout
    return AsyncOpenAI(**kwargs)
