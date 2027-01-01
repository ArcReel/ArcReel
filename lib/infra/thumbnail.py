"""视频帧提取（首帧缩略图 / 尾帧）"""

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from lib.infra.async_thread import run_sync_transaction
from lib.infra.ffmpeg import FfmpegUnavailableError, ffmpeg_executable, local_file_input
from lib.infra.media_probe import MediaProbeError, probe_media
from lib.infra.subprocess_deadline import (
    DEFAULT_TERMINATE_GRACE_SECONDS,
    Spawner,
    SubprocessDeadlineExceeded,
    run_with_deadline,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FrameExtractionDeadlines:
    """ffmpeg 子进程按操作分档的 deadline（秒）。"""

    probe: float = 30.0
    """只解复用读包数（媒体探测）。"""
    extract: float = 120.0
    """抽取单帧（首帧缩略图 / 按帧号定位）。"""
    count_frames: float = 300.0
    """全量解码计帧。"""
    grace: float = DEFAULT_TERMINATE_GRACE_SECONDS
    """terminate 后等待退出的宽限期，超出即 kill。"""


DEFAULT_DEADLINES = FrameExtractionDeadlines()

VIDEO_THUMBNAIL_MAX_EDGE = 1280
VIDEO_THUMBNAIL_SCALE_FILTER = (
    f"scale=w='if(gte(iw,ih),min({VIDEO_THUMBNAIL_MAX_EDGE},iw),-2)'"
    f":h='if(gte(iw,ih),-2,min({VIDEO_THUMBNAIL_MAX_EDGE},ih))'"
)


async def extract_video_thumbnail(
    video_path: Path,
    thumbnail_path: Path,
    *,
    deadlines: FrameExtractionDeadlines = DEFAULT_DEADLINES,
    spawn: Spawner | None = None,
) -> Path | None:
    """
    使用 ffmpeg 提取视频第一帧作为 JPEG 缩略图，长边缩到不超过 ``VIDEO_THUMBNAIL_MAX_EDGE``（不放大）。

    Args:
        video_path: 视频文件路径
        thumbnail_path: 输出缩略图路径

    Returns:
        缩略图路径（成功）或 None（失败 / 随包 ffmpeg 不可用）

    Note:
        随包 ffmpeg 不可用时返回 None，让调用方走「不写 video_thumbnail
        字段」的现有分支；前端 ``<video poster>`` 在 poster 为空时浏览器会
        原生从视频流取首帧渲染，无需 server-side placeholder。
    """
    if not await asyncio.to_thread(video_path.exists):
        return None

    try:
        ffmpeg = await asyncio.to_thread(ffmpeg_executable)
    except FfmpegUnavailableError as exc:
        logger.info("随包 ffmpeg 不可用，跳过缩略图提取（前端将原生取首帧）：%s", exc)
        return None

    await asyncio.to_thread(thumbnail_path.parent.mkdir, parents=True, exist_ok=True)

    try:
        written = await _run_ffmpeg_to_output(
            [
                ffmpeg,
                "-nostdin",
                "-y",
                *local_file_input(video_path),
                "-vframes",
                "1",
                "-vf",
                VIDEO_THUMBNAIL_SCALE_FILTER,
                "-q:v",
                "2",
            ],
            thumbnail_path,
            deadlines=deadlines,
            spawn=spawn,
        )
        return thumbnail_path if written else None
    except Exception:
        logger.warning("提取视频缩略图失败: %s", video_path, exc_info=True)
        return None


async def _probe_frame_count(
    ffmpeg: str,
    video_path: Path,
    *,
    count_frames: bool,
    deadlines: FrameExtractionDeadlines,
    spawn: Spawner | None,
) -> int | None:
    """
    读取首个视频流的帧数。

    count_frames=False：只解复用数视频包，快，但少数编码的包数与帧数不一致。
    count_frames=True：全量解码计帧，精确但慢。
    """
    if not count_frames:
        try:
            probe = await probe_media(video_path, deadline_seconds=deadlines.probe, grace=deadlines.grace, spawn=spawn)
        except MediaProbeError, OSError:
            return None
        video = probe.first_stream("video")
        return video.packet_count if video is not None else None

    try:
        result = await run_with_deadline(
            [
                ffmpeg,
                "-nostdin",
                "-hide_banner",
                "-v",
                "error",
                "-nostats",
                "-progress",
                "pipe:1",
                *local_file_input(video_path),
                "-map",
                "0:v:0",
                "-f",
                "null",
                "-",
            ],
            deadline_seconds=deadlines.count_frames,
            grace=deadlines.grace,
            capture_stdout=True,
            spawn=spawn,
        )
    except SubprocessDeadlineExceeded:
        logger.warning("解码计帧超时: %s", video_path)
        return None
    except OSError:
        return None

    if result.returncode != 0:
        return None

    frames = [line.removeprefix("frame=") for line in result.stdout.decode().splitlines() if line.startswith("frame=")]
    try:
        return int(frames[-1]) if frames else None
    except ValueError:
        return None


async def _run_ffmpeg_to_output(
    args: list[str],
    output_path: Path,
    *,
    deadlines: FrameExtractionDeadlines,
    spawn: Spawner | None,
) -> bool:
    """ffmpeg 先写同目录的独立临时文件（每次调用唯一），成功且非空才原子替换 ``output_path``；失败或超时不动已有产物。

    ``args`` 为不含输出路径的 ffmpeg 参数。
    """
    temp_path = output_path.with_name(f".{output_path.stem}.{uuid4().hex}.tmp{output_path.suffix}")

    result = await run_with_deadline(
        [*args, str(temp_path)],
        deadline_seconds=deadlines.extract,
        grace=deadlines.grace,
        cleanup_paths=[temp_path],
        spawn=spawn,
    )

    return await run_sync_transaction(_promote_temp_output, result.returncode == 0, temp_path, output_path)


def _promote_temp_output(succeeded: bool, temp_path: Path, output_path: Path) -> bool:
    """ffmpeg 成功且临时文件非空时原子替换 ``output_path``；无论结果都清掉临时文件。"""
    try:
        if not succeeded or not temp_path.exists() or temp_path.stat().st_size < 1:
            return False
        temp_path.replace(output_path)
        return True
    finally:
        temp_path.unlink(missing_ok=True)


async def _extract_frame_at_index(
    ffmpeg: str,
    video_path: Path,
    output_path: Path,
    frame_index: int,
    *,
    deadlines: FrameExtractionDeadlines,
    spawn: Spawner | None,
) -> bool:
    return await _run_ffmpeg_to_output(
        [
            ffmpeg,
            "-nostdin",
            "-y",
            *local_file_input(video_path),
            "-map",
            "0:v:0",
            "-vf",
            f"select='eq(n\\,{frame_index})'",
            "-fps_mode",
            "vfr",
            "-frames:v",
            "1",
        ],
        output_path,
        deadlines=deadlines,
        spawn=spawn,
    )


async def extract_video_last_frame(
    video_path: Path,
    output_path: Path,
    *,
    deadlines: FrameExtractionDeadlines = DEFAULT_DEADLINES,
    spawn: Spawner | None = None,
) -> Path | None:
    """
    提取视频最后一帧作为 PNG 图片。

    先取得总帧数，再用 select 滤镜定位最后一帧，避免 ``-sseof`` 的时间戳近似问题。

    优化：优先只解复用数视频包（快），按该帧号抽不出时回退到全量解码计帧（精确但慢）。

    Args:
        video_path: 视频文件路径
        output_path: 输出图片路径（建议 .png）

    Returns:
        输出路径（成功）或 None（失败 / 随包 ffmpeg 不可用）
    """
    if not await asyncio.to_thread(video_path.exists):
        return None

    try:
        ffmpeg = await asyncio.to_thread(ffmpeg_executable)
    except FfmpegUnavailableError as exc:
        logger.info("随包 ffmpeg 不可用，跳过尾帧提取：%s", exc)
        return None

    await asyncio.to_thread(output_path.parent.mkdir, parents=True, exist_ok=True)

    total_frames = await _probe_frame_count(ffmpeg, video_path, count_frames=False, deadlines=deadlines, spawn=spawn)
    try:
        if (
            total_frames is not None
            and total_frames > 0
            and await _extract_frame_at_index(
                ffmpeg, video_path, output_path, total_frames - 1, deadlines=deadlines, spawn=spawn
            )
        ):
            return output_path

        total_frames = await _probe_frame_count(ffmpeg, video_path, count_frames=True, deadlines=deadlines, spawn=spawn)
        if total_frames is None or total_frames < 1:
            return None
        if not await _extract_frame_at_index(
            ffmpeg, video_path, output_path, total_frames - 1, deadlines=deadlines, spawn=spawn
        ):
            return None

        return output_path
    except Exception:
        logger.warning("提取视频尾帧失败: %s", video_path, exc_info=True)
        return None


async def extract_video_frame_before(
    video_path: Path,
    output_path: Path,
    end_seconds: float,
    *,
    deadlines: FrameExtractionDeadlines = DEFAULT_DEADLINES,
    spawn: Spawner | None = None,
) -> Path | None:
    """
    提取源时间 ``end_seconds`` 之前的最后一帧，即播放到这个出点时停留的画面。

    从出点前 1 秒处定位后顺序解码，丢掉起点不早于出点的帧，将这不超过 1 秒的窗口逆序后仅编码写出第 1 帧，
    即出点前的最后一帧，避免对窗口内每一帧都做一次图片编码与覆盖写盘。

    Returns:
        输出路径（成功）或 None（失败 / 随包 ffmpeg 不可用）
    """
    if end_seconds <= 0 or not await asyncio.to_thread(video_path.exists):
        return None

    try:
        ffmpeg = await asyncio.to_thread(ffmpeg_executable)
    except FfmpegUnavailableError as exc:
        logger.info("随包 ffmpeg 不可用，跳过出点帧提取：%s", exc)
        return None

    await asyncio.to_thread(output_path.parent.mkdir, parents=True, exist_ok=True)
    seek = max(0.0, end_seconds - 1.0)
    common_args = [
        ffmpeg,
        "-nostdin",
        "-y",
        "-ss",
        f"{seek:.6f}",
        *local_file_input(video_path),
        "-map",
        "0:v:0",
    ]
    trim = f"trim=end={end_seconds - seek:.6f}"
    try:
        # 优先逆序后只编码写出第 1 帧；流内参数变化会触发滤镜重建导致 reverse 清空缓冲，此时回退逐帧覆盖。
        written = await _run_ffmpeg_to_output(
            [*common_args, "-vf", f"{trim},reverse", "-fps_mode", "vfr", "-frames:v", "1", "-update", "1"],
            output_path,
            deadlines=deadlines,
            spawn=spawn,
        ) or await _run_ffmpeg_to_output(
            [*common_args, "-vf", trim, "-fps_mode", "passthrough", "-update", "1"],
            output_path,
            deadlines=deadlines,
            spawn=spawn,
        )
        return output_path if written else None
    except Exception:
        logger.warning("提取视频出点帧失败: %s", video_path, exc_info=True)
        return None
