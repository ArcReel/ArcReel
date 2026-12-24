import itertools
import logging
from collections.abc import Iterator
from pathlib import Path
from time import process_time

import httpx2
import pytest
from sqlalchemy.exc import OperationalError

from arcreel_market_core.video_backend_contract import (
    ProviderResponseStage,
    VideoGenerationRequest,
)
from lib.backends.artifact_download_guard import (
    ERROR_BODY_MAX_BYTES,
    VIDEO_ARTIFACT_MAX_BYTES,
    ArtifactDestinationRejectedError,
    ArtifactTooLargeError,
)
from lib.backends.backend_runtime import (
    download_resumable_video,
    download_video,
    persist_provider_job_id,
    redact_provider_text,
    request_with_scoped_credentials,
    should_retry_submit,
    stream_to_file,
    submit_post,
    url_origin,
)
from lib.backends.http_status_errors import ProviderRejectedError
from lib.generation import generation_queue
from tests.fakes import bounded_poll_clock
from tests.http_capture import capture_http, only_request, request_json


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


@pytest.mark.parametrize("marker", ["a" * 20_000, "a_" * 8_000], ids=["letters", "separated"])
def test_provider_redaction_handles_long_unbroken_text_between_urls(marker):
    detail = f"GET /asset?vendor=secret {marker} https://user:password@cdn.test/file#fragment."

    started = process_time()
    cleaned = redact_provider_text(detail)

    assert cleaned == f"GET /asset {marker} https://cdn.test/file."
    assert process_time() - started < 1


class TestSubmitPost:
    """submit_post：create/提交阶段按「请求是否确定送达」给失败分流。"""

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
