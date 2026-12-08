"""预置与自定义供应商的统一凭证连通性探针与结构化诊断。

预置供应商与自定义供应商共用同一套结构化结果（``ConnectivityResult``）、错误码集合
（``ConnectivityErrorCode``）、只读操作标识（``ConnectivityOperation``）以及脱敏/分类逻辑：
- 所有列表型探针只拉取第一页即返回（允许空页），绝不遍历翻页；
- 上游客户端构造全部收口在 ``lib.backends.probe_clients``（显式默认地址隔离环境变量、显式超时、禁用重试、退出关闭）；
- 上游 403 明确指出被拒绝的只读操作，并与本地配置缺失/非法（``invalid_config``）区分；
- 所有错误文案均本地化且经 ``redact_diagnostic_text`` 脱敏，不透传堆栈或凭证。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

import httpx2

from lib.backends.ark_shared import ARK_TASKS_PATH, ark_auth_headers, ark_base_url
from lib.backends.artifact_download_guard import (
    ArtifactDestinationRejectedError,
    ArtifactTooLargeError,
    artifact_http_client,
    buffered_error_response,
    read_body_capped,
)
from lib.backends.gemini_shared import GEMINI_TRANSPORT_ERRORS
from lib.backends.http_status_errors import TextWaitTimeout, provider_http_status_code, raise_for_status_redacted
from lib.backends.kling_shared import (
    KLING_BASE_URL,
    KlingJWTManager,
    kling_auth_mode,
    kling_bearer_headers,
    kling_response_error,
    resolve_kling_api_key,
    resolve_kling_jwt_credentials,
)
from lib.backends.probe_clients import (
    DEFAULT_PROBE_TIMEOUT_SECONDS,
    ProbeConfigError,
    open_google_aistudio_probe_client,
    open_google_vertex_probe_client,
    open_openai_probe_client,
    openai_probe_extra_headers,
    resolve_builtin_openai_base_url,
    validate_probe_base_url,
)
from lib.backends.vidu_shared import probe_vidu_connection
from lib.config.anthropic_probe import anthropic_auth_headers
from lib.config.url_utils import (
    OFFICIAL_ANTHROPIC_BASE_URL,
    InvalidAnthropicBaseUrlError,
    anthropic_endpoint_url,
    validate_anthropic_base_url,
)
from lib.custom_provider.discovery_formats import is_comfyui_protocol
from lib.infra.logging_utils import redact_diagnostic_text

logger = logging.getLogger(__name__)

ConnectivityErrorCode = Literal[
    "auth_failed",
    "permission_denied",
    "rate_limited",
    "invalid_config",
    "invalid_endpoint",
    "network_error",
    "timeout",
    "unsupported",
    "unknown",
]

ConnectivityOperation = Literal[
    "list_models",
    "list_tasks",
    "query_task",
    "account_costs",
    "system_stats",
]

_COMFYUI_SYSTEM_STATS_PATH = "/system_stats"
_SUMMARY_MAX_CHARS = 200
_KLING_AUTH_CODES = frozenset({1000, 1001, 1002, 1003, 1004, 1101})
_TRACEBACK_START_RE = re.compile(r"Traceback \(most recent call last\):.*", re.DOTALL)
_FILE_FRAME_RE = re.compile(r'File "[^"]+", line \d+.*')


@dataclass(frozen=True)
class ConnectivityResult:
    """统一的连通性诊断结果，供预置与自定义供应商路由共同序列化。"""

    success: bool
    operation: ConnectivityOperation | None
    latency_ms: int | None
    error_code: ConnectivityErrorCode | None
    message: str


@dataclass(frozen=True)
class BuiltinProbeSpec:
    """单个预置供应商的只读连通性探针声明。"""

    operation: ConnectivityOperation
    probe: Callable[[Mapping[str, str], float], str | None]


class KlingProbeError(RuntimeError):
    """可灵业务码或 HTTP 失败错误；携带可选状态码与业务码供结构化归类。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        api_code: int | str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.api_code = api_code

    @property
    def is_auth_code(self) -> bool:
        if self.api_code is None:
            return False
        try:
            return int(float(self.api_code)) in _KLING_AUTH_CODES
        except (TypeError, ValueError, OverflowError):
            return False


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.perf_counter() - started) * 1000))


