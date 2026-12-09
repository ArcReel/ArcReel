"""GeminiVideoBackend / VertexVideoBackend 契约测试（真实 google-genai SDK + capture_http()）。"""

import asyncio
import base64
import importlib
import io
import json
import os
import ssl
import threading
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any

import httpx2
import pytest
from google.genai import errors as genai_errors

from arcreel_catalog_core import BuiltinProviderListing, BuiltinProviderModel, CatalogData, CatalogEntry
from arcreel_catalog_core.model import DurationConstraints, Meter, PriceRow, PriceTable, VideoFacts
from arcreel_market_core.video_backend_contract import (
    ResumeExpiredError,
    VideoCapabilityError,
    VideoGenerationRequest,
    VideoGenerationResult,
)
from lib.backends.backend_assembly.specs import builtin_video_capabilities_for_model
from lib.backends.gemini_shared import GEMINI_DEFAULT_VIDEO_MODEL, gemini_http_options
from lib.backends.video_backends import gemini as gemini_video_module
from lib.backends.video_backends.gemini import GeminiVideoBackend, VertexVideoBackend
from lib.billing.call_failure import CallErrorCode, classify_call_failure
from lib.billing.catalog_pricing import price_builtin_call
from lib.billing.metering import Priced
from lib.config.resolver import constrain_durations
from tests.catalog_support import install_catalog
from tests.factories import image_bytes
from tests.fakes import bounded_poll_clock, captured_provider_job_ids, captured_vertex_credentials
from tests.http_capture import PathPrefixRewrite, capture_http, only_request, request_json
from tests.unit.lib.backends.write_cancel_gate import GatedWritePath, WriteGate, cancel_during_write

_RELAY = "https://relay-a.example.com"
_MODEL = GEMINI_DEFAULT_VIDEO_MODEL
_SUBMIT_URL = f"{_RELAY}/v1beta/models/{_MODEL}:predictLongRunning"
_DOWNLOAD_URI = f"{_RELAY}/v1beta/files/vid1:download?alt=media"
_OP_NAME = f"models/{_MODEL}/operations/op-1"
_VERTEX_MODEL = "veo-3.1-fast-generate-001"
_VERTEX_SUBMIT = (
    f"https://aiplatform.googleapis.com/v1beta1/projects/test-project/locations/global/"
    f"publishers/google/models/{_VERTEX_MODEL}:predictLongRunning"
)
_VERTEX_OP = f"projects/test-project/locations/global/publishers/google/models/{_VERTEX_MODEL}/operations/op-v1"
_VERTEX_FETCH_OP = (
    f"https://aiplatform.googleapis.com/v1beta1/projects/test-project/locations/global/"
    f"publishers/google/models/{_VERTEX_MODEL}:fetchPredictOperation"
)


@pytest.fixture(autouse=True)
def _isolate_host_google_mtls_env(monkeypatch, tmp_path):
    monkeypatch.delenv("GOOGLE_API_USE_CLIENT_CERTIFICATE", raising=False)
    monkeypatch.delenv("CLOUDSDK_CONTEXT_AWARE_USE_CLIENT_CERTIFICATE", raising=False)
    monkeypatch.delenv("GOOGLE_API_CERTIFICATE_CONFIG", raising=False)
    monkeypatch.delenv("CLOUDSDK_CONTEXT_AWARE_CERTIFICATE_CONFIG_FILE_PATH", raising=False)
    monkeypatch.setenv("CLOUDSDK_CONFIG", str(tmp_path / "empty-gcloud"))


class _RecordingRateLimiter:
    def __init__(self) -> None:
        self.acquired: list[str] = []

    def acquire(self, model: str) -> None:
        self.acquired.append(model)

    async def acquire_async(self, model: str) -> None:
        self.acquired.append(model)


class _FakeUrlResponse(io.BytesIO):
    def __init__(self, body: bytes, *, content_length: int | None = None) -> None:
        super().__init__(body)
        length = len(body) if content_length is None else content_length
        self.headers = Message()
        self.headers["Content-Length"] = str(length)


def _aistudio(
    *,
    video_model: str = _MODEL,
    base_url: str = _RELAY,
    rate_limiter: _RecordingRateLimiter | None = None,
    transport_layer: Any = None,
) -> GeminiVideoBackend:
    return GeminiVideoBackend(
        api_key="test-key",
        base_url=base_url,
        video_model=video_model,
        rate_limiter=rate_limiter or _RecordingRateLimiter(),
        transport_layer=transport_layer or PathPrefixRewrite("/", "/"),
    )


