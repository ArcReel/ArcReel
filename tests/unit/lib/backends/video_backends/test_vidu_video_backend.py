"""ViduVideoBackend 契约测试（capture_http() 传输层拦截，公开边界验证）。"""

from base64 import b64encode
from pathlib import Path
from typing import Any

import httpx2
import pytest

from arcreel_market_core.video_backend_contract import (
    ReferenceAudioMode,
    VideoAudioMode,
    VideoCapabilityError,
    VideoGenerationRequest,
)
from lib.backends.endpoint_prefill import request_profile_endpoint_for_name
from lib.backends.video_backends.vidu import VIDU_BACKENDS, ViduVideoBackend
from lib.backends.vidu_shared import safe_body_for_log
from tests.factories import image_bytes
from tests.fakes import bounded_poll_clock
from tests.http_capture import capture_http, only_request, request_json

_BASE = "https://api.vidu.cn/ent/v2"
_VIDEO_URL = "https://cdn.vidu.example/out.mp4"


def _profile(model: str) -> type[ViduVideoBackend]:
    return VIDU_BACKENDS[request_profile_endpoint_for_name("vidu", model) or "vidu-video-generic"]


def _files(tmp_path: Path, suffix: str, count: int) -> list[Path]:
    paths = [tmp_path / f"f{i}{suffix}" for i in range(count)]
    for index, p in enumerate(paths):
        p.write_bytes(image_bytes(index) if suffix == ".png" else b"audio")
    return paths


async def _submit_wire(backend: ViduVideoBackend, request: VideoGenerationRequest) -> tuple[str, dict[str, Any]]:
    """通过公开 generate() 走完真实 HTTP 提交流程，返回 (子路径, 请求 JSON 体)。"""
    with capture_http() as router, bounded_poll_clock():
        submit = router.post(url__regex=r"^https://api\.vidu\.cn/ent/v2/[^/]+$").respond(200, json={"task_id": "job-1"})
        router.get(f"{_BASE}/tasks/job-1/creations").respond(
            200, json={"state": "success", "creations": [{"url": _VIDEO_URL}]}
        )
        router.get(_VIDEO_URL).respond(200, content=b"mp4")
        await backend.generate(request)
    req = only_request(submit)
    subpath = req.url.path.removeprefix("/ent/v2")
    return subpath, request_json(req)


@pytest.fixture
def video_output_path(tmp_path: Path) -> Path:
    return tmp_path / "out.mp4"


