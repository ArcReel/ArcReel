"""供应商调用失败的机器稳定编码（记账层）。

失败的 ``api_calls`` 行除了脱敏文本（``error_message``）还落一个机器码与一组参数：读侧据此按当前
语言渲染失败短语，切换语言后历史失败原因跟着翻译。认不出的异常只留脱敏文本，``error_code`` 与
``error_params`` 留空——读侧原样展示。

与 :mod:`lib.generation.task_failure` 的任务失败码**不共用枚举**：那一套的码要在 ``lib/i18n`` 的 errors
表里各有一条服务端译文（``FAILURE_CODE_KEYS`` 强制登记），渲染发生在任务读接口内；这里的枚举
是供应商调用的失败分类，渲染在前端。领域异常另保留自身的 code/params，不混入分类枚举。

序列化形式沿用那边的 ``[code] {json}``——机器码加一个 JSON 参数字典，参数值须是 JSON 原生值。
只是 ``api_calls`` 已有 ``error_code`` / ``error_params`` 两列，两半分列存放，不再拼成一个字符串
让读侧再解析一次。

分类依据取异常类型与其结构化属性（HTTP 状态、上游错误体的 ``code``），不做消息文本猜测。
"""

import json
import sys
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import httpx2

from lib.backends.http_status_errors import ArtifactDownloadError, TextWaitTimeout
from lib.infra.api_errors import ApiError
from lib.infra.error_params import (
    FAILURE_MESSAGE_LIMIT,
    nested_detail_slots,
    params_budget,
    shrink_json_strings,
    shrinkable_copy,
)
from lib.infra.logging_utils import redact_provider_text, sanitize_diagnostic_payload


class CallErrorCode(StrEnum):
    """失败调用的机器码取值集合（读侧按码渲染短语）。"""

    RATE_LIMITED = "rate_limited"
    CONTENT_POLICY = "content_policy"
    TIMEOUT = "timeout"
    DOWNLOAD_FAILED = "download_failed"
    INTERRUPTED = "interrupted"


CONTENT_POLICY_PROVIDER_CODES: frozenset[str] = frozenset(
    {
        "content_filter",
        "content_policy_violation",
        "moderation_blocked",
    }
)

_TIMEOUT_STATUS_CODES: frozenset[int] = frozenset({408, 504})

_RATE_LIMIT_STATUS_CODE = 429

_ARTIFACT_DOWNLOAD_FAILED_CODE = ArtifactDownloadError.code


@dataclass(frozen=True, slots=True)
class CallFailure:
    """失败调用落库的三元组：脱敏文本、机器码和参数。"""

    error_message: str
    error_code: str | None = None
    error_params: dict[str, Any] | None = None


def classify_call_failure(exc: BaseException | str) -> CallFailure:
    """把记账括号捕获的异常编码为落库三元组。

    顺序即优先级：产物下载失败先判——下载耗尽的根因常是一次超时或一个 HTTP 状态，但对用户而言
    它是「下载失败」（可重试取件），不是一次超时的生成。其余三类互不重叠，沿 ``__cause__`` 链
    逐层判断。例如，提交结果不确定且根因为读超时时，记账归类为超时。
    ``error_message`` 保留最外层的脱敏文本。未命中供应商分类时，领域异常保留
    自身的机器码与参数，供详情按当前语言渲染。

    也收失败原文：resume 补账的部分出口只拿得到一段文本而没有异常对象。分类依据全在异常的
    类型与属性上，文本没有可判的信号，因而只留脱敏文本——与认不出的异常同一结果。
    """
    if isinstance(exc, str):
        return CallFailure(redact_provider_text(exc))
    message = redact_provider_text(str(exc))
    if isinstance(exc, TextWaitTimeout):
        return CallFailure(message, exc.code, exc.params)
    if _provider_error_code(exc) == _ARTIFACT_DOWNLOAD_FAILED_CODE:
        return CallFailure(message, CallErrorCode.DOWNLOAD_FAILED, _download_params(exc))
    for candidate in _cause_chain(exc):
        classified = _classify_single(candidate)
        if classified is not None:
            code, params = classified
            return CallFailure(message, code, params)
    code = exc.key if isinstance(exc, ApiError) else getattr(exc, "code", None)
    raw_params = getattr(exc, "params", None)
    if isinstance(code, str) and isinstance(raw_params, dict):
        try:
            params = json.loads(json.dumps(raw_params, default=str, allow_nan=False))
            params = sanitize_diagnostic_payload(params, redact_text=redact_provider_text)
            budget = params_budget(code, FAILURE_MESSAGE_LIMIT)
            if len(json.dumps(params, ensure_ascii=False, sort_keys=True)) > budget:
                params = shrinkable_copy(params)
                shrinkable = [(params, key) for key, value in params.items() if isinstance(value, str)]
                shrinkable.extend(nested_detail_slots(params))
                if not shrink_json_strings(params, shrinkable, budget):
                    return CallFailure(message)
        except TypeError, ValueError, RecursionError:
            return CallFailure(message)
        return CallFailure(message, code, params)
    return CallFailure(message)


