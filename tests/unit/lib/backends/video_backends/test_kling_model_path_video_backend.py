"""KlingModelPathVideoBackend 契约测试（capture_http() 传输层拦截，公开边界验证）。"""

import base64
import json
import logging
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

import httpx2
import pytest

from arcreel_catalog_core import CatalogEntry, VideoFacts
from arcreel_market_core.video_backend_contract import (
    ResumeExpiredError,
    VideoAudioMode,
    VideoCapabilityError,
    VideoGenerationRequest,
    VideoGenerationResult,
)
from lib.backends.endpoint_prefill import infer_builtin_endpoint, infer_endpoint, request_profile_endpoint_for_name
from lib.backends.providers import PROVIDER_KLING
from lib.backends.video_backends.kling_model_path import KlingModelPathVideoBackend
from lib.backends.video_backends.registry import (
    create_backend,
    effective_generate_audio_for_model,
    metered_usage_for_model,
    video_capabilities_for_model,
)
from lib.db.models.custom_provider import CustomProvider
from lib.generation.task_failure import parse_failure, render_failure
from lib.generation.task_failure_encoding import encode_task_failure_message
from lib.i18n import SUPPORTED_LOCALES
from lib.i18n import _ as translate_message
from tests.catalog_support import catalog_of, install_catalog
from tests.custom_backend_support import create_custom_backend
from tests.factories import image_bytes, make_display_names
from tests.fakes import bounded_poll_clock, captured_provider_job_ids
from tests.http_capture import capture_http, only_request, request_json

_BASE = "https://api-beijing.klingai.com"
_DOWNLOAD_URL = "https://cdn.test/final.mp4"
_ENDPOINT = "kling-video-model-path"
_PREVIEW = "kling-4.5-preview"
_EARLIER_MODELS = ("kling-4.0", "kling-4.0-flash", "kling-3.0-turbo")


def _entry(model: str = _PREVIEW, resolutions: tuple[str, ...] | None = None) -> CatalogEntry:
    if resolutions is None:
        resolutions = {
            _PREVIEW: ("480p", "1080p"),
            "kling-4.0": ("1080p", "720p", "4k"),
            "kling-4.0-flash": ("720p",),
            "kling-3.0-turbo": ("720p", "1080p"),
        }[model]
    return CatalogEntry(
        maker="kling",
        name=model,
        media_type="video",
        display_name=model,
        facts=VideoFacts(
            resolutions=resolutions,
            max_reference_images=9 if model == _PREVIEW else 0,
            last_frame=model in (_PREVIEW, "kling-4.0"),
        ),
    )


def _submitted(task_id: str = "893605946402811985") -> httpx2.Response:
    return httpx2.Response(
        200, json={"code": 0, "message": "SUCCEED", "request_id": "r", "data": {"id": task_id, "status": "submitted"}}
    )


def _task(status: str, *, task_id: str = "893605946402811985", message: str = "", **extra) -> httpx2.Response:
    task: dict[str, Any] = {"id": task_id, "status": status, "message": message, **extra}
    return httpx2.Response(200, json={"code": 0, "message": "SUCCEED", "request_id": "r", "data": [task]})


def _succeeded(*, output_duration: str | None = None, task_id: str = "893605946402811985") -> httpx2.Response:
    extra: dict[str, Any] = {
        "outputs": [
            {"type": "video", "id": "v1", "url": _DOWNLOAD_URL, "watermark_url": "https://cdn.test/wm.mp4"},
        ]
    }
    if output_duration is not None:
        extra["usage"] = {"input_duration": "0", "output_duration": output_duration}
    return _task("succeeded", task_id=task_id, **extra)


def _backend(model: str = "kling-4.0", **kwargs: Any) -> KlingModelPathVideoBackend:
    return KlingModelPathVideoBackend(api_key="static-key", model=model, **kwargs)


def _request(tmp_path: Path, **overrides: Any) -> VideoGenerationRequest:
    kwargs: dict[str, Any] = {
        "prompt": "a girl on the train",
        "output_path": tmp_path / "out.mp4",
        "duration_seconds": 12,
        "aspect_ratio": "21:9",
        "resolution": "1080p",
    }
    kwargs.update(overrides)
    return VideoGenerationRequest(**kwargs)


def _frame(tmp_path: Path, name: str) -> Path:
    path = tmp_path / name
    path.write_bytes(image_bytes(sum(name.encode())))
    return path


