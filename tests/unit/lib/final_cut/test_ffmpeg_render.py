"""成片音频分轨分块规划、并发上限与取消清理的单元测试（不启动真实 ffmpeg 子进程）。"""

import asyncio
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from lib.final_cut.errors import FinalCutError
from lib.final_cut.ffmpeg_render import (
    _AUDIO_CHUNK_SIZE,
    _MAX_INLINE_GAP_SAMPLES,
    _NARRATION_TAIL_MARGIN_SAMPLES,
    AUDIO_SAMPLE_RATE,
    AudioInput,
    NarrationInput,
    _AudioEvent,
    _concat_entry,
    _pack_audio_lanes,
    _plan_lane_chunks,
    _render_concurrency,
    audio_mix_args,
    render_plan_to_file,
    segment_args,
)
from lib.final_cut.render_plan import OutputProfile, plan_render
from lib.jianying_draft.placement import PlacedClip


def _clip_event(start: int, dur: int, name: str = "clip.mp4") -> _AudioEvent:
    return _AudioEvent(
        path=Path(name),
        start_sample=start,
        end_sample=start + dur,
        source_in_us=0,
        trim_samples=dur,
        volume=1.0,
    )


def _narration_event(start: int, dur: int, name: str = "narr.wav") -> _AudioEvent:
    return _AudioEvent(
        path=Path(name),
        start_sample=start,
        end_sample=start + dur,
        source_in_us=None,
        trim_samples=None,
        volume=None,
        packing_margin_samples=_NARRATION_TAIL_MARGIN_SAMPLES,
    )


def test_pack_audio_lanes_packs_non_overlapping_events_and_respects_narration_margin() -> None:
    events = [
        _clip_event(0, 48_000, "v0.mp4"),
        _clip_event(48_000, 48_000, "v1.mp4"),
        _clip_event(96_000, 48_000, "v2.mp4"),
        # 两条背靠背旁白间隔小于尾音余量，应分到不同轨避免切掉尾音。
        _narration_event(0, 48_000, "n0.wav"),
        _narration_event(48_000, 48_000, "n1.wav"),
        # 第三条旁白距 n0 超过尾音余量，可复用 n0 所在轨。
        _narration_event(96_000, 24_000, "n2.wav"),
        # 覆盖整段的背景乐单独占一轨。
        _clip_event(0, 144_000, "bgm.m4a"),
    ]

    lanes = _pack_audio_lanes(events)

    assert len(lanes) == 4
    for lane in lanes:
        for prev, nxt in pairwise(lane):
            assert prev.end_sample + prev.packing_margin_samples <= nxt.start_sample
    assert sum(len(lane) for lane in lanes) == len(events)


def test_plan_lane_chunks_splits_by_chunk_size_and_large_gaps_with_exact_continuity() -> None:
    # 先放 _AUDIO_CHUNK_SIZE + 2 个连续 1 秒片段，再留一个 12.25 秒的长静音间隔，再接最后 1 个片段。
    step = AUDIO_SAMPLE_RATE
    events = [_clip_event(i * step, step, f"c{i}.mp4") for i in range(_AUDIO_CHUNK_SIZE + 2)]
    last_start = events[-1].end_sample + _MAX_INLINE_GAP_SAMPLES + 4 * AUDIO_SAMPLE_RATE + 12_000
    events.append(_clip_event(last_start, step, "tail.mp4"))
    total_samples = last_start + step

    chunks = _plan_lane_chunks(events, total_samples)

    assert len(chunks) == 3
    assert len(chunks[0].events) == _AUDIO_CHUNK_SIZE
    assert len(chunks[1].events) == 2
    assert len(chunks[2].events) == 1
    assert chunks[0].silence_seconds_after == 0
    assert chunks[1].silence_seconds_after > 0
    assert chunks[2].pad_last is False

    # 验证每一块的输出采样数加块后复播静音秒数精确衔接下一块的起点。
    cursor = chunks[0].events[0].start_sample
    for index, chunk in enumerate(chunks):
        assert cursor == chunk.events[0].start_sample
        emitted = chunk.slot_ends[-1] - chunk.events[0].start_sample
        cursor += emitted + chunk.silence_seconds_after * AUDIO_SAMPLE_RATE
        if index + 1 < len(chunks):
            assert cursor == chunks[index + 1].events[0].start_sample
    assert cursor == total_samples


