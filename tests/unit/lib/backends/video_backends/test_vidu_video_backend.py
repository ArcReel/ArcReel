"""ViduVideoBackend 契约测试（capture_http() 传输层拦截，公开边界验证）。"""

from base64 import b64encode
from pathlib import Path
from typing import Any

import httpx2
import pytest

from arcreel_catalog_core import (
    BuiltinProviderListing,
    BuiltinProviderModel,
    CatalogData,
    CatalogEntry,
    endpoint_version_floor,
)
from arcreel_catalog_core.model import DurationConstraints, Meter, PriceRow, PriceTable, VideoFacts
from arcreel_market_core.video_backend_contract import (
    ReferenceAudioMode,
    VideoAudioMode,
    VideoCapabilityError,
    VideoGenerationRequest,
)
from lib.backends.backend_assembly.specs import builtin_video_capabilities_for_model
from lib.backends.builtin_endpoints import builtin_model_endpoint
from lib.backends.endpoint_prefill import request_profile_endpoint_for_name
from lib.backends.providers import PROVIDER_VIDU
from lib.backends.video_backends.vidu import DEFAULT_MODEL, VIDU_BACKENDS, ViduVideoBackend
from lib.backends.vidu_shared import safe_body_for_log
from lib.billing.catalog_pricing import price_builtin_call
from lib.billing.metering import Priced
from lib.catalog import query as catalog
from tests.catalog_support import install_catalog
from tests.factories import image_bytes
from tests.fakes import bounded_poll_clock
from tests.http_capture import capture_http, only_request, request_json

_BASE = "https://api.vidu.cn/ent/v2"
_VIDEO_URL = "https://cdn.vidu.example/out.mp4"


def _profile(model: str) -> type[ViduVideoBackend]:
    return VIDU_BACKENDS[request_profile_endpoint_for_name("vidu", model) or "vidu-video-generic"]


def _files(tmp_path: Path, suffix: str, count: int) -> list[Path]:
    paths = [tmp_path / f"f{i}{suffix}" for i in range(count)]
    for p in paths:
        p.write_bytes(image_bytes() if suffix == ".png" else b"audio")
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


class TestBackendBasics:
    def test_defaults_and_entry_narrowing(self):
        backend = _profile(DEFAULT_MODEL)(api_key="test-key")
        assert backend.name == PROVIDER_VIDU
        assert backend.model == DEFAULT_MODEL == "viduq3-turbo"
        assert backend.video_capabilities.max_reference_images == 7
        assert (
            _profile("viduq3-pro")(api_key="test-key", model="viduq3-pro").video_capabilities.max_reference_images == 7
        )

        pro_caps = builtin_video_capabilities_for_model("vidu", "viduq3-pro")
        assert (pro_caps.first_frame, pro_caps.last_frame, pro_caps.max_reference_images) == (True, True, 0)
        assert builtin_video_capabilities_for_model("vidu", "viduq3-turbo").last_frame is True

    async def test_marks_resubmit_unsafe_after_task_creation(self, video_output_path: Path):
        calls = 0

        def mark_unsafe() -> None:
            nonlocal calls
            calls += 1

        backend = _profile(DEFAULT_MODEL)(api_key="test-key")
        request = VideoGenerationRequest(
            prompt="x", output_path=video_output_path, on_provider_resubmit_unsafe=mark_unsafe
        )
        with capture_http() as router:
            router.post(f"{_BASE}/text2video").respond(json={"task_id": "job-1"})
            router.get(f"{_BASE}/tasks/job-1/creations").respond(
                json={"id": "job-1", "state": "failed", "err_code": "poll_failed"}
            )
            with pytest.raises(RuntimeError, match="Vidu 任务失败"):
                await backend.generate(request)
        assert calls == 1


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
        ep_img, body_img = await _submit_wire(
            backend,
            VideoGenerationRequest(
                prompt="x", output_path=video_output_path, start_image=start, aspect_ratio="9:16", duration_seconds=5
            ),
        )
        assert ep_img == "/img2video"
        assert body_img["images"] == ["data:image/png;base64," + b64encode(image_bytes()).decode()]
        assert "aspect_ratio" not in body_img
        assert "resolution" not in body_img

        ep_se, _ = await _submit_wire(
            backend,
            VideoGenerationRequest(prompt="x", output_path=video_output_path, start_image=start, end_image=end),
        )
        assert ep_se == "/start-end2video"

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
        assert len(body_ref["images"]) == 2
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
        _, body = await _submit_wire(
            _profile(model)(api_key="test-key", model=model),
            VideoGenerationRequest(prompt="x", output_path=video_output_path, resolution=resolution),
        )
        assert body["resolution"] == resolution
        assert (
            ViduVideoBackend.metered_usage(
                "viduq1", VideoGenerationRequest(prompt="x", output_path=video_output_path, resolution="720p")
            ).dimensions["resolution"]
            == "720p"
        )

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
        assert len(body["images"]) == 15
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


