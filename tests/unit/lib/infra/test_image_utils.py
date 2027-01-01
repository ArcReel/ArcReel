from io import BytesIO

import pytest
from PIL import Image

from lib.infra.image_utils import normalize_uploaded_image


def test_small_upload_must_decode_past_jpeg_header():
    output = BytesIO()
    Image.new("RGB", (64, 64)).save(output, format="JPEG")
    jpeg = output.getvalue()
    assert normalize_uploaded_image(jpeg, ".jpg") == (jpeg, ".jpg")
    with pytest.raises(ValueError, match="Invalid image"):
        normalize_uploaded_image(jpeg[:-10], ".jpg")