def _done_aistudio_op(op_name: str = _OP_NAME, *, uri: str = _DOWNLOAD_URI) -> dict[str, Any]:
    return {
        "name": op_name,
        "done": True,
        "response": {"generateVideoResponse": {"generatedSamples": [{"video": {"uri": uri}}]}},
    }


def _done_vertex_op(
    *,
    video_bytes: bytes | None = b"fake-video-bytes",
    uri: str | None = None,
    op_name: str = _VERTEX_OP,
) -> dict[str, Any]:
    video: dict[str, Any] = {"mimeType": "video/mp4"}
    if video_bytes is not None:
        video["bytesBase64Encoded"] = base64.b64encode(video_bytes).decode()
    if uri is not None:
        video["gcsUri"] = uri
    return {"name": op_name, "done": True, "response": {"videos": [video]}}


def _vertex_backend(tmp_path: Path, *, video_model: str = _VERTEX_MODEL, rate_limiter: Any = None):
    creds_file = tmp_path / "vertex_credentials.json"
    creds_file.write_text(json.dumps({"project_id": "test-project"}), encoding="utf-8")
    return VertexVideoBackend(
        backend_type="vertex",
        credentials_path=str(creds_file),
        video_model=video_model,
        rate_limiter=rate_limiter or _RecordingRateLimiter(),
        transport_layer=PathPrefixRewrite("/", "/"),
    )


def _configure_vertex_creds(load) -> None:
    load.return_value.token = "vertex-token"
    load.return_value.valid = True
    load.return_value.quota_project_id = None


class TestPropertiesAndHttpOptions:
    def test_aistudio_name_and_capabilities(self):
        b = _aistudio()
        assert b.name == "gemini-aistudio"
        assert b.model == GEMINI_DEFAULT_VIDEO_MODEL
        assert b.video_capabilities.last_frame is True
        assert b.video_capabilities.max_reference_images is None

    def test_vertex_auto_enabled_workload_mtls_preserves_sdk_client_cert_discovery(self, monkeypatch, tmp_path):
        cert_config = tmp_path / "certificate_config.json"
        cert_config.write_text('{"cert_configs": {"workload": {"cert_path": "/tmp/cert.pem"}}}')
        monkeypatch.delenv("GOOGLE_API_USE_CLIENT_CERTIFICATE", raising=False)
        monkeypatch.setenv("GOOGLE_API_CERTIFICATE_CONFIG", str(cert_config))

        vertex_options = gemini_http_options(
            "https://aiplatform.googleapis.com/", None, api_version="v1beta1", vertexai=True
        )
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
        assert client_args is not None
        assert async_client_args is not None
        assert isinstance(client_args["verify"], ssl.SSLContext)
        assert isinstance(async_client_args["verify"], ssl.SSLContext)
        assert client_args["verify"] is not async_client_args["verify"]


class TestValidationBeforeSubmit:
    @pytest.mark.parametrize(
        ("field", "expected_code"),
        [
            ("reference_audio_files", "video_reference_audio_unsupported"),
            ("generate_audio", "video_audio_switch_not_supported"),
            ("start_image", "video_start_image_unreadable"),
        ],
    )
    async def test_invalid_inputs_rejected_before_submit(self, tmp_path: Path, field: str, expected_code: str):
        audio = tmp_path / "voice.mp3"
        audio.write_bytes(b"ID3")
        value: Any = (
            [audio] if field == "reference_audio_files" else False if field == "generate_audio" else tmp_path / "m.png"
        )
        with capture_http() as router:
            with pytest.raises(VideoCapabilityError) as exc:
                await _aistudio().generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "o.mp4", **{field: value})
                )
            assert router.calls.call_count == 0
        assert exc.value.code == expected_code


