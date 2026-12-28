"""供应商 HTTP 失败的共享异常：脱敏后的状态错误与产物取件失败。

独立于 backend 层：``lib.backends.vidu_shared`` 等 backend 之下的共享模块也要抛脱敏后的状态错误，
放在某个通道包里会把它们拖成 backend 层的下游；``lib.billing.call_failure``
（记账层的失败分类）同理——它按异常类型认出「下载失败」，而记账层在 backend 层之下。
"""

import re

import httpx2

from lib.infra.api_errors import ApiError
from lib.infra.retry import NonRetryableError

_UPSTREAM_CODE_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]{1,63}")
_MINIMAX_STATUS_CODES: dict[int, str] = {
    1002: "rate_limit_exceeded",
    1004: "authentication_error",
    1008: "insufficient_balance",
    1013: "insufficient_balance",
    1026: "content_filter",
    1027: "content_filter",
    2013: "invalid_parameter",
}


def extract_upstream_error_code(body: object) -> str | None:
    """从供应商结构化响应体或 SDK 错误对象提取有界机器错误码，绝不返回自由文本。"""
    if body is None:
        return None
    if isinstance(body, dict):
        base_resp = body.get("base_resp")
        if isinstance(base_resp, dict):
            mm_code = base_resp.get("status_code")
            if isinstance(mm_code, int) and not isinstance(mm_code, bool) and mm_code in _MINIMAX_STATUS_CODES:
                return _MINIMAX_STATUS_CODES[mm_code]
        candidates: list[object] = []
        error = body.get("error")
        if isinstance(error, dict):
            candidates.extend((error.get("code"), error.get("type"), error.get("status")))
        errors = body.get("errors")
        if isinstance(errors, list | tuple):
            for entry in errors[:5]:
                if isinstance(entry, dict):
                    candidates.extend((entry.get("code"), entry.get("type"), entry.get("status")))
        output = body.get("output")
        if isinstance(output, dict):
            candidates.extend((output.get("code"), output.get("err_code")))
        data = body.get("data")
        if isinstance(data, dict):
            candidates.extend((data.get("err_code"), data.get("error_code"), data.get("code")))
        candidates.extend(
            (
                body.get("err_code"),
                body.get("error_code"),
                body.get("code"),
                body.get("fail_reason"),
                body.get("failure_reason"),
                body.get("status_reason"),
            )
        )
        for item in candidates:
            if isinstance(item, str) and _UPSTREAM_CODE_TOKEN.fullmatch(item.strip()):
                return item.strip()
        return None

    obj_candidates: list[object] = [
        getattr(getattr(body, "error", None), "code", None),
        getattr(getattr(body, "error", None), "type", None),
        getattr(getattr(body, "error", None), "status", None),
    ]
    obj_errors = getattr(body, "errors", None)
    if isinstance(obj_errors, list | tuple):
        for entry in obj_errors[:5]:
            if isinstance(entry, dict):
                obj_candidates.extend((entry.get("code"), entry.get("type"), entry.get("status")))
            else:
                obj_candidates.extend(
                    (getattr(entry, "code", None), getattr(entry, "type", None), getattr(entry, "status", None))
                )
    obj_candidates.extend(
        (
            getattr(body, "err_code", None),
            getattr(body, "error_code", None),
            getattr(body, "code", None),
        )
    )
    for candidate in obj_candidates:
        if isinstance(candidate, str) and _UPSTREAM_CODE_TOKEN.fullmatch(candidate.strip()):
            return candidate.strip()
    return None


