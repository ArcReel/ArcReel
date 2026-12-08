"""GeminiVideoBackend 单元测试 — mock genai SDK。"""

import asyncio
import io
import ssl
import threading
import time
import urllib.error
from email.message import Message
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from google.genai import errors as genai_errors

from arcreel_market_core.video_backend_contract import (
    ResumeExpiredError,
    VideoCapabilityError,
    VideoGenerationRequest,
    VideoGenerationResult,
)
from lib.backends.gemini_shared import GEMINI_DEFAULT_VIDEO_MODEL, VERTEX_SCOPES, gemini_http_options
from tests.factories import image_bytes
from tests.fakes import bounded_poll_clock, captured_provider_job_ids, captured_vertex_credentials
from tests.http_capture import PathPrefixRewrite, capture_http
from tests.unit.lib.backends.write_cancel_gate import GatedWritePath, WriteGate, cancel_during_write


@pytest.fixture(autouse=True)
def _isolate_host_google_mtls_env(monkeypatch, tmp_path):
    monkeypatch.delenv("GOOGLE_API_USE_CLIENT_CERTIFICATE", raising=False)
    monkeypatch.delenv("CLOUDSDK_CONTEXT_AWARE_USE_CLIENT_CERTIFICATE", raising=False)
    monkeypatch.delenv("GOOGLE_API_CERTIFICATE_CONFIG", raising=False)
    monkeypatch.delenv("CLOUDSDK_CONTEXT_AWARE_CERTIFICATE_CONFIG_FILE_PATH", raising=False)
    monkeypatch.setenv("CLOUDSDK_CONFIG", str(tmp_path / "empty-gcloud"))


class _RecordingRateLimiter:
    """限流器替身：记录每次取配额时报的模型名，不做等待。

    「按型号取配额」这个契约落在 ``acquired`` 记录的模型名上，而不是替身的调用对象。
    """

    def __init__(self) -> None:
        self.acquired: list[str] = []

    def acquire(self, model: str) -> None:
        self.acquired.append(model)

    async def acquire_async(self, model: str) -> None:
        self.acquired.append(model)


@pytest.fixture
def mock_rate_limiter():
    return _RecordingRateLimiter()


def _stream_to_destination(content: bytes = b"aistudio-bytes", *, fail_after: bytes | None = None):
    """``files.download`` 替身：与 SDK 一样把内容分块写进可写的 destination。

    ``fail_after`` 给定时先写入这段字节再抛错，模拟中途中断留下的截断文件。
    """

    def download(*, file, destination=None, config=None):
        assert hasattr(destination, "write"), "AI Studio 取件必须带 destination，不得把整段视频读进内存"
        if fail_after is not None:
            destination.write(fail_after)
            raise ConnectionError("download interrupted")
        destination.write(content)

    return download


def _far_deadline() -> float:
    return time.monotonic() + 3600


class _FakeUrlResponse(io.BytesIO):
    """``urlopen`` 返回值替身：可读正文加 ``headers``，``Content-Length`` 可与正文不符以模拟截断。"""

    def __init__(self, body: bytes, *, content_length: int | None = None) -> None:
        super().__init__(body)
        length = len(body) if content_length is None else content_length
        self.headers = Message()
        self.headers["Content-Length"] = str(length)


@pytest.fixture
def gemini_backend(mock_rate_limiter):
    """创建 aistudio 模式的 GeminiVideoBackend（mock genai SDK）。"""
    with patch("google.genai") as genai_mock, patch("google.genai.types"):
        from lib.backends.video_backends.gemini import GeminiVideoBackend

        b = GeminiVideoBackend(
            backend_type="aistudio",
            api_key="test-key",
            rate_limiter=mock_rate_limiter,
        )
        b._test_genai = genai_mock
        b._client = MagicMock()
        b._client.aio = MagicMock()
        b._client._api_client.vertexai = False
        b._client._api_client.async_request = AsyncMock(return_value=SimpleNamespace(body="{}"))
        b._client.files.download.side_effect = _stream_to_destination()
        yield b


class TestGeminiVideoBackendProperties:
    def test_name(self, gemini_backend):
        assert gemini_backend.name == "gemini-aistudio"
        gemini_backend._test_genai.Client.assert_called_once()
        kwargs = gemini_backend._test_genai.Client.call_args.kwargs
        assert kwargs["vertexai"] is False
        assert kwargs["api_key"] == "test-key"
        http_options = kwargs["http_options"]
        assert http_options["retry_options"] == {"attempts": 1}
        assert http_options["base_url"] == "https://generativelanguage.googleapis.com/"
        assert http_options["api_version"] == "v1beta"
        assert isinstance(http_options["client_args"]["verify"], ssl.SSLContext)
        assert isinstance(http_options["async_client_args"]["verify"], ssl.SSLContext)
        assert http_options["client_args"]["verify"] is not http_options["async_client_args"]["verify"]

    def test_video_capabilities_aistudio(self, gemini_backend):
        caps = gemini_backend.video_capabilities
        assert caps.last_frame is True
        assert caps.max_reference_images is None
        assert gemini_backend.model == GEMINI_DEFAULT_VIDEO_MODEL

    def test_vertex_backend_constructs_from_credentials_file(self, mock_rate_limiter, tmp_path):
        creds_file = tmp_path / "vertex_credentials.json"
        creds_file.write_text('{"project_id": "test-project"}')

        with (
            patch("google.genai") as genai_mock,
            patch("google.genai.types"),
            captured_vertex_credentials() as from_service_account_file,
        ):
            from lib.backends.video_backends.gemini import GeminiVideoBackend

            b = GeminiVideoBackend(
                backend_type="vertex",
                credentials_path=str(creds_file),
                rate_limiter=mock_rate_limiter,
            )
            assert b.name == "gemini-vertex"
            from_service_account_file.assert_called_once_with(str(creds_file), scopes=VERTEX_SCOPES)
            genai_mock.Client.assert_called_once()
            kwargs = genai_mock.Client.call_args.kwargs
            assert kwargs["vertexai"] is True
            assert kwargs["project"] == "test-project"
            assert kwargs["location"] == "global"
            assert kwargs["credentials"] is from_service_account_file.return_value
            http_options = kwargs["http_options"]
            assert http_options["retry_options"] == {"attempts": 1}
            assert http_options["base_url"] == "https://aiplatform.googleapis.com/"
            assert http_options["api_version"] == "v1beta1"
            assert isinstance(http_options["client_args"]["verify"], ssl.SSLContext)
            assert isinstance(http_options["async_client_args"]["verify"], ssl.SSLContext)
            assert http_options["client_args"]["verify"] is not http_options["async_client_args"]["verify"]

    def test_vertex_auto_enabled_workload_mtls_preserves_sdk_client_cert_discovery(self, monkeypatch, tmp_path):
        cert_config = tmp_path / "certificate_config.json"
        cert_config.write_text('{"cert_configs": {"workload": {"cert_path": "/tmp/cert.pem"}}}')
        monkeypatch.delenv("GOOGLE_API_USE_CLIENT_CERTIFICATE", raising=False)
        monkeypatch.setenv("GOOGLE_API_CERTIFICATE_CONFIG", str(cert_config))

        vertex_options = gemini_http_options(
            "https://aiplatform.googleapis.com/", None, api_version="v1beta1", vertexai=True
        )
        assert isinstance(vertex_options, dict)
        assert vertex_options == {
            "retry_options": {"attempts": 1},
            "base_url": "https://aiplatform.googleapis.com/",
            "api_version": "v1beta1",
        }
        aistudio_options = gemini_http_options(
            "https://generativelanguage.googleapis.com/", None, api_version="v1beta", vertexai=False
        )
        assert isinstance(aistudio_options, dict)
        client_args = aistudio_options.get("client_args")
        async_client_args = aistudio_options.get("async_client_args")
        assert isinstance(client_args, dict)
        assert isinstance(async_client_args, dict)
        assert isinstance(client_args.get("verify"), ssl.SSLContext)
        assert isinstance(async_client_args.get("verify"), ssl.SSLContext)
        assert client_args.get("verify") is not async_client_args.get("verify")


