"""按需图片缩略图：宽度吸附、WebP 编码、原图回退与磁盘缓存。"""

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from PIL import Image

from lib.infra.image_thumbnails import (
    ensure_image_thumbnail,
    snap_thumbnail_width,
)


def _write_image(path: Path, size: tuple[int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, (255, 0, 0)).save(path, format="PNG")
    return path


def _thumb(source: Path, cache_dir: Path, width: int, key: str = "storyboards/a.png"):
    return ensure_image_thumbnail(source, source.stat(), cache_dir=cache_dir, source_key=key, width=width)


def _replace_source(source: Path, size: tuple[int, int], mtime_ns: int) -> None:
    _write_image(source, size)
    os.utime(source, ns=(mtime_ns, mtime_ns))


def test_worker_holding_a_stale_source_stat_publishes_nothing(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    source = _write_image(tmp_path / "src" / "a.png", (1000, 500))
    os.utime(source, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    stale_stat = source.stat()
    _replace_source(source, (1200, 600), 1_700_000_100_000_000_000)
    current = _thumb(source, cache_dir, 320)
    assert current is not None

    stale = ensure_image_thumbnail(source, stale_stat, cache_dir=cache_dir, source_key="storyboards/a.png", width=320)

    assert stale is None
    assert sorted(path.name for path in current[0].parent.iterdir()) == [current[0].name]


def test_pruning_keeps_the_version_the_source_currently_has(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_dir = tmp_path / "cache"
    source = _write_image(tmp_path / "src" / "a.png", (1000, 500))
    os.utime(source, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    stale_stat = source.stat()
    newer: list[Path] = []
    real_replace = os.replace

    def _publish_then_source_changes(src, dst) -> None:
        real_replace(src, dst)
        monkeypatch.setattr(os, "replace", real_replace)
        _replace_source(source, (1200, 600), 1_700_000_100_000_000_000)
        result = _thumb(source, cache_dir, 320)
        assert result is not None
        newer.append(result[0])

    monkeypatch.setattr(os, "replace", _publish_then_source_changes)

    ensure_image_thumbnail(source, stale_stat, cache_dir=cache_dir, source_key="storyboards/a.png", width=320)

    assert newer[0].exists()


def test_concurrent_generation_of_the_same_key_yields_one_complete_file(tmp_path: Path) -> None:
    source = _write_image(tmp_path / "src" / "a.png", (1000, 500))
    cache_dir = tmp_path / "cache"
    barrier = threading.Barrier(8)

    def _generate(_index: int):
        barrier.wait()
        return _thumb(source, cache_dir, 320)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_generate, range(8)))

    assert all(result is not None for result in results)
    paths = {result[0] for result in results if result is not None}
    assert len(paths) == 1
    (path,) = paths
    assert [entry.name for entry in path.parent.iterdir()] == [path.name]
    with Image.open(path) as thumbnail:
        thumbnail.load()
        assert thumbnail.size == (320, 160)


def test_width_ignores_leading_zeroes_beyond_integer_digit_limit():
    zeros = "0" * 5000
    assert snap_thumbnail_width(zeros) is None
    assert snap_thumbnail_width(zeros + "1") == 160
    assert snap_thumbnail_width("9" * 5000) == 1280