def test_segment_args_only_adds_threads_flag_when_requested(tmp_path: Path) -> None:
    clip = PlacedClip(
        clip_id="c1",
        unit_id="U1",
        video_path=str(tmp_path / "in.mp4"),
        start_us=0,
        source_in_us=0,
        source_duration_us=1_000_000,
        hold_us=0,
        volume=0.0,
        media_duration_us=1_000_000,
    )
    plan = plan_render([clip], OutputProfile(width=64, height=64, fps=30))

    default_args = segment_args("ffmpeg", plan.segments[0], plan, tmp_path / "seg.mp4")
    zero_args = segment_args("ffmpeg", plan.segments[0], plan, tmp_path / "seg.mp4", threads=0)
    bounded_args = segment_args("ffmpeg", plan.segments[0], plan, tmp_path / "seg.mp4", threads=2)

    assert "-threads" not in default_args
    assert "-threads" not in zero_args
    idx = bounded_args.index("-threads")
    assert bounded_args[idx + 1] == "2"


def test_concat_entry_escapes_single_quotes_spaces_non_ascii_and_rejects_newlines() -> None:
    assert _concat_entry("segment_0000.mp4") == "file 'segment_0000.mp4'\n"
    assert _concat_entry("clip '测试' (1).wav") == "file 'clip '\\''测试'\\'' (1).wav'\n"
    assert _concat_entry("a''b c.wav") == "file 'a'\\'''\\''b c.wav'\n"
    with pytest.raises(ValueError, match="line breaks"):
        _concat_entry("bad\nname.wav")
    with pytest.raises(ValueError, match="line breaks"):
        _concat_entry("bad\rname.wav")


@pytest.mark.parametrize(
    ("cpu_count", "segment_count", "max_workers", "expected_workers", "expected_threads"),
    [
        (None, 1, None, 2, None),
        (None, 6, None, 2, 1),
        (0, 6, None, 2, 1),
        (1, 6, None, 1, None),
        (2, 6, None, 2, 1),
        (4, 6, None, 4, 1),
        (8, 1, None, 4, None),
        (8, 6, None, 4, 2),
        (16, 6, None, 4, 4),
        (8, 6, 0, 1, None),
        (8, 6, 2, 2, 4),
    ],
)
def test_render_concurrency_handles_low_core_unknown_cpu_and_caps_workers(
    monkeypatch: pytest.MonkeyPatch,
    cpu_count: int | None,
    segment_count: int,
    max_workers: int | None,
    expected_workers: int,
    expected_threads: int | None,
) -> None:
    monkeypatch.setattr("lib.final_cut.ffmpeg_render.os.cpu_count", lambda: cpu_count)
    workers, threads = _render_concurrency(segment_count, max_workers=max_workers)

    assert workers == expected_workers
    assert threads == expected_threads
    if max_workers is None:
        assert 1 <= workers <= 4
    if threads is not None:
        assert threads >= 1


