"""测试 GeminiVideoBackend 对 resolution 与 duration 的透传。"""

import base64

import pytest
from google.genai.errors import ClientError

from arcreel_market_core.video_backend_contract import VideoGenerationRequest
from lib.backends.gemini_shared import aclose_gemini_client
from lib.backends.video_backends.gemini import GeminiVideoBackend
from tests.factories import image_bytes
from tests.http_capture import PathPrefixRewrite, capture_http, only_request, request_json

_MODEL = "veo-3.1-lite-generate-preview"
_SUBMIT = f"https://veo.example/v1beta/models/{_MODEL}:predictLongRunning"


async def _sent_payload(request):
    backend = GeminiVideoBackend(
        api_key="test-key",
        base_url="https://veo.example",
        video_model=_MODEL,
        transport_layer=PathPrefixRewrite("/", "/"),
    )
    try:
        with capture_http() as router:
            route = router.post(_SUBMIT).respond(400, json={"error": {"message": "invalid"}})
            with pytest.raises(ClientError):
                await backend.generate(request)
        return request_json(only_request(route))
    finally:
        await aclose_gemini_client(backend._client)


@pytest.mark.asyncio
async def test_resolution_none_not_in_config(tmp_path):
    req = VideoGenerationRequest(
        prompt="x",
        output_path=tmp_path / "o.mp4",
        aspect_ratio="9:16",
        duration_seconds=8,
        resolution=None,
    )
    parameters = (await _sent_payload(req))["parameters"]
    assert "resolution" not in parameters


@pytest.mark.asyncio
async def test_resolution_string_passed_through(tmp_path):
    req = VideoGenerationRequest(
        prompt="x",
        output_path=tmp_path / "o.mp4",
        aspect_ratio="9:16",
        duration_seconds=8,
        resolution="1080p",
    )
    parameters = (await _sent_payload(req))["parameters"]
    assert parameters["resolution"] == "1080p"


@pytest.mark.parametrize("seconds", [3, 4, 5, 6, 7, 8, 10, 12, 15])
@pytest.mark.asyncio
async def test_duration_passthrough(tmp_path, seconds):
    """durationSeconds 按整数原值发送。"""
    req = VideoGenerationRequest(
        prompt="x",
        output_path=tmp_path / "o.mp4",
        aspect_ratio="9:16",
        duration_seconds=seconds,
    )
    parameters = (await _sent_payload(req))["parameters"]
    assert parameters["durationSeconds"] == seconds


def _frame(tmp_path, name="frame.png"):
    p = tmp_path / name
    p.write_bytes(image_bytes())
    return p


@pytest.mark.parametrize("resolution", ["1080p", "4k"])
@pytest.mark.asyncio
async def test_generate_passes_constrained_duration_through(tmp_path, resolution):
    """参考图与高分辨率下的非 8 秒请求也原样下发，超出范围由上游拒绝。"""
    req = VideoGenerationRequest(
        prompt="x",
        output_path=tmp_path / "o.mp4",
        duration_seconds=4,
        resolution=resolution,
        reference_images=[_frame(tmp_path, "ref.png")],
    )
    payload = await _sent_payload(req)
    assert payload["parameters"]["durationSeconds"] == 4
    assert payload["instances"][0]["referenceImages"] == [
        {
            "image": {
                "bytesBase64Encoded": base64.b64encode((tmp_path / "ref.png").read_bytes()).decode(),
                "mimeType": "image/png",
            },
            "referenceType": "ASSET",
        }
    ]


async def test_first_and_last_frames_use_aistudio_image_fields(tmp_path):
    first = _frame(tmp_path, "first.png")
    last = tmp_path / "last.jpg"
    last.write_bytes(image_bytes(fmt="JPEG"))
    payload = await _sent_payload(
        VideoGenerationRequest(
            prompt="transition",
            start_image=first,
            end_image=last,
            output_path=tmp_path / "out.mp4",
        )
    )
    assert payload["instances"] == [
        {
            "prompt": "transition",
            "image": {"bytesBase64Encoded": base64.b64encode(first.read_bytes()).decode(), "mimeType": "image/png"},
            "lastFrame": {"bytesBase64Encoded": base64.b64encode(last.read_bytes()).decode(), "mimeType": "image/jpeg"},
        }
    ]
