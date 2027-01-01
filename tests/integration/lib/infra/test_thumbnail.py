"""随包 ffmpeg 真实抽取首帧缩略图与尾帧。"""

from pathlib import Path

import pytest
from PIL import Image

from lib.infra.thumbnail import extract_video_frame_before, extract_video_last_frame, extract_video_thumbnail
from tests.factories import run_bundled_ffmpeg


@pytest.fixture
def red_then_blue_video(tmp_path: Path) -> Path:
    """前 1 秒纯红、后 1 秒纯蓝的 64x64 视频：首帧红、尾帧蓝。"""
    path = tmp_path / "red_then_blue.mp4"
    run_bundled_ffmpeg(
        "-filter_complex",
        "color=c=red:s=64x64:d=1:r=10[a];color=c=blue:s=64x64:d=1:r=10[b];[a][b]concat=n=2:v=1:a=0",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(path),
    )
    return path


def _dominant_channel(image_path: Path) -> str:
    with Image.open(image_path) as image:
        pixel = image.convert("RGB").getpixel((32, 32))
    assert isinstance(pixel, tuple)
    red, green, blue = pixel[:3]
    return max((("red", red), ("green", green), ("blue", blue)), key=lambda item: item[1])[0]


class TestExtractVideoThumbnail:
    async def test_extracts_first_frame(self, tmp_path: Path, red_then_blue_video: Path):
        thumbnail_path = tmp_path / "sub" / "dir" / "thumb.jpg"

        result = await extract_video_thumbnail(red_then_blue_video, thumbnail_path)

        assert result == thumbnail_path
        assert _dominant_channel(thumbnail_path) == "red"

    @pytest.mark.parametrize(
        ("source_size", "expected"),
        [("1920x1080", (1280, 720)), ("1080x1920", (720, 1280)), ("64x48", (64, 48))],
    )
    async def test_long_edge_is_capped_without_upscaling(
        self, tmp_path: Path, source_size: str, expected: tuple[int, int]
    ):
        video = tmp_path / "source.mp4"
        run_bundled_ffmpeg(
            "-f", "lavfi", "-i", f"color=c=red:s={source_size}:d=0.2:r=10", "-c:v", "libx264", str(video)
        )  # fmt: skip

        result = await extract_video_thumbnail(video, tmp_path / "thumb.jpg")

        assert result is not None
        with Image.open(result) as image:
            assert image.format == "JPEG"
            assert image.size == expected

    async def test_returns_none_for_missing_video(self, tmp_path: Path):
        result = await extract_video_thumbnail(tmp_path / "missing.mp4", tmp_path / "thumb.jpg")
        assert result is None

    async def test_returns_none_when_ffmpeg_fails(self, tmp_path: Path):
        bad_video = tmp_path / "bad.mp4"
        bad_video.write_text("not a video", encoding="utf-8")
        result = await extract_video_thumbnail(bad_video, tmp_path / "thumb.jpg")
        assert result is None


class TestExtractVideoLastFrame:
    async def test_uses_counted_stream_even_if_another_stream_is_larger(self, tmp_path: Path):
        video = tmp_path / "multiple.mp4"
        run_bundled_ffmpeg(
            "-f",
            "lavfi",
            "-i",
            "color=red:s=64x64:d=0.3:r=10",
            "-f",
            "lavfi",
            "-i",
            "color=blue:s=128x128:d=0.5:r=10",
            "-map",
            "0:v",
            "-map",
            "1:v",
            "-disposition:v:0",
            "0",
            "-disposition:v:1",
            "default",
            "-c:v",
            "libx264",
            str(video),
        )
        out = tmp_path / "last.png"
        assert await extract_video_last_frame(video, out) == out
        assert _dominant_channel(out) == "red"

    async def test_extracts_last_frame(self, tmp_path: Path, red_then_blue_video: Path):
        out = tmp_path / "sub" / "dir" / "last.png"

        result = await extract_video_last_frame(red_then_blue_video, out)

        assert result == out
        assert _dominant_channel(out) == "blue"

    async def test_returns_none_for_missing_video(self, tmp_path: Path):
        result = await extract_video_last_frame(tmp_path / "missing.mp4", tmp_path / "last.png")
        assert result is None

    async def test_returns_none_for_corrupt_video(self, tmp_path: Path):
        bad_video = tmp_path / "bad.mp4"
        bad_video.write_text("not a video", encoding="utf-8")
        result = await extract_video_last_frame(bad_video, tmp_path / "last.png")
        assert result is None


class TestExtractVideoFrameBefore:
    @pytest.mark.parametrize(
        ("end_seconds", "suffix", "expected_color", "expected_format"),
        [
            (0.5, ".png", "red", "PNG"),
            (1.0, ".png", "red", "PNG"),
            (1.5, ".png", "blue", "PNG"),
            (1.5, ".jpg", "blue", "JPEG"),
            (2.5, ".png", "blue", "PNG"),
        ],
    )
    async def test_extracts_last_frame_before_end_timestamp(
        self,
        tmp_path: Path,
        red_then_blue_video: Path,
        end_seconds: float,
        suffix: str,
        expected_color: str,
        expected_format: str,
    ):
        out = tmp_path / "sub" / f"frame_{end_seconds}{suffix}"

        result = await extract_video_frame_before(red_then_blue_video, out, end_seconds)

        assert result == out
        assert _dominant_channel(out) == expected_color
        with Image.open(out) as image:
            assert image.format == expected_format

    async def test_returns_none_for_non_positive_timestamp_missing_or_corrupt_video(
        self, tmp_path: Path, red_then_blue_video: Path
    ):
        assert await extract_video_frame_before(red_then_blue_video, tmp_path / "zero.png", 0.0) is None
        assert await extract_video_frame_before(tmp_path / "missing.mp4", tmp_path / "missing.png", 1.0) is None

        bad_video = tmp_path / "bad.mp4"
        bad_video.write_text("not a video", encoding="utf-8")
        assert await extract_video_frame_before(bad_video, tmp_path / "bad.png", 1.0) is None

    async def test_falls_back_when_mid_stream_resolution_changes(self, tmp_path: Path):
        part1 = tmp_path / "part1.mp4"
        part2 = tmp_path / "part2.mp4"
        concat_list = tmp_path / "concat.txt"
        combined = tmp_path / "combined.mp4"
        run_bundled_ffmpeg(
            "-f", "lavfi", "-i", "color=c=red:s=160x90:d=1:r=10", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(part1)
        )
        run_bundled_ffmpeg(
            "-f", "lavfi", "-i", "color=c=blue:s=320x180:d=1:r=10", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(part2)
        )
        concat_list.write_text(f"file '{part1.name}'\nfile '{part2.name}'\n", encoding="utf-8")
        run_bundled_ffmpeg("-f", "concat", "-safe", "0", "-i", str(concat_list), "-c", "copy", str(combined))

        out = tmp_path / "before_resolution_change.png"
        result = await extract_video_frame_before(combined, out, 1.0)

        assert result == out
        assert _dominant_channel(out) == "red"
