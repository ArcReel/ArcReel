"""用随包 ffmpeg 解码 HEIC / HEIF 图片并读取整幅图的尺寸。"""

import re
import subprocess
from pathlib import Path

from lib.infra.ffmpeg import FfmpegUnavailableError, ffmpeg_executable, local_file_input

HEIF_MIME_TYPES = frozenset({"image/heic", "image/heif"})


def decode_heif_dimensions(source: Path | bytes) -> tuple[int, int]:
    """分块 HEIF 需要可定位的输入，由 ffmpeg 自动拼合主图的视频流。"""
    if isinstance(source, Path):
        input_args = local_file_input(source)
        content = None
    else:
        input_args = ["-protocol_whitelist", "cache,pipe", "-read_ahead_limit", "-1", "-i", "cache:pipe:0"]
        content = source
    try:
        frames = subprocess.run(
            [
                ffmpeg_executable(),
                "-nostdin",
                "-v",
                "error",
                "-xerror",
                "-abort_on",
                "empty_output",
                "-f",
                "mov",
                *input_args,
                "-an",
                "-sn",
                "-dn",
                "-f",
                "framecrc",
                "pipe:1",
            ],
            input=content,
            capture_output=True,
            check=True,
            timeout=30,
        )
    except (FfmpegUnavailableError, subprocess.SubprocessError) as exc:
        raise ValueError("invalid HEIF image") from exc
    dimensions = re.search(rb"^#dimensions 0: (\d+)x(\d+)\r?$", frames.stdout, re.MULTILINE)
    if dimensions is None or not any(line and not line.startswith(b"#") for line in frames.stdout.splitlines()):
        raise ValueError("missing HEIF image dimensions")
    return int(dimensions[1]), int(dimensions[2])
