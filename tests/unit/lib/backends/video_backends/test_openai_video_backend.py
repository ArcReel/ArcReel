"""OpenAIVideoBackend 契约测试（真实 AsyncOpenAI + capture_http() 传输层拦截）。"""

import asyncio
from pathlib import Path
from typing import Any

import httpx2
import pytest
from openai import APIConnectionError, APIStatusError, APITimeoutError, AuthenticationError, InternalServerError

from arcreel_market_core.video_backend_contract import (
    ResumeExpiredError,
    VideoAudioMode,
    VideoCapabilities,
    VideoCapabilityError,
    VideoGenerationRequest,
)
from lib.backends.providers import PROVIDER_OPENAI
from lib.backends.video_backends.openai import OpenAIVideoBackend
from lib.billing.call_failure import CallErrorCode, classify_call_failure
from tests.factories import image_bytes
from tests.fakes import blocking_file_read_gate, bounded_poll_clock, captured_provider_job_ids
from tests.http_capture import (
    HttpMockRouter,
    capture_http,
    only_request,
    request_form_fields,
    request_form_files,
)
from tests.unit.lib.backends.write_cancel_gate import GatedWritePath, WriteGate, cancel_during_write

_BASE = "https://relay-a.example.com/v1"
_RELAY_B = "https://relay-b.example.com/v1"
_LEGAL_SORA_SIZES = frozenset({"720x1280", "1280x720", "1080x1920", "1920x1080"})


def _video_json(
    video_id: str = "vid_123",
    status: str = "completed",
    *,
    seconds: str | None = "8",
    error: Any = None,
    model: str = "sora-2",
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": video_id,
        "object": "video",
        "model": model,
        "status": status,
        "progress": 100 if status == "completed" else 0,
        "size": "720x1280",
        "created_at": 1,
    }
    if seconds is not None:
        body["seconds"] = seconds
    if error is not None:
        body["error"] = error
    return body


def _backend(model: str = "sora-2", *, base_url: str = _BASE, api_key: str = "test-key") -> OpenAIVideoBackend:
    return OpenAIVideoBackend(api_key=api_key, model=model, base_url=base_url)


def _wire_completed(
    router: HttpMockRouter,
    *,
    base_url: str = _BASE,
    video_id: str = "vid_123",
    seconds: str | None = "8",
    data: bytes = b"fake-video-data",
):
    create = router.post(f"{base_url}/videos").respond(200, json=_video_json(video_id, "queued", seconds=seconds))
    retrieve = router.get(f"{base_url}/videos/{video_id}").respond(
        200, json=_video_json(video_id, "completed", seconds=seconds)
    )
    content = router.get(f"{base_url}/videos/{video_id}/content").respond(200, content=data)
    return create, retrieve, content


async def _capture_submitted_size(model: str, tmp_path: Path, **req_kwargs: Any) -> str:
    with capture_http() as router, bounded_poll_clock():
        create, _, _ = _wire_completed(router, seconds="4")
        await _backend(model).generate(
            VideoGenerationRequest(prompt="x", output_path=tmp_path / "o.mp4", duration_seconds=4, **req_kwargs)
        )
    return request_form_fields(only_request(create))["size"]


