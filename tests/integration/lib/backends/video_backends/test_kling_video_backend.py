"""KlingVideoBackend 契约测试（capture_http() 传输层拦截，公开边界验证）。"""

import base64
import logging
import re
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, NamedTuple

import httpx2
import jwt
import pytest

from arcreel_market_core.video_backend_contract import (
    ResumeExpiredError,
    VideoAudioMode,
    VideoCapabilities,
    VideoCapabilityError,
    VideoGenerationRequest,
    VideoGenerationResult,
)
from lib.backends.artifact_download_guard import ArtifactDestinationRejectedError
from lib.backends.backend_assembly.specs import effective_builtin_video_capabilities
from lib.backends.builtin_endpoints import builtin_model_endpoint
from lib.backends.http_status_errors import ArtifactDownloadError
from lib.backends.providers import PROVIDER_KLING
from lib.backends.video_backends.kling import KLING_BACKENDS, KlingVideoBackend
from lib.backends.video_backends.registry import effective_generate_audio_for_model
from tests.factories import image_bytes
from tests.fakes import bounded_poll_clock, captured_provider_job_ids
from tests.http_capture import HttpMockRoute, capture_http, only_request, request_json

_SECRET = "s" * 40
_BASE_URL = "https://api-beijing.klingai.com/v1"
_DOWNLOAD_URL = "https://x/final.mp4"
_RELAY_A = "https://relay-a.example.com/v1"
_RELAY_B = "https://relay-b.example.com/v1"


class _KlingRoutes(NamedTuple):
    submit: HttpMockRoute
    poll: HttpMockRoute
    download: HttpMockRoute


@contextmanager
def _kling_api() -> Generator[_KlingRoutes]:
    videos = re.escape(f"{_BASE_URL}/videos")
    with capture_http() as router:
        yield _KlingRoutes(
            submit=router.post(url__regex=rf"^{videos}/[^/]+$"),
            poll=router.get(url__regex=rf"^{videos}/[^/]+/[^/]+$"),
            download=router.get(url__regex=r"^https://x/"),
        )


def _resp(json_body: dict, status_code: int = 200) -> httpx2.Response:
    return httpx2.Response(status_code, json=json_body)


def _submit(task_id: str = "t-1") -> dict:
    return {"code": 0, "message": "SUCCEED", "data": {"task_id": task_id, "task_status": "submitted"}}


def _query(status: str, url: str = "", status_msg: str = "") -> dict:
    data: dict[str, Any] = {"task_id": "t-1", "task_status": status, "task_status_msg": status_msg}
    if url:
        data["task_result"] = {"videos": [{"id": "v1", "url": url}]}
    return {"code": 0, "message": "SUCCEED", "data": data}


def _jwt_backend(model: str | None = None) -> KlingVideoBackend:
    return KLING_BACKENDS[builtin_model_endpoint("kling", "video", model or "kling-v2-5-turbo")](
        auth_mode="jwt", access_key="ak-1", secret_key=_SECRET, model=model
    )


def _bearer_backend(model: str | None = None, *, endpoint: str | None = None) -> KlingVideoBackend:
    return KLING_BACKENDS[endpoint or builtin_model_endpoint("kling", "video", model or "kling-v2-5-turbo")](
        auth_mode="bearer", api_key="static-key", model=model
    )


def _effective(model: str, service_tier: str = "std") -> VideoCapabilities:
    channel = _jwt_backend(model).video_capabilities_for_tier(service_tier)
    return effective_builtin_video_capabilities(channel, "kling", model)


def _request(tmp_path: Path, **overrides: Any) -> VideoGenerationRequest:
    kwargs: dict[str, Any] = {
        "prompt": "a cat walking",
        "output_path": tmp_path / "out.mp4",
        "duration_seconds": 5,
        "aspect_ratio": "9:16",
    }
    kwargs.update(overrides)
    return VideoGenerationRequest(**kwargs)


