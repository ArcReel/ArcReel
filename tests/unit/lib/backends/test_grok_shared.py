"""lib/backends/grok_shared.py 测试：xAI 客户端工厂与 grok_should_retry 重试谓词。"""

import asyncio

import grpc
import grpc.aio
import pytest
from xai_sdk.aio import chat, image, video

from lib.backends.grok_shared import create_grok_client, grok_should_retry
from lib.infra.retry import with_retry_async
from tests.fakes import bounded_poll_clock


def _make_aio_rpc_error(code: grpc.StatusCode, details: str = "") -> grpc.aio.AioRpcError:
    return grpc.aio.AioRpcError(
        code=code,
        initial_metadata=grpc.aio.Metadata(),
        trailing_metadata=grpc.aio.Metadata(),
        details=details,
        debug_error_string=f"test: {details}",
    )


class TestCreateGrokClient:
    async def test_client_created_off_the_event_loop_works_on_it(self):
        client = await asyncio.to_thread(create_grok_client, api_key="xai-key")
        assert isinstance(client.chat, chat.Client)
        assert isinstance(client.image, image.Client)
        assert isinstance(client.video, video.Client)

    @pytest.mark.parametrize("api_key", [None, "", "   "])
    def test_missing_api_key_fails_at_creation(self, api_key):
        with pytest.raises(ValueError, match="xAI API Key"):
            create_grok_client(api_key=api_key)


class TestGrokShouldRetry:
    @pytest.mark.parametrize(
        ("code", "expected"),
        [
            (grpc.StatusCode.UNAVAILABLE, True),
            (grpc.StatusCode.DEADLINE_EXCEEDED, True),
            (grpc.StatusCode.RESOURCE_EXHAUSTED, True),
            (grpc.StatusCode.ABORTED, True),
            (grpc.StatusCode.INVALID_ARGUMENT, False),
            (grpc.StatusCode.PERMISSION_DENIED, False),
            (grpc.StatusCode.UNAUTHENTICATED, False),
            (grpc.StatusCode.NOT_FOUND, False),
        ],
    )
    def test_grpc_status_retry_classification(self, code: grpc.StatusCode, expected: bool):
        assert grok_should_retry(_make_aio_rpc_error(code)) is expected

    @pytest.mark.parametrize(
        ("exc", "expected"),
        [
            (ConnectionError("reset"), True),
            (TimeoutError("deadline"), True),
            (ValueError("bad input"), False),
        ],
    )
    def test_non_grpc_fallback_classification(self, exc: Exception, expected: bool):
        assert grok_should_retry(exc) is expected


class TestGrokRetryIntegration:
    async def test_grpc_unavailable_triggers_retry(self):
        attempts = 0

        @with_retry_async(max_attempts=3, backoff_seconds=(0, 0, 0), retry_if=grok_should_retry)
        async def fn() -> str:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise _make_aio_rpc_error(grpc.StatusCode.UNAVAILABLE, "Socket closed")
            return "ok"

        with bounded_poll_clock():
            assert await fn() == "ok"
        assert attempts == 2

    async def test_grpc_invalid_argument_no_retry(self):
        attempts = 0

        @with_retry_async(max_attempts=3, backoff_seconds=(0, 0, 0), retry_if=grok_should_retry)
        async def fn() -> str:
            nonlocal attempts
            attempts += 1
            raise _make_aio_rpc_error(grpc.StatusCode.INVALID_ARGUMENT, "bad prompt")

        with pytest.raises(grpc.aio.AioRpcError):
            await fn()
        assert attempts == 1
