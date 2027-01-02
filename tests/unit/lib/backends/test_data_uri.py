"""Tests for chunked base64 data URI encoding parity and MIME sniffing."""

import base64
from pathlib import Path

import pytest

from lib.backends.data_uri import _B64_CHUNK_BYTES, file_to_data_uri, image_to_data_uri


@pytest.mark.parametrize(
    "size",
    [
        0,
        1,
        2,
        3,
        4,
        17,
        _B64_CHUNK_BYTES - 1,
        _B64_CHUNK_BYTES,
        _B64_CHUNK_BYTES + 1,
        _B64_CHUNK_BYTES * 2 + 2,
    ],
)
def test_file_to_data_uri_matches_single_shot_b64encode(tmp_path: Path, size: int) -> None:
    raw = bytes((i * 31) % 256 for i in range(size))
    path = tmp_path / f"blob_{size}.bin"
    path.write_bytes(raw)

    expected = f"data:application/octet-stream;base64,{base64.b64encode(raw).decode('ascii')}"
    assert file_to_data_uri(path, "application/octet-stream") == expected


@pytest.mark.parametrize(
    ("header", "suffix", "expected_mime"),
    [
        (b"\x89PNG\r\n\x1a\n", ".jpg", "image/png"),
        (b"\xff\xd8\xff\xe0", ".png", "image/jpeg"),
        (b"RIFF\x00\x00\x00\x00WEBP", ".png", "image/webp"),
        (b"GIF89a", ".png", "image/gif"),
        (b"UNKNOWN_HEADER", ".webp", "image/webp"),
        (b"UNKNOWN_HEADER", ".unknown", "image/png"),
    ],
)
def test_image_to_data_uri_sniffs_mime_and_matches_b64_across_chunks(
    tmp_path: Path, header: bytes, suffix: str, expected_mime: str
) -> None:
    raw = header + b"\x42" * (_B64_CHUNK_BYTES + 5)
    path = tmp_path / f"img{suffix}"
    path.write_bytes(raw)

    uri = image_to_data_uri(path, {".webp": "image/webp", ".jpg": "image/jpeg"})
    expected = f"data:{expected_mime};base64,{base64.b64encode(raw).decode('ascii')}"
    assert uri == expected


def test_file_to_data_uri_handles_short_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raw = b"0123456789abcdefghijk"
    path = tmp_path / "short.bin"
    path.write_bytes(raw)

    real_open = Path.open

    class _ShortReader:
        def __init__(self, inner):
            self._inner = inner

        def read(self, n: int = -1) -> bytes:
            # Force awkward 5-byte short reads that are not divisible by 3.
            return self._inner.read(min(n, 5) if n > 0 else 5)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return self._inner.__exit__(*exc)

    monkeypatch.setattr(Path, "open", lambda self, *a, **kw: _ShortReader(real_open(self, *a, **kw)))

    expected = f"data:application/octet-stream;base64,{base64.b64encode(raw).decode('ascii')}"
    assert file_to_data_uri(path, "application/octet-stream") == expected
