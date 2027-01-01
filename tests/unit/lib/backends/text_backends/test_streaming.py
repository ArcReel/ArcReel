import asyncio

import httpx2
import pytest

from lib.backends.text_backends.base import TextGenerationRequest, TextGenerationResult
from lib.backends.text_backends.streaming import TextDelta, TextWaitTimeout, WaitLimits, execute_stream
from lib.infra.retry import bind_clock
from tests.fakes import ManualClock


@pytest.mark.parametrize(
    ("status", "limit", "expected"),
    [(408, 900, 3), (425, 900, 3), (429, 900, 3), (503, 900, 3), (503, 2, 1), (401, 900, 1)],
)
async def test_status_retries_obey_total_deadline(status, limit, expected):
    clock = ManualClock()
    calls = []
    progress = []

    async def stream(request):
        calls.append(clock.now)
        response = httpx2.Response(status, request=httpx2.Request("POST", "https://example.org"))
        response.raise_for_status()
        yield TextDelta("")

    error = TextWaitTimeout if limit == 2 else httpx2.HTTPStatusError
    with bind_clock(clock), pytest.raises(error):
        await execute_stream(
            TextGenerationRequest("q", on_progress=progress.append),
            stream,
            provider="p",
            protocol="test",
            model="m",
            limits=WaitLimits(total=limit),
        )
    assert len(calls) == expected
    assert all(t < limit for t in calls)
    assert [(p.attempt, p.max_attempts) for p in progress if p.phase == "waiting"] == [
        (attempt, 3) for attempt in range(1, expected + 1)
    ]


@pytest.mark.parametrize("kind", ["empty", "thinking", "body", "disconnect", "read", "silent"])
async def test_only_effective_deltas_extend_idle_deadline(kind):
    clock = ManualClock()
    calls = []

    async def stream(request):
        calls.append(request)
        if kind == "silent":
            await asyncio.Event().wait()
        for _ in range(3):
            clock.now += 0.5
            yield TextDelta("" if kind == "empty" else "x", thinking=kind == "thinking")
        if kind == "read":
            raise httpx2.ReadTimeout("read")
        if kind == "disconnect":
            raise httpx2.RemoteProtocolError("EOF")
        yield TextGenerationResult("body", "p", "m")

    async def run():
        return await execute_stream(
            TextGenerationRequest("q"),
            stream,
            provider="p",
            protocol="test",
            model="m",
            limits=WaitLimits(idle=0 if kind == "silent" else 1),
        )

    with bind_clock(clock):
        if kind in ("thinking", "body"):
            assert (await run()).text == "body"
        else:
            with pytest.raises(httpx2.RemoteProtocolError if kind == "disconnect" else TextWaitTimeout):
                await run()
    assert len(calls) == 1


@pytest.mark.parametrize(
    "cause",
    [
        httpx2.ConnectTimeout("connect"),
        httpx2.PoolTimeout("pool"),
        httpx2.ProxyError("proxy"),
        httpx2.ReadTimeout("read"),
    ],
)
async def test_wrapped_transport_failures_preserve_delivery_boundary(cause):
    calls = []

    async def stream(request):
        calls.append(request)
        if len(calls) == 1:
            raise RuntimeError("gateway") from cause
        yield TextGenerationResult("ok", "p", "m")

    with bind_clock(ManualClock()):
        run = execute_stream(TextGenerationRequest("q"), stream, provider="p", protocol="test", model="m")
        if isinstance(cause, httpx2.ReadTimeout):
            with pytest.raises(TextWaitTimeout):
                await run
            assert len(calls) == 1
        else:
            assert (await run).text == "ok"
            assert len(calls) == 2


@pytest.mark.parametrize("error", [httpx2.ConnectTimeout("connect"), httpx2.PoolTimeout("pool")])
async def test_exhausted_pre_delivery_timeout_does_not_raise_wait_timeout(error):
    calls = []

    async def stream(request):
        calls.append(request)
        if calls:
            raise error
        yield TextDelta("")

    with bind_clock(ManualClock()), pytest.raises(type(error)):
        await execute_stream(TextGenerationRequest("q"), stream, provider="p", protocol="test", model="m")
    assert len(calls) == 3


@pytest.mark.parametrize(("code", "expected"), [(429, 3), (503, 3), (400, 1), (True, 1)])
async def test_integer_code_status_obeys_retry_rules(code, expected):
    class CodeStatusError(Exception):
        def __init__(self, value):
            self.code = value

    calls = []

    async def stream(request):
        calls.append(request)
        if calls:
            raise CodeStatusError(code)
        yield TextDelta("")

    with bind_clock(ManualClock()), pytest.raises(CodeStatusError):
        await execute_stream(TextGenerationRequest("q"), stream, provider="p", protocol="test", model="m")
    assert len(calls) == expected


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        ([" \n", "<", '{"shot":1}'], ' \n<{"shot":1}'),
        ([" \n<thi", "nk>hidden</th", "ink> \n", '{"shot":1}'], '{"shot":1}'),
    ],
)
async def test_body_and_progress_preserve_non_reasoning_prefixes(parts, expected):
    body, progress = [], []

    async def stream(request):
        yield TextDelta("private", thinking=True)
        for part in parts:
            yield TextDelta(part)
        yield TextGenerationResult("".join(parts), "p", "m")

    async def receive(text):
        body.append(text)

    request = TextGenerationRequest("q", on_body=receive, on_progress=progress.append)
    await execute_stream(request, stream, provider="p", protocol="test", model="m")
    assert "".join(body) == expected
    assert progress[-1].characters == len(expected)


@pytest.mark.parametrize("terminal_delay", [0, 1])
async def test_idle_wait_excludes_body_commit_but_limits_terminal_event(terminal_delay):
    clock = ManualClock()
    calls, usage = [], []

    async def stream(request):
        calls.append(request)
        yield TextDelta("body")
        clock.now += terminal_delay
        yield TextGenerationResult("body", "p", "m", output_tokens=7)

    async def commit(text):
        clock.now += 2

    request = TextGenerationRequest("q", on_body=commit, on_usage=usage.append)
    with bind_clock(clock):
        run = execute_stream(request, stream, provider="p", protocol="test", model="m", limits=WaitLimits(idle=1))
        if terminal_delay:
            with pytest.raises(TextWaitTimeout):
                await run
        else:
            assert (await run).text == "body"
    assert len(calls) == 1
    assert [tokens.output_tokens for tokens in usage] == [7]
