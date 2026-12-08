"""Grok 回环 RPC 提交与取件回归测试。"""

from __future__ import annotations

import gc
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path

import grpc
import httpx2
import pytest
from xai_sdk.proto import deferred_pb2, image_pb2, image_pb2_grpc, video_pb2, video_pb2_grpc

from arcreel_market_core.video_backend_contract import VideoGenerationRequest
from lib.backends.grok_shared import LazyGrokClient, create_grok_client
from lib.backends.image_backends.base import ImageGenerationRequest
from lib.backends.image_backends.grok import GrokImageBackend
from lib.backends.video_backends.grok import GrokVideoBackend
from tests.factories import image_bytes
from tests.fakes import bounded_poll_clock, captured_grok_clients
from tests.http_capture import capture_http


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


@pytest.mark.usefixtures("_reap_grpc_aio_poller")
async def test_grok_image_grpc_retryable_and_non_retryable_counts(tmp_path: Path):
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
async def test_grok_video_grpc_submit_retry_and_poll_isolation(tmp_path: Path):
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
                side_effect=[httpx2.Response(503, text="cdn down"), httpx2.Response(200, content=b"grok-mp4")]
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


@pytest.mark.parametrize(
    "download_failure",
    [httpx2.ReadTimeout("download timeout"), httpx2.Response(502, text="bad gateway")],
    ids=["timeout", "5xx"],
)
@pytest.mark.usefixtures("_reap_grpc_aio_poller")
async def test_grok_image_download_failure_never_resubmits(tmp_path: Path, download_failure):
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
                side_effect=[download_failure, httpx2.Response(200, content=image_bytes())]
            )
            result = await GrokImageBackend(api_key="xai-k").generate(
                ImageGenerationRequest(prompt="cat", output_path=tmp_path / "grok.png")
            )
    assert counts["generate_image"] == 1
    assert dl.call_count == 2
    assert result.image_path.is_file()