def _refs(tmp_path: Path, n: int) -> list[Path]:
    paths: list[Path] = []
    for i in range(n):
        p = tmp_path / f"ref{i}.png"
        p.write_bytes(image_bytes(i))
        paths.append(p)
    return paths


async def _run_submit(
    backend: KlingVideoBackend, request: VideoGenerationRequest, *, task_id: str = "t-1"
) -> tuple[str, dict[str, Any], VideoGenerationResult]:
    with _kling_api() as routes, bounded_poll_clock():
        routes.submit.mock(return_value=_resp(_submit(task_id)))
        routes.poll.mock(return_value=_resp(_query("succeed", url=_DOWNLOAD_URL)))
        routes.download.mock(return_value=httpx2.Response(200, content=b"mp4"))
        result = await backend.generate(request)
    req = only_request(routes.submit)
    return req.url.path.removeprefix("/v1/videos/"), request_json(req), result


class TestConstructionAndCapabilities:
    def test_defaults_auth_validation_and_tier_capabilities(self):
        b = _jwt_backend()
        assert (b.name, b.model) == (PROVIDER_KLING, "kling-v2-5-turbo")
        assert (
            b.video_capabilities.first_frame,
            b.video_capabilities.last_frame,
            b.video_capabilities.max_reference_images,
        ) == (
            True,
            False,
            4,
        )
        assert _effective("kling-v2-5-turbo").max_reference_images == 0

        with pytest.raises(ValueError, match=r"请到系统配置页填写可灵 Kling 的 Access Key 与 Secret Key"):
            KlingVideoBackend(auth_mode="jwt", access_key="ak", secret_key=None)
        with pytest.raises(ValueError, match=r"请填写可灵 Kling 的 API Key"):
            KlingVideoBackend(auth_mode="bearer", api_key=None)
        with pytest.raises(ValueError, match=r"未知 Kling auth_mode"):
            KlingVideoBackend(auth_mode="oauth", api_key="k")

        assert b.video_capabilities_for_tier("pro").last_frame is True
        assert b.video_capabilities_for_tier("PRO").last_frame is True
        assert b.video_capabilities_for_tier("std").last_frame is False
        assert b.video_capabilities_for_tier("std", resolution="4k").last_frame is False
        assert b.video_capabilities_for_tier("pro", resolution="4k").last_frame is False
        assert _jwt_backend("kling-v3").video_capabilities_for_tier("std").last_frame is True

    def test_per_model_and_reference_route_capabilities(self):
        assert (_effective("kling-v3").last_frame, _effective("kling-v3").max_reference_images) == (True, 0)
        assert _effective("kling-v3-omni").max_reference_images == 4
        assert _effective("kling-v2-6").max_reference_images == 0
        assert (_effective("kling-v2-5-turbo", "std").last_frame, _effective("kling-v2-5-turbo", "pro").last_frame) == (
            False,
            True,
        )
        o1 = _effective("kling-video-o1")
        assert (o1.text_to_video, o1.last_frame, o1.max_reference_images) == (False, True, 4)
        assert effective_generate_audio_for_model("kling", "kling-video-o1") is False

        caps = KLING_BACKENDS["kling-video-audio"].video_capabilities_for_model("kling-v3-omni")
        assert caps.audio_track_for_route("i2v") is VideoAudioMode.CONTROLLABLE
        assert caps.audio_track_for_route("r2v") is VideoAudioMode.ALWAYS_OFF
        tier_caps = _jwt_backend("kling-v3-omni").video_capabilities_for_tier("pro", resolution="1080p")
        assert tier_caps.audio_track_for_route("i2v") is VideoAudioMode.CONTROLLABLE
        assert tier_caps.audio_track_for_route("r2v") is VideoAudioMode.ALWAYS_OFF

        registered = _bearer_backend("kling-v3-omni").video_capabilities
        for model in ("vendor/Kling-V3-Omni", "provider:kling-v3-omni", "  provider:kling-v3-omni  "):
            assert _bearer_backend(model, endpoint="kling-video-audio").video_capabilities == registered
        unlisted = _bearer_backend("kling-some-passthrough").video_capabilities
        for model in ("kling-v4", "kling-v3-omni-pro"):
            assert _bearer_backend(model).video_capabilities == unlisted


