"""AgnesVideoBackend 单元测试（capture_http() 捕获出站请求，假表压缩轮询等待）。"""

import base64
import re
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

import httpx2
import pytest

from arcreel_market_core.video_backend_contract import (
    ProviderResponseStage,
    ResumeExpiredError,
    VideoAudioMode,
    VideoCapabilityError,
    VideoGenerationRequest,
)
from lib.backends.http_status_errors import ArtifactDownloadError
from lib.backends.providers import PROVIDER_AGNES
from lib.backends.video_backends.agnes import Agnes25VideoBackend, AgnesVideoBackend
from tests.factories import image_bytes
from tests.fakes import bounded_poll_clock, captured_provider_job_ids
from tests.http_capture import HttpMockRoute, capture_http, only_request, request_json

_BASE_URL = "https://x/v1"
_GATEWAY_BASE_URL = "https://apihub.agnes-ai.com/v1"
_DOWNLOAD_HOSTS = r"https://(cdn\.agnes|platform-outputs\.agnes-ai\.com)/"


class _AgnesRoutes(NamedTuple):
    """Agnes 的四条出站流量：建任务、任务轮询、成片查询、成片下载。"""

    submit: HttpMockRoute
    poll: HttpMockRoute
    query: HttpMockRoute
    download: HttpMockRoute


@contextmanager
def _agnes_api(*, base_url: str = _BASE_URL) -> Generator[_AgnesRoutes]:
    host = base_url.removesuffix("/v1")
    with capture_http() as router:
        yield _AgnesRoutes(
            submit=router.post(f"{base_url}/videos"),
            poll=router.get(url__regex=rf"^{re.escape(base_url)}/videos/[^/]+$"),
            query=router.get(f"{host}/agnesapi"),
            download=router.get(url__regex=rf"^{_DOWNLOAD_HOSTS}"),
        )


def _json(body: dict, status_code: int = 200) -> httpx2.Response:
    return httpx2.Response(status_code, json=body)


def _queued(task_id: str = "task-1") -> httpx2.Response:
    return _json({"task_id": task_id, "status": "queued"})


def _completed(task_id: str = "task-1", url: str = "https://cdn.agnes/out.mp4", **extra) -> dict:
    """完成态响应：成片 URL 落在直接字段 ``url``；``remixed_from_video_id`` 是 remix 来源，
    普通图生/文生视频恒为 null，用 extra 显式覆盖才走旧网关兼容路径。
    """
    body = {
        "task_id": task_id,
        "status": "completed",
        "size": "720x1280",
        "url": url,
        "remixed_from_video_id": None,
    }
    body.update(extra)
    return body


def _request(tmp_path: Path, **overrides) -> VideoGenerationRequest:
    params: dict = {
        "prompt": "p",
        "output_path": tmp_path / "o.mp4",
        "aspect_ratio": "9:16",
        "duration_seconds": 5,
    }
    params.update(overrides)
    return VideoGenerationRequest(**params)


def _write_image(path: Path, payload: bytes) -> Path:
    path.write_bytes(payload)
    return path


def _sent_payload(routes: _AgnesRoutes) -> dict:
    return request_json(only_request(routes.submit))


class TestCapabilities:
    def test_name_and_default_model(self):
        backend = AgnesVideoBackend(api_key="sk-test", base_url=_GATEWAY_BASE_URL)
        assert backend.name == PROVIDER_AGNES
        assert backend.model == "agnes-video-v2.0"

    def test_default_model_when_unset(self):
        backend = AgnesVideoBackend(api_key="sk-test")
        assert backend.model == "agnes-video-v2.0"

    def test_default_v25_flash_capabilities(self):
        backend = Agnes25VideoBackend(api_key="sk-test")
        caps = backend.video_capabilities
        assert caps.first_frame is True
        assert caps.last_frame is True
        assert caps.max_reference_images is None
        assert caps.audio_track is VideoAudioMode.ALWAYS_ON

    @pytest.mark.parametrize(
        ("model", "max_reference_images", "audio_track"),
        [
            ("agnes-video-v2.0", 4, VideoAudioMode.ALWAYS_OFF),
            ("agnes-video-2.5-flash", 5, VideoAudioMode.ALWAYS_ON),
            ("agnes-video-2.5", 8, VideoAudioMode.ALWAYS_ON),
        ],
    )
    def test_video_capabilities_by_model(self, model: str, max_reference_images: int, audio_track: VideoAudioMode):
        from lib.backends.backend_assembly.specs import builtin_video_capabilities_for_model

        caps = builtin_video_capabilities_for_model("agnes", model)
        assert caps.first_frame is True
        assert caps.last_frame is True
        assert caps.max_reference_images == max_reference_images
        assert caps.audio_track is audio_track