def safe_error_summary(exc: BaseException) -> str:
    """移除堆栈与凭据并截断为单行摘要，避免敏感信息进入公开响应。"""
    raw = str(exc) or type(exc).__name__
    cleaned = _TRACEBACK_START_RE.sub("", raw)
    cleaned = _FILE_FRAME_RE.sub("", cleaned)
    cleaned = redact_diagnostic_text(cleaned)
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        cleaned = type(exc).__name__
    if len(cleaned) > _SUMMARY_MAX_CHARS:
        return cleaned[:_SUMMARY_MAX_CHARS] + "…"
    return cleaned


_safe_error_summary = safe_error_summary


def _operation_label(operation: ConnectivityOperation | None, _t: Callable[..., str]) -> str:
    if operation is None:
        return _t("connectivity_op_unknown")
    return _t(f"connectivity_op_{operation}")


def _is_timeout_exception(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, httpx2.TimeoutException, TextWaitTimeout)):
        return True
    try:
        from openai import APITimeoutError

        if isinstance(exc, APITimeoutError):
            return True
    except ImportError:
        pass
    try:
        from anthropic import APITimeoutError as AnthropicAPITimeoutError

        if isinstance(exc, AnthropicAPITimeoutError):
            return True
    except ImportError:
        pass
    return _grpc_status_name(exc) == "DEADLINE_EXCEEDED"


def _is_network_exception(exc: BaseException) -> bool:
    if isinstance(exc, (httpx2.NetworkError, httpx2.ProtocolError, ConnectionError, OSError)):
        return True
    if GEMINI_TRANSPORT_ERRORS and isinstance(exc, GEMINI_TRANSPORT_ERRORS):
        return True
    try:
        from openai import APIConnectionError

        if isinstance(exc, APIConnectionError):
            return True
    except ImportError:
        pass
    try:
        from anthropic import APIConnectionError as AnthropicAPIConnectionError

        if isinstance(exc, AnthropicAPIConnectionError):
            return True
    except ImportError:
        pass
    return _grpc_status_name(exc) == "UNAVAILABLE"


def _is_google_auth_refresh_error(exc: BaseException) -> bool:
    try:
        from google.auth.exceptions import RefreshError

        return isinstance(exc, RefreshError)
    except ImportError:
        return False


def _grpc_status_name(exc: BaseException) -> str | None:
    code_fn = getattr(exc, "code", None)
    if not callable(code_fn):
        return None
    try:
        status = code_fn()
    except Exception:
        return None
    name = getattr(status, "name", None)
    return name if isinstance(name, str) else None


def _extract_status_code(exc: BaseException) -> int | None:
    status = provider_http_status_code(exc)
    if status is not None:
        return status
    grpc_name = _grpc_status_name(exc)
    if grpc_name == "UNAUTHENTICATED":
        return 401
    if grpc_name == "PERMISSION_DENIED":
        return 403
    if grpc_name == "RESOURCE_EXHAUSTED":
        return 429
    if grpc_name == "NOT_FOUND":
        return 404
    return None


