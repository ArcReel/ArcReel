"""音轨的摆放：纯函数，时间一律是整数微秒。读取投影、成片与剪映草稿共用这份摆放。

音频片段按绝对起点摆放，放完截取区间即止；允许重叠。超出时间线末尾的部分截断，
配乐截断处固定淡出 :data:`MUSIC_CUTOFF_FADE_MICROSECONDS`，不取片段自身的淡出时长；完全落在末尾之后的片段不出声。
淡入淡出加起来超过摆放后的时长时：截断的片段先保住截断处的淡出，再缩短淡入；未截断的片段两者按比例缩短。
剪辑视图预览直接取读取结果里摆放后的起止与淡入淡出，不另算一遍。
"""

from collections.abc import Sequence
from dataclasses import dataclass

from lib.edit_timeline.model import AudioClip, AudioRole

MUSIC_CUTOFF_FADE_MICROSECONDS = 1_000_000
"""超出时间线末尾被截断的音频片段，在截断处淡出这么久。"""


@dataclass(frozen=True, slots=True)
class PlacedAudio:
    """时间线上实际出声的一段音频：``volume`` 是片段音量，还没乘上音频的响度增益。"""

    clip_id: str
    material_id: str
    role: AudioRole
    start_us: int
    source_in_us: int
    duration_us: int
    volume: float
    fade_in_us: int
    fade_out_us: int
    truncated: bool

    @property
    def end_us(self) -> int:
        return self.start_us + self.duration_us


def audio_clip_length_us(clip: AudioClip) -> int:
    return clip.out_us - clip.in_us


def place_audio(audio: Sequence[AudioClip], duration_us: int) -> tuple[PlacedAudio, ...]:
    """按起点排列音频片段，截到时间线末尾；截成空的丢弃。"""
    placed: list[PlacedAudio] = []
    for clip in sorted(audio, key=lambda item: item.start_us):
        natural_end = clip.start_us + audio_clip_length_us(clip)
        end = min(natural_end, duration_us)
        if end <= clip.start_us:
            continue
        length = end - clip.start_us
        truncated = end < natural_end
        fade_in, fade_out = _fit_fades(clip, length, truncated=truncated)
        placed.append(
            PlacedAudio(
                clip_id=clip.id,
                material_id=clip.material_id,
                role=clip.role,
                start_us=clip.start_us,
                source_in_us=clip.in_us,
                duration_us=length,
                volume=clip.volume,
                fade_in_us=fade_in,
                fade_out_us=fade_out,
                truncated=truncated,
            )
        )
    return tuple(placed)


def _fit_fades(clip: AudioClip, length: int, *, truncated: bool) -> tuple[int, int]:
    if truncated and clip.role == "music":
        fade_out = min(MUSIC_CUTOFF_FADE_MICROSECONDS, length)
        return min(clip.fade_in_us, length - fade_out), fade_out
    total = clip.fade_in_us + clip.fade_out_us
    if total <= length:
        return clip.fade_in_us, clip.fade_out_us
    return clip.fade_in_us * length // total, clip.fade_out_us * length // total
