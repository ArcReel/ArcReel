"""剪映草稿素材的轻量文件头探测：直接读取 MP4 盒结构、常见静图与 WAV/FLAC 头信息，跳过逐文件加载 libmediainfo。

任何非常规容器、旋转/非方形像素矩阵、分片 MP4、动图或解析异常一律返回 ``None``，
由调用方自动回退到 ``pyJianYingDraft.VideoMaterial`` / ``AudioMaterial`` 保证结果一致。
"""

import os
import struct
import wave
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Literal

from PIL import Image, UnidentifiedImageError

_PHOTO_DURATION_US = 10_800_000_000
"""与 ``pyJianYingDraft.VideoMaterial`` 对静态图片约定的 3 小时默认时长保持一致。"""

_MAX_MOOV_BYTES = 16 * 1024 * 1024
_MAX_TOP_LEVEL_BOXES = 1024
_IDENTITY_MATRIX = (0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)

_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"})
_IMAGE_FORMATS = frozenset({"PNG", "JPEG", "WEBP", "BMP", "TIFF"})
_MP4_VIDEO_SUFFIXES = frozenset({".mp4", ".m4v", ".mov"})
_MP4_AUDIO_SUFFIXES = frozenset({".m4a", ".mp4", ".mov"})


@dataclass(frozen=True, slots=True)
class ProbedVideoMedia:
    material_type: Literal["video", "photo"]
    width: int
    height: int
    duration_us: int


@dataclass(frozen=True, slots=True)
class ProbedAudioMedia:
    duration_us: int


@dataclass(frozen=True, slots=True)
class _TkhdInfo:
    duration: int | None
    width: int
    height: int
    has_fractional_dimensions: bool
    is_identity_matrix: bool


@dataclass(frozen=True, slots=True)
class _Mp4MoovSummary:
    mvhd_timescale: int
    mvhd_duration: int | None
    has_video: bool
    has_audio: bool
    video_tkhd: _TkhdInfo | None
    video_stsd_size: tuple[int, int] | None
    audio_tkhd_duration: int | None


def _duration_us_from_units(units: int, timescale: int) -> int | None:
    if units <= 0 or timescale <= 0:
        return None
    # 与 pymediainfo（毫秒）及 pyJianYingDraft（int(round(ms * 1e3))）保持同口径取整。
    duration_us = round(units * 1000 / timescale) * 1000
    return duration_us if duration_us > 0 else None