def _classify_single(exc: BaseException) -> tuple[CallErrorCode, dict[str, Any]] | None:
    status = _http_status(exc)
    if status == _RATE_LIMIT_STATUS_CODE:
        return CallErrorCode.RATE_LIMITED, _retry_after_params(exc)
    if _provider_error_code(exc) in CONTENT_POLICY_PROVIDER_CODES:
        return CallErrorCode.CONTENT_POLICY, {}
    if isinstance(exc, TimeoutError | httpx2.TimeoutException) or status in _TIMEOUT_STATUS_CODES:
        return CallErrorCode.TIMEOUT, {}
    if "openai" in sys.modules:
        from openai import APITimeoutError

        if isinstance(exc, APITimeoutError):
            return CallErrorCode.TIMEOUT, {}
    return None


def _cause_chain(exc: BaseException) -> list[BaseException]:
    """从外到内的显式因果链（``raise ... from``）；隐式的 ``__context__`` 不算。"""
    chain: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and current not in chain:
        chain.append(current)
        current = current.__cause__
    return chain


def _download_params(exc: BaseException) -> dict[str, Any]:
    """产物下载失败的参数：能问出 HTTP 状态就带上。

    下载失败异常自身只有 detail 文本，状态码在它包裹的下载异常上（``raise ... from exc``），
    沿 ``__cause__`` 链取。
    """
    status = _http_status_in_chain(exc)
    return {} if status is None else {"status": status}


def _retry_after_params(exc: BaseException) -> dict[str, Any]:
    """限流的参数：响应带整数秒 ``Retry-After`` 时带上重试等待秒数。"""
    headers = getattr(getattr(exc, "response", None), "headers", None)
    if headers is None:
        return {}
    raw = headers.get("Retry-After")
    if not isinstance(raw, str) or not raw.strip().isdigit():
        return {}
    try:
        return {"retry_after_seconds": int(raw.strip())}
    except ValueError:
        return {}


def _http_status(exc: BaseException) -> int | None:
    """异常携带的 HTTP 状态码：httpx2 系挂在 ``response`` 上，google 系挂在异常自身。"""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int):
        return status
    for attr in ("code", "status_code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _http_status_in_chain(exc: BaseException) -> int | None:
    """沿 ``__cause__`` 链找出第一个带 HTTP 状态的异常。"""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        status = _http_status(current)
        if status is not None:
            return status
        seen.add(id(current))
        current = current.__cause__
    return None


def _provider_error_code(exc: BaseException) -> str | None:
    """上游 SDK 直接暴露 code，异步任务异常用 provider_code。"""
    for attr in ("code", "provider_code"):
        code = getattr(exc, attr, None)
        if isinstance(code, str):
            return code
    return None
