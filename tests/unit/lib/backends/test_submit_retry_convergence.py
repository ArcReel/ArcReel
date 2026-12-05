"""媒体生成提交单层重试与取件分离回归验收测试（Issue #4287）。

覆盖：
1. AC1：通过真实 HTTP/SDK 客户端 + transport 拦截验证实际出站请求次数——
   超时、408/409/429、500/502/503/504 最多 3 次且遵守 Retry-After；
   400/401/403/422 仅 1 次；无 SDK×业务层嵌套放大。
2. AC2：生成成功后轮询、二次取件或产物下载阶段遇超时或 5xx 时，提交仅发生 1 次——
   覆盖 DashScope 图像、Grok 图像、OpenAI 图像 url 返回分支与 DashScope 异步视频通道。
"""

from __future__ import annotations

import gc
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import grpc
import httpx
import pytest
from google.genai import errors as genai_errors
from openai import APIStatusError as OpenAIAPIStatusError
from openai import APITimeoutError as OpenAIAPITimeoutError
from volcenginesdkarkruntime._exceptions import ArkAPIStatusError
from xai_sdk.proto import deferred_pb2, image_pb2, image_pb2_grpc, video_pb2, video_pb2_grpc

from arcreel_market_core.video_backend_contract import VideoGenerationRequest
from lib.backends.audio_backends.base import AudioSynthesisRequest
from lib.backends.audio_backends.openai import OpenAIAudioBackend
from lib.backends.backend_runtime import submit_post
from lib.backends.external_image_inputs import (
    ExternalImageLeaseOutcome,
    external_image_url_session,
    get_external_image_supply_adapter,
    install_external_image_supply_adapter,
)
from lib.backends.gemini_shared import RateLimiter
from lib.backends.grok_shared import LazyGrokClient, create_grok_client
from lib.backends.http_status_errors import ProviderRejectedError
from lib.backends.image_backends.ark import ArkImageBackend
from lib.backends.image_backends.base import ImageGenerationRequest
from lib.backends.image_backends.dashscope import DashScopeImageBackend
from lib.backends.image_backends.gemini import GeminiImageBackend
from lib.backends.image_backends.grok import GrokImageBackend
from lib.backends.image_backends.openai import OpenAIImageBackend
from lib.backends.video_backends.dashscope import DashScopeVideoBackend
from lib.backends.video_backends.grok import GrokVideoBackend
from lib.infra.retry import bind_clock
from tests.factories import image_bytes
from tests.fakes import bounded_poll_clock, captured_grok_clients
from tests.http_capture import PathPrefixRewrite, capture_http

_RETRYABLE_STATUSES = [408, 409, 429, 500, 502, 503, 504]
_NON_RETRYABLE_STATUSES = [400, 401, 403, 422]


class _RecordingClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)
        self.now += delay


@pytest.fixture
def _reap_grpc_aio_poller() -> Iterator[None]:
    """在 function 级事件循环关闭后同步回收 grpc.aio 绑定的 PollerCompletionQueue。

    避免它在后续异步用例的事件循环线程内被延迟 GC 时触发 ``Thread.join``，误伤事件循环阻塞守卫。
    """
    yield
    gc.collect()


@asynccontextmanager
async def _grok_loopback_grpc(
    *,
    on_generate_image: Callable[[int, grpc.aio.ServicerContext], Awaitable[image_pb2.ImageResponse]] | None = None,
    on_generate_video: Callable[[int, grpc.aio.ServicerContext], Awaitable[deferred_pb2.StartDeferredResponse]]
    | None = None,
    on_get_video: Callable[[int, grpc.aio.ServicerContext], Awaitable[video_pb2.GetDeferredVideoResponse]]
    | None = None,
) -> AsyncGenerator[tuple[LazyGrokClient, dict[str, int]]]:
    """启动进程内回环 gRPC 服务并返回真实锁定版本 ``xai_sdk`` 客户端，用于断言真实出站 RPC 次数。"""
    counts = {"generate_image": 0, "generate_video": 0, "get_video": 0}

    class _ImageServicer(image_pb2_grpc.ImageServicer):
        async def GenerateImage(self, request, context):
            del request
            counts["generate_image"] += 1
            assert on_generate_image is not None
            return await on_generate_image(counts["generate_image"], context)

    class _VideoServicer(video_pb2_grpc.VideoServicer):
        async def GenerateVideo(self, request, context):
            del request
            counts["generate_video"] += 1
            assert on_generate_video is not None
            return await on_generate_video(counts["generate_video"], context)

        async def GetDeferredVideo(self, request, context):
            del request
            counts["get_video"] += 1
            assert on_get_video is not None
            return await on_get_video(counts["get_video"], context)

    server = grpc.aio.server()
    image_pb2_grpc.add_ImageServicer_to_server(_ImageServicer(), server)
    video_pb2_grpc.add_VideoServicer_to_server(_VideoServicer(), server)
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    client = create_grok_client(api_key="xai-k", api_host=f"127.0.0.1:{port}", use_insecure_channel=True)
    try:
        yield client, counts
    finally:
        await client.close()
        await server.stop(0)


