"""供应商 HTTP 失败的共享异常：脱敏后的状态错误与产物取件失败。

独立于 backend 层：``lib.backends.vidu_shared`` 等 backend 之下的共享模块也要抛脱敏后的状态错误，
放在某个通道包里会把它们拖成 backend 层的下游；``lib.billing.call_failure``
（记账层的失败分类）同理——它按异常类型认出「下载失败」，而记账层在 backend 层之下。
"""

import httpx2

from lib.infra.retry import NonRetryableError


class ProviderResponseError(RuntimeError):
    """响应中的错误码只用于本地分类，不保留整个供应商响应。"""

    def __init__(self, message: str, *, body: object = None, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        error = body.get("error") if isinstance(body, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        self.provider_code = code if isinstance(code, str) else None


class ProviderTaskFailedError(ProviderResponseError):
    """上游异步任务进入失败终态。"""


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
    为 ``None``：拒绝这件事本身仍要结构化落库，否则读侧拿不到状态码与「修改输入」的后续动作。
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

    摘要有无都走这条：读侧靠异常类型认出「被拒」，据此渲染本地化文案并给出 FIX_INPUT；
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
    """提取 HTTP / SDK 状态异常携带的 HTTP 状态码（100～599）；非状态异常返回 None。"""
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
