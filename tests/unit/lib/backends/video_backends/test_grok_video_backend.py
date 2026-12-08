"""GrokVideoBackend 单元测试。"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2
import pytest
from xai_sdk.proto import deferred_pb2, video_pb2

from arcreel_market_core.video_backend_contract import (
    ReferenceAudioMode,
    VideoAudioMode,
    VideoCapabilityError,
    VideoGenerationRequest,
)
from lib.backends.providers import PROVIDER_GROK
from tests.factories import image_bytes
from tests.fakes import bounded_poll_clock
from tests.http_capture import HttpMockRoute, capture_http


def _done_poll_response(url: str = "https://vidgen.x.ai/test/video.mp4", duration: int = 5):
    return video_pb2.GetDeferredVideoResponse(
        status=deferred_pb2.DeferredStatus.DONE,
        response=video_pb2.VideoResponse(video=video_pb2.GeneratedVideo(url=url, duration=duration)),
    )


def _mock_video_client(
    url: str = "https://vidgen.x.ai/test/video.mp4",
    duration: int = 5,
    *,
    request_id: str = "req-1",
    poll_response: object | None = None,
) -> MagicMock:
    mock_video = MagicMock()
    mock_video.start = AsyncMock(return_value=deferred_pb2.StartDeferredResponse(request_id=request_id))
    mock_video.get = AsyncMock(
        return_value=poll_response if poll_response is not None else _done_poll_response(url=url, duration=duration)
    )
    mock_client = MagicMock()
    mock_client.video = mock_video
    return mock_client


@contextmanager
def _video_download(url: str, content: bytes) -> Generator[HttpMockRoute]:
    """成片下载的出站流：base 层用真实 httpx2 流式取字节，走 capture_http() 在 transport 层拦截。"""
    with capture_http() as router:
        yield router.get(url).mock(return_value=httpx2.Response(200, content=content))


@pytest.fixture
def video_output_path(tmp_path: Path) -> Path:
    return tmp_path / "output.mp4"


class TestGrokVideoBackend:
    @patch("lib.backends.video_backends.grok.create_grok_client")
    def test_name_and_model(self, mock_create):
        from lib.backends.video_backends.grok import GrokVideoBackend

        backend = GrokVideoBackend(api_key="test-key")
        assert backend.name == PROVIDER_GROK
        assert backend.model == "grok-imagine-video"

    @patch("lib.backends.video_backends.grok.create_grok_client")
    def test_capabilities(self, mock_create):
        from lib.backends.video_backends.grok import GrokVideoBackend

        backend = GrokVideoBackend(api_key="test-key")
        assert backend.video_capabilities.max_reference_images is None

    @patch("lib.backends.video_backends.grok.create_grok_client")
    def test_custom_model(self, mock_create):
        from lib.backends.video_backends.grok import GrokVideoBackend

        backend = GrokVideoBackend(api_key="test-key", model="grok-imagine-video-2")
        assert backend.model == "grok-imagine-video-2"

    def test_missing_api_key_raises(self):
        from lib.backends.video_backends.grok import GrokVideoBackend

        with pytest.raises(ValueError, match="xAI API Key"):
            GrokVideoBackend(api_key=None)

    async def test_text_to_video(self, video_output_path: Path):
        from lib.backends.video_backends.grok import GrokVideoBackend

        url = "https://vidgen.x.ai/test/video.mp4"
        mock_client = _mock_video_client(url=url, duration=5)

        with patch("lib.backends.video_backends.grok.create_grok_client", return_value=mock_client):
            backend = GrokVideoBackend(api_key="test-key")

            with _video_download(url, b"fake-video-data"):
                request = VideoGenerationRequest(
                    prompt="A cat walking",
                    output_path=video_output_path,
                    aspect_ratio="16:9",
                    duration_seconds=5,
                    resolution="720p",
                )

                result = await backend.generate(request)

            assert result.provider == PROVIDER_GROK
            assert result.model == "grok-imagine-video"
            assert result.duration_seconds == 5
            assert result.video_path == video_output_path

            mock_client.video.start.assert_awaited_once()
            mock_client.video.get.assert_awaited_once_with("req-1")
            call_kwargs = mock_client.video.start.call_args[1]
            assert call_kwargs["prompt"] == "A cat walking"
            assert call_kwargs["model"] == "grok-imagine-video"
            assert call_kwargs["duration"] == 5
            assert call_kwargs["aspect_ratio"] == "16:9"
            assert call_kwargs["resolution"] == "720p"
            assert "image_url" not in call_kwargs

    @pytest.mark.parametrize("generate_audio", [True, False])
    async def test_audio_intent_reaches_sdk_and_settlement(self, video_output_path: Path, generate_audio: bool):
        """音轨开关原样下发为 SDK 的 generate_audio，结算按实际下发值记录，关闭即落无声。"""
        from lib.backends.video_backends.grok import GrokVideoBackend

        url = "https://vidgen.x.ai/test/video.mp4"
        mock_client = _mock_video_client(url=url, duration=5)

        with patch("lib.backends.video_backends.grok.create_grok_client", return_value=mock_client):
            backend = GrokVideoBackend(api_key="test-key")

            with _video_download(url, b"fake-video-data"):
                request = VideoGenerationRequest(
                    prompt="A cat walking",
                    output_path=video_output_path,
                    duration_seconds=5,
                    generate_audio=generate_audio,
                )
                result = await backend.generate(request)

        assert mock_client.video.start.call_args[1]["generate_audio"] is generate_audio
        assert result.generate_audio is generate_audio

    async def test_default_request_keeps_audio(self, video_output_path: Path):
        """请求不声明音轨意图时保持有声：下发 True，结算记录有声。"""
        from lib.backends.video_backends.grok import GrokVideoBackend

        url = "https://vidgen.x.ai/test/video.mp4"
        mock_client = _mock_video_client(url=url, duration=5)

        with patch("lib.backends.video_backends.grok.create_grok_client", return_value=mock_client):
            backend = GrokVideoBackend(api_key="test-key")

            with _video_download(url, b"fake-video-data"):
                request = VideoGenerationRequest(
                    prompt="A cat walking", output_path=video_output_path, duration_seconds=5
                )
                result = await backend.generate(request)

        assert mock_client.video.start.call_args[1]["generate_audio"] is True
        assert result.generate_audio is True

    async def test_marks_resubmit_unsafe_once_start_creates_job_and_poll_failure_never_resubmits(
        self, video_output_path: Path
    ):
        from lib.backends.video_backends.grok import GrokVideoBackend

        mock_client = _mock_video_client()
        mock_client.video.get = AsyncMock(
            return_value=video_pb2.GetDeferredVideoResponse(status=deferred_pb2.DeferredStatus.FAILED)
        )
        resubmit_unsafe = MagicMock()

        with (
            patch("lib.backends.video_backends.grok.create_grok_client", return_value=mock_client),
            bounded_poll_clock(),
        ):
            backend = GrokVideoBackend(api_key="test-key")
            request = VideoGenerationRequest(
                prompt="A cat walking",
                output_path=video_output_path,
                duration_seconds=5,
                on_provider_resubmit_unsafe=resubmit_unsafe,
            )

            with pytest.raises(RuntimeError, match="Video generation failed"):
                await backend.generate(request)

        resubmit_unsafe.assert_called_once_with()
        assert mock_client.video.start.await_count == 1

    async def test_image_to_video(self, video_output_path: Path, tmp_path: Path):
        from lib.backends.video_backends.grok import GrokVideoBackend

        image_path = tmp_path / "start.png"
        image_path.write_bytes(image_bytes())

        url = "https://vidgen.x.ai/test/video.mp4"
        mock_client = _mock_video_client(url=url, duration=8)

        with patch("lib.backends.video_backends.grok.create_grok_client", return_value=mock_client):
            backend = GrokVideoBackend(api_key="test-key")

            with _video_download(url, b"fake-video-data"):
                request = VideoGenerationRequest(
                    prompt="Animate this scene",
                    output_path=video_output_path,
                    start_image=image_path,
                    duration_seconds=8,
                    resolution="720p",
                )

                result = await backend.generate(request)

            assert result.duration_seconds == 8

            call_kwargs = mock_client.video.start.call_args[1]
            assert "image_url" in call_kwargs
            assert call_kwargs["image_url"].startswith("data:image/png;base64,")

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
        """SDK 回报的 duration 未类型化：可解析数值收窄为 int 作为实际计费时长，否则回落请求时长。"""
        from lib.backends.video_backends.grok import GrokVideoBackend

        url = "https://vidgen.x.ai/test/video.mp4"
        poll_response = MagicMock(
            status=deferred_pb2.DeferredStatus.DONE,
            response=MagicMock(url=url, duration=raw_duration),
        )
        mock_client = _mock_video_client(url=url, poll_response=poll_response)

        with patch("lib.backends.video_backends.grok.create_grok_client", return_value=mock_client):
            backend = GrokVideoBackend(api_key="test-key")

            with _video_download(url, b"fake-video-data"):
                request = VideoGenerationRequest(
                    prompt="A cat walking",
                    output_path=video_output_path,
                    duration_seconds=5,
                    resolution="720p",
                )

                result = await backend.generate(request)

            assert result.duration_seconds == expected


def _png(path: Path) -> Path:
    path.write_bytes(image_bytes())
    return path


@contextmanager
def _grok_sdk(duration: int = 5) -> Generator[AsyncMock]:
    """替换 SDK client，产出 ``video.start`` mock 以便断言下发参数。"""
    url = "https://vidgen.x.ai/test/video.mp4"
    mock_client = _mock_video_client(url=url, duration=duration)
    with (
        patch("lib.backends.video_backends.grok.create_grok_client", return_value=mock_client),
        _video_download(url, b"fake-video-data"),
    ):
        yield mock_client.video.start


class TestGrokVideo15Models:
    """grok-imagine-video-1.5 / 1.5-lite 的能力声明与请求下发。"""

    async def test_reference_audio_rejected_before_submit(self, tmp_path: Path):
        """请求体没有参考音频字段，拒绝而不是丢弃后照常提交。"""
        from lib.backends.video_backends.grok import GrokVideoBackend

        audio = tmp_path / "voice.mp3"
        audio.write_bytes(b"ID3")
        with _grok_sdk() as generate:
            backend = GrokVideoBackend(api_key="test-key", model="grok-imagine-video-1.5")
            with pytest.raises(VideoCapabilityError) as exc:
                await backend.generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", reference_audio_files=[audio])
                )
        assert exc.value.code == "video_reference_audio_unsupported"
        generate.assert_not_awaited()

    @staticmethod
    def _effective(model: str):
        from lib.backends.backend_assembly.specs import builtin_video_capabilities_for_model

        return builtin_video_capabilities_for_model("grok", model)

    def test_1_5_declares_last_frame_and_reference_images(self):
        caps = self._effective("grok-imagine-video-1.5")
        assert caps.text_to_video is True
        assert caps.first_frame is True
        assert caps.last_frame is True
        assert caps.max_reference_images == 14
        assert caps.reference_audio_mode is ReferenceAudioMode.NONE
        assert caps.audio_track is VideoAudioMode.CONTROLLABLE

    def test_1_5_lite_declares_neither_reference_images_nor_last_frame(self):
        """官方只写了 lite 的文生与图生视频；真实调用带参考图返回 INVALID_ARGUMENT。"""
        caps = self._effective("grok-imagine-video-1.5-lite")
        assert caps.text_to_video is True
        assert caps.first_frame is True
        assert caps.last_frame is False
        assert caps.max_reference_images == 0
        assert caps.audio_track is VideoAudioMode.CONTROLLABLE

    def test_classic_model_keeps_rejecting_last_frame(self):
        caps = self._effective("grok-imagine-video")
        assert caps.last_frame is False
        assert caps.max_reference_images == 7

    @pytest.mark.parametrize("model", ["grok-imagine-video-1.5", "grok-imagine-video-1.5-lite"])
    async def test_1080p_reaches_sdk(self, video_output_path: Path, tmp_path: Path, model: str):
        """文生与图生按请求分辨率原样下发 1080p，模型名与音轨开关一并透传。"""
        from lib.backends.video_backends.grok import GrokVideoBackend

        with _grok_sdk() as generate:
            backend = GrokVideoBackend(api_key="test-key", model=model)
            result = await backend.generate(
                VideoGenerationRequest(
                    prompt="A cat walking",
                    output_path=video_output_path,
                    start_image=_png(tmp_path / "start.png"),
                    duration_seconds=5,
                    resolution="1080p",
                    generate_audio=False,
                )
            )

        kwargs = generate.call_args[1]
        assert kwargs["model"] == model
        assert kwargs["resolution"] == "1080p"
        assert kwargs["generate_audio"] is False
        assert kwargs["image_url"].startswith("data:image/png;base64,")
        assert result.model == model

    async def test_1_5_sends_end_image_as_last_frame(self, video_output_path: Path, tmp_path: Path):
        from lib.backends.video_backends.grok import GrokVideoBackend

        with _grok_sdk() as generate:
            backend = GrokVideoBackend(api_key="test-key", model="grok-imagine-video-1.5")
            await backend.generate(
                VideoGenerationRequest(
                    prompt="Dolly to the window",
                    output_path=video_output_path,
                    start_image=_png(tmp_path / "start.png"),
                    end_image=_png(tmp_path / "end.png"),
                    duration_seconds=8,
                    resolution="720p",
                )
            )

        kwargs = generate.call_args[1]
        assert kwargs["image_url"].startswith("data:image/png;base64,")
        assert kwargs["last_frame_url"].startswith("data:image/png;base64,")
        assert kwargs["resolution"] == "720p"

    @pytest.mark.parametrize(
        ("field", "code"),
        [("start_image", "video_start_image_unreadable"), ("reference_images", "video_reference_images_unreadable")],
    )
    async def test_missing_start_or_reference_image_fails_before_provider_call(
        self, video_output_path: Path, tmp_path: Path, field: str, code: str
    ):
        """首帧 / 参考图读不到不静默跳过：否则照常计费，成片却没用上用户给的图。"""
        from lib.backends.video_backends.grok import GrokVideoBackend

        missing = tmp_path / "missing.png"
        value = [missing] if field == "reference_images" else missing
        with _grok_sdk() as generate:
            backend = GrokVideoBackend(api_key="test-key", model="grok-imagine-video-1.5")
            with pytest.raises(VideoCapabilityError) as exc:
                await backend.generate(
                    VideoGenerationRequest(
                        prompt="Dolly to the window",
                        output_path=video_output_path,
                        duration_seconds=8,
                        **{field: value},
                    )
                )

        assert exc.value.code == code
        generate.assert_not_awaited()

    async def test_missing_end_image_fails_before_provider_call(self, video_output_path: Path, tmp_path: Path):
        """尾帧读不到不静默跳过：否则照常计费，成片却落不到分镜要求的结尾画面。"""
        from lib.backends.video_backends.grok import GrokVideoBackend

        with _grok_sdk() as generate:
            backend = GrokVideoBackend(api_key="test-key", model="grok-imagine-video-1.5")
            with pytest.raises(VideoCapabilityError) as exc:
                await backend.generate(
                    VideoGenerationRequest(
                        prompt="Dolly to the window",
                        output_path=video_output_path,
                        end_image=tmp_path / "missing.png",
                        duration_seconds=8,
                    )
                )

        assert exc.value.code == "video_end_image_unreadable"
        generate.assert_not_awaited()

    @pytest.mark.parametrize(
        ("model", "route"),
        [
            ("grok-imagine-video-1.5", "reference_images"),
            ("grok-imagine-video-1.5", "end_image"),
            ("grok-imagine-video", "reference_images"),
        ],
    )
    async def test_reference_route_rejects_1080p_before_provider_call(
        self, video_output_path: Path, tmp_path: Path, model: str, route: str
    ):
        """参考生视频（参考图，或首帧加尾帧）官方上限 720p：1080p 在付费调用前拒绝，也不收回付费窗口。"""
        from lib.backends.video_backends.grok import GrokVideoBackend

        by_reference = route == "reference_images"
        resubmit_unsafe = MagicMock()
        with _grok_sdk() as generate:
            backend = GrokVideoBackend(api_key="test-key", model=model)
            with pytest.raises(VideoCapabilityError) as exc:
                await backend.generate(
                    VideoGenerationRequest(
                        prompt="The model from <IMAGE_0> walks in",
                        output_path=video_output_path,
                        duration_seconds=8,
                        resolution="1080p",
                        reference_images=[_png(tmp_path / "ref.png")] if by_reference else None,
                        start_image=None if by_reference else _png(tmp_path / "start.png"),
                        end_image=None if by_reference else _png(tmp_path / "end.png"),
                        on_provider_resubmit_unsafe=resubmit_unsafe,
                    )
                )

        assert exc.value.code == "video_reference_resolution_unsupported"
        assert exc.value.params["max_resolution"] == "720p"
        generate.assert_not_awaited()
        resubmit_unsafe.assert_not_called()

    async def test_classic_rejects_first_frame_with_reference_images_before_provider_call(
        self, video_output_path: Path, tmp_path: Path
    ):
        """classic 官方拒收首帧与参考图并存：付费调用前拒绝，不两者一并下发。"""
        from lib.backends.video_backends.grok import GrokClassicVideoBackend

        resubmit_unsafe = MagicMock()
        with _grok_sdk() as generate:
            backend = GrokClassicVideoBackend(api_key="test-key", model="grok-imagine-video")
            with pytest.raises(VideoCapabilityError) as exc:
                await backend.generate(
                    VideoGenerationRequest(
                        prompt="The model from <IMAGE_1> walks in",
                        output_path=video_output_path,
                        start_image=_png(tmp_path / "start.png"),
                        reference_images=[_png(tmp_path / "ref.png")],
                        duration_seconds=8,
                        resolution="720p",
                        on_provider_resubmit_unsafe=resubmit_unsafe,
                    )
                )

        assert exc.value.code == "video_reference_images_with_frames_unsupported"
        generate.assert_not_awaited()
        resubmit_unsafe.assert_not_called()

    async def test_1_5_sends_first_frame_with_reference_images(self, video_output_path: Path, tmp_path: Path):
        """1.5 上首帧加参考图即钉住首帧的参考生视频，两者一并下发。"""
        from lib.backends.video_backends.grok import GrokMixedVideoBackend

        with _grok_sdk() as generate:
            backend = GrokMixedVideoBackend(api_key="test-key", model="grok-imagine-video-1.5")
            await backend.generate(
                VideoGenerationRequest(
                    prompt="The model from <IMAGE_1> walks in",
                    output_path=video_output_path,
                    start_image=_png(tmp_path / "start.png"),
                    reference_images=[_png(tmp_path / "ref.png")],
                    duration_seconds=8,
                    resolution="720p",
                )
            )

        kwargs = generate.call_args[1]
        assert kwargs["image_url"].startswith("data:image/png;base64,")
        assert len(kwargs["reference_image_urls"]) == 1

    @pytest.mark.parametrize("model", ["grok-imagine-video-1.5", "grok-imagine-video"])
    async def test_reference_route_at_720p_reaches_sdk(self, video_output_path: Path, tmp_path: Path, model: str):
        from lib.backends.video_backends.grok import GrokVideoBackend

        with _grok_sdk() as generate:
            backend = GrokVideoBackend(api_key="test-key", model=model)
            await backend.generate(
                VideoGenerationRequest(
                    prompt="The model from <IMAGE_0> walks in",
                    output_path=video_output_path,
                    reference_images=[_png(tmp_path / "ref.png")],
                    duration_seconds=8,
                    resolution="720p",
                )
            )

        kwargs = generate.call_args[1]
        assert kwargs["resolution"] == "720p"
        assert len(kwargs["reference_image_urls"]) == 1


@pytest.mark.parametrize("endpoint", ["grok-video-classic", "grok-video-mixed"])
async def test_endpoint_request_and_metering_ignore_name(endpoint, tmp_path):
    from lib.backends.video_backends.grok import GROK_BACKENDS

    request = VideoGenerationRequest(prompt="test", output_path=tmp_path / "out.mp4", duration_seconds=5)
    for model in ("opaque-id", "grok-imagine-video"):
        with _grok_sdk() as generate:
            backend = GROK_BACKENDS[endpoint](api_key="test", model=model)
            result = await backend.generate(request)
        sent = generate.await_args.kwargs
        assert (sent["model"], sent["duration"], sent["generate_audio"]) == (model, 5, True)
        usage = backend.metered_usage(model, request, result)
        assert usage.quantities["output_seconds"] == 5
        assert usage.dimensions["audio"] is True
        assert result.video_path.read_bytes() == b"fake-video-data"


@pytest.mark.parametrize("endpoint", ["grok-video-classic", "grok-video-mixed"])
async def test_mixed_inputs_follow_endpoint_after_model_rename(endpoint, tmp_path):
    from lib.backends.video_backends.grok import GROK_BACKENDS

    image = tmp_path / "in.png"
    image.write_bytes(image_bytes())
    request = VideoGenerationRequest(
        prompt="test", output_path=tmp_path / "out.mp4", resolution="720p", start_image=image, reference_images=[image]
    )
    for model in ("opaque-id", "grok-imagine-video-1.5"):
        with _grok_sdk() as generate:
            backend = GROK_BACKENDS[endpoint](api_key="test", model=model)
            if endpoint == "grok-video-classic":
                with pytest.raises(VideoCapabilityError) as exc:
                    await backend.generate(request)
                assert exc.value.code == "video_reference_images_with_frames_unsupported"
                generate.assert_not_awaited()
            else:
                result = await backend.generate(request)
                sent = generate.await_args.kwargs
                assert sent["image_url"].startswith("data:image/png;base64,")
                assert len(sent["reference_image_urls"]) == 1
                assert result.video_path.read_bytes() == b"fake-video-data"


async def test_hung_get_is_cancelled_by_rpc_timeout_without_resubmitting(tmp_path):
    import asyncio
    from contextlib import asynccontextmanager, suppress

    from lib.backends.video_backends.grok import _GROK_POLL_RPC_TIMEOUT_SECONDS, GrokVideoBackend
    from lib.infra.retry import bind_clock
    from tests.fakes import captured_grok_clients

    entered = asyncio.Event()
    cancelled = asyncio.Event()
    seen_timeouts: list[float] = []

    class _InstantClock:
        def __init__(self) -> None:
            self.now = 0.0

        def monotonic(self) -> float:
            return self.now

        async def sleep(self, delay: float) -> None:
            self.now += delay

    clock = _InstantClock()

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

    async def hung_get(request_id):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    client = _mock_video_client()
    client.video.get = AsyncMock(side_effect=hung_get)
    with captured_grok_clients("lib.backends.video_backends.grok", client), bind_clock(clock):
        backend = GrokVideoBackend(api_key="fixture", poll_rpc_timeout=trigger_timeout_on_enter)
        with pytest.raises(TimeoutError):
            await backend.generate(
                VideoGenerationRequest(
                    prompt="cat", output_path=tmp_path / "out.mp4", duration_seconds=5, poll_timeout_seconds=30
                )
            )
    assert seen_timeouts == [_GROK_POLL_RPC_TIMEOUT_SECONDS]
    assert cancelled.is_set()
    assert client.video.start.await_count == 1
    assert client.video.get.await_count == 1


async def test_in_flight_get_crossing_poll_deadline_accepts_done_result(tmp_path):
    from lib.backends.video_backends.grok import GrokVideoBackend
    from lib.infra.retry import bind_clock
    from tests.fakes import captured_grok_clients

    class _CrossingClock:
        def __init__(self) -> None:
            self.now = 0.0

        def monotonic(self) -> float:
            return self.now

        async def sleep(self, delay: float) -> None:
            self.now += delay

    clock = _CrossingClock()
    done_result = _done_poll_response()

    async def slow_done_get(request_id):
        clock.now += 15.0
        return done_result

    client = _mock_video_client()
    client.video.get = AsyncMock(side_effect=slow_done_get)
    with (
        captured_grok_clients("lib.backends.video_backends.grok", client),
        _video_download("https://vidgen.x.ai/test/video.mp4", b"fake-video-data"),
        bind_clock(clock),
    ):
        backend = GrokVideoBackend(api_key="fixture")
        result = await backend.generate(
            VideoGenerationRequest(
                prompt="cat", output_path=tmp_path / "out.mp4", duration_seconds=5, poll_timeout_seconds=10
            )
        )
    assert result.video_path.read_bytes() == b"fake-video-data"
    assert client.video.start.await_count == 1
    assert client.video.get.await_count == 1
