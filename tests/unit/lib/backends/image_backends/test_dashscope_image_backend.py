"""Transport-boundary unit tests for DashScope image backends (zero internal mocks)."""

from pathlib import Path

import httpx2
import pytest

from lib.backends.http_status_errors import ProviderRejectedError
from lib.backends.image_backends.base import ImageCapabilityError, ImageGenerationRequest, ReferenceImage
from lib.backends.image_backends.dashscope import (
    DashScopeImageBackend,
    DashScopeQwenEditImageBackend,
    DashScopeWanImageBackend,
)
from tests.factories import image_bytes
from tests.http_capture import capture_http, only_request, request_json

_URL = "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"


def _img_response(url: str = "https://x/out.png") -> httpx2.Response:
    return httpx2.Response(200, json={"output": {"choices": [{"message": {"content": [{"image": url}]}}]}})


async def test_t2i_and_i2i_request_shapes_and_sizes(tmp_path: Path):
    out = tmp_path / "t2i.png"
    with capture_http() as router:
        post = router.post(_URL).mock(return_value=_img_response())
        router.get("https://x/out.png").mock(return_value=httpx2.Response(200, content=b"img"))
        result = await DashScopeImageBackend(api_key="sk", model="qwen-image-2.0").generate(
            ImageGenerationRequest(prompt="a fox", output_path=out, aspect_ratio="16:9")
        )
    req = only_request(post)
    body = request_json(req)
    assert body["input"]["messages"][0]["content"] == [{"text": "a fox"}]
    assert body["parameters"]["size"] == "2560*1440"
    assert body["parameters"]["watermark"] is False
    assert "X-DashScope-Async" not in req.headers
    assert out.read_bytes() == b"img"
    assert result.image_uri == "https://x/out.png"

    # Custom pixel size strips embedded ratio; qwen-image-edit-plus stays within 2048 dim limit
    ref = tmp_path / "ref.png"
    ref.write_bytes(image_bytes())
    with capture_http() as router:
        post = router.post(_URL).mock(return_value=_img_response())
        router.get("https://x/out.png").mock(return_value=httpx2.Response(200, content=b"img"))
        await DashScopeQwenEditImageBackend(api_key="sk", model="qwen-image-edit-plus").generate(
            ImageGenerationRequest(
                prompt="edit",
                output_path=tmp_path / "e.png",
                aspect_ratio="9:16",
                reference_images=[ReferenceImage(path=str(ref))],
            )
        )
    edit_body = request_json(only_request(post))
    assert edit_body["parameters"]["size"] == "1152*2048"
    content = edit_body["input"]["messages"][0]["content"]
    assert content[0]["image"].startswith("data:image/png;base64,")
    assert content[-1] == {"text": "edit"}


async def test_wan_4k_gating_custom_pixel_ratio_and_unreadable_ref_contracts(tmp_path: Path):
    ref = tmp_path / "ref.png"
    ref.write_bytes(image_bytes())

    # wan2.7-image-pro rejects 4K I2I before HTTP submit, allows 4K T2I
    with capture_http() as router, pytest.raises(ImageCapabilityError) as ei:
        await DashScopeWanImageBackend(api_key="sk", model="wan2.7-image-pro").generate(
            ImageGenerationRequest(
                prompt="p",
                output_path=tmp_path / "o.png",
                image_size="4K",
                reference_images=[ReferenceImage(path=str(ref))],
            )
        )
    assert ei.value.code == "image_dashscope_4k_t2i_only"
    assert not router.calls

    with capture_http() as router:
        post = router.post(_URL).mock(return_value=_img_response())
        router.get("https://x/out.png").mock(return_value=httpx2.Response(200, content=b"img"))
        await DashScopeWanImageBackend(api_key="sk", model="wan2.7-image-pro").generate(
            ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png", aspect_ratio="16:9", image_size="4K")
        )
    assert request_json(only_request(post))["parameters"]["size"] == "3840*2160"

    # Missing/empty refs use locale-neutral ", " separator and never submit HTTP
    with capture_http() as router, pytest.raises(ImageCapabilityError) as bad:
        await DashScopeImageBackend(api_key="sk", model="qwen-image-2.0").generate(
            ImageGenerationRequest(
                prompt="p",
                output_path=tmp_path / "o2.png",
                reference_images=[ReferenceImage(path=str(tmp_path / "a.png")), ReferenceImage(path="")],
            )
        )
    assert bad.value.code == "image_reference_images_unreadable"
    assert bad.value.params["names"] == "a.png, #2"
    assert not router.calls


async def test_rejection_body_becomes_redacted_provider_reason(tmp_path: Path):
    rejection = httpx2.Response(
        400, json={"code": "DataInspectionFailed", "message": "input data may contain inappropriate content"}
    )
    with capture_http() as router:
        post = router.post(_URL).mock(return_value=rejection)
        with pytest.raises(ProviderRejectedError) as ei:
            await DashScopeImageBackend(api_key="sk", model="qwen-image-2.0").generate(
                ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png")
            )
    assert post.call_count == 1
    assert ei.value.provider_reason == "DataInspectionFailed: input data may contain inappropriate content"
