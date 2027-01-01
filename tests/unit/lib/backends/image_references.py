from pathlib import Path

import pytest

from lib.backends.image_backends.base import ImageBackend, ImageGenerationRequest, ReferenceImage
from lib.backends.image_errors import ImageCapabilityError
from tests.http_capture import capture_http


async def assert_unreadable_references_rejected(backend: ImageBackend, tmp_path: Path) -> None:
    corrupt = tmp_path / "broken.png"
    corrupt.write_bytes(b"bad")
    refs = [ReferenceImage(path=str(path)) for path in (corrupt, tmp_path / "gone.png")]
    with capture_http() as router, pytest.raises(ImageCapabilityError) as caught:
        await backend.generate(
            ImageGenerationRequest(prompt="p", reference_images=refs, output_path=tmp_path / "out.png")
        )
    assert caught.value.code == "image_reference_images_unreadable"
    assert caught.value.params["names"] == "broken.png, gone.png"
    assert not router.calls
