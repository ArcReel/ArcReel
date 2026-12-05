"""协议边界共享的上游探测与模型发现客户端构造。

供连通性探针（``lib.backends.connectivity``）、内置模型发现（``lib.catalog.builtin_discovery``）
与自定义供应商发现（``lib.custom_provider.discovery``）共同复用：
- 统一基础地址归一化与格式校验；
- 显式传入默认官方地址，隔离宿主机 ``OPENAI_BASE_URL`` / ``OPENAI_API_KEY`` / ``GOOGLE_GENAI_USE_VERTEXAI`` 等环境变量；
- 统一凭证加载、显式超时、关闭 SDK 隐式重试（``max_retries=0`` / ``retry_options={"attempts": 1}``）与退出清理。
"""

from __future__ import annotations

import json
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlparse

import httpx

from lib.backends.agnes_shared import agnes_base_url
from lib.backends.ark_shared import ark_base_url, create_ark_client
from lib.backends.dashscope_shared import dashscope_text_base_url
from lib.backends.gemini_shared import VERTEX_SCOPES
from lib.backends.minimax_shared import minimax_text_base_url
from lib.backends.openai_shared import enforce_openai_auth_header
from lib.config.url_utils import (
    OFFICIAL_OPENAI_BASE_URL,
    ensure_google_base_url,
    ensure_openai_base_url,
)

if TYPE_CHECKING:
    from google import genai
    from openai import OpenAI

DEFAULT_PROBE_TIMEOUT_SECONDS = 15.0
DEFAULT_DISCOVERY_TIMEOUT_SECONDS = 30.0

XAI_OPENAI_BASE_URL = "https://api.x.ai/v1"
OFFICIAL_GOOGLE_AISTUDIO_BASE_URL = "https://generativelanguage.googleapis.com/"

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
    parsed = urlparse(cleaned)
    try:
        host = parsed.hostname
        _ = parsed.port
        httpx.URL(cleaned)
    except (ValueError, httpx.InvalidURL) as exc:
        raise ProbeConfigError("connectivity_error_invalid_endpoint", error_code="invalid_endpoint") from exc
    if parsed.scheme not in ("http", "https") or not host:
        raise ProbeConfigError("connectivity_error_invalid_endpoint", error_code="invalid_endpoint")
    return cleaned


def resolve_builtin_openai_base_url(provider_id: str, configured: str | None) -> str:
    """解析预置 OpenAI 兼容供应商的基础地址；始终返回显式地址以隔离 ``OPENAI_BASE_URL``。"""
    match provider_id:
        case "grok":
            candidate = XAI_OPENAI_BASE_URL
        case "dashscope":
            candidate = dashscope_text_base_url(configured)
        case "minimax":
            candidate = minimax_text_base_url(configured)
        case "agnes":
            candidate = agnes_base_url(configured)
        case _:
            candidate = (configured or "").strip().rstrip("/") or OFFICIAL_OPENAI_BASE_URL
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

    key = (api_key or "").strip()
    if require_api_key and not key:
        raise ProbeConfigError("missing_credentials")
    effective_base = (
        resolve_custom_openai_base_url(base_url)
        if normalize_v1
        else validate_probe_base_url((base_url or "").strip() or OFFICIAL_OPENAI_BASE_URL)
    )
    effective_key = key or "no-key"

    def _enforce_auth_header(request: httpx.Request) -> None:
        enforce_openai_auth_header(request, cleaned_key=key)

    with (
        httpx.Client(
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
    from google.oauth2 import service_account

    path_str = (credentials_path or "").strip()
    if not path_str or not Path(path_str).is_file():
        raise ProbeConfigError("file_not_found", path=path_str)
    try:
        with open(path_str, encoding="utf-8") as f:
            creds_data = json.load(f)
    except (OSError, ValueError) as exc:
        raise ProbeConfigError("vertex_json_invalid") from exc
    if not isinstance(creds_data, dict):
        raise ProbeConfigError("vertex_json_invalid")
    project_id = creds_data.get("project_id")
    if not isinstance(project_id, str) or not project_id.strip():
        raise ProbeConfigError("vertex_json_missing_project_id")
    try:
        credentials = service_account.Credentials.from_service_account_file(path_str, scopes=VERTEX_SCOPES)
    except (OSError, ValueError, KeyError) as exc:
        raise ProbeConfigError("vertex_json_invalid") from exc
    return project_id.strip(), credentials


def _genai_timeout_ms(timeout: float) -> int:
    return max(1, int(timeout * 1000))


@contextmanager
def open_google_aistudio_probe_client(
    *,
    api_key: str | None,
    base_url: str | None = None,
    timeout: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
    require_api_key: bool = True,
    require_base_url: bool = False,
) -> Generator[genai.Client]:
    """构造同步 Google AI Studio ``genai.Client``：隔离 Vertex/Base URL 环境变量、禁用重试、自动关闭。"""
    from google import genai

    key = (api_key or "").strip()
    if require_api_key and not key:
        raise ProbeConfigError("missing_credentials")
    effective_base = resolve_google_aistudio_base_url(base_url, require_explicit=require_base_url)
    http_options: genai.types.HttpOptionsDict = {
        "base_url": effective_base,
        "timeout": _genai_timeout_ms(timeout),
        "retry_options": {"attempts": 1},
    }
    with genai.Client(
        vertexai=False,
        api_key=key or "no-key",
        http_options=http_options,
    ) as client:
        yield client


def resolve_google_vertex_base_url(location: str) -> str:
    if location == "global":
        return "https://aiplatform.googleapis.com/"
    return f"https://{location}-aiplatform.googleapis.com/"


@contextmanager
def open_google_vertex_probe_client(
    *,
    credentials_path: str | None = None,
    project_id: str | None = None,
    credentials: Any | None = None,
    location: str = "global",
    timeout: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
) -> Generator[genai.Client]:
    """构造同步 Google Vertex AI ``genai.Client``：支持区域参数与复用已加载凭证（供多区域发现复用）。"""
    from google import genai

    resolved_project = project_id
    resolved_credentials = credentials
    if resolved_credentials is None or not resolved_project:
        resolved_project, resolved_credentials = load_vertex_probe_credentials(credentials_path)
    http_options: genai.types.HttpOptionsDict = {
        "base_url": resolve_google_vertex_base_url(location),
        "timeout": _genai_timeout_ms(timeout),
        "retry_options": {"attempts": 1},
    }
    with genai.Client(
        vertexai=True,
        project=resolved_project,
        location=location,
        credentials=resolved_credentials,
        http_options=http_options,
    ) as client:
        yield client


@contextmanager
def open_ark_probe_client(
    *,
    api_key: str | None,
    base_url: str | None = None,
    timeout: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
) -> Generator[Any]:
    """构造同步火山方舟 ``Ark`` 探测客户端：显式超时、禁用重试、自动关闭。"""
    key = (api_key or "").strip()
    if not key:
        raise ProbeConfigError("missing_credentials")
    effective_base = validate_probe_base_url(ark_base_url(base_url))
    client = create_ark_client(api_key=key, base_url=effective_base, timeout=timeout)
    try:
        yield client
    finally:
        client.close()
