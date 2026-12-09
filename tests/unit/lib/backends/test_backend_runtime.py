import asyncio
import itertools
import logging
from collections.abc import Iterator
from pathlib import Path

import httpx2
import pytest
from sqlalchemy.exc import OperationalError

from arcreel_market_core.video_backend_contract import (
    ProviderResponseStage,
    ResumeExpiredError,
    VideoGenerationRequest,
)
from lib.backends.artifact_download_guard import (
    ERROR_BODY_MAX_BYTES,
    VIDEO_ARTIFACT_MAX_BYTES,
    ArtifactDestinationRejectedError,
    ArtifactTooLargeError,
)
from lib.backends.backend_runtime import (
    PROVIDER_REASON_MAX_CHARS,
    download_resumable_video,
    download_video,
    extract_provider_error_message,
    first_mapping_by_paths,
    first_str_by_paths,
    is_retryable_http_status,
    persist_provider_job_id,
    poll_with_retry,
    provider_reason_summary,
    recording_poll,
    request_with_scoped_credentials,
    resume_expiry_gate,
    should_retry_download,
    should_retry_poll,
    should_retry_signed_download,
    should_retry_submit,
    stream_to_file,
    submit_post,
    submit_sdk,
    url_origin,
    with_artifact_retry,
)
from lib.backends.http_status_errors import ProviderRejectedError
from lib.backends.video_backends.agnes import AgnesVideoBackend
from lib.backends.video_backends.dashscope import DashScopeVideoBackend
from lib.billing.call_failure import CallErrorCode, classify_call_failure
from lib.generation import generation_queue
from tests.fakes import bounded_poll_clock, captured_provider_job_ids
from tests.http_capture import capture_http, only_request, request_json


class _AsyncScript:
    """Typed async callable returning scripted values or raising scripted exceptions."""

    def __init__(self, *items: object, repeat_last: bool = False) -> None:
        self._items = list(items)
        self._repeat_last = repeat_last
        self.calls = 0

    async def __call__(self, *_args: object, **_kwargs: object):
        idx = min(self.calls, len(self._items) - 1) if self._repeat_last else self.calls
        self.calls += 1
        item = self._items[idx]
        if isinstance(item, BaseException):
            raise item
        return item


class _FakeClock:
    """轮询时钟替身：sleep 只记不等，monotonic 按给定序列或固定步长推进。

    不传 times 时表按 step 无限推进——终态判定失灵的回归会在若干轮内撞上 max_wait 抛
    TimeoutError，而不是以近乎为零的真实耗时空转成挂起。
    """

    def __init__(self, times: list[float] | None = None, *, step: float = 1.0) -> None:
        self._times: Iterator[float] = iter(times) if times is not None else itertools.count(0.0, step)
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return next(self._times)

    async def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)


def _http_status_error(status_code: int, *, text: str = "boom") -> httpx2.HTTPStatusError:
    """构造真实 httpx2.HTTPStatusError；URL 故意含 "503" 子串以验证不会按字符串误判。"""
    request = httpx2.Request("GET", "https://relay.example/v2/video/generations?generation_id=task-503")
    response = httpx2.Response(status_code, request=request, text=text)
    return httpx2.HTTPStatusError(f"error '{status_code}'", request=request, response=response)


def _http_status_error_with_headers(status_code: int, headers: dict[str, str]) -> httpx2.HTTPStatusError:
    request = httpx2.Request("GET", "https://relay.example/tasks/1")
    response = httpx2.Response(status_code, request=request, headers=headers)
    return httpx2.HTTPStatusError(f"error '{status_code}'", request=request, response=response)