class TestModeAudioAndSubpathWireContracts:
    @pytest.mark.parametrize(
        ("model", "resolution", "service_tier", "generate_audio", "expected_mode", "expected_sound", "result_audio"),
        [
            ("kling-v3", "4k", "default", True, "4k", "on", True),
            ("kling-v3-omni", "4K", "default", True, "4k", "on", True),
            ("kling-v3", "4k", "pro", True, "4k", "on", True),
            ("kling-v3", "1080p", "pro", True, "pro", "on", True),
            ("kling-v3", "720p", "std", True, "std", "on", True),
            ("kling-v3", "720p", "default", False, "std", "off", False),
            ("kling-v2-6", "1080p", "pro", True, "pro", "on", True),
            ("kling-v2-6", "720p", "std", True, "std", None, False),
            ("kling-v2-6", "1080p", "std", True, "pro", "on", True),
            ("kling-v2-6", "720p", "pro", True, "pro", "on", True),
            ("kling-v2-6", "4k", "pro", True, "4k", None, False),
            ("kling-v2-5-turbo", "1080p", "pro", True, "pro", None, False),
            ("kling-v2-5-turbo", None, "default", True, "std", None, False),
        ],
    )
    async def test_mode_and_sound_gating_on_wire_and_result(
        self,
        tmp_path: Path,
        model: str,
        resolution: str | None,
        service_tier: str,
        generate_audio: bool,
        expected_mode: str,
        expected_sound: str | None,
        result_audio: bool,
    ):
        req = _request(tmp_path, resolution=resolution, service_tier=service_tier, generate_audio=generate_audio)
        subpath, payload, result = await _run_submit(_jwt_backend(model), req)
        assert subpath == "text2video"
        assert payload["mode"] == expected_mode
        if expected_sound is None:
            assert "sound" not in payload
        else:
            assert payload["sound"] == expected_sound
        assert result.generate_audio is result_audio

    def test_1080p_metered_as_pro_tier(self, tmp_path: Path):
        usage = KlingVideoBackend.metered_usage("kling-v2-6", _request(tmp_path, resolution="1080p"))
        assert usage.dimensions["resolution"] == "1080p"

    async def test_text_image_first_last_and_multi_image_wire_shapes_and_log_redaction(self, tmp_path: Path, caplog):
        sub_t, body_t, _ = await _run_submit(_jwt_backend(), _request(tmp_path))
        assert sub_t == "text2video"
        assert body_t["model_name"] == "kling-v2-5-turbo"
        assert body_t["duration"] == "5"
        assert body_t["aspect_ratio"] == "9:16"
        assert "image" not in body_t

        # Image-to-video + safe log redaction (no base64 / prompt text leaked)
        first = tmp_path / "first.png"
        last = tmp_path / "last.png"
        first.write_bytes(image_bytes())
        last.write_bytes(image_bytes(1))
        with caplog.at_level(logging.INFO, logger="lib.backends.video_backends.kling"):
            sub_i, body_i, _ = await _run_submit(_jwt_backend(), _request(tmp_path, start_image=first))
        assert sub_i == "image2video"
        assert body_i["image"]
        assert not body_i["image"].startswith("data:")
        assert "image_tail" not in body_i
        log_text = "\n".join(r.getMessage() for r in caplog.records)
        assert "a cat walking" not in log_text
        assert body_i["image"] not in log_text

        # First + last frame (pro tier on turbo; std tier on v3)
        _, body_fl, _ = await _run_submit(
            _jwt_backend(), _request(tmp_path, start_image=first, end_image=last, service_tier="pro")
        )
        _, body_v3_fl, _ = await _run_submit(
            _jwt_backend("kling-v3"), _request(tmp_path, start_image=first, end_image=last)
        )
        for payload in (body_fl, body_v3_fl):
            assert base64.b64decode(payload["image"], validate=True) == first.read_bytes()
            assert base64.b64decode(payload["image_tail"], validate=True) == last.read_bytes()

        _, body_o1, res_o1 = await _run_submit(
            _jwt_backend("kling-video-o1"), _request(tmp_path, start_image=first, generate_audio=True)
        )
        assert "sound" not in body_o1
        assert res_o1.generate_audio is False

        # Multi-image2video (2 refs and limit 4 refs) omits sound; empty refs falls through to text2video
        sub_m, body_m, res_m = await _run_submit(
            _jwt_backend("kling-v3-omni"),
            _request(tmp_path, reference_images=_refs(tmp_path, 4), resolution="1080p", generate_audio=True),
        )
        assert sub_m == "multi-image2video"
        assert len(body_m["image_list"]) == 4
        assert all(
            set(e) == {"image"} and e["image"] and not e["image"].startswith("data:") for e in body_m["image_list"]
        )
        assert "image" not in body_m
        assert "image_tail" not in body_m
        assert "sound" not in body_m
        assert res_m.generate_audio is False

        sub_empty, _, _ = await _run_submit(_jwt_backend("kling-v3-omni"), _request(tmp_path, reference_images=[]))
        assert sub_empty == "text2video"