class TestNumFramesAndSizeAtHttpBoundary:
    @pytest.mark.parametrize(
        ("duration", "expected_frames"),
        [(1, 25), (3, 73), (5, 121), (10, 241), (18, 433), (30, 721)],
    )
    async def test_duration_maps_to_8n_plus_1_num_frames_on_submit(
        self, tmp_path: Path, duration: int, expected_frames: int
    ):
        with _agnes_api() as routes:
            routes.submit.mock(return_value=_queued("t-frames"))
            routes.poll.mock(return_value=_json(_completed("t-frames", seconds=str(duration))))
            routes.download.mock(return_value=httpx2.Response(200, content=b"mp4"))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            await backend.generate(
                _request(tmp_path, duration_seconds=duration, resolution="720p", aspect_ratio="9:16")
            )

        body = _sent_payload(routes)
        assert body["num_frames"] == expected_frames
        assert (body["num_frames"] - 1) % 8 == 0
        assert (body["width"], body["height"]) == (720, 1280)
        assert body["width"] % 8 == 0
        assert body["height"] % 8 == 0


class TestDurationBillingAtHttpBoundary:
    """实际计费时长必须取顶层 seconds（或二次查询 seconds），绝不读 processing wall-time usage.duration_seconds。"""

    @pytest.mark.parametrize(
        ("poll_extra", "expected_duration"),
        [
            ({"seconds": "8.0", "usage": {"duration_seconds": 184}}, 8),
            ({"seconds": "7"}, 7),
            ({"seconds": 10}, 10),
            ({"seconds": "10.0"}, 10),
            ({"seconds": "9.6"}, 10),
            ({"seconds": "9.4"}, 9),
            ({"seconds": 4.5}, 5),
            ({"usage": {"duration_seconds": 184}}, 5),
            ({"seconds": "0", "usage": {"duration_seconds": 184}}, 5),
            ({"seconds": -3}, 5),
            ({"seconds": "abc"}, 5),
            ({"seconds": None}, 5),
        ],
    )
    async def test_extracts_top_level_seconds_and_ignores_usage_wall_time(
        self, tmp_path: Path, poll_extra: dict, expected_duration: int
    ):
        with _agnes_api() as routes:
            routes.submit.mock(return_value=_queued("t-dur"))
            routes.poll.mock(return_value=_json(_completed("t-dur", **poll_extra)))
            routes.download.mock(return_value=httpx2.Response(200, content=b"mp4"))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            result = await backend.generate(_request(tmp_path, duration_seconds=5))

        assert result.duration_seconds == expected_duration

    async def test_falls_back_to_query_seconds_when_poll_omits_seconds(self, tmp_path: Path):
        with _agnes_api(base_url=_GATEWAY_BASE_URL) as routes:
            routes.submit.mock(return_value=_queued("t-qdur"))
            routes.poll.mock(
                return_value=_json(
                    {
                        "task_id": "t-qdur",
                        "video_id": "vid-qdur",
                        "status": "completed",
                        "usage": {"duration_seconds": 184},
                    }
                )
            )
            routes.query.mock(
                return_value=_json({"video_id": "vid-qdur", "seconds": "8.0", "url": "https://cdn.agnes/out.mp4"})
            )
            routes.download.mock(return_value=httpx2.Response(200, content=b"mp4"))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_GATEWAY_BASE_URL)
            result = await backend.generate(_request(tmp_path, duration_seconds=5))

        assert result.duration_seconds == 8