def classify_probe_exception(
    exc: BaseException,
    *,
    operation: ConnectivityOperation | None,
    _t: Callable[..., str],
) -> tuple[ConnectivityErrorCode, str]:
    """把探针异常映射为结构化错误码与脱敏后的本地化提示。"""
    op_label = _operation_label(operation, _t)

    if isinstance(exc, ProbeConfigError):
        if exc.error_code == "invalid_endpoint":
            return "invalid_endpoint", _t(exc.code, **exc.params)
        if exc.code == "file_not_found":
            return "invalid_config", _t("connectivity_error_vertex_file_missing")
        return "invalid_config", _t(exc.code, **exc.params)

    if isinstance(exc, (ArtifactDestinationRejectedError, InvalidAnthropicBaseUrlError)):
        return "invalid_endpoint", _t("connectivity_error_disallowed_endpoint")

    if isinstance(exc, (json.JSONDecodeError, ArtifactTooLargeError, UnicodeDecodeError)):
        return "invalid_endpoint", _t("connectivity_error_invalid_response")

    if isinstance(exc, ValueError):
        return "invalid_config", _t("connectivity_error_invalid_config")

    if _is_timeout_exception(exc):
        return "timeout", _t("connectivity_check_timeout")

    if _is_google_auth_refresh_error(exc):
        return "auth_failed", _t("connectivity_error_auth_failed")

    if isinstance(exc, KlingProbeError):
        if exc.status_code == 401:
            return "auth_failed", _t("connectivity_error_auth_failed")
        if exc.status_code == 403:
            return "permission_denied", _t("connectivity_error_permission_denied", operation=op_label)
        if exc.status_code == 429:
            return "rate_limited", _t("connectivity_error_rate_limited")
        if exc.status_code in (404, 405, 410):
            return "invalid_endpoint", _t(
                "connectivity_error_endpoint_not_found", status_code=exc.status_code, operation=op_label
            )
        if exc.is_auth_code:
            return "auth_failed", _t("connectivity_error_auth_failed")
        return "unknown", _t("connectivity_check_failed", err_msg=_safe_error_summary(exc))

    status = _extract_status_code(exc)
    if status == 401:
        return "auth_failed", _t("connectivity_error_auth_failed")
    if status == 403:
        return "permission_denied", _t("connectivity_error_permission_denied", operation=op_label)
    if status == 429:
        return "rate_limited", _t("connectivity_error_rate_limited")
    if status in (404, 405, 410):
        return "invalid_endpoint", _t("connectivity_error_endpoint_not_found", status_code=status, operation=op_label)

    if _is_network_exception(exc):
        return "network_error", _t("connectivity_error_network")

    return "unknown", _t("connectivity_check_failed", err_msg=_safe_error_summary(exc))


def _probe_gemini_aistudio(config: Mapping[str, str], timeout: float) -> str | None:
    with open_google_aistudio_probe_client(
        api_key=config.get("api_key"),
        base_url=config.get("base_url"),
        timeout=timeout,
    ) as client:
        pager = client.models.list()
        _ = pager.page
    return None


def _probe_gemini_vertex(config: Mapping[str, str], timeout: float) -> str | None:
    with open_google_vertex_probe_client(
        credentials_path=config.get("credentials_path"),
        location="global",
        timeout=timeout,
    ) as client:
        pager = client.models.list()
        _ = pager.page
    return None


def _probe_ark(config: Mapping[str, str], timeout: float) -> str | None:
    key = (config.get("api_key") or "").strip()
    if not key:
        raise ProbeConfigError("missing_credentials")
    base = validate_probe_base_url(ark_base_url(config.get("base_url")))
    with httpx2.Client(base_url=base, timeout=timeout, follow_redirects=True) as client:
        response = client.get(ARK_TASKS_PATH, params={"page_size": 1}, headers=ark_auth_headers(key))
        raise_for_status_redacted(response)
        if not isinstance(response.json(), dict):
            raise ProbeConfigError("connectivity_error_invalid_response", error_code="invalid_endpoint")
    return None


def _make_builtin_openai_probe(provider_id: str) -> Callable[[Mapping[str, str], float], str | None]:
    def _probe(config: Mapping[str, str], timeout: float) -> str | None:
        base_url = resolve_builtin_openai_base_url(provider_id, config.get("base_url"))
        with open_openai_probe_client(
            api_key=config.get("api_key"),
            base_url=base_url,
            timeout=timeout,
            normalize_v1=False,
            require_api_key=True,
        ) as client:
            page = client.models.list()
            _ = page.data
        return None

    return _probe


def _probe_vidu(config: Mapping[str, str], timeout: float) -> str | None:
    probe_vidu_connection(config, timeout_seconds=timeout)
    return None


