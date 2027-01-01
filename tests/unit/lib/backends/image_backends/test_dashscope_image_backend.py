"""Transport-boundary unit tests for DashScope image backends (zero internal mocks)."""

from pathlib import Path

import httpx2
import pytest

from lib.backends.backend_assembly.specs import builtin_endpoint_supports_image_url, get_provider_spec
from lib.backends.endpoint_prefill import infer_builtin_endpoint, infer_endpoint
from lib.backends.http_status_errors import ProviderRejectedError
from lib.backends.image_backends.base import (
    ImageCapability,
    ImageCapabilityError,
    ImageGenerationRequest,
    ImageRequestFacts,
    ReferenceImage,
)
from lib.backends.image_backends.dashscope import (
    DashScopeImageBackend,
    DashScopeQwenEditImageBackend,
    DashScopeWanImageBackend,
)
from lib.backends.image_backends.registry import channel_usage_estimator, create_backend, describe_image_endpoint
from lib.custom_provider.endpoints import ProviderConnectionSnapshot, get_endpoint_spec
from tests.factories import image_bytes
from tests.http_capture import capture_http, only_request, request_json

_URL = "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"


def _img_response(url: str = "https://x/out.png") -> httpx2.Response:
    return httpx2.Response(200, json={"output": {"choices": [{"message": {"content": [{"image": url}]}}]}})


@pytest.mark.parametrize(
    ("backend", "model"),
    [
        (DashScopeImageBackend, "qwen-image-2.0"),
        (DashScopeQwenEditImageBackend, "qwen-image-edit-plus"),
        (DashScopeWanImageBackend, "wan2.7-image"),
    ],
)
async def test_existing_sync_request_bytes(tmp_path: Path, backend: type[DashScopeImageBackend], model: str):
    with capture_http() as router:
        post = router.post(_URL).mock(return_value=_img_response())
        router.get("https://x/out.png").respond(200, content=b"img")
        await backend(api_key="sk", model=model).generate(
            ImageGenerationRequest(
                prompt="fox", output_path=tmp_path / "out.png", aspect_ratio="1:1", image_size="1K", seed=7
            )
        )
    assert only_request(post).content == (
        f'{{"model":"{model}",'.encode() + b'"input":{"messages":[{"role":"user","content":[{"text":"fox"}]}]},'
        b'"parameters":{"n":1,"watermark":false,"prompt_extend":false,"size":"1024*1024","seed":7}}'
    )


@pytest.mark.parametrize(
    ("ratio", "image_size", "seed", "size"),
    [("1:1", "512px", None, "512*512"), ("16:9", "2K", 0, "2560*1440"), ("1:1", "4K", 42, "2048*2048")],
)
async def test_z_image_single_sync_output(tmp_path: Path, ratio: str, image_size: str, seed: int | None, size: str):
    spec = get_provider_spec("dashscope", "image", "dashscope-z-image")
    backend = create_backend(spec.registry_backend, api_key="sk", wan3_base_url="https://maas.example")
    out = tmp_path / "z.png"
    png = image_bytes()
    with capture_http() as router:
        content = [{"text": "ok"}, {"image": "https://x/out.png"}]
        post = router.post(_URL).respond(200, json={"output": {"choices": [{"message": {"content": content}}]}})
        download = router.get("https://x/out.png").respond(200, content=png)
        result = await backend.generate(
            ImageGenerationRequest(prompt="fox", output_path=out, aspect_ratio=ratio, image_size=image_size, seed=seed)
        )
    req = only_request(post)
    assert "X-DashScope-Async" not in req.headers
    assert request_json(req) == {
        "model": "z-image-turbo",
        "input": {"messages": [{"role": "user", "content": [{"text": "fox"}]}]},
        "parameters": {"prompt_extend": False, "size": size, **({"seed": seed} if seed is not None else {})},
    }
    assert download.call_count == 1
    assert out.read_bytes() == png
    assert result.image_uri == "https://x/out.png"
    assert result.usage is not None
    assert result.usage.quantities == {"output_images": 1, "input_images": 0}
    assert result.usage.dimensions == {"resolution": size}


async def test_z_image_text_only_across_builtin_and_custom_providers(tmp_path: Path):
    key = "dashscope-z-image"
    spec = get_endpoint_spec(key)
    assert spec.image_capabilities == {ImageCapability.TEXT_TO_IMAGE}
    assert spec.image_description().slots == describe_image_endpoint(key).slots == {"text_to_image"}
    assert not spec.image_url_input_supported
    assert not builtin_endpoint_supports_image_url("dashscope", "image", key)
    backend = spec.build_backend(ProviderConnectionSnapshot(None, "relay", "https://relay.example", "sk"), "alias")
    assert await backend.reference_image_limit() == 0
    with capture_http() as router, pytest.raises(ImageCapabilityError) as exc:
        await backend.generate(
            ImageGenerationRequest(
                prompt="fox", output_path=tmp_path / "out.png", reference_images=[ReferenceImage(path="missing.png")]
            )
        )
    assert exc.value.code == "image_endpoint_mismatch_no_i2i"
    assert exc.value.params["model"] == "alias"
    assert not router.calls


@pytest.mark.parametrize(("ratio", "size"), [("1:1", "256*256"), ("129:128", "1K")])
async def test_z_image_rejects_out_of_budget_pixels_before_submission(tmp_path: Path, ratio: str, size: str):
    backend = create_backend("dashscope-z-image", api_key="sk")
    with capture_http() as router, pytest.raises(ImageCapabilityError) as exc:
        await backend.generate(
            ImageGenerationRequest(prompt="fox", output_path=tmp_path / "out.png", aspect_ratio=ratio, image_size=size)
        )
    assert exc.value.code == "image_resolution_not_supported"
    assert not router.calls


@pytest.mark.parametrize("reference_count", [0, 2])
def test_z_image_estimates_one_output_and_preserves_reference_count(reference_count: int):
    estimate = channel_usage_estimator("dashscope-z-image")
    facts = ImageRequestFacts(model="z-image-turbo", aspect_ratio="1:1", reference_count=reference_count)
    assert estimate(facts).quantities == {"output_images": 1, "input_images": reference_count}


@pytest.mark.parametrize("name", ["z-image", "z-image-turbo", "Z-Image-Turbo"])
def test_z_image_prefill_is_specific_to_dashscope(name: str):
    assert infer_builtin_endpoint("dashscope", "image", name) == "dashscope-z-image"
    assert infer_endpoint(name, "openai", "image") == "openai-images"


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
        400,
        json={
            "code": "DataInspectionFailed",
            "message": "input data may contain inappropriate content: https://cdn.example/ref.png?sig=private-signature",
        },
    )
    with capture_http() as router:
        post = router.post(_URL).mock(return_value=rejection)
        with pytest.raises(ProviderRejectedError) as ei:
            await DashScopeImageBackend(api_key="sk", model="qwen-image-2.0").generate(
                ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png")
            )
    assert post.call_count == 1
    assert ei.value.provider_reason == (
        "DataInspectionFailed: input data may contain inappropriate content: https://cdn.example/ref.png"
    )
    assert "private-signature" not in str(ei.value)
