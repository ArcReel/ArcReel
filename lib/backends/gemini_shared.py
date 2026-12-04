"""
Gemini 共享工具模块

从 gemini_client.py 提取的非 GeminiClient 工具，供 image_backends / video_backends /
providers / media_generator 等模块复用，避免循环依赖。

包含：
- VERTEX_SCOPES — Vertex AI OAuth scopes
- RETRYABLE_ERRORS — Gemini 专用可重试错误类型（扩展自 BASE_RETRYABLE_ERRORS）
- RateLimiter — 多模型滑动窗口限流器
- _rate_limiter_limits_from_env / get_shared_rate_limiter / refresh_shared_rate_limiter
- with_retry_async — 从 lib.infra.retry re-export 的通用重试装饰器
- gemini_http_options — AI Studio 客户端的 http_options（base_url 与 transport 注入）
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from typing import TYPE_CHECKING, Any, cast

import httpx

from lib.backends.transport_layer import TransportLayer, layer_async_client, layer_sync_client
from lib.infra.retry import BASE_RETRYABLE_ERRORS, with_retry_async

if TYPE_CHECKING:
    from google.genai.types import HttpOptions, HttpOptionsDict

__all__ = [
    "BASE_RETRYABLE_ERRORS",
    "GEMINI_DEFAULT_IMAGE_MODEL",
    "GEMINI_DEFAULT_VIDEO_MODEL",
    "RETRYABLE_ERRORS",
    "VERTEX_SCOPES",
    "RateLimiter",
    "get_shared_rate_limiter",
    "refresh_shared_rate_limiter",
    "with_retry_async",
]

logger = logging.getLogger(__name__)

VERTEX_SCOPES = [
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/generative-language",
]

RETRYABLE_ERRORS: tuple[type[Exception], ...] = BASE_RETRYABLE_ERRORS
GEMINI_TRANSPORT_ERRORS: tuple[type[Exception], ...] = ()

try:
    from google import genai

    RETRYABLE_ERRORS = (
        *RETRYABLE_ERRORS,
        genai.errors.ClientError,
        genai.errors.ServerError,
    )
except ImportError:
    logger.debug("google.genai 未安装，跳过对应可重试错误，沿用基础集合")

try:
    from google.auth import exceptions as _google_auth_exceptions

    GEMINI_TRANSPORT_ERRORS = (_google_auth_exceptions.TransportError,)
except ImportError:
    logger.debug("google.auth 未安装，跳过对应传输异常类型")


class RateLimiter:
    """
    多模型滑动窗口限流器
    """

    def __init__(self, limits_dict: dict[str, int] | None = None, *, request_gap: float = 3.1):
        """
        Args:
            limits_dict: {model_name: rpm} 字典。例如 {"gemini-3-pro-image": 20}
            request_gap: 最小请求间隔（秒），默认 3.1
        """
        self.limits = limits_dict or {}
        self.request_gap = request_gap
        self.request_logs: dict[str, deque] = {}
        self.lock = threading.Lock()

    def acquire(self, model_name: str):
        """
        阻塞直到获得令牌
        """
        if model_name not in self.limits:
            return

        limit = self.limits[model_name]
        if limit <= 0:
            return

        with self.lock:
            if model_name not in self.request_logs:
                self.request_logs[model_name] = deque()

            log = self.request_logs[model_name]

            while True:
                now = time.time()

                while log and now - log[0] > 60:
                    log.popleft()

                min_gap = self.request_gap
                if log:
                    last_request = log[-1]
                    gap = time.time() - last_request
                    if gap < min_gap:
                        time.sleep(min_gap - gap)
                        continue

                if len(log) < limit:
                    log.append(time.time())
                    return

                wait_time = 60 - (now - log[0]) + 0.1
                if wait_time > 0:
                    time.sleep(wait_time)

    async def acquire_async(self, model_name: str):
        """
        异步阻塞直到获得令牌
        """
        if model_name not in self.limits:
            return

        limit = self.limits[model_name]
        if limit <= 0:
            return

        while True:
            with self.lock:
                now = time.time()

                if model_name not in self.request_logs:
                    self.request_logs[model_name] = deque()

                log = self.request_logs[model_name]

                while log and now - log[0] > 60:
                    log.popleft()

                min_gap = self.request_gap
                wait_needed = 0
                if log:
                    last_request = log[-1]
                    gap = now - last_request
                    if gap < min_gap:
                        wait_needed = min_gap - gap

                if len(log) >= limit:
                    wait_needed = max(wait_needed, 60 - (now - log[0]) + 0.1)

                if wait_needed == 0 and len(log) < limit:
                    log.append(now)
                    return

            if wait_needed > 0:
                await asyncio.sleep(wait_needed)
            else:
                await asyncio.sleep(0.1)


GEMINI_DEFAULT_IMAGE_MODEL = "gemini-nano-banana-2.1"
GEMINI_DEFAULT_VIDEO_MODEL = "veo-3.1-fast-generate-001"


def resolve_gemini_api_key(api_key: str | None = None) -> str:
    if api_key is None or not api_key.strip():
        raise ValueError("请到系统配置页填写 Gemini API Key")
    return api_key.strip()


def gemini_http_options(
    base_url: str | None,
    transport_layer: TransportLayer | None,
    *,
    disable_retries: bool = False,
) -> HttpOptions | HttpOptionsDict | None:
    """AI Studio 客户端的 http_options；未注入时只带非空的 ``base_url`` 与可选的重试收口配置。

    注入的 ``transport_layer`` 叠在同步与异步两条 httpx 通道上。异步通道必须显式交给 SDK：未传
    ``httpx_async_client`` 时，装有 aiohttp 的环境里异步请求走 aiohttp，注入层看不到。SDK 不关闭外部传入的客户端。
    ``disable_retries=True`` 时显式传入 ``retry_options={"attempts": 1}``，同时关闭 SDK 的 tenacity 重试与
    aiohttp 通道在 ``ServerDisconnectedError`` / ``ClientOSError`` 上的隐式二次重试。
    """
    if transport_layer is None:
        options: dict[str, Any] = {}
        if base_url:
            options["base_url"] = base_url
        if disable_retries:
            options["retry_options"] = {"attempts": 1}
        return cast("HttpOptionsDict", options) if options else None
    from google.genai.types import HttpOptions, HttpRetryOptions

    return HttpOptions(
        base_url=base_url or None,
        retry_options=HttpRetryOptions(attempts=1) if disable_retries else None,
        httpx_client=layer_sync_client(httpx.Client(follow_redirects=True), transport_layer),
        httpx_async_client=layer_async_client(httpx.AsyncClient(follow_redirects=True), transport_layer),
    )


_shared_rate_limiter: RateLimiter | None = None
_shared_rate_limiter_lock = threading.Lock()


def _rate_limiter_limits_from_env(
    *,
    image_rpm: int | None = None,
    video_rpm: int | None = None,
    image_model: str | None = None,
    video_model: str | None = None,
) -> dict[str, int]:
    if image_rpm is None:
        image_rpm = 15
    if video_rpm is None:
        video_rpm = 10
    image_models = (GEMINI_DEFAULT_IMAGE_MODEL, "gemini-3.1-flash-image") if image_model is None else (image_model,)
    if video_model is None:
        video_model = GEMINI_DEFAULT_VIDEO_MODEL

    limits: dict[str, int] = {}
    if image_rpm > 0:
        limits.update(dict.fromkeys(image_models, image_rpm))
    if video_rpm > 0:
        limits[video_model] = video_rpm
    return limits


def get_shared_rate_limiter(
    *,
    image_rpm: int | None = None,
    video_rpm: int | None = None,
    image_model: str | None = None,
    video_model: str | None = None,
    request_gap: float | None = None,
) -> RateLimiter:
    """
    获取进程内共享的 RateLimiter

    首次调用时根据参数或环境变量创建实例，后续调用返回同一实例。

    - image_rpm / video_rpm：每分钟请求数限制（None 时从环境变量读取）
    - request_gap：最小请求间隔（None 时从环境变量 GEMINI_REQUEST_GAP 读取，默认 3.1）
    """
    global _shared_rate_limiter
    with _shared_rate_limiter_lock:
        if _shared_rate_limiter is not None:
            return _shared_rate_limiter

        limits = _rate_limiter_limits_from_env(
            image_rpm=image_rpm,
            video_rpm=video_rpm,
            image_model=image_model,
            video_model=video_model,
        )
        if request_gap is None:
            request_gap = 3.1
        _shared_rate_limiter = RateLimiter(limits, request_gap=request_gap)
        return _shared_rate_limiter


def refresh_shared_rate_limiter(
    *,
    image_rpm: int | None = None,
    video_rpm: int | None = None,
    image_model: str | None = None,
    video_model: str | None = None,
    request_gap: float | None = None,
) -> RateLimiter:
    """
    Refresh the process-wide shared RateLimiter in-place.

    Updates model keys and request_gap. Parameters default to env vars when None.
    """
    limiter = get_shared_rate_limiter()
    new_limits = _rate_limiter_limits_from_env(
        image_rpm=image_rpm,
        video_rpm=video_rpm,
        image_model=image_model,
        video_model=video_model,
    )

    with limiter.lock:
        limiter.limits = new_limits
        if request_gap is not None:
            limiter.request_gap = request_gap

    return limiter