class TestValidationBeforeSubmit:
    @pytest.mark.parametrize(
        ("field", "code"),
        [
            ("end_image", "video_last_frame_unsupported"),
            ("reference_audio_files", "video_reference_audio_unsupported"),
            ("generate_audio", "video_audio_switch_not_supported"),
        ],
    )
    async def test_unsendable_input_rejected_before_submit(self, tmp_path: Path, field: str, code: str):
        source = tmp_path / "input.bin"
        source.write_bytes(image_bytes())
        value = False if field == "generate_audio" else [source] if field == "reference_audio_files" else source

        with capture_http() as router:
            with pytest.raises(VideoCapabilityError) as exc:
                await _backend().generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", **{field: value})
                )
            assert router.calls.call_count == 0
        assert exc.value.code == code

    @pytest.mark.parametrize(
        ("kind", "code"),
        [
            ("missing_start", "video_start_image_unreadable"),
            ("missing_ref", "video_reference_images_unreadable"),
            ("two_inputs", "video_reference_images_exceeded"),
        ],
    )
    async def test_unusable_image_inputs_rejected_before_submit(self, tmp_path: Path, kind: str, code: str):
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

        with capture_http() as router:
            with pytest.raises(VideoCapabilityError) as exc:
                await _backend().generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", **inputs))
            assert router.calls.call_count == 0
        assert exc.value.code == code

    async def test_silent_reference_route_override_allows_muted_request(self, tmp_path: Path):
        ref = tmp_path / "ref.png"
        ref.write_bytes(image_bytes())
        caps = VideoCapabilities(
            max_reference_images=1,
            audio_track=VideoAudioMode.ALWAYS_ON,
            reference_route_audio_track=VideoAudioMode.ALWAYS_OFF,
        )

        with capture_http() as router, bounded_poll_clock():
            create, _, _ = _wire_completed(router)
            result = await _backend().generate(
                VideoGenerationRequest(
                    prompt="p",
                    output_path=tmp_path / "o.mp4",
                    reference_images=[ref],
                    generate_audio=False,
                    video_capabilities=caps,
                )
            )
            assert create.call_count == 1
        assert result.video_path == tmp_path / "o.mp4"


