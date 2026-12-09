"""Focused unit tests for GeminiImageBackend SDK wire format, errors, and cancellation safety."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from PIL import Image as PILImage

from lib.backends.image_backends.base import (
    ImageGenerationRequest,
    ImageOutputMissingError,
    ReferenceImage,
)
from lib.backends.image_errors import ImageCapabilityError
from tests.http_capture import capture_http
from tests.unit.lib.backends.write_cancel_gate import WriteGate, cancel_during_write


@pytest.fixture
def backend_aistudio():
    mock_genai = MagicMock()
    mock_types = MagicMock()
    mock_genai.Client.return_value = MagicMock()
    rl = MagicMock()
    rl.acquire_async = AsyncMock()
    with patch.dict(
        "sys.modules", {"google": MagicMock(), "google.genai": mock_genai, "google.genai.types": mock_types}
    ):
        import sys

        sys.modules["google"].genai = mock_genai
        mock_genai.types = mock_types
        from lib.backends.image_backends.gemini import GeminiImageBackend

        yield GeminiImageBackend(backend_type="aistudio", api_key="fake-key", rate_limiter=rl)


def _image_response(img=None):
    part = MagicMock()
    part.inline_data = b"fake"
    part.as_image.return_value = img if img is not None else PILImage.new("RGB", (16, 16), "red")
    resp = MagicMock()
    resp.parts = [part]
    return resp


@pytest.mark.parametrize(("image_size", "expect_size"), [(None, False), ("2K", True)])
async def test_t2i_generate_usage_and_image_size_config(backend_aistudio, tmp_path, image_size, expect_size):
    output = tmp_path / "out.png"
    backend_aistudio._client.aio.models.generate_content = AsyncMock(return_value=_image_response())

    result = await backend_aistudio.generate(
        ImageGenerationRequest(prompt="a red ball", output_path=output, aspect_ratio="9:16", image_size=image_size)
    )

    assert result.image_path == output
    assert result.provider == "gemini"
    assert output.exists()
    assert result.usage is not None
    assert result.usage.quantities == {"output_images": 1}
    cfg_kwargs = backend_aistudio._types.ImageConfig.call_args.kwargs
    assert cfg_kwargs["aspect_ratio"] == "9:16"
    if expect_size:
        assert cfg_kwargs["image_size"] == "2K"
    else:
        assert "image_size" not in cfg_kwargs


async def test_save_settles_through_cancellation(backend_aistudio, tmp_path):
    gate = WriteGate()
    output = tmp_path / "out.png"

    class _BlockingImage:
        def save(self, path):
            gate.block()
            PILImage.new("RGB", (8, 8), "red").save(path)

    backend_aistudio._client.aio.models.generate_content = AsyncMock(return_value=_image_response(_BlockingImage()))

    steps = await cancel_during_write(
        lambda: backend_aistudio.generate(ImageGenerationRequest(prompt="a red ball", output_path=output)),
        gate,
    )
    assert steps == ["follow-up"]
    assert PILImage.open(output).size == (8, 8)


async def test_i2i_sends_all_references_before_prompt_and_rejects_unreadable(backend_aistudio, tmp_path):
    refs = []
    for idx in range(3):
        p = tmp_path / f"ref{idx}.png"
        PILImage.new("RGB", (4, 4), "blue").save(p)
        refs.append(ReferenceImage(path=str(p)))
    backend_aistudio._client.aio.models.generate_content = AsyncMock(return_value=_image_response())

    await backend_aistudio.generate(
        ImageGenerationRequest(prompt="merge", output_path=tmp_path / "out.png", reference_images=refs)
    )
    contents = backend_aistudio._client.aio.models.generate_content.call_args.kwargs["contents"]
    assert len(contents) == 4
    assert contents[-1] == "merge"

    # Corrupt + missing references fail before calling SDK
    corrupt = tmp_path / "broken.png"
    corrupt.write_bytes(b"bad")
    bad_refs = [ReferenceImage(path=str(corrupt)), ReferenceImage(path=str(tmp_path / "gone.png"))]
    backend_aistudio._client.aio.models.generate_content = AsyncMock()
    with capture_http() as router, pytest.raises(ImageCapabilityError) as caught:
        await backend_aistudio.generate(
            ImageGenerationRequest(prompt="p", reference_images=bad_refs, output_path=tmp_path / "out2.png")
        )
    assert caught.value.code == "image_reference_images_unreadable"
    assert caught.value.params["names"] == "broken.png, gone.png"
    assert not router.calls
    backend_aistudio._client.aio.models.generate_content.assert_not_called()


async def test_empty_and_blocked_responses_raise_image_output_missing_with_diagnostics(
    backend_aistudio, tmp_path, caplog
):
    empty_resp = MagicMock()
    empty_resp.parts = []
    backend_aistudio._client.aio.models.generate_content = AsyncMock(return_value=empty_resp)
    with pytest.raises(ImageOutputMissingError) as empty_exc:
        await backend_aistudio.generate(ImageGenerationRequest(prompt="test", output_path=tmp_path / "e.png"))
    assert empty_exc.value.code == "image_output_missing"

    blocked_resp = MagicMock()
    blocked_resp.parts = None
    blocked_resp.prompt_feedback.block_reason = "PROHIBITED_CONTENT"
    blocked_resp.candidates = [MagicMock(finish_reason="IMAGE_SAFETY", finish_message=None)]
    gen = AsyncMock(return_value=blocked_resp)
    backend_aistudio._client.aio.models.generate_content = gen
    with pytest.raises(ImageOutputMissingError) as blocked_exc:
        await backend_aistudio.generate(ImageGenerationRequest(prompt="test", output_path=tmp_path / "b.png"))
    assert blocked_exc.value.code == "image_output_missing"
    assert gen.await_count == 1
    assert "block_reason=PROHIBITED_CONTENT" in caplog.text
    assert "finish_reason=IMAGE_SAFETY" in caplog.text