class TestTextToVideo:
    async def test_reference_audio_rejected_before_submit(self, tmp_path: Path):
        """请求体没有参考音频字段，拒绝而不是丢弃后照常提交。"""
        audio = tmp_path / "voice.mp3"
        audio.write_bytes(b"ID3")
        with _agnes_api(base_url=_GATEWAY_BASE_URL) as routes:
            backend = AgnesVideoBackend(api_key="sk-test", model="agnes-video-v2.0", base_url=_GATEWAY_BASE_URL)
            with pytest.raises(VideoCapabilityError) as exc:
                await backend.generate(_request(tmp_path, reference_audio_files=[audio]))
        assert exc.value.code == "video_reference_audio_unsupported"
        assert not routes.submit.called

    async def test_happy_path_submits_and_polls(self, tmp_path: Path):
        with _agnes_api(base_url=_GATEWAY_BASE_URL) as routes:
            routes.submit.mock(return_value=_queued("task-42"))
            routes.poll.mock(return_value=_json(_completed("task-42", seconds="5.0")))
            routes.download.mock(return_value=httpx2.Response(200, content=b"mp4-bytes"))

            backend = AgnesVideoBackend(api_key="sk-test", model="agnes-video-v2.0", base_url=_GATEWAY_BASE_URL)
            result = await backend.generate(
                _request(
                    tmp_path,
                    prompt="A cat running",
                    output_path=tmp_path / "out.mp4",
                    resolution="720p",
                    seed=7,
                )
            )

        assert result.video_path == tmp_path / "out.mp4"
        assert result.video_path.read_bytes() == b"mp4-bytes"
        assert result.provider == PROVIDER_AGNES
        assert result.model == "agnes-video-v2.0"
        assert result.duration_seconds == 5
        assert result.task_id == "task-42"
        assert result.video_uri == "https://cdn.agnes/out.mp4"
        assert result.generate_audio is False

        submitted = only_request(routes.submit)
        assert str(submitted.url) == f"{_GATEWAY_BASE_URL}/videos"
        body = request_json(submitted)
        assert body["model"] == "agnes-video-v2.0"
        assert body["prompt"] == "A cat running"
        assert body["height"] == 1280
        assert body["width"] == 720
        assert body["num_frames"] == 121
        assert body["frame_rate"] == 24
        assert body["seed"] == 7
        assert "image" not in body
        assert "extra_body" not in body
        assert submitted.headers["Authorization"] == "Bearer sk-test"
        assert submitted.extensions["timeout"]["read"] == 300.0

        downloaded = only_request(routes.download)
        assert str(downloaded.url) == "https://cdn.agnes/out.mp4"
        assert "Authorization" not in downloaded.headers

    async def test_submit_prefers_task_id_for_v20(self, tmp_path: Path):
        """v2.0 的轮询路径按 task_id；响应同时带 video_id 时不得改用后者。"""
        with _agnes_api(base_url=_GATEWAY_BASE_URL) as routes:
            routes.submit.mock(return_value=_json({"task_id": "task-v20", "video_id": "video-v20", "status": "queued"}))
            routes.poll.mock(return_value=_json(_completed("task-v20", seconds="5")))
            routes.download.mock(return_value=httpx2.Response(200, content=b"mp4-bytes"))

            backend = AgnesVideoBackend(api_key="sk-test", model="agnes-video-v2.0", base_url=_GATEWAY_BASE_URL)
            result = await backend.generate(_request(tmp_path))

        assert result.task_id == "task-v20"
        assert only_request(routes.poll).url.path == "/v1/videos/task-v20"

    async def test_polls_through_in_progress(self, tmp_path: Path):
        in_progress = _json({"task_id": "t3", "status": "in_progress", "progress": 40})

        with _agnes_api() as routes, bounded_poll_clock():
            routes.submit.mock(return_value=_queued("t3"))
            routes.poll.mock(side_effect=[in_progress, in_progress, _json(_completed("t3"))])
            routes.download.mock(return_value=httpx2.Response(200, content=b"v"))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            result = await backend.generate(_request(tmp_path))

            assert routes.poll.call_count == 3
            assert routes.download.call_count == 1

        assert result.task_id == "t3"


