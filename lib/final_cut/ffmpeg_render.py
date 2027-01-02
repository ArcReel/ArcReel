"""用随包 ffmpeg 执行成片的渲染规划，并验收渲染结果。

画面按硬切边界分段渲染：段内每个片段按项目画布缩放补边、规整到固定帧率，取定帧数的源画面后用
边缘帧的静帧补足定格延长与转场借帧的余量缺口，非重叠型转场在片段两端淡入淡出，重叠型转场用
``xfade`` 在切点窗口内交叉过渡；烧入字幕时各段把画面时间平移回成片时间，交给 libass 按整集的 ASS 文档
渲染。各段在有界并发下用同一组编码参数输出，最后按确定顺序以 ``-c copy`` 无损拼接。音频与画面分段
并行准备，整集一次混音编码再与拼好的画面封装，避免各段 AAC 编码的前置填充在段边界产生缝隙与累积偏差：
短时间线直接单次滤镜图混音；多片段时间线把不重叠的音频事件打成最少轨，每条轨分块线性拼出浮点 PCM 后
用 concat 协议送入最终混音与限幅器，把混音复杂度从 O(N²) 降为 O(N)。各路相加后先过限幅器，
高增益音频与原声、旁白叠加也不越过满幅。旁白越界如实渲染：
重叠处同时响起，超出末尾的部分随成片截止。
"""

import asyncio
import contextlib
import heapq
import os
import re
import shutil
import sys
import wave
from collections.abc import Callable, Coroutine, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lib.artifacts.rendered_artifact import creating_render_paths, exceeds_legacy_windows_creation_limit
from lib.final_cut.errors import FinalCutError
from lib.final_cut.render_plan import PlannedClip, RenderPlan, RenderSegment
from lib.final_cut.subtitles import BurnedSubtitle, ass_document
from lib.infra.async_thread import run_sync_transaction
from lib.infra.ffmpeg import local_file_input
from lib.infra.media_probe import MediaProbeError, probe_media
from lib.infra.subprocess_deadline import (
    DEFAULT_TERMINATE_GRACE_SECONDS,
    Spawner,
    SubprocessDeadlineExceeded,
    run_with_deadline,
)
from lib.subtitle_style.font import SUBTITLE_FONT_FILE

AUDIO_SAMPLE_RATE = 48_000

MIX_LIMIT = 0.891251
"""混音限幅器的上限（线性幅度，约 −1 dBFS），给 AAC 编码的峰值过冲留出余量。"""

ACCEPTANCE_TOLERANCE_SECONDS = 0.1
"""验收时音视频流时长与剪辑时间线时长之间允许的最大偏差。"""

SUBTITLE_DOCUMENT = "subtitles.ass"
SUBTITLE_FONTS_DIR = "fonts"
"""烧入字幕时 ASS 文档与字体在工作目录里的相对路径；画面渲染以工作目录为当前目录，滤镜参数不必转义路径。"""

_STDERR_TAIL = 2000

_DIRECT_AUDIO_MIX_THRESHOLD = 16
"""有声事件总数不超过该阈值时直接走单进程滤镜图混音，省去临时浮点 WAV 落盘开销。"""

_AUDIO_CHUNK_SIZE = 24
"""单条音频轨分块线性组装时每块最多包含的事件数，同时限制单次 ffmpeg 打开的文件句柄数。"""

_MAX_MIX_INPUTS = 32
"""单次 amix 最多同时混合的轨数；超出时分层归并浮点 WAV，确保句柄数与内存有界。"""

_NARRATION_TAIL_MARGIN_SAMPLES = AUDIO_SAMPLE_RATE // 10
"""旁白排轨时的尾音余量（100 ms）：避免容器探测时长与实际解码尾帧的细微差值切掉旁白尾音。"""

_MAX_INLINE_GAP_SAMPLES = 8 * AUDIO_SAMPLE_RATE
"""块内或块尾直接用 apad 补齐的最大静音间隔（8 秒）；更长间隔改用共享 1 秒静音片由 concat 复播。"""

_MAX_RENDER_WORKERS = 4
"""单次成片渲染的默认并发上限，兼顾多核吞吐与内存/CPU 占用。"""


def _default_max_workers(cpu_count: int | None = None) -> int:
    detected = os.cpu_count() if cpu_count is None else cpu_count
    return min(max(detected or 2, 1), _MAX_RENDER_WORKERS)