def _make_done_operation(video_uri="gs://bucket/video.mp4"):
    """构造一个已完成的 operation mock。"""
    mock_video = MagicMock()
    mock_video.uri = video_uri
    mock_video.video_bytes = b"fake-video-bytes"

    mock_generated = MagicMock()
    mock_generated.video = mock_video

    mock_response = MagicMock()
    mock_response.generated_videos = [mock_generated]

    mock_op = MagicMock()
    mock_op.done = True
    mock_op.response = mock_response
    mock_op.error = None
    return mock_op


class TestGeminiVideoBackendGenerate:
    async def test_reference_audio_rejected_before_submit(self, gemini_backend, tmp_path):
        """请求体没有参考音频字段，拒绝而不是丢弃后照常提交。"""
        gemini_backend._client._api_client.async_request = AsyncMock()
        audio = tmp_path / "voice.mp3"
        audio.write_bytes(b"ID3")

        with pytest.raises(VideoCapabilityError) as exc:
            await gemini_backend.generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", reference_audio_files=[audio])
            )
        assert exc.value.code == "video_reference_audio_unsupported"
        gemini_backend._client._api_client.async_request.assert_not_awaited()

    async def test_aistudio_mute_rejected_before_submit(self, gemini_backend, tmp_path):
        """AI Studio 请求体没有音轨开关：用户放宽为可控并关音频时，付费前拒绝而不是照常出有声成片。"""
        gemini_backend._client._api_client.async_request = AsyncMock()

        with pytest.raises(VideoCapabilityError) as exc:
            await gemini_backend.generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", generate_audio=False)
            )
        assert exc.value.code == "video_audio_switch_not_supported"
        gemini_backend._client._api_client.async_request.assert_not_awaited()

    @pytest.mark.parametrize("model", ["veo-3.1-generate-001", "veo-user-added"])
    async def test_vertex_mute_sent_and_billed_silent(self, gemini_backend, tmp_path, model):
        """Vertex 下发 generate_audio：已登记与用户添加的型号，预估、结果与结算都跟随实际请求。"""
        from lib.backends.video_backends.gemini import GeminiVideoBackend

        gemini_backend._backend_type = "vertex"
        gemini_backend._video_model = model
        gemini_backend._client.aio.models.generate_videos = AsyncMock(return_value=_make_done_operation())
        request = VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", generate_audio=False)

        assert GeminiVideoBackend.metered_usage(model, request).dimensions["audio"] is False
        result = await gemini_backend.generate(request)

        assert gemini_backend._types.GenerateVideosConfig.call_args.kwargs["generate_audio"] is False
        assert result.generate_audio is False
        assert GeminiVideoBackend.metered_usage(model, request, result).dimensions["audio"] is False

    async def test_generate_text_to_video(self, gemini_backend, tmp_path):
        output = tmp_path / "out.mp4"

        mock_op = _make_done_operation()
        gemini_backend._types.GenerateVideosOperation.from_api_response.return_value = mock_op

        request = VideoGenerationRequest(
            prompt="a cat walking",
            output_path=output,
            duration_seconds=8,
        )

        result = await gemini_backend.generate(request)

        assert isinstance(result, VideoGenerationResult)
        assert result.provider == "gemini"
        assert result.model == gemini_backend.model
        assert result.video_uri == "gs://bucket/video.mp4"
        assert result.video_path == output
        assert result.duration_seconds == 8
        assert result.generate_audio is True

        gemini_backend._client._api_client.async_request.assert_awaited_once()
        assert (
            gemini_backend._client._api_client.async_request.call_args.args[1]
            == "models/veo-3.1-fast-generate-001:predictLongRunning"
        )
        assert output.read_bytes() == b"aistudio-bytes"
        assert not output.with_name("out.mp4.part").exists()
        gemini_backend._client.files.download.assert_called_once()
        assert gemini_backend._client.files.download.call_args.kwargs["file"] is (
            mock_op.response.generated_videos[0].video
        )

    async def test_generate_image_to_video(self, gemini_backend, tmp_path):
        output = tmp_path / "out.mp4"
        frame = tmp_path / "frame.png"
        frame.write_bytes(image_bytes())

        mock_op = _make_done_operation(video_uri=None)
        gemini_backend._types.GenerateVideosOperation.from_api_response.return_value = mock_op

        request = VideoGenerationRequest(
            prompt="cat moves forward",
            output_path=output,
            start_image=frame,
        )

        result = await gemini_backend.generate(request)

        assert result.provider == "gemini"
        assert result.video_path == output

    async def test_generate_polls_until_done(self, gemini_backend, tmp_path):
        """测试轮询逻辑：先返回未完成，再返回已完成。"""
        output = tmp_path / "out.mp4"

        pending_op = MagicMock()
        pending_op.done = False

        done_op = _make_done_operation()

        gemini_backend._types.GenerateVideosOperation.from_api_response.return_value = pending_op
        gemini_backend._client.aio.operations.get = AsyncMock(return_value=done_op)

        request = VideoGenerationRequest(
            prompt="a sunset",
            output_path=output,
        )

        with bounded_poll_clock():
            result = await gemini_backend.generate(request)

        assert result.provider == "gemini"
        gemini_backend._client.aio.operations.get.assert_awaited_once_with(pending_op)

    async def test_generate_empty_result_raises(self, gemini_backend, tmp_path):
        """API 返回空结果时应抛出 RuntimeError。"""
        output = tmp_path / "out.mp4"

        mock_op = MagicMock()
        mock_op.done = True
        mock_op.response = MagicMock()
        mock_op.response.generated_videos = []
        mock_op.error = None

        gemini_backend._types.GenerateVideosOperation.from_api_response.return_value = mock_op

        request = VideoGenerationRequest(
            prompt="test",
            output_path=output,
        )

        with pytest.raises(RuntimeError, match="API 返回空结果"):
            await gemini_backend.generate(request)

    async def test_generate_error_in_operation(self, gemini_backend, tmp_path):
        """operation 包含 error 时应抛出 RuntimeError。"""
        output = tmp_path / "out.mp4"

        mock_op = MagicMock()
        mock_op.done = True
        mock_op.response = None
        mock_op.error = "Something went wrong"

        gemini_backend._types.GenerateVideosOperation.from_api_response.return_value = mock_op

        request = VideoGenerationRequest(
            prompt="test",
            output_path=output,
        )

        with pytest.raises(RuntimeError, match="视频生成失败: Something went wrong"):
            await gemini_backend.generate(request)

    async def test_rate_limiter_called(self, gemini_backend, mock_rate_limiter, tmp_path):
        """确认 generate 会调用限流器。"""
        output = tmp_path / "out.mp4"

        mock_op = _make_done_operation()
        gemini_backend._types.GenerateVideosOperation.from_api_response.return_value = mock_op

        request = VideoGenerationRequest(
            prompt="test",
            output_path=output,
        )

        await gemini_backend.generate(request)
        assert mock_rate_limiter.acquired == [gemini_backend._video_model]

    async def test_no_negative_prompt_in_config(self, gemini_backend, tmp_path):
        """negative_prompt 走 prompt 文本通道，GenerateVideosConfig 不带该字段。"""
        output = tmp_path / "out.mp4"

        mock_op = _make_done_operation()
        gemini_backend._types.GenerateVideosOperation.from_api_response.return_value = mock_op

        request = VideoGenerationRequest(
            prompt="test",
            output_path=output,
        )

        await gemini_backend.generate(request)

        parameters = gemini_backend._client._api_client.async_request.call_args.args[2]["parameters"]
        assert "negativePrompt" not in parameters