class TestPollWithRetry:
    """poll_with_retry 通用轮询辅助函数测试。"""

    async def test_immediate_done(self):
        poll_fn = _AsyncScript("done_result")
        result = await poll_with_retry(
            poll_fn=poll_fn,
            is_done=lambda r: r == "done_result",
            is_failed=lambda r: None,
            poll_interval=1,
            max_wait=10,
            clock=_FakeClock(),
        )
        assert result == "done_result"
        assert poll_fn.calls == 1

    async def test_polls_until_done(self):
        poll_fn = _AsyncScript("pending", "pending", "done")
        result = await poll_with_retry(
            poll_fn=poll_fn,
            is_done=lambda r: r == "done",
            is_failed=lambda r: None,
            poll_interval=1,
            max_wait=60,
            clock=_FakeClock(),
        )
        assert result == "done"
        assert poll_fn.calls == 3

    async def test_transient_error_retries(self):
        poll_fn = _AsyncScript(ConnectionError("reset"), "done")
        result = await poll_with_retry(
            poll_fn=poll_fn,
            is_done=lambda r: r == "done",
            is_failed=lambda r: None,
            poll_interval=1,
            max_wait=60,
            clock=_FakeClock(),
        )
        assert result == "done"
        assert poll_fn.calls == 2

    async def test_non_retryable_error_propagates(self):
        poll_fn = _AsyncScript(ValueError("invalid"))
        with pytest.raises(ValueError, match="invalid"):
            await poll_with_retry(
                poll_fn=poll_fn,
                is_done=lambda r: True,
                is_failed=lambda r: None,
                poll_interval=1,
                max_wait=60,
                clock=_FakeClock(),
            )
        assert poll_fn.calls == 1

    async def test_timeout_raises(self):
        poll_fn = _AsyncScript("pending", repeat_last=True)
        clock = _FakeClock([0.0, 0.0, 100.0])
        with pytest.raises(TimeoutError, match="超时"):
            await poll_with_retry(
                poll_fn=poll_fn,
                is_done=lambda r: False,
                is_failed=lambda r: None,
                poll_interval=1,
                max_wait=10,
                clock=clock,
            )
        assert clock.sleeps == [1]

    async def test_sleeps_poll_interval_on_injected_clock_between_polls(self):
        poll_fn = _AsyncScript("pending", "done")
        clock = _FakeClock([0.0, 1.0, 2.0, 3.0])
        result = await poll_with_retry(
            poll_fn=poll_fn,
            is_done=lambda r: r == "done",
            is_failed=lambda r: None,
            poll_interval=5,
            max_wait=10,
            on_progress=lambda _result, _elapsed: None,
            clock=clock,
        )
        assert result == "done"
        assert clock.sleeps == [5]

    async def test_failed_status_raises(self):
        poll_fn = _AsyncScript("failed_result")
        with pytest.raises(RuntimeError, match="任务失败"):
            await poll_with_retry(
                poll_fn=poll_fn,
                is_done=lambda r: False,
                is_failed=lambda r: "任务失败" if r == "failed_result" else None,
                poll_interval=1,
                max_wait=60,
                clock=_FakeClock(),
            )

    async def test_on_progress_called(self):
        poll_fn = _AsyncScript("pending", "done")
        progress_calls = []
        clock = _FakeClock([0.0, 1.0, 2.0, 3.0])
        result = await poll_with_retry(
            poll_fn=poll_fn,
            is_done=lambda r: r == "done",
            is_failed=lambda r: None,
            poll_interval=1,
            max_wait=60,
            on_progress=lambda r, elapsed: progress_calls.append(r),
            clock=clock,
        )
        assert result == "done"
        assert clock.sleeps == [1]
        assert progress_calls == ["pending"]

    async def test_retry_if_overrides_default_and_fails_fast(self):
        poll_fn = _AsyncScript(ConnectionError("would normally retry"))
        with pytest.raises(ConnectionError):
            await poll_with_retry(
                poll_fn=poll_fn,
                is_done=lambda r: True,
                is_failed=lambda r: None,
                poll_interval=1,
                max_wait=60,
                retry_if=lambda e: False,
                clock=_FakeClock(),
            )
        assert poll_fn.calls == 1

    async def test_retry_if_overrides_default_and_retries(self):
        poll_fn = _AsyncScript(ValueError("transient"), "done")
        result = await poll_with_retry(
            poll_fn=poll_fn,
            is_done=lambda r: r == "done",
            is_failed=lambda r: None,
            poll_interval=1,
            max_wait=60,
            retry_if=lambda e: isinstance(e, ValueError),
            clock=_FakeClock(),
        )
        assert result == "done"
        assert poll_fn.calls == 2

    async def test_ten_consecutive_retryable_failures_exhaust_budget(self):
        poll_fn = _AsyncScript(*(ConnectionError(f"failure-{n}") for n in range(1, 11)))
        clock = _FakeClock(step=0)
        with pytest.raises(RuntimeError, match="failure-10"):
            await poll_with_retry(
                poll_fn=poll_fn,
                is_done=lambda _r: False,
                is_failed=lambda _r: None,
                max_wait=3600,
                clock=clock,
            )
        assert poll_fn.calls == 10
        assert clock.sleeps == [5, 10, 20, 40, 60, 60, 60, 60, 60]

    async def test_successful_response_resets_failure_backoff(self):
        poll_fn = _AsyncScript(ConnectionError("first"), "pending", ConnectionError("second"), "done")
        clock = _FakeClock(step=0)
        result = await poll_with_retry(
            poll_fn=poll_fn,
            is_done=lambda r: r == "done",
            is_failed=lambda _r: None,
            max_wait=3600,
            clock=clock,
        )
        assert result == "done"
        assert clock.sleeps == [5, 5, 5]

    async def test_retry_after_integer_seconds_takes_precedence(self):
        poll_fn = _AsyncScript(_http_status_error_with_headers(429, {"Retry-After": "37"}), "done")
        clock = _FakeClock(step=0)
        result = await poll_with_retry(
            poll_fn=poll_fn,
            is_done=lambda r: r == "done",
            is_failed=lambda _r: None,
            max_wait=3600,
            retry_if=should_retry_poll,
            clock=clock,
        )
        assert result == "done"
        assert clock.sleeps == [37]

    @pytest.mark.parametrize("retry_after", ["61", "Wed, 21 Oct 2015 07:28:00 GMT", "invalid"])
    async def test_invalid_retry_after_falls_back_to_exponential_backoff(self, retry_after: str):
        poll_fn = _AsyncScript(_http_status_error_with_headers(429, {"Retry-After": retry_after}), "done")
        clock = _FakeClock(step=0)
        await poll_with_retry(
            poll_fn=poll_fn,
            is_done=lambda r: r == "done",
            is_failed=lambda _r: None,
            max_wait=3600,
            retry_if=should_retry_poll,
            clock=clock,
        )
        assert clock.sleeps == [5]

    async def test_backoff_base_follows_caller_poll_interval(self):
        poll_fn = _AsyncScript(ConnectionError("a"), ConnectionError("b"), "done")
        clock = _FakeClock(step=0)
        await poll_with_retry(
            poll_fn=poll_fn,
            is_done=lambda r: r == "done",
            is_failed=lambda _r: None,
            max_wait=3600,
            poll_interval=3,
            clock=clock,
        )
        assert clock.sleeps == [3, 6]

    async def test_backoff_never_sleeps_past_the_deadline(self):
        poll_fn = _AsyncScript(ConnectionError("a"), ConnectionError("b"), ConnectionError("c"))
        clock = _FakeClock([0.0, 0.0, 55.0, 60.0])
        with pytest.raises(TimeoutError, match="超时"):
            await poll_with_retry(
                poll_fn=poll_fn,
                is_done=lambda r: r == "done",
                is_failed=lambda _r: None,
                max_wait=60,
                poll_interval=5,
                clock=clock,
            )
        assert clock.sleeps == [5, 5]
        assert poll_fn.calls == 3


class TestFirstByPaths:
    def test_first_str_by_paths_walks_list_indices_missing_segments_and_priority(self):
        payload = {"data": {"videos": [{"url": "u0"}, {"url": "u1"}]}}
        assert first_str_by_paths(payload, (("data", "videos", 1, "url"),)) == "u1"
        assert first_str_by_paths({"a": 1}, (("a", "b"),)) is None
        paths = (("url",), ("data", "result_url"))
        assert first_str_by_paths({"url": "a", "data": {"result_url": "b"}}, paths) == "a"
        assert first_str_by_paths({"data": {"result_url": "b"}}, paths) == "b"
        assert first_str_by_paths({"url": "   ", "data": {"result_url": "b"}}, paths) == "b"
        assert first_str_by_paths({"foo": "bar"}, paths) is None

    def test_first_mapping_by_paths_priority(self):
        paths = (("metadata",), ("data", "metadata"))
        assert first_mapping_by_paths({"metadata": {"seed": 1}, "data": {"metadata": {"seed": 2}}}, paths) == {
            "seed": 1
        }
        assert first_mapping_by_paths({"data": {"metadata": {"seed": 2}}}, paths) == {"seed": 2}
        assert first_mapping_by_paths({"metadata": "not-a-mapping", "data": {"metadata": {"seed": 2}}}, paths) == {
            "seed": 2
        }
        assert first_mapping_by_paths({"foo": "bar"}, paths) is None


class TestExtractProviderErrorMessage:
    def test_dict_error_message(self):
        assert extract_provider_error_message({"error": {"code": 500, "message": "upstream down"}}) == "upstream down"

    def test_dict_error_name_fallback(self):
        assert extract_provider_error_message({"error": {"name": "moderation"}}) == "moderation"

    def test_blank_message_falls_back_to_name(self):
        assert extract_provider_error_message({"error": {"message": "   ", "name": "moderation"}}) == "moderation"

    def test_non_string_message_falls_back_to_name(self):
        assert (
            extract_provider_error_message({"error": {"message": {"detail": "x"}, "name": "moderation"}})
            == "moderation"
        )

    def test_string_error(self):
        assert extract_provider_error_message({"error": " boom "}) == "boom"

    def test_wrapped_error(self):
        assert extract_provider_error_message({"data": {"error": {"message": "nested"}}}) == "nested"

    def test_missing_error_is_unknown(self):
        assert extract_provider_error_message({"status": "failed"}) == "unknown"


