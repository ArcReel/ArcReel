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
"""

import asyncio
import json as json_module
import logging
import os
import threading
import time
from collections import deque
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx2

from lib.backends.transport_layer import TransportLayer, layer_async_client, layer_sync_client
from lib.config.system_config import resolve_vertex_credentials_path
from lib.config.url_utils import normalize_base_url
from lib.infra.httpx_shared import default_ssl_context
from lib.infra.retry import BASE_RETRYABLE_ERRORS

if TYPE_CHECKING:
    from google import genai
    from google.genai.types import HttpOptions, HttpOptionsDict

__all__ = [
    "BASE_RETRYABLE_ERRORS",
    "GEMINI_DEFAULT_IMAGE_MODEL",
    "GEMINI_DEFAULT_VIDEO_MODEL",
    "OFFICIAL_GOOGLE_AISTUDIO_BASE_URL",
    "RETRYABLE_ERRORS",
    "VERTEX_SCOPES",
    "RateLimiter",
    "VertexCredentialsError",
    "aclose_gemini_client",
    "create_gemini_client",
    "gemini_http_options",
    "get_shared_rate_limiter",
    "load_vertex_credentials",
    "refresh_shared_rate_limiter",
    "resolve_google_vertex_base_url",
]

logger = logging.getLogger(__name__)

OFFICIAL_GOOGLE_AISTUDIO_BASE_URL = "https://generativelanguage.googleapis.com/"

VERTEX_SCOPES = [
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/generative-language",
]

GEMINI_TRANSPORT_ERRORS: tuple[type[Exception], ...] = ()

if TYPE_CHECKING:
    RETRYABLE_ERRORS: tuple[type[Exception], ...]


def __getattr__(name: str) -> tuple[type[Exception], ...]:
    # Preserve the public error tuple without loading the SDK for rate limiting or config.
    if name != "RETRYABLE_ERRORS":
        raise AttributeError(name)
    try:
        from google.genai.errors import ClientError, ServerError
    except ImportError:
        return BASE_RETRYABLE_ERRORS
    return (*BASE_RETRYABLE_ERRORS, ClientError, ServerError)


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


class VertexCredentialsError(ValueError):
    """Vertex AI 服务账号凭证缺失或格式无效，携带 i18n 文案键供探测层复用。"""

    def __init__(self, code: str, message: str, **params: object) -> None:
        super().__init__(message)
        self.code = code
        self.params: dict[str, object] = params


def resolve_google_vertex_base_url(location: str = "global") -> str:
    """按区域构造 Vertex AI 官方基础地址，避免被宿主机 ``GOOGLE_VERTEX_BASE_URL`` 劫持。"""
    loc = (location or "global").strip() or "global"
    if loc == "global":
        return "https://aiplatform.googleapis.com/"
    return f"https://{loc}-aiplatform.googleapis.com/"


def load_vertex_credentials(
    credentials_path: str | None = None,
    *,
    allow_default_fallback: bool = True,
) -> tuple[str, Any]:
    """校验并加载 Vertex AI 服务账号凭证文件，返回 ``(project_id, credentials)``。"""
    from google.oauth2 import service_account

    path_str = (credentials_path or "").strip()
    if path_str:
        credentials_file: Path | None = Path(path_str)
    elif allow_default_fallback:
        credentials_file = resolve_vertex_credentials_path()
    else:
        credentials_file = None

    if credentials_file is None or not credentials_file.is_file():
        display_path = str(credentials_file) if credentials_file is not None else path_str
        raise VertexCredentialsError("file_not_found", "未找到 Vertex AI 凭证文件", path=display_path)
    try:
        with open(credentials_file, encoding="utf-8") as f:
            creds_data = json_module.load(f)
    except (OSError, ValueError) as exc:
        raise VertexCredentialsError("vertex_json_invalid", f"Vertex AI 凭证文件 {credentials_file} 格式无效") from exc
    if not isinstance(creds_data, dict):
        raise VertexCredentialsError("vertex_json_invalid", f"Vertex AI 凭证文件 {credentials_file} 格式无效")
    project_id = creds_data.get("project_id")
    if not isinstance(project_id, str) or not project_id.strip():
        raise VertexCredentialsError(
            "vertex_json_missing_project_id",
            f"凭证文件 {credentials_file} 中未找到 project_id",
        )
    try:
        credentials = service_account.Credentials.from_service_account_file(str(credentials_file), scopes=VERTEX_SCOPES)
    except (OSError, ValueError, KeyError) as exc:
        raise VertexCredentialsError("vertex_json_invalid", f"Vertex AI 凭证文件 {credentials_file} 格式无效") from exc
    return project_id.strip(), credentials


def _genai_timeout_ms(timeout: float | None) -> int | None:
    if timeout is None:
        return None
    return max(1, int(timeout * 1000))


@cache
def _cached_vertex_mtls_enabled(
    _use_client_cert: str | None,
    _context_aware_use_client_cert: str | None,
    _cert_config: str | None,
    _context_aware_config: str | None,
    _cloud_sdk_config: str | None,
    _home: str | None,
) -> bool:
    from google.auth.transport import mtls

    should_use = getattr(mtls, "should_use_client_cert", None)
    return bool(should_use()) if callable(should_use) else False


def _vertex_mtls_enabled() -> bool:
    return _cached_vertex_mtls_enabled(
        os.environ.get("GOOGLE_API_USE_CLIENT_CERTIFICATE"),
        os.environ.get("CLOUDSDK_CONTEXT_AWARE_USE_CLIENT_CERTIFICATE"),
        os.environ.get("GOOGLE_API_CERTIFICATE_CONFIG"),
        os.environ.get("CLOUDSDK_CONTEXT_AWARE_CERTIFICATE_CONFIG_FILE_PATH"),
        os.environ.get("CLOUDSDK_CONFIG"),
        os.environ.get("HOME"),
    )


def gemini_http_options(
    base_url: str | None,
    transport_layer: TransportLayer | None,
    *,
    api_version: str = "v1beta",
    timeout: float | None = None,
    httpx_async_client: httpx2.AsyncClient | None = None,
    vertexai: bool = False,
) -> HttpOptions | HttpOptionsDict:
    """构造统一关闭 SDK 内建重试的 ``http_options``（支持显式 ``base_url``、``timeout`` 与传输注入）。

    ``retry_options={"attempts": 1}`` 同时关闭 SDK 的 tenacity 重试与
    aiohttp 通道在 ``ServerDisconnectedError`` / ``ClientOSError`` 上的隐式二次重试，确保生成调用只在
    共享提交执行器（``submit_sdk``）或文本流式运行时保留唯一一层重试。

    注入的 ``transport_layer`` 叠在同步与异步两条 httpx2 通道上（timeout 设为 None，对齐 SDK 自身
    httpx2 客户端默认值，避免命中 httpx2 5 秒默认超时）。异步通道必须显式交给 SDK：未传
    ``httpx_async_client`` 时，装有 aiohttp 的环境里异步请求走 aiohttp，注入层看不到。SDK 不关闭外部传入的客户端。
    """
    timeout_ms = _genai_timeout_ms(timeout)
    use_default_ssl = not (vertexai and _vertex_mtls_enabled())
    if transport_layer is None and httpx_async_client is None:
        options: HttpOptionsDict = {"api_version": api_version, "retry_options": {"attempts": 1}}
        if use_default_ssl:
            options["client_args"] = {"verify": default_ssl_context(combine_env_ca=True)}
            options["async_client_args"] = {"verify": default_ssl_context(combine_env_ca=True)}
        if base_url:
            options["base_url"] = base_url
        if timeout_ms is not None:
            options["timeout"] = timeout_ms
        return options
    from google.genai.types import HttpOptions, HttpRetryOptions

    if httpx_async_client is not None:
        return HttpOptions(
            api_version=api_version,
            base_url=base_url or None,
            timeout=timeout_ms,
            retry_options=HttpRetryOptions(attempts=1),
            client_args={"verify": default_ssl_context(combine_env_ca=True)} if use_default_ssl else None,
            httpx_async_client=httpx_async_client,
        )
    return HttpOptions(
        api_version=api_version,
        base_url=base_url or None,
        timeout=timeout_ms,
        retry_options=HttpRetryOptions(attempts=1),
        httpx_client=layer_sync_client(
            httpx2.Client(follow_redirects=True, timeout=None, verify=default_ssl_context(combine_env_ca=True)),
            transport_layer,
        ),
        httpx_async_client=layer_async_client(
            httpx2.AsyncClient(follow_redirects=True, timeout=None, verify=default_ssl_context(combine_env_ca=True)),
            transport_layer,
        ),
    )


def create_gemini_client(
    *,
    backend_type: str = "aistudio",
    api_key: str | None = None,
    base_url: str | None = None,
    credentials_path: str | None = None,
    credentials: Any | None = None,
    project_id: str | None = None,
    location: str = "global",
    timeout: float | None = None,
    allow_empty_api_key: bool = False,
    transport_layer: TransportLayer | None = None,
    httpx_async_client: httpx2.AsyncClient | None = None,
) -> genai.Client:
    """创建 ``google.genai.Client`` 的统一工厂，支持 AI Studio 与 Vertex AI。

    统一负责：
    - AI Studio 显式传入 ``vertexai=False`` 与官方默认 ``base_url``，隔离 ``GOOGLE_GENAI_USE_VERTEXAI`` 与
      ``GOOGLE_GEMINI_BASE_URL``；
    - Vertex AI 始终按 ``location`` 构造显式区域官方 ``base_url``，隔离 ``GOOGLE_VERTEX_BASE_URL``
      （不接受外部 ``base_url`` 覆盖，确保与探针层语义完全一致）；
    - 统一关闭 SDK 内建重试（``attempts=1``）、支持显式超时与自定义 ``httpx_async_client`` / ``transport_layer``；
    - Vertex 路径未显式提供凭证时统一经 :func:`load_vertex_credentials` 加载并校验服务账号文件。
    """
    from google import genai as _genai

    mode = backend_type.strip().lower()
    if mode == "vertex":
        resolved_project = project_id
        resolved_credentials = credentials
        if resolved_credentials is None or not resolved_project:
            resolved_project, resolved_credentials = load_vertex_credentials(credentials_path)
        effective_base_url = resolve_google_vertex_base_url(location)
        client_kwargs: dict[str, Any] = {
            "vertexai": True,
            "project": resolved_project,
            "location": location,
            "credentials": resolved_credentials,
        }
    else:
        resolved_key = ((api_key or "").strip() or "no-key") if allow_empty_api_key else resolve_gemini_api_key(api_key)
        effective_base_url = normalize_base_url(base_url) or OFFICIAL_GOOGLE_AISTUDIO_BASE_URL
        client_kwargs = {"vertexai": False, "api_key": resolved_key}

    options = gemini_http_options(
        effective_base_url,
        transport_layer,
        api_version="v1beta1" if mode == "vertex" else "v1beta",
        timeout=timeout,
        httpx_async_client=httpx_async_client,
        vertexai=(mode == "vertex"),
    )
    return _genai.Client(**client_kwargs, http_options=options)


async def aclose_gemini_client(client: genai.Client) -> None:
    """关闭 ``genai.Client`` 及其通过 :func:`create_gemini_client` 注入的外部 httpx2 客户端。"""
    from contextlib import AsyncExitStack

    api_client = getattr(client, "_api_client", None)
    options = getattr(api_client, "_http_options", None)
    httpx_async = getattr(options, "httpx_async_client", None)
    httpx_sync = getattr(options, "httpx_client", None)
    async with AsyncExitStack() as stack:
        if isinstance(httpx_sync, httpx2.Client):
            stack.callback(httpx_sync.close)
        if isinstance(httpx_async, httpx2.AsyncClient):
            stack.push_async_callback(httpx_async.aclose)
        stack.callback(client.close)
        stack.push_async_callback(client.aio.aclose)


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
