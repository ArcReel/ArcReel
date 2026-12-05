"""
Gemini 共享工具模块

从 gemini_client.py 提取的非 GeminiClient 工具，供 image_backends / video_backends /
providers / media_generator 等模块复用，避免循环依赖。

包含：
- VERTEX_SCOPES — Vertex AI OAuth scopes
- RETRYABLE_ERRORS — Gemini 专用可重试错误类型（扩展自 BASE_RETRYABLE_ERRORS）
- RateLimiter — 多模型滑动窗口限流器
- _rate_limiter_limits_from_env / get_shared_rate_limiter / refresh_shared_rate_limiter
- load_vertex_credentials — Vertex 服务账号凭证加载
- gemini_http_options — 统一关闭 SDK 内建重试的 http_options（含 base_url 与 transport 注入）
- create_gemini_client — google-genai 客户端统一工厂（AI Studio 与 Vertex 共用）
- disable_gemini_interactions_retries — 关闭 Interactions 内嵌客户端重试
"""

from __future__ import annotations

import asyncio
import json as json_module
import logging
import threading
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import httpx

from lib.backends.transport_layer import TransportLayer, layer_async_client, layer_sync_client
from lib.config.system_config import resolve_vertex_credentials_path
from lib.config.url_utils import normalize_base_url
from lib.infra.retry import BASE_RETRYABLE_ERRORS

if TYPE_CHECKING:
    from google import genai
    from google.genai.types import HttpOptions, HttpOptionsDict

__all__ = [
    "BASE_RETRYABLE_ERRORS",
    "GEMINI_DEFAULT_IMAGE_MODEL",
    "GEMINI_DEFAULT_VIDEO_MODEL",
    "RETRYABLE_ERRORS",
    "VERTEX_SCOPES",
    "RateLimiter",
    "create_gemini_client",
    "disable_gemini_interactions_retries",
    "gemini_http_options",
    "get_shared_rate_limiter",
    "load_vertex_credentials",
    "refresh_shared_rate_limiter",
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


def load_vertex_credentials(credentials_path: str | None = None) -> tuple[str | None, Any]:
    """加载 Vertex AI 服务账号凭证文件，返回 ``(project_id, credentials)``。"""
    from google.oauth2 import service_account

    credentials_file = Path(credentials_path) if credentials_path else resolve_vertex_credentials_path()
    if credentials_file is None:
        raise ValueError("未找到 Vertex AI 凭证文件")
    with open(credentials_file, encoding="utf-8") as f:
        creds_data = json_module.load(f)
    project_id = creds_data.get("project_id")
    credentials = service_account.Credentials.from_service_account_file(str(credentials_file), scopes=VERTEX_SCOPES)
    return project_id, credentials


def gemini_http_options(
    base_url: str | None,
    transport_layer: TransportLayer | None,
) -> HttpOptions | HttpOptionsDict:
    """构造统一关闭 SDK 内建重试的 ``http_options``（支持可选 ``base_url`` 与 ``transport_layer``）。

    在 ``google-genai==2.34.0`` 中，``retry_options={"attempts": 1}`` 同时关闭 SDK 的 tenacity 重试与
    aiohttp 通道在 ``ServerDisconnectedError`` / ``ClientOSError`` 上的隐式二次重试，确保生成调用只在
    共享提交执行器（``submit_sdk``）或文本流式运行时保留唯一一层重试。

    注入的 ``transport_layer`` 叠在同步与异步两条 httpx 通道上（timeout 设为 None，对齐 SDK 自身
    httpx 客户端默认值，避免命中 httpx 5 秒默认超时）。异步通道必须显式交给 SDK：未传
    ``httpx_async_client`` 时，装有 aiohttp 的环境里异步请求走 aiohttp，注入层看不到。SDK 不关闭外部传入的客户端。
    """
    if transport_layer is None:
        options: dict[str, Any] = {"retry_options": {"attempts": 1}}
        if base_url:
            options["base_url"] = base_url
        return cast("HttpOptionsDict", options)
    from google.genai.types import HttpOptions, HttpRetryOptions

    return HttpOptions(
        base_url=base_url or None,
        retry_options=HttpRetryOptions(attempts=1),
        httpx_client=layer_sync_client(httpx.Client(follow_redirects=True, timeout=None), transport_layer),
        httpx_async_client=layer_async_client(httpx.AsyncClient(follow_redirects=True, timeout=None), transport_layer),
    )


def create_gemini_client(
    *,
    backend_type: str = "aistudio",
    api_key: str | None = None,
    base_url: str | None = None,
    credentials_path: str | None = None,
    credentials: Any | None = None,
    project_id: str | None = None,
    transport_layer: TransportLayer | None = None,
    http_options: HttpOptions | HttpOptionsDict | None = None,
) -> genai.Client:
    """创建 ``google.genai.Client`` 的统一工厂，支持 AI Studio 与 Vertex AI 并一律关闭 SDK 内建重试。

    AI Studio 与 Vertex 路径均经 :func:`gemini_http_options` 注入 ``attempts=1``（除非调用方传入已
    关闭重试的 ``http_options``）。Vertex 路径未显式提供 ``credentials`` 时自动加载服务账号文件。
    """
    from google import genai as _genai

    mode = backend_type.strip().lower()
    if mode == "vertex":
        resolved_project = project_id
        resolved_credentials = credentials
        if resolved_credentials is None:
            resolved_project, resolved_credentials = load_vertex_credentials(credentials_path)
        options = http_options if http_options is not None else gemini_http_options(None, None)
        return _genai.Client(
            vertexai=True,
            project=resolved_project,
            location="global",
            credentials=resolved_credentials,
            http_options=options,
        )
    resolved_key = resolve_gemini_api_key(api_key)
    effective_base_url = normalize_base_url(base_url)
    options = http_options if http_options is not None else gemini_http_options(effective_base_url, transport_layer)
    return _genai.Client(api_key=resolved_key, http_options=options)


def disable_gemini_interactions_retries(resource: Any) -> Any:
    """关闭 Google GenAI Interactions 内嵌客户端的重试并返回该资源对象。

    在 ``google-genai==2.34.0`` 中，Interactions 的内嵌客户端把 ``attempts`` 解释为额外重试次数，
    而父客户端初始化时又会把 ``0`` 改写成 ``1``；因此在资源初始化后直接将
    ``sdk_configuration.retry_config`` 置为 ``None``，确保内嵌客户端不发生任何隐式重试。
    """
    resource.sdk_configuration.retry_config = None
    return resource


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