class TestIsRetryableHttpStatus:
    """is_retryable_http_status 状态码分类。"""

    def test_transient_statuses_retry(self):
        for code in (408, 425, 429, 500, 502, 503, 504):
            assert is_retryable_http_status(code) is True
            assert is_retryable_http_status(code, retry_not_found=True) is True

    def test_deterministic_4xx_fail_fast(self):
        for code in (400, 401, 403, 405, 409, 422):
            assert is_retryable_http_status(code) is False
            assert is_retryable_http_status(code, retry_not_found=True) is False

    def test_404_depends_on_retry_not_found(self):
        assert is_retryable_http_status(404) is False
        assert is_retryable_http_status(404, retry_not_found=True) is True


class TestRetryPredicates:
    """should_retry_submit / should_retry_poll 共享重试谓词。

    submit 遵循主流 SDK 惯例：建连/传输错误、超时、408/409/429 与全部 5xx 重试，
    其余 4xx、本地协议错误与业务异常立即失败；poll 额外重试 404（默认）。
    """

    def test_deterministic_4xx_fail_fast(self):
        for code in (400, 401, 403, 422):
            err = _http_status_error(code)
            assert should_retry_submit(err) is False
            assert should_retry_poll(err) is False

    def test_404_submit_fail_fast_poll_retries(self):
        err = _http_status_error(404)
        assert should_retry_submit(err) is False
        assert should_retry_poll(err) is True

    def test_submit_retries_sdk_convention_http_statuses(self):
        for code in (408, 409, 429, 500, 502, 503, 504):
            err = _http_status_error(code)
            assert should_retry_submit(err) is True
        for code in (408, 425, 429, 500, 502, 503, 504):
            assert should_retry_poll(_http_status_error(code)) is True

    def test_submit_retries_transport_and_timeout_errors(self):
        for exc in (
            httpx2.ConnectError("refused"),
            httpx2.ConnectTimeout("connect timed out"),
            httpx2.PoolTimeout("pool exhausted"),
            httpx2.ProxyError("proxy handshake failed"),
            httpx2.ReadTimeout("read timed out"),
            httpx2.WriteTimeout("write timed out"),
            httpx2.ReadError("conn reset mid-read"),
            httpx2.WriteError("conn reset mid-write"),
            httpx2.RemoteProtocolError("server disconnected"),
            ConnectionError(),
            TimeoutError(),
        ):
            assert should_retry_submit(exc) is True

    def test_poll_retries_all_transport_errors(self):
        for exc in (
            httpx2.ConnectError("refused"),
            httpx2.ReadTimeout("read timed out"),
            httpx2.RemoteProtocolError("server disconnected"),
            ConnectionError(),
            TimeoutError(),
        ):
            assert should_retry_poll(exc) is True

    def test_local_protocol_errors_fail_fast_both_paths(self):
        for exc in (
            httpx2.UnsupportedProtocol("scheme not http(s)"),
            httpx2.LocalProtocolError("bad local request"),
        ):
            assert should_retry_poll(exc) is False
            assert should_retry_submit(exc) is False

    def test_poll_still_retries_remote_protocol_error(self):
        assert should_retry_poll(httpx2.RemoteProtocolError("server disconnected")) is True

    def test_business_exceptions_fail_fast(self):
        resume_exc = ResumeExpiredError(job_id="job-503", provider="v2")
        assert should_retry_poll(resume_exc) is False
        assert should_retry_submit(resume_exc) is False
        assert should_retry_poll(ValueError("503 in message")) is False
        assert should_retry_submit(RuntimeError("got 500 somewhere")) is False


class TestShouldRetryDownload:
    """should_retry_download 下载阶段谓词：403/404 未就绪及瞬态错误重试。"""

    def test_download_retries_not_ready_403_and_404(self):
        for code in (400, 401, 413, 422):
            assert should_retry_download(_http_status_error(code)) is False
        for code in (403, 404):
            assert should_retry_download(_http_status_error(code)) is True

    def test_transient_http_retries(self):
        for code in (408, 425, 429, 500, 502, 503, 504):
            assert should_retry_download(_http_status_error(code)) is True

    def test_retries_all_transport_errors(self):
        for exc in (
            httpx2.ConnectError("refused"),
            httpx2.ReadTimeout("read timed out"),
            httpx2.RemoteProtocolError("server disconnected"),
            ConnectionError(),
            TimeoutError(),
        ):
            assert should_retry_download(exc) is True

    def test_local_protocol_errors_and_business_exceptions_fail_fast(self):
        assert should_retry_download(httpx2.UnsupportedProtocol("scheme")) is False
        assert should_retry_download(httpx2.LocalProtocolError("bad")) is False
        assert should_retry_download(ValueError("503 in message")) is False


class TestShouldRetrySignedDownload:
    """should_retry_signed_download：预签发 URL 的 4xx 一律确定性失败，瞬态码照常重试。"""

    def test_all_client_errors_fail_fast(self):
        for code in (400, 401, 403, 404, 413, 422):
            assert should_retry_signed_download(_http_status_error(code)) is False

    def test_transient_codes_still_retry(self):
        for code in (408, 425, 429, 500, 502, 503, 504):
            assert should_retry_signed_download(_http_status_error(code)) is True

    def test_transport_errors_retry_and_local_protocol_errors_fail_fast(self):
        assert should_retry_signed_download(httpx2.ConnectError("refused")) is True
        assert should_retry_signed_download(httpx2.UnsupportedProtocol("scheme")) is False