async def _submit_wire(
    backend: KlingModelPathVideoBackend, request: VideoGenerationRequest, *, expected_base: str = _BASE
) -> tuple[str, dict[str, Any], VideoGenerationResult]:
    with capture_http() as router, bounded_poll_clock():
        submit = router.post(url__regex=rf"^{expected_base.replace('.', r'\.')}/(text|image)-to-video/").mock(
            return_value=_submitted()
        )
        router.get(f"{expected_base}/tasks").mock(return_value=_succeeded())
        router.get(_DOWNLOAD_URL).mock(return_value=httpx2.Response(200, content=b"mp4"))
        result = await backend.generate(request)
    req = only_request(submit)
    return str(req.url).removeprefix(f"{expected_base}/"), request_json(req), result


class TestConstructionAndCapabilities:
    @pytest.mark.parametrize(
        ("configured", "expected_base"),
        [
            (None, _BASE),
            ("https://api-beijing.klingai.com/v1", _BASE),
            ("https://relay.test/v1/", "https://relay.test"),
            ("relay.test", "https://relay.test"),
            ("https://relay.test/kling", "https://relay.test/kling"),
        ],
    )
    async def test_base_url_normalization_at_http_boundary(
        self, tmp_path: Path, configured: str | None, expected_base: str
    ):
        path, _, _ = await _submit_wire(_backend(base_url=configured), _request(tmp_path), expected_base=expected_base)
        assert path == "text-to-video/kling-4.0"

    def test_jwt_auth_rejected_with_i18n_error_and_invalid_auth_modes(self):
        with pytest.raises(VideoCapabilityError) as caught:
            KlingModelPathVideoBackend(auth_mode="jwt", access_key="ak", secret_key="sk", model="kling-4.0-flash")
        assert caught.value.code == "video_kling_api_key_required"
        assert caught.value.params == {"model": "kling-4.0-flash"}

        stored = encode_task_failure_message(caught.value)
        assert parse_failure(stored) == ("video_kling_api_key_required", {"model": "kling-4.0-flash"})
        messages = [
            render_failure(stored, partial(translate_message, locale=locale), make_display_names(locale))
            for locale in SUPPORTED_LOCALES
        ]
        assert len(set(messages)) == len(SUPPORTED_LOCALES)
        for message in messages:
            assert "kling-4.0-flash" in message
            assert "video_kling_api_key_required" not in message

        with pytest.raises(ValueError, match="auth_mode"):
            KlingModelPathVideoBackend(auth_mode="oauth", api_key="static-key")
        with pytest.raises(ValueError, match="API Key"):
            KlingModelPathVideoBackend(api_key=None)

    @pytest.mark.parametrize("model", [*_EARLIER_MODELS, _PREVIEW])
    def test_prefill_model_path_for_builtin_and_custom_providers(self, model: str):
        assert request_profile_endpoint_for_name(PROVIDER_KLING, model) == _ENDPOINT
        assert infer_builtin_endpoint(PROVIDER_KLING, "video", model) == _ENDPOINT
        assert infer_endpoint(f"relay/{model.upper()}", "openai", "video") == _ENDPOINT

    def test_registered_capabilities_and_factory(self):
        caps = video_capabilities_for_model(_ENDPOINT, _PREVIEW)
        assert (caps.text_to_video, caps.first_frame, caps.last_frame, caps.max_reference_images) == (
            True,
            True,
            True,
            9,
        )
        assert caps.audio_track is VideoAudioMode.ALWAYS_ON
        assert effective_generate_audio_for_model(_ENDPOINT, "kling-3.0-turbo") is True

        backend = create_backend(_ENDPOINT, auth_mode="bearer", api_key="k", model="kling-4.0-flash")
        assert isinstance(backend, KlingModelPathVideoBackend)
        assert (backend.name, backend.model) == (PROVIDER_KLING, "kling-4.0-flash")


