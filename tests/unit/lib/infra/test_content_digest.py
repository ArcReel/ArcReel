"""内容摘要原语的口径测试。"""

import hashlib
import os
from pathlib import Path

import pytest

import lib.infra.content_digest as content_digest
from lib.infra.content_digest import (
    FILE_DIGEST_RACY_WINDOW_NS,
    TextModeDigest,
    bind_file_digest_cache,
    sha256_file,
)


def _text_mode_view(content: bytes) -> bytes:
    return content.split(b"\x1a", 1)[0].replace(b"\r\n", b"\n")


@pytest.mark.parametrize(
    ("chunks", "content"),
    [
        ((b"a\r", b"\nb"), b"a\r\nb"),
        ((b"a\r", b"\r\nb"), b"a\r\r\nb"),
        ((b"a\r", b"x"), b"a\rx"),
        ((b"a\r", b""), b"a\r"),
        ((b"a\r", b"\x1a\r\n"), b"a\r\x1a\r\n"),
        ((b"head\x1a", b"\r\ntail\r"), b"head\x1a\r\ntail\r"),
    ],
)
def test_text_mode_digest_folds_across_chunk_boundaries(chunks: tuple[bytes, ...], content: bytes) -> None:
    """块边界上的 ``\\r`` 要等到下一块才能决定是否折叠，结果须与一次性读取一致。"""
    digest = TextModeDigest()
    for chunk in chunks:
        digest.update(chunk)

    assert digest.hexdigest() == hashlib.sha256(_text_mode_view(content)).hexdigest()


@pytest.fixture(autouse=True)
def fresh_digest_cache():
    with bind_file_digest_cache():
        yield


@pytest.fixture
def hashed_files(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """在摘要循环上记录每次真正哈希的字节数；缓存命中不会调到这里。"""

    hashed: list[int] = []
    original = content_digest.digest_stream

    def _recording(read, *, collect_content: bool = False):
        result = original(read, collect_content=collect_content)
        hashed.append(result[1])
        return result

    monkeypatch.setattr(content_digest, "digest_stream", _recording)
    return hashed


def test_rewrite_within_the_racy_window_is_never_served_stale(tmp_path: Path, hashed_files: list[int]) -> None:
    """同一时间戳下的连续改写可能不改任何一项 stat 标识；刚写的文件不入缓存，所以每次都读到最新内容。"""

    target = tmp_path / "sheet.png"
    for payload in (b"aaaa", b"bbbb", b"cccc"):
        target.write_bytes(payload)
        assert sha256_file(target) == hashlib.sha256(payload).hexdigest()

    assert len(hashed_files) == 3
    assert FILE_DIGEST_RACY_WINDOW_NS > 0


def test_same_size_rewrite_preserving_mtime_invalidates_digest(tmp_path: Path) -> None:
    target = tmp_path / "sheet.png"
    target.write_bytes(b"new")
    stamp = 1_700_000_000_000_000_000
    os.utime(target, ns=(stamp, stamp))
    current = target.stat()
    # 模拟等长改写前的 stat，避免依赖测试文件系统的时间戳精度。
    before = os.stat_result(current, {"st_mtime_ns": current.st_mtime_ns, "st_ctime_ns": current.st_ctime_ns - 1})
    content_digest.remember_file_digest(before, hashlib.sha256(b"old").hexdigest())
    assert sha256_file(target) == hashlib.sha256(b"new").hexdigest()