class TestEndpointSelectionDurationAndWireBody:
    async def test_text2video_img2video_start_end2video_and_reference2video_wire_bodies(
        self, tmp_path: Path, video_output_path: Path
    ):
        backend = _profile("viduq3-turbo")(api_key="test-key", model="viduq3-turbo")

        ep, body = await _submit_wire(
            backend,
            VideoGenerationRequest(
                prompt="hello",
                output_path=video_output_path,
                aspect_ratio="9:16",
                duration_seconds=8,
                resolution="720p",
            ),
        )
        assert ep == "/text2video"
        assert body == {
            "model": "viduq3-turbo",
            "prompt": "hello",
            "duration": 8,
            "resolution": "720p",
            "aspect_ratio": "9:16",
            "audio": True,
        }

        start, end = _files(tmp_path, ".png", 2)
        images = ["data:image/png;base64," + b64encode(path.read_bytes()).decode() for path in (start, end)]
        ep_img, body_img = await _submit_wire(
            backend,
            VideoGenerationRequest(
                prompt="x", output_path=video_output_path, start_image=start, aspect_ratio="9:16", duration_seconds=5
            ),
        )
        assert ep_img == "/img2video"
        assert body_img["images"] == images[:1]
        assert "aspect_ratio" not in body_img
        assert "resolution" not in body_img

        ep_se, body_se = await _submit_wire(
            backend,
            VideoGenerationRequest(prompt="x", output_path=video_output_path, start_image=start, end_image=end),
        )
        assert ep_se == "/start-end2video"
        assert body_se["images"] == images

        ep_ref, body_ref = await _submit_wire(
            backend,
            VideoGenerationRequest(
                prompt="x",
                output_path=video_output_path,
                reference_images=[start, end],
                aspect_ratio="9:16",
                duration_seconds=5,
            ),
        )
        assert ep_ref == "/reference2video"
        assert body_ref["images"] == images
        assert body_ref["aspect_ratio"] == "9:16"
        assert body_ref["duration"] == 5

    @pytest.mark.parametrize(
        ("model", "route_kind", "requested", "expected"),
        [
            ("viduq3-turbo", "t2v", 8, 8),
            ("viduq3-turbo", "t2v", 30, 16),
            ("vidu2.0", "i2v", 12, 8),
            ("vidu2.0", "i2v", 5, 4),
            ("vidu2.0", "r2v", 8, 4),
            ("viduq1", "t2v", 10, 5),
            ("viduq3", "r2v", 1, 3),
            ("viduq2-pro", "se", 9, 9),
            ("viduq2-turbo", "se", 10, 10),
            ("viduq2-pro-fast", "se", 10, 10),
            ("unknown-model", "i2v", 9, 9),
            ("viduq4-preview", "i2v", 1, 3),
            ("viduq4-preview", "r2v", 20, 16),
            ("viduq3-drama", "r2v", 1, 2),
            ("viduq3-drama", "r2v", 20, 16),
            ("viduq3-mix", "r2v", 2, 3),
            ("viduq3-mix", "r2v", 16, 15),
            ("viduq3-ad", "r2v", 2, 3),
            ("viduq3-ad", "r2v", 16, 15),
        ],
    )
    async def test_duration_coercion_at_http_boundary(
        self, tmp_path: Path, video_output_path: Path, model: str, route_kind: str, requested: int, expected: int
    ):
        imgs = _files(tmp_path, ".png", 2)
        extra: dict[str, Any] = {}
        if route_kind == "i2v":
            extra["start_image"] = imgs[0]
        elif route_kind == "se":
            extra["start_image"], extra["end_image"] = imgs[0], imgs[1]
        elif route_kind == "r2v":
            extra["reference_images"] = [imgs[0]]
        _, body = await _submit_wire(
            _profile(model)(api_key="test-key", model=model),
            VideoGenerationRequest(
                prompt="x", output_path=video_output_path, duration_seconds=requested, aspect_ratio="16:9", **extra
            ),
        )
        assert body["duration"] == expected

    @pytest.mark.parametrize(
        ("model", "resolution"), [("viduq1", "720p"), ("viduq3-turbo", "4K"), ("unknown-model", "9000p")]
    )
    async def test_resolution_sent_as_requested_and_metered(self, video_output_path: Path, model: str, resolution: str):
        profile = _profile(model)
        request = VideoGenerationRequest(prompt="x", output_path=video_output_path, resolution=resolution)
        _, body = await _submit_wire(profile(api_key="test-key", model=model), request)
        assert body["resolution"] == resolution
        assert profile.metered_usage(model, request).dimensions["resolution"] == resolution

    async def test_non_q3_model_omits_audio(self, video_output_path: Path):
        ep, body = await _submit_wire(
            _profile("vidu2.0")(api_key="test-key", model="vidu2.0"),
            VideoGenerationRequest(prompt="x", output_path=video_output_path, duration_seconds=4),
        )
        assert ep == "/text2video"
        assert "audio" not in body