class TestDirectHttpSubmitCounts:
    """直连 HTTP 入口（DashScope 图像）实际出站请求次数与 Retry-After 验证。"""

    _SUBMIT_URL = "https://dashscope.test/api/v1/services/aigc/multimodal-generation/generation"

    @pytest.mark.parametrize("status", _RETRYABLE_STATUSES)
    async def test_retryable_status_sends_three_attempts(self, tmp_path: Path, status: int):
        backend = DashScopeImageBackend(api_key="ds-k", base_url="https://dashscope.test/api/v1")
        with capture_http() as router, bounded_poll_clock():
            route = router.post(self._SUBMIT_URL).mock(return_value=httpx.Response(status, text="transient"))
            with pytest.raises(httpx.HTTPStatusError):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 3

    async def test_timeout_sends_three_attempts(self, tmp_path: Path):
        backend = DashScopeImageBackend(api_key="ds-k", base_url="https://dashscope.test/api/v1")
        with capture_http() as router, bounded_poll_clock():
            route = router.post(self._SUBMIT_URL).mock(side_effect=httpx.ReadTimeout("slow"))
            with pytest.raises(httpx.ReadTimeout):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 3

    @pytest.mark.parametrize("status", _NON_RETRYABLE_STATUSES)
    async def test_non_retryable_4xx_sends_single_attempt(self, tmp_path: Path, status: int):
        backend = DashScopeImageBackend(api_key="ds-k", base_url="https://dashscope.test/api/v1")
        with capture_http() as router, bounded_poll_clock():
            route = router.post(self._SUBMIT_URL).mock(
                return_value=httpx.Response(status, json={"message": "rejected"})
            )
            with pytest.raises(httpx.HTTPStatusError):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 1

    async def test_retry_after_header_is_respected_on_429(self, tmp_path: Path):
        backend = DashScopeImageBackend(api_key="ds-k", base_url="https://dashscope.test/api/v1")
        clock = _RecordingClock()
        with capture_http() as router, bind_clock(clock):
            route = router.post(self._SUBMIT_URL).mock(
                side_effect=[
                    httpx.Response(429, headers={"Retry-After": "11"}, text="rate limited"),
                    httpx.Response(
                        200,
                        json={"output": {"choices": [{"message": {"content": [{"image": "https://cdn.test/a.png"}]}}]}},
                    ),
                ]
            )
            router.get("https://cdn.test/a.png").mock(return_value=httpx.Response(200, content=image_bytes()))
            result = await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 2
        assert clock.sleeps == [11.0]
        assert result.image_path.is_file()


