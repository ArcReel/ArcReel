"""预览、成片和剪映共用的微秒时间安排。旁白可以跨片段，字幕随旁白或按源区间截取，逐条改字只在这里替换显示文字。"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

from lib.bgm.library import BgmSource
from lib.edit_timeline.bgm import place_bgm
from lib.edit_timeline.model import EditTimelineContent, Transition
from lib.jianying_draft.basis import DraftNarration, DraftUnitBasis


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
class UnitMaterial:
    """一个视频单元作为剪辑片段素材层的事实，取自它当前的呈现模型。

    ``source_gain`` 是供应商原声的开关（生成时未带原声为 0）；``narration_*`` 只在该单元按带旁白版本呈现时给出。
    """

    unit_id: str
    video_path: str
    video_version: int | None
    video_duration_us: int
    source_gain: float
    subtitles: tuple[UnitCue, ...]
    narration_path: str | None = None
    narration_duration_us: int | None = None
    is_image: bool = False
    content_version_id: str | None = None

    @property
    def subtitles_follow_narration(self) -> bool:
        return self.narration_path is not None


@dataclass(frozen=True, slots=True)
class UnitMaterials:
    """一个修订引用的各视频单元的素材层，以及进生成依据的素材层指纹。"""

    materials: Mapping[str, UnitMaterial]
    bases: tuple[DraftUnitBasis, ...]


class UnitMaterialUnavailableError(Exception):
    """某个视频单元当前投影不出素材层（如视频没有可证明的来源）。"""

    def __init__(self, unit_id: str, message: str) -> None:
        super().__init__(message)
        self.unit_id = unit_id


class UnitMaterialSource(Protocol):
    """按旁白版本取一个修订引用的视频单元的素材层；取不出时抛 :class:`UnitMaterialUnavailableError`。

    素材层取自各单元当前的呈现模型，由服务端实现并注入。
    """

    async def __call__(
        self, project_name: str, *, episode: int, content: EditTimelineContent, narration: DraftNarration
    ) -> UnitMaterials: ...


@dataclass(frozen=True, slots=True)
class PlacedClip:
    """主视频轨上的一个剪辑片段；``hold_us`` 大于 0 时其后接一段出点帧静帧，``transition_to_next`` 是到下一片段的转场。"""

    clip_id: str
    unit_id: str
    video_path: str
    start_us: int
    source_in_us: int
    source_duration_us: int
    volume: float
    hold_us: int
    transition_to_next: Transition | None = None
    video_version: int | None = None
    fade_in_us: int = 0
    fade_out_us: int = 0
    missing_us: int = 0
    media_duration_us: int = 0
    is_image: bool = False
    content_version_id: str | None = None

    @property
    def source_out_us(self) -> int:
        return self.source_in_us + self.source_duration_us

    @property
    def hold_start_us(self) -> int:
        return self.start_us + self.source_duration_us


@dataclass(frozen=True, slots=True)
class PlacedNarration:
    clip_id: str
    audio_path: str
    start_us: int
    duration_us: int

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


@dataclass(frozen=True, slots=True)
class PlacedBgmAudio:
    """BGM 轨上实际出声的一段：``volume`` 已是响度增益乘以片段音量，淡入淡出以微秒计。"""

    clip_id: str
    audio_path: str
    start_us: int
    source_in_us: int
    duration_us: int
    volume: float
    fade_in_us: int
    fade_out_us: int


@dataclass(frozen=True, slots=True)
class DraftPlacement:
    duration_us: int
    clips: tuple[PlacedClip, ...]
    narrations: tuple[PlacedNarration, ...]
    subtitles: tuple[PlacedSubtitle, ...]
    bgm: tuple[PlacedBgmAudio, ...] = ()


def _clip_subtitles(
    clip: PlacedClip, unit: UnitMaterial, content: EditTimelineContent, *, carries: bool
) -> list[PlacedSubtitle]:
    def cue_at(start_us: int, duration_us: int, cue: UnitCue, sentence: int) -> PlacedSubtitle:
        text = content.subtitle_text(clip.clip_id, sentence, cue.text)
        source = cue.text if text != cue.text else None
        return PlacedSubtitle(start_us, duration_us, text, clip.clip_id, source, sentence)

    if unit.subtitles_follow_narration:
        if not carries:
            return []
        return [cue_at(clip.start_us + cue.start_us, cue.duration_us, cue, at) for at, cue in enumerate(unit.subtitles)]
    placed: list[PlacedSubtitle] = []
    for at, cue in enumerate(unit.subtitles):
        start = max(cue.start_us, clip.source_in_us)
        end = min(cue.end_us, clip.source_out_us)
        if end > start:
            placed.append(cue_at(clip.start_us + start - clip.source_in_us, end - start, cue, at))
    return placed


def _within_timeline[T: (PlacedNarration, PlacedSubtitle)](items: list[T], duration_us: int) -> tuple[T, ...]:
    """按起点排列，超出时间线末尾的部分截断，截成空的丢弃；彼此的重叠保留。"""
    kept: list[T] = []
    for item in sorted(items, key=lambda item: item.start_us):
        end = min(item.end_us, duration_us)
        if end > item.start_us:
            kept.append(replace(item, duration_us=end - item.start_us))
    return tuple(kept)


def stack_tracks[T: (PlacedNarration, PlacedSubtitle)](items: Sequence[T]) -> tuple[tuple[T, ...], ...]:
    """把可能重叠的片段分到尽量少的轨上，每条轨内不重叠：按起点依次放进第一条已空出的轨，都不空就新开一条。"""
    tracks: list[list[T]] = []
    for item in sorted(items, key=lambda item: item.start_us):
        track = next((track for track in tracks if track[-1].end_us <= item.start_us), None)
        if track is None:
            tracks.append([item])
        else:
            track.append(item)
    return tuple(tuple(track) for track in tracks)


def place_timeline(
    content: EditTimelineContent,
    units: Mapping[str, UnitMaterial],
    bgm_sources: Mapping[str, BgmSource] | None = None,
    *,
    allow_gaps: bool = False,
) -> DraftPlacement:
    """预览允许缺片，空位保留。交付时再次检查实际取到的素材，避免并发换版造成错位。"""
    clips: list[PlacedClip] = []
    narrations: list[PlacedNarration] = []
    subtitles: list[PlacedSubtitle] = []
    cursor = 0
    incoming = 0
    for slot in content.slots():
        clip = slot.clip
        cursor = slot.start_us + slot.duration_us
        transition = clip.transition_to_next if clip is not content.clips[-1] else None
        fade_in = incoming
        fade_out = transition.duration_us // 2 if transition else 0
        incoming = transition.duration_us - fade_out if transition else 0
        unit = units.get(clip.unit_id)
        if unit is None or clip.trim is None or (not unit.is_image and clip.trim.out_us > unit.video_duration_us):
            if not allow_gaps:
                raise UnitMaterialUnavailableError(clip.unit_id, f"片段 {clip.id} 缺少可覆盖原区间的素材")
            if clip.trim is None:
                continue
            if unit is None:
                unit = UnitMaterial(clip.unit_id, "", None, 0, 0, ())
        source_in, source_out = clip.trim.in_us, clip.trim.out_us
        placed = PlacedClip(
            clip_id=clip.id,
            unit_id=clip.unit_id,
            video_path=unit.video_path,
            start_us=slot.start_us,
            source_in_us=source_in,
            source_duration_us=source_out - source_in,
            volume=0 if unit.is_image else clip.source_volume * unit.source_gain,
            missing_us=0 if unit.is_image else clip.trim.missing_us(unit.video_duration_us),
            media_duration_us=unit.video_duration_us,
            is_image=unit.is_image,
            video_version=unit.video_version,
            content_version_id=unit.content_version_id,
            hold_us=clip.hold_us,
            transition_to_next=transition,
            fade_in_us=fade_in,
            fade_out_us=fade_out,
        )
        clips.append(placed)
        if clip.carries_narration and unit.narration_path is not None and unit.narration_duration_us is not None:
            narrations.append(PlacedNarration(clip.id, unit.narration_path, slot.start_us, unit.narration_duration_us))
        subtitles.extend(_clip_subtitles(placed, unit, content, carries=clip.carries_narration))
    sources = bgm_sources or {}
    return DraftPlacement(
        duration_us=cursor,
        clips=tuple(clips),
        narrations=_within_timeline(narrations, cursor),
        subtitles=_within_timeline(subtitles, cursor),
        bgm=tuple(
            PlacedBgmAudio(
                clip_id=placed.clip_id,
                audio_path=source.path,
                start_us=placed.start_us,
                source_in_us=placed.source_in_us,
                duration_us=placed.duration_us,
                volume=placed.volume * source.gain,
                fade_in_us=placed.fade_in_us,
                fade_out_us=placed.fade_out_us,
            )
            for placed in place_bgm(content.bgm, cursor)
            if (source := sources.get(placed.bgm_id)) is not None
        ),
    )


__all__ = [
    "DraftPlacement",
    "PlacedBgmAudio",
    "PlacedClip",
    "PlacedNarration",
    "PlacedSubtitle",
    "UnitCue",
    "UnitMaterial",
    "UnitMaterialSource",
    "UnitMaterialUnavailableError",
    "UnitMaterials",
    "place_timeline",
    "stack_tracks",
]