class TestWirePayloadAndValidation:
    @pytest.mark.parametrize("model", _EARLIER_MODELS)
    async def test_catalog_models_without_references(self, tmp_path: Path, model: str, monkeypatch):
        entry = _entry(model)
        install_catalog(monkeypatch, catalog_of((entry,), {}))
        backend = _backend(model)
        request = _request(tmp_path, resolution=None)
        path, payload, _ = await _submit_wire(backend, request)
        assert path == f"text-to-video/{model}"
        assert payload == {
            "prompt": request.prompt,
            "settings": {"resolution": "720p", "duration": 12, "aspect_ratio": "21:9"},
        }
        assert backend.metered_usage(model, request).dimensions["resolution"] == "720p"
        first = _frame(tmp_path, "first.png")
        path, payload, _ = await _submit_wire(backend, replace(request, start_image=first))
        assert path == f"image-to-video/{model}"
        assert payload["settings"] == {"resolution": "720p", "duration": 12}
        assert [item["type"] for item in payload["contents"]] == ["prompt", "first_frame"]
        assert backend.video_capabilities.max_reference_images == 0
        with capture_http() as router, pytest.raises(VideoCapabilityError) as caught:
            await backend.generate(replace(request, reference_images=[first]))
        assert caught.value.code == "video_reference_images_unsupported"
        assert router.calls.call_count == 0

    @pytest.mark.parametrize(
        ("entry", "requested", "expected"),
        [
            (_entry(), None, "1080p"),
            (_entry(resolutions=()), None, "1080p"),
            (_entry(resolutions=("1080p", "480p")), " ", "1080p"),
            (_entry(resolutions=("480p",)), None, "480p"),
            (_entry(), " 480P ", "480p"),
            (None, None, "1080p"),
        ],
    )
    async def test_preview_resolution_matches_estimate_and_settlement(
        self, tmp_path: Path, entry: CatalogEntry | None, requested: str | None, expected: str
    ):
        backend = _backend(_PREVIEW).with_catalog_entry(entry)
        request = _request(tmp_path, resolution=requested)
        estimate = metered_usage_for_model(_ENDPOINT, _PREVIEW, request, entry=entry)
        path, payload, result = await _submit_wire(backend, request)
        assert path == f"text-to-video/{_PREVIEW}"
        assert payload == {
            "prompt": request.prompt,
            "settings": {"resolution": expected, "duration": 12, "aspect_ratio": "21:9"},
        }
        settled = backend.metered_usage(_PREVIEW, request, result, entry=entry)
        assert estimate.dimensions["resolution"] == settled.dimensions["resolution"] == expected

    def test_metering_distinguishes_catalog_lookup_from_explicit_no_entry(self, tmp_path: Path, monkeypatch):
        install_catalog(monkeypatch, catalog_of((_entry(resolutions=("480p",)),), {}))
        request = _request(tmp_path, resolution=None)
        usage = KlingModelPathVideoBackend.metered_usage
        assert usage(_PREVIEW, request).dimensions["resolution"] == "480p"
        assert usage(_PREVIEW, request, entry=None).dimensions["resolution"] == "1080p"
        assert usage("relay:KLING-4.5-PREVIEW", request, entry=None).dimensions["resolution"] == "1080p"

    @pytest.mark.parametrize("model", ["kling-4.0", _PREVIEW])
    async def test_image_to_video_contents_and_log_redaction(self, tmp_path: Path, caplog, model: str):
        first, last = _frame(tmp_path, "first.png"), _frame(tmp_path, "last.png")
        backend = _backend(model).with_catalog_entry(_entry(model))
        with caplog.at_level(logging.INFO, logger="lib.backends.video_backends.kling_model_path"):
            path, payload, _ = await _submit_wire(backend, _request(tmp_path, start_image=first, end_image=last))

        assert path == f"image-to-video/{model}"
        assert [c["type"] for c in payload["contents"]] == ["prompt", "first_frame", "last_frame"]
        assert payload["contents"][0]["text"] == "a girl on the train"
        frames = [item["url"] for item in payload["contents"][1:]]
        assert [base64.b64decode(url, validate=True) for url in frames] == [first.read_bytes(), last.read_bytes()]
        assert payload["settings"] == {"resolution": "1080p", "duration": 12}

        log_text = "\n".join(r.getMessage() for r in caplog.records)
        assert path in log_text
        assert "a girl on the train" not in log_text
        assert all(url not in log_text for url in frames)

    @pytest.mark.parametrize("count", range(1, 10))
    async def test_inline_reference_images_in_order(self, tmp_path: Path, count: int, caplog):
        refs = [_frame(tmp_path, f"ref-{i}.png") for i in range(count)]
        backend = _backend(_PREVIEW).with_catalog_entry(_entry()).with_prefer_image_url(False)
        request = _request(tmp_path, reference_images=refs, resolution=None)
        with caplog.at_level(logging.INFO, logger="lib.backends.video_backends.kling_model_path"):
            path, payload, result = await _submit_wire(backend, request)
        assert path == f"image-to-video/{_PREVIEW}"
        assert payload["settings"] == {"resolution": "1080p", "duration": 12, "aspect_ratio": "21:9"}
        assert payload["contents"][0] == {"type": "prompt", "text": request.prompt}
        images = payload["contents"][1:]
        assert [item["type"] for item in images] == ["refer_image"] * count
        assert [base64.b64decode(item["url"]) for item in images] == [p.read_bytes() for p in refs]
        assert all(item["url"] not in caplog.text for item in images)
        for completion in (None, result):
            usage = backend.metered_usage(_PREVIEW, request, completion, entry=backend.catalog_entry)
            assert usage.quantities["input_images"] == count
            assert usage.dimensions["reference_to_video"] is True

    async def test_inline_read_error_precedes_last_frame_capability_error(self, tmp_path: Path):
        backend = _backend("kling-4.0-flash").with_catalog_entry(_entry("kling-4.0-flash"))
        request = _request(tmp_path, start_image=_frame(tmp_path, "first.png"), end_image=tmp_path / "missing.png")
        with pytest.raises(VideoCapabilityError) as caught:
            await backend.generate(request)
        assert caught.value.code == "video_end_image_unreadable"

    @pytest.mark.parametrize("prefer_image_url", [False, True])
    @pytest.mark.parametrize(
        ("overrides_kind", "expected_code"),
        [
            ("narrowed_last_frame", "video_last_frame_unsupported"),
            ("mute", "video_audio_switch_not_supported"),
            ("audio", "video_reference_audio_unsupported"),
            ("end_only", "video_end_image_requires_start_image"),
        ],
    )
    async def test_unsendable_inputs_refused_before_submit(
        self, tmp_path: Path, overrides_kind: str, expected_code: str, prefer_image_url: bool
    ):
        overrides: dict[str, Any] = {}
        model = "kling-4.0"
        if overrides_kind == "narrowed_last_frame":
            model = "kling-4.0-flash"
            overrides = {
                "start_image": _frame(tmp_path, "first.png"),
                "end_image": _frame(tmp_path, "last.png"),
                "video_capabilities": replace(
                    KlingModelPathVideoBackend.video_capabilities_for_model(model), last_frame=False
                ),
            }
        elif overrides_kind == "mute":
            overrides = {"generate_audio": False}
        elif overrides_kind == "audio":
            overrides = {"reference_audio_files": [Path("voice.wav")]}
        elif overrides_kind == "end_only":
            overrides = {"end_image": _frame(tmp_path, "end.png")}

        with capture_http() as router:
            with pytest.raises(VideoCapabilityError) as caught:
                await _backend(model).with_prefer_image_url(prefer_image_url).generate(_request(tmp_path, **overrides))
            assert router.calls.call_count == 0
        assert caught.value.code == expected_code


