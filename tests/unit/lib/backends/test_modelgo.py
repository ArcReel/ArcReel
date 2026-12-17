"""Exercise the actual SDK/HTTP paths with a local transport capture."""

from functools import partial
from pathlib import Path

import httpx2
import pytest

from arcreel_market_core.video_backend_contract import VideoGenerationRequest
from lib.backends.audio_backends.base import AudioSynthesisRequest
from lib.backends.backend_assembly.loaded_config import LoadedConfig
from lib.backends.backend_assembly.specs import builtin_model_spec
from lib.backends.gemini_shared import create_gemini_client
from lib.backends.image_backends.base import ImageGenerationRequest, ReferenceImage
from lib.backends.text_backends.base import TextGenerationRequest
from lib.catalog.builtin_discovery import list_model_ids
from lib.config.registry import PROVIDER_REGISTRY
from lib.video_runtime.builtin import build_builtin_backend
from tests.factories import image_bytes
from tests.fakes import bounded_poll_clock
from tests.http_capture import capture_http, only_request

ROOT = "https://api.modelgo.ai"


def test_modelgo_discovery():
    with capture_http() as router:
        route = router.get(f"{ROOT}/v1/models").respond(json={"data": [{"id": "gpt-5.4"}]})
        assert list_model_ids("modelgo", {"api_key": "test-key"}) == ["gpt-5.4"]
        assert only_request(route).headers["authorization"] == "Bearer test-key"


class RequestCaptured(BaseException):
    """Stop at the transport without depending on SDK-specific response parsing."""


@pytest.mark.parametrize(
    ("media", "model", "path", "auth"),
    [
        ("text", "glm-5.3", "/v1/chat/completions", "authorization"),
        ("text", "gpt-5.4", "/v1/responses", "authorization"),
        ("text", "claude-sonnet-5.5", "/v1/messages", "x-api-key"),
        ("image", "gpt-image-2", "/v1/images/generations", "authorization"),
        ("image", "gpt-image-2", "/v1/images/edits", "authorization"),
        ("image", "doubao-seedream-5.0-flash", "/v1/images/generations", "authorization"),
        ("image", "gemini-3.1-flash-image", "/v1beta/models/gemini-3.1-flash-image:generateContent", "x-goog-api-key"),
        ("audio", "speech-2.8-hd", "/v1/t2a_v2", "authorization"),
        ("video", "doubao-seedance-2.0-mini", "/api/v3/contents/generations/tasks", "authorization"),
        ("video", "doubao-seedance-2.5", "/api/v3/contents/generations/tasks", "authorization"),
        ("video", "MiniMax-H3", "/minimax/v2/video_generation", "authorization"),
    ],
)
async def test_modelgo_requests(monkeypatch, tmp_path: Path, media: str, model: str, path: str, auth: str):
    spec = builtin_model_spec("modelgo", media, model)
    config = LoadedConfig({"api_key": "test-key"}, PROVIDER_REGISTRY["modelgo"], None)
    # Use the SDK's httpx2 transport for Gemini too, so capture_http sees the final wire request.
    client = None
    if spec.endpoint == "gemini-image":
        client = httpx2.AsyncClient()
        monkeypatch.setattr(
            "lib.backends.image_backends.gemini.create_gemini_client",
            partial(create_gemini_client, httpx_async_client=client),
        )
    backend = build_builtin_backend(spec, config, model)
    output = tmp_path / "out"
    refs = []
    if path.endswith("/edits"):
        ref = tmp_path / "ref.png"
        ref.write_bytes(image_bytes(3))
        refs.append(ReferenceImage(path=str(ref)))

    with capture_http() as router, bounded_poll_clock():
        if media == "video":
            data = {"task_id": "job"} if model == "MiniMax-H3" else {"id": "job"}
            router.post(ROOT + path).respond(json=data)
            router.get(ROOT + path + "/job").mock(side_effect=RequestCaptured())
        else:
            router.post(ROOT + path).mock(side_effect=RequestCaptured())
        if media == "text":
            call = backend.generate(TextGenerationRequest(prompt="test"))
        elif media == "audio":
            call = backend.synthesize(AudioSynthesisRequest(text="test", voice="male-qn-qingse", output_path=output))
        elif media == "image":
            call = backend.generate(ImageGenerationRequest(prompt="test", output_path=output, reference_images=refs))
        else:
            call = backend.generate(VideoGenerationRequest(prompt="test", duration_seconds=5, output_path=output))
        with pytest.raises(RequestCaptured):
            await call

    if client is not None:
        await client.aclose()
    expected = [("POST", ROOT + path)]
    if media == "video":
        expected.append(("GET", ROOT + path + "/job"))
    assert [(req.method, str(req.url)) for (req,) in router.calls] == expected
    for (request,) in router.calls:
        assert request.headers[auth] == ("Bearer test-key" if auth == "authorization" else "test-key")