_Q3_REFERENCE_ONLY = {
    "viduq3-drama": "vidu-video-q3-drama",
    "viduq3-mix": "vidu-video-q3-mix",
    "viduq3-ad": "vidu-video-q3-ad",
}


class TestQ3ReferenceOnlyModels:
    @pytest.mark.parametrize(
        ("model", "endpoint", "audio_track", "reference_audio"),
        [
            ("viduq3-drama", "vidu-video-q3-drama", "controllable", 3),
            ("viduq3-mix", "vidu-video-q3-mix", "always_on", 0),
            ("viduq3-ad", "vidu-video-q3-ad", "always_off", 0),
        ],
    )
    def test_prefill_and_capability_declarations(
        self, model: str, endpoint: str, audio_track: str, reference_audio: int
    ):
        assert request_profile_endpoint_for_name("vidu", model) == endpoint
        caps = VIDU_BACKENDS[endpoint].video_capabilities_for_model("opaque-id")
        assert (caps.max_reference_images, caps.max_prompt_chars) == (7, 20000)
        assert caps.audio_track == audio_track
        assert caps.max_reference_audio_count == reference_audio

    async def test_drama_mix_ad_wire_bodies_and_audio_rules(self, tmp_path: Path, video_output_path: Path):
        refs = _files(tmp_path, ".png", 7)
        audio = [tmp_path / f"voice{i}.mp3" for i in range(3)]
        for i, p in enumerate(audio):
            p.write_bytes(bytes([i]))

        ep, body = await _submit_wire(
            _profile("viduq3-drama")(api_key="k", model="viduq3-drama"),
            VideoGenerationRequest(
                prompt="x",
                output_path=video_output_path,
                reference_images=refs,
                reference_audio_files=audio,
                duration_seconds=8,
                resolution="1080p",
                aspect_ratio="9:16",
                generate_audio=False,
            ),
        )
        assert ep == "/reference2video"
        assert body["audio"] is False
        assert body["sounds"] == [
            "data:video/mp3;base64,AA==",
            "data:video/mp3;base64,AQ==",
            "data:video/mp3;base64,Ag==",
        ]

        for model in ("viduq3-mix", "viduq3-ad"):
            ep_m, body_m = await _submit_wire(
                _profile(model)(api_key="k", model=model),
                VideoGenerationRequest(
                    prompt="x",
                    output_path=video_output_path,
                    reference_images=refs[:2],
                    duration_seconds=15,
                    resolution="720p",
                    aspect_ratio="4:3",
                    generate_audio=True,
                ),
            )
            assert ep_m == "/reference2video"
            assert "audio" not in body_m
            assert "sounds" not in body_m

        # Mix rejects mute; Ad accepts mute without audio field
        muted = VideoGenerationRequest(
            prompt="x",
            output_path=video_output_path,
            reference_images=refs[:1],
            aspect_ratio="16:9",
            generate_audio=False,
        )
        with capture_http() as router:
            with pytest.raises(VideoCapabilityError) as exc:
                await _profile("viduq3-mix")(api_key="k", model="viduq3-mix").generate(muted)
            assert router.calls.call_count == 0
        assert exc.value.code == "video_audio_switch_not_supported"

        _, ad_body = await _submit_wire(_profile("viduq3-ad")(api_key="k", model="viduq3-ad"), muted)
        assert "audio" not in ad_body

    @pytest.mark.parametrize(
        ("endpoint", "requested", "recorded"),
        [
            ("vidu-video-q3-drama", False, False),
            ("vidu-video-q3-drama", True, True),
            ("vidu-video-q3-mix", False, True),
            ("vidu-video-q3-mix", True, True),
            ("vidu-video-q3-ad", True, False),
        ],
    )
    def test_metered_audio_follows_endpoint_track(
        self, endpoint: str, requested: bool, recorded: bool, tmp_path: Path, video_output_path: Path
    ):
        req = VideoGenerationRequest(
            prompt="x",
            output_path=video_output_path,
            reference_images=_files(tmp_path, ".png", 1),
            generate_audio=requested,
        )
        backend = VIDU_BACKENDS[endpoint]
        assert backend.endpoint.output_audio(requested) is recorded
        assert backend.metered_usage("opaque-id", req).dimensions["audio"] is recorded

    @pytest.mark.parametrize(
        ("model", "aspect_ratio", "supported"),
        [
            ("viduq3-drama", "1:1", "16:9, 9:16, auto"),
            ("viduq3-mix", "21:9", "16:9, 1:1, 3:4, 4:3, 9:16, auto"),
            ("viduq3-ad", "21:9", "16:9, 1:1, 3:4, 4:3, 9:16, auto"),
        ],
    )
    async def test_rejects_undeclared_aspect_ratio_and_limits_before_submit(
        self, model: str, aspect_ratio: str, supported: str, tmp_path: Path, video_output_path: Path
    ):
        backend = _profile(model)(api_key="k", model=model)
        with capture_http() as router:
            with pytest.raises(VideoCapabilityError) as exc:
                await backend.generate(
                    VideoGenerationRequest(
                        prompt="x",
                        output_path=video_output_path,
                        reference_images=_files(tmp_path, ".png", 1),
                        aspect_ratio=aspect_ratio,
                    )
                )
            assert exc.value.code == "video_aspect_ratio_not_supported"
            assert exc.value.params == {"model": model, "aspect_ratio": aspect_ratio, "supported": supported}

            with pytest.raises(VideoCapabilityError) as exc8:
                await backend.generate(
                    VideoGenerationRequest(
                        prompt="x",
                        output_path=video_output_path,
                        reference_images=_files(tmp_path, ".png", 8),
                        aspect_ratio="16:9",
                    )
                )
            assert exc8.value.code == "video_reference_images_exceeded"

            with pytest.raises(VideoCapabilityError) as exc_prompt:
                await backend.generate(
                    VideoGenerationRequest(
                        prompt="字" * 20001,
                        output_path=video_output_path,
                        reference_images=_files(tmp_path, ".png", 1),
                        aspect_ratio="16:9",
                    )
                )
            assert exc_prompt.value.code == "video_prompt_too_long"
            assert router.calls.call_count == 0

    async def test_drama_sounds_limit_and_mix_ad_reject_sounds_and_q3_reference_unchanged(
        self, tmp_path: Path, video_output_path: Path
    ):
        ref = _files(tmp_path, ".png", 1)
        with capture_http() as router:
            with pytest.raises(VideoCapabilityError) as exc:
                await _profile("viduq3-drama")(api_key="k", model="viduq3-drama").generate(
                    VideoGenerationRequest(
                        prompt="x",
                        output_path=video_output_path,
                        reference_images=ref,
                        reference_audio_files=_files(tmp_path, ".mp3", 4),
                    )
                )
            assert exc.value.code == "video_reference_audio_exceeded"

            for model in ("viduq3-mix", "viduq3-ad"):
                with pytest.raises(VideoCapabilityError) as exc_audio:
                    await _profile(model)(api_key="k", model=model).generate(
                        VideoGenerationRequest(
                            prompt="x",
                            output_path=video_output_path,
                            reference_images=ref,
                            reference_audio_files=_files(tmp_path, ".mp3", 1),
                        )
                    )
                assert exc_audio.value.code == "video_reference_audio_unsupported"
            assert router.calls.call_count == 0

        assert request_profile_endpoint_for_name("vidu", "viduq3") == "vidu-video-q3-reference"
        _, body = await _submit_wire(
            _profile("viduq3")(api_key="k", model="viduq3"),
            VideoGenerationRequest(
                prompt="x",
                output_path=video_output_path,
                reference_images=ref,
                duration_seconds=16,
                aspect_ratio="21:9",
            ),
        )
        assert body["duration"] == 16
        assert body["audio"] is True
        assert body["aspect_ratio"] == "21:9"