class ProviderResponseError(RuntimeError):
    """响应中的错误码只用于本地分类，不保留整个供应商响应。"""

    def __init__(
        self,
        message: str,
        *,
        body: object = None,
        status_code: int | None = None,
        provider_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        explicit = (
            provider_code.strip()
            if isinstance(provider_code, str) and _UPSTREAM_CODE_TOKEN.fullmatch(provider_code.strip())
            else None
        )
        self.provider_code = explicit or extract_upstream_error_code(body)


class ProviderTaskFailedError(ProviderResponseError):
    """上游异步任务进入失败终态。"""


class PollTimeoutError(TimeoutError):
    """异步轮询超出本地最大等待时间预算。"""


class InvalidProviderResponseError(ProviderResponseError):
    """供应商响应无法解析或缺少必需字段。"""


class TextWaitTimeout(NonRetryableError):
    code = "text_wait_timeout"

    def __init__(self):
        self.params: dict[str, str] = {}
        super().__init__("本地已停止等待，但供应商仍可能继续完成请求并计费。确认结果后再重试")


class ProviderRejectedError(httpx2.HTTPStatusError):
    """上游确定性 4xx 拒绝，可另带脱敏截断后的拒因摘要。

    仍是 ``httpx2.HTTPStatusError``：重试谓词与既有 ``except httpx2.HTTPStatusError`` 分支
    照常按 status_code 判定，只是多出一个 ``provider_reason`` 供落库侧单独取用——摘要是
    上游原文，与本地化文案分开存放，读侧才能把它按原文展示而不塞进译文模板。

    摘要可以缺席（响应体为空、认证类状态码不透传、字段全不认得），此时 ``provider_reason``
    为 ``None``：拒绝这件事本身仍要结构化落库，否则读侧拿不到状态码与对应的后续动作。
    """

    def __init__(
        self,
        message: str,
        *,
        request: httpx2.Request,
        response: httpx2.Response,
        provider_reason: str | None = None,
    ) -> None:
        super().__init__(message, request=request, response=response)
        self.provider_reason = provider_reason


class ArtifactDownloadError(RuntimeError):
    """供应商任务已成功、仅产物下载耗尽，可接续原任务重试取件。"""

    code = "artifact_download_failed"

    def __init__(self, *, detail: str) -> None:
        self.params = {"detail": detail}
        super().__init__(detail)


def redacted_status_error(exc: httpx2.HTTPStatusError, *, provider_reason: str | None = None) -> httpx2.HTTPStatusError:
    """同一个响应，换一条不含查询串与 userinfo 的消息。

    ``raise_for_status`` 把整条请求 URL 写进异常消息，而按 query 传凭证的通道会把 api_key
    渲染在那条 URL 里，Basic 认证式的 base_url 还会把口令留在 userinfo 段；该消息经
    ``str(exc)`` 落进 ``task.error_message``、日志与 API 响应。
    类型与 ``response`` 原样保留，重试谓词照常按 status_code 判定。

    给了非空 ``provider_reason`` 就换成 :class:`ProviderRejectedError`；摘要缺席但确实是
    一次提交被拒时，用 :func:`provider_rejected_error` 直接构造该子类。
    """
    if provider_reason:
        return provider_rejected_error(exc, provider_reason=provider_reason)
    return httpx2.HTTPStatusError(_redacted_message(exc), request=exc.request, response=exc.response)


def provider_rejected_error(exc: httpx2.HTTPStatusError, *, provider_reason: str | None) -> ProviderRejectedError:
    """确定性 4xx 的提交被拒：同一响应，换一条不含查询串与 userinfo 的消息，摘要可缺席。

    摘要有无都走这条：读侧靠异常类型认出「被拒」，据此渲染本地化文案并给出对应的后续动作；
    只按摘要有无分流会让空响应体与不透传的认证失败退回裸状态行。
    """
    return ProviderRejectedError(
        _redacted_message(exc), request=exc.request, response=exc.response, provider_reason=provider_reason
    )


def _redacted_message(exc: httpx2.HTTPStatusError) -> str:
    return f"{exc.response.status_code} response for {exc.request.url.copy_with(query=None, userinfo=b'')}"


def raise_for_status_redacted(response: httpx2.Response) -> None:
    """校验响应状态；失败时抛出不含查询串与 userinfo 的 ``HTTPStatusError``。"""
    try:
        response.raise_for_status()
    except httpx2.HTTPStatusError as exc:
        raise redacted_status_error(exc) from None


def provider_http_status_code(exc: BaseException) -> int | None:
    """提取 HTTP / SDK 状态异常携带的 HTTP 状态码（100～599）；本地领域异常与非状态异常返回 None。"""
    if isinstance(exc, ApiError) or type(exc).__module__.startswith("lib.agent."):
        return None
    if isinstance(exc, httpx2.HTTPStatusError):
        return exc.response.status_code
    response = getattr(exc, "response", None)
    if response is not None:
        inner = getattr(response, "_response", response)
        for attr in ("status_code", "status"):
            value = getattr(inner, attr, None)
            if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
                return value
    for attr in ("status_code", "code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
            return value
    return None
