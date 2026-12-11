"""Transport-boundary unit tests for MiniMaxImageBackend (zero internal mocks)."""

import base64
from pathlib import Path

import httpx2
import pytest

from lib.backends.backend_runtime import VIDEO_POLL_MAX_CONSECUTIVE_FAILURES
from lib.backends.image_backends.base import ImageCapabilityError, ImageGenerationRequest, ReferenceImage
from lib.backends.image_backends.minimax import MiniMaxImageBackend
from lib.backends.image_capabilities import gate_image_request
from lib.backends.providers import PROVIDER_MINIMAX
from lib.custom_provider.backends import CustomImageBackend
from tests.factories import image_bytes
from tests.http_capture import capture_http, request_json


def _img_response(url: str = "https://x/out.png") -> httpx2.Response:
    return httpx2.Response(
        200,
        json={"id": "trace-1", "data": {"image_urls": [url]}, "base_resp": {"status_code": 0, "status_msg": "success"}},
    )


def _b64_response(b64: str) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "id": "trace-1",
            "data": {"image_base64": [b64]},
            "base_resp": {"status_code": 0, "status_msg": "success"},
        },
    )


async def test_t2i_request_seed_domestic_default_and_url_download(tmp_path: Path):
    out = tmp_path / "o.png"
    with capture_http() as router:
        post = router.post("https://api.minimaxi.com/v1/image_generation").mock(return_value=_img_response())
        dl = router.get("https://x/out.png").mock(return_value=httpx2.Response(200, content=b"png-bytes"))
        result = await MiniMaxImageBackend(api_key="sk").generate(
            ImageGenerationRequest(prompt="a fox", output_path=out, seed=42)
        )

    body = request_json(post.calls.last.request)
    assert body["model"] == "image-01"
    assert body["prompt"] == "a fox"
    assert body["seed"] == 42
    assert body["response_format"] == "url"
    assert (body["width"], body["height"]) == (1152, 2048)
    assert "subject_reference" not in body
    assert post.calls.last.request.headers["Authorization"] == "Bearer sk"
    assert dl.call_count == 1
    assert out.read_bytes() == b"png-bytes"
    assert result.provider == PROVIDER_MINIMAX


@pytest.mark.parametrize(
    ("aspect", "image_size", "expected"),
    [
        ("16:9", None, (2048, 1152)),
        ("1:1", None, (1440, 1440)),
        ("9:16", "1K", (1008, 1792)),
        ("5:1", None, (2040, 512)),
    ],
)
async def test_dimension_clamping_and_multiples_of_8(tmp_path: Path, aspect: str, image_size: str | None, expected):
    with capture_http() as router:
        post = router.post("https://api.minimaxi.com/v1/image_generation").mock(return_value=_img_response())
        router.get("https://x/out.png").mock(return_value=httpx2.Response(200, content=b"img"))
        await MiniMaxImageBackend(api_key="sk").generate(
            ImageGenerationRequest(
                prompt="x", output_path=tmp_path / "o.png", aspect_ratio=aspect, image_size=image_size
            )
        )
    body = request_json(post.calls.last.request)
    w, h = body["width"], body["height"]
    assert (w, h) == expected
    assert w % 8 == 0
    assert h % 8 == 0


async def test_subject_reference_single_ref_multi_ref_limit_and_unreadable(tmp_path: Path):
    ref = tmp_path / "face.png"
    ref.write_bytes(image_bytes())
    with capture_http() as router:
        post = router.post("https://api.minimaxi.com/v1/image_generation").mock(return_value=_img_response())
        router.get("https://x/out.png").mock(return_value=httpx2.Response(200, content=b"img"))
        await MiniMaxImageBackend(api_key="sk").generate(
            ImageGenerationRequest(
                prompt="hero", output_path=tmp_path / "o.png", reference_images=[ReferenceImage(path=str(ref))]
            )
        )
    subject = request_json(post.calls.last.request)["subject_reference"]
    assert len(subject) == 1
    assert subject[0]["type"] == "character"
    assert subject[0]["image_file"].startswith("data:image/png;base64,")

    # Custom channel with reference_limit_override=3 passes admission gating, then protocol still rejects >1 face before HTTP
    delegate = MiniMaxImageBackend(api_key="sk")
    wrapped = CustomImageBackend(
        provider_id="custom-mm",
        delegate=delegate,
        model=delegate.model,
        reference_limit_override=3,
    )
    await gate_image_request(wrapped, provider_id="custom-mm", reference_count=3)
    three_refs = [ReferenceImage(path=str(ref)) for _ in range(3)]
    with capture_http() as router, pytest.raises(ImageCapabilityError) as exc:
        await wrapped.generate(
            ImageGenerationRequest(
                prompt="p",
                output_path=tmp_path / "o2.png",
                reference_images=three_refs,
            )
        )
    assert exc.value.code == "image_reference_images_exceeded"
    assert exc.value.params["limit"] == 1
    assert exc.value.params["count"] == 3
    assert not router.calls

    # Missing / empty refs rejected as unreadable
    with pytest.raises(ImageCapabilityError) as missing:
        await MiniMaxImageBackend(api_key="sk").generate(
            ImageGenerationRequest(
                prompt="p",
                output_path=tmp_path / "o3.png",
                reference_images=[ReferenceImage(path="")],
            )
        )
    assert missing.value.code == "image_reference_images_unreadable"
    assert missing.value.params["names"] == "#1"


async def test_base64_data_uri_business_error_and_download_retry_scope(tmp_path: Path, poll_clock):
    raw = b"PNGDATA"
    b64 = "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
    out = tmp_path / "b64.png"
    with capture_http() as router:
        router.post("https://api.minimaxi.com/v1/image_generation").mock(return_value=_b64_response(b64))
        result = await MiniMaxImageBackend(api_key="sk").generate(ImageGenerationRequest(prompt="x", output_path=out))
    assert out.read_bytes() == raw
    assert result.image_uri is None

    # Business error fails in a single call
    with capture_http() as router:
        post = router.post("https://api.minimaxi.com/v1/image_generation").mock(
            return_value=httpx2.Response(200, json={"base_resp": {"status_code": 1004, "status_msg": "bad key"}})
        )
        with pytest.raises(RuntimeError, match="1004"):
            await MiniMaxImageBackend(api_key="sk").generate(
                ImageGenerationRequest(prompt="x", output_path=tmp_path / "err.png")
            )
    assert post.call_count == 1

    # Download failure retries download only without re-submitting paid generation POST
    with capture_http() as router:
        post = router.post("https://api.minimaxi.com/v1/image_generation").mock(return_value=_img_response())
        dl = router.get("https://x/out.png").mock(side_effect=httpx2.ConnectError("conn reset"))
        with pytest.raises(RuntimeError, match="conn reset"):
            await MiniMaxImageBackend(api_key="sk").generate(
                ImageGenerationRequest(prompt="x", output_path=tmp_path / "fail.png")
            )
    assert post.call_count == 1
    assert dl.call_count == VIDEO_POLL_MAX_CONSECUTIVE_FAILURES