class TestImageChannels:
    async def test_start_image_is_bare_base64_top_level_image(self, tmp_path: Path):
        """起始图为裸 base64（无 data: 前缀），未复用 data-URI helper。"""
        img_bytes = image_bytes()
        img_path = _write_image(tmp_path / "start.png", img_bytes)

        with _agnes_api() as routes:
            routes.submit.mock(return_value=_queued("t1"))
            routes.poll.mock(return_value=_json(_completed("t1")))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            await backend.generate(_request(tmp_path, start_image=img_path))

            body = _sent_payload(routes)

        sent = body["image"]
        assert sent == base64.b64encode(img_bytes).decode("ascii")
        assert not sent.startswith("data:")
        assert "extra_body" not in body

    async def test_first_last_keyframes_extra_body(self, tmp_path: Path):
        start = _write_image(tmp_path / "s.png", image_bytes(1))
        end = _write_image(tmp_path / "e.png", image_bytes(2))

        with _agnes_api() as routes:
            routes.submit.mock(return_value=_queued("t-kf"))
            routes.poll.mock(return_value=_json(_completed("t-kf")))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            await backend.generate(_request(tmp_path, start_image=start, end_image=end))

            body = _sent_payload(routes)

        assert "image" not in body
        extra = body["extra_body"]
        assert extra["mode"] == "keyframes"
        assert extra["image"] == [
            base64.b64encode(image_bytes(1)).decode("ascii"),
            base64.b64encode(image_bytes(2)).decode("ascii"),
        ]
        assert all(not s.startswith("data:") for s in extra["image"])

    async def test_reference_images_extra_body(self, tmp_path: Path):
        ref1 = _write_image(tmp_path / "r1.png", image_bytes(1))
        ref2 = _write_image(tmp_path / "r2.png", image_bytes(2))

        with _agnes_api() as routes:
            routes.submit.mock(return_value=_queued("t-ref"))
            routes.poll.mock(return_value=_json(_completed("t-ref")))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            await backend.generate(_request(tmp_path, reference_images=[ref1, ref2]))

            body = _sent_payload(routes)

        assert "image" not in body
        extra = body["extra_body"]
        assert "mode" not in extra
        assert extra["image"] == [
            base64.b64encode(image_bytes(1)).decode("ascii"),
            base64.b64encode(image_bytes(2)).decode("ascii"),
        ]

    async def test_reference_images_exceeded_raises(self, tmp_path: Path):
        refs = [_write_image(tmp_path / f"r{i}.png", f"r{i}".encode()) for i in range(5)]

        with _agnes_api() as routes:
            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            with pytest.raises(VideoCapabilityError) as ei:
                await backend.generate(_request(tmp_path, reference_images=refs))

            assert ei.value.code == "video_reference_images_exceeded"
            assert routes.submit.call_count == 0

    @pytest.mark.parametrize("with_start", [True, False])
    async def test_reference_images_with_frame_fails_loud(self, tmp_path: Path, with_start: bool):
        """参考图与首/尾帧同时给出时 fail-loud（单通道互斥），不静默走参考图分支丢掉关键帧。"""
        ref = _write_image(tmp_path / "r.png", b"ref")
        frame = _write_image(tmp_path / "f.png", b"frame")

        with _agnes_api() as routes:
            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            with pytest.raises(VideoCapabilityError) as ei:
                await backend.generate(
                    _request(
                        tmp_path,
                        reference_images=[ref],
                        start_image=frame if with_start else None,
                        end_image=None if with_start else frame,
                    )
                )

            assert ei.value.code == "video_reference_images_with_frames_unsupported"
            assert routes.submit.call_count == 0

    async def test_end_image_only_fails_loud(self, tmp_path: Path):
        """仅提供尾帧（无首帧）时 fail-loud——Agnes 无独立尾帧通道，不静默退化为文生视频。"""
        end = _write_image(tmp_path / "e.png", image_bytes(1))

        with _agnes_api() as routes:
            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            with pytest.raises(VideoCapabilityError) as ei:
                await backend.generate(_request(tmp_path, end_image=end))

            assert ei.value.code == "video_end_image_requires_start_image"
            assert routes.submit.call_count == 0

    async def test_missing_start_image_fails_loud(self, tmp_path: Path):
        with _agnes_api() as routes:
            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            with pytest.raises(VideoCapabilityError) as ei:
                await backend.generate(_request(tmp_path, start_image=tmp_path / "missing.png"))

            assert ei.value.code == "video_start_image_unreadable"
            assert routes.submit.call_count == 0

    async def test_missing_end_image_fails_loud_with_end_code(self, tmp_path: Path):
        """首尾帧模式下尾帧缺失：错误码指向尾帧而非首帧。"""
        start = _write_image(tmp_path / "s.png", image_bytes(1))

        with _agnes_api() as routes:
            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            with pytest.raises(VideoCapabilityError) as ei:
                await backend.generate(_request(tmp_path, start_image=start, end_image=tmp_path / "missing-end.png"))

            assert ei.value.code == "video_end_image_unreadable"
            assert routes.submit.call_count == 0

    async def test_empty_reference_is_identified_by_position(self, tmp_path):
        with _agnes_api() as routes:
            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            with pytest.raises(VideoCapabilityError) as caught:
                await backend.generate(_request(tmp_path, reference_images=[Path("")]))
            assert caught.value.code == "video_reference_images_unreadable"
            assert caught.value.params["names"] == "#1"
            assert not routes.submit.called


