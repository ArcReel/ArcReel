"""剪辑时间线的批量编辑操作：按片段 ID 定位，依次作用于一份内存中的剪辑内容。

应用是纯函数：输入一个修订的内容、片段编号分配器与一集的素材事实，输出新的内容；任一条操作
非法即抛出带操作序号、片段 ID 与合法取值范围的 ``operation_invalid``，调用方整批不写。

插入、删除、移动会改变相邻关系：前后相邻片段变了的切点一律恢复硬切（清掉前一片段上的
``transition_to_next``），需要时在同一批里随后重新设置。旁白承载片段被删除时，旁白改挂到该
视频单元剩下的第一个片段上；旁白落点把旁白改挂到同一视频单元的指定片段上。

字幕改字只存为这条剪法的覆盖文字，按「片段 + 该镜头第几句」定位，不改台词、不触发配音；``text`` 为 null 撤销覆盖。
省略 ``index`` 时原句须在该镜头里只出现一次。撤销失效改字时按已保存的序号和原句定位。
只有 ``split`` 分割出的后半段沿用前段的改字，普通插入独立使用原句；删除片段时它的改字一并移除。

BGM 片段按绝对起点摆放，与主轨的增删移动互不影响。整批应用后检查本批改动过的 BGM 片段：起点落在时间线内、
淡入淡出容得下，且同一时刻只有一首。超出时间线末尾的部分不在这里拒绝，渲染时截断（见 :mod:`lib.edit_timeline.bgm`）。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, TypeAdapter

from lib.edit_timeline.bgm import bgm_clip_length_us
from lib.edit_timeline.errors import EditTimelineError
from lib.edit_timeline.model import (
    DEFAULT_BGM_FADE_MICROSECONDS,
    DEFAULT_BGM_VOLUME,
    DEFAULT_SOURCE_VOLUME,
    SUBTITLE_TEXT_MAX_LENGTH,
    VOICEOVER_SOURCE_VOLUME,
    BgmClip,
    ClipTrim,
    EditClip,
    EditTimelineContent,
    SubtitleOverride,
    Transition,
    TransitionType,
    clip_number,
    microseconds_to_seconds,
    seconds_to_microseconds,
)
from lib.edit_timeline.sources import EpisodeSources
from lib.speech.speech_composition import SpeechMode

MIN_TRIM_MICROSECONDS = 100_000
"""截取后至少保留的画面时长。"""

MAX_HOLD_MICROSECONDS = 10_000_000
MIN_TRANSITION_MICROSECONDS = 100_000
MAX_TRANSITION_MICROSECONDS = 2_000_000
MIN_BGM_MICROSECONDS = 1_000_000
"""BGM 片段截取后至少保留的时长。"""


def default_source_volume(speech_mode: SpeechMode | None) -> float:
    """新建剪辑片段未指定原声音量时，按视频单元的发声归属取默认值。"""
    return VOICEOVER_SOURCE_VOLUME if speech_mode is SpeechMode.NARRATOR_VOICEOVER else DEFAULT_SOURCE_VOLUME


class _Operation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


_CLIP = Field(min_length=1, description="剪辑片段 ID，如 c3")
_AFTER = Field(description="放到这个剪辑片段之后；null 表示放到最前面")


class TrimSpec(_Operation):
    source_in: FiniteFloat = Field(description="入点，秒，从源素材的开头算起")
    source_out: FiniteFloat = Field(description="出点，秒，须大于入点且不超过视频或静图的时长")


class TransitionSpec(_Operation):
    type: TransitionType = Field(description="转场类型")
    duration: FiniteFloat = Field(description="转场时长，秒，0.1–2")


class InsertClip(_Operation):
    op: Literal["insert"]
    unit_id: str = Field(min_length=1, description="视频单元 ID；同一视频单元可以插入多次")
    after: str | None = _AFTER
    source_volume: FiniteFloat | None = Field(
        default=None, description="原声音量 0–1；省略时画外音单位 0.3，台词与无人声单位 1.0"
    )
    trim: TrimSpec | None = Field(default=None, description="截取；省略时整段使用")
    hold: FiniteFloat = Field(default=0.0, description="尾部定格延长，秒，0–10")
    transition_to_next: TransitionSpec | None = Field(default=None, description="到下一片段的转场；省略为硬切")


class SplitClip(_Operation):
    op: Literal["split"]
    clip: str = _CLIP
    source_at: FiniteFloat = Field(description="切点，从源素材开头算起的秒数，两侧各至少保留 0.1 秒画面")


class DeleteClip(_Operation):
    op: Literal["delete"]
    clip: str = _CLIP


class MoveClip(_Operation):
    op: Literal["move"]
    clip: str = _CLIP
    after: str | None = _AFTER


class SetTrim(_Operation):
    op: Literal["set_trim"]
    clip: str = _CLIP
    trim: TrimSpec | None = Field(description="新的入出点；null 表示取消截取、整段使用")


class SetVolume(_Operation):
    op: Literal["set_volume"]
    clip: str = _CLIP
    volume: FiniteFloat = Field(description="原声音量，线性倍数 0–1，不支持放大")


class SetHold(_Operation):
    op: Literal["set_hold"]
    clip: str = _CLIP
    hold: FiniteFloat = Field(description="尾部定格延长，秒，0–10；0 表示不延长")


class SetTransition(_Operation):
    op: Literal["set_transition"]
    clip: str = _CLIP
    transition: TransitionSpec | None = Field(description="到下一片段的转场；null 表示恢复硬切")


class PlaceNarration(_Operation):
    op: Literal["place_narration"]
    clip: str = Field(
        min_length=1, description="承载旁白的剪辑片段 ID；须是画外音单位的片段，同一视频单元原先承载旁白的片段随之卸下"
    )


_BGM_CLIP = Field(min_length=1, description="BGM 片段 ID，如 b2")


class InsertBgm(_Operation):
    op: Literal["insert_bgm"]
    bgm_id: str = Field(min_length=1, description="BGM ID（如 bgm-3f9a0c21），取自 get_timeline(view=bgm)")
    start: FiniteFloat = Field(description="在剪辑时间线上的绝对起点，秒，须在时间线内")
    source_in: FiniteFloat = Field(default=0.0, description="从 BGM 的第几秒开始用，秒；省略时从头开始")
    source_out: FiniteFloat | None = Field(
        default=None, description="用到 BGM 的第几秒，须大于 source_in 且不超过 BGM 时长；省略时用到结尾"
    )
    volume: FiniteFloat = Field(
        default=DEFAULT_BGM_VOLUME, description="音量 0–1，乘在已统一到 −16 LUFS 的响度上；省略时 0.25"
    )
    fade_in: FiniteFloat = Field(default=DEFAULT_BGM_FADE_MICROSECONDS / 1_000_000, description="淡入，秒；省略时 1")
    fade_out: FiniteFloat = Field(default=DEFAULT_BGM_FADE_MICROSECONDS / 1_000_000, description="淡出，秒；省略时 1")


class SetBgm(_Operation):
    op: Literal["set_bgm"]
    clip: str = _BGM_CLIP
    start: FiniteFloat | None = Field(default=None, description="新的绝对起点，秒；省略不改")
    source_in: FiniteFloat | None = Field(default=None, description="新的入点，秒；省略不改")
    source_out: FiniteFloat | None = Field(default=None, description="新的出点，秒；省略不改")
    volume: FiniteFloat | None = Field(default=None, description="新的音量 0–1；省略不改")
    fade_in: FiniteFloat | None = Field(default=None, description="新的淡入，秒；省略不改")
    fade_out: FiniteFloat | None = Field(default=None, description="新的淡出，秒；省略不改")


class DeleteBgm(_Operation):
    op: Literal["delete_bgm"]
    clip: str = _BGM_CLIP


class SetSubtitle(_Operation):
    op: Literal["set_subtitle"]
    clip: str = Field(description="字幕所在的剪辑片段 ID（get_timeline(view=detail) 的 clips[].id）")
    index: int | None = Field(
        default=None,
        ge=0,
        description="该片段镜头的第几句字幕（clips[].subtitles[].index，从 0 起）；原句在镜头里重复时必填",
    )
    source: str = Field(min_length=1, description="这句字幕的原句（clips[].subtitles[].source），用于确认没有改错句")
    text: str | None = Field(
        description=f"显示文字，1–{SUBTITLE_TEXT_MAX_LENGTH} 字；null 撤销覆盖、恢复原句。只改字幕，不改台词、不重新配音"
    )


type TimelineOperation = Annotated[
    InsertClip
    | SplitClip
    | DeleteClip
    | MoveClip
    | SetTrim
    | SetVolume
    | SetHold
    | SetTransition
    | PlaceNarration
    | InsertBgm
    | SetBgm
    | DeleteBgm
    | SetSubtitle,
    Field(discriminator="op"),
]

TimelineOperationAdapter: TypeAdapter[TimelineOperation] = TypeAdapter(TimelineOperation)


@dataclass(frozen=True, slots=True)
class AppliedBatch:
    """记录直接目标与本批改动，包含相邻转场重置和旁白改挂。"""

    content: EditTimelineContent
    next_clip_number: int
    next_bgm_number: int
    targets: frozenset[str]
    changed: frozenset[str]
    deleted: frozenset[str]


def _invalid(index: int, message: str, *, clip_id: str | None = None, **params: Any) -> EditTimelineError:
    location = f"第 {index + 1} 条操作（operations[{index}]）"
    subject = f"片段 {clip_id}：" if clip_id is not None else ""
    return EditTimelineError(
        "operation_invalid", f"{location}{subject}{message}", operation_index=index, clip_id=clip_id, **params
    )


class _Batch:
    def __init__(
        self, content: EditTimelineContent, next_clip_number: int, next_bgm_number: int, sources: EpisodeSources
    ) -> None:
        self.clips: list[EditClip] = list(content.clips)
        self.bgm: list[BgmClip] = list(content.bgm)
        self.subtitles: dict[tuple[str, int], SubtitleOverride] = {
            (item.clip, item.index): item for item in content.subtitle_overrides
        }
        self.next_clip_number = next_clip_number
        self.next_bgm_number = next_bgm_number
        self.sources = sources
        self.targets: set[str] = set()
        self.last_operation: dict[str, int] = {}
        # 纯改字计入修订，但不参与 last_operation 驱动的转场时间窗校验。
        self.changed_subtitle_clips: set[str] = set()

    def _position(self, index: int, clip_id: str, *, field: str = "clip") -> int:
        if field == "clip":
            self.targets.add(clip_id)
        for position, clip in enumerate(self.clips):
            if clip.id == clip_id:
                return position
        raise _invalid(
            index,
            "剪辑片段不存在（或已在本批前面的操作中删除）",
            clip_id=clip_id,
            field=field,
            allowed="当前修订里的片段 ID",
        )

    def _insertion_point(self, index: int, after: str | None) -> int:
        return 0 if after is None else self._position(index, after, field="after") + 1

    def _touch(self, index: int, clip: EditClip) -> EditClip:
        self.last_operation[clip.id] = index
        return clip

    def _replace(self, index: int, position: int, **changes: Any) -> None:
        updated = self.clips[position].model_copy(update=changes)
        if updated != self.clips[position]:
            self.clips[position] = self._touch(index, updated)

    def _trim(self, index: int, clip_id: str | None, unit_id: str, spec: TrimSpec | None) -> ClipTrim:
        if unit_id not in self.sources.media:
            raise _invalid(index, "镜头已删除", clip_id=clip_id, field="trim", allowed="脚本中的镜头")
        full = self.sources.whole_range(unit_id)
        if spec is None:
            return full
        version, whole_us = full.basis_version, full.out_us
        whole = microseconds_to_seconds(whole_us)
        in_range = 0 <= spec.source_in < spec.source_out <= whole + 0.001
        in_us = seconds_to_microseconds(spec.source_in) if in_range else 0
        out_us = seconds_to_microseconds(spec.source_out) if in_range else 0
        if whole_us < out_us <= whole_us + 1_000:
            out_us = whole_us
        allowed = (
            f"0 ≤ source_in < source_out ≤ {whole}，且至少保留 {microseconds_to_seconds(MIN_TRIM_MICROSECONDS)} 秒"
        )
        if not in_range or out_us > whole_us or out_us - in_us < MIN_TRIM_MICROSECONDS:
            raise _invalid(
                index,
                f"入出点 {spec.source_in}–{spec.source_out} 秒超出范围，镜头 {unit_id} 可用区间"
                f"共 {whole} 秒；合法范围：{allowed}",
                clip_id=clip_id,
                field="trim",
                allowed=allowed,
            )
        return ClipTrim(in_us=in_us, out_us=out_us, basis_version=version)

    def _volume(self, index: int, clip_id: str | None, value: float) -> float:
        if not 0.0 <= value <= 1.0:
            raise _invalid(
                index,
                f"原声音量 {value} 超出范围；合法范围：0–1",
                clip_id=clip_id,
                field="source_volume",
                allowed="0–1",
            )
        return value

    def _hold(self, index: int, clip_id: str | None, value: float) -> int:
        limit = microseconds_to_seconds(MAX_HOLD_MICROSECONDS)
        if not 0 <= value <= limit:
            raise _invalid(
                index,
                f"定格延长 {value} 秒超出范围；合法范围：0–{limit} 秒",
                clip_id=clip_id,
                field="hold",
                allowed=f"0–{limit}",
            )
        return seconds_to_microseconds(value)

    def _transition(self, index: int, clip_id: str | None, spec: TransitionSpec | None) -> Transition | None:
        if spec is None:
            return None
        low = microseconds_to_seconds(MIN_TRANSITION_MICROSECONDS)
        high = microseconds_to_seconds(MAX_TRANSITION_MICROSECONDS)
        if not low <= spec.duration <= high:
            raise _invalid(
                index,
                f"转场时长 {spec.duration} 秒超出范围；合法范围：{low}–{high} 秒",
                clip_id=clip_id,
                field="transition.duration",
                allowed=f"{low}–{high}",
            )
        return Transition(type=spec.type, duration_us=seconds_to_microseconds(spec.duration))

    def _require_next(self, index: int, position: int, transition: Transition | None) -> None:
        if transition is not None and position == len(self.clips) - 1:
            raise _invalid(
                index,
                "它是最后一个剪辑片段，后面没有下一片段，不能设置转场",
                clip_id=self.clips[position].id,
                field="transition",
                allowed="不是最后一个的片段",
            )

    def _next_ids(self) -> dict[str, str | None]:
        return {
            clip.id: (self.clips[position + 1].id if position + 1 < len(self.clips) else None)
            for position, clip in enumerate(self.clips)
        }

    def _reset_broken_cuts(self, index: int, before: dict[str, str | None]) -> None:
        after = self._next_ids()
        for position, clip in enumerate(self.clips):
            if clip.transition_to_next is not None and before.get(clip.id, after[clip.id]) != after[clip.id]:
                self._replace(index, position, transition_to_next=None)

    def apply(self, index: int, operation: TimelineOperation) -> None:
        match operation:
            case InsertClip():
                self._insert(index, operation)
            case SplitClip():
                self._split(index, operation)
            case DeleteClip():
                self._delete(index, operation)
            case MoveClip():
                self._move(index, operation)
            case SetTrim(clip=clip_id, trim=spec):
                position = self._position(index, clip_id)
                trim = self._trim(index, clip_id, self.clips[position].unit_id, spec)
                self._replace(index, position, trim=trim)
            case SetVolume(clip=clip_id, volume=volume):
                position = self._position(index, clip_id)
                self._replace(index, position, source_volume=self._volume(index, clip_id, volume))
            case SetHold(clip=clip_id, hold=hold):
                position = self._position(index, clip_id)
                self._replace(index, position, hold_us=self._hold(index, clip_id, hold))
            case SetTransition(clip=clip_id, transition=spec):
                position = self._position(index, clip_id)
                transition = self._transition(index, clip_id, spec)
                self._require_next(index, position, transition)
                self._replace(index, position, transition_to_next=transition)
            case PlaceNarration():
                self._place_narration(index, operation)
            case InsertBgm():
                self._insert_bgm(index, operation)
            case SetBgm():
                self._set_bgm(index, operation)
            case DeleteBgm(clip=clip_id):
                self._touch_bgm(index, self.bgm.pop(self._bgm_position(index, clip_id)))
            case SetSubtitle():
                self._set_subtitle(index, operation)

    def _set_subtitle(self, index: int, operation: SetSubtitle) -> None:
        clip = self.clips[self._position(index, operation.clip)]
        unit = self.sources.unit(clip.unit_id)
        sentences = tuple(line.text for line in unit.subtitle_sentences) if unit is not None else ()
        listing = " / ".join(f"{at}: {sentence}" for at, sentence in enumerate(sentences)) or "（该镜头没有字幕）"
        if operation.index is None:
            matches = [at for at, sentence in enumerate(sentences) if sentence == operation.source]
            if len(matches) > 1:
                raise _invalid(
                    index,
                    f"「{operation.source}」在片段 {clip.id} 的镜头里出现 {len(matches)} 次，用 index 指明改第几句",
                    clip_id=clip.id,
                    field="index",
                    allowed=listing,
                )
            at = matches[0] if matches else None
        elif operation.text is None:
            # 原句可能已经改写或移除，撤销时只按保存的覆盖核对目标。
            at = operation.index
        else:
            at = (
                operation.index
                if operation.index < len(sentences) and sentences[operation.index] == operation.source
                else None
            )
        if at is None:
            raise _invalid(
                index,
                f"「{operation.source}」不是片段 {clip.id}（视频单元 {clip.unit_id}）当前的字幕原句"
                + ("" if operation.index is None else f"第 {operation.index} 句"),
                clip_id=clip.id,
                field="source",
                allowed=listing,
            )
        text = None if operation.text is None else operation.text.strip()
        if text is None or text == operation.source:
            saved = self.subtitles.get((clip.id, at))
            if saved is None and text is not None:
                return
            if saved is None or saved.source != operation.source:
                raise _invalid(
                    index,
                    f"第 {at} 句没有与「{operation.source}」匹配的字幕覆盖",
                    clip_id=clip.id,
                    field="source",
                    allowed=saved.source if saved else "subtitle_overrides 中的片段、序号和原句",
                )
            del self.subtitles[(clip.id, at)]
            self.changed_subtitle_clips.add(clip.id)
            return
        if not text or len(text) > SUBTITLE_TEXT_MAX_LENGTH:
            raise _invalid(
                index,
                f"字幕文字须为 1–{SUBTITLE_TEXT_MAX_LENGTH} 字",
                clip_id=clip.id,
                field="text",
                allowed=f"1–{SUBTITLE_TEXT_MAX_LENGTH} 字，或 null 撤销",
            )
        override = SubtitleOverride(clip=clip.id, index=at, source=operation.source, text=text)
        if self.subtitles.get((clip.id, at)) != override:
            self.subtitles[(clip.id, at)] = override
            self.changed_subtitle_clips.add(clip.id)

    def _split(self, index: int, operation: SplitClip) -> None:
        position = self._position(index, operation.clip)
        clip = self.clips[position]
        trim = clip.trim
        if trim is None or clip.unit_id not in self.sources.media:
            raise _invalid(index, "片段没有可分割的源区间", clip_id=clip.id, field="clip", allowed="有明确入出点的镜头")
        # 切点按毫秒提交，向区间内取整，不改写素材原有的微秒级边界。
        low = ((trim.in_us + MIN_TRIM_MICROSECONDS + 999) // 1000) / 1000
        high = ((trim.out_us - MIN_TRIM_MICROSECONDS) // 1000) / 1000
        if not low <= operation.source_at <= high:
            raise _invalid(
                index,
                "分割后两侧画面均须至少保留 0.1 秒",
                clip_id=clip.id,
                field="source_at",
                allowed=f"{low} ≤ source_at ≤ {high}" if low <= high else "至少有 0.2 秒画面的片段",
            )
        cut = seconds_to_microseconds(operation.source_at)
        self._replace(index, position, trim=trim.model_copy(update={"out_us": cut}), hold_us=0, transition_to_next=None)
        right = EditClip(
            id=f"c{self.next_clip_number}",
            unit_id=clip.unit_id,
            trim=trim.model_copy(update={"in_us": cut}),
            source_volume=clip.source_volume,
            hold_us=clip.hold_us,
            transition_to_next=clip.transition_to_next,
        )
        self.clips.insert(position + 1, self._touch(index, right))
        self.next_clip_number += 1
        for (owner, at), item in list(self.subtitles.items()):
            if owner == clip.id:
                self.subtitles[(right.id, at)] = item.model_copy(update={"clip": right.id})

    def _insert(self, index: int, operation: InsertClip) -> None:
        unit = self.sources.unit(operation.unit_id)
        if unit is None:
            raise _invalid(
                index,
                f"视频单元 {operation.unit_id} 不在集（id={self.sources.script.episode}）的脚本里",
                field="unit_id",
                allowed=f"集（id={self.sources.script.episode}）脚本中的视频单元 ID",
            )
        clip_id = f"c{self.next_clip_number}"
        clip = EditClip(
            id=clip_id,
            unit_id=unit.unit_id,
            trim=self._trim(index, None, unit.unit_id, operation.trim),
            source_volume=(
                self._volume(index, None, operation.source_volume)
                if operation.source_volume is not None
                else default_source_volume(unit.speech_mode)
            ),
            hold_us=self._hold(index, None, operation.hold),
            carries_narration=not any(item.carries_narration for item in self.clips if item.unit_id == unit.unit_id),
            transition_to_next=self._transition(index, None, operation.transition_to_next),
        )
        before = self._next_ids()
        position = self._insertion_point(index, operation.after)
        self.clips.insert(position, self._touch(index, clip))
        self.next_clip_number += 1
        self._require_next(index, position, clip.transition_to_next)
        self._reset_broken_cuts(index, before)

    def _place_narration(self, index: int, operation: PlaceNarration) -> None:
        position = self._position(index, operation.clip)
        unit_id = self.clips[position].unit_id
        unit = self.sources.unit(unit_id)
        if unit is None or unit.speech_mode is not SpeechMode.NARRATOR_VOICEOVER:
            raise _invalid(
                index,
                f"视频单元 {unit_id} 不是脚本里的画外音单位，没有旁白可挂",
                clip_id=operation.clip,
                field="clip",
                allowed="画外音单位的剪辑片段",
            )
        for other, clip in enumerate(self.clips):
            if clip.unit_id == unit_id and other != position:
                self._replace(index, other, carries_narration=False)
        self._replace(index, position, carries_narration=True)

    def _delete(self, index: int, operation: DeleteClip) -> None:
        position = self._position(index, operation.clip)
        before = self._next_ids()
        removed = self.clips.pop(position)
        self._touch(index, removed)
        if removed.carries_narration:
            heir = next((p for p, clip in enumerate(self.clips) if clip.unit_id == removed.unit_id), None)
            if heir is not None:
                self._replace(index, heir, carries_narration=True)
        self._reset_broken_cuts(index, before)

    def _move(self, index: int, operation: MoveClip) -> None:
        position = self._position(index, operation.clip)
        if operation.after == operation.clip:
            raise _invalid(
                index, "不能放到自己之后", clip_id=operation.clip, field="after", allowed="其他片段的 ID 或 null"
            )
        before = self._next_ids()
        moving = self.clips.pop(position)
        destination = self._insertion_point(index, operation.after)
        self.clips.insert(destination, self._touch(index, moving) if destination != position else moving)
        self._reset_broken_cuts(index, before)

    def _bgm_position(self, index: int, clip_id: str) -> int:
        self.targets.add(clip_id)
        for position, clip in enumerate(self.bgm):
            if clip.id == clip_id:
                return position
        raise _invalid(
            index,
            "BGM 片段不存在（或已在本批前面的操作中删除）",
            clip_id=clip_id,
            field="clip",
            allowed="当前修订里的 BGM 片段 ID",
        )

    def _touch_bgm(self, index: int, clip: BgmClip) -> BgmClip:
        self.last_operation[clip.id] = index
        return clip

    def _bgm_duration_us(self, index: int, clip_id: str | None, bgm_id: str) -> int:
        media = self.sources.bgm.get(bgm_id)
        if media is None:
            raise _invalid(
                index,
                f"BGM {bgm_id} 不在项目里（或文件已不在）",
                clip_id=clip_id,
                field="bgm_id",
                allowed="get_timeline(view='bgm') 列出的 BGM ID",
            )
        return media.duration_us

    def _bgm_range(
        self, index: int, clip_id: str | None, bgm_id: str, source_in: float, source_out: float | None
    ) -> tuple[int, int]:
        whole_us = self._bgm_duration_us(index, clip_id, bgm_id)
        whole = microseconds_to_seconds(whole_us)
        out = whole if source_out is None else source_out
        in_range = 0 <= source_in < out <= whole + 0.001
        in_us = seconds_to_microseconds(source_in) if in_range else 0
        out_us = min(seconds_to_microseconds(out), whole_us) if in_range else 0
        minimum = microseconds_to_seconds(MIN_BGM_MICROSECONDS)
        allowed = f"0 ≤ source_in < source_out ≤ {whole}，且至少保留 {minimum} 秒"
        if not in_range or out_us - in_us < min(MIN_BGM_MICROSECONDS, whole_us):
            raise _invalid(
                index,
                f"入出点 {source_in}–{out} 秒超出范围，BGM {bgm_id} 共 {whole} 秒；合法范围：{allowed}",
                clip_id=clip_id,
                field="source_in/source_out",
                allowed=allowed,
            )
        return in_us, out_us

    def _bgm_volume(self, index: int, clip_id: str | None, value: float) -> float:
        if not 0.0 <= value <= 1.0:
            raise _invalid(
                index, f"BGM 音量 {value} 超出范围；合法范围：0–1", clip_id=clip_id, field="volume", allowed="0–1"
            )
        return value

    def _seconds_at_least_zero(self, index: int, clip_id: str | None, field: str, value: float) -> int:
        if value < 0:
            raise _invalid(index, f"{field} 不能为负数", clip_id=clip_id, field=field, allowed="≥ 0")
        return seconds_to_microseconds(value)

    def _insert_bgm(self, index: int, operation: InsertBgm) -> None:
        in_us, out_us = self._bgm_range(index, None, operation.bgm_id, operation.source_in, operation.source_out)
        clip = BgmClip(
            id=f"b{self.next_bgm_number}",
            bgm_id=operation.bgm_id,
            start_us=self._seconds_at_least_zero(index, None, "start", operation.start),
            in_us=in_us,
            out_us=out_us,
            volume=self._bgm_volume(index, None, operation.volume),
            fade_in_us=self._seconds_at_least_zero(index, None, "fade_in", operation.fade_in),
            fade_out_us=self._seconds_at_least_zero(index, None, "fade_out", operation.fade_out),
        )
        self.next_bgm_number += 1
        self.bgm.append(self._touch_bgm(index, clip))

    def _set_bgm(self, index: int, operation: SetBgm) -> None:
        clip_id = operation.clip
        position = self._bgm_position(index, clip_id)
        current = self.bgm[position]
        changes: dict[str, Any] = {}
        if operation.source_in is not None or operation.source_out is not None:
            changes["in_us"], changes["out_us"] = self._bgm_range(
                index,
                clip_id,
                current.bgm_id,
                operation.source_in if operation.source_in is not None else microseconds_to_seconds(current.in_us),
                operation.source_out if operation.source_out is not None else microseconds_to_seconds(current.out_us),
            )
        if operation.start is not None:
            changes["start_us"] = self._seconds_at_least_zero(index, clip_id, "start", operation.start)
        if operation.volume is not None:
            changes["volume"] = self._bgm_volume(index, clip_id, operation.volume)
        if operation.fade_in is not None:
            changes["fade_in_us"] = self._seconds_at_least_zero(index, clip_id, "fade_in", operation.fade_in)
        if operation.fade_out is not None:
            changes["fade_out_us"] = self._seconds_at_least_zero(index, clip_id, "fade_out", operation.fade_out)
        updated = current.model_copy(update=changes)
        if updated != current:
            self.bgm[position] = self._touch_bgm(index, updated)

    def check_transition_windows(self) -> None:
        """被本批改动过的片段须容得下两侧转场各占的一半；已删除单元与素材未知的片段不查。"""
        for position, clip in enumerate(self.clips):
            previous = self.clips[position - 1] if position > 0 else None
            owners = [item for item in (previous, clip) if item is not None]
            indexes = [self.last_operation[item.id] for item in owners if item.id in self.last_operation]
            if not indexes:
                continue
            incoming = previous.transition_to_next if previous is not None else None
            outgoing = clip.transition_to_next
            total_us = sum(t.duration_us for t in (incoming, outgoing) if t is not None)
            duration_us = clip.duration_us if clip.trim else None
            if total_us == 0 or duration_us is None or total_us <= 2 * duration_us:
                continue
            limit = microseconds_to_seconds(2 * duration_us)
            raise _invalid(
                max(indexes),
                f"片段时长 {microseconds_to_seconds(duration_us)} 秒，容不下两侧转场各占的一半："
                f"进出两个转场的时长之和须 ≤ {limit} 秒，当前为 {microseconds_to_seconds(total_us)} 秒",
                clip_id=clip.id,
                field="transition.duration",
                allowed=f"两侧转场时长之和 ≤ {limit}",
            )

    def _timeline_duration_us(self) -> int:
        return sum(clip.duration_us for clip in self.clips)

    def check_bgm(self) -> None:
        """被本批改动过的 BGM 片段：起点在时间线内，且不与其他 BGM 片段重叠。"""
        touched = [clip for clip in self.bgm if clip.id in self.last_operation]
        if not touched:
            return
        total_us = self._timeline_duration_us()
        total = microseconds_to_seconds(total_us)
        for clip in touched:
            index = self.last_operation[clip.id]
            if clip.start_us >= total_us:
                raise _invalid(
                    index,
                    f"起点 {microseconds_to_seconds(clip.start_us)} 秒不在时间线内（时间线共 {total} 秒）",
                    clip_id=clip.id,
                    field="start",
                    allowed=f"0 ≤ start < {total}",
                )
        ordered = sorted(self.bgm, key=_bgm_order)
        for previous, following in pairwise(ordered):
            previous_end = previous.start_us + bgm_clip_length_us(previous)
            if previous_end <= following.start_us:
                continue
            indexes = [self.last_operation[clip.id] for clip in (previous, following) if clip.id in self.last_operation]
            if not indexes:
                continue
            subject = following if following.id in self.last_operation else previous
            other = previous if subject is following else following
            raise _invalid(
                max(indexes),
                f"与 BGM 片段 {other.id}（{microseconds_to_seconds(other.start_us)}–"
                f"{microseconds_to_seconds(other.start_us + bgm_clip_length_us(other))} 秒）重叠，同一时刻只能有一首 BGM",
                clip_id=subject.id,
                field="start",
                allowed=f"不与 {other.id} 重叠的起点或更短的截取",
            )


def _bgm_order(clip: BgmClip) -> tuple[int, int]:
    return clip.start_us, clip_number(clip.id)


def apply_operations(
    content: EditTimelineContent,
    next_clip_number: int,
    operations: Sequence[TimelineOperation],
    sources: EpisodeSources,
    *,
    next_bgm_number: int,
) -> AppliedBatch:
    """依次应用并校验整批操作。"""
    batch = _Batch(content, next_clip_number, next_bgm_number, sources)
    deleted = set()
    for index, operation in enumerate(operations):
        batch.apply(index, operation)
        # 同一批内刚插入又删除的片段从未发布，不列在客户端要移除的 ID 中。
        if isinstance(operation, DeleteClip) and clip_number(operation.clip) < next_clip_number:
            deleted.add(operation.clip)
        if isinstance(operation, DeleteBgm) and clip_number(operation.clip) < next_bgm_number:
            deleted.add(operation.clip)
    batch.check_transition_windows()
    batch.check_bgm()
    # 片段删除后它的改字不再有显示的地方，一并移除
    remaining = {clip.id for clip in batch.clips}
    return AppliedBatch(
        content=EditTimelineContent(
            clips=tuple(batch.clips),
            bgm=tuple(sorted(batch.bgm, key=_bgm_order)),
            subtitle_overrides=tuple(batch.subtitles[key] for key in sorted(batch.subtitles) if key[0] in remaining),
        ),
        next_clip_number=batch.next_clip_number,
        next_bgm_number=batch.next_bgm_number,
        targets=frozenset(batch.targets),
        changed=frozenset(batch.last_operation) | batch.changed_subtitle_clips,
        deleted=frozenset(deleted),
    )


def restore_changes(before: EditTimelineContent, after: EditTimelineContent) -> tuple[frozenset[str], frozenset[str]]:
    """恢复整版时比较字段和共有片段的相对位置，返回受影响与删除的 ID。"""
    old = {clip.id: clip for clip in (*before.clips, *before.bgm)}
    new = {clip.id: clip for clip in (*after.clips, *after.bgm)}
    changed = {key for key, clip in new.items() if old.get(key) != clip}
    subtitle_changes = set(before.subtitle_overrides) ^ set(after.subtitle_overrides)
    changed.update(item.clip for item in subtitle_changes if item.clip in new)
    previous = (clip.id for clip in before.clips if clip.id in new)
    current = (clip.id for clip in after.clips if clip.id in old)
    for left, right in zip(previous, current, strict=True):
        if left != right:
            changed.update((left, right))
    return frozenset(changed), frozenset(old.keys() - new.keys())


def sorted_clip_ids(clip_ids: set[str] | frozenset[str]) -> tuple[str, ...]:
    """剪辑片段在前、BGM 片段在后，各按编号排列。"""
    return tuple(sorted(clip_ids, key=lambda clip_id: (clip_id.startswith("b"), clip_number(clip_id))))


__all__ = [
    "MAX_HOLD_MICROSECONDS",
    "MAX_TRANSITION_MICROSECONDS",
    "MIN_BGM_MICROSECONDS",
    "MIN_TRANSITION_MICROSECONDS",
    "MIN_TRIM_MICROSECONDS",
    "AppliedBatch",
    "DeleteBgm",
    "DeleteClip",
    "InsertBgm",
    "InsertClip",
    "MoveClip",
    "PlaceNarration",
    "SetBgm",
    "SetHold",
    "SetSubtitle",
    "SetTransition",
    "SetTrim",
    "SetVolume",
    "SplitClip",
    "TimelineOperation",
    "TimelineOperationAdapter",
    "TransitionSpec",
    "TrimSpec",
    "apply_operations",
    "default_source_volume",
    "restore_changes",
    "sorted_clip_ids",
]