class TestValidationBeforeSubmit:
    @pytest.mark.parametrize(
        ("case", "model", "expected_code", "prefer_image_url"),
        [
            ("ref_with_start", "kling-video-o1", "video_reference_images_with_frames_unsupported", False),
            ("ref_with_end", "kling-video-o1", "video_reference_images_with_frames_unsupported", False),
            ("missing_ref", "kling-v3-omni", "video_reference_images_unreadable", False),
            ("ref_unsupported", "kling-v3", "video_reference_images_unsupported", False),
            ("ref_over_limit", "kling-v3-omni", "video_reference_images_exceeded", False),
            ("t2v_unsupported", "kling-video-o1", "video_capability_missing_t2v", False),
            ("end_at_std", "kling-v2-5-turbo", "video_last_frame_requires_pro", False),
            ("empty_end", "kling-v2-5-turbo", "video_end_image_unreadable", False),
            ("end_only", "kling-v3", "video_end_image_requires_start_image", False),
            ("end_unsupported", "kling-unlisted-model", "video_last_frame_unsupported", False),
            ("ref_audio", "kling-v3", "video_reference_audio_unsupported", False),
            ("missing_start", "kling-v2-5-turbo", "video_start_image_unreadable", False),
            ("end_at_std", "kling-v2-5-turbo", "video_last_frame_requires_pro", True),
            ("ref_over_limit", "kling-v3-omni", "video_reference_images_exceeded", True),
        ],
    )
    async def test_invalid_requests_rejected_before_http_submit(
        self, tmp_path: Path, case: str, model: str, expected_code: str, prefer_image_url: bool
    ):
        first = tmp_path / "first.png"
        last = tmp_path / "last.png"
        first.write_bytes(image_bytes())
        last.write_bytes(image_bytes(1))
        audio = tmp_path / "voice.mp3"
        audio.write_bytes(b"ID3")

        overrides: dict[str, Any] = {}
        if case == "ref_with_start":
            overrides = {"reference_images": _refs(tmp_path, 1), "start_image": first}
        elif case == "ref_with_end":
            overrides = {"reference_images": _refs(tmp_path, 1), "end_image": last}
        elif case == "missing_ref":
            overrides = {"reference_images": [tmp_path / "missing.png"]}
        elif case == "ref_unsupported":
            overrides = {"reference_images": _refs(tmp_path, 1), "video_capabilities": _effective("kling-v3")}
        elif case == "ref_over_limit":
            overrides = {"reference_images": _refs(tmp_path, 5)}
        elif case == "t2v_unsupported":
            overrides = {"video_capabilities": _effective("kling-video-o1")}
        elif case == "end_at_std":
            overrides = {"start_image": first, "end_image": last}
        elif case == "empty_end":
            overrides = {"start_image": first, "end_image": ""}
        elif case == "end_only":
            overrides = {"end_image": last}
        elif case == "end_unsupported":
            overrides = {
                "start_image": first,
                "end_image": last,
                "service_tier": "pro",
                "video_capabilities": _effective("kling-unlisted-model", "pro"),
            }
        elif case == "ref_audio":
            overrides = {"reference_audio_files": [audio]}
        elif case == "missing_start":
            overrides = {"start_image": tmp_path / "nope.png"}

        with _kling_api() as routes:
            with pytest.raises(VideoCapabilityError) as exc:
                await (
                    _jwt_backend(model)
                    .with_prefer_image_url(prefer_image_url)
                    .generate(_request(tmp_path, **overrides))
                )
            assert routes.submit.call_count == 0
        assert exc.value.code == expected_code