class TestSubmitPost:
    """submit_post：create/提交阶段按「请求是否确定送达」给失败分流。"""

    async def test_returns_response_on_success(self):
        resp = httpx2.Response(200, request=httpx2.Request("POST", "https://x/v2"), json={"id": "ok"})
        recorded: list[tuple[str, object]] = []

        async def _post() -> httpx2.Response:
            return resp

        async def _record(stage: ProviderResponseStage, body: object) -> None:
            recorded.append((stage, body))

        request = VideoGenerationRequest(prompt="p", output_path=Path("out.mp4"), on_provider_response=_record)

        assert await submit_post(_post, provider="v2", request=request) is resp
        assert recorded == [("submit", {"id": "ok"})]

    async def test_recorded_response_is_sanitized_before_it_is_persisted(self):
        request_obj = httpx2.Request("POST", "https://x/v2")
        resp = httpx2.Response(
            200,
            request=request_obj,
            json={
                "id": "ok",
                "api_key": "vda_live_SECRET",
                "note": "callback https://cb.test/x?auth=SUPERSECRET",
                "upload": "PUT https://BARETOKEN@cb.test/put",
            },
        )

        async def _post() -> httpx2.Response:
            return resp

        recorded: list[tuple[ProviderResponseStage, object]] = []

        async def _record(stage: ProviderResponseStage, body: object) -> None:
            recorded.append((stage, body))

        request = VideoGenerationRequest(prompt="p", output_path=Path("out.mp4"), on_provider_response=_record)

        await submit_post(_post, provider="v2", request=request)

        assert recorded == [
            (
                "submit",
                {
                    "id": "ok",
                    "api_key": "••••",
                    "note": "callback https://cb.test/x",
                    "upload": "PUT https://cb.test/put",
                },
            )
        ]

    async def test_transport_and_timeout_errors_retry_up_to_three_attempts(self):
        for exc in (
            httpx2.ConnectError("refused"),
            httpx2.ProxyError("proxy handshake failed"),
            httpx2.ReadTimeout("read timed out"),
        ):
            attempts = 0

            async def _post(_exc: httpx2.RequestError = exc) -> httpx2.Response:
                nonlocal attempts
                attempts += 1
                raise _exc

            with pytest.raises(type(exc)) as excinfo:
                await submit_post(_post, provider="v2", backoff_seconds=(0, 0), clock=_FakeClock())
            assert excinfo.value is exc
            assert attempts == 3

    async def test_local_protocol_error_fails_fast_without_retry(self):
        for exc in (
            httpx2.UnsupportedProtocol("scheme not http(s)"),
            httpx2.LocalProtocolError("bad local request"),
        ):
            attempts = 0

            async def _post(_exc: httpx2.RequestError = exc) -> httpx2.Response:
                nonlocal attempts
                attempts += 1
                raise _exc

            with pytest.raises(type(exc)):
                await submit_post(_post, provider="v2", backoff_seconds=(0, 0), clock=_FakeClock())
            assert attempts == 1

    async def test_http_status_error_retries_three_times_then_raises(self):
        request = httpx2.Request("POST", "https://x/v2")
        resp = httpx2.Response(503, request=request, text="upstream busy")
        attempts = 0

        async def _post() -> httpx2.Response:
            nonlocal attempts
            attempts += 1
            return resp

        with pytest.raises(httpx2.HTTPStatusError):
            await submit_post(_post, provider="v2", backoff_seconds=(0, 0), clock=_FakeClock())
        assert attempts == 3

    async def test_deterministic_4xx_carries_the_redacted_provider_reason(self):
        request = httpx2.Request("POST", "https://x/v2?api_key=SECRETKEY")
        resp = httpx2.Response(
            400,
            request=request,
            json={"code": "InvalidParameter", "message": "prompt violates the content policy"},
        )
        attempts = 0

        async def _post() -> httpx2.Response:
            nonlocal attempts
            attempts += 1
            return resp

        with pytest.raises(ProviderRejectedError) as excinfo:
            await submit_post(_post, provider="v2", backoff_seconds=(0, 0), clock=_FakeClock())

        assert attempts == 1
        assert excinfo.value.provider_reason == "InvalidParameter: prompt violates the content policy"
        assert "SECRETKEY" not in str(excinfo.value)
        assert should_retry_submit(excinfo.value) is False

    async def test_server_error_stays_a_plain_status_error(self):
        request = httpx2.Request("POST", "https://x/v2")
        resp = httpx2.Response(503, request=request, json={"message": "unavailable"})

        async def _post() -> httpx2.Response:
            return resp

        with pytest.raises(httpx2.HTTPStatusError) as excinfo:
            await submit_post(_post, provider="v2", backoff_seconds=(0, 0), clock=_FakeClock())

        assert type(excinfo.value) is httpx2.HTTPStatusError
        assert str(excinfo.value) == "503 response for https://x/v2"

    async def test_error_message_drops_url_userinfo(self):
        request = httpx2.Request("POST", "https://user:SECRETPW@x/v2?api_key=SECRETKEY")
        resp = httpx2.Response(502, request=request, json={"message": "bad gateway"})

        async def _post() -> httpx2.Response:
            return resp

        with pytest.raises(httpx2.HTTPStatusError) as excinfo:
            await submit_post(_post, provider="v2", backoff_seconds=(0, 0), clock=_FakeClock())

        assert str(excinfo.value) == "502 response for https://x/v2"

    @pytest.mark.parametrize(
        ("status", "body"),
        [(401, {"message": "Incorrect API key provided: vda_live_SECRET"}), (400, {}), (403, {"unknown": "shape"})],
    )
    async def test_deterministic_4xx_is_structured_even_without_a_reason(self, status: int, body: dict[str, str]):
        request = httpx2.Request("POST", "https://x/v2")
        resp = httpx2.Response(status, request=request, json=body)

        async def _post() -> httpx2.Response:
            return resp

        with pytest.raises(ProviderRejectedError) as excinfo:
            await submit_post(_post, provider="v2", backoff_seconds=(0, 0), clock=_FakeClock())

        assert excinfo.value.provider_reason is None
        assert excinfo.value.response.status_code == status

    async def test_failure_body_is_redacted_before_it_reaches_the_log(self, caplog):
        request = httpx2.Request("POST", "https://x/v2")
        resp = httpx2.Response(
            401,
            request=request,
            json={
                "message": (
                    "Incorrect API key provided: vda_live_SECRET; "
                    "see https://oss.test/o.png?X-Vendor-Credential=AKIASECRET"
                )
            },
        )

        async def _post() -> httpx2.Response:
            return resp

        with (
            caplog.at_level(logging.WARNING, logger="lib.backends.backend_runtime"),
            pytest.raises(httpx2.HTTPStatusError),
        ):
            await submit_post(_post, provider="v2", backoff_seconds=(0, 0), clock=_FakeClock())

        logged = " ".join(record.getMessage() for record in caplog.records)
        assert "Incorrect API key provided" in logged
        assert "https://oss.test/o.png" in logged
        assert "vda_live_SECRET" not in logged
        assert "AKIASECRET" not in logged

    @pytest.mark.parametrize("status", [408, 409, 429, 500, 502, 503, 504])
    async def test_retryable_status_retries_three_times_and_stays_plain_status_error(self, status: int):
        request = httpx2.Request("POST", "https://x/v2")
        attempts = 0

        async def _post() -> httpx2.Response:
            nonlocal attempts
            attempts += 1
            return httpx2.Response(status, request=request, json={"message": "retry later"})

        with pytest.raises(httpx2.HTTPStatusError) as excinfo:
            await submit_post(_post, provider="v2", backoff_seconds=(0, 0), clock=_FakeClock())

        assert attempts == 3
        assert type(excinfo.value) is httpx2.HTTPStatusError
        if status in (408, 504):
            assert classify_call_failure(excinfo.value).error_code == CallErrorCode.TIMEOUT

    @pytest.mark.parametrize("status", [400, 401, 403, 422])
    async def test_non_retryable_client_statuses_attempt_only_once(self, status: int):
        request = httpx2.Request("POST", "https://x/v2")
        attempts = 0

        async def _post() -> httpx2.Response:
            nonlocal attempts
            attempts += 1
            return httpx2.Response(status, request=request, json={"message": "bad request"})

        with pytest.raises(ProviderRejectedError):
            await submit_post(_post, provider="v2", backoff_seconds=(0, 0), clock=_FakeClock())

        assert attempts == 1

    async def test_submit_post_honors_retry_after_header(self):
        request = httpx2.Request("POST", "https://x/v2")
        clock = _FakeClock(step=0)
        attempts = 0

        async def _post() -> httpx2.Response:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return httpx2.Response(429, request=request, headers={"Retry-After": "12"}, text="rate limited")
            return httpx2.Response(200, request=request, json={"id": "ok"})

        resp = await submit_post(_post, provider="v2", clock=clock)
        assert resp.status_code == 200
        assert attempts == 2
        assert clock.sleeps == [12.0]

    @pytest.mark.parametrize("status", [408, 409, 429, 500, 502, 503, 504])
    async def test_submit_post_succeeds_after_transient_failure(self, status: int):
        attempts = 0
        request = httpx2.Request("POST", "https://x/v2")

        async def _post() -> httpx2.Response:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return httpx2.Response(status, request=request, text="transient failure")
            return httpx2.Response(200, request=request, json={"id": "ok"})

        resp = await submit_post(_post, provider="v2", backoff_seconds=(0, 0), clock=_FakeClock())
        assert resp.status_code == 200
        assert attempts == 2


