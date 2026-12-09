"""DashScopeVideoBackend 契约测试（capture_http() 传输层拦截，公开边界验证）。"""

from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx2
import pytest

from arcreel_market_core.video_backend_contract import (
    ReferenceAudioMode,
    ResumeExpiredError,
    VideoAudioMode,
    VideoCapabilities,
    VideoCapabilityError,
    VideoGenerationRequest,
)
from lib.backends.backend_assembly.specs import (
    builtin_video_capabilities_for_model,
    declared_builtin_video_capabilities,
)
from lib.backends.endpoint_prefill import dashscope_video_endpoint_for_name
from lib.backends.http_status_errors import ArtifactDownloadError
from lib.backends.providers import PROVIDER_DASHSCOPE
from lib.backends.video_backends.dashscope import (
    DASHSCOPE_VIDEO_BACKENDS,
    DashScopeAlwaysOnVideoBackend,
    DashScopeReferenceVideoBackend,
    DashScopeReferenceVoiceVideoBackend,
    DashScopeVideoBackend,
    DashScopeWan3VideoBackend,
)
from lib.backends.video_frame_slots import gate_video_request
from lib.catalog import query as catalog
from lib.custom_provider.backends import CustomVideoBackend
from lib.custom_provider.endpoints import infer_endpoint
from lib.db.models.custom_provider import CustomProvider
from tests.custom_backend_support import create_custom_backend
from tests.factories import image_bytes
from tests.fakes import bounded_poll_clock, captured_provider_job_ids
from tests.http_capture import HttpMockRouter, capture_http, only_request, request_json

_DEFAULT_BASE = "https://dashscope.aliyuncs.com/api/v1"
_SUBMIT_PATH = "/services/aigc/video-generation/video-synthesis"
_VIDEO_URL = "https://cdn.dashscope.example/o.mp4"


def _submit(task_id: str = "t-1") -> dict[str, Any]:
    return {"output": {"task_id": task_id, "task_status": "PENDING"}}


def _succeeded(url: str = _VIDEO_URL, duration: int = 5) -> dict[str, Any]:
    return {
        "output": {"task_status": "SUCCEEDED", "video_url": url},
        "usage": {"duration": duration, "input_video_duration": 0, "output_video_duration": duration},
    }


def _wire_success(
    router: HttpMockRouter,
    *,
    base_url: str = _DEFAULT_BASE,
    task_id: str = "t-1",
    duration: int = 5,
    video_url: str = _VIDEO_URL,
    data: bytes = b"mp4-bytes",
):
    submit = router.post(f"{base_url}{_SUBMIT_PATH}").respond(200, json=_submit(task_id))
    poll = router.get(f"{base_url}/tasks/{task_id}").respond(200, json=_succeeded(url=video_url, duration=duration))
    download = router.get(video_url).respond(200, content=data)
    return submit, poll, download


async def _submit_payload(
    backend: DashScopeVideoBackend,
    request: VideoGenerationRequest,
    *,
    base_url: str = _DEFAULT_BASE,
) -> tuple[httpx2.Request, dict[str, Any]]:
    with capture_http() as router, bounded_poll_clock():
        submit, _, _ = _wire_success(router, base_url=base_url)
        await backend.generate(request)
    req = only_request(submit)
    return req, request_json(req)


def _ref(tmp_path: Path, name: str) -> Path:
    p = tmp_path / name
    p.write_bytes(image_bytes())
    return p


def _audio(tmp_path: Path, name: str) -> Path:
    p = tmp_path / name
    p.write_bytes(b"riff-audio")
    return p


def _effective(model: str) -> VideoCapabilities:
    return builtin_video_capabilities_for_model("dashscope", model)


class TestCapabilities:
    def test_channel_declares_every_input_path_without_a_reference_cap(self):
        for model in ("happyhorse-1.0-r2v", "wan2.7-i2v", "proxy-custom-video"):
            caps = DashScopeReferenceVoiceVideoBackend.video_capabilities_for_model(model)
            assert caps.text_to_video is True
            assert caps.first_frame is True
            assert caps.last_frame is True
            assert caps.max_reference_images is None
            assert caps.reference_audio_mode is ReferenceAudioMode.DIRECT
            assert caps.max_reference_audio_count is None

    @pytest.mark.parametrize(
        "model",
        ["proxy/happyhorse-1.0-r2v", "provider:wan2.7-r2v", "wan2.7-r2v-0715", "Pro/HappyHorse-1.0-R2V"],
    )
    def test_decorated_model_name_resolves_r2v_endpoint(self, model: str):
        assert dashscope_video_endpoint_for_name(model) in {
            "dashscope-reference-video",
            "dashscope-reference-voice-video",
        }

    def test_unknown_bare_series_falls_back_to_default(self):
        caps = DashScopeVideoBackend(api_key="sk", model="happyhorse").video_capabilities
        assert caps.max_prompt_chars is None
        assert caps.audio_track == "always_on"

    @pytest.mark.parametrize("model", ["wan2.7-t2v", "wan2.7-i2v", "wan2.7-r2v"])
    def test_wan27_declares_prompt_char_limit(self, model: str):
        assert DashScopeVideoBackend.video_capabilities_for_model(model).max_prompt_chars == 5000

    @pytest.mark.parametrize("model", ["happyhorse-1.0-t2v", "happyhorse-1.0-i2v", "happyhorse-1.0-r2v", "happyhorse"])
    def test_models_without_verified_limit_declare_none(self, model: str):
        assert DashScopeVideoBackend.video_capabilities_for_model(model).max_prompt_chars is None


