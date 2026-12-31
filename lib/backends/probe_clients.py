"""协议边界共享的上游探测与模型发现客户端构造。

供连通性探针（``lib.backends.connectivity``）、内置模型发现（``lib.catalog.builtin_discovery``）
与自定义供应商发现（``lib.custom_provider.discovery``）共同复用：
- 统一基础地址归一化与格式校验；
- 显式传入默认官方地址，隔离宿主机 ``OPENAI_BASE_URL`` / ``OPENAI_API_KEY`` / ``GOOGLE_GENAI_USE_VERTEXAI`` 等环境变量；
- 统一凭证加载、显式超时、关闭 SDK 隐式重试（``max_retries=0`` / ``retry_options={"attempts": 1}``）与退出清理。
"""

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlparse

import httpx2

from lib.backends.agnes_shared import agnes_base_url
from lib.backends.artifact_download_guard import DNS_RESOLVE_TIMEOUT_SECONDS, check_destination_sync
from lib.backends.breezeblue_shared import breezeblue_base_url, breezeblue_headers
from lib.backends.dashscope_shared import dashscope_text_base_url
from lib.backends.gemini_shared import (
    OFFICIAL_GOOGLE_AISTUDIO_BASE_URL,
    VertexCredentialsError,
    create_gemini_client,
    load_vertex_credentials,
)
from lib.backends.http_status_errors import raise_for_status_redacted
from lib.backends.minimax_shared import minimax_text_base_url
from lib.config.url_utils import (
    OFFICIAL_ANTHROPIC_BASE_URL,
    OFFICIAL_OPENAI_BASE_URL,
    anthropic_auth_headers,
    anthropic_endpoint_url,
    ensure_google_base_url,
    ensure_openai_base_url,
    validate_anthropic_base_url,
)
from lib.infra.httpx_shared import default_ssl_context

if TYPE_CHECKING:
    from google import genai
    from openai import OpenAI

DEFAULT_PROBE_TIMEOUT_SECONDS = 15.0
DEFAULT_DISCOVERY_TIMEOUT_SECONDS = 30.0
MAX_ANTHROPIC_MODEL_PAGES = 20

XAI_OPENAI_BASE_URL = "https://api.x.ai/v1"

ProbeConfigErrorCode = Literal["invalid_config", "invalid_endpoint"]