def test_audio_mix_args_skips_zero_duration_and_past_end_items_and_clamps_fade_out(tmp_path: Path) -> None:
    clip = PlacedClip(
        clip_id="c1",
        unit_id="U1",
        video_path=str(tmp_path / "in.mp4"),
        start_us=0,
        source_in_us=0,
        source_duration_us=1_000_000,
        hold_us=0,
        volume=0.0,
        media_duration_us=1_000_000,
    )
    plan = plan_render([clip], OutputProfile(width=64, height=64, fps=30))

    silent_args = audio_mix_args(
        "ffmpeg",
        plan,
        tmp_path / "silent.m4a",
        narrations=[
            NarrationInput(path=tmp_path / "zero.wav", start_us=0, duration_us=0),
            NarrationInput(path=tmp_path / "late.wav", start_us=1_500_000, duration_us=500_000),
        ],
        audio_clips=[
            AudioInput(
                path=tmp_path / "zero_bgm.wav",
                start_us=0,
                source_in_us=0,
                duration_us=0,
                volume=1.0,
                fade_in_us=0,
                fade_out_us=0,
            ),
            AudioInput(
                path=tmp_path / "late_bgm.wav",
                start_us=1_000_000,
                source_in_us=0,
                duration_us=500_000,
                volume=1.0,
                fade_in_us=0,
                fade_out_us=0,
            ),
        ],
    )
    graph = silent_args[silent_args.index("-filter_complex") + 1]
    assert graph == f"[0:a]atrim=end_sample={AUDIO_SAMPLE_RATE}[mix]"

    clamped_args = audio_mix_args(
        "ffmpeg",
        plan,
        tmp_path / "clamped.m4a",
        audio_clips=[
            AudioInput(
                path=tmp_path / "overfade.wav",
                start_us=0,
                source_in_us=0,
                duration_us=500_000,
                volume=1.0,
                fade_in_us=0,
                fade_out_us=800_000,
            )
        ],
    )
    clamped_graph = clamped_args[clamped_args.index("-filter_complex") + 1]
    assert "afade=t=out:st=0.000000:d=0.800000" in clamped_graph


def test_plan_lane_chunks_zero_cumulative_sample_drift_across_250_clips_with_fractional_long_gaps() -> None:
    events: list[_AudioEvent] = []
    cursor = 0
    for i in range(250):
        dur = 16_000 + (i % 7) * 137  # 非整帧采样长度
        events.append(_clip_event(cursor, dur, f"c{i}.mp4"))
        # 交替穿插短间隔与超过 8s 且带非整秒余数的长静音间隔，验证 250 段累计零采样漂移。
        gap = (8 + (i % 4)) * AUDIO_SAMPLE_RATE + (i * 1973) % AUDIO_SAMPLE_RATE if i % 10 == 9 else (i % 5) * 313
        cursor += dur + gap
    total_samples = cursor

    chunks = _plan_lane_chunks(events, total_samples)
    assert any(chunk.silence_seconds_after >= 8 for chunk in chunks)

    reconstructed = chunks[0].events[0].start_sample
    for index, chunk in enumerate(chunks):
        assert reconstructed == chunk.events[0].start_sample
        emitted = chunk.slot_ends[-1] - chunk.events[0].start_sample
        reconstructed += emitted + chunk.silence_seconds_after * AUDIO_SAMPLE_RATE
        if index + 1 < len(chunks):
            assert reconstructed == chunks[index + 1].events[0].start_sample
    assert reconstructed == events[-1].end_sample


class _FakeProcess:
    def __init__(
        self,
        *,
        delay: float = 0.0,
        returncode: int = 0,
        stderr: bytes = b"",
        hang: bool = False,
        on_start: Any = None,
        on_done: Any = None,
        output_path: Path | None = None,
    ) -> None:
        self.returncode: int | None = None
        self._delay = delay
        self._target_rc = returncode
        self._stderr = stderr
        self._hang = hang
        self._on_start = on_start
        self._on_done = on_done
        self._output_path = output_path
        self.terminated = False
        self.killed = False
        self._released = asyncio.Event()

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = -15
        self._released.set()

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9
        self._released.set()

    async def wait(self) -> int:
        if self.returncode is None:
            await self._released.wait()
        assert self.returncode is not None
        return self.returncode

    async def communicate(self) -> tuple[bytes | None, bytes | None]:
        if self._on_start is not None:
            self._on_start()
        try:
            if self._output_path is not None:
                await asyncio.to_thread(self._output_path.write_bytes, b"partial")
            if self._hang:
                await self._released.wait()
            elif self._delay > 0:
                await asyncio.sleep(self._delay)
            if self.returncode is None:
                self.returncode = self._target_rc
            return b"", self._stderr
        finally:
            if self._on_done is not None:
                self._on_done()


