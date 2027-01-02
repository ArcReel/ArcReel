"""成片 O(N) 音频混音一致性、长多段并行渲染与真实子进程取消清理的集成测试（使用随包 ffmpeg）。"""

import asyncio
import math
import os
import struct
import subprocess
from pathlib import Path
from typing import Any

import pytest

from lib.final_cut.ffmpeg_render import (
    AUDIO_SAMPLE_RATE,
    AudioInput,
    NarrationInput,
    accept_final_cut,
    audio_mix_args,
    render_audio_mix,
    render_plan_to_file,
)
from lib.final_cut.render_plan import OutputProfile, plan_render
from lib.infra.ffmpeg import ffmpeg_executable
from lib.infra.media_probe import probe_media
from lib.infra.subprocess_deadline import run_with_deadline
from lib.jianying_draft.placement import PlacedClip


def _make_media_fixtures(root: Path) -> dict[str, Path]:
    ff = ffmpeg_executable()
    files: dict[str, Path] = {}
    for index, freq in enumerate((330, 440, 550)):
        path = root / f"clip_{index}.mp4"
        subprocess.run(
            [
                ff,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=64x64:rate=30:duration=1.2",
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency={freq}:sample_rate=48000:duration=1.2",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-ac",
                "2",
                str(path),
            ],
            check=True,
        )
        files[f"clip_{index}"] = path

    for name, freq, seconds in (("narr_a", 660, 0.35), ("narr_b", 770, 0.6), ("sfx", 880, 0.2), ("bgm", 220, 25.0)):
        path = root / f"{name}.wav"
        subprocess.run(
            [
                ff,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency={freq}:sample_rate=48000:duration={seconds}",
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
                str(path),
            ],
            check=True,
        )
        files[name] = path
    return files


