"""OpenAIVideoBackend 单元测试。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from openai import InternalServerError
from openai.types.video_create_error import VideoCreateError

from arcreel_market_core.video_backend_contract import VideoCapabilityError, VideoGenerationRequest
from lib.backends.providers import PROVIDER_OPENAI
from lib.generation.generation_result import GenerationAction, problem_from_task_failure
from lib.generation.task_failure_encoding import encode_task_failure_message
from tests.factories import image_bytes
from tests.fakes import (
    blocking_file_read_gate,
    bounded_poll_clock,
    captured_openai_clients,
    captured_provider_job_ids,
)
from tests.http_capture import capture_http, only_request
from tests.unit.lib.backends.write_cancel_gate import GatedWritePath, WriteGate, cancel_during_write


def _make_mock_video(status="completed", seconds="8", video_id="vid_123"):
    """构造 mock Video 响应。"""
    video = MagicMock()
    video.id = video_id
    video.status = status
    video.seconds = seconds
    video.error = None
    return video


def _make_mock_content(data: bytes = b"fake-video-data"):
    """构造 mock download_content 响应。"""
    content = MagicMock()
    content.content = data
    return content


def _stub_client_completed(client: AsyncMock, *, seconds="8", video_id="vid_123", data=b"fake-video-data"):
    """常用 stub：create→queued、retrieve→completed、download_content→data。"""
    client.videos.create = AsyncMock(return_value=_make_mock_video(status="queued", seconds=seconds, video_id=video_id))
    client.videos.retrieve = AsyncMock(
        return_value=_make_mock_video(status="completed", seconds=seconds, video_id=video_id)
    )
    client.videos.download_content = AsyncMock(return_value=_make_mock_content(data))


class TestOpenAIVideoBackend:
    def test_name_and_model(self):
        with captured_openai_clients():
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            assert backend.name == PROVIDER_OPENAI
            assert backend.model == "sora-2"

    def test_custom_model(self):
        with captured_openai_clients():
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2-pro")
            assert backend.model == "sora-2-pro"

    def test_capabilities(self):
        with captured_openai_clients():
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            assert backend.video_capabilities.max_reference_images == 1

    @pytest.mark.parametrize(
        ("field", "code"),
        [
            ("end_image", "video_last_frame_unsupported"),
            ("reference_audio_files", "video_reference_audio_unsupported"),
            ("generate_audio", "video_audio_switch_not_supported"),
        ],
    )
    async def test_unsendable_input_rejected_before_submit(self, tmp_path: Path, field: str, code: str):
        """Sora 请求体没有尾帧与参考音频字段，拒绝而不是丢弃后照常提交。"""
        mock_client = AsyncMock()
        _stub_client_completed(mock_client)
        source = tmp_path / "input.bin"
        source.write_bytes(image_bytes())
        value = False if field == "generate_audio" else [source] if field == "reference_audio_files" else source

        with captured_openai_clients(mock_client):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            with pytest.raises(VideoCapabilityError) as exc:
                await backend.generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", **{field: value})
                )
        assert exc.value.code == code
        mock_client.videos.create.assert_not_awaited()

    async def test_silent_reference_route_override_allows_muted_request(self, tmp_path: Path):
        """主路线恒有声、参考路线覆盖为无声时，带参考图的静音请求按 r2v 放行而非按主路线误拒。"""
        from arcreel_market_core.video_backend_contract import VideoAudioMode, VideoCapabilities

        mock_client = AsyncMock()
        _stub_client_completed(mock_client)
        ref = tmp_path / "ref.png"
        ref.write_bytes(image_bytes())

        with bounded_poll_clock(), captured_openai_clients(mock_client):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            caps = VideoCapabilities(
                max_reference_images=1,
                audio_track=VideoAudioMode.ALWAYS_ON,
                reference_route_audio_track=VideoAudioMode.ALWAYS_OFF,
            )
            result = await backend.generate(
                VideoGenerationRequest(
                    prompt="p",
                    output_path=tmp_path / "o.mp4",
                    reference_images=[ref],
                    generate_audio=False,
                    video_capabilities=caps,
                )
            )
        assert result.video_path == tmp_path / "o.mp4"
        mock_client.videos.create.assert_awaited_once()

    @pytest.mark.parametrize(
        ("kind", "code"),
        [
            ("missing_start", "video_start_image_unreadable"),
            ("missing_ref", "video_reference_images_unreadable"),
            ("two_inputs", "video_reference_images_exceeded"),
        ],
    )
    async def test_unusable_image_inputs_rejected_before_submit(self, tmp_path: Path, kind: str, code: str):
        """缺失的图与超出单槽位的图不静默跳过 / 丢弃：照常提交会出片计费却没用上用户给的图。"""
        mock_client = AsyncMock()
        _stub_client_completed(mock_client)
        real = tmp_path / "real.png"
        real.write_bytes(image_bytes())
        extra = tmp_path / "extra.png"
        extra.write_bytes(image_bytes())
        missing = tmp_path / "missing.png"
        inputs = {
            "missing_start": {"start_image": missing},
            "missing_ref": {"reference_images": [missing]},
            "two_inputs": {"start_image": real, "reference_images": [extra]},
        }[kind]

        with captured_openai_clients(mock_client):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            with pytest.raises(VideoCapabilityError) as exc:
                await backend.generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", **inputs))
        assert exc.value.code == code
        mock_client.videos.create.assert_not_awaited()

    async def test_text_to_video(self, tmp_path: Path):
        video_data = b"mp4-video-content"
        mock_client = AsyncMock()
        _stub_client_completed(mock_client, seconds="8", data=video_data)

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            output_path = tmp_path / "output.mp4"
            request = VideoGenerationRequest(
                prompt="A cat walking in the park",
                output_path=output_path,
                aspect_ratio="9:16",
                resolution="720p",
                duration_seconds=8,
            )
            result = await backend.generate(request)

        assert result.provider == PROVIDER_OPENAI
        assert result.model == "sora-2"
        assert result.duration_seconds == 8
        assert result.video_path == output_path
        assert result.task_id == "vid_123"
        assert output_path.read_bytes() == video_data

        call_kwargs = mock_client.videos.create.call_args[1]
        assert call_kwargs["prompt"] == "A cat walking in the park"
        assert call_kwargs["model"] == "sora-2"
        assert call_kwargs["seconds"] == "8"
        assert call_kwargs["size"] == "720x1280"
        assert "input_reference" not in call_kwargs

    async def test_image_to_video(self, tmp_path: Path):
        start_image = tmp_path / "start.png"
        start_image.write_bytes(image_bytes())

        mock_client = AsyncMock()
        _stub_client_completed(mock_client, seconds="4")

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            output_path = tmp_path / "output.mp4"
            request = VideoGenerationRequest(
                prompt="Animate this",
                output_path=output_path,
                start_image=start_image,
                duration_seconds=4,
            )
            result = await backend.generate(request)

        assert result.duration_seconds == 4
        call_kwargs = mock_client.videos.create.call_args[1]
        ref = call_kwargs["input_reference"]
        assert isinstance(ref, tuple)
        assert ref[0] == "start.png"
        assert isinstance(ref[1], bytes)
        assert ref[2] == "image/png"

    async def test_start_image_encoding_keeps_event_loop_running(self, tmp_path: Path, monkeypatch):
        """首帧读字节做 multipart 上传体，必须卸载到线程，否则事件循环被读堵住。"""
        start_image = tmp_path / "start.png"
        start_image.write_bytes(image_bytes())

        mock_client = AsyncMock()
        _stub_client_completed(mock_client, seconds="4")

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            request = VideoGenerationRequest(
                prompt="Animate this",
                output_path=tmp_path / "output.mp4",
                start_image=start_image,
                duration_seconds=4,
            )
            with blocking_file_read_gate(monkeypatch, start_image) as gate:
                task = asyncio.create_task(backend.generate(request))
                await gate.wait_until_read_started()
                gate.release()
                await task
                gate.assert_read_was_offloaded()

        ref = mock_client.videos.create.call_args[1]["input_reference"]
        assert ref[0] == "start.png"
        assert ref[2] == "image/png"

    async def test_failed_video_raises(self, tmp_path: Path):
        error = MagicMock()
        error.message = "Content policy violation"
        failed_video = _make_mock_video(status="failed")
        failed_video.error = error

        mock_client = AsyncMock()
        mock_client.videos.create = AsyncMock(return_value=_make_mock_video(status="queued"))
        mock_client.videos.retrieve = AsyncMock(return_value=failed_video)
        mock_client.videos.download_content = AsyncMock()

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            output_path = tmp_path / "output.mp4"
            request = VideoGenerationRequest(
                prompt="Bad content",
                output_path=output_path,
            )
            with pytest.raises(RuntimeError, match="Sora 视频生成失败"):
                await backend.generate(request)

        mock_client.videos.download_content.assert_not_called()

    async def test_duration_passthrough(self, tmp_path: Path):
        """所有 duration 值应原值透传到 SDK，不被 _map_duration 改写。"""
        mock_client = AsyncMock()
        _stub_client_completed(mock_client, seconds="6")

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")

            for seconds in [3, 4, 5, 6, 7, 8, 10, 12, 15, 20]:
                output_path = tmp_path / f"output_{seconds}.mp4"
                request = VideoGenerationRequest(
                    prompt="test",
                    output_path=output_path,
                    duration_seconds=seconds,
                )
                await backend.generate(request)
                call_kwargs = mock_client.videos.create.call_args[1]
                assert call_kwargs["seconds"] == str(seconds), f"duration={seconds}"

    async def test_video_seconds_none_fallback(self, tmp_path: Path):
        """当 API 返回 video.seconds=None 时，应回退到请求的 duration。"""
        mock_client = AsyncMock()
        _stub_client_completed(mock_client, seconds=None)

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            output_path = tmp_path / "output.mp4"
            request = VideoGenerationRequest(
                prompt="test",
                output_path=output_path,
                duration_seconds=6,
            )
            result = await backend.generate(request)

        assert result.duration_seconds == 6

    async def test_size_mapping(self, tmp_path: Path):
        mock_client = AsyncMock()
        _stub_client_completed(mock_client, seconds="4")

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")

            for aspect, expected_size in [("9:16", "720x1280"), ("16:9", "1280x720")]:
                output_path = tmp_path / f"output_{aspect.replace(':', '_')}.mp4"
                request = VideoGenerationRequest(
                    prompt="test",
                    output_path=output_path,
                    aspect_ratio=aspect,
                    resolution="720p",
                )
                await backend.generate(request)
                call_kwargs = mock_client.videos.create.call_args[1]
                assert call_kwargs["size"] == expected_size, f"aspect={aspect}"

    async def test_content_download_retry_does_not_regenerate(self, tmp_path: Path):
        """内容下载 502 失败后应单独重试下载，而非重新创建任务。"""
        error = InternalServerError(
            message="Failed to resolve Vertex video URL",
            response=MagicMock(status_code=502, headers={}),
            body=None,
        )
        mock_client = AsyncMock()
        mock_client.videos.create = AsyncMock(return_value=_make_mock_video(status="queued"))
        mock_client.videos.retrieve = AsyncMock(return_value=_make_mock_video(status="completed", seconds="8"))
        mock_client.videos.download_content = AsyncMock(side_effect=[error, error, _make_mock_content(b"video-data")])

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            output_path = tmp_path / "output.mp4"
            request = VideoGenerationRequest(
                prompt="test",
                output_path=output_path,
                duration_seconds=8,
            )
            result = await backend.generate(request)

        assert result.video_path == output_path
        assert output_path.read_bytes() == b"video-data"
        assert mock_client.videos.create.call_count == 1
        assert mock_client.videos.download_content.call_count == 3

    async def test_content_download_all_retries_exhausted(self, tmp_path: Path):
        """内容下载全部重试耗尽后应抛出异常，且不重新生成视频。"""
        error = InternalServerError(
            message="Failed to resolve Vertex video URL",
            response=MagicMock(status_code=502, headers={}),
            body=None,
        )
        mock_client = AsyncMock()
        mock_client.videos.create = AsyncMock(return_value=_make_mock_video(status="queued"))
        mock_client.videos.retrieve = AsyncMock(return_value=_make_mock_video(status="completed", seconds="8"))
        mock_client.videos.download_content = AsyncMock(side_effect=error)

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            output_path = tmp_path / "output.mp4"
            request = VideoGenerationRequest(
                prompt="test",
                output_path=output_path,
                duration_seconds=8,
            )
            with pytest.raises(RuntimeError, match="Failed to resolve Vertex video URL"):
                await backend.generate(request)

        assert mock_client.videos.create.call_count == 1

    async def test_content_download_non_retryable_error_fails_immediately(self, tmp_path: Path):
        """不可重试的下载错误（如 4xx）应立即失败，不浪费退避时间。"""
        from openai import AuthenticationError

        error = AuthenticationError(
            message="Invalid API key",
            response=MagicMock(status_code=401, headers={}),
            body=None,
        )
        mock_client = AsyncMock()
        mock_client.videos.create = AsyncMock(return_value=_make_mock_video(status="queued"))
        mock_client.videos.retrieve = AsyncMock(return_value=_make_mock_video(status="completed", seconds="8"))
        mock_client.videos.download_content = AsyncMock(side_effect=error)

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            output_path = tmp_path / "output.mp4"
            request = VideoGenerationRequest(
                prompt="test",
                output_path=output_path,
                duration_seconds=8,
            )
            with pytest.raises(AuthenticationError):
                await backend.generate(request)

        assert mock_client.videos.download_content.call_count == 1
        assert not output_path.exists()

    async def test_polls_until_completed_for_nonstandard_status(self, tmp_path: Path):
        """OpenAI 兼容网关返回非标 status（如 NOT_START / running）时，必须继续轮询直到 completed。

        SDK 内置 poll 只识别 4 种标准状态，遇到非标状态会提前退出并下载未就绪任务
        （400 Task is not completed yet），因此后端不得依赖它。
        """
        mock_client = AsyncMock()
        mock_client.videos.create = AsyncMock(return_value=_make_mock_video(status="queued"))
        mock_client.videos.retrieve = AsyncMock(
            side_effect=[
                _make_mock_video(status="NOT_START"),
                _make_mock_video(status="running"),
                _make_mock_video(status="in_progress"),
                _make_mock_video(status="completed", seconds="8"),
            ]
        )
        mock_client.videos.download_content = AsyncMock(return_value=_make_mock_content(b"v"))

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            output_path = tmp_path / "output.mp4"
            request = VideoGenerationRequest(
                prompt="test",
                output_path=output_path,
                duration_seconds=8,
            )
            result = await backend.generate(request)

        assert mock_client.videos.retrieve.call_count == 4
        assert mock_client.videos.download_content.call_count == 1
        assert result.video_path == output_path

    async def test_first_retrieve_completed_skips_polling_sleep(self, tmp_path: Path):
        """首次 retrieve 即返回 completed 时只查一次、不等 poll_interval 就下载。

        _poll_until_complete 无条件走 poll_with_retry；其循环「先查再等」，首查即终态
        时直接返回、不落入 sleep。记录的查询次数足以判定该次序成立。
        """
        retrieved: list[str] = []

        async def _retrieve(video_id: str):
            retrieved.append(video_id)
            return _make_mock_video(status="completed", seconds="8")

        mock_client = AsyncMock()
        mock_client.videos.create = AsyncMock(return_value=_make_mock_video(status="queued"))
        mock_client.videos.retrieve = _retrieve
        mock_client.videos.download_content = AsyncMock(return_value=_make_mock_content(b"v"))

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            output_path = tmp_path / "output.mp4"
            request = VideoGenerationRequest(
                prompt="test",
                output_path=output_path,
                duration_seconds=8,
            )
            await backend.generate(request)

        assert retrieved == ["vid_123"]
        assert output_path.read_bytes() == b"v"

    async def test_first_retrieve_failed_raises_before_sleep(self, tmp_path: Path):
        """首次 retrieve 即返回 failed 时直接抛错：poll_with_retry 首查经 is_failed 判定即抛，不落入 sleep。"""
        err = MagicMock()
        err.message = "moderation rejected"
        failed = _make_mock_video(status="failed")
        failed.error = err

        mock_client = AsyncMock()
        mock_client.videos.create = AsyncMock(return_value=_make_mock_video(status="queued"))
        mock_client.videos.retrieve = AsyncMock(return_value=failed)
        mock_client.videos.download_content = AsyncMock()

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            output_path = tmp_path / "output.mp4"
            request = VideoGenerationRequest(
                prompt="bad",
                output_path=output_path,
                duration_seconds=8,
            )
            with pytest.raises(RuntimeError, match="Sora 视频生成失败"):
                await backend.generate(request)

        assert mock_client.videos.retrieve.call_count == 1
        mock_client.videos.download_content.assert_not_called()
        assert not output_path.exists()

    async def test_polls_failed_status_raises_without_download(self, tmp_path: Path):
        """轮询期间出现 status='failed' 应直接抛错，不进入下载。"""
        err = MagicMock()
        err.message = "moderation rejected"
        failed = _make_mock_video(status="failed")
        failed.error = err

        mock_client = AsyncMock()
        mock_client.videos.create = AsyncMock(return_value=_make_mock_video(status="queued"))
        mock_client.videos.retrieve = AsyncMock(
            side_effect=[
                _make_mock_video(status="in_progress"),
                failed,
            ]
        )
        mock_client.videos.download_content = AsyncMock()

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            output_path = tmp_path / "output.mp4"
            request = VideoGenerationRequest(
                prompt="bad",
                output_path=output_path,
                duration_seconds=8,
            )
            with pytest.raises(RuntimeError, match="Sora 视频生成失败"):
                await backend.generate(request)

        mock_client.videos.download_content.assert_not_called()

    async def test_resume_video_polls_existing_job(self, tmp_path: Path):
        """resume_video 仅 poll + 下载,不调 videos.create (ADR 0007)。"""
        video_data = b"resumed-content"
        mock_client = AsyncMock()
        mock_client.videos.create = AsyncMock(side_effect=AssertionError("resume 不应调 create"))
        mock_client.videos.retrieve = AsyncMock(return_value=_make_mock_video(status="completed", seconds="8"))
        mock_client.videos.download_content = AsyncMock(return_value=_make_mock_content(video_data))

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            output_path = tmp_path / "out.mp4"
            request = VideoGenerationRequest(
                prompt="resumed", output_path=output_path, aspect_ratio="9:16", duration_seconds=8
            )
            result = await backend.resume_video("vid_existing", request)

        mock_client.videos.create.assert_not_called()
        mock_client.videos.retrieve.assert_called_with("vid_existing")
        assert result.video_path == output_path
        assert output_path.read_bytes() == video_data

    async def test_download_write_settles_through_cancellation(self, tmp_path: Path):
        """成片字节已到手：取消落在写盘期间时，写入先结算，取消随之消失，后续 faststart 与产物提交照常执行。"""
        mock_client = AsyncMock()
        mock_client.videos.retrieve = AsyncMock(return_value=_make_mock_video(status="completed", seconds="8"))
        mock_client.videos.download_content = AsyncMock(return_value=_make_mock_content(b"resumed-content"))
        gate = WriteGate()
        output_path = GatedWritePath(tmp_path / "out.mp4").attach(gate)
        written = tmp_path / "out.mp4"

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            request = VideoGenerationRequest(
                prompt="resumed", output_path=output_path, aspect_ratio="9:16", duration_seconds=8
            )
            steps = await cancel_during_write(lambda: backend.resume_video("vid_existing", request), gate)

        assert steps == ["follow-up"]
        assert written.read_bytes() == b"resumed-content"

    async def test_poll_recognizes_expired_status(self, tmp_path: Path):
        """retrieve 返回 status='expired' → 抛 ResumeExpiredError，而不是白等 max_wait。"""
        from arcreel_market_core.video_backend_contract import ResumeExpiredError

        mock_client = AsyncMock()
        expired_video = _make_mock_video(status="expired", video_id="vid_exp")
        mock_client.videos.retrieve = AsyncMock(return_value=expired_video)

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            request = VideoGenerationRequest(
                prompt="x", output_path=tmp_path / "out.mp4", aspect_ratio="9:16", duration_seconds=8
            )
            with pytest.raises(ResumeExpiredError) as ei:
                await backend.resume_video("vid_exp", request)
            assert ei.value.job_id == "vid_exp"
            assert ei.value.provider == PROVIDER_OPENAI

    async def test_is_openai_not_found_no_loose_string_match(self):
        """不做 "not found" / "expired" 子串兜底，避免业务字符串误判；只认结构化 404。"""
        from lib.backends.video_backends.openai import _is_openai_not_found

        assert _is_openai_not_found(RuntimeError("file not found in storage")) is False
        assert _is_openai_not_found(RuntimeError("session expired but task is fine")) is False
        exc = RuntimeError("any")
        exc.status_code = 404
        assert _is_openai_not_found(exc) is True

    async def test_resume_video_not_found_raises_resume_expired(self, tmp_path: Path):
        """job 不存在/已过期 → ResumeExpiredError(走 [resume_expired] 路径)。"""
        from openai import NotFoundError

        from arcreel_market_core.video_backend_contract import ResumeExpiredError

        mock_client = AsyncMock()
        not_found = NotFoundError(
            message="video not found", response=MagicMock(status_code=404), body={"error": "not_found"}
        )
        mock_client.videos.retrieve = AsyncMock(side_effect=not_found)

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            request = VideoGenerationRequest(
                prompt="x", output_path=tmp_path / "out.mp4", aspect_ratio="9:16", duration_seconds=8
            )
            with pytest.raises(ResumeExpiredError) as ei:
                await backend.resume_video("vid_expired", request)
            assert ei.value.job_id == "vid_expired"
            assert ei.value.provider == PROVIDER_OPENAI

    async def test_generate_expired_status_raises_runtime_error_not_resume_expired(self, tmp_path: Path):
        """generate 路径下 status='expired' 抛 RuntimeError 而不是 ResumeExpiredError。

        fresh submit 路径不该带 [resume_expired] 语义——后者只有 worker 重启接续场景才用。
        """
        from arcreel_market_core.video_backend_contract import ResumeExpiredError

        mock_client = AsyncMock()
        mock_client.videos.create = AsyncMock(return_value=_make_mock_video(status="queued", video_id="vid_new"))
        mock_client.videos.retrieve = AsyncMock(return_value=_make_mock_video(status="expired", video_id="vid_new"))

        with (
            captured_openai_clients(mock_client),
            bounded_poll_clock(),
        ):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            request = VideoGenerationRequest(
                prompt="x", output_path=tmp_path / "out.mp4", aspect_ratio="9:16", duration_seconds=8
            )
            with pytest.raises(RuntimeError) as ei:
                await backend.generate(request)
            assert "expired" in str(ei.value).lower()
            assert not isinstance(ei.value, ResumeExpiredError), "generate 路径不应抛 ResumeExpiredError"


class TestProxyStatusSynonyms:
    """OpenAI 兼容代理网关（NewAPI 系）转发非 Sora 型号时会透传底层厂商状态串。

    终态判定若只认 Sora 文档里的字面量，已就绪的任务会一直轮询到 max_wait 超时——
    用户侧看到失败，供应商侧有成品且已计费。
    """

    @pytest.mark.parametrize("proxy_status", ["succeeded", "success", "SUCCEEDED", "  succeeded  "])
    async def test_success_synonyms_finish_polling_and_download(self, tmp_path: Path, proxy_status: str):
        mock_client = AsyncMock()
        mock_client.videos.create = AsyncMock(return_value=_make_mock_video(status="queued"))
        mock_client.videos.retrieve = AsyncMock(return_value=_make_mock_video(status=proxy_status))
        mock_client.videos.download_content = AsyncMock(return_value=_make_mock_content(b"v"))

        with bounded_poll_clock(), captured_openai_clients(mock_client):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            output_path = tmp_path / "out.mp4"
            result = await backend.generate(
                VideoGenerationRequest(prompt="p", output_path=output_path, duration_seconds=8)
            )

        assert mock_client.videos.retrieve.call_count == 1
        mock_client.videos.download_content.assert_awaited_once()
        assert result.video_path == output_path
        assert output_path.read_bytes() == b"v"

    @pytest.mark.parametrize("proxy_status", ["error", "fail", "FAILED", "canceled"])
    async def test_failure_synonyms_raise_immediately(self, tmp_path: Path, proxy_status: str):
        err = MagicMock()
        err.message = "upstream rejected"
        failed = _make_mock_video(status=proxy_status)
        failed.error = err

        mock_client = AsyncMock()
        mock_client.videos.create = AsyncMock(return_value=_make_mock_video(status="queued"))
        mock_client.videos.retrieve = AsyncMock(return_value=failed)
        mock_client.videos.download_content = AsyncMock()

        with bounded_poll_clock(), captured_openai_clients(mock_client):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            with pytest.raises(RuntimeError, match="Sora 视频生成失败"):
                await backend.generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8)
                )

        assert mock_client.videos.retrieve.call_count == 1
        mock_client.videos.download_content.assert_not_awaited()

    async def test_uppercase_expired_still_splits_generate_and_resume(self, tmp_path: Path):
        """大写 EXPIRED 同样命中过期档：generate 抛 RuntimeError、resume 抛 ResumeExpiredError。"""
        from arcreel_market_core.video_backend_contract import ResumeExpiredError

        mock_client = AsyncMock()
        mock_client.videos.create = AsyncMock(return_value=_make_mock_video(status="queued", video_id="vid_new"))
        mock_client.videos.retrieve = AsyncMock(return_value=_make_mock_video(status="EXPIRED", video_id="vid_new"))

        with bounded_poll_clock(), captured_openai_clients(mock_client):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            request = VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8)

            with pytest.raises(RuntimeError) as ei:
                await backend.generate(request)
            assert not isinstance(ei.value, ResumeExpiredError)

            with pytest.raises(ResumeExpiredError) as resume_ei:
                await backend.resume_video("vid_new", request)
            assert resume_ei.value.job_id == "vid_new"


class TestFailureMessage:
    """失败原因要以可读文本落进 task.error_message —— 用户在任务面板读的就是这一句。"""

    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            (VideoCreateError(code="moderation_blocked", message="content policy"), "content policy"),
            ({"code": 500, "message": "upstream down"}, "upstream down"),
            ({"code": "billing_hard_limit_reached"}, "billing_hard_limit_reached"),
            ({"code": 500}, "500"),
            ("boom", "boom"),
            (None, "unknown"),
            ({"detail": "internal"}, "unknown"),
            (SimpleNamespace(), "unknown"),
        ],
    )
    async def test_provider_reason_reaches_error_message(self, tmp_path: Path, error, expected: str):
        failed = _make_mock_video(status="failed")
        failed.error = error

        mock_client = AsyncMock()
        mock_client.videos.create = AsyncMock(return_value=_make_mock_video(status="queued"))
        mock_client.videos.retrieve = AsyncMock(return_value=failed)
        mock_client.videos.download_content = AsyncMock()

        with bounded_poll_clock(), captured_openai_clients(mock_client):
            from lib.backends.video_backends.openai import OpenAIVideoBackend

            backend = OpenAIVideoBackend(api_key="test-key", model="sora-2")
            with pytest.raises(RuntimeError) as ei:
                await backend.generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8)
                )

        assert str(ei.value) == f"Sora 视频生成失败: {expected}"


_RELAY_A = "https://relay-a.example.com/v1"
_RELAY_B = "https://relay-b.example.com/v1"


def _video_json(video_id: str, status: str) -> dict:
    return {
        "id": video_id,
        "object": "video",
        "model": "sora-2",
        "status": status,
        "progress": 100 if status == "completed" else 0,
        "seconds": "8",
        "size": "720x1280",
        "created_at": 1,
    }


class TestSubmittedBaseUrlReplay:
    """挂在自定义供应商下的 OpenAI 视频协议：提交时落下实际请求域名，续跑按该域名轮询与取件。

    真实 SDK client，respx 在 transport 层拦截。
    """

    async def test_generate_persists_request_base_url(self, tmp_path: Path):
        from lib.backends.video_backends.openai import OpenAIVideoBackend

        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            router.post(f"{_RELAY_A}/videos").mock(
                return_value=httpx.Response(200, json=_video_json("vid-a", "queued"))
            )
            router.get(f"{_RELAY_A}/videos/vid-a").mock(
                return_value=httpx.Response(200, json=_video_json("vid-a", "completed"))
            )
            router.get(f"{_RELAY_A}/videos/vid-a/content").mock(return_value=httpx.Response(200, content=b"mp4"))

            await OpenAIVideoBackend(api_key="k", model="sora-2", base_url=f"{_RELAY_A}/").generate(
                VideoGenerationRequest(
                    prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8, task_id="db-task-a"
                )
            )

        assert [(r["job_id"], r["base_url"]) for r in persisted] == [("vid-a", _RELAY_A)]

    async def test_resume_polls_and_downloads_from_submitted_base_url(self, tmp_path: Path):
        from lib.backends.video_backends.openai import OpenAIVideoBackend

        with capture_http() as router, bounded_poll_clock():
            poll = router.get(f"{_RELAY_A}/videos/vid-a").mock(
                return_value=httpx.Response(200, json=_video_json("vid-a", "completed"))
            )
            content = router.get(f"{_RELAY_A}/videos/vid-a/content").mock(
                return_value=httpx.Response(200, content=b"resumed")
            )
            current = router.get(url__regex=r"^https://relay-b\.example\.com/").mock(
                return_value=httpx.Response(404, json={"error": {"message": "not found"}})
            )

            result = await OpenAIVideoBackend(api_key="k", model="sora-2", base_url=_RELAY_B).resume_video(
                "vid-a",
                VideoGenerationRequest(
                    prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8, submitted_base_url=_RELAY_A
                ),
            )

            assert only_request(poll).headers["Authorization"] == "Bearer k"
            assert only_request(content).headers["Authorization"] == "Bearer k"
            assert current.call_count == 0

        assert result.task_id == "vid-a"
        assert (tmp_path / "out.mp4").read_bytes() == b"resumed"


class TestOpenAISubmitRetryBoundary:
    """OpenAI SDK 视频创建提交边界：真实 AsyncOpenAI + respx 验证实际出站 POST 次数。"""

    @pytest.mark.parametrize("status", [502, 504])
    async def test_ambiguous_gateway_status_sends_single_post_with_billing_hint(self, tmp_path: Path, status: int):
        from lib.backends.http_status_errors import AmbiguousGatewaySubmitError
        from lib.backends.video_backends.openai import OpenAIVideoBackend

        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/videos").mock(return_value=httpx.Response(status, text="bad gateway"))

            with pytest.raises(AmbiguousGatewaySubmitError) as ei:
                await OpenAIVideoBackend(api_key="k", model="sora-2", base_url=_RELAY_A).generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8)
                )

        assert create.call_count == 1
        stored = encode_task_failure_message(ei.value)
        assert stored == f'[submit_gateway_ambiguous] {{"status": {status}}}'
        problem = problem_from_task_failure(stored)
        assert problem.action is GenerationAction.NONE

    @pytest.mark.parametrize(
        "transport_exc",
        [httpx.ReadTimeout("read timed out"), httpx.RemoteProtocolError("server disconnected")],
        ids=["read-timeout", "remote-disconnect"],
    )
    async def test_ambiguous_transport_error_sends_single_post(self, tmp_path: Path, transport_exc: Exception):
        from lib.backends.http_status_errors import AmbiguousSubmitError
        from lib.backends.video_backends.openai import OpenAIVideoBackend
        from lib.billing.call_failure import CallErrorCode, classify_call_failure

        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/videos").mock(side_effect=transport_exc)

            with pytest.raises(AmbiguousSubmitError) as ei:
                await OpenAIVideoBackend(api_key="k", model="sora-2", base_url=_RELAY_A).generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8)
                )

        assert create.call_count == 1
        assert "[create_ambiguous]" in str(ei.value)
        assert problem_from_task_failure(encode_task_failure_message(ei.value)).action == GenerationAction.NONE
        assert "手动重试" in str(ei.value)
        if isinstance(transport_exc, httpx.ReadTimeout):
            assert classify_call_failure(ei.value).error_code == CallErrorCode.TIMEOUT

    @pytest.mark.parametrize(
        "first_failure",
        [
            httpx.ConnectError("refused"),
            httpx.ConnectTimeout("connect timed out"),
            httpx.Response(408, text="timeout"),
            httpx.Response(425, text="too early"),
            httpx.Response(429, text="rate limited"),
            httpx.Response(500, text="internal error"),
            httpx.Response(503, text="unavailable"),
        ],
        ids=["connect-error", "connect-timeout", "408", "425", "429", "500", "503"],
    )
    async def test_not_sent_and_allowed_transient_errors_retry_once_and_succeed(self, tmp_path: Path, first_failure):
        from lib.backends.video_backends.openai import OpenAIVideoBackend

        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/videos").mock(
                side_effect=[first_failure, httpx.Response(200, json=_video_json("vid-ok", "queued"))]
            )
            router.get(f"{_RELAY_A}/videos/vid-ok").mock(
                return_value=httpx.Response(200, json=_video_json("vid-ok", "completed"))
            )
            router.get(f"{_RELAY_A}/videos/vid-ok/content").mock(return_value=httpx.Response(200, content=b"mp4"))

            result = await OpenAIVideoBackend(api_key="k", model="sora-2", base_url=_RELAY_A).generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8)
            )

        assert create.call_count == 2
        assert result.task_id == "vid-ok"
        assert (tmp_path / "out.mp4").read_bytes() == b"mp4"

    async def test_retryable_submit_exhausts_single_layer_budget_without_sdk_stacking(self, tmp_path: Path):
        from lib.backends.video_backends.openai import OpenAIVideoBackend

        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/videos").mock(return_value=httpx.Response(503, text="unavailable"))

            with pytest.raises(InternalServerError):
                await OpenAIVideoBackend(api_key="k", model="sora-2", base_url=_RELAY_A).generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8)
                )

        assert create.call_count == 3

    @pytest.mark.parametrize("status", [400, 404, 413])
    async def test_deterministic_4xx_sends_single_post(self, tmp_path: Path, status: int):
        from openai import APIStatusError

        from lib.backends.video_backends.openai import OpenAIVideoBackend

        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/videos").mock(
                return_value=httpx.Response(status, json={"error": {"message": "rejected"}})
            )

            with pytest.raises(APIStatusError) as ei:
                await OpenAIVideoBackend(api_key="k", model="sora-2", base_url=_RELAY_A).generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8)
                )

        assert create.call_count == 1
        assert ei.value.status_code == status

    async def test_poll_still_retries_gateway_and_read_timeout_without_recreating(self, tmp_path: Path):
        from lib.backends.video_backends.openai import OpenAIVideoBackend

        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_RELAY_A}/videos").mock(
                return_value=httpx.Response(200, json=_video_json("vid-poll", "queued"))
            )
            retrieve = router.get(f"{_RELAY_A}/videos/vid-poll").mock(
                side_effect=[
                    httpx.Response(502, text="bad gateway"),
                    httpx.ReadTimeout("poll timeout"),
                    httpx.Response(200, json=_video_json("vid-poll", "completed")),
                ]
            )
            router.get(f"{_RELAY_A}/videos/vid-poll/content").mock(return_value=httpx.Response(200, content=b"mp4"))

            result = await OpenAIVideoBackend(api_key="k", model="sora-2", base_url=_RELAY_A).generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8)
            )

        assert create.call_count == 1
        assert retrieve.call_count == 3
        assert result.task_id == "vid-poll"