def probe_kling_connection(config: Mapping[str, str], timeout: float = DEFAULT_PROBE_TIMEOUT_SECONDS) -> None:
    """通过查询账户资源包余量验证可灵凭证（``GET /account/costs``，只读免费接口）。"""
    if kling_auth_mode(config) == "bearer":
        headers = kling_bearer_headers(resolve_kling_api_key(config.get("api_key")))
    else:
        access_key, secret_key = resolve_kling_jwt_credentials(config.get("access_key"), config.get("secret_key"))
        headers = KlingJWTManager(access_key, secret_key).auth_headers()

    base_url = validate_probe_base_url((config.get("base_url") or KLING_BASE_URL).strip()).rstrip("/")
    root = base_url.removesuffix("/v1")
    now_ms = int(time.time() * 1000)
    one_day_ms = 24 * 60 * 60 * 1000
    with httpx2.Client(timeout=timeout) as client:
        resp = client.get(
            f"{root}/account/costs",
            params={"start_time": now_ms - one_day_ms, "end_time": now_ms},
            headers=headers,
        )
    if "application/json" in resp.headers.get("content-type", ""):
        try:
            payload = resp.json()
        except ValueError:
            payload = None
        if payload is not None:
            err = kling_response_error(payload)
            if err is not None:
                top_code = payload.get("code") if isinstance(payload, dict) else None
                inner = payload.get("data") if isinstance(payload, dict) else None
                inner_code = inner.get("code") if isinstance(inner, dict) else None
                api_code = top_code if top_code not in (None, 0, "0") else inner_code
                raise KlingProbeError(err, status_code=resp.status_code, api_code=api_code)
    raise_for_status_redacted(resp)


def _probe_kling(config: Mapping[str, str], timeout: float) -> str | None:
    probe_kling_connection(config, timeout=timeout)
    return None


def _probe_anthropic_sync(
    base_url: str | None, api_key: str | None, timeout: float, *, require_api_key: bool
) -> str | None:
    """只读 Anthropic ``GET /v1/models`` 探针（同步，供线程调用），401 时回退 Bearer 头。"""
    key = (api_key or "").strip()
    if require_api_key and not key:
        raise ProbeConfigError("missing_credentials")
    normalized = validate_anthropic_base_url((base_url or "").strip() or OFFICIAL_ANTHROPIC_BASE_URL)
    url = anthropic_endpoint_url(normalized, "/v1/models")
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        resp = client.get(url, headers=anthropic_auth_headers(key))
        if resp.status_code == 401 and key:
            resp = client.get(url, headers=anthropic_auth_headers(key, bearer=True))
    raise_for_status_redacted(resp)
    return None


def _make_builtin_anthropic_probe(provider_id: str) -> Callable[[Mapping[str, str], float], str | None]:
    def _probe(config: Mapping[str, str], timeout: float) -> str | None:
        from lib.config.registry import PROVIDER_REGISTRY

        meta = PROVIDER_REGISTRY.get(provider_id)
        default_url = meta.default_base_url if meta and meta.default_base_url else OFFICIAL_ANTHROPIC_BASE_URL
        return _probe_anthropic_sync(
            config.get("base_url") or default_url, config.get("api_key"), timeout, require_api_key=True
        )

    return _probe


