"""通用重试装饰器，带指数退避和随机抖动。

不依赖任何特定供应商 SDK，可被所有后端复用。
各供应商可通过 retryable_errors 参数注入自己的可重试异常类型，
或通过 retry_if 谓词实现精细化的条件重试。
继承 NonRetryableError 的异常类型始终不重试，不受消息文本模式匹配影响。
"""

from __future__ import annotations

import asyncio
import email.utils
import functools
import logging
import math
import random
import time
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Protocol

from lib.infra.logging_utils import redact_diagnostic_text

logger = logging.getLogger(__name__)

BASE_RETRYABLE_ERRORS: tuple[type[Exception], ...] = (
    ConnectionError,
    TimeoutError,
)


class NonRetryableError(RuntimeError):
    """标记基类：命中此类型的异常始终不重试。

    should_retry 的字符串模式匹配（RETRYABLE_STATUS_PATTERNS）按子串比对，若异常消息
    恰好携带一个数值型细节（如 token 数、行号）而其十进制文本包含 "429"/"500" 等子串，
    会被误判为瞬态错误进而重试——重发同一份必然复现同一错误的请求没有意义。需要绝对不
    可重试语义的异常类型应继承本类，在模式匹配之前短路。
    """


RETRYABLE_STATUS_PATTERNS = (
    "429",
    "resource_exhausted",
    "500",
    "502",
    "503",
    "504",
    "internalservererror",
    "internal server error",
    "serviceunavailable",
    "service unavailable",
    "bad gateway",
    "gateway timeout",
    "timed out",
    "timeout",
)

DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BACKOFF_SECONDS: tuple[int, ...] = (2, 4, 8)
DEFAULT_RETRY_AFTER_MAX_SECONDS = 60.0


def retry_after_seconds(
    exc: Exception,
    *,
    max_seconds: float = DEFAULT_RETRY_AFTER_MAX_SECONDS,
    now: datetime | None = None,
) -> float | None:
    """从 HTTP / SDK 异常响应头读取 ``Retry-After`` 等待秒数，无效或超出上限时返回 ``None``。

    支持非负秒数（整数或小数）与未来的 HTTP-date；过去时间、不可解析文本或超过 ``max_seconds``
    时返回 ``None``，交调用方回落到指数退避。
    """
    response = getattr(exc, "response", None)
    inner = getattr(response, "_response", response)
    headers = getattr(inner, "headers", None)
    if headers is None:
        return None
    raw = headers.get("Retry-After")
    if raw is None:
        raw = headers.get("retry-after")
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            retry_at = email.utils.parsedate_to_datetime(text)
        except (TypeError, ValueError, OverflowError):
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
        current = now if now is not None else datetime.now(UTC)
        delta = (retry_at - current).total_seconds()
        return delta if 0 <= delta <= max_seconds else None
    return seconds if math.isfinite(seconds) and 0 <= seconds <= max_seconds else None


class AsyncClock(Protocol):
    """异步等待与单调计时的显式 seam。"""

    def monotonic(self) -> float: ...

    async def sleep(self, delay: float) -> None: ...


class SystemClock:
    """生产默认时钟。"""

    def monotonic(self) -> float:
        return time.monotonic()

    async def sleep(self, delay: float) -> None:
        await asyncio.sleep(delay)


_SYSTEM_CLOCK = SystemClock()

_bound_clock: ContextVar[AsyncClock | None] = ContextVar("lib_infra_retry_bound_clock", default=None)


def resolve_clock(clock: AsyncClock | None) -> AsyncClock:
    """等待方取用的时钟：显式参数优先，其次是当前上下文绑定的时钟，最后是系统时钟。"""
    if clock is not None:
        return clock
    bound = _bound_clock.get()
    return bound if bound is not None else _SYSTEM_CLOCK


@contextmanager
def bind_clock(clock: AsyncClock) -> Generator[None]:
    """在当前上下文内把未显式传 ``clock`` 的重试与轮询等待改走 ``clock``。

    适用于等待方深埋在调用链里、``clock`` 参数无法逐层传到的场景。绑定只对当前上下文和在
    绑定期间派生的任务生效，退出时恢复原值；不改动 ``time`` / ``asyncio`` 等模块级状态。
    """
    token = _bound_clock.set(clock)
    try:
        yield
    finally:
        _bound_clock.reset(token)