class TestGeminiRetryBehavior:
    """测试任务创建与轮询的重试分离行为。"""

    async def test_poll_transient_error_retries_without_recreating_task(self, gemini_backend, tmp_path):
        """轮询阶段瞬态错误应重试轮询，而不是重新创建任务。"""
        output = tmp_path / "out.mp4"

        pending_op = MagicMock()
        pending_op.done = False

        done_op = _make_done_operation()

        gemini_backend._types.GenerateVideosOperation.from_api_response.return_value = pending_op
        gemini_backend._client.aio.operations.get = AsyncMock(
            side_effect=[ConnectionError("connection reset"), done_op]
        )

        request = VideoGenerationRequest(prompt="test", output_path=output)
        with bounded_poll_clock():
            result = await gemini_backend.generate(request)

        assert result.provider == "gemini"
        gemini_backend._client._api_client.async_request.assert_awaited_once()
        assert gemini_backend._client.aio.operations.get.await_count == 2

    async def test_create_retries_on_transient_error(self, gemini_backend, tmp_path):
        """任务创建阶段确定未送达的建连错误应由共享提交重试机制重试。"""
        import httpx2

        output = tmp_path / "out.mp4"

        done_op = _make_done_operation()
        gemini_backend._types.GenerateVideosOperation.from_api_response.return_value = done_op
        gemini_backend._client._api_client.async_request = AsyncMock(
            side_effect=[httpx2.ConnectError("connection refused"), SimpleNamespace(body="{}")]
        )

        request = VideoGenerationRequest(prompt="test", output_path=output)
        with (
            bounded_poll_clock(),
        ):
            result = await gemini_backend.generate(request)

        assert result.provider == "gemini"
        assert gemini_backend._client._api_client.async_request.await_count == 2

    async def test_poll_non_retryable_error_propagates(self, gemini_backend, tmp_path):
        """轮询阶段不可重试的错误应直接抛出。"""
        output = tmp_path / "out.mp4"

        pending_op = MagicMock()
        pending_op.done = False

        gemini_backend._types.GenerateVideosOperation.from_api_response.return_value = pending_op
        gemini_backend._client.aio.operations.get = AsyncMock(side_effect=ValueError("invalid response"))

        request = VideoGenerationRequest(prompt="test", output_path=output)
        with pytest.raises(ValueError, match="invalid response"), bounded_poll_clock():
            await gemini_backend.generate(request)

        gemini_backend._client._api_client.async_request.assert_awaited_once()
        assert gemini_backend._client.aio.operations.get.await_count == 1


