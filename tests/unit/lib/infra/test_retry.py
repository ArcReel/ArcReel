"""lib/infra/retry.py 通用重试装饰器单元测试。"""

import asyncio
from unittest.mock import AsyncMock

import httpx2
import pytest

from lib.infra.retry import (
    NonRetryableError,
    SystemClock,
    bind_clock,
    resolve_clock,
    retry_async,
    should_retry,
    with_retry_async,
)


class _FakeClock:
    """记录退避时长的时钟 seam 替身；sleep 不真等。"""

    def __init__(self) -> None:
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return 0.0

    async def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)


def _no_jitter(_low: float, _high: float) -> float:
    return 0.0


class TestShouldRetry:
    """should_retry 判断逻辑测试。"""

    def test_non_retryable_error_short_circuits_pattern_match(self):
        """NonRetryableError 即使消息文本偶然命中瞬态模式子串，也始终不重试。

        回归场景：结构化输出截断错误的消息里嵌入任意 output_tokens 整数，若其十进制
        文本恰好包含 "500"/"429" 等子串，字符串模式匹配会误判为瞬态错误进而重试。
        """

        class _Truncated(NonRetryableError):
            pass

        exc = _Truncated("provider/model 在 output_tokens=8500 处被截断")
        assert "500" in str(exc)
        assert should_retry(exc, ()) is False


class TestWithRetryAsync:
    """with_retry_async 装饰器测试。"""

    async def test_no_retry_on_non_retryable_despite_colliding_pattern(self):
        """NonRetryableError 消息即使包含 "500" 子串也只调用一次，不重试。"""

        class _Truncated(NonRetryableError):
            pass

        mock_fn = AsyncMock(side_effect=_Truncated("output_tokens=8500 处被截断"))
        clock = _FakeClock()

        @with_retry_async(max_attempts=3, backoff_seconds=(0, 0, 0), clock=clock, jitter=_no_jitter)
        async def fn():
            return await mock_fn()

        with pytest.raises(_Truncated):
            await fn()
        assert mock_fn.call_count == 1
        assert clock.sleeps == []

    async def test_custom_retry_if_cannot_override_non_retryable(self):
        """自定义 retry_if 即便对 NonRetryableError 返回 True，wrapper 仍应短路不重试——

        这个保证须在装饰器内统一判定，不能依赖每个自定义谓词自行调用 should_retry；
        否则新增的自定义谓词若忘记处理 NonRetryableError，会破坏模块 docstring 承诺的
        "继承 NonRetryableError 的异常类型始终不重试"。
        """

        class _Truncated(NonRetryableError):
            pass

        mock_fn = AsyncMock(side_effect=_Truncated("boom"))
        clock = _FakeClock()

        @with_retry_async(
            max_attempts=3,
            backoff_seconds=(0, 0, 0),
            retry_if=lambda e: True,
            clock=clock,
            jitter=_no_jitter,
        )
        async def fn():
            return await mock_fn()

        with pytest.raises(_Truncated):
            await fn()
        assert mock_fn.call_count == 1
        assert clock.sleeps == []


class TestRetryAsync:
    async def test_respects_retry_after_header_and_falls_back_when_above_max(self):
        req = httpx2.Request("POST", "https://api.example.invalid/v1/images")
        r1 = httpx2.HTTPStatusError(
            "rate limited",
            request=req,
            response=httpx2.Response(429, headers={"Retry-After": "9"}, request=req),
        )
        r2 = httpx2.HTTPStatusError(
            "overloaded",
            request=req,
            response=httpx2.Response(503, headers={"Retry-After": "999"}, request=req),
        )
        operation = AsyncMock(side_effect=[r1, r2, "ok"])
        clock = _FakeClock()

        result = await retry_async(
            operation,
            max_attempts=3,
            backoff_seconds=(2, 4),
            retry_if=lambda _exc: True,
            clock=clock,
            jitter=_no_jitter,
        )

        assert result == "ok"
        assert clock.sleeps == [9.0, 4.0]


class TestBoundClock:
    async def test_binding_does_not_leak_into_concurrent_sibling_context(self):
        clock = _FakeClock()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def bound_holder() -> None:
            with bind_clock(clock):
                entered.set()
                await release.wait()

        holder = asyncio.create_task(bound_holder())
        await entered.wait()
        sibling_view = resolve_clock(None)
        release.set()
        await holder

        assert isinstance(sibling_view, SystemClock)