def should_retry(exc: Exception, retryable_errors: tuple[type[Exception], ...]) -> bool:
    """判断异常是否应当重试。"""
    if isinstance(exc, NonRetryableError):
        return False
    if isinstance(exc, retryable_errors):
        return True
    error_lower = str(exc).lower()
    return any(pattern in error_lower for pattern in RETRYABLE_STATUS_PATTERNS)


def with_retry_async(
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    backoff_seconds: tuple[int, ...] = DEFAULT_BACKOFF_SECONDS,
    retryable_errors: tuple[type[Exception], ...] = BASE_RETRYABLE_ERRORS,
    retry_if: Callable[[Exception], bool] | None = None,
    clock: AsyncClock | None = None,
    jitter: Callable[[float, float], float] | None = None,
):
    """异步函数重试装饰器兼容壳，等待逻辑委托给 ``retry_async``。

    等价的显式入口是 ``retry_async(operation, clock=..., jitter=...)``：装饰器在定义期就绑死
    clock 与 jitter，调用方无法按调用现场替换，显式入口没有这一限制。

    当指定 retry_if 时，用该谓词替代默认的 should_retry 进行重试判定，
    允许调用方精确控制哪些异常应当重试（如仅重试特定 HTTP 状态码）。
    """

    predicate = retry_if if retry_if is not None else lambda e: should_retry(e, retryable_errors)

    def decorator(func):
        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            if max_attempts <= 0:
                raise RuntimeError(f"with_retry_async: max_attempts={max_attempts}，未执行任何尝试")
            return await retry_async(
                lambda: func(*args, **kwargs),
                max_attempts=max_attempts,
                backoff_seconds=backoff_seconds,
                retry_if=predicate,
                clock=clock,
                jitter=jitter,
            )

        return wrapper

    return decorator


async def retry_async[T](
    operation: Callable[[], Awaitable[T]],
    *,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    backoff_seconds: tuple[int, ...] = DEFAULT_BACKOFF_SECONDS,
    retryable_errors: tuple[type[Exception], ...] = BASE_RETRYABLE_ERRORS,
    retry_if: Callable[[Exception], bool] | None = None,
    log_error_detail: bool = True,
    clock: AsyncClock | None = None,
    jitter: Callable[[float, float], float] | None = None,
) -> T:
    """执行可重试异步操作，允许显式注入时钟与随机抖动。

    未传 ``clock`` 时按 ``resolve_clock`` 取当前上下文绑定的时钟，缺省为系统时钟。
    响应头带有效 ``Retry-After`` 时优先遵守。
    """
    active_clock = resolve_clock(clock)
    predicate = retry_if if retry_if is not None else lambda e: should_retry(e, retryable_errors)

    for attempt in range(max_attempts):
        try:
            return await operation()
        except Exception as exc:
            is_last = attempt >= max_attempts - 1
            if is_last or isinstance(exc, NonRetryableError) or not predicate(exc):
                raise
            retry_after = retry_after_seconds(exc)
            wait_time = (
                retry_after if retry_after is not None else _compute_wait(attempt, backoff_seconds, jitter=jitter)
            )
            if log_error_detail:
                logger.warning("API 调用异常: %s - %s", type(exc).__name__, redact_diagnostic_text(exc)[:200])
            else:
                logger.warning("API 调用异常: %s", type(exc).__name__)
            logger.warning("重试 %d/%d, %.1f 秒后...", attempt + 1, max_attempts - 1, wait_time)
            await active_clock.sleep(wait_time)

    raise RuntimeError(f"retry_async: max_attempts={max_attempts}，未执行任何尝试")


def _compute_wait(
    attempt: int,
    backoff_seconds: tuple[int, ...],
    *,
    jitter: Callable[[float, float], float] | None = None,
) -> float:
    """计算第 attempt 次重试的等待时间（含随机抖动）。"""
    backoff_idx = min(attempt, len(backoff_seconds) - 1)
    uniform = jitter if jitter is not None else random.uniform
    return backoff_seconds[backoff_idx] + uniform(0, 2)