class TestFailureAndTimeout:
    async def test_failed_status_raises(self, tmp_path: Path):
        with _agnes_api() as routes:
            routes.submit.mock(return_value=_queued("t2"))
            routes.poll.mock(
                return_value=_json({"task_id": "t2", "status": "failed", "error": {"message": "upstream down"}})
            )

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            with pytest.raises(RuntimeError, match="upstream down"):
                await backend.generate(_request(tmp_path))

            assert routes.download.call_count == 0

    async def test_non_failed_terminal_status_fails_fast(self, tmp_path: Path):
        """上游以 cancelled 等非 failed 失败态收尾时快速失败，不轮询到 timeout。"""
        with _agnes_api() as routes:
            routes.submit.mock(return_value=_queued("t-cxl"))
            routes.poll.mock(
                return_value=_json({"task_id": "t-cxl", "status": "cancelled", "error": {"message": "user cancelled"}})
            )

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            with pytest.raises(RuntimeError, match="user cancelled"):
                await backend.generate(_request(tmp_path))

            assert routes.poll.call_count == 1
            assert routes.download.call_count == 0

    async def test_completed_without_video_url_or_video_id_raises(self, tmp_path: Path):
        with _agnes_api() as routes:
            routes.submit.mock(return_value=_queued("t-nourl"))
            routes.poll.mock(return_value=_json({"task_id": "t-nourl", "status": "completed"}))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            with pytest.raises(RuntimeError, match="缺少成片 URL 与 video_id"):
                await backend.generate(_request(tmp_path))

            assert routes.download.call_count == 0

    async def test_completed_with_null_remixed_from_video_id_uses_video_id_query(self, tmp_path: Path):
        """普通图生/文生视频完成态 remixed_from_video_id 恒为 null，成片地址须按 video_id
        二次查询取得。"""
        recorded: list[tuple[ProviderResponseStage, object]] = []

        async def _record(stage: ProviderResponseStage, body: object) -> None:
            recorded.append((stage, body))

        with _agnes_api(base_url=_GATEWAY_BASE_URL) as routes:
            routes.submit.mock(return_value=_queued("t-null-remix"))
            routes.poll.mock(
                return_value=_json(
                    {
                        "task_id": "t-null-remix",
                        "video_id": "vid-123",
                        "status": "completed",
                        "remixed_from_video_id": None,
                        "seconds": "8.0",
                    }
                )
            )
            routes.query.mock(return_value=_json({"video_id": "vid-123", "url": "https://cdn.agnes/queried.mp4"}))
            routes.download.mock(return_value=httpx2.Response(200, content=b"queried-bytes"))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_GATEWAY_BASE_URL)
            result = await backend.generate(_request(tmp_path, on_provider_response=_record))

            assert str(only_request(routes.query).url) == "https://apihub.agnes-ai.com/agnesapi?video_id=vid-123"

        assert result.video_uri == "https://cdn.agnes/queried.mp4"
        assert result.duration_seconds == 8
        assert result.video_path.read_bytes() == b"queried-bytes"
        assert [stage for stage, _body in recorded] == ["submit", "poll", "result"]

    async def test_completed_with_direct_url_field_skips_video_id_query(self, tmp_path: Path):
        """完成态直接带 url 字段时直接下载，不发起 video_id 二次查询。"""
        with _agnes_api() as routes:
            routes.submit.mock(return_value=_queued("t-direct"))
            routes.poll.mock(
                return_value=_json(
                    {
                        "task_id": "t-direct",
                        "video_id": "vid-should-not-be-queried",
                        "status": "completed",
                        "url": "https://cdn.agnes/direct.mp4",
                        "remixed_from_video_id": None,
                    }
                )
            )

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            result = await backend.generate(_request(tmp_path))

            assert routes.query.call_count == 0

        assert result.video_uri == "https://cdn.agnes/direct.mp4"

    async def test_completed_with_url_shaped_remixed_from_video_id_downloads_directly(self, tmp_path: Path):
        """旧网关把成片 URL 回填在 remixed_from_video_id：值是 URL 形态时仍作下载地址，
        不发起 video_id 二次查询。"""
        with _agnes_api() as routes:
            routes.submit.mock(return_value=_queued("t-legacy"))
            routes.poll.mock(
                return_value=_json(
                    {
                        "task_id": "t-legacy",
                        "video_id": "vid-should-not-be-queried",
                        "status": "completed",
                        "remixed_from_video_id": "https://cdn.agnes/legacy.mp4",
                    }
                )
            )

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            result = await backend.generate(_request(tmp_path))

            assert routes.query.call_count == 0

        assert result.video_uri == "https://cdn.agnes/legacy.mp4"

    async def test_remixed_from_video_id_non_url_value_not_used_as_download_url(self, tmp_path: Path):
        """remixed_from_video_id 是非 URL 形态的 remix 来源 ID 时不得当下载地址，转向 video_id 二次查询。"""
        with _agnes_api() as routes:
            routes.submit.mock(return_value=_queued("t-remix-id"))
            routes.poll.mock(
                return_value=_json(
                    {
                        "task_id": "t-remix-id",
                        "video_id": "vid-456",
                        "status": "completed",
                        "remixed_from_video_id": "src-video-abc",
                    }
                )
            )
            routes.query.mock(return_value=_json({"url": "https://cdn.agnes/from-query.mp4"}))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            result = await backend.generate(_request(tmp_path))

        assert result.video_uri == "https://cdn.agnes/from-query.mp4"

    async def test_metadata_url_takes_priority_over_url_shaped_remixed_from_video_id(self, tmp_path: Path):
        """顶层 remixed_from_video_id 是 URL 形态、metadata.url 也存在时，metadata.url
        才是权威成片地址，remixed_from_video_id 只是兼容兜底，不得抢先命中。"""
        with _agnes_api() as routes:
            routes.submit.mock(return_value=_queued("t-meta-priority"))
            routes.poll.mock(
                return_value=_json(
                    {
                        "task_id": "t-meta-priority",
                        "status": "completed",
                        "remixed_from_video_id": "https://cdn.agnes/legacy-compat.mp4",
                        "metadata": {"url": "https://cdn.agnes/authoritative.mp4"},
                    }
                )
            )

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            result = await backend.generate(_request(tmp_path))

            assert routes.query.call_count == 0

        assert result.video_uri == "https://cdn.agnes/authoritative.mp4"

    async def test_video_id_query_url_under_metadata_is_used(self, tmp_path: Path):
        """成片查询把下载地址放在 metadata.url：顶层无直接 URL 字段时下探 metadata 取到。"""
        with _agnes_api() as routes:
            routes.submit.mock(return_value=_queued("t-meta"))
            routes.poll.mock(
                return_value=_json(
                    {
                        "task_id": "t-meta",
                        "video_id": "vid-meta",
                        "status": "completed",
                        "remixed_from_video_id": None,
                    }
                )
            )
            routes.query.mock(
                return_value=_json(
                    {
                        "video_id": "vid-meta",
                        "status": "completed",
                        "seconds": "8.0",
                        "metadata": {"url": "https://platform-outputs.agnes-ai.com/videos/meta.mp4"},
                    }
                )
            )
            routes.download.mock(return_value=httpx2.Response(200, content=b"meta-bytes"))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            result = await backend.generate(_request(tmp_path))

        assert result.video_uri == "https://platform-outputs.agnes-ai.com/videos/meta.mp4"
        assert result.video_path.read_bytes() == b"meta-bytes"
        assert result.duration_seconds == 8

    async def test_video_id_query_without_url_raises_descriptive_error(self, tmp_path: Path):
        with _agnes_api() as routes:
            routes.submit.mock(return_value=_queued("t-bad-query"))
            routes.poll.mock(
                return_value=_json({"task_id": "t-bad-query", "video_id": "vid-789", "status": "completed"})
            )
            routes.query.mock(return_value=_json({"video_id": "vid-789", "status": "unexpected"}))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            with pytest.raises(RuntimeError, match="video_id 查询响应缺少成片 URL"):
                await backend.generate(_request(tmp_path))

            assert routes.download.call_count == 0

    async def test_polling_timeout_raises(self, tmp_path: Path):
        """终态迟迟不来时按 max_wait 抛 TimeoutError，不无限轮询下去。"""
        with _agnes_api() as routes, bounded_poll_clock():
            routes.submit.mock(return_value=_queued("t-timeout"))
            routes.poll.mock(return_value=_json({"task_id": "t-timeout", "status": "in_progress"}))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            with pytest.raises(TimeoutError, match="Agnes"):
                await backend.generate(_request(tmp_path))

            assert routes.poll.call_count > 1
            assert routes.download.call_count == 0


