from dataclasses import fields
from pathlib import Path

import httpx2
import pytest

from lib.backends.artifact_download_guard import (
    IMAGE_ARTIFACT_MAX_BYTES,
    ArtifactDestinationRejectedError,
    ArtifactTooLargeError,
)
from lib.backends.image_backends import ImageCapabilityError
from lib.backends.image_backends.base import ReferenceImage, download_image_to_path
from tests.http_capture import capture_http


def test_reference_image_carries_only_the_path():
    ref = ReferenceImage(path="/tmp/test.png")
    assert ref.path == "/tmp/test.png"
    assert [f.name for f in fields(ref)] == ["path"]


def test_image_capability_error_carries_code_params_and_str():
    err = ImageCapabilityError("image_endpoint_mismatch_no_i2i", model="dall-e-3")
    assert isinstance(err, RuntimeError)
    assert err.code == "image_endpoint_mismatch_no_i2i"
    assert err.params == {"model": "dall-e-3"}
    assert str(err) == "image_endpoint_mismatch_no_i2i"


async def test_download_image_writes_the_response_body(tmp_path: Path):
    output = tmp_path / "out.png"
    with capture_http() as router:
        router.get("http://203.0.113.7/a.png").mock(return_value=httpx2.Response(200, content=b"\x89PNG"))
        await download_image_to_path("http://203.0.113.7/a.png", output)
    assert output.read_bytes() == b"\x89PNG"


async def test_download_image_rejects_link_local_destination(tmp_path: Path):
    output = tmp_path / "out.png"
    with capture_http() as router:
        route = router.get("http://169.254.169.254/a.png").mock(return_value=httpx2.Response(200))
        with pytest.raises(ArtifactDestinationRejectedError):
            await download_image_to_path("http://169.254.169.254/a.png", output)
    assert route.call_count == 0
    assert not output.exists()


async def test_download_image_aborts_when_declared_size_exceeds_the_image_limit(tmp_path: Path):
    output = tmp_path / "out.png"
    oversized = {"Content-Length": str(IMAGE_ARTIFACT_MAX_BYTES + 1)}
    with capture_http() as router:
        router.get("http://203.0.113.7/a.png").mock(return_value=httpx2.Response(200, headers=oversized, content=b""))
        with pytest.raises(ArtifactTooLargeError):
            await download_image_to_path("http://203.0.113.7/a.png", output)
    assert not output.exists()
    assert not (tmp_path / f"{output.name}.part").exists()