class TestProviderReasonSummary:
    """provider_reason_summary：4xx 响应体 → 脱敏、截断后的拒因摘要。"""

    @staticmethod
    def _response(status: int, **kwargs: object) -> httpx2.Response:
        return httpx2.Response(status, request=httpx2.Request("POST", "https://x/v2"), **kwargs)

    def test_prefers_the_message_field_over_the_whole_body(self):
        summary = provider_reason_summary(
            self._response(
                400,
                json={
                    "message": "duration 12 is not supported",
                    "input": {"prompt": "一段很长的分镜提示词" * 30},
                },
            )
        )
        assert summary == "duration 12 is not supported"

    def test_digs_into_the_nested_error_object(self):
        summary = provider_reason_summary(
            self._response(422, json={"error": {"code": 1013, "message": "reference image unreadable"}})
        )
        assert summary == "1013: reference image unreadable"

    def test_does_not_fall_back_to_json_that_only_echoes_the_prompt(self):
        summary = provider_reason_summary(
            self._response(400, json={"error": {"code": "Rejected", "input": {"prompt": "FULL_PROMPT"}}})
        )
        assert summary is None

    def test_falls_back_to_the_raw_body_when_no_message_field(self):
        summary = provider_reason_summary(self._response(403, text="  Forbidden\n by  policy  "))
        assert summary == "Forbidden by policy"

    def test_strips_signed_urls_and_masks_credentials(self):
        summary = provider_reason_summary(
            self._response(
                400,
                json={
                    "message": (
                        "cannot fetch https://oss.test/o.png?X-Amz-Signature=deadbeef&X-Amz-Date=1 "
                        'with api_key="sk-proj-abcdefgh12345678"'
                    )
                },
            )
        )
        assert summary is not None
        assert "https://oss.test/o.png" in summary
        assert "X-Amz-Signature" not in summary
        assert "deadbeef" not in summary
        assert "sk-proj-abcdefgh12345678" not in summary

    @pytest.mark.parametrize("url", ["//oss.test/o.png", "oss.test/o.png"])
    def test_strips_query_from_signed_urls_without_a_scheme(self, url: str):
        summary = provider_reason_summary(
            self._response(
                400,
                json={"message": f"cannot fetch {url}?X-Amz-Credential=AKIASECRET&X-Amz-Signature=deadbeef"},
            )
        )
        assert summary == f"cannot fetch {url}"

    def test_truncates_at_the_summary_budget_with_a_marker(self):
        summary = provider_reason_summary(self._response(400, json={"message": "x" * 900}))
        assert summary is not None
        assert len(summary) == PROVIDER_REASON_MAX_CHARS
        assert summary.endswith("…")

    def test_returns_none_for_server_errors_and_empty_bodies(self):
        assert provider_reason_summary(self._response(500, json={"message": "boom"})) is None
        assert provider_reason_summary(self._response(400, text="   ")) is None

    @pytest.mark.parametrize("status", [401, 407])
    def test_returns_none_for_credential_errors(self, status: int):
        assert (
            provider_reason_summary(
                self._response(status, json={"message": "Incorrect API key provided: vda_live_SECRET"})
            )
            is None
        )

    def test_masks_a_credential_echoed_in_prose(self):
        summary = provider_reason_summary(
            self._response(400, json={"message": "Incorrect API key provided: vda_live_SECRET"})
        )
        assert summary is not None
        assert "vda_live_SECRET" not in summary


def _make_operational_error(msg: str) -> OperationalError:
    """构造 sqlalchemy OperationalError（params/orig/connection 仅签名形式占位）。"""
    return OperationalError(msg, params=None, orig=Exception(msg))


class TestPersistJobIdRetry:
    """persist_provider_job_id 在 DB 瞬态错误下重试 + 结构化日志。"""

    async def test_retries_on_sqlite_locked(self, caplog, monkeypatch: pytest.MonkeyPatch):
        attempts = 0

        class _FakeQueue:
            async def persist_provider_job_id(
                self, tid: str, job_id: str, *, endpoint: str | None = None, base_url: str | None = None
            ) -> None:
                nonlocal attempts
                attempts += 1
                if attempts < 3:
                    raise _make_operational_error("database is locked")

        monkeypatch.setattr(generation_queue, "get_generation_queue", lambda: _FakeQueue())
        with bounded_poll_clock(), caplog.at_level(logging.INFO, logger="lib.backends.backend_runtime"):
            await persist_provider_job_id("task-1", "job-1", provider="openai")

        assert attempts == 3
        assert any("provider_job_id 已持久化" in r.message for r in caplog.records)

    async def test_terminal_failure_logs_structured(self, caplog, monkeypatch: pytest.MonkeyPatch):
        class _FailingQueue:
            async def persist_provider_job_id(
                self, tid: str, job_id: str, *, endpoint: str | None = None, base_url: str | None = None
            ) -> None:
                raise _make_operational_error("database is locked")

        monkeypatch.setattr(generation_queue, "get_generation_queue", lambda: _FailingQueue())
        with (
            bounded_poll_clock(),
            caplog.at_level(logging.ERROR, logger="lib.backends.backend_runtime"),
            pytest.raises(OperationalError),
        ):
            await persist_provider_job_id("task-X", "job-X", provider="ark")

        terminal = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert terminal, "expected logger.error call"
        msg = terminal[-1].message
        assert "task_id=task-X" in msg
        assert "provider=ark" in msg
        assert "job_id=job-X" in msg

    @pytest.mark.parametrize(
        "message",
        ["not retryable", "Connection timed out: rate limited at upstream"],
    )
    async def test_no_retry_for_value_error(self, monkeypatch: pytest.MonkeyPatch, message: str):
        attempts = 0

        class _BadQueue:
            async def persist_provider_job_id(
                self, tid: str, job_id: str, *, endpoint: str | None = None, base_url: str | None = None
            ) -> None:
                nonlocal attempts
                attempts += 1
                raise ValueError(message)

        monkeypatch.setattr(generation_queue, "get_generation_queue", lambda: _BadQueue())
        with bounded_poll_clock(), pytest.raises(ValueError, match=message[:12]):
            await persist_provider_job_id("task-V", "job-V", provider="newapi")

        assert attempts == 1