class TestReferenceToVideo:
    async def test_r2v_happy_path(self, tmp_path: Path):
        ref1, ref2 = _ref(tmp_path, "a.png"), _ref(tmp_path, "b.png")
        with capture_http() as router, bounded_poll_clock():
            submit, _, download = _wire_success(router, task_id="t-r2v", duration=8, data=b"r2v-mp4")
            b = DashScopeReferenceVideoBackend(api_key="sk", model="happyhorse-1.0-r2v")
            result = await b.generate(
                VideoGenerationRequest(
                    prompt="[Image 1] dances",
                    output_path=tmp_path / "o.mp4",
                    reference_images=[ref1, ref2],
                    resolution="720p",
                    aspect_ratio="16:9",
                    duration_seconds=5,
                )
            )

        req = only_request(submit)
        body = request_json(req)
        assert req.url.path == "/api/v1/services/aigc/video-generation/video-synthesis"
        assert req.headers["X-DashScope-Async"] == "enable"
        assert req.headers["Authorization"] == "Bearer sk"
        assert body["model"] == "happyhorse-1.0-r2v"
        media = body["input"]["media"]
        assert len(media) == 2
        assert all(m["type"] == "reference_image" for m in media)
        assert media[0]["url"].startswith("data:image/png;base64,")
        assert body["parameters"]["resolution"] == "720P"
        assert body["parameters"]["watermark"] is False
        assert body["parameters"]["ratio"] == "16:9"
        assert result.duration_seconds == 8
        assert result.provider == PROVIDER_DASHSCOPE
        assert result.task_id == "t-r2v"
        assert result.video_path.read_bytes() == b"r2v-mp4"
        assert "Authorization" not in only_request(download).headers

    async def test_r2v_ref_limit_happyhorse_9(self, tmp_path: Path):
        refs = [_ref(tmp_path, f"r{i}.png") for i in range(9)]
        b = DashScopeReferenceVideoBackend(api_key="sk", model="happyhorse-1.0-r2v")
        _, body = await _submit_payload(
            b,
            VideoGenerationRequest(
                prompt="p", output_path=tmp_path / "o.mp4", reference_images=refs, resolution="720p"
            ),
        )
        assert len(body["input"]["media"]) == 9

    async def test_r2v_refs_over_limit_rejected_before_submit(self, tmp_path: Path):
        refs = [_ref(tmp_path, f"r{i}.png") for i in range(6)]
        with capture_http() as router:
            b = DashScopeReferenceVoiceVideoBackend(api_key="sk", model="wan2.7-r2v")
            with pytest.raises(VideoCapabilityError) as ei:
                await b.generate(
                    VideoGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "o.mp4",
                        reference_images=refs,
                        resolution="1080p",
                        video_capabilities=_effective("wan2.7-r2v"),
                    )
                )
            assert router.calls.call_count == 0
        assert ei.value.code == "video_reference_images_exceeded"
        assert ei.value.params == {"names": "r5.png", "model": "wan2.7-r2v", "limit": 5, "count": 6}

    @pytest.mark.parametrize(
        ("backend_cls", "model", "fields", "expected_code"),
        [
            (
                DashScopeAlwaysOnVideoBackend,
                "wan2.7-i2v",
                {"reference_images": ["r.png"]},
                "video_reference_images_unsupported",
            ),
            (
                DashScopeAlwaysOnVideoBackend,
                "wan2.7-t2v",
                {"start_image": "start.png"},
                "video_first_frame_unsupported",
            ),
            (
                DashScopeReferenceVideoBackend,
                "happyhorse-1.0-r2v",
                {},
                "video_reference_images_required",
            ),
        ],
    )
    async def test_modality_mismatch_rejected_before_submit(
        self, tmp_path: Path, backend_cls: type[DashScopeVideoBackend], model: str, fields: dict, expected_code: str
    ):
        req_fields: dict[str, Any] = {}
        if "start_image" in fields:
            req_fields["start_image"] = _ref(tmp_path, fields["start_image"])
        if "reference_images" in fields:
            req_fields["reference_images"] = [_ref(tmp_path, name) for name in fields["reference_images"]]

        with capture_http() as router:
            b = backend_cls(api_key="sk", model=model)
            with pytest.raises(VideoCapabilityError) as ei:
                await b.generate(
                    VideoGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "o.mp4",
                        resolution="720p",
                        video_capabilities=_effective(model),
                        **req_fields,
                    )
                )
            assert router.calls.call_count == 0
        assert ei.value.code == expected_code

    async def test_r2v_unreadable_or_missing_refs_fail_loud_before_submit(self, tmp_path: Path):
        b = DashScopeReferenceVoiceVideoBackend(api_key="sk", model="wan2.7-r2v")
        with capture_http() as router:
            with pytest.raises(VideoCapabilityError) as ei:
                await b.generate(
                    VideoGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "o.mp4",
                        reference_images=[str(tmp_path / "nope.png"), ""],
                        resolution="720p",
                    )
                )
            assert ei.value.code == "video_reference_images_unreadable"
            assert "nope.png" in ei.value.params["names"]

            ra, rb = _ref(tmp_path, "a.png"), _ref(tmp_path, "b.png")

            def fail_first(p: Path) -> bytes:
                if p.name == "a.png":
                    raise OSError("io error")
                return image_bytes()

            with pytest.MonkeyPatch.context() as mp:
                mp.setattr(Path, "read_bytes", fail_first)
                with pytest.raises(VideoCapabilityError) as ei2:
                    await b.generate(
                        VideoGenerationRequest(
                            prompt="p",
                            output_path=tmp_path / "o.mp4",
                            reference_images=[str(ra), str(rb)],
                            resolution="720p",
                        )
                    )
            assert ei2.value.code == "video_reference_images_unreadable"
            assert "a.png" in ei2.value.params["names"]
            assert router.calls.call_count == 0