class ProbeConfigError(ValueError):
    """本地凭证或端点配置缺失/非法；``code`` 为 i18n 文案键，``error_code`` 供诊断归类。"""

    def __init__(
        self,
        code: str,
        *,
        error_code: ProbeConfigErrorCode = "invalid_config",
        **params: object,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.error_code: ProbeConfigErrorCode = error_code
        self.params: dict[str, object] = params


def validate_probe_base_url(raw: str | None) -> str:
    """校验探测/发现使用的基础地址为可解析的绝对 http(s) URL。"""
    cleaned = (raw or "").strip()
    if not cleaned:
        raise ProbeConfigError("connectivity_error_invalid_endpoint", error_code="invalid_endpoint")
    try:
        parsed = urlparse(cleaned)
        host = parsed.hostname
        _ = parsed.port
        httpx2.URL(cleaned)
    except (ValueError, httpx2.InvalidURL) as exc:
        raise ProbeConfigError("connectivity_error_invalid_endpoint", error_code="invalid_endpoint") from exc
    if parsed.scheme not in ("http", "https") or not host:
        raise ProbeConfigError("connectivity_error_invalid_endpoint", error_code="invalid_endpoint")
    return cleaned


def probe_breezeblue_connection(config: Mapping[str, str], timeout: float) -> None:
    key = (config.get("api_key") or "").strip()
    if not key:
        raise ProbeConfigError("missing_credentials")
    base = validate_probe_base_url(breezeblue_base_url(config.get("base_url")))
    with httpx2.Client(timeout=timeout) as client:
        response = client.get(f"{base}/models", headers=breezeblue_headers(key))
        raise_for_status_redacted(response)
        if not isinstance(response.json(), list):
            raise ProbeConfigError("connectivity_error_invalid_response", error_code="invalid_endpoint")


def resolve_builtin_openai_base_url(provider_id: str, configured: str | None) -> str:
    """解析预置 OpenAI 兼容供应商的基础地址；始终返回显式地址以隔离 ``OPENAI_BASE_URL``。"""
    from lib.config.registry import PROVIDER_REGISTRY

    match provider_id:
        case "grok":
            candidate = XAI_OPENAI_BASE_URL
        case "dashscope":
            candidate = dashscope_text_base_url(configured)
        case "minimax" | "minimax-coding-plan":
            candidate = minimax_text_base_url(configured)
        case "agnes":
            candidate = agnes_base_url(configured)
        case _:
            meta = PROVIDER_REGISTRY.get(provider_id)
            default_url = meta.default_base_url if meta and meta.default_base_url else OFFICIAL_OPENAI_BASE_URL
            candidate = (configured or "").strip().rstrip("/") or default_url
    return validate_probe_base_url(candidate)


def resolve_custom_openai_base_url(configured: str | None) -> str:
    """归一化并校验自定义 OpenAI 兼容供应商基础地址（自动补 ``/v1``）。"""
    validated = validate_probe_base_url(configured)
    return ensure_openai_base_url(validated) or validated


def resolve_google_aistudio_base_url(configured: str | None, *, require_explicit: bool = False) -> str:
    """归一化并校验 Google AI Studio 基础地址；未填且非强制自定义时显式回落官方地址。"""
    stripped = (configured or "").strip()
    if not stripped:
        if require_explicit:
            raise ProbeConfigError("connectivity_error_invalid_endpoint", error_code="invalid_endpoint")
        return OFFICIAL_GOOGLE_AISTUDIO_BASE_URL
    validated = validate_probe_base_url(stripped)
    return ensure_google_base_url(validated) or OFFICIAL_GOOGLE_AISTUDIO_BASE_URL


def next_anthropic_model_cursor(payload: Mapping[str, Any], seen: set[str]) -> str | None:
    cursor = payload.get("last_id")
    if payload.get("has_more") is not True or not isinstance(cursor, str) or not cursor.strip() or cursor in seen:
        return None
    seen.add(cursor)
    return cursor


def fetch_anthropic_models_sync(
    base_url: str | None,
    api_key: str | None,
    *,
    timeout: float,
    require_api_key: bool = True,
    after_id: str | None = None,
) -> httpx2.Response:
    key = (api_key or "").strip()
    if require_api_key and not key:
        raise ProbeConfigError("missing_credentials")
    normalized = validate_anthropic_base_url((base_url or "").strip() or OFFICIAL_ANTHROPIC_BASE_URL)
    url = anthropic_endpoint_url(normalized, "/v1/models")
    origin = httpx2.URL(url).origin
    redirects = 0
    with httpx2.Client(timeout=timeout, follow_redirects=False, verify=default_ssl_context()) as client:
        params = {"after_id": after_id} if after_id is not None else None
        request = client.build_request("GET", url, headers=anthropic_auth_headers(key), params=params)
        while True:
            check_destination_sync(request.url, resolve_timeout=min(DNS_RESOLVE_TIMEOUT_SECONDS, timeout))
            response = client.send(request)
            if response.status_code == 401 and key and "x-api-key" in request.headers:
                request = client.build_request("GET", request.url, headers=anthropic_auth_headers(key, bearer=True))
                continue
            redirect = response.next_request
            if redirect is None:
                return response
            if redirects == 5:
                raise httpx2.TooManyRedirects("Too many model-list redirects", request=request)
            if redirect.url.origin != origin:
                redirect.headers.pop("x-api-key", None)
                redirect.headers.pop("Authorization", None)
            request = redirect
            redirects += 1


def openai_probe_extra_headers(api_key: str | None) -> dict[str, Any] | None:
    """自定义供应商显式留空 API Key 时，经 ``openai.omit`` 去掉 Authorization 头。"""
    if (api_key or "").strip():
        return None
    from openai import omit

    return {"Authorization": omit}


@contextmanager
def open_openai_probe_client(
    *,
    api_key: str | None,
    base_url: str | None,
    timeout: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
    normalize_v1: bool = False,
    require_api_key: bool = True,
) -> Generator[OpenAI]:
    """构造同步 ``openai.OpenAI`` 探测/发现客户端：显式地址、显式超时、禁用重试、自动关闭。

    自定义供应商无密钥场景下传入非空占位 key 阻断 SDK 回落读取宿主机 ``OPENAI_API_KEY``，
    并配合 :func:`openai_probe_extra_headers` 去除 Authorization 请求头。
    """
    from openai import OpenAI

    from lib.backends.openai_shared import enforce_openai_auth_header

    key = (api_key or "").strip()
    if require_api_key and not key:
        raise ProbeConfigError("missing_credentials")
    effective_base = (
        resolve_custom_openai_base_url(base_url)
        if normalize_v1
        else validate_probe_base_url((base_url or "").strip() or OFFICIAL_OPENAI_BASE_URL)
    )
    effective_key = key or "no-key"

    def _enforce_auth_header(request: httpx2.Request) -> None:
        enforce_openai_auth_header(request, cleaned_key=key)

    with (
        httpx2.Client(
            timeout=timeout,
            follow_redirects=True,
            event_hooks={"request": [_enforce_auth_header]},
        ) as http_client,
        OpenAI(
            api_key=effective_key,
            base_url=effective_base,
            timeout=timeout,
            max_retries=0,
            http_client=http_client,
        ) as client,
    ):
        yield client


def load_vertex_probe_credentials(credentials_path: str | None) -> tuple[str, Any]:
    """校验并加载 Vertex AI 服务账号凭证，返回 ``(project_id, credentials)``。"""
    try:
        return load_vertex_credentials(credentials_path, allow_default_fallback=False)
    except VertexCredentialsError as exc:
        err = ProbeConfigError(exc.code)
        err.params.update(exc.params)
        raise err from exc


@contextmanager
def open_google_aistudio_probe_client(
    *,
    api_key: str | None,
    base_url: str | None = None,
    timeout: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
    require_api_key: bool = True,
    require_base_url: bool = False,
) -> Generator[genai.Client]:
    """构造同步 Google AI Studio ``genai.Client``：复用共享工厂并自动关闭。"""
    key = (api_key or "").strip()
    if require_api_key and not key:
        raise ProbeConfigError("missing_credentials")
    effective_base = resolve_google_aistudio_base_url(base_url, require_explicit=require_base_url)
    with create_gemini_client(
        backend_type="aistudio",
        api_key=key,
        base_url=effective_base,
        timeout=timeout,
        allow_empty_api_key=not require_api_key,
    ) as client:
        yield client


@contextmanager
def open_google_vertex_probe_client(
    *,
    credentials_path: str | None = None,
    project_id: str | None = None,
    credentials: Any | None = None,
    location: str = "global",
    timeout: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
) -> Generator[genai.Client]:
    """构造同步 Google Vertex AI ``genai.Client``：复用共享工厂、支持区域参数与复用已加载凭证。"""
    resolved_project = project_id
    resolved_credentials = credentials
    if resolved_credentials is None or not resolved_project:
        resolved_project, resolved_credentials = load_vertex_probe_credentials(credentials_path)
    with create_gemini_client(
        backend_type="vertex",
        project_id=resolved_project,
        credentials=resolved_credentials,
        location=location,
        timeout=timeout,
    ) as client:
        yield client