class TestDownloadVideo:
    async def test_vertex_inline_video_settles_through_cancellation(self, gemini_backend, tmp_path):
        gate = WriteGate()
        gemini_backend._backend_type = "vertex"
        operation = _make_done_operation()
        output = tmp_path / "video.mp4"
        request = VideoGenerationRequest(prompt="p", output_path=GatedWritePath(output).attach(gate))

        steps = await cancel_during_write(lambda: gemini_backend._collect_video(operation, request), gate)

        assert steps == ["follow-up"]
        assert output.read_bytes() == b"fake-video-bytes"
        assert list(tmp_path.iterdir()) == [output]

    def test_aistudio_download_streams_to_destination(self, gemini_backend, tmp_path):
        output = tmp_path / "video.mp4"
        ref = MagicMock()
        gemini_backend._client = SimpleNamespace(files=SimpleNamespace(download=_stream_to_destination()))

        gemini_backend._download_video(ref, output, deadline=_far_deadline())

        assert output.read_bytes() == b"aistudio-bytes"
        assert list(tmp_path.iterdir()) == [output]
        ref.save.assert_not_called()

    async def test_cancelled_download_settles_the_write_before_propagating(self, gemini_backend, tmp_path):
        output = tmp_path / "video.mp4"
        started = threading.Event()
        release = threading.Event()

        def blocking_download(*, file, destination, config):
            started.set()
            release.wait()
            destination.write(b"aistudio-bytes")

        gemini_backend._client = SimpleNamespace(files=SimpleNamespace(download=blocking_download))
        task = asyncio.create_task(gemini_backend._download_video_with_retry(MagicMock(), output))
        try:
            assert await asyncio.to_thread(started.wait, 1)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            release.set()
            results = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=1)

        assert isinstance(results[0], asyncio.CancelledError)
        assert output.read_bytes() == b"aistudio-bytes"
        assert list(tmp_path.iterdir()) == [output]

    def test_aistudio_download_carries_sdk_io_timeout(self, gemini_backend, tmp_path):
        output = tmp_path / "video.mp4"

        gemini_backend._download_video(MagicMock(), output, deadline=_far_deadline())

        timeout_ms = gemini_backend._client.files.download.call_args.kwargs["config"]["http_options"]["timeout"]
        assert 0 < timeout_ms <= 120_000

    async def test_slow_download_ends_within_artifact_budget(self, gemini_backend, tmp_path):
        output = tmp_path / "video.mp4"

        def trickle(*, file, destination, config):
            for _ in range(200):
                destination.write(b"x")
                time.sleep(0.05)

        gemini_backend._client = SimpleNamespace(files=SimpleNamespace(download=trickle))
        started = time.monotonic()
        with (
            patch("lib.backends.video_backends.gemini.ARTIFACT_DOWNLOAD_MAX_WAIT_SECONDS", 0.3),
            pytest.raises(TimeoutError),
        ):
            await gemini_backend._download_video_with_retry(MagicMock(), output)

        assert time.monotonic() - started < 2
        assert list(tmp_path.iterdir()) == []

    def test_vertex_download_from_uri_past_deadline_does_not_connect(self, gemini_backend, tmp_path):
        gemini_backend._backend_type = "vertex"
        output = tmp_path / "video.mp4"
        mock_ref = MagicMock()
        mock_ref.video_bytes = None
        mock_ref.uri = "https://example.com/video.mp4"

        with patch("urllib.request.urlopen") as urlopen, pytest.raises(TimeoutError):
            gemini_backend._download_video(mock_ref, output, deadline=time.monotonic() - 1)

        urlopen.assert_not_called()
        assert list(tmp_path.iterdir()) == []

    def test_aistudio_download_failure_leaves_no_partial_file(self, gemini_backend, tmp_path):
        output = tmp_path / "video.mp4"
        gemini_backend._client = SimpleNamespace(
            files=SimpleNamespace(download=_stream_to_destination(fail_after=b"partial"))
        )

        with pytest.raises(ConnectionError):
            gemini_backend._download_video(MagicMock(), output, deadline=_far_deadline())

        assert list(tmp_path.iterdir()) == []

    def test_aistudio_download_failure_keeps_existing_video(self, gemini_backend, tmp_path):
        output = tmp_path / "video.mp4"
        output.write_bytes(b"previous-video")
        gemini_backend._client = SimpleNamespace(
            files=SimpleNamespace(download=_stream_to_destination(fail_after=b"partial"))
        )

        with pytest.raises(ConnectionError):
            gemini_backend._download_video(MagicMock(), output, deadline=_far_deadline())

        assert output.read_bytes() == b"previous-video"
        assert list(tmp_path.iterdir()) == [output]

    def test_vertex_download_from_bytes(self, gemini_backend, tmp_path):
        gemini_backend._backend_type = "vertex"
        output = tmp_path / "video.mp4"

        mock_ref = MagicMock()
        mock_ref.video_bytes = b"video-data"

        gemini_backend._download_video(mock_ref, output, deadline=_far_deadline())

        assert output.read_bytes() == b"video-data"
        assert list(tmp_path.iterdir()) == [output]

    def test_vertex_download_from_bytes_failure_keeps_existing_video(self, gemini_backend, tmp_path):
        gemini_backend._backend_type = "vertex"
        output = tmp_path / "video.mp4"
        output.write_bytes(b"previous-video")
        mock_ref = MagicMock()
        mock_ref.video_bytes = b"video-data"

        def interrupted_write(self, data):
            self.write_text("partial")
            raise OSError("disk full")

        with patch("pathlib.Path.write_bytes", interrupted_write), pytest.raises(OSError, match="disk full"):
            gemini_backend._download_video(mock_ref, output, deadline=_far_deadline())

        assert output.read_bytes() == b"previous-video"
        assert list(tmp_path.iterdir()) == [output]

    def test_vertex_download_from_bytes_failure_leaves_no_partial_file(self, gemini_backend, tmp_path):
        gemini_backend._backend_type = "vertex"
        output = tmp_path / "video.mp4"
        mock_ref = MagicMock()
        mock_ref.video_bytes = b"video-data"

        def interrupted_write(self, data):
            self.write_text("partial")
            raise OSError("disk full")

        with patch("pathlib.Path.write_bytes", interrupted_write), pytest.raises(OSError, match="disk full"):
            gemini_backend._download_video(mock_ref, output, deadline=_far_deadline())

        assert list(tmp_path.iterdir()) == []

    def test_vertex_download_from_uri(self, gemini_backend, tmp_path):
        gemini_backend._backend_type = "vertex"
        output = tmp_path / "video.mp4"
        mock_ref = MagicMock()
        mock_ref.video_bytes = None
        mock_ref.uri = "https://example.com/video.mp4"

        with patch("urllib.request.urlopen", return_value=_FakeUrlResponse(b"uri-video")) as urlopen:
            gemini_backend._download_video(mock_ref, output, deadline=_far_deadline())

        assert output.read_bytes() == b"uri-video"
        assert list(tmp_path.iterdir()) == [output]
        assert urlopen.call_args.args == ("https://example.com/video.mp4",)
        assert 0 < urlopen.call_args.kwargs["timeout"] <= 120

    @pytest.mark.parametrize("existing", [None, b"previous-video"])
    def test_vertex_download_from_uri_failure_keeps_target_untouched(self, gemini_backend, tmp_path, existing):
        gemini_backend._backend_type = "vertex"
        output = tmp_path / "video.mp4"
        if existing is not None:
            output.write_bytes(existing)
        mock_ref = MagicMock()
        mock_ref.video_bytes = None
        mock_ref.uri = "https://example.com/video.mp4"

        truncated = _FakeUrlResponse(b"partial", content_length=1024)

        with (
            patch("urllib.request.urlopen", return_value=truncated),
            pytest.raises(urllib.error.ContentTooShortError),
        ):
            gemini_backend._download_video(mock_ref, output, deadline=_far_deadline())

        expected = [] if existing is None else [output]
        assert list(tmp_path.iterdir()) == expected
        if existing is not None:
            assert output.read_bytes() == existing

    def test_vertex_no_data_raises(self, gemini_backend, tmp_path):
        gemini_backend._backend_type = "vertex"
        output = tmp_path / "video.mp4"

        mock_ref = MagicMock(spec=[])

        with pytest.raises(RuntimeError, match="无法获取视频数据"):
            gemini_backend._download_video(mock_ref, output, deadline=_far_deadline())


def _sdk_error(code: int, status: str, message: str) -> genai_errors.ClientError:
    """按 SDK 真实形态构造 4xx 响应异常：code 取自 HTTP 状态码，响应体是 Google 标准 error 包。"""
    return genai_errors.ClientError(code, {"error": {"code": code, "message": message, "status": status}})