class TestSubmitResilience:
    async def test_submit_retries_on_503_busy(self, tmp_path: Path):
        """503 Service busy → 经 should_retry_submit 的 status_code 闸门重试。"""
        busy = httpx2.Response(503, text="Service busy")

        with _agnes_api() as routes, bounded_poll_clock():
            routes.submit.mock(side_effect=[busy, busy, _queued("t-retry")])
            routes.poll.mock(return_value=_json(_completed("t-retry")))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            result = await backend.generate(_request(tmp_path))

            assert routes.submit.call_count == 3

        assert result.task_id == "t-retry"

    async def test_submit_non_retryable_4xx_fails_fast(self, tmp_path: Path):
        with _agnes_api() as routes, bounded_poll_clock():
            routes.submit.mock(return_value=_json({"error": "bad request"}, status_code=400))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            with pytest.raises(httpx2.HTTPStatusError):
                await backend.generate(_request(tmp_path))

            assert routes.submit.call_count == 1
            assert routes.poll.call_count == 0

    async def test_submit_read_timeout_retries_three_times(self, tmp_path: Path):
        with _agnes_api() as routes, bounded_poll_clock():
            routes.submit.mock(side_effect=httpx2.ReadTimeout("read timed out"))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            with pytest.raises(httpx2.ReadTimeout):
                await backend.generate(_request(tmp_path))

            assert routes.submit.call_count == 3
            assert routes.poll.call_count == 0


