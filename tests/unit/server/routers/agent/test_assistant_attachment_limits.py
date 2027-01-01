"""Assistant image attachment request-size contract."""

from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from server.routers.agent import assistant
from tests.unit.server.routers.agent.test_assistant_routes import PREFIX, _build_client


def _image(data: str) -> dict[str, str]:
    return {"data": data, "media_type": "image/png"}


def test_send_request_accepts_single_image_at_base64_character_limit():
    """单张 5 MB 是绕过前端缩放时的兜底，仍在合计预算内。"""
    request = assistant.SendRequest(images=[_image("A" * assistant.MAX_IMAGE_BASE64_CHARS)])

    assert len(request.images[0].data) == 6_990_508
    assert len(request.images[0].data) < assistant.MAX_IMAGES_TOTAL_BASE64_CHARS


def test_send_request_rejects_single_image_above_base64_character_limit():
    with pytest.raises(ValidationError) as exc_info:
        assistant.SendRequest(images=[_image("A" * (assistant.MAX_IMAGE_BASE64_CHARS + 1))])

    assert exc_info.value.errors()[0]["type"] == "assistant_image_too_large"


def test_rewrite_request_accepts_five_resized_images_at_total_base64_character_limit():
    request = assistant.RewriteRequest(
        anchor_entry_uuid="entry-1",
        images=[
            _image("A" * assistant.MAX_RESIZED_IMAGE_BASE64_CHARS) for _ in range(assistant.MAX_IMAGES_PER_REQUEST)
        ],
    )

    assert sum(len(image.data) for image in request.images) == 10_485_760


def _images_above_total_limit() -> list[dict[str, str]]:
    images = [_image("A" * assistant.MAX_RESIZED_IMAGE_BASE64_CHARS) for _ in range(assistant.MAX_IMAGES_PER_REQUEST)]
    images[-1]["data"] += "A"
    return images


def test_rewrite_request_rejects_images_above_total_base64_character_limit():
    with pytest.raises(ValidationError) as exc_info:
        assistant.RewriteRequest(anchor_entry_uuid="entry-1", images=_images_above_total_limit())

    assert exc_info.value.errors()[0]["type"] == "assistant_images_total_too_large"


def test_send_request_rejects_two_unresized_images_on_the_total_budget():
    """两张未经前端缩放的 5 MB 图各自合规，合计仍被新预算拦下。"""
    with pytest.raises(ValidationError) as exc_info:
        assistant.SendRequest(images=[_image("A" * assistant.MAX_IMAGE_BASE64_CHARS) for _ in range(2)])

    assert exc_info.value.errors()[0]["type"] == "assistant_images_total_too_large"


@pytest.mark.parametrize(
    ("path", "body", "service_method"),
    [
        (f"{PREFIX}/sessions/send", {"content": "hello"}, "send_or_create"),
        (
            f"{PREFIX}/sessions/session-1/rewrite",
            {"anchor_entry_uuid": "entry-1", "content": "hello"},
            "rewrite_message",
        ),
    ],
)
@pytest.mark.parametrize(
    ("limit", "locale", "expected_detail"),
    [
        ("single", "zh", "每张图片的原图大小不能超过 5 MB"),
        ("single", "en", "Each original image must be no larger than 5 MB"),
        ("single", "vi", "Mỗi ảnh gốc không được lớn hơn 5 MB"),
        ("total", "en", "The images must be no larger than 7.5 MB in total"),
    ],
)
def test_send_and_rewrite_return_same_localized_422_for_oversized_image(
    path: str,
    body: dict[str, object],
    service_method: str,
    limit: str,
    locale: str,
    expected_detail: str,
):
    images = _images_above_total_limit() if limit == "total" else [_image("A" * (assistant.MAX_IMAGE_BASE64_CHARS + 1))]

    with (
        patch.object(assistant.assistant_service, service_method, new=AsyncMock()) as service_call,
        _build_client() as client,
    ):
        response = client.post(path, json={**body, "images": images}, headers={"Accept-Language": locale})

    assert response.status_code == 422
    assert response.json() == {"detail": expected_detail}
    service_call.assert_not_awaited()


@pytest.mark.parametrize("images", [None, 42])
def test_send_rejects_non_list_images(images):
    with _build_client() as client:
        assert client.post(f"{PREFIX}/sessions/send", json={"images": images}).status_code == 422