class TestGeminiResumeVideo:
    """resume_video 路径：只有按 job_id 查询 operation 得到的 404 归 ResumeExpiredError。"""

    async def test_mid_poll_not_found_classified_as_resume_expired(self, gemini_backend, tmp_path):
        pending_op = MagicMock()
        pending_op.done = False
        get_calls = {"n": 0}

        async def _fake_get(_op):
            get_calls["n"] += 1
            if get_calls["n"] == 1:
                return pending_op
            raise _sdk_error(404, "NOT_FOUND", "Operation not found")

        gemini_backend._client.aio.operations.get = AsyncMock(side_effect=_fake_get)
        gemini_backend._types.GenerateVideosOperation.model_validate = MagicMock(return_value=pending_op)

        request = VideoGenerationRequest(prompt="x", output_path=tmp_path / "out.mp4")
        with bounded_poll_clock(), pytest.raises(ResumeExpiredError) as ei:
            await gemini_backend.resume_video("op-xyz", request)
        assert ei.value.job_id == "op-xyz"

    async def test_mid_poll_not_found_is_not_retried_when_message_carries_status_digits(self, gemini_backend, tmp_path):
        pending_op = MagicMock()
        pending_op.done = False
        get_calls = {"n": 0}

        async def _fake_get(_op):
            get_calls["n"] += 1
            if get_calls["n"] == 1:
                return pending_op
            raise _sdk_error(404, "NOT_FOUND", "Operation projects/5001/operations/4290 not found")

        gemini_backend._client.aio.operations.get = AsyncMock(side_effect=_fake_get)
        gemini_backend._types.GenerateVideosOperation.model_validate = MagicMock(return_value=pending_op)

        request = VideoGenerationRequest(prompt="x", output_path=tmp_path / "out.mp4")
        with bounded_poll_clock(), pytest.raises(ResumeExpiredError):
            await gemini_backend.resume_video("op-digits", request)
        assert get_calls["n"] == 2

    async def test_aistudio_resume_of_mute_request_bills_audio(self, gemini_backend, tmp_path):
        """已提交的任务续跑照常放行（费用已发生），AI Studio 成片按有声结算，与提交时的实际请求一致。"""
        from lib.backends.video_backends.gemini import GeminiVideoBackend

        done_op = _make_done_operation()
        gemini_backend._client.aio.operations.get = AsyncMock(return_value=done_op)
        gemini_backend._types.GenerateVideosOperation.model_validate = MagicMock(return_value=done_op)

        request = VideoGenerationRequest(prompt="x", output_path=tmp_path / "out.mp4", generate_audio=False)
        result = await gemini_backend.resume_video("op-mute", request)

        assert result.generate_audio is True
        assert GeminiVideoBackend.metered_usage(gemini_backend.model, request, result).dimensions["audio"] is True

    async def test_initial_get_retries_transient_failure(self, gemini_backend, tmp_path):
        get = AsyncMock(side_effect=[_sdk_error(503, "UNAVAILABLE", "busy"), _make_done_operation()])
        gemini_backend._client.aio.operations.get = get
        request = VideoGenerationRequest(prompt="x", output_path=tmp_path / "out.mp4")

        with bounded_poll_clock():
            result = await gemini_backend.resume_video("op-transient", request)

        assert get.await_count == 2
        assert result.video_path.read_bytes() == b"aistudio-bytes"

    async def test_initial_get_not_found_classified_as_resume_expired(self, gemini_backend, tmp_path):
        gemini_backend._client.aio.operations.get = AsyncMock(
            side_effect=_sdk_error(404, "NOT_FOUND", "Operation not found")
        )
        rebuilt_op = MagicMock()
        gemini_backend._types.GenerateVideosOperation.model_validate = MagicMock(return_value=rebuilt_op)

        request = VideoGenerationRequest(prompt="x", output_path=tmp_path / "out.mp4")
        with pytest.raises(ResumeExpiredError) as ei:
            await gemini_backend.resume_video("op-not-found", request)

        assert ei.value.provider == "gemini"
        gemini_backend._types.GenerateVideosOperation.model_validate.assert_called_once_with(
            {"name": "op-not-found", "done": False}
        )
        gemini_backend._client.aio.operations.get.assert_awaited_once_with(rebuilt_op)

    @pytest.mark.parametrize(
        "error",
        [
            _sdk_error(400, "INVALID_ARGUMENT", "malformed operation name"),
            RuntimeError("operation not found"),
            RuntimeError("resource expired after 24h"),
        ],
        ids=["invalid-argument", "not-found-text", "expired-text"],
    )
    async def test_query_error_without_not_found_status_propagates(self, gemini_backend, tmp_path, error):
        gemini_backend._client.aio.operations.get = AsyncMock(side_effect=error)

        request = VideoGenerationRequest(prompt="x", output_path=tmp_path / "out.mp4")
        with pytest.raises(type(error)) as ei:
            await gemini_backend.resume_video("op-xyz", request)

        assert ei.value is error

    async def test_completed_operation_error_mentioning_not_found_is_not_expired(self, gemini_backend, tmp_path):
        failed_op = MagicMock()
        failed_op.done = True
        failed_op.response = None
        failed_op.error = {"code": 5, "message": "Requested entity was not found."}
        gemini_backend._client.aio.operations.get = AsyncMock(return_value=failed_op)

        request = VideoGenerationRequest(prompt="x", output_path=tmp_path / "out.mp4")
        with pytest.raises(RuntimeError, match="视频生成失败") as ei:
            await gemini_backend.resume_video("op-xyz", request)

        assert not isinstance(ei.value, ResumeExpiredError)

    async def test_vertex_artifact_404_propagates_as_download_failure(self, gemini_backend, tmp_path):
        gemini_backend._backend_type = "vertex"
        video_uri = "https://storage.googleapis.com/bucket/video.mp4"
        done_op = _make_done_operation(video_uri=video_uri)
        done_op.response.generated_videos[0].video.video_bytes = None
        gemini_backend._client.aio.operations.get = AsyncMock(return_value=done_op)
        not_found = urllib.error.HTTPError(video_uri, 404, "Not Found", Message(), None)

        request = VideoGenerationRequest(prompt="x", output_path=tmp_path / "out.mp4")
        with (
            patch("urllib.request.urlopen", side_effect=not_found),
            pytest.raises(urllib.error.HTTPError) as ei,
        ):
            await gemini_backend.resume_video("op-xyz", request)

        assert ei.value is not_found
        assert not request.output_path.exists()

    async def test_aistudio_artifact_404_propagates_as_download_failure(self, gemini_backend, tmp_path):
        gemini_backend._client.aio.operations.get = AsyncMock(return_value=_make_done_operation())
        not_found = _sdk_error(404, "NOT_FOUND", "File not found")
        gemini_backend._client.files.download.side_effect = not_found

        request = VideoGenerationRequest(prompt="x", output_path=tmp_path / "out.mp4")
        with pytest.raises(genai_errors.ClientError) as ei:
            await gemini_backend.resume_video("op-xyz", request)

        assert ei.value is not_found