class TestFirstFrameAndTextOnly:
    async def test_i2v_start_image_oserror_fail_loud(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        start = _ref(tmp_path, "start.png")

        def fail_read(_self: Path) -> bytes:
            raise OSError("io")

        monkeypatch.setattr(Path, "read_bytes", fail_read)
        with capture_http() as router:
            b = DashScopeAlwaysOnVideoBackend(api_key="sk", model="wan2.7-i2v")
            with pytest.raises(VideoCapabilityError) as ei:
                await b.generate(
                    VideoGenerationRequest(
                        prompt="p", output_path=tmp_path / "o.mp4", start_image=start, resolution="720p"
                    )
                )
            assert router.calls.call_count == 0
        assert ei.value.code == "video_start_image_unreadable"
        assert "start.png" in ei.value.params["name"]

    async def test_i2v_first_frame(self, tmp_path: Path):
        start = _ref(tmp_path, "start.png")
        b = DashScopeAlwaysOnVideoBackend(api_key="sk", model="wan2.7-i2v")
        _, body = await _submit_payload(
            b,
            VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", start_image=start, resolution="720p"),
        )
        media = body["input"]["media"]
        assert len(media) == 1
        assert media[0]["type"] == "first_frame"
        assert media[0]["url"].startswith("data:image/png;base64,")
        assert "ratio" not in body["parameters"]

    async def test_t2v_no_media(self, tmp_path: Path):
        b = DashScopeAlwaysOnVideoBackend(api_key="sk", model="happyhorse-1.0-t2v")
        _, body = await _submit_payload(
            b, VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", resolution="1080p")
        )
        assert "media" not in body["input"]
        assert body["parameters"]["resolution"] == "1080P"

    async def test_happyhorse_11_i2v_payload(self, tmp_path: Path):
        start = _ref(tmp_path, "start.png")
        b = DashScopeAlwaysOnVideoBackend(api_key="sk", model="happyhorse-1.1-i2v")
        _, body = await _submit_payload(
            b,
            VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", start_image=start, resolution="480p"),
        )
        params = body["parameters"]
        assert body["model"] == "happyhorse-1.1-i2v"
        assert params["watermark"] is False
        assert params["resolution"] == "480P"
        assert body["input"]["media"][0]["type"] == "first_frame"


class TestUserRelaxedCapabilities:
    @staticmethod
    def _caps(model: str, **changes: Any) -> VideoCapabilities:
        return replace(DashScopeVideoBackend.video_capabilities_for_model(model), **changes)

    @staticmethod
    async def _send(tmp_path: Path, model: str, **request_fields: Any) -> dict[str, Any]:
        backend = DASHSCOPE_VIDEO_BACKENDS[infer_endpoint(model, "openai")](api_key="sk", model=model)
        _, body = await _submit_payload(
            backend, VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", **request_fields)
        )
        return body

    async def test_relaxed_last_frame_sent(self, tmp_path: Path):
        payload = await self._send(
            tmp_path,
            "wan2.7-i2v",
            start_image=_ref(tmp_path, "s.png"),
            end_image=_ref(tmp_path, "e.png"),
            video_capabilities=self._caps("wan2.7-i2v", last_frame=True),
        )
        assert [m["type"] for m in payload["input"]["media"]] == ["first_frame", "last_frame"]

    async def test_relaxed_first_frame_sent(self, tmp_path: Path):
        payload = await self._send(
            tmp_path,
            "wan2.7-t2v",
            start_image=_ref(tmp_path, "s.png"),
            video_capabilities=self._caps("wan2.7-t2v", first_frame=True),
        )
        assert [m["type"] for m in payload["input"]["media"]] == ["first_frame"]

    async def test_relaxed_reference_limit_sends_all_references(self, tmp_path: Path):
        refs = [_ref(tmp_path, f"r{i}.png") for i in range(6)]
        payload = await self._send(
            tmp_path,
            "wan2.7-r2v",
            reference_images=refs,
            video_capabilities=self._caps("wan2.7-r2v", max_reference_images=6),
        )
        assert [m["type"] for m in payload["input"]["media"]] == ["reference_image"] * 6

    async def test_relaxed_references_on_i2v_model_sent_and_not_required(self, tmp_path: Path):
        caps = self._caps("wan2.7-i2v", max_reference_images=2)
        with_refs = await self._send(
            tmp_path, "wan2.7-i2v", reference_images=[_ref(tmp_path, "r.png")], video_capabilities=caps
        )
        assert [m["type"] for m in with_refs["input"]["media"]] == ["reference_image"]
        frame_only = await self._send(
            tmp_path, "wan2.7-i2v", start_image=_ref(tmp_path, "s.png"), video_capabilities=caps
        )
        assert [m["type"] for m in frame_only["input"]["media"]] == ["first_frame"]

    async def test_narrowed_reference_limit_still_requires_reference_on_r2v_model(self, tmp_path: Path):
        backend = DashScopeReferenceVideoBackend(api_key="sk", model="happyhorse-1.0-r2v")
        with capture_http() as router:
            with pytest.raises(VideoCapabilityError) as ei:
                await backend.generate(
                    VideoGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "o.mp4",
                        video_capabilities=self._caps("happyhorse-1.0-r2v", max_reference_images=0),
                    )
                )
            assert router.calls.call_count == 0
        assert ei.value.code == "video_reference_images_required"

    def test_metered_reference_count_follows_relaxed_limit(self, tmp_path: Path):
        refs = [_ref(tmp_path, f"r{i}.png") for i in range(6)]
        request = VideoGenerationRequest(
            prompt="p",
            output_path=tmp_path / "o.mp4",
            reference_images=refs,
            video_capabilities=self._caps("wan2.7-r2v", max_reference_images=6),
        )
        assert DashScopeVideoBackend.metered_usage("wan2.7-r2v", request).quantities["input_images"] == 6