class TestProviderJobIdPersistenceMixin:
    """提交-轮询型 video backend 经真实 generate() 入口触发的持久化收口：None 判断 + 分列写回 + fail-fast。"""

    _AGNES_BASE = "https://agnes.test/v1"
    _DASHSCOPE_BASE = "https://maas.example.com/api/v1"
    _VIDEO_URL = "https://cdn.agnes/out.mp4"

    @classmethod
    def _mock_agnes(cls, router):
        router.post(f"{cls._AGNES_BASE}/videos").respond(200, json={"task_id": "job-1", "status": "queued"})
        poll = router.get(f"{cls._AGNES_BASE}/videos/job-1").respond(
            200,
            json={
                "task_id": "job-1",
                "status": "completed",
                "size": "720x1280",
                "url": cls._VIDEO_URL,
                "remixed_from_video_id": None,
            },
        )
        router.get(cls._VIDEO_URL).respond(200, content=b"mp4")
        return poll

    @classmethod
    def _mock_dashscope(cls, router):
        router.post(f"{cls._DASHSCOPE_BASE}/services/aigc/video-generation/video-synthesis").respond(
            200, json={"output": {"task_id": "job-1", "task_status": "PENDING"}}
        )
        router.get(f"{cls._DASHSCOPE_BASE}/tasks/job-1").respond(
            200, json={"output": {"task_id": "job-1", "task_status": "SUCCEEDED", "video_url": cls._VIDEO_URL}}
        )
        router.get(cls._VIDEO_URL).respond(200, content=b"mp4")

    @staticmethod
    def _request(tmp_path: Path, *, task_id: str | None, execution_endpoint: str | None = None):
        request = VideoGenerationRequest(
            prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=5, task_id=task_id
        )
        request.execution_endpoint = execution_endpoint
        return request

    async def test_worker_path_persists_via_module_helper(self, tmp_path: Path):
        backend = AgnesVideoBackend(api_key="k", model="agnes-video-2.0", base_url=self._AGNES_BASE)
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            self._mock_agnes(router)
            await backend.generate(self._request(tmp_path, task_id="local-task-1"))
        assert persisted == [
            {
                "task_id": "local-task-1",
                "job_id": "job-1",
                "provider": "agnes",
                "endpoint": None,
                "base_url": None,
            }
        ]

    async def test_worker_path_persists_execution_endpoint(self, tmp_path: Path):
        backend = AgnesVideoBackend(api_key="k", model="agnes-video-2.0", base_url=self._AGNES_BASE)
        request = self._request(tmp_path, task_id="local-task-1", execution_endpoint="openai-video")
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            self._mock_agnes(router)
            await backend.generate(request)
        assert [(r["endpoint"], r["base_url"]) for r in persisted] == [("openai-video", None)]

    async def test_worker_path_persists_backend_domain_when_builtin(self, tmp_path: Path):
        backend = DashScopeVideoBackend(api_key="k", base_url=self._DASHSCOPE_BASE)
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            self._mock_dashscope(router)
            await backend.generate(self._request(tmp_path, task_id="local-task-1"))
        assert [(r["endpoint"], r["base_url"]) for r in persisted] == [(None, self._DASHSCOPE_BASE)]

    async def test_execution_endpoint_and_backend_domain_land_in_separate_columns(self, tmp_path: Path):
        backend = DashScopeVideoBackend(api_key="k", base_url=self._DASHSCOPE_BASE)
        request = self._request(tmp_path, task_id="local-task-1", execution_endpoint="dashscope-video")
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            self._mock_dashscope(router)
            await backend.generate(request)
        assert [(r["endpoint"], r["base_url"]) for r in persisted] == [("dashscope-video", self._DASHSCOPE_BASE)]

    async def test_non_worker_path_skips_persist(self, tmp_path: Path):
        backend = AgnesVideoBackend(api_key="k", model="agnes-video-2.0", base_url=self._AGNES_BASE)
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            self._mock_agnes(router)
            await backend.generate(self._request(tmp_path, task_id=None))
        assert persisted == []

    async def test_persist_failure_propagates_fail_fast(self, tmp_path: Path):
        boom = _make_operational_error("database is locked")
        backend = AgnesVideoBackend(api_key="k", model="agnes-video-2.0", base_url=self._AGNES_BASE)
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids(fail=boom):
            poll = self._mock_agnes(router)
            with pytest.raises(OperationalError):
                await backend.generate(self._request(tmp_path, task_id="local-task-1"))
        assert poll.call_count == 0


class TestScopedCredentialRedirect:
    """``request_with_scoped_credentials`` 逐跳跟随时的方法改写与随行数据作用域。"""

    @pytest.mark.parametrize(
        ("status_code", "method", "expected_method"),
        [
            (303, "POST", "GET"),
            (303, "PUT", "GET"),
            (303, "HEAD", "HEAD"),
            (301, "POST", "GET"),
            (302, "POST", "GET"),
            (301, "PUT", "PUT"),
            (302, "PUT", "PUT"),
            (307, "POST", "POST"),
            (308, "POST", "POST"),
        ],
    )
    async def test_redirect_method_rewrite_rules(self, status_code: int, method: str, expected_method: str):
        with capture_http() as router:
            router.route(method=method, url="https://relay.test/submit").mock(
                return_value=httpx2.Response(status_code, headers={"Location": "/submit/"})
            )
            target = router.route(method=expected_method, url="https://relay.test/submit/").mock(
                return_value=httpx2.Response(200, json={"ok": True})
            )
            async with httpx2.AsyncClient() as client:
                response = await request_with_scoped_credentials(
                    client, method, "https://relay.test/submit", headers={"X-API-Key": "secret"}, json=None
                )
        assert response.status_code == 200
        assert only_request(target).method == expected_method

    @pytest.mark.parametrize("status", [307, 308])
    async def test_a_cross_origin_hop_forwards_neither_credentials_nor_the_body(self, status: int):
        """307 / 308 保留方法，但请求体与凭证都不带出凭证作用域。"""
        with capture_http() as router:
            router.post("https://relay.test/submit").mock(
                return_value=httpx2.Response(status, headers={"Location": "https://other.test/submit"})
            )
            target = router.post("https://other.test/submit").mock(return_value=httpx2.Response(200, json={"ok": True}))
            async with httpx2.AsyncClient() as client:
                response = await request_with_scoped_credentials(
                    client,
                    "POST",
                    "https://relay.test/submit",
                    headers={"X-API-Key": "secret"},
                    json={"prompt": "paper boat"},
                )

        assert response.status_code == 200
        request = only_request(target)
        assert request.method == "POST"
        assert request.content == b""
        assert "x-api-key" not in request.headers

    @pytest.mark.parametrize("status", [307, 308])
    async def test_a_same_origin_hop_keeps_the_method_body_and_credentials(self, status: int):
        with capture_http() as router:
            router.post("https://relay.test/submit").mock(
                return_value=httpx2.Response(status, headers={"Location": "/submit/"})
            )
            target = router.post("https://relay.test/submit/").mock(
                return_value=httpx2.Response(200, json={"ok": True})
            )
            async with httpx2.AsyncClient() as client:
                response = await request_with_scoped_credentials(
                    client,
                    "POST",
                    "https://relay.test/submit",
                    headers={"X-API-Key": "secret"},
                    json={"prompt": "paper boat"},
                )

        assert response.status_code == 200
        request = only_request(target)
        assert request.method == "POST"
        assert request_json(request) == {"prompt": "paper boat"}
        assert request.headers["x-api-key"] == "secret"