class TestUserRelaxedCapabilities:
    @staticmethod
    def _caps(model: str, service_tier: str = "default", **changes: Any) -> VideoCapabilities:
        return replace(_jwt_backend(model).video_capabilities_for_tier(service_tier), **changes)

    async def test_relaxed_inputs_sent_on_wire(self, tmp_path: Path):
        sub_r, body_r, _ = await _run_submit(
            _jwt_backend("kling-v3"),
            _request(
                tmp_path,
                reference_images=_refs(tmp_path, 2),
                video_capabilities=self._caps("kling-v3", max_reference_images=2),
            ),
        )
        assert sub_r == "multi-image2video"
        assert len(body_r["image_list"]) == 2

        _, body_6, _ = await _run_submit(
            _jwt_backend("kling-v3-omni"),
            _request(
                tmp_path,
                reference_images=_refs(tmp_path, 6),
                video_capabilities=self._caps("kling-v3-omni", max_reference_images=6),
            ),
        )
        assert len(body_6["image_list"]) == 6

        first, last = _refs(tmp_path, 2)
        _, body_fl, _ = await _run_submit(
            _jwt_backend("kling-v2-5-turbo"),
            _request(
                tmp_path,
                start_image=first,
                end_image=last,
                video_capabilities=self._caps("kling-v2-5-turbo", last_frame=True),
            ),
        )
        assert body_fl["mode"] == "std"
        assert "image_tail" in body_fl

        sub_t2v, _, _ = await _run_submit(
            _jwt_backend("kling-video-o1"),
            _request(tmp_path, video_capabilities=self._caps("kling-video-o1", text_to_video=True)),
        )
        assert sub_t2v == "text2video"

    async def test_relaxed_and_narrowed_audio_tracks_and_reference_route_override(self, tmp_path: Path):
        req_ctrl = _request(
            tmp_path,
            generate_audio=True,
            video_capabilities=self._caps("kling-v2-5-turbo", audio_track=VideoAudioMode.CONTROLLABLE),
        )
        _, body_ctrl, _ = await _run_submit(_jwt_backend("kling-v2-5-turbo"), req_ctrl)
        assert body_ctrl["sound"] == "on"
        assert KlingVideoBackend.metered_usage("kling-v2-5-turbo", req_ctrl).dimensions["audio"] is True

        req_on = _request(
            tmp_path,
            generate_audio=False,
            video_capabilities=self._caps("kling-v2-5-turbo", audio_track=VideoAudioMode.ALWAYS_ON),
        )
        _, body_on, _ = await _run_submit(_jwt_backend("kling-v2-5-turbo"), req_on)
        assert body_on["sound"] == "on"
        assert KlingVideoBackend.metered_usage("kling-v2-5-turbo", req_on).dimensions["audio"] is True

        req_off = _request(
            tmp_path,
            generate_audio=True,
            video_capabilities=self._caps("kling-v3", audio_track=VideoAudioMode.ALWAYS_OFF),
        )
        _, body_off, _ = await _run_submit(_jwt_backend("kling-v3"), req_off)
        assert "sound" not in body_off
        assert KlingVideoBackend.metered_usage("kling-v3", req_off).dimensions["audio"] is False

        req_v26 = _request(
            tmp_path,
            resolution="720p",
            service_tier="std",
            generate_audio=True,
            video_capabilities=self._caps("kling-v2-6", "std", audio_track=VideoAudioMode.ALWAYS_ON),
        )
        _, body_v26, _ = await _run_submit(_jwt_backend("kling-v2-6"), req_v26)
        assert body_v26["mode"] == "std"
        assert body_v26["sound"] == "on"
        assert KlingVideoBackend.metered_usage("kling-v2-6", req_v26).dimensions["audio"] is True

        refs = _refs(tmp_path, 1)
        for route_audio, gen_audio in [(VideoAudioMode.ALWAYS_ON, False), (VideoAudioMode.CONTROLLABLE, True)]:
            with _kling_api() as routes:
                with pytest.raises(VideoCapabilityError) as exc:
                    await _jwt_backend("kling-v3-omni").generate(
                        _request(
                            tmp_path,
                            reference_images=refs,
                            generate_audio=gen_audio,
                            video_capabilities=self._caps("kling-v3-omni", reference_route_audio_track=route_audio),
                        )
                    )
                assert routes.submit.call_count == 0
            assert exc.value.code == "video_reference_route_audio_unsupported"

        sub_ok, body_ok, _ = await _run_submit(
            _jwt_backend("kling-v3-omni"),
            _request(
                tmp_path,
                reference_images=refs,
                generate_audio=False,
                video_capabilities=self._caps("kling-v3-omni", reference_route_audio_track=VideoAudioMode.CONTROLLABLE),
            ),
        )
        assert sub_ok == "multi-image2video"
        assert "sound" not in body_ok