class TestOutboundWireAndGeneration:
    async def test_text_to_video(self, tmp_path: Path):
        video_data = b"mp4-video-content"
        output_path = tmp_path / "output.mp4"

        with capture_http() as router, bounded_poll_clock():
            create, retrieve, content = _wire_completed(router, seconds="8", data=video_data)
            result = await _backend().generate(
                VideoGenerationRequest(
                    prompt="A cat walking in the park",
                    output_path=output_path,
                    aspect_ratio="9:16",
                    resolution="720p",
                    duration_seconds=8,
                )
            )

        assert result.provider == PROVIDER_OPENAI
        assert result.model == "sora-2"
        assert result.duration_seconds == 8
        assert result.video_path == output_path
        assert result.task_id == "vid_123"
        assert output_path.read_bytes() == video_data

        req = only_request(create)
        assert req.headers["Authorization"] == "Bearer test-key"
        fields = request_form_fields(req)
        assert fields["prompt"] == "A cat walking in the park"
        assert fields["model"] == "sora-2"
        assert fields["seconds"] == "8"
        assert fields["size"] == "720x1280"
        assert request_form_files(req) == []
        assert retrieve.call_count == 1
        assert content.call_count == 1

    async def test_image_to_video_uploads_multipart_and_offloads_file_read(self, tmp_path: Path, monkeypatch):
        start_image = tmp_path / "start.png"
        raw = image_bytes()
        start_image.write_bytes(raw)
        output_path = tmp_path / "output.mp4"

        with capture_http() as router, bounded_poll_clock():
            create, _, _ = _wire_completed(router, seconds="4")
            request = VideoGenerationRequest(
                prompt="Animate this",
                output_path=output_path,
                start_image=start_image,
                duration_seconds=4,
            )
            with blocking_file_read_gate(monkeypatch, start_image) as gate:
                task = asyncio.create_task(_backend().generate(request))
                await gate.wait_until_read_started()
                gate.release()
                result = await task
                gate.assert_read_was_offloaded()

        assert result.duration_seconds == 4
        files = request_form_files(only_request(create))
        assert files == [("input_reference", "start.png", "image/png", raw)]

    @pytest.mark.parametrize("seconds", [3, 4, 6, 8, 12, 20])
    async def test_duration_passthrough(self, tmp_path: Path, seconds: int):
        with capture_http() as router, bounded_poll_clock():
            create, _, _ = _wire_completed(router, seconds=str(seconds))
            await _backend().generate(
                VideoGenerationRequest(prompt="test", output_path=tmp_path / "out.mp4", duration_seconds=seconds)
            )
        assert request_form_fields(only_request(create))["seconds"] == str(seconds)

    async def test_video_seconds_none_falls_back_to_requested_duration(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            _wire_completed(router, seconds=None)
            result = await _backend().generate(
                VideoGenerationRequest(prompt="test", output_path=tmp_path / "out.mp4", duration_seconds=6)
            )
        assert result.duration_seconds == 6


class TestSizeResolution:
    @pytest.mark.parametrize(
        ("model", "aspect", "resolution", "expected"),
        [
            ("sora-2", "9:16", None, "720x1280"),
            ("sora-2", "16:9", None, "1280x720"),
            ("sora-2", "9:16", "720p", "720x1280"),
            ("sora-2", "9:16", "1080p", "720x1280"),
            ("sora-2", "9:16", "4K", "720x1280"),
            ("sora-2", "9:16", "1080x1920", "720x1280"),
            ("sora-2-pro", "9:16", None, "720x1280"),
            ("sora-2-pro", "9:16", "720p", "720x1280"),
            ("sora-2-pro", "9:16", "1080p", "1080x1920"),
            ("sora-2-pro", "16:9", "1080p", "1920x1080"),
            ("sora-2-pro", "9:16", "4K", "1080x1920"),
            ("sora-2-pro", "9:16", "1000x1778", "1080x1920"),
        ],
    )
    async def test_size_snaps_to_legal_tier_by_model_and_aspect(
        self, tmp_path: Path, model: str, aspect: str, resolution: str | None, expected: str
    ):
        size = await _capture_submitted_size(model, tmp_path, aspect_ratio=aspect, resolution=resolution)
        assert size == expected
        assert size in _LEGAL_SORA_SIZES

    @pytest.mark.parametrize("aspect", ["9:16", "16:9", "1:1", "4:3", "21:9"])
    async def test_any_aspect_ratio_emits_legal_sora_size(self, tmp_path: Path, aspect: str):
        size = await _capture_submitted_size("sora-2", tmp_path, aspect_ratio=aspect, resolution=None)
        assert size in _LEGAL_SORA_SIZES
        assert size not in {"1024x1792", "1792x1024"}

    async def test_1080p_follows_catalog_entry_resolutions_over_model_name(self, tmp_path: Path, monkeypatch):
        from lib.catalog import query as catalog
        from tests.catalog_support import catalog_of, install_catalog, with_entry_facts

        entry = next(e for e in catalog.factory_snapshot().entries if e.maker == "openai" and e.name == "sora-2")
        data = catalog_of((entry,), {"openai": ("openai/sora-2",)})
        install_catalog(monkeypatch, with_entry_facts(data, "openai", "sora-2", resolutions=("720p", "1080p")))

        size = await _capture_submitted_size("sora-2", tmp_path, aspect_ratio="9:16", resolution="1080p")
        assert size == "1080x1920"


class TestPollingStatusesAndErrors:
    async def test_polls_until_completed_for_nonstandard_statuses(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            router.post(f"{_BASE}/videos").respond(200, json=_video_json("vid_123", "queued"))
            retrieve = router.get(f"{_BASE}/videos/vid_123").mock(
                side_effect=[
                    httpx2.Response(200, json=_video_json("vid_123", "NOT_START")),
                    httpx2.Response(200, json=_video_json("vid_123", "running")),
                    httpx2.Response(200, json=_video_json("vid_123", "in_progress")),
                    httpx2.Response(200, json=_video_json("vid_123", "completed", seconds="8")),
                ]
            )
            content = router.get(f"{_BASE}/videos/vid_123/content").respond(200, content=b"v")

            result = await _backend().generate(
                VideoGenerationRequest(prompt="test", output_path=tmp_path / "out.mp4", duration_seconds=8)
            )

        assert retrieve.call_count == 4
        assert content.call_count == 1
        assert result.video_path.read_bytes() == b"v"

    @pytest.mark.parametrize("proxy_status", ["completed", "succeeded", "success", "SUCCEEDED", "  succeeded  "])
    async def test_success_synonyms_finish_on_first_poll_and_download(self, tmp_path: Path, proxy_status: str):
        with capture_http() as router, bounded_poll_clock():
            router.post(f"{_BASE}/videos").respond(200, json=_video_json("vid_123", "queued"))
            retrieve = router.get(f"{_BASE}/videos/vid_123").respond(200, json=_video_json("vid_123", proxy_status))
            content = router.get(f"{_BASE}/videos/vid_123/content").respond(200, content=b"v")

            result = await _backend().generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8)
            )

        assert retrieve.call_count == 1
        assert content.call_count == 1
        assert result.video_path.read_bytes() == b"v"

    @pytest.mark.parametrize(
        "poll_statuses",
        [
            ["failed"],
            ["error"],
            ["fail"],
            ["FAILED"],
            ["canceled"],
            ["in_progress", "failed"],
        ],
    )
    async def test_failure_statuses_raise_immediately_without_download(self, tmp_path: Path, poll_statuses: list[str]):
        with capture_http() as router, bounded_poll_clock():
            router.post(f"{_BASE}/videos").respond(200, json=_video_json("vid_123", "queued"))
            responses = [
                httpx2.Response(
                    200,
                    json=_video_json(
                        "vid_123",
                        status,
                        error={"code": "moderation_blocked", "message": "upstream rejected"}
                        if idx == len(poll_statuses) - 1
                        else None,
                    ),
                )
                for idx, status in enumerate(poll_statuses)
            ]
            retrieve = router.get(f"{_BASE}/videos/vid_123").mock(side_effect=responses)
            content = router.get(f"{_BASE}/videos/vid_123/content")

            with pytest.raises(RuntimeError, match="Sora 视频生成失败: upstream rejected"):
                await _backend().generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8)
                )

        assert retrieve.call_count == len(poll_statuses)
        assert content.call_count == 0
        assert not (tmp_path / "out.mp4").exists()

    @pytest.mark.parametrize(
        ("error_payload", "expected"),
        [
            ({"code": "moderation_blocked", "message": "content policy"}, "content policy"),
            ({"code": 500, "message": "upstream down"}, "upstream down"),
            ({"code": "billing_hard_limit_reached"}, "billing_hard_limit_reached"),
            ({"code": 500}, "500"),
            ("boom", "boom"),
            (None, "unknown"),
            ({"detail": "internal"}, "unknown"),
        ],
    )
    async def test_provider_failure_reason_surfaces_in_error_message(
        self, tmp_path: Path, error_payload: Any, expected: str
    ):
        with capture_http() as router, bounded_poll_clock():
            router.post(f"{_BASE}/videos").respond(200, json=_video_json("vid_123", "queued"))
            router.get(f"{_BASE}/videos/vid_123").respond(
                200, json=_video_json("vid_123", "failed", error=error_payload)
            )
            with pytest.raises(RuntimeError) as ei:
                await _backend().generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8)
                )

        assert str(ei.value) == f"Sora 视频生成失败: {expected}"

    @pytest.mark.parametrize("status", ["expired", "EXPIRED"])
    async def test_expired_status_splits_generate_and_resume(self, tmp_path: Path, status: str):
        request = VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8)

        with capture_http() as router, bounded_poll_clock():
            router.post(f"{_BASE}/videos").respond(200, json=_video_json("vid_exp", "queued"))
            router.get(f"{_BASE}/videos/vid_exp").respond(200, json=_video_json("vid_exp", status))

            with pytest.raises(RuntimeError) as gen_ei:
                await _backend().generate(request)
            assert "expired" in str(gen_ei.value).lower()
            assert not isinstance(gen_ei.value, ResumeExpiredError)

            with pytest.raises(ResumeExpiredError) as res_ei:
                await _backend().resume_video("vid_exp", request)
            assert res_ei.value.job_id == "vid_exp"
            assert res_ei.value.provider == PROVIDER_OPENAI