class TestSdkSubmitCountsWithoutStacking:
    """真实 SDK 客户端入口：关闭 SDK 内建重试后仅在共享提交层重试至多 3 次，禁止嵌套放大。"""

    @pytest.mark.parametrize("status", _RETRYABLE_STATUSES)
    async def test_openai_image_retryable_status_sends_three_attempts(self, tmp_path: Path, status: int):
        backend = OpenAIImageBackend(api_key="sk-test", base_url="https://openai.test/v1")
        with capture_http() as router, bounded_poll_clock():
            route = router.post("https://openai.test/v1/images/generations").mock(
                return_value=httpx.Response(status, json={"error": {"message": "transient"}})
            )
            with pytest.raises(OpenAIAPIStatusError):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 3

    async def test_openai_image_timeout_sends_three_attempts(self, tmp_path: Path):
        backend = OpenAIImageBackend(api_key="sk-test", base_url="https://openai.test/v1")
        with capture_http() as router, bounded_poll_clock():
            route = router.post("https://openai.test/v1/images/generations").mock(
                side_effect=httpx.ReadTimeout("timeout")
            )
            with pytest.raises(OpenAIAPITimeoutError):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 3

    @pytest.mark.parametrize("status", _NON_RETRYABLE_STATUSES)
    async def test_openai_image_non_retryable_4xx_sends_single_attempt(self, tmp_path: Path, status: int):
        backend = OpenAIImageBackend(api_key="sk-test", base_url="https://openai.test/v1")
        with capture_http() as router, bounded_poll_clock():
            route = router.post("https://openai.test/v1/images/generations").mock(
                return_value=httpx.Response(status, json={"error": {"message": "rejected"}})
            )
            with pytest.raises(OpenAIAPIStatusError):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 1

    async def test_openai_image_respects_retry_after(self, tmp_path: Path):
        backend = OpenAIImageBackend(api_key="sk-test", base_url="https://openai.test/v1")
        clock = _RecordingClock()
        with capture_http() as router, bind_clock(clock):
            route = router.post("https://openai.test/v1/images/generations").mock(
                side_effect=[
                    httpx.Response(429, headers={"Retry-After": "7"}, json={"error": {"message": "limit"}}),
                    httpx.Response(200, json={"data": [{"url": "https://cdn.openai.test/out.png"}]}),
                ]
            )
            router.get("https://cdn.openai.test/out.png").mock(return_value=httpx.Response(200, content=image_bytes()))
            await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 2
        assert clock.sleeps == [7.0]

    @pytest.mark.parametrize("status", _RETRYABLE_STATUSES)
    async def test_ark_image_retryable_status_sends_three_attempts(self, tmp_path: Path, status: int):
        backend = ArkImageBackend(api_key="ark-k", base_url="https://ark.test/api/v3")
        with capture_http() as router, bounded_poll_clock():
            route = router.post("https://ark.test/api/v3/images/generations").mock(
                return_value=httpx.Response(status, json={"error": {"message": "transient"}})
            )
            with pytest.raises(ArkAPIStatusError):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 3

    @pytest.mark.parametrize("status", _NON_RETRYABLE_STATUSES)
    async def test_ark_image_non_retryable_4xx_sends_single_attempt(self, tmp_path: Path, status: int):
        backend = ArkImageBackend(api_key="ark-k", base_url="https://ark.test/api/v3")
        with capture_http() as router, bounded_poll_clock():
            route = router.post("https://ark.test/api/v3/images/generations").mock(
                return_value=httpx.Response(status, json={"error": {"message": "rejected"}})
            )
            with pytest.raises(ArkAPIStatusError):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 1

    @pytest.mark.parametrize("status", _RETRYABLE_STATUSES)
    async def test_gemini_image_retryable_status_sends_three_attempts(self, tmp_path: Path, status: int):
        backend = GeminiImageBackend(
            backend_type="aistudio",
            api_key="gem-k",
            base_url="https://gemini.test",
            image_model="gemini-3.1-flash-image",
            rate_limiter=RateLimiter(request_gap=0),
            transport_layer=PathPrefixRewrite("/", "/"),
        )
        url = "https://gemini.test/v1beta/models/gemini-3.1-flash-image:generateContent"
        with capture_http() as router, bounded_poll_clock():
            route = router.post(url).mock(
                return_value=httpx.Response(status, json={"error": {"code": status, "message": "transient"}})
            )
            with pytest.raises(genai_errors.APIError):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 3

    @pytest.mark.parametrize("status", _NON_RETRYABLE_STATUSES)
    async def test_gemini_image_non_retryable_4xx_sends_single_attempt(self, tmp_path: Path, status: int):
        backend = GeminiImageBackend(
            backend_type="aistudio",
            api_key="gem-k",
            base_url="https://gemini.test",
            image_model="gemini-3.1-flash-image",
            rate_limiter=RateLimiter(request_gap=0),
            transport_layer=PathPrefixRewrite("/", "/"),
        )
        url = "https://gemini.test/v1beta/models/gemini-3.1-flash-image:generateContent"
        with capture_http() as router, bounded_poll_clock():
            route = router.post(url).mock(
                return_value=httpx.Response(status, json={"error": {"code": status, "message": "rejected"}})
            )
            with pytest.raises(genai_errors.APIError):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "out.png"))
        assert route.call_count == 1

    @pytest.mark.parametrize("status", [429, 502, 503])
    async def test_openai_audio_retryable_status_sends_three_attempts(self, tmp_path: Path, status: int):
        backend = OpenAIAudioBackend(api_key="sk-test", model="tts-1", base_url="https://openai.test/v1")
        with capture_http() as router, bounded_poll_clock():
            route = router.post("https://openai.test/v1/audio/speech").mock(
                return_value=httpx.Response(status, json={"error": {"message": "transient"}})
            )
            with pytest.raises(OpenAIAPIStatusError):
                await backend.synthesize(
                    AudioSynthesisRequest(text="hello", output_path=tmp_path / "out.mp3", voice="alloy")
                )
        assert route.call_count == 3

    @pytest.mark.parametrize("status", _NON_RETRYABLE_STATUSES)
    async def test_openai_audio_non_retryable_4xx_sends_single_attempt(self, tmp_path: Path, status: int):
        backend = OpenAIAudioBackend(api_key="sk-test", model="tts-1", base_url="https://openai.test/v1")
        with capture_http() as router, bounded_poll_clock():
            route = router.post("https://openai.test/v1/audio/speech").mock(
                return_value=httpx.Response(status, json={"error": {"message": "rejected"}})
            )
            with pytest.raises(OpenAIAPIStatusError):
                await backend.synthesize(
                    AudioSynthesisRequest(text="hello", output_path=tmp_path / "out.mp3", voice="alloy")
                )
        assert route.call_count == 1

    @pytest.mark.usefixtures("_reap_grpc_aio_poller")
    async def test_grok_image_grpc_retryable_and_non_retryable_counts(self, tmp_path: Path):
        async def _abort_unavailable(_attempt: int, context: grpc.aio.ServicerContext):
            await context.abort(grpc.StatusCode.UNAVAILABLE, "unavailable")

        async def _abort_invalid(_attempt: int, context: grpc.aio.ServicerContext):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "bad prompt")

        async with _grok_loopback_grpc(on_generate_image=_abort_unavailable) as (client, counts):
            with captured_grok_clients("lib.backends.image_backends.grok", client), bounded_poll_clock():
                backend = GrokImageBackend(api_key="xai-k")
                with pytest.raises(grpc.aio.AioRpcError):
                    await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "u.png"))
        assert counts["generate_image"] == 3

        async with _grok_loopback_grpc(on_generate_image=_abort_invalid) as (client, counts):
            with captured_grok_clients("lib.backends.image_backends.grok", client), bounded_poll_clock():
                backend = GrokImageBackend(api_key="xai-k")
                with pytest.raises(grpc.aio.AioRpcError):
                    await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "i.png"))
        assert counts["generate_image"] == 1

    @pytest.mark.usefixtures("_reap_grpc_aio_poller")
    async def test_grok_video_grpc_submit_retry_and_poll_isolation(self, tmp_path: Path):
        async def _start_succeeds_on_third(attempt: int, context: grpc.aio.ServicerContext):
            if attempt < 3:
                await context.abort(grpc.StatusCode.UNAVAILABLE, "transient start")
            return deferred_pb2.StartDeferredResponse(request_id="grok-vid-1")

        async def _poll_transient_then_done(attempt: int, context: grpc.aio.ServicerContext):
            if attempt == 1:
                await context.abort(grpc.StatusCode.UNAVAILABLE, "transient poll")
            return video_pb2.GetDeferredVideoResponse(
                status=deferred_pb2.DeferredStatus.DONE,
                response=video_pb2.VideoResponse(
                    video=video_pb2.GeneratedVideo(url="https://cdn.grok.test/vid.mp4", duration=5)
                ),
            )

        async with _grok_loopback_grpc(
            on_generate_video=_start_succeeds_on_third,
            on_get_video=_poll_transient_then_done,
        ) as (client, counts):
            with (
                captured_grok_clients("lib.backends.video_backends.grok", client),
                capture_http() as router,
                bounded_poll_clock(),
            ):
                dl = router.get("https://cdn.grok.test/vid.mp4").mock(
                    side_effect=[httpx.Response(503, text="cdn down"), httpx.Response(200, content=b"grok-mp4")]
                )
                result = await GrokVideoBackend(api_key="xai-k").generate(
                    VideoGenerationRequest(prompt="cat", output_path=tmp_path / "gv.mp4", duration_seconds=5)
                )
        assert counts["generate_video"] == 3
        assert counts["get_video"] == 2
        assert dl.call_count == 2
        assert result.video_path.read_bytes() == b"grok-mp4"

        async def _start_invalid(_attempt: int, context: grpc.aio.ServicerContext):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "bad prompt")

        async with _grok_loopback_grpc(on_generate_video=_start_invalid) as (client, counts):
            with (
                captured_grok_clients("lib.backends.video_backends.grok", client),
                bounded_poll_clock(),
                pytest.raises(grpc.aio.AioRpcError),
            ):
                await GrokVideoBackend(api_key="xai-k").generate(
                    VideoGenerationRequest(prompt="cat", output_path=tmp_path / "gv_bad.mp4", duration_seconds=5)
                )
        assert counts["generate_video"] == 1