class TestWithArtifactRetry:
    async def test_single_slow_attempt_is_cut_off_at_max_wait(self):
        """一次取件迟迟不返回时也要受墙钟上限约束——poll_with_retry 只在返回后才比对预算。

        判据不靠真实等待：预算给 0，取件停在一个永不置位的事件上，截止时刻即刻到达。
        """
        never_ready = asyncio.Event()

        async def never_returns() -> None:
            await never_ready.wait()

        with pytest.raises(TimeoutError):
            await with_artifact_retry(never_returns, label="slow", max_wait=0)

        assert not never_ready.is_set()


_LIMIT = 64 * 1024 * 1024


class TestStreamToFile:
    async def test_writes_body_and_leaves_no_partial_file(self, tmp_path: Path):
        output = tmp_path / "nested" / "out.mp4"
        payload = b"x" * (9 * 1024 * 1024)

        with capture_http() as router:
            router.get("https://cdn.test/a.mp4").mock(return_value=httpx2.Response(200, content=payload))
            async with httpx2.AsyncClient() as client:
                await stream_to_file(client, "https://cdn.test/a.mp4", output, max_bytes=_LIMIT)

        assert output.read_bytes() == payload
        assert not (output.parent / f"{output.name}.part").exists()

    async def test_redirect_without_location_is_not_written_as_the_artifact(self, tmp_path: Path):
        """raise_for_status 放行 3xx：没有 Location 就无处可跳，跳转响应体不能当成片存下来。"""
        output = tmp_path / "out.mp4"

        with capture_http() as router:
            router.get("https://relay.test/a.mp4").mock(return_value=httpx2.Response(302, content=b"not a video"))
            async with httpx2.AsyncClient() as client:
                with pytest.raises(RuntimeError, match="redirect without a Location header"):
                    await stream_to_file(
                        client,
                        "https://relay.test/a.mp4",
                        output,
                        max_bytes=_LIMIT,
                        headers={"X-API-Key": "secret"},
                        credential_origin=url_origin("https://relay.test"),
                    )

        assert not output.exists()

    async def test_failed_download_leaves_the_artifact_path_untouched(self, tmp_path: Path):
        output = tmp_path / "out.mp4"

        with capture_http() as router:
            router.get("https://cdn.test/a.mp4").mock(return_value=httpx2.Response(404, text="gone"))
            async with httpx2.AsyncClient() as client:
                with pytest.raises(httpx2.HTTPStatusError):
                    await stream_to_file(client, "https://cdn.test/a.mp4", output, max_bytes=_LIMIT)

        assert not output.exists()
        assert not (tmp_path / f"{output.name}.part").exists()

    async def test_body_over_limit_is_aborted_without_leftovers(self, tmp_path: Path):
        output = tmp_path / "out.mp4"

        with capture_http() as router:
            router.get("https://cdn.test/a.mp4").mock(
                return_value=httpx2.Response(200, headers={"Content-Length": "8"}, content=b"x" * 65)
            )
            async with httpx2.AsyncClient() as client:
                with pytest.raises(ArtifactTooLargeError):
                    await stream_to_file(client, "https://cdn.test/a.mp4", output, max_bytes=64)

        assert not output.exists()
        assert not (tmp_path / f"{output.name}.part").exists()

    async def test_error_response_body_is_read_up_to_the_error_limit(self, tmp_path: Path):
        output = tmp_path / "out.mp4"

        with capture_http() as router:
            router.get("https://cdn.test/a.mp4").mock(
                return_value=httpx2.Response(500, content=b"e" * (ERROR_BODY_MAX_BYTES * 4))
            )
            async with httpx2.AsyncClient() as client:
                with pytest.raises(httpx2.HTTPStatusError) as excinfo:
                    await stream_to_file(client, "https://cdn.test/a.mp4", output, max_bytes=_LIMIT)

        assert excinfo.value.response.status_code == 500
        assert len(excinfo.value.response.content) == ERROR_BODY_MAX_BYTES


class TestDownloadVideoDestination:
    async def test_redirect_to_link_local_is_rejected_without_retry(self, tmp_path: Path):
        output = tmp_path / "out.mp4"

        with capture_http() as router:
            first = router.get("http://203.0.113.7/a.mp4").mock(
                return_value=httpx2.Response(302, headers={"Location": "http://169.254.169.254/latest/"})
            )
            target = router.get("http://169.254.169.254/latest/").mock(return_value=httpx2.Response(200))
            with pytest.raises(ArtifactDestinationRejectedError):
                await download_video("http://203.0.113.7/a.mp4", output, label="test")

        assert first.call_count == 1
        assert target.call_count == 0
        assert not output.exists()

    async def test_resumable_download_keeps_destination_rejection_terminal(self, tmp_path: Path):
        with capture_http() as router:
            target = router.get("http://169.254.169.254/a.mp4").mock(return_value=httpx2.Response(200))
            with pytest.raises(ArtifactDestinationRejectedError):
                await download_resumable_video("http://169.254.169.254/a.mp4", tmp_path / "out.mp4", label="test")

        assert target.call_count == 0

    async def test_resumable_download_keeps_size_limit_terminal(self, tmp_path: Path):
        with capture_http() as router:
            router.get("https://cdn.test/a.mp4").mock(
                return_value=httpx2.Response(200, headers={"Content-Length": str(VIDEO_ARTIFACT_MAX_BYTES + 1)})
            )
            with pytest.raises(ArtifactTooLargeError):
                await download_resumable_video("https://cdn.test/a.mp4", tmp_path / "out.mp4", label="test")

        assert not (tmp_path / "out.mp4").exists()