class TestCatalogConsistencyAndVersionGating:
    def test_catalog_vidu_video_durations_within_endpoint_rules(self):
        vidu2 = catalog.get_model("vidu", "vidu2.0")
        assert vidu2 is not None
        assert vidu2.duration_resolution_constraints == {"360p": [4], "1080p": [4]}
        assert vidu2.reference_image_durations == [4]

        for name, info in catalog.list_models("vidu").items():
            if info.media_type != "video":
                continue
            durations_by_path = _profile(name).endpoint.durations
            non_ref = {d for ep, ds in durations_by_path.items() if ep != "/reference2video" for d in ds}
            ref = set(durations_by_path.get("/reference2video", ()))
            allowed = non_ref or ref
            if allowed:
                assert not (set(info.supported_durations) - allowed), f"vidu/{name} supported_durations"
            if ref:
                assert not (set(info.reference_image_durations or []) - ref), f"vidu/{name} reference_image_durations"

    @staticmethod
    def _q3_ref_catalog() -> CatalogData:
        def entry(
            name: str, durations: range, *, reference_audio: bool, price: PriceTable | None = None
        ) -> CatalogEntry:
            values = tuple(durations)
            return CatalogEntry(
                maker="shengshu",
                name=name,
                media_type="video",
                display_name=name,
                facts=VideoFacts(
                    durations=values,
                    resolutions=("720p", "1080p"),
                    duration_constraints=DurationConstraints(with_reference_images=values),
                    max_reference_images=7,
                    text_to_video=False,
                    first_frame=False,
                    last_frame=False,
                    reference_audio=reference_audio,
                    max_reference_audio_count=3 if reference_audio else None,
                ),
                price=price,
            )

        mix_price = PriceTable(
            currency="CNY",
            meters=(
                Meter(
                    meter="output_seconds",
                    dims=("resolution",),
                    rows=(
                        PriceRow(when={"resolution": "720p"}, price=0.75),
                        PriceRow(when={"resolution": "1080p"}, price=0.90625),
                    ),
                    defaults={"resolution": "720p"},
                ),
            ),
        )
        entries = (
            entry("viduq3-drama", range(2, 17), reference_audio=True),
            entry("viduq3-mix", range(3, 16), reference_audio=False, price=mix_price),
            entry("viduq3-ad", range(3, 16), reference_audio=False),
        )
        models = tuple(
            BuiltinProviderModel(
                api_model_name=e.name,
                entry=f"shengshu/{e.name}",
                endpoint=(ep := f"vidu-video-{e.name.removeprefix('vidu')}"),
                min_app_version=endpoint_version_floor("vidu", "video", ep),
            )
            for e in entries
        )
        return CatalogData(
            dataset_version="2026-01-01T00:00:00Z",
            entries=entries,
            builtin_providers={"vidu": BuiltinProviderListing(models=models)},
        )

    def test_q3_ref_catalog_gating_capabilities_and_mix_pricing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        data = self._q3_ref_catalog()
        install_catalog(monkeypatch, data, app_version="0.37.0")
        assert catalog.list_models("vidu") == {}
        assert {
            v.model_id: (v.min_app_version, v.min_app_version_satisfied) for v in catalog.version_gated_models("vidu")
        } == {
            "viduq3-drama": ("0.37.1", False),
            "viduq3-mix": ("0.37.1", False),
            "viduq3-ad": ("0.37.1", False),
        }

        install_catalog(monkeypatch, data, app_version="0.37.1")
        for model, endpoint, audio_track, ref_audio in [
            ("viduq3-drama", "vidu-video-q3-drama", "controllable", 3),
            ("viduq3-mix", "vidu-video-q3-mix", "always_on", 0),
            ("viduq3-ad", "vidu-video-q3-ad", "always_off", 0),
        ]:
            assert builtin_model_endpoint("vidu", "video", model) == endpoint
            caps = builtin_video_capabilities_for_model("vidu", model)
            assert (caps.text_to_video, caps.first_frame, caps.last_frame) == (False, False, False)
            assert (caps.max_reference_images, caps.max_prompt_chars) == (7, 20000)
            assert caps.audio_track == audio_track
            assert (caps.max_reference_audio_count or 0) == ref_audio

        ref = _files(tmp_path, ".png", 1)
        for resolution, requested, billed, expected_cny in [
            ("720p", 5, 5, 3.75),
            ("1080p", 5, 5, 4.53125),
            (None, 5, 5, 3.75),
            ("720p", 2, 3, 2.25),
            ("1080p", 16, 15, 13.59375),
        ]:
            req = VideoGenerationRequest(
                prompt="p",
                output_path=tmp_path / "out.mp4",
                duration_seconds=requested,
                resolution=resolution,
                reference_images=ref,
            )
            usage = _profile("viduq3-mix").metered_usage("viduq3-mix", req)
            assert usage.quantities["output_seconds"] == billed
            cost = price_builtin_call(
                provider="vidu", model="viduq3-mix", media_type="video", requests=(usage,), provider_multiplier=1.0
            )
            assert isinstance(cost, Priced)
            assert cost.currency == "CNY"
            assert cost.amount == pytest.approx(expected_cny)