def _iter_boxes(data: bytes, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    pos = start
    while pos + 8 <= end:
        size, box_type = struct.unpack_from(">I4s", data, pos)
        header_size = 8
        if size == 1:
            if pos + 16 > end:
                return
            size = struct.unpack_from(">Q", data, pos + 8)[0]
            header_size = 16
        elif size == 0:
            size = end - pos
        if size < header_size or pos + size > end:
            return
        yield box_type, pos + header_size, pos + size
        pos += size


def _read_moov_bytes(handle: BinaryIO) -> bytes | None:
    file_size = os.fstat(handle.fileno()).st_size
    if file_size < 8:
        return None
    pos = 0
    for _ in range(_MAX_TOP_LEVEL_BOXES):
        if pos + 8 > file_size:
            return None
        handle.seek(pos)
        header = handle.read(8)
        if len(header) != 8:
            return None
        size, box_type = struct.unpack(">I4s", header)
        header_size = 8
        if size == 1:
            ext = handle.read(8)
            if len(ext) != 8:
                return None
            size = struct.unpack(">Q", ext)[0]
            header_size = 16
        elif size == 0:
            size = file_size - pos
        if size < header_size or pos + size > file_size:
            return None
        if box_type == b"moov":
            payload_size = size - header_size
            if payload_size <= 0 or payload_size > _MAX_MOOV_BYTES:
                return None
            payload = handle.read(payload_size)
            return payload if len(payload) == payload_size else None
        pos += size
        if pos >= file_size:
            return None
    return None


def _parse_mvhd(data: bytes, start: int, end: int) -> tuple[int, int | None] | None:
    if start >= end:
        return None
    version = data[start]
    if version == 0:
        if start + 20 > end:
            return None
        timescale, raw_duration = struct.unpack_from(">II", data, start + 12)
        duration = None if raw_duration in {0, 0xFFFFFFFF} else raw_duration
        return timescale, duration
    if version == 1:
        if start + 32 > end:
            return None
        timescale, raw_duration = struct.unpack_from(">IQ", data, start + 20)
        duration = None if raw_duration in {0, 0xFFFFFFFFFFFFFFFF} else raw_duration
        return timescale, duration
    return None


def _parse_tkhd(data: bytes, start: int, end: int) -> _TkhdInfo | None:
    if start >= end:
        return None
    version = data[start]
    if version == 0:
        base = 24
        if start + base + 60 > end:
            return None
        raw_duration = struct.unpack_from(">I", data, start + 20)[0]
        duration = None if raw_duration in {0, 0xFFFFFFFF} else raw_duration
    elif version == 1:
        base = 36
        if start + base + 60 > end:
            return None
        raw_duration = struct.unpack_from(">Q", data, start + 28)[0]
        duration = None if raw_duration in {0, 0xFFFFFFFFFFFFFFFF} else raw_duration
    else:
        return None
    matrix = struct.unpack_from(">9i", data, start + base + 16)
    width_fp, height_fp = struct.unpack_from(">II", data, start + base + 52)
    return _TkhdInfo(
        duration=duration,
        width=width_fp >> 16,
        height=height_fp >> 16,
        has_fractional_dimensions=((width_fp & 0xFFFF) != 0 or (height_fp & 0xFFFF) != 0),
        is_identity_matrix=(matrix == _IDENTITY_MATRIX),
    )


def _parse_video_stsd_size(data: bytes, start: int, end: int) -> tuple[int, int] | None:
    # FullBox header (4) + entry_count (4) + VisualSampleEntry prefix (32) + width(2) + height(2)
    if start + 8 > end:
        return None
    entry_count = struct.unpack_from(">I", data, start + 4)[0]
    if entry_count < 1:
        return None
    entry_start = start + 8
    if entry_start + 36 > end:
        return None
    entry_size = struct.unpack_from(">I", data, entry_start)[0]
    if entry_size < 36 or entry_start + entry_size > end:
        return None
    width, height = struct.unpack_from(">HH", data, entry_start + 32)
    return (width, height) if width > 0 and height > 0 else None


def _parse_trak(data: bytes, start: int, end: int) -> tuple[bytes | None, _TkhdInfo | None, tuple[int, int] | None]:
    handler_type: bytes | None = None
    tkhd: _TkhdInfo | None = None
    stsd_size: tuple[int, int] | None = None
    for box_type, cs, ce in _iter_boxes(data, start, end):
        if box_type == b"tkhd":
            tkhd = _parse_tkhd(data, cs, ce)
        elif box_type == b"mdia":
            for mtype, ms, me in _iter_boxes(data, cs, ce):
                if mtype == b"hdlr":
                    if ms + 12 <= me:
                        handler_type = data[ms + 8 : ms + 12]
                elif mtype == b"minf":
                    for ntype, ns, ne in _iter_boxes(data, ms, me):
                        if ntype == b"stbl":
                            for stype, ss, se in _iter_boxes(data, ns, ne):
                                if stype == b"stsd":
                                    stsd_size = _parse_video_stsd_size(data, ss, se)
    return handler_type, tkhd, stsd_size


def _probe_mp4_moov(path: Path) -> _Mp4MoovSummary | None:
    try:
        with path.open("rb") as handle:
            moov = _read_moov_bytes(handle)
    except OSError:
        return None
    if moov is None:
        return None

    mvhd_timescale = 0
    mvhd_duration: int | None = None
    has_video = False
    has_audio = False
    video_tkhd: _TkhdInfo | None = None
    video_stsd_size: tuple[int, int] | None = None
    audio_tkhd_duration: int | None = None

    for box_type, cs, ce in _iter_boxes(moov, 0, len(moov)):
        if box_type == b"mvex":
            # 分片 MP4 的实际时长分布在后续 moof/trun 盒中，回退给 pymediainfo。
            return None
        if box_type == b"mvhd":
            parsed = _parse_mvhd(moov, cs, ce)
            if parsed is None:
                return None
            mvhd_timescale, mvhd_duration = parsed
        elif box_type == b"trak":
            handler_type, tkhd, stsd_size = _parse_trak(moov, cs, ce)
            if handler_type == b"vide" and not has_video:
                has_video = True
                video_tkhd = tkhd
                video_stsd_size = stsd_size
            elif handler_type == b"soun" and not has_audio:
                has_audio = True
                audio_tkhd_duration = tkhd.duration if tkhd is not None else None

    if mvhd_timescale <= 0:
        return None
    return _Mp4MoovSummary(
        mvhd_timescale=mvhd_timescale,
        mvhd_duration=mvhd_duration,
        has_video=has_video,
        has_audio=has_audio,
        video_tkhd=video_tkhd,
        video_stsd_size=video_stsd_size,
        audio_tkhd_duration=audio_tkhd_duration,
    )


_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_MAX_PNG_PRE_IDAT_CHUNKS = 64


def _probe_png(path: Path) -> ProbedVideoMedia | None:
    try:
        with path.open("rb") as handle:
            head = handle.read(33)
            if len(head) < 33 or head[:8] != _PNG_SIGNATURE:
                return None
            ihdr_len, ihdr_type = struct.unpack_from(">I4s", head, 8)
            if ihdr_len != 13 or ihdr_type != b"IHDR":
                return None
            width, height = struct.unpack_from(">II", head, 16)
            if width <= 0 or height <= 0:
                return None
            # 检查 IDAT 之前是否包含 APNG 动画块 acTL；若为动图则回退给 pymediainfo。
            for _ in range(_MAX_PNG_PRE_IDAT_CHUNKS):
                chunk_hdr = handle.read(8)
                if len(chunk_hdr) != 8:
                    return None
                chunk_len, chunk_type = struct.unpack(">I4s", chunk_hdr)
                if chunk_type == b"acTL":
                    return None
                if chunk_type == b"IDAT":
                    return ProbedVideoMedia(
                        material_type="photo",
                        width=width,
                        height=height,
                        duration_us=_PHOTO_DURATION_US,
                    )
                if chunk_type == b"IEND":
                    return None
                handle.seek(chunk_len + 4, os.SEEK_CUR)
    except OSError:
        return None
    return None


def _probe_image(path: Path) -> ProbedVideoMedia | None:
    if path.suffix.lower() == ".png":
        probed = _probe_png(path)
        if probed is not None:
            return probed
    try:
        with Image.open(path) as image:
            if image.format not in _IMAGE_FORMATS:
                return None
            if getattr(image, "is_animated", False) or getattr(image, "n_frames", 1) != 1:
                return None
            width, height = image.size
    except OSError, UnidentifiedImageError, ValueError:
        return None
    if width <= 0 or height <= 0:
        return None
    return ProbedVideoMedia(
        material_type="photo",
        width=width,
        height=height,
        duration_us=_PHOTO_DURATION_US,
    )


def _probe_mp4_video(path: Path) -> ProbedVideoMedia | None:
    summary = _probe_mp4_moov(path)
    if summary is None or not summary.has_video or summary.video_tkhd is None or summary.video_stsd_size is None:
        return None
    tkhd = summary.video_tkhd
    if not tkhd.is_identity_matrix or tkhd.has_fractional_dimensions:
        return None
    if tkhd.width <= 0 or tkhd.height <= 0 or (tkhd.width, tkhd.height) != summary.video_stsd_size:
        return None
    raw_duration = tkhd.duration if tkhd.duration is not None else summary.mvhd_duration
    if raw_duration is None:
        return None
    duration_us = _duration_us_from_units(raw_duration, summary.mvhd_timescale)
    if duration_us is None:
        return None
    return ProbedVideoMedia(
        material_type="video",
        width=tkhd.width,
        height=tkhd.height,
        duration_us=duration_us,
    )


def _probe_wav(path: Path) -> ProbedAudioMedia | None:
    try:
        with wave.open(str(path), "rb") as reader:
            framerate = reader.getframerate()
            frames = reader.getnframes()
    except EOFError, OSError, wave.Error:
        return None
    duration_us = _duration_us_from_units(frames, framerate)
    return ProbedAudioMedia(duration_us=duration_us) if duration_us is not None else None


def _probe_mp4_audio(path: Path) -> ProbedAudioMedia | None:
    summary = _probe_mp4_moov(path)
    if summary is None or summary.has_video or not summary.has_audio:
        return None
    raw_duration = summary.audio_tkhd_duration if summary.audio_tkhd_duration is not None else summary.mvhd_duration
    if raw_duration is None:
        return None
    duration_us = _duration_us_from_units(raw_duration, summary.mvhd_timescale)
    return ProbedAudioMedia(duration_us=duration_us) if duration_us is not None else None


def _probe_flac(path: Path) -> ProbedAudioMedia | None:
    try:
        with path.open("rb") as handle:
            header = handle.read(42)
    except OSError:
        return None
    if len(header) < 42 or header[:4] != b"fLaC" or (header[4] & 0x7F) != 0:
        return None
    if int.from_bytes(header[5:8], "big") < 34:
        return None
    stream_info = int.from_bytes(header[18:26], "big")
    sample_rate = (stream_info >> 44) & 0xFFFFF
    total_samples = stream_info & 0xFFFFFFFFF
    duration_us = _duration_us_from_units(total_samples, sample_rate)
    return ProbedAudioMedia(duration_us=duration_us) if duration_us is not None else None


def probe_video_media(path: Path) -> ProbedVideoMedia | None:
    """快速探测常见静图与标准 MP4 视频的宽高和时长；不支持或存在异常时返回 ``None`` 以便回退。"""
    suffix = path.suffix.lower()
    if suffix in _IMAGE_SUFFIXES:
        return _probe_image(path)
    if suffix in _MP4_VIDEO_SUFFIXES:
        return _probe_mp4_video(path)
    return None


def probe_audio_media(path: Path) -> ProbedAudioMedia | None:
    """快速探测常见 WAV / M4A / FLAC 音频的时长；含视频轨、不支持或异常时返回 ``None`` 以便回退。"""
    suffix = path.suffix.lower()
    if suffix == ".wav":
        return _probe_wav(path)
    if suffix in _MP4_AUDIO_SUFFIXES:
        return _probe_mp4_audio(path)
    if suffix == ".flac":
        return _probe_flac(path)
    return None


__all__ = [
    "ProbedAudioMedia",
    "ProbedVideoMedia",
    "probe_audio_media",
    "probe_video_media",
]