class TestGeminiSubmittedBaseUrlReplay:
    """AI Studio 的 operation 只在提交它的域名上可查：提交时落下实际请求域名，续跑按它轮询与取件。"""

    async def test_generate_persists_request_base_url(self, gemini_backend, tmp_path):
        gemini_backend._types.GenerateVideosOperation.from_api_response.return_value = _make_done_operation()
        request = VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", task_id="db-task")

        with captured_provider_job_ids() as persisted:
            await gemini_backend.generate(request)

        assert persisted[0]["base_url"] == "https://generativelanguage.googleapis.com/"

    async def test_resume_polls_and_downloads_from_submitted_base_url(self, gemini_backend, tmp_path):
        replay_client = MagicMock()
        replay_client.aio.operations.get = AsyncMock(return_value=_make_done_operation())
        replay_client.aio.aclose = AsyncMock()
        replay_client.files.download.side_effect = _stream_to_destination(b"from-relay-a")
        gemini_backend._client.aio.operations.get = AsyncMock(side_effect=AssertionError("不应按当下域名查询"))
        request = VideoGenerationRequest(
            prompt="p", output_path=tmp_path / "out.mp4", submitted_base_url="https://relay-a.example.com"
        )

        with patch("google.genai") as genai_mock:
            genai_mock.Client.return_value = replay_client
            await gemini_backend.resume_video("op-a", request)

        genai_mock.Client.assert_called_once()
        kwargs = genai_mock.Client.call_args.kwargs
        assert kwargs["vertexai"] is False
        assert kwargs["api_key"] == "test-key"
        http_options = kwargs["http_options"]
        assert http_options["api_version"] == "v1beta"
        assert http_options["base_url"] == "https://relay-a.example.com/"
        assert http_options["retry_options"] == {"attempts": 1}
        assert isinstance(http_options["client_args"]["verify"], ssl.SSLContext)
        assert isinstance(http_options["async_client_args"]["verify"], ssl.SSLContext)
        assert http_options["client_args"]["verify"] is not http_options["async_client_args"]["verify"]
        assert request.output_path.read_bytes() == b"from-relay-a"
        gemini_backend._client.files.download.assert_not_called()
        replay_client.aio.aclose.assert_awaited_once()
        replay_client.close.assert_called_once()

    async def test_resume_on_submitted_base_url_carries_and_closes_the_injected_layer(self, tmp_path):
        from lib.backends.video_backends.gemini import GeminiVideoBackend

        layer = PathPrefixRewrite("/", "/")
        backend = GeminiVideoBackend(api_key="k", base_url="https://relay-b.example.com", transport_layer=layer)
        request = VideoGenerationRequest(
            prompt="p", output_path=tmp_path / "out.mp4", submitted_base_url="https://relay-a.example.com"
        )
        gone = {"error": {"code": 404, "message": "gone", "status": "NOT_FOUND"}}

        with capture_http() as router:
            router.route(host="relay-a.example.com").respond(404, json=gone)
            with pytest.raises(ResumeExpiredError):
                await backend.resume_video("operations/op-a", request)

        assert layer.seen
        assert all(url.startswith("https://relay-a.example.com/") for url in layer.seen)
        assert layer.closed == 2


async def test_unreadable_start_frame_prevents_generation(tmp_path, gemini_backend):
    from arcreel_market_core.video_backend_contract import VideoCapabilityError
    from tests.http_capture import capture_http

    backend = gemini_backend
    submit = AsyncMock()
    backend._client._api_client.async_request = submit
    with capture_http() as router, pytest.raises(VideoCapabilityError) as caught:
        await backend.generate(
            VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", start_image=tmp_path / "missing.png")
        )
    assert caught.value.code == "video_start_image_unreadable"
    assert caught.value.params["name"] == "missing.png"
    assert not router.calls
    submit.assert_not_awaited()


