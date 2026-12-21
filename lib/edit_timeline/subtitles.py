"""剪辑详情、预览与交付共用同一套字幕分句、源区间裁切和覆盖规则。"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from lib.edit_timeline.model import ClipSlot, EditTimelineContent
from lib.speech.speech_artifact_provenance import SubtitleUtteranceEvidence
from lib.speech.speech_presentation import MechanicalSubtitleTiming


@dataclass(frozen=True, slots=True)
class UnitCue:
    """素材层里的一条字幕：时间相对旁白起点（跟随旁白时）或视频源起点。"""

    start_us: int
    duration_us: int
    text: str

    @property
    def end_us(self) -> int:
        return self.start_us + self.duration_us


@dataclass(frozen=True, slots=True)
class PlacedSubtitle:
    """``text`` 是实际显示的文字；这条剪法改过字时 ``source_text`` 记下被替换的原句，未改为 None。

    ``sentence`` 是这句在所属镜头字幕里的序号（从 0 起），与 ``clip_id`` 一起定位逐条改字。
    """

    start_us: int
    duration_us: int
    text: str
    clip_id: str
    source_text: str | None = None
    sentence: int = 0

    @property
    def end_us(self) -> int:
        return self.start_us + self.duration_us


def subtitle_bounds(content: EditTimelineContent) -> dict[str, int]:
    """静图没有天然源时长，同一镜头的多段分割共用最远出点。"""
    bounds: dict[str, int] = {}
    for clip in content.clips:
        if clip.trim and clip.unit_id:
            bounds[clip.unit_id] = max(bounds.get(clip.unit_id, 0), clip.trim.out_us)
    return bounds


def timed_subtitles(utterances: tuple[SubtitleUtteranceEvidence, ...], boundary: int | None) -> tuple[UnitCue, ...]:
    if not boundary or not utterances:
        return ()
    cues = MechanicalSubtitleTiming().distribute(utterances, boundary_microseconds=boundary)
    return tuple(UnitCue(c.start_microseconds, c.duration_microseconds, c.text) for c in cues)


def clip_subtitles(
    slot: ClipSlot,
    cues: tuple[UnitCue, ...],
    overrides: Mapping[tuple[str, int, str], str],
    *,
    follows_narration: bool,
) -> Iterator[PlacedSubtitle]:
    """旁白由承载片段起播，可跨切点。其余字幕按源区间裁切，始终保留镜头内句序。"""
    clip = slot.clip
    trim = clip.trim
    if trim is None or (follows_narration and not clip.carries_narration):
        return
    for at, cue in enumerate(cues):
        if follows_narration:
            start, duration = slot.start_us + cue.start_us, cue.duration_us
        else:
            left = max(cue.start_us, trim.in_us)
            duration = min(cue.end_us, trim.out_us) - left
            if duration <= 0:
                continue
            start = slot.start_us + left - trim.in_us
        text = overrides.get((clip.id, at, cue.text), cue.text)
        yield PlacedSubtitle(start, duration, text, clip.id, cue.text if text != cue.text else None, at)
