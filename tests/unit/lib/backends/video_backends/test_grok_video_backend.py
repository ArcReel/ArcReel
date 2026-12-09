"""GrokVideoBackend 契约测试（gRPC 客户端注入 + capture_http() 成片下载拦截）。"""

import asyncio
from collections.abc import Awaitable, Callable, Generator
from contextlib import asynccontextmanager, contextmanager, suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from xai_sdk.proto import deferred_pb2, video_pb2

from arcreel_market_core.video_backend_contract import (
    VideoCapabilityError,
    VideoGenerationRequest,
)
from lib.backends.providers import PROVIDER_GROK
from lib.backends.video_backends.grok import (
    GROK_BACKENDS,
    GrokVideoBackend,
)
from lib.infra.retry import bind_clock
from tests.factories import image_bytes
from tests.fakes import bounded_poll_clock, captured_grok_clients
from tests.http_capture import HttpMockRoute, capture_http

_VIDEO_URL = "https://vidgen.x.ai/test/video.mp4"


def _done_poll_response(url: str = _VIDEO_URL, duration: int = 5):
    return video_pb2.GetDeferredVideoResponse(
        status=deferred_pb2.DeferredStatus.DONE,
        response=video_pb2.VideoResponse(video=video_pb2.GeneratedVideo(url=url, duration=duration)),
    )


class _FakeGrokVideoService:
    def __init__(
        self,
        *,
        request_id: str = "req-1",
        poll_response: Any = None,
        get_handler: Callable[[str], Awaitable[Any]] | None = None,
    ) -> None:
        self._request_id = request_id
        self._poll_response = poll_response if poll_response is not None else _done_poll_response()
        self._get_handler = get_handler
        self.start_calls: list[dict[str, Any]] = []
        self.get_calls: list[str] = []

    async def start(self, **kwargs: Any):
        self.start_calls.append(kwargs)
        return deferred_pb2.StartDeferredResponse(request_id=self._request_id)

    async def get(self, request_id: str):
        self.get_calls.append(request_id)
        if self._get_handler is not None:
            return await self._get_handler(request_id)
        return self._poll_response


class _FakeGrokClient:
    def __init__(self, video: _FakeGrokVideoService) -> None:
        self.video = video


class _StepClock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.now += delay


@contextmanager
def _video_download(url: str = _VIDEO_URL, content: bytes = b"fake-video-data") -> Generator[HttpMockRoute]:
    with capture_http() as router:
        yield router.get(url).respond(200, content=content)


@contextmanager
def _grok_session(
    *,
    duration: int = 5,
    poll_response: Any = None,
    get_handler: Callable[[str], Awaitable[Any]] | None = None,
    download: bool = True,
) -> Generator[_FakeGrokVideoService]:
    service = _FakeGrokVideoService(
        poll_response=poll_response if poll_response is not None else _done_poll_response(duration=duration),
        get_handler=get_handler,
    )
    with captured_grok_clients("lib.backends.video_backends.grok", _FakeGrokClient(service)):
        if download:
            with _video_download():
                yield service
        else:
            yield service


def _png(path: Path) -> Path:
    path.write_bytes(image_bytes())
    return path


@pytest.fixture
def video_output_path(tmp_path: Path) -> Path:
    return tmp_path / "output.mp4"