def _render_concurrency(
    segment_count: int, *, max_workers: int | None = None, cpu_count: int | None = None
) -> tuple[int, int | None]:
    """计算并发上限与单段 libx264 线程数：避免未知核数或单核异常，也避免多段并发超订 CPU。"""
    detected = os.cpu_count() if cpu_count is None else cpu_count
    effective_cpus = max(detected or 2, 1)
    workers = _default_max_workers(effective_cpus) if max_workers is None else max(max_workers, 1)
    active_video = min(max(segment_count, 0), workers)
    segment_threads = max(1, effective_cpus // active_video) if active_video > 1 else None
    return workers, segment_threads


def _concat_entry(name: str) -> str:
    """按 ffmpeg concat 解复用器规则转义单引号，写出一条 ``file '...'`` 记录。"""
    if "\n" in name or "\r" in name:
        raise ValueError(f"concat entry name must not contain line breaks: {name!r}")
    escaped = name.replace("'", "'\\''")
    return f"file '{escaped}'\n"


@dataclass(frozen=True, slots=True)
class RenderDeadlines:
    """各步 ffmpeg 子进程的 deadline：固定下限加按时长放大的余量（秒）。"""

    floor: float = 120.0
    per_output_second: float = 20.0
    grace: float = DEFAULT_TERMINATE_GRACE_SECONDS

    def for_seconds(self, seconds: float) -> float:
        return self.floor + self.per_output_second * seconds


DEFAULT_RENDER_DEADLINES = RenderDeadlines()


def _base_args(ffmpeg: str) -> list[str]:
    return [ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-loglevel", "error", "-y"]


def _seconds(microseconds: int) -> str:
    return f"{microseconds / 1_000_000:.6f}"


def _frames_seconds(frames: int, fps: int) -> str:
    return f"{frames / fps:.6f}"


def _clip_chain(index: int, planned: PlannedClip, plan: RenderPlan) -> str:
    """一个片段的画面滤镜链：规整画布与帧率，截出所需源画面，两端用边缘帧定格补齐，再加淡入淡出。"""
    profile = plan.profile
    width, height = profile.width, profile.height
    scale_and_pad = [
        f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2",
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black",
        "setsar=1",
        "format=yuv420p",
    ]
    if planned.clip.is_image:
        # 静帧只解码并缩放一帧，再由 tpad 克隆补足所需帧数，避免对同一张图重复做缩放与色彩转换。
        filters = [
            "trim=end_frame=1",
            *scale_and_pad,
            "tpad=stop_mode=clone:stop=-1",
            f"fps={profile.fps}",
            f"trim=end_frame={planned.stream_frames}",
        ]
    else:
        source_frames = planned.lead.source_frames + planned.source_frames + planned.trail.source_frames
        filters = [
            f"fps={profile.fps}",
            *scale_and_pad,
            f"trim=end_frame={max(source_frames, 1)}",
            f"tpad=start_mode=clone:start={planned.lead.freeze_frames}:stop_mode=clone:stop=-1",
            # tpad 的输出不声明帧率，xfade 要求输入是恒定帧率；在无尽的补帧流上重新声明，再按帧数截止。
            f"fps={profile.fps}",
            f"trim=end_frame={planned.stream_frames}",
        ]
    if planned.fade_in is not None:
        filters.append(f"fade=t=in:s=0:n={planned.fade_in.frames}:c={planned.fade_in.color}")
    if planned.fade_out is not None:
        start = planned.stream_frames - planned.fade_out.frames
        filters.append(f"fade=t=out:s={start}:n={planned.fade_out.frames}:c={planned.fade_out.color}")
    return f"[{index}:v:0]{','.join(filters)}[v{index}]"


@dataclass(frozen=True, slots=True)
class NarrationInput:
    """混进整集音频的一段旁白配音：从成片时间 ``start_us`` 起整段播放。"""

    path: Path
    start_us: int
    duration_us: int | None = None


@dataclass(frozen=True, slots=True)
class AudioInput:
    """混进整集音频的一段音频：从音频的 ``source_in_us`` 起取 ``duration_us``，放在成片时间 ``start_us``。

    ``volume`` 已是响度增益乘以片段音量；淡入淡出以微秒计，0 表示不做。
    """

    path: Path
    start_us: int
    source_in_us: int
    duration_us: int
    volume: float
    fade_in_us: int
    fade_out_us: int


def _audio_clip_chain(index: int, clip: AudioInput, start_sample: int, trim_samples: int) -> str:
    filters = [
        f"aresample={AUDIO_SAMPLE_RATE}",
        "aformat=sample_fmts=fltp:channel_layouts=stereo",
        f"atrim=end_sample={trim_samples}",
        "asetpts=PTS-STARTPTS",
        f"volume={clip.volume:.6f}",
    ]
    if clip.fade_in_us > 0:
        filters.append(f"afade=t=in:st=0:d={_seconds(clip.fade_in_us)}")
    if clip.fade_out_us > 0:
        fade_out_start = max(clip.duration_us - clip.fade_out_us, 0)
        filters.append(f"afade=t=out:st={_seconds(fade_out_start)}:d={_seconds(clip.fade_out_us)}")
    if start_sample > 0:
        filters.append(f"adelay=delays={start_sample}S:all=1")
    return f"[{index}:a:0]{','.join(filters)}[a{index}]"


def segment_args(
    ffmpeg: str,
    segment: RenderSegment,
    plan: RenderPlan,
    output: Path,
    *,
    burn_subtitles: bool = False,
    threads: int | None = None,
) -> list[str]:
    """一段片段的画面渲染参数：只含画面，按帧数精确截止。

    ``burn_subtitles`` 时按相对路径引用工作目录里的 ASS 文档与字体，须以工作目录为当前目录运行。
    """
    fps = plan.profile.fps
    inputs: list[str] = []
    chains: list[str] = []
    for index, planned in enumerate(segment.clips):
        if not planned.clip.is_image:
            lead_us = planned.lead.source_frames * 1_000_000 // fps
            inputs += ["-ss", _seconds(max(planned.clip.source_in_us - lead_us, 0))]
        inputs += local_file_input(Path(planned.clip.video_path))
        chains.append(_clip_chain(index, planned, plan))
    label = "[v0]"
    for index, crossfade in enumerate(segment.crossfades, start=1):
        joined = f"[x{index}]"
        chains.append(
            f"{label}[v{index}]xfade=transition={crossfade.effect}:duration={_frames_seconds(crossfade.frames, fps)}"
            f":offset={_frames_seconds(crossfade.offset_frames, fps)}{joined}"
        )
        label = joined
    if burn_subtitles:
        # libass 按画面时间取字幕：先把段内时间平移到成片时间，烧入后再移回段内时间。
        offset = _frames_seconds(segment.start_frame, fps)
        chains.append(
            f"{label}setpts=PTS+{offset}/TB,subtitles=f={SUBTITLE_DOCUMENT}:fontsdir={SUBTITLE_FONTS_DIR},"
            "setpts=PTS-STARTPTS[subtitled]"
        )
        label = "[subtitled]"
    thread_args = ["-threads", str(threads)] if threads is not None and threads > 0 else []
    return [
        *_base_args(ffmpeg),
        *inputs,
        "-filter_complex",
        ";".join(chains),
        "-map",
        label,
        "-an",
        "-sn",
        "-dn",
        "-frames:v",
        str(segment.frames),
        *thread_args,
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(fps),
        "-f",
        "mp4",
        str(output),
    ]


def _samples(frames: int, fps: int) -> int:
    return frames * AUDIO_SAMPLE_RATE // fps


def _audible(planned: PlannedClip) -> bool:
    return planned.clip.volume > 0 and planned.source_frames > 0


@dataclass(frozen=True, slots=True)
class _AudioEvent:
    """时间线采样网格上的一条音频事件。``trim_samples`` 为 None 表示旁白（播放自然时长直至槽位末尾）。"""

    path: Path
    start_sample: int
    end_sample: int
    source_in_us: int | None
    trim_samples: int | None
    volume: float | None
    volume_precision: int = 4
    fade_in_us: int = 0
    fade_out_us: int = 0
    clip_duration_us: int = 0
    packing_margin_samples: int = 0

    def natural_end(self, upper_bound: int) -> int:
        if self.trim_samples is not None:
            return self.end_sample
        return min(upper_bound, self.end_sample + self.packing_margin_samples)


@dataclass(frozen=True, slots=True)
class _LaneChunk:
    """一条非重叠音频轨里的一个线性分块；``silence_seconds_after`` 表示块后需在 concat 列表复播的 1 秒静音片数。"""

    events: tuple[_AudioEvent, ...]
    slot_ends: tuple[int, ...]
    pad_last: bool
    silence_seconds_after: int


@dataclass(frozen=True, slots=True)
class _MixSource:
    """送入最终混音（或中间归并）的一路输入：可直接引用单事件，也可引用已组装的浮点 WAV 或 concat 列表。"""

    start_sample: int
    event: _AudioEvent | None = None
    path: Path | None = None
    is_concat: bool = False


def _read_wav_duration_us(path: Path) -> int | None:
    try:
        with wave.open(str(path), "rb") as wav:
            rate = wav.getframerate()
            if rate <= 0:
                return None
            return wav.getnframes() * 1_000_000 // rate
    except OSError, wave.Error, EOFError:
        return None


async def _resolve_narration_durations(
    narrations: Sequence[NarrationInput],
    *,
    semaphore: asyncio.Semaphore,
    spawn: Spawner | None,
) -> dict[Path, int | None]:
    missing = list(dict.fromkeys(item.path for item in narrations if item.duration_us is None))
    if not missing:
        return {}

    resolved: dict[Path, int | None] = {}

    async def probe_one(path: Path) -> None:
        wav_us = await asyncio.to_thread(_read_wav_duration_us, path)
        if wav_us is not None:
            resolved[path] = wav_us
            return
        async with semaphore:
            try:
                probe = await probe_media(path, spawn=spawn)
            except MediaProbeError:
                resolved[path] = None
                return
        stream = probe.first_stream("audio")
        seconds = stream.duration_seconds if stream and stream.duration_seconds is not None else probe.duration_seconds
        resolved[path] = round(seconds * 1_000_000) if seconds is not None and seconds > 0 else None

    await _run_concurrent([lambda p=path: probe_one(p) for path in missing])
    return resolved


def _collect_audio_events(
    plan: RenderPlan,
    narrations: Sequence[NarrationInput],
    audio_clips: Sequence[AudioInput],
    *,
    narration_durations: dict[Path, int | None],
) -> list[_AudioEvent]:
    fps = plan.profile.fps
    total_samples = _samples(plan.total_frames, fps)
    if total_samples <= 0:
        return []
    events: list[_AudioEvent] = []
    for planned in plan.clips:
        if not _audible(planned):
            continue
        start = _samples(planned.start_frame, fps)
        dur = _samples(planned.source_frames, fps)
        if start >= total_samples or dur <= 0:
            continue
        end = min(start + dur, total_samples)
        events.append(
            _AudioEvent(
                path=Path(planned.clip.video_path),
                start_sample=start,
                end_sample=end,
                source_in_us=planned.clip.source_in_us,
                trim_samples=end - start,
                volume=planned.clip.volume,
                volume_precision=4,
            )
        )
    for narration in narrations:
        start = _samples(plan.profile.frame_at(narration.start_us), fps)
        if start >= total_samples:
            continue
        dur_us = narration.duration_us if narration.duration_us is not None else narration_durations.get(narration.path)
        if dur_us is not None and dur_us <= 0:
            continue
        if dur_us is not None:
            dur = max(1, dur_us * AUDIO_SAMPLE_RATE // 1_000_000)
            end = min(start + dur, total_samples)
        else:
            end = total_samples
        events.append(
            _AudioEvent(
                path=narration.path,
                start_sample=start,
                end_sample=end,
                source_in_us=None,
                trim_samples=None,
                volume=None,
                packing_margin_samples=_NARRATION_TAIL_MARGIN_SAMPLES,
            )
        )
    for item in audio_clips:
        start = item.start_us * AUDIO_SAMPLE_RATE // 1_000_000
        dur = item.duration_us * AUDIO_SAMPLE_RATE // 1_000_000
        if start >= total_samples or dur <= 0:
            continue
        end = min(start + dur, total_samples)
        events.append(
            _AudioEvent(
                path=item.path,
                start_sample=start,
                end_sample=end,
                source_in_us=item.source_in_us,
                trim_samples=end - start,
                volume=item.volume,
                volume_precision=6,
                fade_in_us=item.fade_in_us,
                fade_out_us=item.fade_out_us,
                clip_duration_us=item.duration_us,
            )
        )
    return events


def _pack_audio_lanes(events: Sequence[_AudioEvent]) -> tuple[tuple[_AudioEvent, ...], ...]:
    """把可能重叠的音频事件打到尽量少的非重叠轨上（O(N log K)）。"""
    lanes: list[list[_AudioEvent]] = []
    ready_heap: list[tuple[int, int]] = []
    for event in sorted(events, key=lambda item: (item.start_sample, item.end_sample)):
        if ready_heap and ready_heap[0][0] <= event.start_sample:
            _, lane_index = heapq.heappop(ready_heap)
            lanes[lane_index].append(event)
        else:
            lane_index = len(lanes)
            lanes.append([event])
        heapq.heappush(ready_heap, (event.end_sample + event.packing_margin_samples, lane_index))
    return tuple(tuple(lane) for lane in lanes)


def _plan_lane_chunks(
    lane: Sequence[_AudioEvent],
    total_samples: int,
    *,
    chunk_size: int = _AUDIO_CHUNK_SIZE,
) -> tuple[_LaneChunk, ...]:
    """把单条非重叠轨按事件数和静音间隔切分为有界分块，并算出每个事件的精确采样槽位。"""
    groups: list[list[_AudioEvent]] = []
    current: list[_AudioEvent] = []
    for event in lane:
        if current:
            prev_end = current[-1].natural_end(event.start_sample)
            gap = event.start_sample - prev_end
            if len(current) >= chunk_size or gap > _MAX_INLINE_GAP_SAMPLES:
                groups.append(current)
                current = []
        current.append(event)
    if current:
        groups.append(current)

    chunks: list[_LaneChunk] = []
    for group_index, group in enumerate(groups):
        next_chunk_start = groups[group_index + 1][0].start_sample if group_index + 1 < len(groups) else None
        slot_ends = [group[idx + 1].start_sample for idx in range(len(group) - 1)]
        last = group[-1]
        if next_chunk_start is None:
            last_end = last.end_sample if last.trim_samples is not None else total_samples
            slot_ends.append(last_end)
            chunks.append(
                _LaneChunk(events=tuple(group), slot_ends=tuple(slot_ends), pad_last=False, silence_seconds_after=0)
            )
        else:
            natural_end = last.natural_end(next_chunk_start)
            gap = next_chunk_start - natural_end
            if gap <= _MAX_INLINE_GAP_SAMPLES:
                slot_ends.append(next_chunk_start)
                silence_seconds = 0
            else:
                silence_seconds, rem_samples = divmod(gap, AUDIO_SAMPLE_RATE)
                slot_ends.append(natural_end + rem_samples)
            chunks.append(
                _LaneChunk(
                    events=tuple(group),
                    slot_ends=tuple(slot_ends),
                    pad_last=True,
                    silence_seconds_after=silence_seconds,
                )
            )
    return tuple(chunks)


def _event_input_args(event: _AudioEvent) -> list[str]:
    if event.source_in_us is not None:
        return ["-ss", _seconds(event.source_in_us), *local_file_input(event.path)]
    return local_file_input(event.path)


def _event_filters(
    event: _AudioEvent,
    *,
    slot_samples: int | None,
    pad_to_slot: bool,
    apply_delay: bool,
) -> list[str]:
    filters = [
        f"aresample={AUDIO_SAMPLE_RATE}",
        "aformat=sample_fmts=fltp:channel_layouts=stereo",
    ]
    if event.trim_samples is not None:
        filters.append(f"atrim=end_sample={event.trim_samples}")
        filters.append("asetpts=PTS-STARTPTS")
        assert event.volume is not None
        filters.append(f"volume={event.volume:.{event.volume_precision}f}")
        if event.fade_in_us > 0:
            filters.append(f"afade=t=in:st=0:d={_seconds(event.fade_in_us)}")
        if event.fade_out_us > 0:
            fade_out_start = max(event.clip_duration_us - event.fade_out_us, 0)
            filters.append(f"afade=t=out:st={_seconds(fade_out_start)}:d={_seconds(event.fade_out_us)}")
        if pad_to_slot:
            assert slot_samples is not None
            filters.append(f"apad=whole_len={slot_samples}")
    else:
        filters.append("asetpts=PTS-STARTPTS")
        if slot_samples is not None:
            filters.append(f"atrim=end_sample={slot_samples}")
            if pad_to_slot:
                filters.append(f"apad=whole_len={slot_samples}")
    if apply_delay and event.start_sample > 0:
        filters.append(f"adelay=delays={event.start_sample}S:all=1")
    return filters


def _audio_chunk_args(ffmpeg: str, chunk: _LaneChunk, output: Path) -> list[str]:
    """把一条轨的一个分块线性拼接为无损 32 位浮点 WAV（保留超过 0 dBFS 的峰供最终限幅器处理）。"""
    inputs: list[str] = []
    chains: list[str] = []
    labels: list[str] = []
    last_index = len(chunk.events) - 1
    for index, (event, slot_end) in enumerate(zip(chunk.events, chunk.slot_ends, strict=True)):
        inputs += _event_input_args(event)
        pad_to_slot = index < last_index or chunk.pad_last
        slot_samples = max(slot_end - event.start_sample, 1)
        filters = _event_filters(event, slot_samples=slot_samples, pad_to_slot=pad_to_slot, apply_delay=False)
        label = f"[s{index}]"
        chains.append(f"[{index}:a:0]{','.join(filters)}{label}")
        labels.append(label)
    if len(labels) == 1:
        out_label = labels[0]
    else:
        chains.append(f"{''.join(labels)}concat=n={len(labels)}:v=0:a=1[out]")
        out_label = "[out]"
    return [
        *_base_args(ffmpeg),
        *inputs,
        "-filter_complex",
        ";".join(chains),
        "-map",
        out_label,
        "-threads",
        "1",
        "-c:a",
        "pcm_f32le",
        "-ar",
        str(AUDIO_SAMPLE_RATE),
        "-ac",
        "2",
        "-f",
        "wav",
        str(output),
    ]


def _silence_chunk_args(ffmpeg: str, output: Path) -> list[str]:
    """生成 1 秒 48kHz 立体声浮点静音 WAV，供 concat 列表复播超长静音间隔。"""
    return [
        *_base_args(ffmpeg),
        "-f",
        "lavfi",
        "-i",
        f"anullsrc=r={AUDIO_SAMPLE_RATE}:cl=stereo",
        "-filter_complex",
        f"[0:a]atrim=end_sample={AUDIO_SAMPLE_RATE}[sil]",
        "-map",
        "[sil]",
        "-threads",
        "1",
        "-c:a",
        "pcm_f32le",
        "-ar",
        str(AUDIO_SAMPLE_RATE),
        "-ac",
        "2",
        "-f",
        "wav",
        str(output),
    ]


def _mix_source_input_and_chain(index: int, source: _MixSource) -> tuple[list[str], str, str]:
    label = f"[l{index}]"
    if source.event is not None:
        inputs = _event_input_args(source.event)
        filters = _event_filters(source.event, slot_samples=None, pad_to_slot=False, apply_delay=True)
        return inputs, f"[{index}:a:0]{','.join(filters)}{label}", label
    assert source.path is not None
    inputs = (
        ["-f", "concat", "-safe", "0", *local_file_input(source.path)]
        if source.is_concat
        else local_file_input(source.path)
    )
    filters = ["aformat=sample_fmts=fltp:channel_layouts=stereo"]
    if source.start_sample > 0:
        filters.append(f"adelay=delays={source.start_sample}S:all=1")
    return inputs, f"[{index}:a:0]{','.join(filters)}{label}", label


def _tree_reduce_mix_args(ffmpeg: str, sources: Sequence[_MixSource], total_samples: int, output: Path) -> list[str]:
    """中间归并一批轨为无损 32 位浮点 WAV（不做限幅，保证线性相加的结合律）。"""
    inputs: list[str] = []
    chains: list[str] = []
    labels: list[str] = []
    for index, source in enumerate(sources):
        src_inputs, chain, label = _mix_source_input_and_chain(index, source)
        inputs += src_inputs
        chains.append(chain)
        labels.append(label)
    chains.append(
        f"{''.join(labels)}amix=inputs={len(labels)}:duration=longest:normalize=0:dropout_transition=0,"
        f"atrim=end_sample={total_samples}[mix]"
    )
    return [
        *_base_args(ffmpeg),
        *inputs,
        "-filter_complex",
        ";".join(chains),
        "-map",
        "[mix]",
        "-threads",
        "1",
        "-c:a",
        "pcm_f32le",
        "-ar",
        str(AUDIO_SAMPLE_RATE),
        "-ac",
        "2",
        "-f",
        "wav",
        str(output),
    ]


def _final_lane_mix_args(ffmpeg: str, sources: Sequence[_MixSource], total_samples: int, output: Path) -> list[str]:
    """把各条已组装好的音频轨与底噪静音混音、限幅并一次编码为 AAC。"""
    inputs: list[str] = ["-f", "lavfi", "-i", f"anullsrc=r={AUDIO_SAMPLE_RATE}:cl=stereo"]
    chains = [f"[0:a]atrim=end_sample={total_samples}[base]"]
    labels = ["[base]"]
    for source in sources:
        index = len(labels)
        src_inputs, chain, label = _mix_source_input_and_chain(index, source)
        inputs += src_inputs
        chains.append(chain)
        labels.append(label)
    if len(labels) == 1:
        chains = [f"[0:a]atrim=end_sample={total_samples}[mix]"]
    else:
        chains.append(
            f"{''.join(labels)}amix=inputs={len(labels)}:duration=first:normalize=0:dropout_transition=0,"
            # 只压超限的峰：关闭自动电平，补偿前视延迟以免整条音轨后移。
            f"alimiter=limit={MIX_LIMIT}:level=false:latency=true,"
            f"atrim=end_sample={total_samples}[mix]"
        )
    return [
        *_base_args(ffmpeg),
        *inputs,
        "-filter_complex",
        ";".join(chains),
        "-map",
        "[mix]",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ar",
        str(AUDIO_SAMPLE_RATE),
        "-f",
        "mp4",
        str(output),
    ]


def audio_mix_args(
    ffmpeg: str,
    plan: RenderPlan,
    output: Path,
    *,
    narrations: Sequence[NarrationInput] = (),
    audio_clips: Sequence[AudioInput] = (),
) -> list[str]:
    """整集混音参数：以静音垫底，每个有声片段按帧边界落位、按原声音量缩放；旁白配音从起点所在的帧边界起
    原音量叠加；音频按采样点落位并淡入淡出，相加后限幅，整体截到成片时长。"""
    fps = plan.profile.fps
    total_samples = max(_samples(plan.total_frames, fps), 1)
    inputs: list[str] = ["-f", "lavfi", "-i", f"anullsrc=r={AUDIO_SAMPLE_RATE}:cl=stereo"]
    chains = [f"[0:a]atrim=end_sample={total_samples}[base]"]
    labels = ["[base]"]
    for planned in (item for item in plan.clips if _audible(item)):
        start = _samples(planned.start_frame, fps)
        dur = _samples(planned.source_frames, fps)
        if start >= total_samples or dur <= 0:
            continue
        trim_samples = min(dur, total_samples - start)
        index = len(labels)
        inputs += ["-ss", _seconds(planned.clip.source_in_us), *local_file_input(Path(planned.clip.video_path))]
        delay = f",adelay=delays={start}S:all=1" if start > 0 else ""
        chains.append(
            f"[{index}:a:0]aresample={AUDIO_SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"atrim=end_sample={trim_samples},asetpts=PTS-STARTPTS,"
            f"volume={planned.clip.volume:.4f}{delay}[a{index}]"
        )
        labels.append(f"[a{index}]")
    for narration in narrations:
        start = _samples(plan.profile.frame_at(narration.start_us), fps)
        if start >= total_samples or (narration.duration_us is not None and narration.duration_us <= 0):
            continue
        index = len(labels)
        inputs += local_file_input(narration.path)
        delay = f",adelay=delays={start}S:all=1" if start > 0 else ""
        chains.append(
            f"[{index}:a:0]aresample={AUDIO_SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"asetpts=PTS-STARTPTS{delay}[a{index}]"
        )
        labels.append(f"[a{index}]")
    for item in audio_clips:
        start = item.start_us * AUDIO_SAMPLE_RATE // 1_000_000
        dur = item.duration_us * AUDIO_SAMPLE_RATE // 1_000_000
        if start >= total_samples or dur <= 0:
            continue
        trim_samples = min(dur, total_samples - start)
        index = len(labels)
        inputs += ["-ss", _seconds(item.source_in_us), *local_file_input(item.path)]
        chains.append(_audio_clip_chain(index, item, start, trim_samples))
        labels.append(f"[a{index}]")
    if len(labels) == 1:
        chains = [f"[0:a]atrim=end_sample={total_samples}[mix]"]
    else:
        chains.append(
            f"{''.join(labels)}amix=inputs={len(labels)}:duration=first:normalize=0:dropout_transition=0,"
            # 只压超限的峰：关闭自动电平，补偿前视延迟以免整条音轨后移。
            f"alimiter=limit={MIX_LIMIT}:level=false:latency=true,"
            f"atrim=end_sample={total_samples}[mix]"
        )
    return [
        *_base_args(ffmpeg),
        *inputs,
        "-filter_complex",
        ";".join(chains),
        "-map",
        "[mix]",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ar",
        str(AUDIO_SAMPLE_RATE),
        "-f",
        "mp4",
        str(output),
    ]


def mux_args(ffmpeg: str, concat_list: Path, audio: Path, output: Path) -> list[str]:
    """把各段画面无损拼接，并与整集混音封装成成片。"""
    return [
        *_base_args(ffmpeg),
        "-f",
        "concat",
        "-safe",
        "0",
        *local_file_input(concat_list),
        *local_file_input(audio),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        "-f",
        "mp4",
        str(output),
    ]


async def _run(
    args: list[str], *, deadline: float, grace: float, spawn: Spawner | None, output: Path, cwd: Path | None = None
) -> None:
    try:
        result = await run_with_deadline(
            args,
            deadline_seconds=deadline,
            grace=grace,
            capture_stderr=True,
            cleanup_paths=(output,),
            spawn=spawn,
            cwd=cwd,
        )
    except SubprocessDeadlineExceeded:
        raise FinalCutError("final_cut_render_failed", f"ffmpeg 渲染超时：{output.name}") from None
    if result.returncode != 0:
        stderr = result.stderr.decode(errors="replace").strip()[-_STDERR_TAIL:]
        summary = stderr.rpartition("\n")[2]
        if re.fullmatch(r"Error opening (?:input|output) files: File ?name too long", summary) or (
            sys.platform == "win32"
            and summary == "Error opening output files: No such file or directory"
            and await asyncio.to_thread(exceeds_legacy_windows_creation_limit, output)
        ):
            raise FinalCutError.path_too_long()
        raise FinalCutError(
            "final_cut_render_failed",
            f"ffmpeg 渲染失败（退出码 {result.returncode}）：{stderr}",
            returncode=result.returncode,
        )


async def _run_concurrent(factories: Sequence[Callable[[], Coroutine[Any, Any, None]]]) -> None:
    """并发执行一批协程并在任一失败时取消其余任务、解包回单个领域异常；取消时等待所有子进程收尸后原样传播。"""
    if not factories:
        return
    try:
        async with asyncio.TaskGroup() as tg:
            for factory in factories:
                tg.create_task(factory())
    except ExceptionGroup as exc_group:
        for exc in exc_group.exceptions:
            if isinstance(exc, FinalCutError):
                raise exc from None
        raise exc_group.exceptions[0] from None


def _unlink_paths(paths: Iterable[Path]) -> None:
    for path in paths:
        with contextlib.suppress(OSError):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)


async def _cleanup_to_completion(paths: Iterable[Path]) -> None:
    """清理中间文件期间屏蔽二次取消，避免半成品滞留工作目录。"""
    targets = tuple(paths)
    if not targets:
        return
    task = asyncio.ensure_future(asyncio.to_thread(_unlink_paths, targets))
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    task.result()
    if cancelled:
        raise asyncio.CancelledError


async def render_audio_mix(
    ffmpeg: str,
    plan: RenderPlan,
    output: Path,
    workspace: Path,
    *,
    narrations: Sequence[NarrationInput] = (),
    audio_clips: Sequence[AudioInput] = (),
    deadlines: RenderDeadlines = DEFAULT_RENDER_DEADLINES,
    spawn: Spawner | None = None,
    semaphore: asyncio.Semaphore | None = None,
    max_workers: int | None = None,
) -> None:
    """执行整集混音：短时间线直出单进程滤镜图，多事件时间线分轨分块线性组装再统一混音限幅。"""
    total_events = sum(1 for planned in plan.clips if _audible(planned)) + len(narrations) + len(audio_clips)
    sem = semaphore or asyncio.Semaphore(_default_max_workers() if max_workers is None else max(max_workers, 1))
    if total_events <= _DIRECT_AUDIO_MIX_THRESHOLD:
        async with sem:
            await _run(
                audio_mix_args(ffmpeg, plan, output, narrations=narrations, audio_clips=audio_clips),
                deadline=deadlines.for_seconds(plan.duration_seconds),
                grace=deadlines.grace,
                spawn=spawn,
                output=output,
            )
        return

    fps = plan.profile.fps
    total_samples = _samples(plan.total_frames, fps)
    narration_durations = await _resolve_narration_durations(narrations, semaphore=sem, spawn=spawn)
    events = _collect_audio_events(plan, narrations, audio_clips, narration_durations=narration_durations)
    if len(events) <= _DIRECT_AUDIO_MIX_THRESHOLD:
        async with sem:
            await _run(
                audio_mix_args(ffmpeg, plan, output, narrations=narrations, audio_clips=audio_clips),
                deadline=deadlines.for_seconds(plan.duration_seconds),
                grace=deadlines.grace,
                spawn=spawn,
                output=output,
            )
        return

    lanes = _pack_audio_lanes(events)
    temp_paths: list[Path] = []
    chunk_jobs: list[tuple[list[str], Path, float]] = []
    mix_sources: list[_MixSource] = []
    concat_writes: list[tuple[Path, str]] = []
    needs_silence_chunk = False
    silence_path = workspace / "sil1.wav"

    for lane_index, lane in enumerate(lanes):
        if len(lane) == 1:
            mix_sources.append(_MixSource(start_sample=lane[0].start_sample, event=lane[0]))
            continue
        chunks = _plan_lane_chunks(lane, total_samples)
        chunk_paths: list[Path] = []
        for chunk_index, chunk in enumerate(chunks):
            chunk_path = workspace / f"a{lane_index}_{chunk_index:03d}.wav"
            temp_paths.append(chunk_path)
            chunk_paths.append(chunk_path)
            chunk_seconds = max((chunk.slot_ends[-1] - chunk.events[0].start_sample) / AUDIO_SAMPLE_RATE, 1.0)
            chunk_jobs.append((_audio_chunk_args(ffmpeg, chunk, chunk_path), chunk_path, chunk_seconds))
            if chunk.silence_seconds_after > 0:
                needs_silence_chunk = True
        if len(chunks) == 1 and chunks[0].silence_seconds_after == 0:
            mix_sources.append(_MixSource(start_sample=lane[0].start_sample, path=chunk_paths[0], is_concat=False))
        else:
            list_path = workspace / f"a{lane_index}.txt"
            temp_paths.append(list_path)
            lines: list[str] = []
            for chunk, chunk_path in zip(chunks, chunk_paths, strict=True):
                lines.append(_concat_entry(chunk_path.name))
                if chunk.silence_seconds_after > 0:
                    lines.extend([_concat_entry(silence_path.name)] * chunk.silence_seconds_after)
            concat_writes.append((list_path, "".join(lines)))
            mix_sources.append(_MixSource(start_sample=lane[0].start_sample, path=list_path, is_concat=True))

    if needs_silence_chunk:
        temp_paths.append(silence_path)

    async def run_bounded(args: list[str], target: Path, seconds: float) -> None:
        async with sem:
            await _run(
                args,
                deadline=deadlines.for_seconds(seconds),
                grace=deadlines.grace,
                spawn=spawn,
                output=target,
            )

    try:
        factories: list[Callable[[], Coroutine[Any, Any, None]]] = [
            (lambda a=args, p=path, s=secs: run_bounded(a, p, s)) for args, path, secs in chunk_jobs
        ]
        if needs_silence_chunk:
            factories.append(lambda: run_bounded(_silence_chunk_args(ffmpeg, silence_path), silence_path, 1.0))
        await _run_concurrent(factories)

        if concat_writes:
            await run_sync_transaction(_write_text_files, concat_writes)

        current_sources = mix_sources
        reduce_round = 0
        while len(current_sources) > _MAX_MIX_INPUTS:
            next_sources: list[_MixSource] = []
            reduce_factories: list[Callable[[], Coroutine[Any, Any, None]]] = []
            for batch_index, offset in enumerate(range(0, len(current_sources), _MAX_MIX_INPUTS)):
                batch = current_sources[offset : offset + _MAX_MIX_INPUTS]
                if len(batch) == 1:
                    next_sources.append(batch[0])
                    continue
                batch_path = workspace / f"m{reduce_round}_{batch_index:02d}.wav"
                temp_paths.append(batch_path)
                args = _tree_reduce_mix_args(ffmpeg, batch, total_samples, batch_path)
                reduce_factories.append(lambda a=args, p=batch_path: run_bounded(a, p, plan.duration_seconds))
                next_sources.append(_MixSource(start_sample=0, path=batch_path, is_concat=False))
            await _run_concurrent(reduce_factories)
            current_sources = next_sources
            reduce_round += 1

        await run_bounded(
            _final_lane_mix_args(ffmpeg, current_sources, total_samples, output),
            output,
            plan.duration_seconds,
        )
    finally:
        await _cleanup_to_completion(temp_paths)


def _write_text_files(entries: Sequence[tuple[Path, str]]) -> None:
    targets = tuple(path for path, _ in entries)
    with creating_render_paths(*targets):
        for path, content in entries:
            path.write_text(content, encoding="utf-8")


async def render_plan_to_file(
    ffmpeg: str,
    plan: RenderPlan,
    output: Path,
    workspace: Path,
    *,
    narrations: Sequence[NarrationInput] = (),
    audio_clips: Sequence[AudioInput] = (),
    subtitles: Sequence[BurnedSubtitle] | None = None,
    deadlines: RenderDeadlines = DEFAULT_RENDER_DEADLINES,
    spawn: Spawner | None = None,
    max_workers: int | None = None,
) -> None:
    """执行渲染规划：在有界并发下渲染各段画面并同步组装整集混音，再按确定顺序拼接封装到 ``output``；中间文件只写在 ``workspace``。

    ``subtitles`` 不为 None 时烧入字幕（可以为空），``narrations`` 与 ``audio_clips`` 是要混进整集音频的旁白配音与音频。
    """
    fps = plan.profile.fps
    burn = subtitles is not None
    workers, segment_threads = _render_concurrency(len(plan.segments), max_workers=max_workers)
    semaphore = asyncio.Semaphore(workers)

    segment_files = [workspace / f"segment_{index:04d}.mp4" for index in range(len(plan.segments))]
    audio_file = workspace / "audio.m4a"
    concat_list = workspace / "segments.txt"
    staged_paths: list[Path] = []
    if burn:
        staged_paths.extend((workspace / SUBTITLE_DOCUMENT, workspace / SUBTITLE_FONTS_DIR))

    try:
        if subtitles is not None:
            await run_sync_transaction(_stage_subtitles, workspace, ass_document(subtitles, plan.profile))

        async def render_segment(segment: RenderSegment, segment_file: Path) -> None:
            async with semaphore:
                await _run(
                    segment_args(ffmpeg, segment, plan, segment_file, burn_subtitles=burn, threads=segment_threads),
                    deadline=deadlines.for_seconds(segment.frames / fps),
                    grace=deadlines.grace,
                    spawn=spawn,
                    output=segment_file,
                    cwd=workspace if burn else None,
                )

        async def render_audio() -> None:
            await render_audio_mix(
                ffmpeg,
                plan,
                audio_file,
                workspace,
                narrations=narrations,
                audio_clips=audio_clips,
                deadlines=deadlines,
                spawn=spawn,
                semaphore=semaphore,
                max_workers=workers,
            )

        factories: list[Callable[[], Coroutine[Any, Any, None]]] = [render_audio]
        factories.extend(
            (lambda seg=segment, sf=segment_file: render_segment(seg, sf))
            for segment, segment_file in zip(plan.segments, segment_files, strict=True)
        )
        await _run_concurrent(factories)

        await run_sync_transaction(
            concat_list.write_text, "".join(_concat_entry(path.name) for path in segment_files), encoding="utf-8"
        )
        await _run(
            mux_args(ffmpeg, concat_list, audio_file, output),
            deadline=deadlines.for_seconds(plan.duration_seconds / 10),
            grace=deadlines.grace,
            spawn=spawn,
            output=output,
        )
    except BaseException:
        await _cleanup_to_completion((*segment_files, audio_file, concat_list, *staged_paths, output))
        raise


def _stage_subtitles(workspace: Path, document: str) -> None:
    """把 ASS 文档与随包字体放进工作目录；字体优先硬链接，跨卷时复制。"""
    ass = workspace / SUBTITLE_DOCUMENT
    fonts = workspace / SUBTITLE_FONTS_DIR
    target = fonts / "font.otf"
    with creating_render_paths(ass, fonts, target):
        ass.write_text(document, encoding="utf-8")
        fonts.mkdir(exist_ok=True)
        try:
            target.hardlink_to(SUBTITLE_FONT_FILE)
        except OSError:
            shutil.copyfile(SUBTITLE_FONT_FILE, target)


@dataclass(frozen=True, slots=True)
class FinalCutAcceptance:
    """成片验收结果：剪辑时间线应有的时长与实测的音视频流时长（秒）。"""

    expected_duration: float
    video_duration: float
    audio_duration: float
    tolerance: float = ACCEPTANCE_TOLERANCE_SECONDS


async def accept_final_cut(path: Path, plan: RenderPlan, *, spawn: Spawner | None = None) -> FinalCutAcceptance:
    """经媒体探测接口验收成片：音视频流齐全，两者时长都与剪辑时间线时长相差不超过容差。"""
    try:
        probe = await probe_media(path, spawn=spawn)
    except MediaProbeError as exc:
        raise FinalCutError("final_cut_acceptance_failed", f"成片无法探测：{exc}") from exc
    video = probe.first_stream("video")
    audio = probe.first_stream("audio")
    if video is None or video.duration_seconds is None or audio is None or audio.duration_seconds is None:
        raise FinalCutError(
            "final_cut_acceptance_failed",
            "成片缺少视频流或音频流",
            has_video=video is not None,
            has_audio=audio is not None,
        )
    acceptance = FinalCutAcceptance(
        expected_duration=round(plan.duration_seconds, 3),
        video_duration=round(video.duration_seconds, 3),
        audio_duration=round(audio.duration_seconds, 3),
    )
    worst = max(
        abs(video.duration_seconds - plan.duration_seconds), abs(audio.duration_seconds - plan.duration_seconds)
    )
    if worst > ACCEPTANCE_TOLERANCE_SECONDS:
        raise FinalCutError(
            "final_cut_acceptance_failed",
            f"成片时长偏差超出容差：应为 {acceptance.expected_duration} 秒，"
            f"视频 {acceptance.video_duration} 秒、音频 {acceptance.audio_duration} 秒",
            expected_duration=acceptance.expected_duration,
            video_duration=acceptance.video_duration,
            audio_duration=acceptance.audio_duration,
        )
    return acceptance


__all__ = [
    "ACCEPTANCE_TOLERANCE_SECONDS",
    "AUDIO_SAMPLE_RATE",
    "DEFAULT_RENDER_DEADLINES",
    "AudioInput",
    "FinalCutAcceptance",
    "NarrationInput",
    "RenderDeadlines",
    "accept_final_cut",
    "audio_mix_args",
    "mux_args",
    "render_audio_mix",
    "render_plan_to_file",
    "segment_args",
]