class TestGenerateMeteringAndResume:
    @pytest.mark.parametrize(("output_duration", "expected_seconds"), [("10", 10), (None, 12)])
    async def test_submit_poll_download_and_settle_on_billed_duration(
        self, tmp_path: Path, output_duration: str | None, expected_seconds: int
    ):
        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            submit = router.post(f"{_BASE}/text-to-video/kling-4.0").mock(return_value=_submitted("task-9"))
            poll = router.get(f"{_BASE}/tasks").mock(
                side_effect=[
                    _task("processing", task_id="task-9"),
                    _succeeded(task_id="task-9", output_duration=output_duration),
                ]
            )
            router.get(_DOWNLOAD_URL).mock(return_value=httpx2.Response(200, content=b"mp4-bytes"))

            request = _request(tmp_path, task_id="local-1")
            result = await _backend().generate(request)

            sent = only_request(submit)
            assert sent.headers["Authorization"] == "Bearer static-key"
            assert request_json(sent)["settings"]["duration"] == 12
            assert poll.call_count == 2
            assert dict(poll.calls[0].request.url.params) == {"task_ids": "task-9"}

        assert result.video_path.read_bytes() == b"mp4-bytes"
        assert (result.task_id, result.video_uri, result.duration_seconds, result.generate_audio) == (
            "task-9",
            _DOWNLOAD_URL,
            expected_seconds,
            True,
        )
        assert [(r["job_id"], r["base_url"]) for r in persisted] == [("tasks:task-9", _BASE)]

        est = metered_usage_for_model(_ENDPOINT, "kling-4.0", request)
        assert est.quantities["output_seconds"] == 12
        assert est.dimensions["resolution"] == "1080p"
        assert (
            KlingModelPathVideoBackend.metered_usage("kling-4.0-flash", _request(tmp_path, resolution=None)).dimensions[
                "resolution"
            ]
            == "720p"
        )
        settled = KlingModelPathVideoBackend.metered_usage("kling-4.0", request, result)
        assert settled.quantities["output_seconds"] == expected_seconds
        assert settled.dimensions["audio"] is True

    async def test_failed_task_and_error_envelope_raise_without_download(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            router.post(f"{_BASE}/text-to-video/kling-4.0").mock(return_value=_submitted())
            router.get(f"{_BASE}/tasks").mock(return_value=_task("failed", message="content rejected"))
            download = router.get(_DOWNLOAD_URL)
            with pytest.raises(RuntimeError, match="content rejected"):
                await _backend().generate(_request(tmp_path))
            assert download.call_count == 0

        with capture_http() as router:
            router.post(f"{_BASE}/text-to-video/kling-4.0").respond(
                200, json={"code": 1201, "message": "invalid duration", "data": None}
            )
            with pytest.raises(RuntimeError, match="invalid duration"):
                await _backend().generate(_request(tmp_path))

    @pytest.mark.parametrize("model", ["kling-4.0", _PREVIEW])
    async def test_resume_polls_without_resubmission(self, tmp_path: Path, model: str):
        with capture_http() as router:
            submit = router.post(url__regex=rf"^{_BASE}/(text|image)-to-video/")
            poll = router.get(f"{_BASE}/tasks").mock(return_value=_succeeded(task_id="task-r"))
            router.get(_DOWNLOAD_URL).mock(return_value=httpx2.Response(200, content=b"resumed"))
            result = await _backend(model).resume_video("tasks:task-r", _request(tmp_path))
            assert result.model == model
            assert submit.call_count == 0
            assert dict(only_request(poll).url.params) == {"task_ids": "task-r"}
        assert result.task_id == "task-r"
        assert result.generate_audio is True
        assert result.video_path.read_bytes() == b"resumed"

    async def test_resume_replays_base_url_and_handles_404_and_foreign_job_ids(self, tmp_path: Path):
        for foreign in ("text2video:task-1:1", "image2video:task-1", "bare-task-id", "tasks:"):
            with capture_http() as router:
                with pytest.raises(ValueError, match="不是由本调用端点提交的"):
                    await _backend().resume_video(foreign, _request(tmp_path))
                assert router.calls.call_count == 0

        with capture_http() as router, bounded_poll_clock():
            poll_404 = router.get(f"{_BASE}/tasks").respond(404, json={"code": 1203, "message": "task not found"})
            with pytest.raises(ResumeExpiredError) as caught:
                await _backend().resume_video("tasks:task-gone", _request(tmp_path))
        assert poll_404.call_count == 1
        assert caught.value.job_id == "tasks:task-gone"
        assert caught.value.provider == PROVIDER_KLING

        with capture_http() as router:
            submitted = router.get("https://relay-a.test/tasks").mock(return_value=_succeeded(task_id="task-r"))
            current = router.get(url__regex=r"^https://relay-b\.test/")
            router.get(_DOWNLOAD_URL).respond(200, content=b"")
            await _backend(base_url="https://relay-b.test").resume_video(
                "tasks:task-r", _request(tmp_path, submitted_base_url="https://relay-a.test")
            )
            assert only_request(submitted).headers["Authorization"] == "Bearer static-key"
            assert current.call_count == 0


def _custom_provider(base_url: str) -> CustomProvider:
    return CustomProvider(
        id=42, display_name="Kling Relay", discovery_format="openai", base_url=base_url, api_key="sk-relay"
    )


class TestCustomProvider:
    async def test_relay_base_url_and_path_overrides(self, tmp_path: Path):
        backend = create_custom_backend(
            provider=_custom_provider("https://relay.test/v1"), model_id="kling-4.0", endpoint=_ENDPOINT
        )
        with capture_http() as router:
            submit = router.post("https://relay.test/text-to-video/kling-4.0").mock(return_value=_submitted())
            router.get("https://relay.test/tasks").mock(return_value=_succeeded())
            router.get(_DOWNLOAD_URL).respond(200, content=b"")
            await backend.generate(_request(tmp_path))
            assert only_request(submit).headers["Authorization"] == "Bearer sk-relay"

        override_backend = create_custom_backend(
            provider=_custom_provider("https://relay.test/kling"),
            model_id="kling-4.0",
            endpoint=_ENDPOINT,
            path_overrides={"submit_text2video": "/v2/t2v/{{ model }}", "poll": "/v2/tasks"},
        )
        with capture_http() as router:
            submit2 = router.post("https://relay.test/kling/v2/t2v/kling-4.0").mock(return_value=_submitted("t-1"))
            poll2 = router.get("https://relay.test/kling/v2/tasks").mock(return_value=_succeeded(task_id="t-1"))
            router.get(_DOWNLOAD_URL).respond(200, content=b"")
            await override_backend.generate(_request(tmp_path))
            assert json.loads(only_request(submit2).content)["prompt"] == "a girl on the train"
            assert dict(only_request(poll2).url.params) == {"task_ids": "t-1"}