class TestGrokVideoBackend:
    def test_missing_api_key_raises(self):
        with pytest.raises(ValueError, match="xAI API Key"):
            GrokVideoBackend(api_key=None)

    async def test_text_to_video_and_resolution_handling(self, video_output_path: Path):
        with _grok_session(duration=5) as svc:
            backend = GrokVideoBackend(api_key="test-key")
            result = await backend.generate(
                VideoGenerationRequest(
                    prompt="A cat walking",
                    output_path=video_output_path,
                    aspect_ratio="16:9",
                    duration_seconds=5,
                    resolution="720p",
                )
            )
            await backend.generate(
                VideoGenerationRequest(
                    prompt="No res",
                    output_path=video_output_path,
                    aspect_ratio="9:16",
                    duration_seconds=5,
                    resolution=None,
                )
            )

        assert result.provider == PROVIDER_GROK
        assert result.model == "grok-imagine-video"
        assert result.duration_seconds == 5
        assert result.video_path == video_output_path
        assert result.generate_audio is True
        assert svc.get_calls == ["req-1", "req-1"]

        first, second = svc.start_calls
        assert first["prompt"] == "A cat walking"
        assert first["model"] == "grok-imagine-video"
        assert first["duration"] == 5
        assert first["aspect_ratio"] == "16:9"
        assert first["resolution"] == "720p"
        assert first["generate_audio"] is True
        assert "image_url" not in first
        assert "resolution" not in second
        assert second["aspect_ratio"] == "9:16"

    @pytest.mark.parametrize("generate_audio", [True, False])
    async def test_audio_intent_reaches_sdk_and_settlement(self, video_output_path: Path, generate_audio: bool):
        with _grok_session(duration=5) as svc:
            result = await GrokVideoBackend(api_key="test-key").generate(
                VideoGenerationRequest(
                    prompt="A cat walking",
                    output_path=video_output_path,
                    duration_seconds=5,
                    generate_audio=generate_audio,
                )
            )

        assert svc.start_calls[-1]["generate_audio"] is generate_audio
        assert result.generate_audio is generate_audio

    async def test_marks_resubmit_unsafe_once_start_creates_job_and_poll_failure_never_resubmits(
        self, video_output_path: Path
    ):
        unsafe_calls = 0

        def mark_unsafe() -> None:
            nonlocal unsafe_calls
            unsafe_calls += 1

        failed = video_pb2.GetDeferredVideoResponse(status=deferred_pb2.DeferredStatus.FAILED)
        with (
            _grok_session(poll_response=failed, download=False) as svc,
            bounded_poll_clock(),
            pytest.raises(RuntimeError, match="Video generation failed"),
        ):
            await GrokVideoBackend(api_key="test-key").generate(
                VideoGenerationRequest(
                    prompt="A cat walking",
                    output_path=video_output_path,
                    duration_seconds=5,
                    on_provider_resubmit_unsafe=mark_unsafe,
                )
            )

        assert unsafe_calls == 1
        assert len(svc.start_calls) == 1

    async def test_image_to_video(self, video_output_path: Path, tmp_path: Path):
        with _grok_session(duration=8) as svc:
            result = await GrokVideoBackend(api_key="test-key").generate(
                VideoGenerationRequest(
                    prompt="Animate this scene",
                    output_path=video_output_path,
                    start_image=_png(tmp_path / "start.png"),
                    duration_seconds=8,
                    resolution="720p",
                )
            )

        assert result.duration_seconds == 8
        assert svc.start_calls[-1]["image_url"].startswith("data:image/png;base64,")

    @pytest.mark.parametrize(
        ("raw_duration", "expected"),
        [
            (15, 15),
            ("15.0", 15),
            (7.8, 8),
            (4.4, 4),
            (0, 5),
            (-10, 5),
            (0.3, 5),
            ("unknown", 5),
            (float("inf"), 5),
            (1e100, 5),
            (86400.9, 5),
            (None, 5),
        ],
    )
    async def test_duration_narrowed_to_int_with_fallback(self, video_output_path: Path, raw_duration, expected):
        poll_response = SimpleNamespace(
            status=deferred_pb2.DeferredStatus.DONE,
            response=SimpleNamespace(url=_VIDEO_URL, duration=raw_duration),
        )
        with _grok_session(poll_response=poll_response):
            result = await GrokVideoBackend(api_key="test-key").generate(
                VideoGenerationRequest(
                    prompt="A cat walking",
                    output_path=video_output_path,
                    duration_seconds=5,
                    resolution="720p",
                )
            )
        assert result.duration_seconds == expected


class TestGrokPollingTimeouts:
    async def test_poll_timeout_follows_request_poll_timeout(self, tmp_path: Path):
        clock = _StepClock()
        pending = video_pb2.GetDeferredVideoResponse(status=deferred_pb2.DeferredStatus.PENDING)
        with (
            _grok_session(poll_response=pending, download=False),
            bind_clock(clock),
            pytest.raises(TimeoutError),
        ):
            await GrokVideoBackend(api_key="fixture").generate(
                VideoGenerationRequest(
                    prompt="cat", output_path=tmp_path / "out.mp4", duration_seconds=5, poll_timeout_seconds=7200
                )
            )
        assert clock.now == 7200

    async def test_hung_get_is_cancelled_by_rpc_timeout_without_resubmitting(self, tmp_path: Path):
        entered = asyncio.Event()
        cancelled = asyncio.Event()
        seen_timeouts: list[float] = []
        clock = _StepClock()

        @asynccontextmanager
        async def trigger_timeout_on_enter(seconds: float):
            seen_timeouts.append(seconds)
            task = asyncio.current_task()
            assert task is not None

            async def _cancel_after_enter() -> None:
                await entered.wait()
                clock.now += seconds
                task.cancel()

            canceller = asyncio.create_task(_cancel_after_enter())
            try:
                yield
            except asyncio.CancelledError as exc:
                if not canceller.done():
                    raise
                raise TimeoutError("simulated rpc timeout") from exc
            finally:
                if not canceller.done():
                    canceller.cancel()
                    with suppress(asyncio.CancelledError):
                        await canceller

        async def hung_get(_request_id: str):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        with _grok_session(get_handler=hung_get, download=False) as svc, bind_clock(clock):
            backend = GrokVideoBackend(api_key="fixture", poll_rpc_timeout=trigger_timeout_on_enter)
            with pytest.raises(TimeoutError):
                await backend.generate(
                    VideoGenerationRequest(
                        prompt="cat", output_path=tmp_path / "out.mp4", duration_seconds=5, poll_timeout_seconds=30
                    )
                )

        assert seen_timeouts == [60.0]
        assert cancelled.is_set()
        assert len(svc.start_calls) == 1
        assert len(svc.get_calls) == 1

    async def test_in_flight_get_crossing_poll_deadline_accepts_done_result(self, tmp_path: Path):
        clock = _StepClock()
        done_result = _done_poll_response()

        async def slow_done_get(_request_id: str):
            clock.now += 15.0
            return done_result

        with _grok_session(get_handler=slow_done_get) as svc, bind_clock(clock):
            result = await GrokVideoBackend(api_key="fixture").generate(
                VideoGenerationRequest(
                    prompt="cat", output_path=tmp_path / "out.mp4", duration_seconds=5, poll_timeout_seconds=10
                )
            )
        assert result.video_path.read_bytes() == b"fake-video-data"
        assert len(svc.start_calls) == 1
        assert len(svc.get_calls) == 1