class TestValidationAndPromptLimits:
    @pytest.mark.parametrize("frame", ["start_image", "end_image"])
    async def test_reference_images_with_frame_rejected_before_submit(
        self, tmp_path: Path, video_output_path: Path, frame: str
    ):
        imgs = _files(tmp_path, ".png", 2)
        with capture_http() as router:
            with pytest.raises(VideoCapabilityError) as exc:
                await _profile("viduq3-turbo")(api_key="k", model="viduq3-turbo").generate(
                    VideoGenerationRequest(
                        prompt="x", output_path=video_output_path, reference_images=[imgs[0]], **{frame: imgs[1]}
                    )
                )
            assert router.calls.call_count == 0
        assert exc.value.code == "video_reference_images_with_frames_unsupported"

    @pytest.mark.parametrize(
        ("extra_kind", "expected_code"),
        [
            ("refs_8", "video_reference_images_exceeded"),
            ("end_only", "video_end_image_requires_start_image"),
            ("audio", "video_reference_audio_unsupported"),
            ("missing_start", "video_start_image_unreadable"),
            ("prompt_5001", "video_prompt_too_long"),
        ],
    )
    async def test_unsendable_inputs_rejected_before_submit(
        self, tmp_path: Path, video_output_path: Path, extra_kind: str, expected_code: str
    ):
        kwargs: dict[str, Any] = {"prompt": "x", "output_path": video_output_path, "duration_seconds": 8}
        if extra_kind == "refs_8":
            kwargs["reference_images"] = _files(tmp_path, ".png", 8)
        elif extra_kind == "end_only":
            kwargs["end_image"] = _files(tmp_path, ".png", 1)[0]
        elif extra_kind == "audio":
            kwargs["reference_audio_files"] = _files(tmp_path, ".mp3", 1)
        elif extra_kind == "missing_start":
            kwargs["start_image"] = tmp_path / "missing.png"
        elif extra_kind == "prompt_5001":
            kwargs["prompt"] = "字" * 5001
            kwargs["reference_images"] = _files(tmp_path, ".png", 1)

        with capture_http() as router:
            with pytest.raises(VideoCapabilityError) as exc:
                await _profile("viduq3-turbo")(api_key="k", model="viduq3-turbo").generate(
                    VideoGenerationRequest(**kwargs)
                )
            assert router.calls.call_count == 0
        assert exc.value.code == expected_code

    async def test_prompt_at_endpoint_limit_passes_untruncated(self, tmp_path: Path, video_output_path: Path):
        assert VIDU_BACKENDS["vidu-video-q3-reference"].video_capabilities_for_model("proxy-x").max_prompt_chars == 2000
        assert VIDU_BACKENDS["vidu-video-q3-turbo"].video_capabilities_for_model("proxy-x").max_prompt_chars == 5000
        assert VIDU_BACKENDS["vidu-video-generic"].video_capabilities_for_model("proxy-x").max_prompt_chars == 5000

        ref = _files(tmp_path, ".png", 1)[0]
        ep, body = await _submit_wire(
            _profile("viduq3-turbo")(api_key="k", model="viduq3-turbo"),
            VideoGenerationRequest(
                prompt="字" * 5000, output_path=video_output_path, duration_seconds=8, reference_images=[ref]
            ),
        )
        assert ep == "/reference2video"
        assert len(body["prompt"]) == 5000

        ep_t2v, body_t2v = await _submit_wire(
            _profile("viduq2")(api_key="k", model="viduq2"),
            VideoGenerationRequest(prompt="字" * 3000, output_path=video_output_path, duration_seconds=8),
        )
        assert ep_t2v == "/text2video"
        assert len(body_t2v["prompt"]) == 3000


class TestSubmitRetriesAnd413:
    async def test_413_surfaces_httpstatuserror_without_retry(self, video_output_path: Path):
        with capture_http() as router, bounded_poll_clock():
            submit = router.post(f"{_BASE}/text2video").respond(413, text="Request Entity Too Large")
            with pytest.raises(httpx2.HTTPStatusError) as ei:
                await _profile("viduq3-turbo")(api_key="k", model="viduq3-turbo").generate(
                    VideoGenerationRequest(prompt="x", output_path=video_output_path, duration_seconds=8)
                )
        assert ei.value.response.status_code == 413
        assert submit.call_count == 1

    async def test_read_timeout_retries_three_times_and_connect_error_recovers(self, video_output_path: Path):
        with capture_http() as router, bounded_poll_clock():
            submit = router.post(f"{_BASE}/text2video").mock(side_effect=httpx2.ReadTimeout("read timed out"))
            with pytest.raises(httpx2.ReadTimeout):
                await _profile("viduq3-turbo")(api_key="k", model="viduq3-turbo").generate(
                    VideoGenerationRequest(prompt="x", output_path=video_output_path, duration_seconds=8)
                )
        assert submit.call_count == 3

        with capture_http() as router, bounded_poll_clock():
            submit2 = router.post(f"{_BASE}/text2video").mock(
                side_effect=[
                    httpx2.ConnectError("refused"),
                    httpx2.ConnectError("refused"),
                    httpx2.Response(200, json={"task_id": "vidu-conn"}),
                ]
            )
            router.get(f"{_BASE}/tasks/vidu-conn/creations").respond(
                200, json={"state": "success", "creations": [{"url": _VIDEO_URL}]}
            )
            router.get(_VIDEO_URL).respond(200, content=b"mp4")
            result = await _profile("viduq3-turbo")(api_key="k", model="viduq3-turbo").generate(
                VideoGenerationRequest(prompt="x", output_path=video_output_path, duration_seconds=8)
            )
        assert submit2.call_count == 3
        assert result.task_id == "vidu-conn"