class TestResume:
    async def test_download_failure_can_resume_without_resubmit(self, tmp_path: Path):
        download_ready = False

        def download_response(_request: httpx2.Request) -> httpx2.Response:
            if download_ready:
                return httpx2.Response(200, content=b"resumed")
            return httpx2.Response(503, text="cdn unavailable")

        with _agnes_api() as routes, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            routes.submit.mock(return_value=_queued("task-download"))
            routes.poll.mock(return_value=_json(_completed("task-download", "https://cdn.agnes/resumed.mp4")))
            routes.download.mock(side_effect=download_response)
            request = _request(tmp_path, task_id="worker-task", poll_timeout_seconds=1800)
            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)

            with pytest.raises(ArtifactDownloadError) as caught:
                await backend.generate(request)

            assert caught.value.code == "artifact_download_failed"
            download_ready = True
            result = await backend.resume_video(persisted[0]["job_id"], request)

            assert routes.submit.call_count == 1

        assert result.video_path.read_bytes() == b"resumed"

    async def test_resume_polls_existing_job_no_submit(self, tmp_path: Path):
        with _agnes_api() as routes:
            routes.poll.mock(return_value=_json(_completed("task-resume", "https://cdn.agnes/resumed.mp4")))
            routes.download.mock(return_value=httpx2.Response(200, content=b"resumed"))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            result = await backend.resume_video("task-resume", _request(tmp_path, output_path=tmp_path / "out.mp4"))

            assert routes.submit.call_count == 0
            assert only_request(routes.poll).url.path.endswith("/videos/task-resume")

        assert result.task_id == "task-resume"
        assert (tmp_path / "out.mp4").read_bytes() == b"resumed"

    async def test_resume_completed_with_only_video_id_queries_and_downloads(self, tmp_path: Path):
        """resume 已完成任务、完成态只带 video_id 时，与首跑共用同一套终态解析：经二次查询取回
        成片，全程不 POST 建任务（不重复计费）。
        """
        with _agnes_api(base_url=_GATEWAY_BASE_URL) as routes:
            routes.poll.mock(
                return_value=_json(
                    {
                        "task_id": "task-resume-vid",
                        "video_id": "vid-resume",
                        "status": "completed",
                        "remixed_from_video_id": None,
                        "seconds": "8.0",
                    }
                )
            )
            routes.query.mock(
                return_value=_json({"video_id": "vid-resume", "url": "https://cdn.agnes/resume-queried.mp4"})
            )
            routes.download.mock(return_value=httpx2.Response(200, content=b"resume-queried"))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_GATEWAY_BASE_URL)
            result = await backend.resume_video("task-resume-vid", _request(tmp_path, output_path=tmp_path / "out.mp4"))

            assert routes.submit.call_count == 0
            assert only_request(routes.poll).url.path.endswith("/videos/task-resume-vid")
            assert str(only_request(routes.query).url) == "https://apihub.agnes-ai.com/agnesapi?video_id=vid-resume"

        assert result.video_uri == "https://cdn.agnes/resume-queried.mp4"
        assert result.duration_seconds == 8
        assert (tmp_path / "out.mp4").read_bytes() == b"resume-queried"

    async def test_resume_404_raises_resume_expired_without_retry(self, tmp_path: Path):
        with _agnes_api() as routes:
            routes.poll.mock(return_value=_json({"error": "task not found"}, status_code=404))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            with pytest.raises(ResumeExpiredError) as ei:
                await backend.resume_video("task-404", _request(tmp_path, output_path=tmp_path / "out.mp4"))

            assert ei.value.job_id == "task-404"
            assert ei.value.provider == PROVIDER_AGNES
            assert routes.poll.call_count == 1


