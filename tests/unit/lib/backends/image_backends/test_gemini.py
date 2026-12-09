"""Focused unit tests for GeminiImageBackend SDK wire format, errors, and cancellation safety."""

import base64
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2
import pytest
from PIL import Image as PILImage

from lib.backends.gemini_shared import RateLimiter
from lib.backends.image_backends.base import (
    ImageGenerationRequest,
    ImageOutputMissingError,
    ReferenceImage,
)
from lib.backends.image_backends.gemini import GeminiImageBackend
from lib.backends.image_errors import ImageCapabilityError
from tests.factories import image_bytes
from tests.http_capture import PathPrefixRewrite, capture_http, only_request, request_json
from tests.unit.lib.backends.write_cancel_gate import WriteGate, cancel_during_write

_GEMINI_MODEL = "gemini-3.1-flash-image"
_GEMINI_URL = f"https://gemini.test/v1beta/models/{_GEMINI_MODEL}:generateContent"


def _real_gemini_backend() -> GeminiImageBackend:
    return GeminiImageBackend(
        backend_type="aistudio",
        api_key="gem-k",
        base_url="https://gemini.test",
        image_model=_GEMINI_MODEL,
        rate_limiter=RateLimiter(request_gap=0),
        transport_layer=PathPrefixRewrite("/", "/"),
    )


def _gemini_image_http_response(raw_png: bytes | None = None) -> httpx2.Response:
    payload_bytes = raw_png if raw_png is not None else image_bytes(3)
    return httpx2.Response(
        200,
        json={
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [
                            {
                                "inlineData": {
                                    "mimeType": "image/png",
                                    "data": base64.b64encode(payload_bytes).decode("ascii"),
                                }
                            }
                        ],
                    }
                }
            ]
        },
    )


@pytest.mark.parametrize(("image_size", "expect_size"), [(None, False), ("2K", True)])
async def test_t2i_generate_usage_and_image_size_config(tmp_path: Path, image_size: str | None, expect_size: bool):
    output = tmp_path / "out.png"
    backend = _real_gemini_backend()
    with capture_http() as router:
        route = router.post(_GEMINI_URL).mock(return_value=_gemini_image_http_response())
        result = await backend.generate(
            ImageGenerationRequest(prompt="a red ball", output_path=output, aspect_ratio="9:16", image_size=image_size)
        )

    assert result.image_path == output
    assert result.provider == "gemini"
    assert output.exists()
    assert result.usage is not None
    assert result.usage.quantities == {"output_images": 1}

    body = request_json(only_request(route))
    image_cfg = body["generationConfig"]["imageConfig"]
    assert image_cfg["aspectRatio"] == "9:16"
    if expect_size:
        assert image_cfg["imageSize"] == "2K"
        assert result.usage.dimensions == {"resolution": "2K"}
    else:
        assert "imageSize" not in image_cfg
        assert result.usage.dimensions == {}


async def test_save_settles_through_cancellation(tmp_path: Path):
    gate = WriteGate()
    output = tmp_path / "out.png"
    mock_genai = MagicMock()
    mock_types = MagicMock()
    mock_genai.Client.return_value = MagicMock()
    rl = MagicMock()
    rl.acquire_async = AsyncMock()

    class _BlockingImage:
        def save(self, path):
            gate.block()
            PILImage.new("RGB", (8, 8), "red").save(path)

    part = MagicMock()
    part.inline_data = b"fake"
    part.as_image.return_value = _BlockingImage()
    resp = MagicMock()
    resp.parts = [part]

    with patch.dict(
        "sys.modules", {"google": MagicMock(), "google.genai": mock_genai, "google.genai.types": mock_types}
    ):
        import sys

        sys.modules["google"].genai = mock_genai
        mock_genai.types = mock_types
        backend = GeminiImageBackend(backend_type="aistudio", api_key="fake-key", rate_limiter=rl)
        backend._client.aio.models.generate_content = AsyncMock(return_value=resp)

        steps = await cancel_during_write(
            lambda: backend.generate(ImageGenerationRequest(prompt="a red ball", output_path=output)),
            gate,
        )
    assert steps == ["follow-up"]
    assert PILImage.open(output).size == (8, 8)


async def test_i2i_sends_all_references_before_prompt_and_rejects_unreadable(tmp_path: Path):
    spec = [
        ("ref0.png", image_bytes(0), "image/png"),
        ("ref1.jpg", image_bytes(1, fmt="JPEG"), "image/jpeg"),
        ("ref2.png", image_bytes(2), "image/png"),
    ]
    refs: list[ReferenceImage] = []
    for filename, raw, _mime in spec:
        p = tmp_path / filename
        p.write_bytes(raw)
        refs.append(ReferenceImage(path=str(p)))

    backend = _real_gemini_backend()
    with capture_http() as router:
        route = router.post(_GEMINI_URL).mock(return_value=_gemini_image_http_response())
        await backend.generate(
            ImageGenerationRequest(prompt="merge", output_path=tmp_path / "out.png", reference_images=refs)
        )

    body = request_json(only_request(route))
    parts = body["contents"][0]["parts"]
    assert len(parts) == 4
    for idx, (_filename, raw, expected_mime) in enumerate(spec):
        inline = parts[idx]["inlineData"]
        assert (inline.get("mimeType") or inline.get("mime_type")) == expected_mime
        assert base64.urlsafe_b64decode(inline["data"]) == raw
    assert parts[-1] == {"text": "merge"}

    # Corrupt + missing references fail before calling SDK / HTTP
    corrupt = tmp_path / "broken.png"
    corrupt.write_bytes(b"bad")
    bad_refs = [ReferenceImage(path=str(corrupt)), ReferenceImage(path=str(tmp_path / "gone.png"))]
    with capture_http() as router, pytest.raises(ImageCapabilityError) as caught:
        await backend.generate(
            ImageGenerationRequest(prompt="p", reference_images=bad_refs, output_path=tmp_path / "out2.png")
        )
    assert caught.value.code == "image_reference_images_unreadable"
    assert caught.value.params["names"] == "broken.png, gone.png"
    assert not router.calls


async def test_empty_and_blocked_responses_raise_image_output_missing_with_diagnostics(tmp_path: Path, caplog):
    backend = _real_gemini_backend()
    with capture_http() as router:
        route = router.post(_GEMINI_URL).mock(return_value=httpx2.Response(200, json={"candidates": []}))
        with pytest.raises(ImageOutputMissingError) as empty_exc:
            await backend.generate(ImageGenerationRequest(prompt="test", output_path=tmp_path / "e.png"))
    assert empty_exc.value.code == "image_output_missing"
    assert route.call_count == 1

    with capture_http() as router, caplog.at_level("WARNING"):
        route = router.post(_GEMINI_URL).mock(
            return_value=httpx2.Response(
                200,
                json={
                    "promptFeedback": {"blockReason": "PROHIBITED_CONTENT"},
                    "candidates": [{"finishReason": "IMAGE_SAFETY"}],
                },
            )
        )
        with pytest.raises(ImageOutputMissingError) as blocked_exc:
            await backend.generate(ImageGenerationRequest(prompt="test", output_path=tmp_path / "b.png"))
    assert blocked_exc.value.code == "image_output_missing"
    assert route.call_count == 1
    assert "PROHIBITED_CONTENT" in caplog.text
    assert "IMAGE_SAFETY" in caplog.text