class TestGrokVideo15Models:
    async def test_1_5_sends_end_image_as_last_frame(self, video_output_path: Path, tmp_path: Path):
        with _grok_session() as svc:
            backend = GrokVideoBackend(api_key="test-key", model="grok-imagine-video-1.5")
            await backend.generate(
                VideoGenerationRequest(
                    prompt="Dolly",
                    output_path=video_output_path,
                    start_image=_png(tmp_path / "start.png"),
                    end_image=_png(tmp_path / "end.png"),
                    duration_seconds=8,
                    resolution="720p",
                )
            )

        first = svc.start_calls[0]
        assert first["image_url"].startswith("data:image/png;base64,")
        assert first["last_frame_url"].startswith("data:image/png;base64,")

    @pytest.mark.parametrize("model", ["grok-imagine-video", "grok-imagine-video-1.5"])
    async def test_reference_only_route_succeeds_at_720p(self, video_output_path: Path, tmp_path: Path, model: str):
        with _grok_session() as svc:
            await GrokVideoBackend(api_key="test-key", model=model).generate(
                VideoGenerationRequest(
                    prompt="Ref",
                    output_path=video_output_path,
                    reference_images=[_png(tmp_path / "ref.png")],
                    duration_seconds=8,
                    resolution="720p",
                )
            )

        call = svc.start_calls[0]
        assert call["model"] == model
        assert call["resolution"] == "720p"
        assert len(call["reference_image_urls"]) == 1

    @pytest.mark.parametrize("endpoint", ["grok-video-classic", "grok-video-mixed"])
    async def test_endpoint_request_metering_and_mixed_inputs_ignore_model_name(self, endpoint: str, tmp_path: Path):
        image = _png(tmp_path / "in.png")
        plain_req = VideoGenerationRequest(prompt="test", output_path=tmp_path / "out.mp4", duration_seconds=5)
        mixed_req = VideoGenerationRequest(
            prompt="test",
            output_path=tmp_path / "out.mp4",
            resolution="720p",
            start_image=image,
            reference_images=[image],
        )

        for model in ("opaque-id", "grok-imagine-video-1.5"):
            with _grok_session() as svc:
                backend = GROK_BACKENDS[endpoint](api_key="test", model=model)
                result = await backend.generate(plain_req)
            sent = svc.start_calls[-1]
            assert (sent["model"], sent["duration"], sent["generate_audio"]) == (model, 5, True)
            usage = backend.metered_usage(model, plain_req, result)
            assert usage.quantities["output_seconds"] == 5
            assert usage.dimensions["audio"] is True

            with _grok_session() as svc2:
                backend2 = GROK_BACKENDS[endpoint](api_key="test", model=model)
                if endpoint == "grok-video-classic":
                    with pytest.raises(VideoCapabilityError) as exc:
                        await backend2.generate(mixed_req)
                    assert exc.value.code == "video_reference_images_with_frames_unsupported"
                    assert svc2.start_calls == []
                else:
                    result2 = await backend2.generate(mixed_req)
                    assert svc2.start_calls[-1]["image_url"].startswith("data:image/png;base64,")
                    assert len(svc2.start_calls[-1]["reference_image_urls"]) == 1
                    assert result2.video_path.read_bytes() == b"fake-video-data"