class TestGenerateAuthPersistenceAndResume:
    async def test_submit_poll_download_jwt_and_bearer_auth(self, tmp_path: Path):
        with _kling_api() as routes, bounded_poll_clock():
            routes.submit.mock(return_value=_resp(_submit("task-9")))
            routes.poll.mock(side_effect=[_resp(_query("processing")), _resp(_query("succeed", url=_DOWNLOAD_URL))])
            routes.download.mock(return_value=httpx2.Response(200, content=b"mp4-bytes"))
            result = await _jwt_backend().generate(_request(tmp_path))

            sent = only_request(routes.submit)
            assert sent.url.path == "/v1/videos/text2video"
            authorization = sent.headers["Authorization"]
            assert authorization.startswith("Bearer ")
            token = authorization.removeprefix("Bearer ")
            claims = jwt.decode(token, _SECRET, algorithms=["HS256"], options={"verify_exp": False})
            assert claims["iss"] == "ak-1"
            download = only_request(routes.download)
            assert str(download.url) == _DOWNLOAD_URL
            assert "Authorization" not in download.headers

        assert (result.provider, result.task_id, result.video_uri, result.generate_audio) == (
            PROVIDER_KLING,
            "task-9",
            _DOWNLOAD_URL,
            False,
        )
        assert result.video_path.read_bytes() == b"mp4-bytes"

        with _kling_api() as routes:
            routes.submit.mock(return_value=_resp(_submit()))
            routes.poll.mock(return_value=_resp(_query("succeed", url=_DOWNLOAD_URL)))
            routes.download.mock(return_value=httpx2.Response(200, content=b""))
            await _bearer_backend().generate(_request(tmp_path))
            assert only_request(routes.submit).headers["Authorization"] == "Bearer static-key"

    async def test_failed_status_raises_without_download_and_generate_poll_404_retries(self, tmp_path: Path):
        with _kling_api() as routes:
            routes.submit.mock(return_value=_resp(_submit()))
            routes.poll.mock(return_value=_resp(_query("failed", status_msg="content rejected")))
            with pytest.raises(RuntimeError, match="content rejected"):
                await _jwt_backend().generate(_request(tmp_path))
            assert routes.download.call_count == 0

        with _kling_api() as routes, bounded_poll_clock():
            routes.submit.mock(return_value=_resp(_submit("task-new")))
            routes.poll.mock(
                side_effect=[
                    _resp({"code": 1203, "message": "task not found"}, status_code=404),
                    _resp(_query("succeed", url=_DOWNLOAD_URL)),
                ]
            )
            routes.download.mock(return_value=httpx2.Response(200, content=b"mp4-bytes"))
            result = await _jwt_backend().generate(_request(tmp_path))
            assert routes.poll.call_count == 2
        assert result.video_path.read_bytes() == b"mp4-bytes"

    async def test_persists_encoded_subpath_and_audio_bit_and_resumes_all_job_id_formats(self, tmp_path: Path):
        first = _refs(tmp_path, 1)[0]
        with _kling_api() as routes, captured_provider_job_ids() as persisted:
            routes.submit.mock(side_effect=[_resp(_submit("t-txt")), _resp(_submit("t-img")), _resp(_submit("t-aud"))])
            routes.poll.mock(return_value=_resp(_query("succeed", url=_DOWNLOAD_URL)))
            routes.download.mock(return_value=httpx2.Response(200, content=b""))

            await _jwt_backend().generate(_request(tmp_path, task_id="l1"))
            await _jwt_backend().generate(_request(tmp_path, task_id="l2", start_image=first))
            await _jwt_backend("kling-v2-6").generate(
                _request(tmp_path, task_id="l3", service_tier="pro", generate_audio=True)
            )
        assert [(r["task_id"], r["job_id"]) for r in persisted] == [
            ("l1", "text2video:t-txt:0"),
            ("l2", "image2video:t-img:0"),
            ("l3", "text2video:t-aud:1"),
        ]

        for model, job_id, expected_path, expected_task_id, req_audio, expected_audio in [
            (
                "kling-v2-5-turbo",
                "text2video:task-resume",
                "/v1/videos/text2video/task-resume",
                "task-resume",
                False,
                False,
            ),
            ("kling-v2-5-turbo", "image2video:task-r2", "/v1/videos/image2video/task-r2", "task-r2", False, False),
            (
                "kling-v2-5-turbo",
                "legacy-bare-id",
                "/v1/videos/text2video/legacy-bare-id",
                "legacy-bare-id",
                False,
                False,
            ),
            ("kling-v3-omni", "multi-image2video:task-m", "/v1/videos/multi-image2video/task-m", "task-m", True, False),
            ("kling-v2-6", "text2video:task-c:1", "/v1/videos/text2video/task-c", "task-c", False, True),
            ("kling-v2-6", "text2video:task-c", "/v1/videos/text2video/task-c", "task-c", True, False),
        ]:
            with _kling_api() as routes:
                routes.poll.mock(return_value=_resp(_query("succeed", url="https://x/r.mp4")))
                routes.download.mock(return_value=httpx2.Response(200, content=b"resumed"))
                result = await _jwt_backend(model).resume_video(
                    job_id, _request(tmp_path, service_tier="pro", generate_audio=req_audio)
                )
                assert routes.submit.call_count == 0
                assert only_request(routes.poll).url.path == expected_path
            assert (result.task_id, result.generate_audio) == (expected_task_id, expected_audio)

    async def test_download_failure_can_resume_and_resume_404_raises_expired(self, tmp_path: Path):
        download_ready = False

        def download_response(_req: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, content=b"resumed") if download_ready else httpx2.Response(503, text="cdn down")

        with _kling_api() as routes, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            routes.submit.mock(return_value=_resp(_submit("task-download")))
            routes.poll.mock(return_value=_resp(_query("succeed", url="https://x/r.mp4")))
            routes.download.mock(side_effect=download_response)
            request = _request(tmp_path, task_id="worker-task", poll_timeout_seconds=1800)

            with pytest.raises(ArtifactDownloadError) as caught:
                await _jwt_backend().generate(request)
            assert caught.value.code == "artifact_download_failed"
            download_ready = True
            result = await _jwt_backend().resume_video(persisted[0]["job_id"], request)
            assert routes.submit.call_count == 1
        assert result.video_path.read_bytes() == b"resumed"

        with _kling_api() as routes, bounded_poll_clock():
            routes.poll.mock(return_value=_resp({"code": 1203, "message": "task not found"}, status_code=404))
            with pytest.raises(ResumeExpiredError) as exp:
                await _jwt_backend().resume_video("image2video:task-gone:0", _request(tmp_path))
            assert routes.poll.call_count == 1
            assert routes.download.call_count == 0
        assert (exp.value.job_id, exp.value.provider) == ("image2video:task-gone:0", PROVIDER_KLING)

    async def test_submitted_base_url_persistence_replay_and_ssrf_destination_guard(self, tmp_path: Path):
        with capture_http() as router, captured_provider_job_ids() as persisted:
            router.post(f"{_RELAY_A}/videos/text2video").mock(return_value=_resp(_submit("task-r")))
            router.get(f"{_RELAY_A}/videos/text2video/task-r").mock(
                return_value=_resp(_query("succeed", url=_DOWNLOAD_URL))
            )
            router.get(_DOWNLOAD_URL).respond(200, content=b"")
            await KlingVideoBackend(auth_mode="bearer", api_key="static-key", base_url=_RELAY_A).generate(
                _request(tmp_path, task_id="local-r")
            )
        assert [(r["job_id"], r["base_url"]) for r in persisted] == [("text2video:task-r:0", _RELAY_A)]

        with capture_http() as router, bounded_poll_clock():
            submitted = router.get(f"{_RELAY_A}/videos/image2video/task-r").mock(
                return_value=_resp(_query("succeed", url=_DOWNLOAD_URL))
            )
            current = router.get(url__regex=r"^https://relay-b\.example\.com/")
            router.get(_DOWNLOAD_URL).respond(200, content=b"resumed")
            result = await KlingVideoBackend(auth_mode="bearer", api_key="static-key", base_url=_RELAY_B).resume_video(
                "image2video:task-r:0", _request(tmp_path, submitted_base_url=_RELAY_A)
            )
            assert only_request(submitted).headers["Authorization"] == "Bearer static-key"
            assert current.call_count == 0
        assert result.video_path.read_bytes() == b"resumed"

        # Link-local / cloud metadata SSRF guard blocks submit and resume poll before network
        ssrf_backend = KlingVideoBackend(auth_mode="bearer", api_key="static-key", base_url="http://169.254.169.254/v1")
        with capture_http() as router:
            with pytest.raises(ArtifactDestinationRejectedError):
                await ssrf_backend.generate(_request(tmp_path))
            with pytest.raises(ArtifactDestinationRejectedError):
                await ssrf_backend.resume_video("text2video:task-1:0", _request(tmp_path))
            assert router.calls.call_count == 0

    async def test_4xx_poll_failure_is_not_retried_and_drops_query_credentials(self, tmp_path: Path):
        def _forbidden_with_query_secret(req: httpx2.Request) -> httpx2.Response:
            req.url = req.url.copy_merge_params({"api_key": "SECRETKEY"})
            return httpx2.Response(403, json={"message": "forbidden"})

        with capture_http() as router, bounded_poll_clock():
            poll_route = router.get("https://api-beijing.klingai.com/v1/videos/text2video/job-403").mock(
                side_effect=_forbidden_with_query_secret
            )
            with pytest.raises(httpx2.HTTPStatusError) as excinfo:
                await _bearer_backend().resume_video("text2video:job-403:0", _request(tmp_path))

        assert poll_route.call_count == 1
        assert excinfo.value.response.status_code == 403
        assert "SECRETKEY" in str(excinfo.value.request.url)
        assert "SECRETKEY" not in str(excinfo.value)
