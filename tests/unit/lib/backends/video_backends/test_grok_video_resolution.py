"""测试 GrokVideoBackend 对 resolution=None 与轮询超时的处理（对照 #387 回归）。"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from xai_sdk.proto import deferred_pb2, video_pb2

from arcreel_market_core.video_backend_contract import VideoGenerationRequest
from lib.backends.video_backends.grok import GrokVideoBackend
from lib.infra.retry import bind_clock


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.now += delay


def _make_backend():
    backend = GrokVideoBackend.__new__(GrokVideoBackend)
    backend._client = MagicMock()
    backend._model = "grok-imagine-video"
    backend._capabilities = set()
    return backend


@pytest.mark.asyncio
async def test_resolution_none_not_in_generate_kwargs(tmp_path):
    backend = _make_backend()
    captured: dict = {}

    async def fake_start(**kwargs):
        captured.update(kwargs)
        raise RuntimeError("stop")

    backend._client.video.start = fake_start
    req = VideoGenerationRequest(
        prompt="x",
        output_path=tmp_path / "o.mp4",
        aspect_ratio="9:16",
        duration_seconds=5,
        resolution=None,
    )
    with pytest.raises(RuntimeError):
        await backend._start_video(req)

    assert "resolution" not in captured
    assert captured["aspect_ratio"] == "9:16"
    assert captured["duration"] == 5


@pytest.mark.asyncio
async def test_resolution_passed_when_set(tmp_path):
    backend = _make_backend()
    captured: dict = {}

    async def fake_start(**kwargs):
        captured.update(kwargs)
        raise RuntimeError("stop")

    backend._client.video.start = fake_start
    req = VideoGenerationRequest(
        prompt="x",
        output_path=tmp_path / "o.mp4",
        aspect_ratio="9:16",
        duration_seconds=5,
        resolution="720p",
    )
    with pytest.raises(RuntimeError):
        await backend._start_video(req)

    assert captured["resolution"] == "720p"


@pytest.mark.asyncio
async def test_poll_timeout_follows_the_request_poll_timeout(tmp_path):
    """轮询超时仍取请求快照里的全局设置，否则该设置独独对 Grok 不生效。"""
    backend = _make_backend()
    backend._client.video.get = AsyncMock(
        return_value=video_pb2.GetDeferredVideoResponse(status=deferred_pb2.DeferredStatus.PENDING)
    )
    clock = _Clock()
    with bind_clock(clock), pytest.raises(TimeoutError):
        await backend._poll_video("req-1", poll_timeout_seconds=7200)

    assert clock.now == 7200