class TestRecordingPoll:
    """轮询留痕：每收到一次响应即写入，早于状态与错误解读。"""

    @staticmethod
    def _request(recorded: list[tuple[str, object]]) -> VideoGenerationRequest:
        async def _record(stage: ProviderResponseStage, body: object) -> None:
            recorded.append((stage, body))

        return VideoGenerationRequest(
            prompt="p",
            output_path=Path("out.mp4"),
            task_id="task-R",
            on_provider_response=_record,
        )

    async def test_terminal_failure_body_is_recorded_before_it_raises(self):
        recorded: list[tuple[str, object]] = []
        body = {"status": "failed", "error": "provider said no"}

        with pytest.raises(RuntimeError, match="provider said no"):
            await poll_with_retry(
                poll_fn=recording_poll(_AsyncScript(body), self._request(recorded)),
                is_done=lambda r: isinstance(r, dict) and r["status"] == "failed",
                is_failed=lambda r: r.get("error") if isinstance(r, dict) else None,
                poll_interval=1,
                max_wait=60,
                clock=_FakeClock(),
            )

        assert recorded == [("poll", body)]

    async def test_http_error_response_body_is_recorded(self):
        recorded: list[tuple[str, object]] = []
        response = httpx2.Response(500, json={"detail": "boom"}, request=httpx2.Request("GET", "https://x/t"))
        error = httpx2.HTTPStatusError("500", request=response.request, response=response)

        with pytest.raises(httpx2.HTTPStatusError):
            await recording_poll(_AsyncScript(error), self._request(recorded))()

        assert recorded == [("poll", {"detail": "boom"})]

    async def test_non_json_http_error_body_is_recorded_as_text(self):
        recorded: list[tuple[str, object]] = []
        response = httpx2.Response(502, text="<html>gateway</html>", request=httpx2.Request("GET", "https://x/t"))
        error = httpx2.HTTPStatusError("502", request=response.request, response=response)

        with pytest.raises(httpx2.HTTPStatusError):
            await recording_poll(_AsyncScript(error), self._request(recorded))()

        assert recorded == [("poll", "<html>gateway</html>")]

    async def test_result_response_uses_requested_stage(self):
        recorded: list[tuple[str, object]] = []

        await recording_poll(
            _AsyncScript({"video_url": "https://cdn.test/video.mp4"}),
            self._request(recorded),
            stage="result",
        )()

        assert recorded == [("result", {"video_url": "https://cdn.test/video.mp4"})]

    async def test_diagnostic_write_failure_does_not_fail_the_generation(self):
        request = VideoGenerationRequest(
            prompt="p",
            output_path=Path("out.mp4"),
            task_id="task-R",
            on_provider_response=_AsyncScript(OperationalError("stmt", {}, Exception("locked"))),
        )

        assert await recording_poll(_AsyncScript({"status": "ok"}), request)() == {"status": "ok"}


class TestResumeExpiryGate:
    """续跑轮询闸门：只有续跑时的 404 转 ResumeExpiredError，其余异常与新提交路径原样透出。"""

    async def test_resume_404_becomes_resume_expired(self):
        gated = resume_expiry_gate(_AsyncScript(_http_status_error(404)), resume_job_id="job-1", provider="p")

        with pytest.raises(ResumeExpiredError) as ei:
            await gated()

        assert (ei.value.job_id, ei.value.provider) == ("job-1", "p")

    async def test_resume_non_404_propagates(self):
        gated = resume_expiry_gate(_AsyncScript(_http_status_error(503)), resume_job_id="job-1", provider="p")

        with pytest.raises(httpx2.HTTPStatusError):
            await gated()

    async def test_submit_path_404_propagates_for_retry(self):
        gated = resume_expiry_gate(_AsyncScript(_http_status_error(404)), resume_job_id=None, provider="p")

        with pytest.raises(httpx2.HTTPStatusError) as ei:
            await gated()

        assert should_retry_poll(ei.value) is True


class _FakeSdkTransportError(Exception):
    pass


class _FakeSdkStatusError(Exception):
    def __init__(self, status_code: int, *, response: object = None) -> None:
        super().__init__(f"status {status_code}")
        self.status_code = status_code
        self.response = response


class TestSubmitSdk:
    """submit_sdk：第三方 SDK 提交与直连 HTTP 共享同一套单层提交重试策略。"""

    @pytest.mark.parametrize("status", [408, 409, 429, 500, 502, 503, 504])
    async def test_retryable_statuses_retry_up_to_three_attempts(self, status: int):
        attempts = 0

        async def _call() -> str:
            nonlocal attempts
            attempts += 1
            raise _FakeSdkStatusError(status)

        with pytest.raises(_FakeSdkStatusError) as ei:
            await submit_sdk(_call, backoff_seconds=(0, 0), clock=_FakeClock())

        assert attempts == 3
        assert ei.value.status_code == status

    @pytest.mark.parametrize("status", [400, 401, 403, 422])
    async def test_deterministic_4xx_statuses_attempt_only_once(self, status: int):
        attempts = 0

        async def _call() -> str:
            nonlocal attempts
            attempts += 1
            raise _FakeSdkStatusError(status)

        with pytest.raises(_FakeSdkStatusError):
            await submit_sdk(_call, backoff_seconds=(0, 0), clock=_FakeClock())

        assert attempts == 1

    async def test_submit_sdk_honors_retry_after_header(self):
        attempts = 0
        clock = _FakeClock(step=0)
        response = httpx2.Response(
            429, headers={"Retry-After": "9"}, request=httpx2.Request("POST", "https://sdk.test")
        )

        async def _call() -> str:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise _FakeSdkStatusError(429, response=response)
            return "job-ok"

        assert await submit_sdk(_call, clock=clock) == "job-ok"
        assert attempts == 2
        assert clock.sleeps == [9.0]

    @pytest.mark.parametrize(
        "cause",
        [
            httpx2.ConnectError("refused"),
            httpx2.ConnectTimeout("connect timed out"),
            httpx2.PoolTimeout("pool exhausted"),
            httpx2.ProxyError("proxy failed"),
            httpx2.ReadTimeout("read timed out"),
            httpx2.WriteTimeout("write timed out"),
            httpx2.RemoteProtocolError("server disconnected"),
            None,
        ],
    )
    async def test_wrapped_transport_and_timeout_errors_retry(self, cause: Exception | None):
        attempts = 0

        async def _call() -> str:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                if cause is not None:
                    raise _FakeSdkTransportError("transport failed") from cause
                raise _FakeSdkTransportError("transport failed")
            return "job-ok"

        result = await submit_sdk(
            _call,
            transport_errors=(_FakeSdkTransportError,),
            backoff_seconds=(0, 0),
            clock=_FakeClock(),
        )
        assert result == "job-ok"
        assert attempts == 2

    async def test_local_wrapped_protocol_error_fails_fast(self):
        attempts = 0

        async def _call() -> str:
            nonlocal attempts
            attempts += 1
            raise _FakeSdkTransportError("bad scheme") from httpx2.UnsupportedProtocol("ftp://")

        with pytest.raises(_FakeSdkTransportError):
            await submit_sdk(
                _call,
                transport_errors=(_FakeSdkTransportError,),
                backoff_seconds=(0, 0),
                clock=_FakeClock(),
            )
        assert attempts == 1

    def test_should_retry_poll_supports_sdk_status_and_transport_errors(self):
        assert should_retry_poll(_FakeSdkStatusError(502), retry_not_found=False) is True
        assert should_retry_poll(_FakeSdkStatusError(504), retry_not_found=False) is True
        assert should_retry_poll(_FakeSdkStatusError(404), retry_not_found=False) is False
        assert should_retry_poll(_FakeSdkStatusError(404), retry_not_found=True) is True
        assert should_retry_poll(_FakeSdkStatusError(400), retry_not_found=False) is False
        assert (
            should_retry_poll(
                _FakeSdkTransportError("reset"),
                retry_not_found=False,
                transport_errors=(_FakeSdkTransportError,),
            )
            is True
        )
        local_err = _FakeSdkTransportError("bad")
        local_err.__cause__ = httpx2.LocalProtocolError("bad")
        assert (
            should_retry_poll(
                local_err,
                retry_not_found=False,
                transport_errors=(_FakeSdkTransportError,),
            )
            is False
        )
