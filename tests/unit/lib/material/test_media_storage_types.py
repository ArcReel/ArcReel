"""无版本媒体存储定位值类型与扩展名/路径规范化的单元测试。"""

from __future__ import annotations

import hashlib

import pytest

from lib.material.formal_objects import formal_object_key, stores_extension_remotely, stores_remotely
from lib.material.storage import (
    MediaLocator,
    ObjectLocator,
    normalize_media_extension,
    normalize_project_media_path,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (".png", ".png"),
        (".PNG", ".png"),
        ("png", ".png"),
        (".jpg", ".jpg"),
        (".JPG", ".jpg"),
        (".jpeg", ".jpg"),
        (".JPEG", ".jpg"),
        ("jpeg", ".jpg"),
        (" .WeBp ", ".webp"),
    ],
)
def test_normalize_media_extension_canonicalizes_jpeg_and_case(raw: str, expected: str) -> None:
    assert normalize_media_extension(raw) == expected


@pytest.mark.parametrize("bad", ["", "   ", ".", "..", ".png/a", ".png\\a", "../jpg", ".a-b"])
def test_normalize_media_extension_rejects_invalid_values(bad: str) -> None:
    with pytest.raises(ValueError, match="media extension"):
        normalize_media_extension(bad)


def test_formal_object_key_normalizes_jpg_and_jpeg_and_preserves_actual_extension() -> None:
    digest = hashlib.sha256(b"same-bytes").hexdigest()
    assert formal_object_key(digest, ".jpg") == formal_object_key(digest, ".jpeg")
    assert formal_object_key(digest, ".JPG") == formal_object_key(digest, ".JPEG")
    assert formal_object_key(digest, ".jpg").endswith(f"{digest}.jpg")
    assert formal_object_key(digest, ".png").endswith(f"{digest}.png")
    assert formal_object_key(digest, ".webp").endswith(f"{digest}.webp")


def test_stores_remotely_covers_image_extensions_only() -> None:
    assert stores_extension_remotely(".png")
    assert stores_extension_remotely(".jpg")
    assert stores_extension_remotely(".jpeg")
    assert stores_extension_remotely(".webp")
    assert not stores_extension_remotely(".mp4")
    assert not stores_extension_remotely(".wav")
    assert not stores_extension_remotely(".mp3")
    assert stores_remotely("characters")
    assert stores_remotely("storyboards")
    assert not stores_remotely("videos")
    assert not stores_remotely("audio")


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "/end_frames/a.png",
        "end_frames//a.png",
        "../a.png",
        "end_frames/../a.png",
        "./a.png",
        "a\\b.png",
        "a\x00.png",
    ],
)
def test_normalize_project_media_path_rejects_non_canonical_or_unsafe(bad_path: str) -> None:
    with pytest.raises(ValueError, match="project media path"):
        normalize_project_media_path(bad_path)


def test_media_locator_record_round_trip() -> None:
    digest = hashlib.sha256(b"payload").hexdigest()
    locator = MediaLocator(
        path="products/refs/Cola_1.jpeg",
        content_id="cid-1",
        digest=digest,
        extension=".jpg",
        stored=ObjectLocator(connection_id=3, bucket="media-bucket", key=formal_object_key(digest, ".jpeg")),
        updated_at="2026-11-29T00:00:00+00:00",
    )
    record = locator.to_record()
    assert MediaLocator.from_record(record) == locator

    local_locator = MediaLocator(path="style_reference.webp", content_id="cid-2", digest=digest, extension=".webp")
    assert MediaLocator.from_record(local_locator.to_record()) == local_locator
    assert (
        MediaLocator.from_record(
            {"path": "../escape.png", "content_version_id": "x", "content_digest": digest, "extension": ".png"}
        )
        is None
    )
    assert (
        MediaLocator.from_record(
            {
                "path": "style_reference.png",
                "content_version_id": "x",
                "content_digest": "not-a-sha256",
                "extension": ".png",
            }
        )
        is None
    )
    upper = MediaLocator.from_record(
        {
            "path": "style_reference.png",
            "content_version_id": "x",
            "content_digest": digest.upper(),
            "extension": ".png",
        }
    )
    assert upper is not None
    assert upper.digest == digest