class TestRetrievalFailureNeverResubmits:
    """AC2：生成成功后在轮询、二次取件或产物下载阶段遇到超时或 5xx 时，提交请求仅发生 1 次。"""

    @pytest.mark.parametrize(
        "download_failure",
        [httpx.ReadTimeout("download timeout"), httpx.Response(503, text="cdn error")],
        ids=["timeout", "5xx"],
    )
    async def test_dashscope_image_download_failure_never_resubmits(self, tmp_path: Path, download_failure):
        backend = DashScopeImageBackend(api_key="ds-k", base_url="https://dashscope.test/api/v1")
        with capture_http() as router, bounded_poll_clock():
            submit = router.post("https://dashscope.test/api/v1/services/aigc/multimodal-generation/generation").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "output": {"choices": [{"message": {"content": [{"image": "https://cdn.ds.test/out.png"}]}}]}
                    },
                )
            )
            dl = router.get("https://cdn.ds.test/out.png").mock(
                side_effect=[download_failure, httpx.Response(200, content=image_bytes())]
            )
            result = await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "ds.png"))
        assert submit.call_count == 1
        assert dl.call_count == 2
        assert result.image_path.is_file()

        with capture_http() as router, bounded_poll_clock():
            submit_exhaust = router.post(
                "https://dashscope.test/api/v1/services/aigc/multimodal-generation/generation"
            ).mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "output": {"choices": [{"message": {"content": [{"image": "https://cdn.ds.test/fail.png"}]}}]}
                    },
                )
            )
            dl_exhaust = router.get("https://cdn.ds.test/fail.png").mock(
                side_effect=download_failure if isinstance(download_failure, Exception) else None,
                return_value=None if isinstance(download_failure, Exception) else download_failure,
            )
            with pytest.raises((RuntimeError, TimeoutError)):
                await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "ds_fail.png"))
        assert submit_exhaust.call_count == 1
        assert dl_exhaust.call_count >= 2

    @pytest.mark.parametrize(
        "download_failure",
        [httpx.ReadTimeout("download timeout"), httpx.Response(502, text="bad gateway")],
        ids=["timeout", "5xx"],
    )
    @pytest.mark.usefixtures("_reap_grpc_aio_poller")
    async def test_grok_image_download_failure_never_resubmits(self, tmp_path: Path, download_failure):
        async def _return_url(_attempt: int, _context: grpc.aio.ServicerContext):
            return image_pb2.ImageResponse(
                images=[image_pb2.GeneratedImage(url="https://cdn.grok.test/out.png", respect_moderation=True)]
            )

        async with _grok_loopback_grpc(on_generate_image=_return_url) as (client, counts):
            with (
                captured_grok_clients("lib.backends.image_backends.grok", client),
                capture_http() as router,
                bounded_poll_clock(),
            ):
                dl = router.get("https://cdn.grok.test/out.png").mock(
                    side_effect=[download_failure, httpx.Response(200, content=image_bytes())]
                )
                result = await GrokImageBackend(api_key="xai-k").generate(
                    ImageGenerationRequest(prompt="cat", output_path=tmp_path / "grok.png")
                )
        assert counts["generate_image"] == 1
        assert dl.call_count == 2
        assert result.image_path.is_file()

    @pytest.mark.parametrize(
        "download_failure",
        [httpx.ReadTimeout("download timeout"), httpx.Response(503, text="cdn down")],
        ids=["timeout", "5xx"],
    )
    async def test_openai_image_url_branch_download_failure_never_resubmits(self, tmp_path: Path, download_failure):
        backend = OpenAIImageBackend(api_key="sk-test", base_url="https://openai.test/v1")
        with capture_http() as router, bounded_poll_clock():
            submit = router.post("https://openai.test/v1/images/generations").mock(
                return_value=httpx.Response(200, json={"data": [{"url": "https://cdn.openai.test/out.png"}]})
            )
            dl = router.get("https://cdn.openai.test/out.png").mock(
                side_effect=[download_failure, httpx.Response(200, content=image_bytes())]
            )
            result = await backend.generate(ImageGenerationRequest(prompt="cat", output_path=tmp_path / "oa.png"))
        assert submit.call_count == 1
        assert dl.call_count == 2
        assert result.image_path.is_file()

    @pytest.mark.parametrize(
        "retrieval_failure",
        [httpx.ReadTimeout("retrieval timeout"), httpx.Response(503, text="upstream busy")],
        ids=["timeout", "5xx"],
    )
    async def test_dashscope_async_video_poll_and_download_failure_never_resubmits(
        self, tmp_path: Path, retrieval_failure
    ):
        backend = DashScopeVideoBackend(api_key="ds-k", base_url="https://dashscope.test/api/v1")
        with capture_http() as router, bounded_poll_clock():
            submit = router.post("https://dashscope.test/api/v1/services/aigc/video-generation/video-synthesis").mock(
                return_value=httpx.Response(200, json={"output": {"task_id": "ds-job-4287"}})
            )
            poll = router.get("https://dashscope.test/api/v1/tasks/ds-job-4287").mock(
                side_effect=[
                    retrieval_failure,
                    httpx.Response(
                        200,
                        json={"output": {"task_status": "SUCCEEDED", "video_url": "https://cdn.ds.test/vid.mp4"}},
                    ),
                ]
            )
            dl = router.get("https://cdn.ds.test/vid.mp4").mock(
                side_effect=[retrieval_failure, httpx.Response(200, content=b"fake-mp4")]
            )
            result = await backend.generate(
                VideoGenerationRequest(prompt="cat running", output_path=tmp_path / "out.mp4", duration_seconds=5)
            )
        assert submit.call_count == 1
        assert poll.call_count == 2
        assert dl.call_count == 2
        assert result.video_path.read_bytes() == b"fake-mp4"