class TestVertexVeo31Fast4KContract:
    """Vertex veo-3.1-fast-generate-001 补齐 4K 输出能力与有声/无声计价后的确定性回归验证。"""

    @staticmethod
    def _catalog():
        from arcreel_catalog_core import (
            BuiltinProviderListing,
            BuiltinProviderModel,
            CatalogData,
            CatalogEntry,
        )
        from arcreel_catalog_core.model import DurationConstraints, Meter, PriceRow, PriceTable, VideoFacts

        entry = CatalogEntry(
            maker="google",
            name="veo-3.1-fast-generate-001",
            media_type="video",
            display_name="Veo 3.1 Fast",
            facts=VideoFacts(
                durations=(4, 6, 8),
                resolutions=("720p", "1080p", "4k"),
                duration_constraints=DurationConstraints(
                    by_resolution={"1080p": (8,), "4k": (8,)},
                    with_reference_images=(8,),
                ),
                max_reference_images=3,
                text_to_video=True,
                first_frame=True,
                last_frame=True,
                reference_audio=False,
            ),
            price=PriceTable(
                currency="USD",
                meters=(
                    Meter(
                        meter="output_seconds",
                        dims=("resolution", "audio"),
                        rows=(
                            PriceRow(when={"resolution": "720p", "audio": True}, price=0.1),
                            PriceRow(when={"resolution": "720p", "audio": False}, price=0.08),
                            PriceRow(when={"resolution": "1080p", "audio": True}, price=0.12),
                            PriceRow(when={"resolution": "1080p", "audio": False}, price=0.1),
                            PriceRow(when={"resolution": "4k", "audio": True}, price=0.3),
                            PriceRow(when={"resolution": "4k", "audio": False}, price=0.25),
                        ),
                        defaults={"resolution": "720p", "audio": True},
                    ),
                ),
            ),
        )
        return CatalogData(
            dataset_version="2026-11-28T00:00:00Z",
            entries=(entry,),
            builtin_providers={
                "gemini-vertex": BuiltinProviderListing(
                    models=(
                        BuiltinProviderModel(
                            api_model_name="veo-3.1-fast-generate-001",
                            entry="google/veo-3.1-fast-generate-001",
                            endpoint="gemini-vertex-video",
                        ),
                    )
                )
            },
        )

    def test_4k_capability_and_duration_constraints(self, monkeypatch: pytest.MonkeyPatch):
        from lib.backends.backend_assembly.specs import builtin_video_capabilities_for_model
        from lib.catalog import query as catalog
        from lib.config.resolver import constrain_durations
        from tests.catalog_support import install_catalog

        install_catalog(monkeypatch, self._catalog())
        info = catalog.get_model("gemini-vertex", "veo-3.1-fast-generate-001", media_type="video")
        assert info is not None
        assert info.resolutions == ["720p", "1080p", "4k"]
        assert info.duration_resolution_constraints == {"1080p": [8], "4k": [8]}
        assert constrain_durations("gemini-vertex", "veo-3.1-fast-generate-001", [4, 6, 8], resolution="4k") == [8]
        assert constrain_durations("gemini-vertex", "veo-3.1-fast-generate-001", [4, 6, 8], resolution="1080p") == [8]
        assert constrain_durations("gemini-vertex", "veo-3.1-fast-generate-001", [4, 6, 8], resolution="720p") == [
            4,
            6,
            8,
        ]
        assert constrain_durations(
            "gemini-vertex",
            "veo-3.1-fast-generate-001",
            [4, 6, 8],
            resolution="720p",
            uses_reference_images=True,
        ) == [8]

        caps = builtin_video_capabilities_for_model("gemini-vertex", "veo-3.1-fast-generate-001")
        assert caps.audio_track == "controllable"
        assert caps.max_reference_images == 3
        assert (caps.text_to_video, caps.first_frame, caps.last_frame) == (True, True, True)
        assert caps.reference_audio_mode == "none"

    @pytest.mark.parametrize(
        ("resolution", "generate_audio", "seconds", "expected_usd"),
        [
            ("4k", True, 8, 2.4),
            ("4k", False, 8, 2.0),
            ("1080p", True, 8, 0.96),
            ("1080p", False, 8, 0.8),
            ("720p", True, 4, 0.4),
            ("720p", False, 4, 0.32),
        ],
    )
    def test_4k_pricing_with_and_without_audio(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path,
        resolution: str,
        generate_audio: bool,
        seconds: int,
        expected_usd: float,
    ):
        from lib.backends.video_backends.gemini import VertexVideoBackend
        from lib.billing.catalog_pricing import price_builtin_call
        from lib.billing.metering import Priced
        from tests.catalog_support import install_catalog

        install_catalog(monkeypatch, self._catalog())
        req = VideoGenerationRequest(
            prompt="p",
            output_path=tmp_path / "out.mp4",
            duration_seconds=seconds,
            resolution=resolution,
            generate_audio=generate_audio,
        )
        usage = VertexVideoBackend.metered_usage("veo-3.1-fast-generate-001", req)
        cost = price_builtin_call(
            provider="gemini-vertex",
            model="veo-3.1-fast-generate-001",
            media_type="video",
            requests=(usage,),
            provider_multiplier=1.0,
        )
        assert isinstance(cost, Priced), cost
        assert cost.currency == "USD"
        assert cost.amount == pytest.approx(expected_usd)

    @pytest.mark.parametrize("generate_audio", [True, False])
    async def test_vertex_4k_request_passes_resolution_and_audio_switch(
        self, mock_rate_limiter, tmp_path, generate_audio: bool
    ):
        creds_file = tmp_path / "vertex_credentials.json"
        creds_file.write_text('{"project_id": "test-project"}', encoding="utf-8")
        captured: dict[str, object] = {}

        class _FakeTypes:
            @staticmethod
            def GenerateVideosConfig(**kwargs):
                captured["config"] = kwargs
                return kwargs

            @staticmethod
            def GenerateVideosSource(**kwargs):
                captured["source"] = kwargs
                return kwargs

        class _FakeModels:
            @staticmethod
            async def generate_videos(*, model, source, config):
                captured["model"] = model
                captured["source"] = source
                captured["config_passed"] = config
                return _make_done_operation()

        fake_client = SimpleNamespace(aio=SimpleNamespace(models=_FakeModels()))

        with (
            patch("google.genai") as genai_mock,
            patch("google.genai.types", new=_FakeTypes),
            captured_vertex_credentials(),
        ):
            genai_mock.Client.return_value = fake_client
            from lib.backends.video_backends.gemini import VertexVideoBackend

            backend = VertexVideoBackend(
                backend_type="vertex",
                credentials_path=str(creds_file),
                video_model="veo-3.1-fast-generate-001",
                rate_limiter=mock_rate_limiter,
            )
            req = VideoGenerationRequest(
                prompt="p",
                output_path=tmp_path / "out.mp4",
                aspect_ratio="16:9",
                duration_seconds=8,
                resolution="4k",
                generate_audio=generate_audio,
            )
            result = await backend.generate(req)

        assert captured["model"] == "veo-3.1-fast-generate-001"
        assert captured["source"] == {"prompt": "p", "image": None}
        assert captured["config"] == {
            "aspect_ratio": "16:9",
            "duration_seconds": "8",
            "resolution": "4k",
            "generate_audio": generate_audio,
        }
        assert captured["config_passed"] == captured["config"]
        assert result.generate_audio is generate_audio
        assert result.video_path.read_bytes() == b"fake-video-bytes"