class TestDownloadRetriesAndCancellation:
    async def test_content_download_retries_502_without_recreating(self, tmp_path: Path):
        output_path = tmp_path / "output.mp4"
        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_BASE}/videos").respond(200, json=_video_json("vid_123", "queued"))
            router.get(f"{_BASE}/videos/vid_123").respond(200, json=_video_json("vid_123", "completed", seconds="8"))
            content = router.get(f"{_BASE}/videos/vid_123/content").mock(
                side_effect=[
                    httpx2.Response(502, text="bad gateway"),
                    httpx2.Response(502, text="bad gateway"),
                    httpx2.Response(200, content=b"video-data"),
                ]
            )

            result = await _backend().generate(
                VideoGenerationRequest(prompt="test", output_path=output_path, duration_seconds=8)
            )

        assert result.video_path == output_path
        assert output_path.read_bytes() == b"video-data"
        assert create.call_count == 1
        assert content.call_count == 3

    async def test_content_download_exhausted_retries_raises_without_recreating(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_BASE}/videos").respond(200, json=_video_json("vid_123", "queued"))
            router.get(f"{_BASE}/videos/vid_123").respond(200, json=_video_json("vid_123", "completed", seconds="8"))
            router.get(f"{_BASE}/videos/vid_123/content").respond(
                502, json={"error": {"message": "Failed to resolve Vertex video URL"}}
            )

            with pytest.raises(RuntimeError, match="Failed to resolve Vertex video URL"):
                await _backend().generate(
                    VideoGenerationRequest(prompt="test", output_path=tmp_path / "output.mp4", duration_seconds=8)
                )

        assert create.call_count == 1

    async def test_content_download_401_fails_immediately(self, tmp_path: Path):
        output_path = tmp_path / "output.mp4"
        with capture_http() as router, bounded_poll_clock():
            router.post(f"{_BASE}/videos").respond(200, json=_video_json("vid_123", "queued"))
            router.get(f"{_BASE}/videos/vid_123").respond(200, json=_video_json("vid_123", "completed", seconds="8"))
            content = router.get(f"{_BASE}/videos/vid_123/content").respond(
                401, json={"error": {"message": "Invalid API key"}}
            )

            with pytest.raises(AuthenticationError):
                await _backend().generate(
                    VideoGenerationRequest(prompt="test", output_path=output_path, duration_seconds=8)
                )

        assert content.call_count == 1
        assert not output_path.exists()

    async def test_download_write_settles_through_cancellation(self, tmp_path: Path):
        gate = WriteGate()
        written = tmp_path / "out.mp4"
        output_path = GatedWritePath(written).attach(gate)

        with capture_http() as router, bounded_poll_clock():
            router.get(f"{_BASE}/videos/vid_existing").respond(200, json=_video_json("vid_existing", "completed"))
            router.get(f"{_BASE}/videos/vid_existing/content").respond(200, content=b"resumed-content")

            request = VideoGenerationRequest(
                prompt="resumed", output_path=output_path, aspect_ratio="9:16", duration_seconds=8
            )
            steps = await cancel_during_write(lambda: _backend().resume_video("vid_existing", request), gate)

        assert steps == ["follow-up"]
        assert written.read_bytes() == b"resumed-content"