BUILTIN_CONNECTIVITY_PROBES: dict[str, BuiltinProbeSpec] = {
    "gemini-aistudio": BuiltinProbeSpec("list_models", _probe_gemini_aistudio),
    "gemini-vertex": BuiltinProbeSpec("list_models", _probe_gemini_vertex),
    "ark": BuiltinProbeSpec("list_tasks", _probe_ark),
    "ark-agent-plan": BuiltinProbeSpec("list_tasks", _probe_ark),
    "ark-coding-plan": BuiltinProbeSpec("list_models", _make_builtin_openai_probe("ark-coding-plan")),
    "grok": BuiltinProbeSpec("list_models", _make_builtin_openai_probe("grok")),
    "openai": BuiltinProbeSpec("list_models", _make_builtin_openai_probe("openai")),
    "anthropic": BuiltinProbeSpec("list_models", _make_builtin_anthropic_probe("anthropic")),
    "deepseek": BuiltinProbeSpec("list_models", _make_builtin_openai_probe("deepseek")),
    "vidu": BuiltinProbeSpec("query_task", _probe_vidu),
    "dashscope": BuiltinProbeSpec("list_models", _make_builtin_openai_probe("dashscope")),
    "minimax": BuiltinProbeSpec("list_models", _make_builtin_openai_probe("minimax")),
    "minimax-coding-plan": BuiltinProbeSpec("list_models", _make_builtin_openai_probe("minimax-coding-plan")),
    "zhipu": BuiltinProbeSpec("list_models", _make_builtin_openai_probe("zhipu")),
    "zhipu-coding-plan": BuiltinProbeSpec("list_models", _make_builtin_openai_probe("zhipu-coding-plan")),
    "moonshot": BuiltinProbeSpec("list_models", _make_builtin_openai_probe("moonshot")),
    "kimi-code": BuiltinProbeSpec("list_models", _make_builtin_anthropic_probe("kimi-code")),
    "xiaomi": BuiltinProbeSpec("list_models", _make_builtin_openai_probe("xiaomi")),
    "xiaomi-token-plan": BuiltinProbeSpec("list_models", _make_builtin_openai_probe("xiaomi-token-plan")),
    "kling": BuiltinProbeSpec("account_costs", _probe_kling),
    "agnes": BuiltinProbeSpec("list_models", _make_builtin_openai_probe("agnes")),
}


def builtin_probe_operation(provider_id: str) -> ConnectivityOperation | None:
    spec = BUILTIN_CONNECTIVITY_PROBES.get(provider_id)
    return spec.operation if spec is not None else None


async def run_builtin_connectivity_check(
    provider_id: str,
    config: Mapping[str, str],
    _t: Callable[..., str],
    *,
    timeout_seconds: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
    probe_spec: BuiltinProbeSpec | None = None,
) -> ConnectivityResult | None:
    """执行预置供应商连通性探针；该供应商未注册探针时返回 ``None`` 由路由构造 unsupported 响应。"""
    spec = probe_spec if probe_spec is not None else BUILTIN_CONNECTIVITY_PROBES.get(provider_id)
    if spec is None:
        return None
    started = time.perf_counter()
    try:
        custom_message = await asyncio.wait_for(
            asyncio.to_thread(spec.probe, config, timeout_seconds),
            timeout=timeout_seconds,
        )
        return ConnectivityResult(
            success=True,
            operation=spec.operation,
            latency_ms=_elapsed_ms(started),
            error_code=None,
            message=custom_message or _t("connectivity_check_ok"),
        )
    except Exception as exc:
        elapsed = _elapsed_ms(started)
        error_code, message = classify_probe_exception(exc, operation=spec.operation, _t=_t)
        logger.warning(
            "连通性检查失败 [%s] op=%s code=%s elapsed_ms=%d: %s",
            provider_id,
            spec.operation,
            error_code,
            elapsed,
            _safe_error_summary(exc),
        )
        return ConnectivityResult(
            success=False,
            operation=spec.operation,
            latency_ms=None if isinstance(exc, ProbeConfigError) else elapsed,
            error_code=error_code,
            message=message,
        )


def _probe_custom_openai(base_url: str, api_key: str, timeout: float) -> str | None:
    with open_openai_probe_client(
        api_key=api_key,
        base_url=base_url,
        timeout=timeout,
        normalize_v1=True,
        require_api_key=False,
    ) as client:
        page = client.models.list(extra_headers=openai_probe_extra_headers(api_key))
        _ = page.data
    return None


def _probe_custom_google(base_url: str, api_key: str, timeout: float) -> str | None:
    with open_google_aistudio_probe_client(
        api_key=api_key,
        base_url=base_url,
        timeout=timeout,
        require_api_key=False,
        require_base_url=True,
    ) as client:
        pager = client.models.list()
        _ = pager.page
    return None


def comfyui_probe_headers(api_key: str) -> dict[str, str]:
    """ComfyUI 探针的请求头：``api_key`` 作 Bearer 裸打，留空则完全不带凭证。"""
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


_COMFYUI_SYSTEM_STATS_MAX_BYTES = 1 * 1024 * 1024