class TestDurationPassthrough:
    async def test_duration_beyond_frame_limit_is_submitted_unclamped(self, tmp_path: Path):
        """时长不在 backend 另做检查：超出上游帧数上限的请求按原秒数换算帧数下发，由上游判定。"""
        with _agnes_api() as routes:
            routes.submit.mock(return_value=_queued("task-30"))
            routes.poll.mock(return_value=_json(_completed("task-30", seconds="30.0")))
            routes.download.mock(return_value=httpx2.Response(200, content=b"mp4"))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            await backend.generate(_request(tmp_path, duration_seconds=30))

        assert request_json(only_request(routes.submit))["num_frames"] == 721


class TestProviderJobIdPersistence:
    async def test_persists_agnes_task_id_for_worker_request(self, tmp_path: Path):
        """worker 路径（request.task_id 非空）下，submit 返回的 Agnes task_id 作为 job_id 写回，覆盖 resume 契约。"""
        with _agnes_api() as routes, captured_provider_job_ids() as persisted:
            routes.submit.mock(return_value=_queued("agnes-task-42"))
            routes.poll.mock(return_value=_json(_completed("agnes-task-42")))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            await backend.generate(_request(tmp_path, task_id="worker-task-99"))

        assert persisted == [
            {
                "task_id": "worker-task-99",
                "job_id": "agnes-task-42",
                "provider": PROVIDER_AGNES,
                "endpoint": None,
                "base_url": None,
            }
        ]

    async def test_non_worker_request_skips_persistence(self, tmp_path: Path):
        """非 worker 路径（task_id=None）不调用持久化，避免空 task_id 写库。"""
        with _agnes_api() as routes, captured_provider_job_ids() as persisted:
            routes.submit.mock(return_value=_queued("agnes-task-1"))
            routes.poll.mock(return_value=_json(_completed("agnes-task-1")))

            backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
            await backend.generate(_request(tmp_path))

        assert persisted == []


class TestRegistration:
    def test_registered_in_video_backend_registry(self):
        from lib.backends.video_backends import create_backend, get_registered_backends

        assert {"agnes-video-2", "agnes-video-2-5"} <= set(get_registered_backends())
        backend = create_backend("agnes-video-2-5", api_key="sk-test", base_url=_BASE_URL)
        assert backend.name == PROVIDER_AGNES


class TestPollErrorRedaction:
    """轮询与成片查询的 4xx 异常消息须先剥除 URL query 中的凭证再抛。"""

    @staticmethod
    def _forbidden_with_query_secret(req: httpx2.Request) -> httpx2.Response:
        req.url = req.url.copy_merge_params({"api_key": "SECRETKEY"})
        return httpx2.Response(403, json={"message": "forbidden"})

    async def test_poll_4xx_message_drops_query_credentials(self, tmp_path: Path):
        backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
        with _agnes_api() as routes:
            routes.poll.mock(side_effect=self._forbidden_with_query_secret)
            with pytest.raises(httpx2.HTTPStatusError) as excinfo:
                await backend.resume_video("task-1", _request(tmp_path))

        assert "SECRETKEY" in str(excinfo.value.request.url)
        assert "SECRETKEY" not in str(excinfo.value)
        assert excinfo.value.response.status_code == 403

    async def test_video_query_4xx_message_drops_query_credentials(self, tmp_path: Path):
        backend = AgnesVideoBackend(api_key="k", model="agnes-video-v2.0", base_url=_BASE_URL)
        with _agnes_api() as routes:
            routes.poll.mock(return_value=_json({"task_id": "task-1", "video_id": "vid-1", "status": "completed"}))
            routes.query.mock(side_effect=self._forbidden_with_query_secret)
            with pytest.raises(httpx2.HTTPStatusError) as excinfo:
                await backend.resume_video("task-1", _request(tmp_path))

        assert "SECRETKEY" in str(excinfo.value.request.url)
        assert "SECRETKEY" not in str(excinfo.value)
        assert excinfo.value.response.status_code == 403