class TestAiStudioGenerateAndWire:
    async def test_text_to_video_happy_path_and_rate_limiter(self, tmp_path: Path):
        limiter = _RecordingRateLimiter()
        output = tmp_path / "out.mp4"

        with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
            submit = router.post(_SUBMIT_URL).respond(200, json=_done_aistudio_op())
            router.get(_DOWNLOAD_URI).respond(200, content=b"aistudio-bytes")

            result = await _aistudio(rate_limiter=limiter).generate(
                VideoGenerationRequest(prompt="a cat walking", output_path=output, duration_seconds=8, task_id="t-1")
            )

        body = request_json(only_request(submit))
        assert body["instances"] == [{"prompt": "a cat walking"}]
        assert "negativePrompt" not in body["parameters"]
        assert "resolution" not in body["parameters"]
        assert body["parameters"]["durationSeconds"] == 8
        assert limiter.acquired == [_MODEL]
        assert isinstance(result, VideoGenerationResult)
        assert result.provider == "gemini"
        assert result.model == _MODEL
        assert result.video_uri == _DOWNLOAD_URI
        assert result.video_path == output
        assert result.duration_seconds == 8
        assert result.generate_audio is True
        assert output.read_bytes() == b"aistudio-bytes"
        assert not output.with_name("out.mp4.part").exists()
        assert [(r["job_id"], r["base_url"]) for r in persisted] == [(_OP_NAME, f"{_RELAY}/")]

    async def test_first_last_frames_and_reference_images_wire_encoding(self, tmp_path: Path):
        first = tmp_path / "first.png"
        first.write_bytes(image_bytes())
        last = tmp_path / "last.jpg"
        last.write_bytes(image_bytes(fmt="JPEG"))

        with capture_http() as router:
            submit = router.post(_SUBMIT_URL).respond(200, json=_done_aistudio_op())
            router.get(_DOWNLOAD_URI).respond(200, content=b"mp4")
            await _aistudio().generate(
                VideoGenerationRequest(
                    prompt="transition",
                    start_image=first,
                    end_image=last,
                    output_path=tmp_path / "out.mp4",
                    resolution="1080p",
                    duration_seconds=6,
                )
            )

        body = request_json(only_request(submit))
        assert body["parameters"]["resolution"] == "1080p"
        assert body["parameters"]["durationSeconds"] == 6
        assert body["instances"] == [
            {
                "prompt": "transition",
                "image": {"bytesBase64Encoded": base64.b64encode(first.read_bytes()).decode(), "mimeType": "image/png"},
                "lastFrame": {
                    "bytesBase64Encoded": base64.b64encode(last.read_bytes()).decode(),
                    "mimeType": "image/jpeg",
                },
            }
        ]

    @pytest.mark.parametrize(("resolution", "seconds"), [("1080p", 4), ("4k", 4), (None, 15)])
    async def test_duration_and_reference_images_passed_through_unclamped(
        self, tmp_path: Path, resolution: str | None, seconds: int
    ):
        ref = tmp_path / "ref.png"
        ref.write_bytes(image_bytes())

        with capture_http() as router:
            submit = router.post(_SUBMIT_URL).respond(200, json=_done_aistudio_op())
            router.get(_DOWNLOAD_URI).respond(200, content=b"mp4")
            await _aistudio().generate(
                VideoGenerationRequest(
                    prompt="x",
                    output_path=tmp_path / "o.mp4",
                    duration_seconds=seconds,
                    resolution=resolution,
                    reference_images=[ref],
                )
            )

        payload = request_json(only_request(submit))
        assert payload["parameters"]["durationSeconds"] == seconds
        if resolution is None:
            assert "resolution" not in payload["parameters"]
        else:
            assert payload["parameters"]["resolution"] == resolution
        assert payload["instances"][0]["referenceImages"] == [
            {
                "image": {"bytesBase64Encoded": base64.b64encode(ref.read_bytes()).decode(), "mimeType": "image/png"},
                "referenceType": "ASSET",
            }
        ]

    async def test_polls_until_done(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            router.post(_SUBMIT_URL).respond(200, json={"name": _OP_NAME, "done": False})
            poll = router.get(f"{_RELAY}/v1beta/{_OP_NAME}").respond(200, json=_done_aistudio_op())
            router.get(_DOWNLOAD_URI).respond(200, content=b"polled")
            result = await _aistudio().generate(
                VideoGenerationRequest(prompt="sunset", output_path=tmp_path / "out.mp4")
            )

        assert poll.call_count == 1
        assert result.video_path.read_bytes() == b"polled"

    @pytest.mark.parametrize(
        ("response_body", "match"),
        [
            (
                {"name": _OP_NAME, "done": True, "response": {"generateVideoResponse": {"generatedSamples": []}}},
                "空结果",
            ),
            (
                {"name": _OP_NAME, "done": True, "error": {"code": 13, "message": "Something went wrong"}},
                "视频生成失败",
            ),
        ],
    )
    async def test_empty_or_errored_operation_raises(self, tmp_path: Path, response_body: dict, match: str):
        with capture_http() as router:
            router.post(_SUBMIT_URL).respond(200, json=response_body)
            with pytest.raises(RuntimeError, match=match):
                await _aistudio().generate(VideoGenerationRequest(prompt="test", output_path=tmp_path / "out.mp4"))


def _exception_chain(exc: BaseException) -> list[BaseException]:
    chain: list[BaseException] = []
    cur: BaseException | None = exc
    while cur is not None and cur not in chain:
        chain.append(cur)
        cur = cur.__cause__ or cur.__context__
    return chain


class TestDownloadAtomicityAndBudget:
    @pytest.mark.parametrize("existing", [None, b"previous-video"])
    async def test_aistudio_download_failure_leaves_no_partial_and_preserves_existing(
        self, tmp_path: Path, existing: bytes | None
    ):
        output = tmp_path / "video.mp4"
        if existing is not None:
            output.write_bytes(existing)

        yielded: list[bytes] = []

        class _BrokenStream(httpx2.SyncByteStream):
            def __iter__(self):
                yielded.append(b"partial")
                yield b"partial"
                raise httpx2.RemoteProtocolError("download interrupted")

        with capture_http() as router, bounded_poll_clock():
            router.post(_SUBMIT_URL).respond(200, json=_done_aistudio_op())
            router.get(_DOWNLOAD_URI).mock(
                side_effect=lambda req: httpx2.Response(200, stream=_BrokenStream(), request=req)
            )
            with pytest.raises((httpx2.RemoteProtocolError, RuntimeError)) as ei:
                await _aistudio().generate(VideoGenerationRequest(prompt="p", output_path=output))

        assert yielded
        assert all(chunk == b"partial" for chunk in yielded)
        assert any(
            isinstance(err, httpx2.RemoteProtocolError) and "download interrupted" in str(err)
            for err in _exception_chain(ei.value)
        )
        assert sorted(os.listdir(tmp_path)) == ([] if existing is None else [output.name])
        if existing is not None:
            assert output.read_bytes() == existing

    async def test_slow_aistudio_download_ends_within_artifact_budget(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        output = tmp_path / "video.mp4"
        now = 100.0
        chunks_yielded = 0

        class _SlowStream(httpx2.SyncByteStream):
            def __iter__(self):
                nonlocal now, chunks_yielded
                chunk = b"x" * (1024 * 1024)
                for _ in range(200):
                    chunks_yielded += 1
                    yield chunk
                    now += 0.5

        monkeypatch.setattr(gemini_video_module, "ARTIFACT_DOWNLOAD_MAX_WAIT_SECONDS", 0.3)
        monkeypatch.setattr(gemini_video_module.time, "monotonic", lambda: now)
        with capture_http() as router, bounded_poll_clock():
            router.post(_SUBMIT_URL).respond(200, json=_done_aistudio_op())
            router.get(_DOWNLOAD_URI).mock(
                side_effect=lambda req: httpx2.Response(200, stream=_SlowStream(), request=req)
            )
            with pytest.raises(TimeoutError):
                await _aistudio().generate(VideoGenerationRequest(prompt="p", output_path=output))

        assert 1 <= chunks_yielded < 10
        assert os.listdir(tmp_path) == []

    async def test_cancelled_aistudio_download_settles_write_before_propagating(self, tmp_path: Path):
        output = tmp_path / "video.mp4"
        started = threading.Event()
        release = threading.Event()

        class _GatedStream(httpx2.SyncByteStream):
            def __iter__(self):
                started.set()
                release.wait()
                yield b"aistudio-bytes"

        with capture_http() as router:
            router.post(_SUBMIT_URL).respond(200, json=_done_aistudio_op())
            router.get(_DOWNLOAD_URI).mock(
                side_effect=lambda req: httpx2.Response(200, stream=_GatedStream(), request=req)
            )
            task = asyncio.create_task(_aistudio().generate(VideoGenerationRequest(prompt="p", output_path=output)))
            try:
                assert await asyncio.to_thread(started.wait, 2)
                task.cancel()
                await asyncio.sleep(0)
                assert not task.done()
            finally:
                release.set()
                results = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=2)

        assert isinstance(results[0], asyncio.CancelledError)
        assert output.read_bytes() == b"aistudio-bytes"
        assert os.listdir(tmp_path) == [output.name]


class TestVertexGenerateDownloadAndPricing:
    @pytest.mark.parametrize("generate_audio", [True, False])
    async def test_vertex_4k_request_passes_resolution_and_audio_switch_and_meters(
        self, tmp_path: Path, generate_audio: bool
    ):
        with captured_vertex_credentials() as load, capture_http() as router:
            _configure_vertex_creds(load)
            submit = router.post(_VERTEX_SUBMIT).respond(200, json=_done_vertex_op())
            backend = _vertex_backend(tmp_path)
            req = VideoGenerationRequest(
                prompt="p",
                output_path=tmp_path / "out.mp4",
                aspect_ratio="16:9",
                duration_seconds=8,
                resolution="4k",
                generate_audio=generate_audio,
            )
            assert VertexVideoBackend.metered_usage(_VERTEX_MODEL, req).dimensions["audio"] is generate_audio
            result = await backend.generate(req)

        body = request_json(only_request(submit))
        assert body["instances"] == [{"prompt": "p"}]
        assert body["parameters"] == {
            "aspectRatio": "16:9",
            "durationSeconds": 8,
            "resolution": "4k",
            "generateAudio": generate_audio,
        }
        assert result.generate_audio is generate_audio
        assert result.video_path.read_bytes() == b"fake-video-bytes"
        assert VertexVideoBackend.metered_usage(_VERTEX_MODEL, req, result).dimensions["audio"] is generate_audio

    async def test_vertex_inline_video_settles_through_cancellation(self, tmp_path: Path):
        gate = WriteGate()
        output = tmp_path / "video.mp4"
        with captured_vertex_credentials() as load, capture_http() as router:
            _configure_vertex_creds(load)
            router.post(_VERTEX_SUBMIT).respond(200, json=_done_vertex_op(video_bytes=b"vertex-inline"))
            backend = _vertex_backend(tmp_path)
            request = VideoGenerationRequest(prompt="p", output_path=GatedWritePath(output).attach(gate))
            steps = await cancel_during_write(lambda: backend.generate(request), gate)

        assert steps == ["follow-up"]
        assert output.read_bytes() == b"vertex-inline"
        assert [name for name in os.listdir(tmp_path) if not name.endswith(".json")] == ["video.mp4"]

    @pytest.mark.parametrize("existing", [None, b"previous-video"])
    async def test_vertex_uri_download_and_truncation_safety(
        self, tmp_path: Path, existing: bytes | None, monkeypatch: pytest.MonkeyPatch
    ):
        output = tmp_path / "video.mp4"
        if existing is not None:
            output.write_bytes(existing)

        urlopen_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

        def fake_urlopen(*args: object, **kwargs: object) -> _FakeUrlResponse:
            urlopen_calls.append((args, kwargs))
            return _FakeUrlResponse(b"partial", content_length=1024)

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        with captured_vertex_credentials() as load, capture_http() as router, bounded_poll_clock():
            _configure_vertex_creds(load)
            router.post(_VERTEX_SUBMIT).respond(
                200, json=_done_vertex_op(video_bytes=None, uri="https://example.com/video.mp4")
            )
            backend = _vertex_backend(tmp_path)
            with pytest.raises(RuntimeError) as ei:
                await backend.generate(VideoGenerationRequest(prompt="p", output_path=output))

        assert urlopen_calls
        assert any(isinstance(err, urllib.error.ContentTooShortError) for err in _exception_chain(ei.value))

        if existing is None:
            assert not output.exists()
        else:
            assert output.read_bytes() == existing
        assert not output.with_name("video.mp4.part").exists()

    async def test_vertex_uri_download_happy_path_and_artifact_404_propagates(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        import lib.backends.video_backends.gemini as gemini_mod

        video_uri = "https://storage.googleapis.com/bucket/video.mp4"
        output = tmp_path / "video.mp4"
        calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

        def fake_urlopen(*args: object, **kwargs: object) -> _FakeUrlResponse:
            calls.append((args, kwargs))
            return _FakeUrlResponse(b"uri-video")

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        monkeypatch.setattr(gemini_mod, "ARTIFACT_DOWNLOAD_MAX_WAIT_SECONDS", 5.0)
        with captured_vertex_credentials() as load, capture_http() as router:
            _configure_vertex_creds(load)
            router.post(_VERTEX_SUBMIT).respond(200, json=_done_vertex_op(video_bytes=None, uri=video_uri))
            await _vertex_backend(tmp_path).generate(VideoGenerationRequest(prompt="p", output_path=output))

        assert output.read_bytes() == b"uri-video"
        assert calls[0][0] == (video_uri,)
        assert 0 < float(calls[0][1]["timeout"]) <= 5.0

        # Expired download budget must fail before opening a network connection.
        expired_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
        out_expired = tmp_path / "expired.mp4"
        monkeypatch.setattr(
            urllib.request,
            "urlopen",
            lambda *args, **kwargs: expired_calls.append((args, kwargs)) or _FakeUrlResponse(b"late"),
        )
        monkeypatch.setattr(gemini_mod, "ARTIFACT_DOWNLOAD_MAX_WAIT_SECONDS", 0.0)
        with captured_vertex_credentials() as load, capture_http() as router, bounded_poll_clock():
            _configure_vertex_creds(load)
            router.post(_VERTEX_SUBMIT).respond(200, json=_done_vertex_op(video_bytes=None, uri=video_uri))
            with pytest.raises(TimeoutError):
                await _vertex_backend(tmp_path).generate(VideoGenerationRequest(prompt="p", output_path=out_expired))
        assert expired_calls == []
        assert not out_expired.exists()

        monkeypatch.setattr(gemini_mod, "ARTIFACT_DOWNLOAD_MAX_WAIT_SECONDS", 60.0)
        not_found = urllib.error.HTTPError(video_uri, 404, "Not Found", Message(), None)
        out2 = tmp_path / "out2.mp4"

        def fail_urlopen(*_args: object, **_kwargs: object):
            raise not_found

        monkeypatch.setattr(urllib.request, "urlopen", fail_urlopen)
        with captured_vertex_credentials() as load, capture_http() as router:
            _configure_vertex_creds(load)
            router.post(_VERTEX_FETCH_OP).respond(200, json=_done_vertex_op(video_bytes=None, uri=video_uri))
            with pytest.raises(urllib.error.HTTPError) as ei:
                await _vertex_backend(tmp_path).resume_video(
                    _VERTEX_OP, VideoGenerationRequest(prompt="x", output_path=out2)
                )
        assert ei.value is not_found
        assert not out2.exists()

    async def test_vertex_missing_video_payload_raises(self, tmp_path: Path):
        with captured_vertex_credentials() as load, capture_http() as router:
            _configure_vertex_creds(load)
            router.post(_VERTEX_SUBMIT).respond(
                200, json={"name": _VERTEX_OP, "done": True, "response": {"videos": [{}]}}
            )
            with pytest.raises(RuntimeError, match="无法获取视频数据"):
                await _vertex_backend(tmp_path).generate(
                    VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4")
                )

    def test_vertex_veo31_fast_4k_catalog_constraints_and_pricing(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        entry = CatalogEntry(
            maker="google",
            name=_VERTEX_MODEL,
            media_type="video",
            display_name="Veo 3.1 Fast",
            facts=VideoFacts(
                durations=(4, 6, 8),
                resolutions=("720p", "1080p", "4k"),
                duration_constraints=DurationConstraints(
                    by_resolution={"1080p": (8,), "4k": (8,)}, with_reference_images=(8,)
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
        install_catalog(
            monkeypatch,
            CatalogData(
                dataset_version="2026-11-28T00:00:00Z",
                entries=(entry,),
                builtin_providers={
                    "gemini-vertex": BuiltinProviderListing(
                        models=(
                            BuiltinProviderModel(
                                api_model_name=_VERTEX_MODEL,
                                entry=f"google/{_VERTEX_MODEL}",
                                endpoint="gemini-vertex-video",
                            ),
                        )
                    )
                },
            ),
        )
        assert constrain_durations("gemini-vertex", _VERTEX_MODEL, [4, 6, 8], resolution="4k") == [8]
        assert constrain_durations("gemini-vertex", _VERTEX_MODEL, [4, 6, 8], resolution="720p") == [4, 6, 8]
        assert builtin_video_capabilities_for_model("gemini-vertex", _VERTEX_MODEL).audio_track == "controllable"
        for resolution, audio, seconds, expected_usd in [
            ("4k", True, 8, 2.4),
            ("4k", False, 8, 2.0),
            ("1080p", True, 8, 0.96),
            ("720p", False, 4, 0.32),
        ]:
            usage = VertexVideoBackend.metered_usage(
                _VERTEX_MODEL,
                VideoGenerationRequest(
                    prompt="p",
                    output_path=tmp_path / "out.mp4",
                    duration_seconds=seconds,
                    resolution=resolution,
                    generate_audio=audio,
                ),
            )
            cost = price_builtin_call(
                provider="gemini-vertex",
                model=_VERTEX_MODEL,
                media_type="video",
                requests=(usage,),
                provider_multiplier=1.0,
            )
            assert isinstance(cost, Priced)
            assert cost.currency == "USD"
            assert cost.amount == pytest.approx(expected_usd)


class TestResumeAndBaseUrlReplay:
    async def test_resume_initial_get_retries_503_and_bills_audio_on_aistudio(self, tmp_path: Path):
        request = VideoGenerationRequest(prompt="x", output_path=tmp_path / "out.mp4", generate_audio=False)
        with capture_http() as router, bounded_poll_clock():
            poll = router.get(f"{_RELAY}/v1beta/{_OP_NAME}").mock(
                side_effect=[
                    httpx2.Response(503, json={"error": {"code": 503, "message": "busy", "status": "UNAVAILABLE"}}),
                    httpx2.Response(200, json=_done_aistudio_op()),
                ]
            )
            router.get(_DOWNLOAD_URI).respond(200, content=b"aistudio-bytes")
            result = await _aistudio().resume_video(_OP_NAME, request)

        assert poll.call_count == 2
        assert result.video_path.read_bytes() == b"aistudio-bytes"
        assert result.generate_audio is True
        assert GeminiVideoBackend.metered_usage(_MODEL, request, result).dimensions["audio"] is True

    @pytest.mark.parametrize(
        ("pending_polls", "message"),
        [
            (0, "Operation not found"),
            (1, "Operation not found"),
            (1, "Operation projects/5001/operations/4290 not found"),
        ],
    )
    async def test_initial_and_mid_poll_404_classified_as_resume_expired_without_retry(
        self, tmp_path: Path, pending_polls: int, message: str
    ):
        not_found = httpx2.Response(404, json={"error": {"code": 404, "message": message, "status": "NOT_FOUND"}})
        side_effect = [httpx2.Response(200, json={"name": _OP_NAME, "done": False})] * pending_polls + [not_found]
        with capture_http() as router, bounded_poll_clock():
            poll = router.get(f"{_RELAY}/v1beta/{_OP_NAME}").mock(side_effect=side_effect)
            with pytest.raises(ResumeExpiredError) as ei:
                await _aistudio().resume_video(
                    _OP_NAME, VideoGenerationRequest(prompt="x", output_path=tmp_path / "o.mp4")
                )
        assert poll.call_count == pending_polls + 1
        assert ei.value.job_id == _OP_NAME
        assert ei.value.provider == "gemini"

    async def test_non_404_query_error_and_operation_error_and_artifact_404_not_classified_as_expired(
        self, tmp_path: Path
    ):
        req = VideoGenerationRequest(prompt="x", output_path=tmp_path / "out.mp4")

        with capture_http() as router:
            router.get(f"{_RELAY}/v1beta/{_OP_NAME}").respond(
                400, json={"error": {"code": 400, "message": "operation not found", "status": "INVALID_ARGUMENT"}}
            )
            with pytest.raises(genai_errors.ClientError) as ei:
                await _aistudio().resume_video(_OP_NAME, req)
        assert not isinstance(ei.value, ResumeExpiredError)
        assert ei.value.code == 400

        with capture_http() as router:
            router.get(f"{_RELAY}/v1beta/{_OP_NAME}").respond(
                200,
                json={
                    "name": _OP_NAME,
                    "done": True,
                    "error": {"code": 5, "message": "Requested entity was not found."},
                },
            )
            with pytest.raises(RuntimeError, match="视频生成失败") as op_ei:
                await _aistudio().resume_video(_OP_NAME, req)
        assert not isinstance(op_ei.value, ResumeExpiredError)

        with capture_http() as router:
            router.get(f"{_RELAY}/v1beta/{_OP_NAME}").respond(200, json=_done_aistudio_op())
            router.get(_DOWNLOAD_URI).respond(404, json={"error": {"code": 404, "message": "File not found"}})
            with pytest.raises(genai_errors.ClientError) as dl_ei:
                await _aistudio().resume_video(_OP_NAME, req)
        assert not isinstance(dl_ei.value, ResumeExpiredError)
        assert dl_ei.value.code == 404

    async def test_resume_replays_submitted_base_url_and_closes_transport_layer(self, tmp_path: Path):
        layer = PathPrefixRewrite("/", "/")
        backend = GeminiVideoBackend(api_key="k", base_url="https://relay-b.example.com", transport_layer=layer)
        request = VideoGenerationRequest(
            prompt="p", output_path=tmp_path / "out.mp4", submitted_base_url="https://relay-a.example.com"
        )
        with capture_http() as router:
            poll = router.get(f"{_RELAY}/v1beta/{_OP_NAME}").respond(200, json=_done_aistudio_op())
            router.get(_DOWNLOAD_URI).respond(200, content=b"from-relay-a")
            result = await backend.resume_video(_OP_NAME, request)

        assert poll.call_count == 1
        assert result.video_path.read_bytes() == b"from-relay-a"
        assert layer.seen
        assert all(url.startswith("https://relay-a.example.com/") for url in layer.seen)
        assert layer.closed == 2


class TestGeminiSubmitRetryBoundary:
    async def test_retryable_submit_exhausts_single_layer_budget_without_sdk_stacking(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            create = router.post(_SUBMIT_URL).respond(503, json={"error": {"code": 503, "message": "unavailable"}})
            with pytest.raises(genai_errors.ServerError):
                await _aistudio().generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4"))
        assert create.call_count == 3

    async def test_transport_timeout_retries_single_layer_and_classifies_timeout(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            create = router.post(_SUBMIT_URL).mock(side_effect=httpx2.ReadTimeout("read timed out"))
            with pytest.raises(httpx2.ReadTimeout) as ei:
                await _aistudio().generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4"))
        assert create.call_count == 3
        assert classify_call_failure(ei.value).error_code == CallErrorCode.TIMEOUT

    async def test_deterministic_4xx_sends_single_post(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            create = router.post(_SUBMIT_URL).respond(400, json={"error": {"code": 400, "message": "rejected"}})
            with pytest.raises(genai_errors.ClientError) as ei:
                await _aistudio().generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4"))
        assert create.call_count == 1
        assert ei.value.code == 400

    async def test_poll_retries_transient_errors_without_recreating_and_propagates_4xx(self, tmp_path: Path):
        with capture_http() as router, bounded_poll_clock():
            create = router.post(_SUBMIT_URL).respond(200, json={"name": _OP_NAME, "done": False})
            poll = router.get(f"{_RELAY}/v1beta/{_OP_NAME}").mock(
                side_effect=[
                    httpx2.Response(502, json={"error": {"code": 502, "message": "bad gateway"}}),
                    httpx2.ReadTimeout("poll timeout"),
                    httpx2.Response(200, json=_done_aistudio_op()),
                ]
            )
            router.get(_DOWNLOAD_URI).respond(200, content=b"veo-bytes")
            result = await _aistudio().generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4"))
        assert create.call_count == 1
        assert poll.call_count == 3
        assert result.video_path.read_bytes() == b"veo-bytes"

        with capture_http() as router, bounded_poll_clock():
            create2 = router.post(_SUBMIT_URL).respond(200, json={"name": _OP_NAME, "done": False})
            poll2 = router.get(f"{_RELAY}/v1beta/{_OP_NAME}").respond(
                400, json={"error": {"code": 400, "message": "bad request"}}
            )
            with pytest.raises(genai_errors.ClientError):
                await _aistudio().generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "out2.mp4"))
        assert create2.call_count == 1
        assert poll2.call_count == 1

    async def test_default_aiohttp_transport_disables_sdk_implicit_retry_on_server_disconnect(self, tmp_path: Path):
        aiohttp_mod = importlib.import_module("aiohttp")
        calls = 0

        class _FakeAiohttpSession:
            async def request(self, *args, **kwargs):
                nonlocal calls
                calls += 1
                raise aiohttp_mod.ServerDisconnectedError("server closed connection")

        backend = GeminiVideoBackend(api_key="test-key", base_url=_RELAY, rate_limiter=_RecordingRateLimiter())
        backend._client._api_client._http_options.aiohttp_client = _FakeAiohttpSession()
        try:
            with bounded_poll_clock(), pytest.raises(aiohttp_mod.ServerDisconnectedError):
                await backend.generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4"))
        finally:
            backend._client.close()

        assert calls == 3
