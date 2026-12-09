"""Transport-boundary unit tests for AgnesImageBackend and AgnesTierImageBackend (zero internal mocks)."""

import base64
from pathlib import Path

import httpx2
import pytest

from lib.backends.backend_runtime import VIDEO_POLL_MAX_CONSECUTIVE_FAILURES
from lib.backends.image_backends.agnes import AgnesImageBackend, AgnesTierImageBackend
from lib.backends.image_backends.base import (
    ImageCapabilityError,
    ImageGenerationRequest,
    ImageRequestFacts,
    ReferenceImage,
)
from tests.factories import image_bytes
from tests.fakes import bounded_poll_clock
from tests.http_capture import capture_http, only_request, request_json

_ENDPOINT = "https://apihub.agnes-ai.com/v1/images/generations"


def _img_response(url: str = "https://x/out.png") -> httpx2.Response:
    return httpx2.Response(200, json={"created": 1, "data": [{"url": url}]})


async def test_v21_and_v25_request_shapes_dimensions_and_metering(tmp_path: Path):
    # v2.1 sends pixel dimensions and bills by short-edge tier
    with capture_http() as router:
        post = router.post(_ENDPOINT).mock(return_value=_img_response())
        router.get("https://x/out.png").mock(return_value=httpx2.Response(200, content=b"v21"))
        await AgnesImageBackend(api_key="sk", model="agnes-image-2.1-flash").generate(
            ImageGenerationRequest(prompt="a fox", output_path=tmp_path / "v21.png", aspect_ratio="16:9")
        )
    body = request_json(only_request(post))
    assert body["size"] == "2048x1152"
    assert "ratio" not in body
    assert (
        AgnesImageBackend.estimate_usage(
            ImageRequestFacts(model="agnes-image-2.1-flash", aspect_ratio="9:16", image_size="4K")
        ).dimensions["resolution"]
        == "2K"
    )

    # v2.5 sends size tier + ratio and reports resolution usage
    with capture_http() as router:
        post = router.post(_ENDPOINT).mock(return_value=_img_response())
        router.get("https://x/out.png").mock(return_value=httpx2.Response(200, content=b"v25"))
        result = await AgnesTierImageBackend(api_key="sk", model="agnes-image-2.5-flash").generate(
            ImageGenerationRequest(
                prompt="a fox", output_path=tmp_path / "v25.png", aspect_ratio="16:9", image_size="2K"
            )
        )
    assert request_json(only_request(post)) == {
        "model": "agnes-image-2.5-flash",
        "prompt": "a fox",
        "n": 1,
        "size": "2K",
        "ratio": "16:9",
    }
    assert result.usage is not None
    assert result.usage.dimensions == {"resolution": "2K"}
    assert result.usage.quantities == {"output_images": 1, "input_images": 0}


async def test_i2i_sends_data_uri_list_and_rejects_unreadable_refs(tmp_path: Path):
    refs = []
    expected_uris = []
    for i in range(2):
        raw = image_bytes(i)
        p = tmp_path / f"r{i}.png"
        p.write_bytes(raw)
        refs.append(ReferenceImage(path=str(p)))
        expected_uris.append("data:image/png;base64," + base64.b64encode(raw).decode("ascii"))

    with capture_http() as router:
        post = router.post(_ENDPOINT).mock(return_value=_img_response())
        router.get("https://x/out.png").mock(return_value=httpx2.Response(200, content=b"img"))
        await AgnesTierImageBackend(api_key="sk").generate(
            ImageGenerationRequest(prompt="hero", output_path=tmp_path / "i2i.png", reference_images=refs)
        )
    body = request_json(only_request(post))
    assert body["image"] == expected_uris
    assert (body["size"], body["ratio"]) == ("1K", "9:16")

    with pytest.raises(ImageCapabilityError) as ei:
        await AgnesImageBackend(api_key="sk").generate(
            ImageGenerationRequest(
                prompt="p", output_path=tmp_path / "bad.png", reference_images=[ReferenceImage(path="")]
            )
        )
    assert ei.value.code == "image_reference_images_unreadable"


async def test_base64_fallback_log_redaction_and_download_retry_scope(tmp_path: Path, caplog):
    # URL download failure falls back to b64_json without re-submitting POST
    raw = b"\x89PNG\r\nfallback"
    b64 = "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
    out = tmp_path / "fallback.png"
    with bounded_poll_clock(), capture_http() as router:
        post = router.post(_ENDPOINT).mock(
            return_value=httpx2.Response(
                200, json={"created": 1, "data": [{"url": "https://x/out.png", "b64_json": b64}]}
            )
        )
        router.get("https://x/out.png").mock(side_effect=httpx2.ConnectError("conn reset"))
        result = await AgnesImageBackend(api_key="sk").generate(ImageGenerationRequest(prompt="x", output_path=out))
    assert post.call_count == 1
    assert out.read_bytes() == raw
    assert result.image_uri is None

    # URL download failure without b64 raises without re-submitting POST
    with bounded_poll_clock(), capture_http() as router:
        post = router.post(_ENDPOINT).mock(return_value=_img_response())
        dl = router.get("https://x/out.png").mock(side_effect=httpx2.ConnectError("conn reset"))
        with pytest.raises(RuntimeError, match="conn reset"):
            await AgnesImageBackend(api_key="sk").generate(
                ImageGenerationRequest(prompt="x", output_path=tmp_path / "fail.png")
            )
    assert post.call_count == 1
    assert dl.call_count == VIDEO_POLL_MAX_CONSECUTIVE_FAILURES

    # Missing url/b64 redacts secrets from error log
    bad_body = httpx2.Response(
        200,
        json={"created": 1, "data": [{"prompt": "secret-prompt"}], "signed_url": "https://x/secret?sig=abc"},
    )
    with capture_http() as router, caplog.at_level("ERROR"):
        router.post(_ENDPOINT).mock(return_value=bad_body)
        with pytest.raises(RuntimeError):
            await AgnesImageBackend(api_key="sk").generate(
                ImageGenerationRequest(prompt="x", output_path=tmp_path / "empty.png")
            )
    assert "secret-prompt" not in caplog.text
    assert "sig=abc" not in caplog.text
    assert "signed_url" in caplog.text