def _decode_stereo_f32(path: Path) -> tuple[int, tuple[float, ...]]:
    raw = subprocess.run(
        [
            ffmpeg_executable(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(path),
            "-vn",
            "-ac",
            "2",
            "-ar",
            str(AUDIO_SAMPLE_RATE),
            "-f",
            "f32le",
            "-",
        ],
        capture_output=True,
        check=True,
    ).stdout
    values = struct.unpack(f"<{len(raw) // 4}f", raw)
    return len(values) // 2, values


def _window_rms(samples: tuple[float, ...], start_sec: float, end_sec: float) -> float:
    lo = round(start_sec * AUDIO_SAMPLE_RATE) * 2
    hi = round(end_sec * AUDIO_SAMPLE_RATE) * 2
    segment = samples[lo:hi]
    if not segment:
        return 0.0
    return math.sqrt(sum(val * val for val in segment) / len(segment))


async def test_chunked_audio_mix_matches_direct_mix_with_overlaps_holds_mutes_fades_and_long_gap(
    tmp_path: Path,
) -> None:
    files = await asyncio.to_thread(_make_media_fixtures, tmp_path)
    # 36 个 0.6s 片段 = 21.6s，跨越单轨分块阈值，覆盖静音、定格、裁剪入点、高增益限幅、重叠旁白、长间隔静音复播与 BGM 淡入淡出。
    clip_us = 600_000
    clips: list[PlacedClip] = []
    for i in range(36):
        hold_us = 250_000 if i in (4, 15, 29) else 0
        volume = 0.0 if i in (2, 18) else (8.0 if i == 10 else 0.6)
        clips.append(
            PlacedClip(
                clip_id=f"c{i}",
                unit_id=f"U{i}",
                video_path=str(files[f"clip_{i % 3}"]),
                start_us=i * clip_us,
                source_in_us=150_000 if i % 2 == 1 else 0,
                source_duration_us=clip_us - hold_us,
                hold_us=hold_us,
                volume=volume,
                media_duration_us=1_200_000,
            )
        )
    plan = plan_render(clips, OutputProfile(width=64, height=64, fps=30))

    narrations = [
        # 故意混用带 duration_us 与省略 duration_us 的旁白，并构造重叠旁白与超过 8s 的静音间隔（触发 sil1.wav 复播）。
        NarrationInput(path=files["narr_a"], start_us=0, duration_us=350_000),
        NarrationInput(path=files["narr_b"], start_us=150_000),  # 与上一条重叠，且省略 duration_us
        NarrationInput(path=files["narr_a"], start_us=12_000_000, duration_us=350_000),
        NarrationInput(path=files["narr_b"], start_us=21_300_000, duration_us=600_000),  # 超出末尾应截断
    ]
    audio_clips = [
        AudioInput(
            path=files["bgm"],
            start_us=1_200_000,
            source_in_us=500_000,
            duration_us=18_000_000,
            volume=0.25,
            fade_in_us=400_000,
            fade_out_us=600_000,
        ),
        *[
            AudioInput(
                path=files["sfx"],
                start_us=i * 1_800_000 + 100_000,
                source_in_us=0,
                duration_us=200_000,
                volume=0.9,
                fade_in_us=20_000,
                fade_out_us=40_000,
            )
            for i in range(10)
        ],
    ]

    ff = ffmpeg_executable()
    direct_out = tmp_path / "direct.m4a"
    chunked_out = tmp_path / "chunked.m4a"
    workspace = tmp_path / "ws"
    workspace.mkdir()

    res = await run_with_deadline(
        audio_mix_args(ff, plan, direct_out, narrations=narrations, audio_clips=audio_clips),
        deadline_seconds=120.0,
        capture_stderr=True,
    )
    assert res.returncode == 0, res.stderr.decode(errors="replace")

    await render_audio_mix(ff, plan, chunked_out, workspace, narrations=narrations, audio_clips=audio_clips)

    # 临时音频分块与 concat 列表在混音完成后全部清理，不留残余文件。
    assert list(workspace.iterdir()) == []

    ref_n, ref_vals = await asyncio.to_thread(_decode_stereo_f32, direct_out)
    new_n, new_vals = await asyncio.to_thread(_decode_stereo_f32, chunked_out)

    assert ref_n == new_n
    rms_diff = math.sqrt(sum((a - b) ** 2 for a, b in zip(ref_vals, new_vals, strict=True)) / len(ref_vals))
    assert rms_diff < 0.002
    assert max(abs(v) for v in new_vals) <= 1.0
    # 末尾片段在 BGM 结束后的静音与旁白截断均保持精确一致。
    assert _window_rms(new_vals, 21.35, 21.55) == pytest.approx(_window_rms(ref_vals, 21.35, 21.55), abs=0.005)


async def test_105_clip_timeline_e2e_render_crosses_chunk_boundaries_and_passes_acceptance(tmp_path: Path) -> None:
    files = await asyncio.to_thread(_make_media_fixtures, tmp_path)
    n_clips = 105
    clip_us = 200_000  # 105 * 0.2s = 21.0s
    clips = [
        PlacedClip(
            clip_id=f"c{i}",
            unit_id=f"U{i}",
            video_path=str(files[f"clip_{i % 3}"]),
            start_us=i * clip_us,
            source_in_us=100_000 * (i % 2),
            source_duration_us=clip_us - (66_667 if i % 15 == 7 else 0),
            hold_us=66_667 if i % 15 == 7 else 0,
            volume=0.0 if i % 20 == 19 else 0.7,
            media_duration_us=1_200_000,
        )
        for i in range(n_clips)
    ]
    plan = plan_render(clips, OutputProfile(width=64, height=64, fps=30))
    narrations = [
        NarrationInput(path=files["narr_a"], start_us=i * 400_000, duration_us=350_000) for i in range(n_clips // 2)
    ]
    audio_clips = [
        AudioInput(
            path=files["bgm"],
            start_us=0,
            source_in_us=0,
            duration_us=21_000_000,
            volume=0.2,
            fade_in_us=300_000,
            fade_out_us=300_000,
        )
    ]

    output = tmp_path / "long_final_cut.mp4"
    workspace = tmp_path / "ws"
    workspace.mkdir()

    await render_plan_to_file(
        ffmpeg_executable(),
        plan,
        output,
        workspace,
        narrations=narrations,
        audio_clips=audio_clips,
    )

    acceptance = await accept_final_cut(output, plan)
    probe = await probe_media(output)
    video = probe.first_stream("video")
    assert video is not None
    assert video.packet_count == plan.total_frames
    assert acceptance.video_duration == pytest.approx(plan.duration_seconds, abs=0.05)
    assert acceptance.audio_duration == pytest.approx(plan.duration_seconds, abs=0.05)

    _, samples = await asyncio.to_thread(_decode_stereo_f32, output)
    # 开头、中段与结尾均应有声，确认多块拼接无漂移或提前截断。
    assert _window_rms(samples, 0.2, 0.8) > 0.01
    assert _window_rms(samples, 10.0, 10.6) > 0.01
    assert _window_rms(samples, 20.2, 20.8) > 0.01


async def test_real_ffmpeg_cancellation_terminates_children_and_cleans_workspace(tmp_path: Path) -> None:
    files = await asyncio.to_thread(_make_media_fixtures, tmp_path)
    clips = [
        PlacedClip(
            clip_id=f"c{i}",
            unit_id=f"U{i}",
            video_path=str(files[f"clip_{i % 3}"]),
            start_us=i * 1_000_000,
            source_in_us=0,
            source_duration_us=1_000_000,
            hold_us=0,
            volume=0.8,
            media_duration_us=1_200_000,
        )
        for i in range(40)
    ]
    plan = plan_render(clips, OutputProfile(width=128, height=128, fps=30))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    output = tmp_path / "cancelled.mp4"

    spawned_procs: list[asyncio.subprocess.Process] = []
    started_two = asyncio.Event()

    async def tracking_spawn(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        proc = await asyncio.create_subprocess_exec(*args, **kwargs)
        spawned_procs.append(proc)
        if len(spawned_procs) >= 2:
            started_two.set()
        return proc

    task = asyncio.create_task(
        render_plan_to_file(
            ffmpeg_executable(),
            plan,
            output,
            workspace,
            spawn=tracking_spawn,
            max_workers=3,
        )
    )
    await asyncio.wait_for(started_two.wait(), timeout=15.0)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert len(spawned_procs) >= 2
    for proc in spawned_procs:
        assert proc.returncode is not None
        if os.name != "nt":
            with pytest.raises(ProcessLookupError):
                os.kill(proc.pid, 0)
    assert list(workspace.iterdir()) == []
    assert not output.exists()


async def test_zero_audible_events_renders_exact_duration_silent_track(tmp_path: Path) -> None:
    files = await asyncio.to_thread(_make_media_fixtures, tmp_path)
    clips = [
        PlacedClip(
            clip_id=f"c{i}",
            unit_id=f"U{i}",
            video_path=str(files["clip_0"]),
            start_us=i * 200_000,
            source_in_us=0,
            source_duration_us=200_000,
            hold_us=0,
            volume=0.0,
            media_duration_us=1_200_000,
        )
        for i in range(20)
    ]
    plan = plan_render(clips, OutputProfile(width=64, height=64, fps=30))
    # 故意混入超出末尾与零时长的音频条目，验证过滤后仍输出精确时长的静音音轨。
    narrations = [NarrationInput(path=files["narr_a"], start_us=5_000_000, duration_us=350_000) for _ in range(10)]
    audio_clips = [
        AudioInput(
            path=files["sfx"],
            start_us=0,
            source_in_us=0,
            duration_us=0,
            volume=1.0,
            fade_in_us=0,
            fade_out_us=0,
        )
        for _ in range(10)
    ]
    output = tmp_path / "silent.mp4"
    workspace = tmp_path / "ws"
    workspace.mkdir()

    await render_plan_to_file(
        ffmpeg_executable(),
        plan,
        output,
        workspace,
        narrations=narrations,
        audio_clips=audio_clips,
    )

    acceptance = await accept_final_cut(output, plan)
    assert acceptance.audio_duration == pytest.approx(plan.duration_seconds, abs=0.05)
    sample_count, samples = await asyncio.to_thread(_decode_stereo_f32, output)
    assert abs(sample_count - plan.total_frames * AUDIO_SAMPLE_RATE // plan.profile.fps) <= 2048
    assert max(abs(v) for v in samples) < 1e-4


async def test_tree_reduction_above_32_simultaneous_overlapping_lanes_matches_direct_mix(tmp_path: Path) -> None:
    files = await asyncio.to_thread(_make_media_fixtures, tmp_path)
    clips = [
        PlacedClip(
            clip_id="c0",
            unit_id="U0",
            video_path=str(files["clip_0"]),
            start_us=0,
            source_in_us=0,
            source_duration_us=1_000_000,
            hold_us=0,
            volume=0.0,
            media_duration_us=1_200_000,
        )
    ]
    plan = plan_render(clips, OutputProfile(width=64, height=64, fps=30))
    # 40 条同时在 0..0.4s 区间重叠的音轨（> _MAX_MIX_INPUTS = 32），叠加峰值远超 1.0，验证分层浮点归并后再统一限幅与直接混音一致。
    audio_clips = [
        AudioInput(
            path=files["narr_a" if i % 2 == 0 else "narr_b"],
            start_us=(i % 10) * 20_000,
            source_in_us=0,
            duration_us=300_000,
            volume=0.6,
            fade_in_us=10_000,
            fade_out_us=10_000,
        )
        for i in range(40)
    ]

    ff = ffmpeg_executable()
    direct_out = tmp_path / "direct_40.m4a"
    reduced_out = tmp_path / "reduced_40.m4a"
    workspace = tmp_path / "ws"
    workspace.mkdir()

    res = await run_with_deadline(
        audio_mix_args(ff, plan, direct_out, audio_clips=audio_clips),
        deadline_seconds=120.0,
        capture_stderr=True,
    )
    assert res.returncode == 0, res.stderr.decode(errors="replace")

    await render_audio_mix(ff, plan, reduced_out, workspace, audio_clips=audio_clips)

    assert list(workspace.iterdir()) == []
    ref_n, ref_vals = await asyncio.to_thread(_decode_stereo_f32, direct_out)
    new_n, new_vals = await asyncio.to_thread(_decode_stereo_f32, reduced_out)

    assert ref_n == new_n
    rms_diff = math.sqrt(sum((a - b) ** 2 for a, b in zip(ref_vals, new_vals, strict=True)) / len(ref_vals))
    assert rms_diff < 0.002
    assert 0.5 < max(abs(v) for v in new_vals) <= 1.0


async def test_special_chars_non_ascii_paths_truncated_audio_and_fractional_long_gap(tmp_path: Path) -> None:
    special_root = tmp_path / "项目 '测试' & [中文] (1)"
    special_root.mkdir()
    files = await asyncio.to_thread(_make_media_fixtures, special_root)

    # 造一段只有 0.25s 音频但画面 1.2s 的视频，验证截短音频不会把后续片段往前拉偏。
    truncated_video = special_root / "clip '截短' (1).mp4"
    await asyncio.to_thread(
        subprocess.run,
        [
            ffmpeg_executable(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=64x64:rate=30:duration=1.2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=0.25",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-ac",
            "2",
            str(truncated_video),
        ],
        check=True,
    )

    # 22 个片段覆盖 20s，中间留出 10.333s（非整秒余数 > 8s）静音间隔，首段使用音频截短的视频。
    clips: list[PlacedClip] = []
    cursor_us = 0
    for i in range(22):
        dur_us = 1_000_000 if i < 2 or i >= 20 else 500_000
        if i == 2:
            # 10.333333s 静音片段触发 > 8s sil1.wav 复播 + 非整秒余数补齐。
            dur_us = 10_333_333
        volume = 0.0 if 2 <= i < 20 else 0.8
        video_path = truncated_video if i == 0 else files["clip_0"]
        clips.append(
            PlacedClip(
                clip_id=f"c{i}",
                unit_id=f"U{i}",
                video_path=str(video_path),
                start_us=cursor_us,
                source_in_us=0,
                source_duration_us=min(dur_us, 1_000_000),
                hold_us=max(dur_us - 1_000_000, 0),
                volume=volume,
                media_duration_us=1_200_000,
            )
        )
        cursor_us += dur_us

    plan = plan_render(clips, OutputProfile(width=64, height=64, fps=30))
    # 18 条零散 SFX 跨过分块阈值，并把带单引号和中文路径的输入与工作目录一并覆盖。
    audio_clips = [
        AudioInput(
            path=files["sfx"],
            start_us=i * 1_000_000,
            source_in_us=0,
            duration_us=150_000,
            volume=0.05,
            fade_in_us=10_000,
            fade_out_us=10_000,
        )
        for i in range(18)
    ]
    workspace = special_root / "ws '临时' 中文"
    workspace.mkdir()
    output = special_root / "成片 '最终'.mp4"

    await render_plan_to_file(
        ffmpeg_executable(),
        plan,
        output,
        workspace,
        audio_clips=audio_clips,
    )

    acceptance = await accept_final_cut(output, plan)
    assert acceptance.video_duration == pytest.approx(plan.duration_seconds, abs=0.05)
    assert acceptance.audio_duration == pytest.approx(plan.duration_seconds, abs=0.05)
    _, samples = await asyncio.to_thread(_decode_stereo_f32, output)
    # 截短的首段 0.4..0.9s 无视频原声，第二段 1.2..1.8s 精确落位发声，长静音间隔之后尾段精确发声。
    assert _window_rms(samples, 1.2, 1.8) > 0.03
    tail_start = plan.clips[20].start_frame / plan.profile.fps
    assert _window_rms(samples, tail_start + 0.1, tail_start + 0.8) > 0.03


async def test_real_ffmpeg_single_segment_failure_cancels_siblings_and_cleans_workspace(tmp_path: Path) -> None:
    from lib.final_cut.errors import FinalCutError

    files = await asyncio.to_thread(_make_media_fixtures, tmp_path)
    corrupted = tmp_path / "corrupted.mp4"
    corrupted.write_bytes(b"not a valid mp4 stream")

    clips = [
        PlacedClip(
            clip_id=f"c{i}",
            unit_id=f"U{i}",
            video_path=str(corrupted if i == 2 else files[f"clip_{i % 3}"]),
            start_us=i * 1_000_000,
            source_in_us=0,
            source_duration_us=1_000_000,
            hold_us=0,
            volume=0.6,
            media_duration_us=1_200_000,
        )
        for i in range(25)
    ]
    plan = plan_render(clips, OutputProfile(width=128, height=128, fps=30))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    output = tmp_path / "failed.mp4"

    spawned_procs: list[asyncio.subprocess.Process] = []

    async def tracking_spawn(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        proc = await asyncio.create_subprocess_exec(*args, **kwargs)
        spawned_procs.append(proc)
        return proc

    with pytest.raises(FinalCutError) as caught:
        await render_plan_to_file(
            ffmpeg_executable(),
            plan,
            output,
            workspace,
            spawn=tracking_spawn,
            max_workers=4,
        )

    assert caught.value.code == "final_cut_render_failed"
    assert len(spawned_procs) >= 2
    for proc in spawned_procs:
        assert proc.returncode is not None
        if os.name != "nt":
            with pytest.raises(ProcessLookupError):
                os.kill(proc.pid, 0)
    assert list(workspace.iterdir()) == []
    assert not output.exists()