class TestResumeAndSubmittedBaseUrlReplay:
    async def test_generate_persists_request_base_url(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            _wire_completed(router, video_id="vid-a", data=b"mp4")
            await _backend(base_url=f"{_BASE}/", api_key="k").generate(
                VideoGenerationRequest(
                    prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8, task_id="db-task-a"
                )
            )

        assert [(r["job_id"], r["base_url"]) for r in persisted] == [("vid-a", _BASE)]

    async def test_resume_polls_and_downloads_from_submitted_base_url_without_post(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_BASE}/videos")
            poll = router.get(f"{_BASE}/videos/vid-a").respond(200, json=_video_json("vid-a", "completed"))
            content = router.get(f"{_BASE}/videos/vid-a/content").respond(200, content=b"resumed")
            current = router.get(url__regex=r"^https://relay-b\.example\.com/").respond(
                404, json={"error": {"message": "not found"}}
            )

            result = await _backend(base_url=_RELAY_B, api_key="k").resume_video(
                "vid-a",
                VideoGenerationRequest(
                    prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8, submitted_base_url=_BASE
                ),
            )

            assert create.call_count == 0
            assert only_request(poll).headers["Authorization"] == "Bearer k"
            assert only_request(content).headers["Authorization"] == "Bearer k"
            assert current.call_count == 0

        assert result.task_id == "vid-a"
        assert (tmp_path / "out.mp4").read_bytes() == b"resumed"

    async def test_resume_404_raises_resume_expired(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            retrieve = router.get(f"{_BASE}/videos/vid_expired").respond(
                404, json={"error": {"message": "video not found"}}
            )
            with pytest.raises(ResumeExpiredError) as ei:
                await _backend().resume_video(
                    "vid_expired",
                    VideoGenerationRequest(prompt="x", output_path=tmp_path / "out.mp4", duration_seconds=8),
                )

        assert retrieve.call_count == 1
        assert ei.value.job_id == "vid_expired"
        assert ei.value.provider == PROVIDER_OPENAI

    @pytest.mark.parametrize("message", ["file not found in storage", "session expired but task is fine"])
    async def test_resume_non_404_with_not_found_or_expired_text_is_not_classified_as_expired(
        self, tmp_path: Path, message: str
    ):
        with capture_http() as router, bounded_poll_clock():
            router.get(f"{_BASE}/videos/vid_live").respond(400, json={"error": {"message": message}})
            with pytest.raises(APIStatusError) as ei:
                await _backend().resume_video(
                    "vid_live",
                    VideoGenerationRequest(prompt="x", output_path=tmp_path / "out.mp4", duration_seconds=8),
                )

        assert not isinstance(ei.value, ResumeExpiredError)
        assert ei.value.status_code == 400


class TestOpenAISubmitRetryBoundary:
    async def test_retryable_submit_exhausts_single_layer_budget_without_sdk_stacking(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_BASE}/videos").respond(503, text="unavailable")
            with pytest.raises(InternalServerError):
                await _backend().generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8)
                )
        assert create.call_count == 3

    async def test_transport_timeout_retries_single_layer_and_classifies_timeout(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_BASE}/videos").mock(side_effect=httpx2.ReadTimeout("read timed out"))
            with pytest.raises((APITimeoutError, APIConnectionError)) as ei:
                await _backend().generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8)
                )
        assert create.call_count == 3
        assert classify_call_failure(ei.value).error_code == CallErrorCode.TIMEOUT

    async def test_deterministic_4xx_sends_single_post(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_BASE}/videos").respond(400, json={"error": {"message": "rejected"}})
            with pytest.raises(APIStatusError) as ei:
                await _backend().generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8)
                )
        assert create.call_count == 1
        assert ei.value.status_code == 400

    async def test_poll_retries_gateway_and_read_timeout_without_recreating(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            create = router.post(f"{_BASE}/videos").respond(200, json=_video_json("vid-poll", "queued"))
            retrieve = router.get(f"{_BASE}/videos/vid-poll").mock(
                side_effect=[
                    httpx2.Response(502, text="bad gateway"),
                    httpx2.ReadTimeout("poll timeout"),
                    httpx2.Response(200, json=_video_json("vid-poll", "completed")),
                ]
            )
            router.get(f"{_BASE}/videos/vid-poll/content").respond(200, content=b"mp4")

            result = await _backend().generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", duration_seconds=8)
            )

        assert create.call_count == 1
        assert retrieve.call_count == 3
        assert result.task_id == "vid-poll"