class TestGeminiSubmitRetryBoundary:
    """Gemini SDK 视频创建提交边界：真实 google-genai Client 验证实际出站 POST 次数。"""

    @staticmethod
    def _real_backend(rate_limiter: _RecordingRateLimiter):
        from lib.backends.video_backends.gemini import GeminiVideoBackend

        return GeminiVideoBackend(
            api_key="test-key",
            base_url="https://relay-a.example.com",
            rate_limiter=rate_limiter,
            transport_layer=PathPrefixRewrite("/", "/"),
        )

    @staticmethod
    def _done_operation_json(op_name: str = "models/veo-3.1-fast-generate-001/operations/op-1") -> dict:
        return {
            "name": op_name,
            "done": True,
            "response": {
                "generateVideoResponse": {
                    "generatedSamples": [
                        {"video": {"uri": "https://relay-a.example.com/v1beta/files/vid1:download?alt=media"}}
                    ]
                }
            },
        }

    @pytest.mark.parametrize("status", [502, 504])
    async def test_gateway_status_retries_single_layer_budget_without_sdk_stacking(
        self, mock_rate_limiter, tmp_path, status: int
    ):
        import httpx2

        backend = self._real_backend(mock_rate_limiter)
        with capture_http() as router, bounded_poll_clock():
            create = router.post(
                "https://relay-a.example.com/v1beta/models/veo-3.1-fast-generate-001:predictLongRunning"
            ).mock(return_value=httpx2.Response(status, json={"error": {"code": status, "message": "gateway"}}))

            with pytest.raises(genai_errors.ServerError):
                await backend.generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4"))

        assert create.call_count == 3

    @pytest.mark.parametrize(
        "transport_exc_factory",
        [
            lambda: __import__("httpx2").ReadTimeout("read timed out"),
            lambda: __import__("httpx2").RemoteProtocolError("server disconnected"),
        ],
        ids=["read-timeout", "remote-disconnect"],
    )
    async def test_transport_error_retries_single_layer_budget(
        self, mock_rate_limiter, tmp_path, transport_exc_factory
    ):
        import httpx2

        from lib.billing.call_failure import CallErrorCode, classify_call_failure

        transport_exc = transport_exc_factory()
        backend = self._real_backend(mock_rate_limiter)
        with capture_http() as router, bounded_poll_clock():
            create = router.post(
                "https://relay-a.example.com/v1beta/models/veo-3.1-fast-generate-001:predictLongRunning"
            ).mock(side_effect=transport_exc)

            with pytest.raises((httpx2.ReadTimeout, httpx2.RemoteProtocolError)) as ei:
                await backend.generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4"))

        assert create.call_count == 3
        if type(transport_exc).__name__ == "ReadTimeout":
            assert classify_call_failure(ei.value).error_code == CallErrorCode.TIMEOUT

    @pytest.mark.parametrize(
        "first_failure_factory",
        [
            lambda: __import__("httpx2").ConnectError("refused"),
            lambda: __import__("httpx2").ConnectTimeout("connect timed out"),
            lambda: __import__("httpx2").ReadTimeout("read timed out"),
            lambda: __import__("httpx2").Response(408, json={"error": {"code": 408, "message": "timeout"}}),
            lambda: __import__("httpx2").Response(409, json={"error": {"code": 409, "message": "conflict"}}),
            lambda: __import__("httpx2").Response(429, json={"error": {"code": 429, "message": "quota"}}),
            lambda: __import__("httpx2").Response(500, json={"error": {"code": 500, "message": "internal"}}),
            lambda: __import__("httpx2").Response(502, json={"error": {"code": 502, "message": "bad gateway"}}),
            lambda: __import__("httpx2").Response(503, json={"error": {"code": 503, "message": "unavailable"}}),
            lambda: __import__("httpx2").Response(504, json={"error": {"code": 504, "message": "gateway timeout"}}),
        ],
        ids=["connect-error", "connect-timeout", "read-timeout", "408", "409", "429", "500", "502", "503", "504"],
    )
    async def test_retryable_submit_errors_retry_and_succeed(self, mock_rate_limiter, tmp_path, first_failure_factory):
        import httpx2

        backend = self._real_backend(mock_rate_limiter)
        with capture_http() as router, bounded_poll_clock():
            create = router.post(
                "https://relay-a.example.com/v1beta/models/veo-3.1-fast-generate-001:predictLongRunning"
            ).mock(side_effect=[first_failure_factory(), httpx2.Response(200, json=self._done_operation_json())])
            router.get("https://relay-a.example.com/v1beta/files/vid1:download?alt=media").mock(
                return_value=httpx2.Response(200, content=b"veo-bytes")
            )

            result = await backend.generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4"))

        assert create.call_count == 2
        assert result.video_path.read_bytes() == b"veo-bytes"

    async def test_retryable_submit_exhausts_single_layer_budget_without_sdk_stacking(
        self, mock_rate_limiter, tmp_path
    ):
        import httpx2

        backend = self._real_backend(mock_rate_limiter)
        with capture_http() as router, bounded_poll_clock():
            create = router.post(
                "https://relay-a.example.com/v1beta/models/veo-3.1-fast-generate-001:predictLongRunning"
            ).mock(return_value=httpx2.Response(503, json={"error": {"code": 503, "message": "unavailable"}}))

            with pytest.raises(genai_errors.ServerError):
                await backend.generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4"))

        assert create.call_count == 3

    @pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
    async def test_deterministic_4xx_sends_single_post(self, mock_rate_limiter, tmp_path, status: int):
        import httpx2

        backend = self._real_backend(mock_rate_limiter)
        with capture_http() as router, bounded_poll_clock():
            create = router.post(
                "https://relay-a.example.com/v1beta/models/veo-3.1-fast-generate-001:predictLongRunning"
            ).mock(return_value=httpx2.Response(status, json={"error": {"code": status, "message": "rejected"}}))

            with pytest.raises(genai_errors.ClientError) as ei:
                await backend.generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4"))

        assert create.call_count == 1
        assert ei.value.code == status

    async def test_poll_still_retries_gateway_and_read_timeout_without_recreating(self, mock_rate_limiter, tmp_path):
        import httpx2

        backend = self._real_backend(mock_rate_limiter)
        op_name = "models/veo-3.1-fast-generate-001/operations/op-poll"
        with capture_http() as router, bounded_poll_clock():
            create = router.post(
                "https://relay-a.example.com/v1beta/models/veo-3.1-fast-generate-001:predictLongRunning"
            ).mock(return_value=httpx2.Response(200, json={"name": op_name, "done": False}))
            poll = router.get(f"https://relay-a.example.com/v1beta/{op_name}").mock(
                side_effect=[
                    httpx2.Response(502, json={"error": {"code": 502, "message": "bad gateway"}}),
                    httpx2.ReadTimeout("poll timeout"),
                    httpx2.Response(200, json=self._done_operation_json(op_name)),
                ]
            )
            router.get("https://relay-a.example.com/v1beta/files/vid1:download?alt=media").mock(
                return_value=httpx2.Response(200, content=b"veo-bytes")
            )

            result = await backend.generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4"))

        assert create.call_count == 1
        assert poll.call_count == 3
        assert result.video_path.read_bytes() == b"veo-bytes"

    async def test_default_aiohttp_transport_disables_sdk_implicit_retry_on_server_disconnect(
        self, mock_rate_limiter, tmp_path
    ):
        """未注入 transport_layer 时 google-genai 走 aiohttp；关闭 SDK 隐式重试后只在共享层重试至多 3 次。"""
        import importlib

        from lib.backends.video_backends.gemini import GeminiVideoBackend

        aiohttp_mod = importlib.import_module("aiohttp")
        calls = 0

        class _FakeAiohttpSession:
            async def request(self, *args, **kwargs):
                nonlocal calls
                calls += 1
                raise aiohttp_mod.ServerDisconnectedError("server closed connection")

        backend = GeminiVideoBackend(
            api_key="test-key",
            base_url="https://relay-a.example.com",
            rate_limiter=mock_rate_limiter,
        )
        backend._client._api_client._http_options.aiohttp_client = _FakeAiohttpSession()
        try:
            with bounded_poll_clock(), pytest.raises(aiohttp_mod.ServerDisconnectedError):
                await backend.generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4"))
        finally:
            backend._client.close()

        assert calls == 3