class TestExternalImageLeaseCrossAttemptAmbiguity:
    """跨重试尝试存在歧义失败（如首次超时 → 二次 400）时，租约保持 ambiguous 不得提前释放。"""

    async def test_timeout_followed_by_400_retains_ambiguous_lease(self, tmp_path: Path):
        outcomes: list[ExternalImageLeaseOutcome] = []

        class _FakeSupplyAdapter:
            async def ensure_ready(self, session_factory: Any) -> None:
                del session_factory

            async def issue_url_for_path(
                self,
                session_factory: Any,
                *,
                path: Path,
                holder_kind: str,
                holder_id: str,
                data_root: Path | None = None,
            ) -> tuple[str, str]:
                del session_factory, path, holder_kind, holder_id, data_root
                return "https://relay.test/img.png", "lease-1"

            async def mark_outcome(
                self,
                session_factory: Any,
                *,
                lease_ids: Any,
                outcome: ExternalImageLeaseOutcome,
            ) -> None:
                del session_factory, lease_ids
                outcomes.append(outcome)

        previous = get_external_image_supply_adapter()
        install_external_image_supply_adapter(_FakeSupplyAdapter())
        req = httpx.Request("POST", "https://provider.test/v1/images")
        attempts = 0

        async def _timeout_then_400() -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise httpx.ReadTimeout("read timed out", request=req)
            return httpx.Response(400, json={"error": {"message": "bad request"}}, request=req)

        async def _run_session() -> None:
            async with external_image_url_session(task_id="t-1", session_factory=object()) as session:
                await session.issue_url(tmp_path / "ref.png")
                session.mark_submitting()
                await submit_post(_timeout_then_400, provider="test-provider")

        try:
            with bounded_poll_clock(), pytest.raises(ProviderRejectedError):
                await _run_session()
        finally:
            if previous is not None:
                install_external_image_supply_adapter(previous)

        assert attempts == 2
        assert outcomes == ["ambiguous"]