class TestPollingFailuresAndResume:
    async def test_polls_through_running_and_persists_job_id(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            router.post(f"{_DEFAULT_BASE}{_SUBMIT_PATH}").respond(200, json=_submit("t3"))
            poll = router.get(f"{_DEFAULT_BASE}/tasks/t3").mock(
                side_effect=[
                    httpx2.Response(200, json={"output": {"task_status": "RUNNING"}}),
                    httpx2.Response(200, json={"output": {"task_status": "RUNNING"}}),
                    httpx2.Response(200, json=_succeeded()),
                ]
            )
            router.get(_VIDEO_URL).respond(200, content=b"mp4")

            b = DashScopeAlwaysOnVideoBackend(api_key="sk", model="happyhorse-1.0-i2v")
            result = await b.generate(
                VideoGenerationRequest(
                    prompt="p", output_path=tmp_path / "o.mp4", resolution="720p", task_id="db-task-1"
                )
            )

        assert poll.call_count == 3
        assert result.task_id == "t3"
        assert [(r["task_id"], r["job_id"], r["provider"]) for r in persisted] == [
            ("db-task-1", "t3", PROVIDER_DASHSCOPE)
        ]

    async def test_failed_status_raises_without_download(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            router.post(f"{_DEFAULT_BASE}{_SUBMIT_PATH}").respond(200, json=_submit())
            router.get(f"{_DEFAULT_BASE}/tasks/t-1").respond(
                200, json={"output": {"task_status": "FAILED", "code": "X", "message": "boom"}}
            )
            download = router.get(_VIDEO_URL)

            b = DashScopeAlwaysOnVideoBackend(api_key="sk", model="wan2.7-t2v")
            with pytest.raises(RuntimeError, match="boom"):
                await b.generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", resolution="720p"))
            assert download.call_count == 0

    async def test_unknown_status_splits_generate_and_resume(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            router.post(f"{_DEFAULT_BASE}{_SUBMIT_PATH}").respond(200, json=_submit("t-new"))
            router.get(f"{_DEFAULT_BASE}/tasks/t-new").respond(200, json={"output": {"task_status": "UNKNOWN"}})
            router.get(f"{_DEFAULT_BASE}/tasks/t-exp").respond(200, json={"output": {"task_status": "UNKNOWN"}})

            b = DashScopeAlwaysOnVideoBackend(api_key="sk", model="wan2.7-t2v")
            with pytest.raises(RuntimeError) as ei:
                await b.generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", resolution="720p"))
            assert "expired" in str(ei.value).lower()
            assert not isinstance(ei.value, ResumeExpiredError)

            b_r2v = DashScopeReferenceVoiceVideoBackend(api_key="sk", model="wan2.7-r2v")
            with pytest.raises(ResumeExpiredError) as res_ei:
                await b_r2v.resume_video(
                    "t-exp", VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", resolution="720p")
                )
            assert res_ei.value.job_id == "t-exp"
            assert res_ei.value.provider == PROVIDER_DASHSCOPE

    async def test_download_failure_can_resume_without_resubmit(self, tmp_path: Path):
        download_ready = False

        def download_response(_request: httpx2.Request) -> httpx2.Response:
            if download_ready:
                return httpx2.Response(200, content=b"resumed")
            return httpx2.Response(503, text="cdn unavailable")

        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            submit = router.post(f"{_DEFAULT_BASE}{_SUBMIT_PATH}").respond(200, json=_submit("task-download"))
            router.get(f"{_DEFAULT_BASE}/tasks/task-download").respond(200, json=_succeeded(url="https://x/r.mp4"))
            router.get("https://x/r.mp4").mock(side_effect=download_response)
            request = VideoGenerationRequest(
                prompt="p",
                output_path=tmp_path / "o.mp4",
                resolution="720p",
                task_id="worker-task",
                poll_timeout_seconds=1800,
            )

            backend = DashScopeAlwaysOnVideoBackend(api_key="sk", model="happyhorse-1.0-t2v")
            with pytest.raises(ArtifactDownloadError) as caught:
                await backend.generate(request)

            assert caught.value.code == "artifact_download_failed"
            download_ready = True
            result = await backend.resume_video(persisted[0]["job_id"], request)
            assert submit.call_count == 1

        assert result.video_path.read_bytes() == b"resumed"

    async def test_resume_404_raises_without_retry(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            poll = router.get(f"{_DEFAULT_BASE}/tasks/t-404").respond(404, json={"error": "nope"})
            b = DashScopeReferenceVoiceVideoBackend(api_key="sk", model="wan2.7-r2v")
            with pytest.raises(ResumeExpiredError):
                await b.resume_video(
                    "t-404", VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", resolution="720p")
                )
            assert poll.call_count == 1


class TestWan27ReferenceVoice:
    @staticmethod
    def _backend() -> DashScopeReferenceVoiceVideoBackend:
        return DashScopeReferenceVoiceVideoBackend(api_key="sk", model="wan2.7-r2v")

    @staticmethod
    def _refs(tmp_path: Path, count: int) -> list[Path]:
        return [_ref(tmp_path, f"r{i}.png") for i in range(count)]

    def test_r2v_and_i2v_audio_capabilities(self):
        caps = _effective("wan2.7-r2v")
        assert caps.reference_audio_mode is ReferenceAudioMode.DIRECT
        assert caps.max_reference_audio_count == 5
        assert caps.reference_audio_per_image is True
        assert _effective("wan2.7-i2v").reference_audio_mode is ReferenceAudioMode.NONE

    async def test_audio_attached_to_reference_items_in_order(self, tmp_path: Path):
        _, payload = await _submit_payload(
            self._backend(),
            VideoGenerationRequest(
                prompt="两人对话",
                output_path=tmp_path / "o.mp4",
                reference_images=self._refs(tmp_path, 2),
                reference_audio_files=[_audio(tmp_path, "a.mp3"), _audio(tmp_path, "b.wav")],
            ),
        )
        refs = [m for m in payload["input"]["media"] if m["type"] == "reference_image"]
        assert len(refs) == 2
        assert refs[0]["reference_voice"].startswith("data:audio/mpeg;base64,")
        assert refs[1]["reference_voice"].startswith("data:audio/wav;base64,")

    async def test_reference_audio_targets_align_by_explicit_index(self, tmp_path: Path):
        _, payload = await _submit_payload(
            self._backend(),
            VideoGenerationRequest(
                prompt="场景先出现，张三说话",
                output_path=tmp_path / "o.mp4",
                reference_images=self._refs(tmp_path, 2),
                reference_audio_files=[_audio(tmp_path, "zhangsan.mp3")],
                reference_audio_targets=[1],
            ),
        )
        refs = [m for m in payload["input"]["media"] if m["type"] == "reference_image"]
        assert "reference_voice" not in refs[0]
        assert refs[1]["reference_voice"].startswith("data:audio/mpeg;base64,")

    async def test_fewer_or_no_audios_leaves_unvoiced_refs_untouched(self, tmp_path: Path):
        _, one_voice = await _submit_payload(
            self._backend(),
            VideoGenerationRequest(
                prompt="一人说话",
                output_path=tmp_path / "o.mp4",
                reference_images=self._refs(tmp_path, 3),
                reference_audio_files=[_audio(tmp_path, "a.mp3")],
            ),
        )
        refs = [m for m in one_voice["input"]["media"] if m["type"] == "reference_image"]
        assert "reference_voice" in refs[0]
        assert all("reference_voice" not in r for r in refs[1:])

        _, no_voice = await _submit_payload(
            self._backend(),
            VideoGenerationRequest(
                prompt="无对白",
                output_path=tmp_path / "o.mp4",
                reference_images=self._refs(tmp_path, 2),
            ),
        )
        assert all("reference_voice" not in r for r in no_voice["input"]["media"])

    @pytest.mark.parametrize(
        ("ref_count", "audio_names", "targets", "expected_code"),
        [
            (1, ["a.mp3"], [5], "video_reference_audio_slots_insufficient"),
            (2, ["a.mp3", "b.wav"], [0, 0], "video_reference_audio_slots_insufficient"),
            (1, ["a.mp3", "b.mp3"], None, "video_reference_audio_slots_insufficient"),
            (1, ["missing.mp3"], None, "video_reference_audio_unreadable"),
            (1, ["a.ogg"], None, "video_reference_audio_format_unsupported"),
        ],
    )
    async def test_invalid_reference_audio_rejected_before_submit(
        self,
        tmp_path: Path,
        ref_count: int,
        audio_names: list[str],
        targets: list[int] | None,
        expected_code: str,
    ):
        audios = [tmp_path / n if n == "missing.mp3" else _audio(tmp_path, n) for n in audio_names]
        with capture_http() as router:
            with pytest.raises(VideoCapabilityError) as exc:
                await self._backend().generate(
                    VideoGenerationRequest(
                        prompt="x",
                        output_path=tmp_path / "o.mp4",
                        reference_images=self._refs(tmp_path, ref_count),
                        reference_audio_files=audios,
                        reference_audio_targets=targets,
                    )
                )
            assert router.calls.call_count == 0
        assert exc.value.code == expected_code

    async def test_model_without_reference_images_rejects_audio(self, tmp_path: Path):
        with capture_http() as router:
            with pytest.raises(VideoCapabilityError) as exc:
                await DashScopeAlwaysOnVideoBackend(api_key="sk", model="wan2.7-i2v").generate(
                    VideoGenerationRequest(
                        prompt="独白",
                        output_path=tmp_path / "o.mp4",
                        start_image=_ref(tmp_path, "s.png"),
                        reference_audio_files=[_audio(tmp_path, "a.mp3")],
                        video_capabilities=_effective("wan2.7-i2v"),
                    )
                )
            assert router.calls.call_count == 0
        assert exc.value.code == "video_reference_audio_unsupported"


class TestWan3:
    @staticmethod
    def _backend(**kwargs: Any) -> DashScopeWan3VideoBackend:
        return DashScopeWan3VideoBackend(api_key="sk", model="wan3.0-video", **kwargs)

    @pytest.mark.parametrize("model", ["ep-opaque", "wan2.7-r2v"])
    async def test_bound_model_uses_wan3_request_shape_and_dedicated_endpoint(self, tmp_path: Path, model: str):
        entry = catalog.find_entry("wan3.0-video", media_type="video")
        assert entry is not None
        dedicated = "https://maas.example.invalid/api/v1"
        backend = DashScopeWan3VideoBackend(
            api_key="TEST-INFERENCE-KEY",
            model=model,
            wan3_base_url=dedicated,
        ).with_catalog_entry(entry)

        req, payload = await _submit_payload(
            backend,
            VideoGenerationRequest(prompt="test", output_path=tmp_path / "o.mp4", generate_audio=False),
            base_url=dedicated,
        )

        assert backend.video_capabilities.text_to_video is True
        assert str(req.url) == f"{dedicated}{_SUBMIT_PATH}"
        assert payload["model"] == model
        assert payload["parameters"]["audio"] is False
        assert "media" not in payload["input"]

    def test_declares_capabilities_and_prompt_gate(self):
        caps = _effective("wan3.0-video")
        assert caps.first_frame is True
        assert caps.last_frame is True
        assert caps.max_reference_images == 10
        assert caps.reference_audio_mode is ReferenceAudioMode.DIRECT
        assert caps.max_reference_audio_count == 5
        assert caps.max_reference_audio_total_seconds == 15.0
        assert caps.max_prompt_chars == 20000
        assert caps.reference_audio_per_image is False

        with pytest.raises(VideoCapabilityError) as exc:
            gate_video_request(
                caps=DashScopeVideoBackend.video_capabilities_for_model("wan3.0-video"),
                provider=PROVIDER_DASHSCOPE,
                model="wan3.0-video",
                prompt="超" * 20001,
            )
        assert exc.value.code == "video_prompt_too_long"

    async def test_first_and_last_frame_in_media(self, tmp_path: Path):
        _, payload = await _submit_payload(
            self._backend(),
            VideoGenerationRequest(
                prompt="p",
                output_path=tmp_path / "o.mp4",
                start_image=_ref(tmp_path, "s.png"),
                end_image=_ref(tmp_path, "e.png"),
            ),
        )
        assert [m["type"] for m in payload["input"]["media"]] == ["first_frame", "last_frame"]
        assert "ratio" not in payload["parameters"]

    async def test_reference_audio_is_standalone_media_item(self, tmp_path: Path):
        _, payload = await _submit_payload(
            self._backend(),
            VideoGenerationRequest(
                prompt="p",
                output_path=tmp_path / "o.mp4",
                reference_images=[_ref(tmp_path, "r0.png")],
                reference_audio_files=[_audio(tmp_path, "a.mp3"), _audio(tmp_path, "b.wav")],
            ),
        )
        media = payload["input"]["media"]
        assert [m["type"] for m in media] == ["reference_image", "reference_audio", "reference_audio"]
        assert media[1]["url"].startswith("data:audio/mpeg;base64,")
        assert media[2]["url"].startswith("data:audio/wav;base64,")
        assert "reference_voice" not in media[0]

    @pytest.mark.parametrize("generate_audio", [True, False])
    async def test_audio_switch_sent_for_wan3_and_aliases(self, tmp_path: Path, generate_audio: bool):
        for model in ("wan3.0-video", "wan-3-turbo", "wan_3_turbo"):
            _, payload = await _submit_payload(
                DashScopeWan3VideoBackend(api_key="sk", model=model),
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", generate_audio=generate_audio),
            )
            assert payload["parameters"]["audio"] is generate_audio

    @pytest.mark.parametrize("model", ["wan2.7-i2v", "happyhorse-1.1-i2v"])
    async def test_always_on_models_omit_audio_switch_and_reject_silent(self, tmp_path: Path, model: str):
        backend = DashScopeAlwaysOnVideoBackend(api_key="sk", model=model)
        _, payload = await _submit_payload(
            backend, VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", generate_audio=True)
        )
        assert "audio" not in payload["parameters"]

        with capture_http() as router:
            with pytest.raises(VideoCapabilityError) as ei:
                await backend.generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", generate_audio=False)
                )
            assert router.calls.call_count == 0
        assert ei.value.code == "video_audio_switch_not_supported"

    async def test_end_frame_on_model_without_last_frame_rejected(self, tmp_path: Path):
        with capture_http() as router:
            with pytest.raises(VideoCapabilityError) as ei:
                await DashScopeAlwaysOnVideoBackend(api_key="sk", model="happyhorse-1.0-i2v").generate(
                    VideoGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "o.mp4",
                        start_image=_ref(tmp_path, "s.png"),
                        end_image=_ref(tmp_path, "e.png"),
                        video_capabilities=_effective("happyhorse-1.0-i2v"),
                    )
                )
            assert router.calls.call_count == 0
        assert ei.value.code == "video_last_frame_unsupported"

    async def test_dedicated_base_url_used_persisted_and_replayed_on_resume(self, tmp_path: Path):
        maas_a = "https://maas-a.example.com/ws-1/api/v1"
        maas_b = "https://maas-b.example.com/ws-2/api/v1"

        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            submit, poll, _ = _wire_success(router, base_url=maas_a, task_id="t-wan3")
            await self._backend(wan3_base_url=f"{maas_a}/").generate(
                VideoGenerationRequest(
                    prompt="p", output_path=tmp_path / "o.mp4", resolution="720p", task_id="db-task-1"
                )
            )
            assert str(only_request(submit).url) == f"{maas_a}{_SUBMIT_PATH}"
            assert str(only_request(poll).url) == f"{maas_a}/tasks/t-wan3"

        assert [(r["base_url"], r["endpoint"]) for r in persisted] == [(maas_a, None)]

        with capture_http() as router, bounded_poll_clock():
            poll_a = router.get(f"{maas_a}/tasks/t-wan3").respond(200, json=_succeeded())
            router.get(_VIDEO_URL).respond(200, content=b"resumed")
            await self._backend(wan3_base_url=maas_b).resume_video(
                "t-wan3",
                VideoGenerationRequest(
                    prompt="p", output_path=tmp_path / "o.mp4", resolution="720p", submitted_base_url=maas_a
                ),
            )
            assert poll_a.call_count == 1

    async def test_dedicated_base_url_not_applied_to_other_models(self, tmp_path: Path):
        b = DashScopeAlwaysOnVideoBackend(
            api_key="sk", model="wan2.7-i2v", wan3_base_url="https://maas.example.com/api/v1"
        )
        req, _ = await _submit_payload(
            b, VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", resolution="720p")
        )
        assert str(req.url) == f"{_DEFAULT_BASE}{_SUBMIT_PATH}"


class TestGenericEndpointAudio:
    _MODELS = ("proxy-custom-video", "wan2.7-videoedit", "wan2.6-i2v-flash")

    @pytest.mark.parametrize("model", _MODELS)
    async def test_generic_endpoint_fixes_audio_and_rejects_silent(self, tmp_path: Path, model: str):
        assert DashScopeVideoBackend.video_capabilities_for_model(model).audio_track is VideoAudioMode.ALWAYS_ON
        declared = declared_builtin_video_capabilities("dashscope", model, endpoint="dashscope-video")
        assert declared.audio_track is VideoAudioMode.ALWAYS_ON

        backend = DashScopeVideoBackend(api_key="sk", model=model)
        _, payload = await _submit_payload(
            backend, VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", generate_audio=True)
        )
        assert "audio" not in payload["parameters"]

        with capture_http() as router:
            with pytest.raises(VideoCapabilityError) as ei:
                await backend.generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", generate_audio=False)
                )
            assert router.calls.call_count == 0
        assert ei.value.code == "video_audio_switch_not_supported"

    @pytest.mark.parametrize("generate_audio", [True, False])
    def test_metering_counts_audio(self, tmp_path: Path, generate_audio: bool):
        request = VideoGenerationRequest(
            prompt="p", output_path=tmp_path / "o.mp4", duration_seconds=5, generate_audio=generate_audio
        )
        assert DashScopeVideoBackend.metered_usage("proxy-custom-video", request).dimensions["audio"] is True

    async def test_resumed_silent_task_settles_as_audio(self, tmp_path: Path):
        request = VideoGenerationRequest(
            prompt="p", output_path=tmp_path / "o.mp4", duration_seconds=5, generate_audio=False
        )
        with capture_http() as router, bounded_poll_clock():
            router.get(f"{_DEFAULT_BASE}/tasks/t-silent").respond(200, json=_succeeded())
            router.get(_VIDEO_URL).respond(200, content=b"mp4")
            result = await DashScopeVideoBackend(api_key="sk", model="proxy-custom-video").resume_video(
                "t-silent", request
            )
        assert result.generate_audio is True
        assert DashScopeVideoBackend.metered_usage("proxy-custom-video", request, result).dimensions["audio"] is True

    @pytest.mark.parametrize("endpoint", sorted(DASHSCOPE_VIDEO_BACKENDS))
    async def test_every_endpoint_declares_controllable_audio_only_when_it_sends_the_switch(
        self, tmp_path: Path, endpoint: str
    ):
        backend_cls = DASHSCOPE_VIDEO_BACKENDS[endpoint]
        refs = [_ref(tmp_path, "ref.png")] if backend_cls.endpoint.reference_required else []
        _, payload = await _submit_payload(
            backend_cls(api_key="sk", model="opaque-model"),
            VideoGenerationRequest(
                prompt="p", output_path=tmp_path / "o.mp4", generate_audio=True, reference_images=refs
            ),
        )
        controllable = backend_cls.video_capabilities_for_model("opaque-model").audio_track
        assert ("audio" in payload["parameters"]) is (controllable is VideoAudioMode.CONTROLLABLE)


class TestCustomProviderBaseUrlReplay:
    @staticmethod
    def _wrapped(base_url: str) -> CustomVideoBackend:
        delegate = DashScopeWan3VideoBackend(api_key="sk", base_url=base_url, model="wan3.0-video")
        return CustomVideoBackend(
            provider_id="custom-7",
            delegate=delegate,
            model="wan3.0-video",
            endpoint="dashscope-video",
        )

    async def test_submit_persists_protocol_id_and_domain_and_resume_replays(self, tmp_path: Path):
        base_a = "https://custom-a.example.com/api/v1"
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            _wire_success(router, base_url=base_a, task_id="job-c1")
            await self._wrapped("https://custom-a.example.com").generate(
                VideoGenerationRequest(
                    prompt="p", output_path=tmp_path / "o.mp4", resolution="720p", task_id="db-task-c1"
                )
            )
        assert [(r["endpoint"], r["base_url"]) for r in persisted] == [("dashscope-video", base_a)]

        with capture_http() as router, bounded_poll_clock():
            poll_a = router.get(f"{base_a}/tasks/job-c1").respond(200, json=_succeeded())
            router.get(_VIDEO_URL).respond(200, content=b"resumed")
            await self._wrapped("https://custom-b.example.com").resume_video(
                "job-c1",
                VideoGenerationRequest(
                    prompt="p", output_path=tmp_path / "o.mp4", resolution="720p", submitted_base_url=base_a
                ),
            )
            assert poll_a.call_count == 1


class _InjectQuerySecret(httpx2.AsyncBaseTransport):
    def __init__(self, inner: httpx2.AsyncBaseTransport) -> None:
        self._inner = inner

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        request.url = request.url.copy_merge_params({"api_key": "SECRETKEY"})
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


async def test_poll_4xx_message_drops_query_credentials(tmp_path: Path):
    base_url = "https://dashscope.example/api/v1"
    backend = DashScopeVideoBackend(api_key="k", base_url=base_url, transport_layer=_InjectQuerySecret)
    with capture_http() as router:
        router.get(url__regex=rf"^{base_url}/tasks/task-1").respond(403, json={"message": "forbidden"})
        with pytest.raises(httpx2.HTTPStatusError) as excinfo:
            await backend.resume_video("task-1", VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4"))

    assert excinfo.value.request.url.params["api_key"] == "SECRETKEY"
    assert "SECRETKEY" not in str(excinfo.value)
    assert excinfo.value.response.status_code == 403


async def test_custom_silent_model_executes_without_audio_switch_and_settles_silent(tmp_path: Path):
    backend = create_custom_backend(
        provider=CustomProvider(
            id=1, display_name="P", discovery_format="openai", base_url="https://relay.test", api_key="k"
        ),
        model_id="wan2.2",
        endpoint="dashscope-video",
        capability_overrides={"audio_track": "always_off"},
    )
    assert isinstance(backend, CustomVideoBackend)
    request = VideoGenerationRequest(
        prompt="p",
        output_path=tmp_path / "out.mp4",
        generate_audio=False,
        video_capabilities=backend.video_capabilities,
    )
    with capture_http() as http, bounded_poll_clock():
        submit = http.post("https://relay.test/api/v1/services/aigc/video-generation/video-synthesis").respond(
            200, json=_submit()
        )
        http.get("https://relay.test/api/v1/tasks/t-1").respond(200, json=_succeeded("https://relay.test/out.mp4"))
        http.get("https://relay.test/out.mp4").respond(200, content=b"video")
        result = await backend.generate(request)
    assert "audio" not in request_json(submit.calls.last.request)["parameters"]
    assert result.generate_audio is False
    assert backend.metered_usage("wan2.2", request).dimensions["audio"] is False
    assert backend.metered_usage("wan2.2", request, result).dimensions["audio"] is False