class TestQ4Endpoint:
    @staticmethod
    def _backend() -> ViduVideoBackend:
        return VIDU_BACKENDS["vidu-video-q4"](api_key="k", model="viduq4-preview")

    def test_prefill_capabilities_and_log_redaction(self):
        assert request_profile_endpoint_for_name("vidu", "viduq4-preview") == "vidu-video-q4"
        caps = VIDU_BACKENDS["vidu-video-q4"].video_capabilities_for_model("viduq4-preview")
        assert (caps.max_reference_images, caps.max_prompt_chars) == (15, 20000)
        assert caps.reference_audio_mode is ReferenceAudioMode.DIRECT
        assert caps.max_reference_audio_count == 3
        assert caps.audio_track is VideoAudioMode.CONTROLLABLE

        for ep in sorted(set(VIDU_BACKENDS) - {"vidu-video-q4"}):
            assert VIDU_BACKENDS[ep].video_capabilities_for_model("opaque-id").max_reference_images == 7
        for ep in sorted(set(VIDU_BACKENDS) - {"vidu-video-q4", "vidu-video-q3-drama"}):
            assert (
                VIDU_BACKENDS[ep].video_capabilities_for_model("opaque-id").reference_audio_mode
                is ReferenceAudioMode.NONE
            )

        view = safe_body_for_log({"model": "viduq4-preview", "sounds": ["data:video/mp3;base64,SECRET"]})
        assert view["sounds"] == "<1 data uri>"

    async def test_q4_accepts_15_images_20k_prompt_and_3_mp3_sounds(self, tmp_path: Path, video_output_path: Path):
        audio = [tmp_path / f"voice{i}.mp3" for i in range(3)]
        for i, p in enumerate(audio):
            p.write_bytes(bytes([i]))
        ep, body = await _submit_wire(
            self._backend(),
            VideoGenerationRequest(
                prompt="字" * 20000,
                output_path=video_output_path,
                reference_images=_files(tmp_path, ".png", 15),
                reference_audio_files=audio,
                duration_seconds=8,
            ),
        )
        assert ep == "/reference2video"
        assert body["images"] == ["data:image/png;base64," + b64encode(image_bytes(i)).decode() for i in range(15)]
        assert len(body["prompt"]) == 20000
        assert body["audio"] is True
        assert body["sounds"] == [
            "data:video/mp3;base64,AA==",
            "data:video/mp3;base64,AQ==",
            "data:video/mp3;base64,Ag==",
        ]

    @pytest.mark.parametrize(
        ("case", "expected_code"),
        [
            ("refs_16", "video_reference_images_exceeded"),
            ("prompt_20001", "video_prompt_too_long"),
            ("sounds_4", "video_reference_audio_exceeded"),
            ("wav_sound", "video_reference_audio_format_unsupported"),
            ("i2v_sound", "video_reference_audio_unsupported"),
        ],
    )
    async def test_q4_validation_errors(self, tmp_path: Path, video_output_path: Path, case: str, expected_code: str):
        kwargs: dict[str, Any] = {"prompt": "x", "output_path": video_output_path}
        if case == "refs_16":
            kwargs["reference_images"] = _files(tmp_path, ".png", 16)
        elif case == "prompt_20001":
            kwargs["prompt"] = "字" * 20001
            kwargs["start_image"] = _files(tmp_path, ".png", 1)[0]
        elif case == "sounds_4":
            kwargs["reference_images"] = _files(tmp_path, ".png", 1)
            kwargs["reference_audio_files"] = _files(tmp_path, ".mp3", 4)
        elif case == "wav_sound":
            kwargs["reference_images"] = _files(tmp_path, ".png", 1)
            kwargs["reference_audio_files"] = _files(tmp_path, ".wav", 1)
        elif case == "i2v_sound":
            kwargs["start_image"] = _files(tmp_path, ".png", 1)[0]
            kwargs["reference_audio_files"] = _files(tmp_path, ".mp3", 1)

        with capture_http() as router:
            with pytest.raises(VideoCapabilityError) as exc:
                await self._backend().generate(VideoGenerationRequest(**kwargs))
            assert router.calls.call_count == 0
        assert exc.value.code == expected_code