def _multi_segment_plan(count: int, tmp_path: Path):
    clips = [
        PlacedClip(
            clip_id=f"c{i}",
            unit_id=f"U{i}",
            video_path=str(tmp_path / f"v{i}.mp4"),
            start_us=i * 1_000_000,
            source_in_us=0,
            source_duration_us=1_000_000,
            hold_us=0,
            volume=0.0,
            media_duration_us=1_000_000,
        )
        for i in range(count)
    ]
    return plan_render(clips, OutputProfile(width=64, height=64, fps=30))


async def test_render_plan_to_file_bounds_concurrency_and_preserves_segment_order(tmp_path: Path) -> None:
    plan = _multi_segment_plan(8, tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    output = tmp_path / "final.mp4"
    active = 0
    peak = 0

    def on_start() -> None:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)

    def on_done() -> None:
        nonlocal active
        active -= 1

    async def spawn(*args: Any, **kwargs: Any) -> _FakeProcess:
        out_path = Path(args[-1])
        # 让编号大的片段先完成，验证 segments.txt 仍严格保持时间线顺序。
        delay = 0.03 if "segment_0000" in out_path.name else 0.005
        return _FakeProcess(delay=delay, on_start=on_start, on_done=on_done, output_path=out_path)

    await render_plan_to_file("ffmpeg", plan, output, workspace, spawn=spawn, max_workers=3)

    assert 2 <= peak <= 3
    assert output.is_file()
    lines = (workspace / "segments.txt").read_text(encoding="utf-8").splitlines()
    assert lines == [f"file 'segment_{i:04d}.mp4'" for i in range(8)]


async def test_render_plan_to_file_cancellation_reaps_subprocesses_and_cleans_temp_files(tmp_path: Path) -> None:
    plan = _multi_segment_plan(6, tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    caller_file = workspace / "keep_me.txt"
    caller_file.write_text("caller", encoding="utf-8")
    output = tmp_path / "final.mp4"

    spawned: list[_FakeProcess] = []
    ready = asyncio.Event()

    async def spawn(*args: Any, **kwargs: Any) -> _FakeProcess:
        proc = _FakeProcess(hang=True, output_path=Path(args[-1]))
        spawned.append(proc)
        if len(spawned) >= 3:
            ready.set()
        return proc

    task = asyncio.create_task(render_plan_to_file("ffmpeg", plan, output, workspace, spawn=spawn, max_workers=3))
    await asyncio.wait_for(ready.wait(), timeout=2.0)
    await asyncio.sleep(0.01)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert len(spawned) == 3
    assert all(proc.terminated and proc.returncode is not None for proc in spawned)
    assert list(workspace.iterdir()) == [caller_file]
    assert not output.exists()


async def test_render_plan_to_file_unwraps_final_cut_error_and_reaps_siblings(tmp_path: Path) -> None:
    plan = _multi_segment_plan(6, tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    output = tmp_path / "final.mp4"
    spawned: list[_FakeProcess] = []

    async def spawn(*args: Any, **kwargs: Any) -> _FakeProcess:
        out_path = Path(args[-1])
        is_failing = "segment_0001" in out_path.name
        proc = _FakeProcess(
            delay=0.02 if is_failing else 0.0,
            returncode=1 if is_failing else 0,
            stderr=b"simulated decode failure" if is_failing else b"",
            hang=not is_failing,
            output_path=out_path,
        )
        spawned.append(proc)
        return proc

    with pytest.raises(FinalCutError) as caught:
        await render_plan_to_file("ffmpeg", plan, output, workspace, spawn=spawn, max_workers=3)

    assert caught.value.code == "final_cut_render_failed"
    assert caught.value.params["returncode"] == 1
    assert all(proc.returncode is not None for proc in spawned)
    assert list(workspace.iterdir()) == []
    assert not output.exists()