async def _probe_custom_comfyui(
    base_url: str,
    api_key: str,
    timeout_seconds: float,
    _t: Callable[..., str],
) -> str:
    url = validate_probe_base_url(base_url).rstrip("/") + _COMFYUI_SYSTEM_STATS_PATH
    async with (
        artifact_http_client(timeout=timeout_seconds) as client,
        client.stream("GET", url, headers=comfyui_probe_headers(api_key)) as resp,
    ):
        if not resp.is_success:
            raise_for_status_redacted(await buffered_error_response(resp))
        raw = await read_body_capped(resp, max_bytes=_COMFYUI_SYSTEM_STATS_MAX_BYTES)
    payload = json.loads(raw)
    system = payload.get("system") if isinstance(payload, dict) else None
    version = system.get("comfyui_version") if isinstance(system, dict) else None
    if version:
        return _t("connectivity_check_comfyui_ok", version=str(version))
    return _t("connectivity_check_comfyui_ok_unknown_version")


async def _probe_custom_anthropic(base_url: str, api_key: str, timeout_seconds: float) -> str | None:
    """自定义 Anthropic 协议只读 ``GET /v1/models`` 探针，出站地址经 ``artifact_http_client`` 校验。"""
    normalized = validate_anthropic_base_url(base_url or OFFICIAL_ANTHROPIC_BASE_URL)
    url = anthropic_endpoint_url(normalized, "/v1/models")
    key = (api_key or "").strip()
    async with artifact_http_client(timeout=timeout_seconds) as client:
        resp = await client.get(url, headers=anthropic_auth_headers(key))
        if resp.status_code == 401 and key:
            resp = await client.get(url, headers=anthropic_auth_headers(key, bearer=True))
    raise_for_status_redacted(resp)
    return None


async def run_custom_connectivity_check(
    discovery_format: str,
    base_url: str,
    api_key: str,
    _t: Callable[..., str],
    *,
    timeout_seconds: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
) -> ConnectivityResult:
    """执行自定义供应商连通性探针并返回统一结构化诊断结果。"""
    operation: ConnectivityOperation | None
    if discovery_format in ("openai", "google", "anthropic"):
        operation = "list_models"
    elif is_comfyui_protocol(discovery_format):
        operation = "system_stats"
    else:
        return ConnectivityResult(
            success=False,
            operation=None,
            latency_ms=None,
            error_code="unsupported",
            message=_t("connectivity_check_unsupported_format", discovery_format=discovery_format),
        )

    started = time.perf_counter()
    try:
        if discovery_format == "openai":
            custom_message = await asyncio.wait_for(
                asyncio.to_thread(_probe_custom_openai, base_url, api_key, timeout_seconds),
                timeout=timeout_seconds,
            )
        elif discovery_format == "google":
            custom_message = await asyncio.wait_for(
                asyncio.to_thread(_probe_custom_google, base_url, api_key, timeout_seconds),
                timeout=timeout_seconds,
            )
        elif discovery_format == "anthropic":
            custom_message = await asyncio.wait_for(
                _probe_custom_anthropic(base_url, api_key, timeout_seconds),
                timeout=timeout_seconds,
            )
        else:
            custom_message = await asyncio.wait_for(
                _probe_custom_comfyui(base_url, api_key, timeout_seconds, _t),
                timeout=timeout_seconds,
            )
        return ConnectivityResult(
            success=True,
            operation=operation,
            latency_ms=_elapsed_ms(started),
            error_code=None,
            message=custom_message or _t("connectivity_check_ok"),
        )
    except Exception as exc:
        elapsed = _elapsed_ms(started)
        error_code, message = classify_probe_exception(exc, operation=operation, _t=_t)
        logger.warning(
            "自定义供应商连通性检查失败 [%s] op=%s code=%s elapsed_ms=%d: %s",
            discovery_format,
            operation,
            error_code,
            elapsed,
            _safe_error_summary(exc),
        )
        return ConnectivityResult(
            success=False,
            operation=operation,
            latency_ms=None if isinstance(exc, ProbeConfigError) else elapsed,
            error_code=error_code,
            message=message,
        )
