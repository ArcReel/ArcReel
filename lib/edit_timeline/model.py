"""剪辑时间线的领域模型（ADR 0007）。

一集可以有多条具名剪辑时间线；每条的当前正文与不可变修订分开存储。修订内容由
剪辑片段排成的主轨与 BGM 轨组成；内部时间一律是整数微秒，秒制只出现在读取投影与工具入参上。
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from lib.project.revision_store import AuthorKind, RevisionAuthor

EDIT_TIMELINE_DOCUMENT_SCHEMA = 2

MICROSECONDS_PER_SECOND = 1_000_000

DEFAULT_SOURCE_VOLUME = 1.0
"""台词与无人声单位的剪辑片段原声默认音量：保持原音量。"""

VOICEOVER_SOURCE_VOLUME = 0.3
"""画外音单位的剪辑片段原声默认音量：整轨压低，作为旁白下的环境声垫底。"""

DEFAULT_BGM_VOLUME = 0.25
DEFAULT_BGM_FADE_MICROSECONDS = 1_000_000

TIMELINE_NAME_MAX_LENGTH = 40

TIMELINE_ID_PATTERN = r"^tl-[0-9a-f]{8}$"
CLIP_ID_PATTERN = r"^c[1-9][0-9]*$"
BGM_CLIP_ID_PATTERN = r"^b[1-9][0-9]*$"
ANY_CLIP_ID_PATTERN = r"^[cb][1-9][0-9]*$"
"""剪辑片段（``c``）或 BGM 片段（``b``）的 ID。"""

_TIMELINE_ID_RE = re.compile(TIMELINE_ID_PATTERN)

type Microseconds = Annotated[int, Field(ge=0, strict=True)]
type Volume = Annotated[float, Field(ge=0.0, le=1.0)]
type TimelineName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=TIMELINE_NAME_MAX_LENGTH)
]


def is_timeline_id(value: object) -> bool:
    return isinstance(value, str) and _TIMELINE_ID_RE.fullmatch(value) is not None


def seconds_to_microseconds(seconds: float) -> int:
    """秒按毫秒精度规整后换算成整数微秒。"""
    return round(round(seconds, 3) * MICROSECONDS_PER_SECOND)


def microseconds_to_seconds(microseconds: int) -> float:
    """整数微秒换算成最多三位小数的秒。"""
    return round(microseconds / MICROSECONDS_PER_SECOND, 3)


class TransitionType(StrEnum):
    """ArcReel 转场词表：每一项同时对应一个剪映非 VIP 预设与一个 ffmpeg ``xfade`` 等效效果。

    硬切不在词表里，剪辑片段没有转场即为硬切。
    """

    DISSOLVE = "dissolve"
    FADE_BLACK = "fade_black"
    FADE_WHITE = "fade_white"
    PUSH_LEFT = "push_left"
    PUSH_RIGHT = "push_right"
    PUSH_UP = "push_up"
    PUSH_DOWN = "push_down"
    WIPE_LEFT = "wipe_left"
    WIPE_RIGHT = "wipe_right"
    WIPE_UP = "wipe_up"
    WIPE_DOWN = "wipe_down"
    CIRCLE = "circle"
    CURTAIN_HORIZONTAL = "curtain_horizontal"
    CURTAIN_VERTICAL = "curtain_vertical"
    MOSAIC = "mosaic"
    BLUR = "blur"
    RADIAL = "radial"
    GRADIENT_WIPE = "gradient_wipe"
    SQUEEZE = "squeeze"


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Transition(_Frozen):
    """相邻两个剪辑片段之间的转场；窗口以切点为中心，前后各占一半，不改变总时长。"""

    type: TransitionType
    duration_us: Microseconds


class ClipTrim(_Frozen):
    """剪辑片段的截取：入出点随修订保存。basis_version 只记录剪入时的版本，静图或缺片时为空。"""

    in_us: Microseconds
    out_us: Microseconds
    basis_version: int | None = Field(default=None, ge=1, strict=True)

    def missing_us(self, available: int) -> int:
        """只计入出点内的缺口。入点已在片尾之后时，整段源区间都缺失。"""
        return max(0, self.out_us - max(self.in_us, available))

    @model_validator(mode="after")
    def _out_after_in(self) -> ClipTrim:
        if self.out_us <= self.in_us:
            raise ValueError("out_us must be greater than in_us")
        return self


class EditClip(_Frozen):
    """主轨上的一格：引用视频单元，画面一律取该单元的 current 视频版本。

    ``trim`` 为空仅表示旧记录的区间无法确定；``transition_to_next`` 为 None 时与下一片段硬切。
    """

    id: str = Field(pattern=CLIP_ID_PATTERN)
    unit_id: str = Field(min_length=1)
    trim: ClipTrim | None = None
    source_volume: Volume
    hold_us: Microseconds = 0
    carries_narration: bool = False
    reason: str | None = None
    transition_to_next: Transition | None = None

    @property
    def duration_us(self) -> int:
        return self.trim.out_us - self.trim.in_us + self.hold_us if self.trim else 0


class BgmClip(_Frozen):
    """BGM 轨上的一段：同一时刻只有一首，超出时间线末尾的部分截断。"""

    id: str = Field(pattern=BGM_CLIP_ID_PATTERN)
    bgm_id: str = Field(min_length=1)
    start_us: Microseconds
    in_us: Microseconds
    out_us: Microseconds
    volume: Volume = DEFAULT_BGM_VOLUME
    fade_in_us: Microseconds = DEFAULT_BGM_FADE_MICROSECONDS
    fade_out_us: Microseconds = DEFAULT_BGM_FADE_MICROSECONDS

    @model_validator(mode="after")
    def _out_after_in(self) -> BgmClip:
        if self.out_us <= self.in_us:
            raise ValueError("out_us must be greater than in_us")
        return self


SUBTITLE_TEXT_MAX_LENGTH = 200


class SubtitleOverride(_Frozen):
    """字幕逐条改字：只替换这条剪法里一个片段上一句字幕的显示文字，不改台词，也不触发配音。

    按「片段 ID + 该片段镜头的第几句」定位，与片段排在哪、切点在哪无关；同一镜头里重复的句子、
    同一镜头在多个片段里的复用各自独立。``source`` 记下改字时的原句：台词改动后该位置不再是这句，
    覆盖随之不再生效，不会套到别的句子上。
    """

    clip: str = Field(pattern=CLIP_ID_PATTERN)
    index: int = Field(ge=0)
    source: str = Field(min_length=1)
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=SUBTITLE_TEXT_MAX_LENGTH)]


@dataclass(frozen=True, slots=True)
class ClipSlot:
    clip: EditClip
    start_us: int

    @property
    def duration_us(self) -> int:
        return self.clip.duration_us


class EditTimelineContent(_Frozen):
    """一个修订的剪辑内容：主轨按相对顺序排列，绝对时间由读取时计算。"""

    clips: tuple[EditClip, ...] = ()
    bgm: tuple[BgmClip, ...] = ()
    subtitle_overrides: tuple[SubtitleOverride, ...] = Field(default=(), exclude_if=lambda value: not value)
    """没有改字时不写出，未改字的修订与旧版逐字节一致。"""

    def slots(self) -> Iterator[ClipSlot]:
        """按修订累计切点，素材换版、缺失和转场均不移动切点。"""
        cursor = 0
        for clip in self.clips:
            yield ClipSlot(clip, cursor)
            cursor += clip.duration_us

    @model_validator(mode="after")
    def _unique_ids(self) -> EditTimelineContent:
        clip_ids = [clip.id for clip in self.clips]
        if len(set(clip_ids)) != len(clip_ids):
            raise ValueError("clip ids must be unique")
        bgm_ids = [clip.id for clip in self.bgm]
        if len(set(bgm_ids)) != len(bgm_ids):
            raise ValueError("bgm clip ids must be unique")
        keys = [(item.clip, item.index) for item in self.subtitle_overrides]
        if len(set(keys)) != len(keys):
            raise ValueError("subtitle overrides must be unique per clip and sentence index")
        return self

    def subtitle_text(self, clip_id: str, index: int, source: str) -> str:
        """片段上第 index 句字幕实际显示的文字；该位置已不是改字时的原句时显示原句。"""
        return next(
            (
                item.text
                for item in self.subtitle_overrides
                if item.clip == clip_id and item.index == index and item.source == source
            ),
            source,
        )

    @model_validator(mode="after")
    def _one_narration_carrier_per_unit(self) -> EditTimelineContent:
        carriers = [clip.unit_id for clip in self.clips if clip.carries_narration]
        if len(set(carriers)) != len(carriers):
            raise ValueError("a video unit's narration can be carried by at most one clip")
        return self


def clip_number(clip_id: str) -> int:
    """片段编号里的序号：``c12`` / ``b3`` → 12 / 3。"""
    return int(clip_id[1:])


class TimelineRevision(_Frozen):
    """不可变修订；回滚与复制同样追加新修订，不改写旧修订。"""

    number: int = Field(ge=1, strict=True)
    parent: int | None = Field(default=None, ge=1, strict=True)
    author: RevisionAuthor
    summary: str = Field(min_length=1)
    created_at: str
    content: EditTimelineContent
    changed_clip_ids: tuple[Annotated[str, Field(pattern=ANY_CLIP_ID_PATTERN)], ...] | None = None
    """本修订实际改动的剪辑片段与 BGM 片段（含批内改后恢复）。"""
    restored_from: int | None = Field(default=None, ge=1, strict=True)
    """回滚产生的修订记录它还原到的修订号；内容取自那一修订，历史不改写。"""


class EditTimelineDocument(_Frozen):
    """一条剪辑时间线的持久化形态。

    ``next_clip_number`` / ``next_bgm_number`` 是片段编号分配器：编号在这条时间线内稳定、不复用。
    """

    schema_version: Literal[2] = EDIT_TIMELINE_DOCUMENT_SCHEMA
    id: str = Field(pattern=TIMELINE_ID_PATTERN)
    episode: int = Field(ge=1, strict=True)
    name: TimelineName
    created_at: str
    next_clip_number: int = Field(ge=1, strict=True)
    next_bgm_number: int = Field(default=1, ge=1, strict=True)
    latest: TimelineRevision

    @model_validator(mode="after")
    def _check_allocators(self) -> EditTimelineDocument:
        if any(clip_number(clip.id) >= self.next_clip_number for clip in self.latest.content.clips):
            raise ValueError("clip ids must be allocated below next_clip_number")
        if any(clip_number(clip.id) >= self.next_bgm_number for clip in self.latest.content.bgm):
            raise ValueError("bgm clip ids must be allocated below next_bgm_number")
        return self


__all__ = [
    "ANY_CLIP_ID_PATTERN",
    "BGM_CLIP_ID_PATTERN",
    "CLIP_ID_PATTERN",
    "DEFAULT_BGM_FADE_MICROSECONDS",
    "DEFAULT_BGM_VOLUME",
    "DEFAULT_SOURCE_VOLUME",
    "EDIT_TIMELINE_DOCUMENT_SCHEMA",
    "MICROSECONDS_PER_SECOND",
    "SUBTITLE_TEXT_MAX_LENGTH",
    "TIMELINE_ID_PATTERN",
    "TIMELINE_NAME_MAX_LENGTH",
    "VOICEOVER_SOURCE_VOLUME",
    "AuthorKind",
    "BgmClip",
    "ClipSlot",
    "ClipTrim",
    "EditClip",
    "EditTimelineContent",
    "EditTimelineDocument",
    "RevisionAuthor",
    "SubtitleOverride",
    "TimelineName",
    "TimelineRevision",
    "Transition",
    "TransitionType",
    "clip_number",
    "is_timeline_id",
    "microseconds_to_seconds",
    "seconds_to_microseconds",
]
