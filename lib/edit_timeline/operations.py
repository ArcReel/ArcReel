"""剪辑时间线的批量编辑操作：按片段 ID 定位，依次作用于一份内存中的剪辑内容。

应用是纯函数：输入一个修订的内容、片段编号分配器与一集的素材事实，输出新的内容；任一条操作
非法即抛出带操作序号、片段 ID 与合法取值范围的 ``operation_invalid``，调用方整批不写。

插入、删除、移动会改变相邻关系：前后相邻片段变了的切点一律恢复硬切（清掉前一片段上的
``transition_to_next``），需要时在同一批里随后重新设置。旁白承载片段被删除时，旁白改挂到该
视频单元剩下的第一个片段上；旁白落点把旁白改挂到同一视频单元的指定片段上。

字幕改字只存为这条剪法的覆盖文字，按「片段 + 该镜头第几句」定位，不改台词、不触发配音；``text`` 为 null 撤销覆盖。
省略 ``index`` 时原句须在该镜头里只出现一次。撤销失效改字时按已保存的序号和原句定位。
只有 ``split`` 分割出的后半段沿用前段的改字，普通插入独立使用原句；删除片段时它的改字一并移除。

音频片段按绝对时间摆放，允许同时播放，超出主轨的部分在摆放时截断。
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, TypeAdapter, model_validator

from lib.edit_timeline.errors import EditTimelineError
from lib.edit_timeline.materials import duration_us, resolve
from lib.edit_timeline.model import (
    DEFAULT_SOURCE_VOLUME,
    SUBTITLE_TEXT_MAX_LENGTH,
    VOICEOVER_SOURCE_VOLUME,
    AudioClip,
    AudioRole,
    ClipTrim,
    EditClip,
    EditTimelineContent,
    MaterialClipSource,
    ShotClipSource,
    SubtitleOverride,
    Transition,
    TransitionType,
    clip_number,
    microseconds_to_seconds,
    seconds_to_microseconds,
)
from lib.edit_timeline.sources import EpisodeSources
from lib.material.materials import MaterialRecord
from lib.speech.speech_composition import SpeechMode

MIN_TRIM_MICROSECONDS = 100_000
"""截取后至少保留的画面时长。"""

MAX_HOLD_MICROSECONDS = 10_000_000
MIN_TRANSITION_MICROSECONDS = 100_000
MAX_TRANSITION_MICROSECONDS = 2_000_000
MIN_AUDIO_MICROSECONDS = 50_000
"""音频片段截取后至少保留的时长。"""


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
    unit_id: str | None = Field(default=None, min_length=1)
    material_id: str | None = Field(default=None, min_length=1)
    duration: FiniteFloat | None = None
    after: str | None = _AFTER
    source_volume: FiniteFloat | None = Field(
        default=None, description="原声音量 0–1；省略时画外音单位 0.3，台词与无人声单位 1.0"
    )
    trim: TrimSpec | None = Field(default=None, description="截取；省略时整段使用")
    hold: FiniteFloat = Field(default=0.0, description="尾部定格延长，秒，0–10")
    transition_to_next: TransitionSpec | None = Field(default=None, description="到下一片段的转场；省略为硬切")


class SplitClip(_Operation):
    expected_video_version: int | None = Field(default=None, ge=1, strict=True)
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
    expected_video_version: int | None = Field(default=None, ge=1, strict=True)
    use_recommended_out: bool = False
    op: Literal["set_trim"]
    clip: str = _CLIP
    trim: TrimSpec | None = Field(description="新的入出点；null 表示取消截取、整段使用")

    @model_validator(mode="after")
    def require_version(self):
        if self.use_recommended_out and self.expected_video_version is None:
            raise ValueError("use_recommended_out requires expected_video_version")
        return self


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


class RebindMaterial(_Operation):
    op: Literal["rebind_material"]
    clip: str = _CLIP
    material_id: str = Field(min_length=1)


class _AudioFields(_Operation):
    trim: TrimSpec | None = None
    volume: FiniteFloat | None = None
    fade_in: FiniteFloat | None = None
    fade_out: FiniteFloat | None = None


class AddAudio(_AudioFields):
    op: Literal["add_audio"]
    material_id: str = Field(min_length=1)
    role: AudioRole
    start: FiniteFloat


class UpdateAudio(_AudioFields):
    op: Literal["update_audio"]
    clip: str = _CLIP
    role: AudioRole | None = None
    start: FiniteFloat | None = None
    material_id: str | None = Field(default=None, min_length=1)


class DeleteAudio(_Operation):
    op: Literal["delete_audio"]
    clip: str = _CLIP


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
    | RebindMaterial
    | AddAudio
    | UpdateAudio
    | DeleteAudio
    | SetSubtitle,
    Field(discriminator="op"),
]

TimelineOperationAdapter: TypeAdapter[TimelineOperation] = TypeAdapter(TimelineOperation)


@dataclass(frozen=True, slots=True)
class AppliedBatch:
    """记录直接目标与本批改动，包含相邻转场重置和旁白改挂。"""

    content: EditTimelineContent
    next_clip_number: int
    next_audio_number: int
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
        self, content: EditTimelineContent, next_clip_number: int, next_audio_number: int, sources: EpisodeSources
    ) -> None:
        self.clips: list[EditClip] = list(content.clips)
        self.audio_clips: list[AudioClip] = list(content.audio_clips)
        self.subtitles: dict[tuple[str, int], SubtitleOverride] = {
            (item.clip, item.index): item for item in content.subtitle_overrides
        }
        self.next_clip_number = next_clip_number
        self.next_audio_number = next_audio_number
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
                source = self.clips[position].source
                if isinstance(source, MaterialClipSource):
                    media = resolve(self.sources.materials, source)
                    if media is None:
                        raise _invalid(index, "素材缺失，请先重新绑定", clip_id=clip_id)
                    trim = self._visual_range(index, media, spec, None)
                else:
                    trim = self._trim(index, clip_id, source.unit_id, spec)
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
            case RebindMaterial():
                self._rebind(index, operation)
            case AddAudio() | UpdateAudio():
                self._audio(index, operation)
            case DeleteAudio(clip=clip_id):
                self._touch_audio(index, self.audio_clips.pop(self._audio_position(index, clip_id)))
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
        if trim is None or (clip.unit_id is not None and clip.unit_id not in self.sources.media):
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
            source=clip.source,
            trim=ClipTrim(in_us=0, out_us=trim.out_us - cut)
            if isinstance(clip.source, MaterialClipSource) and clip.source.media_type == "image"
            else trim.model_copy(update={"in_us": cut}),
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
        if (operation.unit_id is None) == (operation.material_id is None):
            raise _invalid(index, "指定 unit_id 或 material_id 其中之一", field="unit_id")
        unit = self.sources.unit(operation.unit_id)
        if operation.material_id is not None:
            media = self._material(index, operation.material_id)
            source = self._visual_source(index, media)
            trim = self._visual_range(index, media, operation.trim, operation.duration)
        elif unit is not None and operation.duration is None:
            source = ShotClipSource(unit_id=unit.unit_id)
            trim = self._trim(index, None, unit.unit_id, operation.trim)
        else:
            raise _invalid(
                index,
                f"视频单元 {operation.unit_id} 不存在或指定了静图时长",
                field="unit_id",
                allowed=f"集（id={self.sources.script.episode}）脚本中的视频单元 ID",
            )
        clip = EditClip(
            id=f"c{self.next_clip_number}",
            source=source,
            trim=trim,
            source_volume=self._volume(index, None, operation.source_volume)
            if operation.source_volume is not None
            else default_source_volume(unit.speech_mode if unit else None),
            hold_us=self._hold(index, None, operation.hold),
            carries_narration=unit is not None
            and not any(item.carries_narration for item in self.clips if item.unit_id == unit.unit_id),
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

    def _audio_position(self, index: int, clip_id: str) -> int:
        self.targets.add(clip_id)
        for position, clip in enumerate(self.audio_clips):
            if clip.id == clip_id:
                return position
        raise _invalid(
            index,
            "音频片段不存在（或已在本批前面的操作中删除）",
            clip_id=clip_id,
            field="clip",
            allowed="当前修订里的音频片段 ID",
        )

    def _touch_audio(self, index: int, clip: AudioClip) -> AudioClip:
        self.last_operation[clip.id] = index
        return clip

    def _material(self, index: int, key: str) -> MaterialRecord:
        item = self.sources.materials.get(key)
        if not item:
            raise _invalid(
                index, f"项目素材 {key} 不可用", field="material_id", allowed="get_timeline(view='materials')"
            )
        return item

    def _visual_source(self, index: int, item: MaterialRecord) -> MaterialClipSource:
        if item.media_type == "audio":
            raise _invalid(index, "主轨需要图片或视频", field="material_id")
        return MaterialClipSource(
            material_id=item.id, media_type=item.media_type, content_version_id=item.content_version_id
        )

    def _visual_range(
        self, index: int, item: MaterialRecord, spec: TrimSpec | None, duration: float | None
    ) -> ClipTrim:
        image = item.media_type == "image"
        if duration is not None and (not image or spec):
            raise _invalid(index, "duration 仅用于未指定 trim 的静图", field="duration")
        end = seconds_to_microseconds(3 if duration is None else duration) if image else duration_us(item)
        return self._range(index, item, spec, 0, end, MIN_TRIM_MICROSECONDS)

    def _range(
        self, index: int, item: MaterialRecord, spec: TrimSpec | None, start: int, end: int, minimum: int
    ) -> ClipTrim:
        if spec:
            start, end = seconds_to_microseconds(spec.source_in), seconds_to_microseconds(spec.source_out)
        image = item.media_type == "image"
        limit = 60_000_000 if image else duration_us(item)
        if spec and not image and limit < end <= limit + 500:
            end = limit
        if start < 0 or (image and start != 0) or end > limit or end - start < minimum:
            raise _invalid(
                index, "截取区间超出素材范围或过短", field="trim", allowed=f"0–{limit / 1e6}s, ≥{minimum / 1e6}s"
            )
        return ClipTrim(in_us=start, out_us=end)

    def _rebind(self, index: int, operation: RebindMaterial) -> None:
        if not operation.clip.startswith("c"):
            self._audio(index, UpdateAudio(op="update_audio", clip=operation.clip, material_id=operation.material_id))
            return
        pos = self._position(index, operation.clip)
        clip = self.clips[pos]
        if not isinstance(clip.source, MaterialClipSource) or not clip.trim:
            raise _invalid(index, "只能重新绑定素材片段", clip_id=clip.id)
        media = self._material(index, operation.material_id)
        source = self._visual_source(index, media)
        start = 0 if media.media_type == "image" else clip.trim.in_us
        trim = self._range(index, media, None, start, start + clip.trim.out_us - clip.trim.in_us, MIN_TRIM_MICROSECONDS)
        self._replace(index, pos, source=source, trim=trim)

    def _audio(self, index: int, operation: AddAudio | UpdateAudio) -> None:
        pos = self._audio_position(index, operation.clip) if isinstance(operation, UpdateAudio) else None
        old = self.audio_clips[pos] if pos is not None else None
        key = operation.material_id or (old.material_id if old else "")
        media = self._material(index, key)
        if media.media_type != "audio" or (
            old and not operation.material_id and not resolve(self.sources.materials, old)
        ):
            raise _invalid(index, "请选择可用的音频素材", field="material_id")
        role = operation.role or (old.role if old else "music")
        trim = self._range(
            index,
            media,
            operation.trim,
            old.in_us if old else 0,
            old.out_us if old else duration_us(media),
            MIN_TRIM_MICROSECONDS if role == "music" else MIN_AUDIO_MICROSECONDS,
        )
        changes: dict[str, Any] = old.model_dump() if old else {"id": f"a{self.next_audio_number}"}
        for field in ("start", "fade_in", "fade_out"):
            value = getattr(operation, field)
            if value is not None:
                if value < 0:
                    raise _invalid(index, "时间不能为负", field=field)
                changes[field + "_us"] = seconds_to_microseconds(value)
        if operation.volume is not None:
            if not 0 <= operation.volume <= 1:
                raise _invalid(index, "音量超出范围", field="volume", allowed="0–1")
            changes["volume"] = operation.volume
        changes.update(
            role=role,
            material_id=key,
            legacy_bgm_id=None,
            content_version_id=media.content_version_id,
            in_us=trim.in_us,
            out_us=trim.out_us,
        )
        clip = AudioClip.model_validate(changes)
        if pos is None:
            self.audio_clips.append(self._touch_audio(index, clip))
            self.next_audio_number += 1
        elif old != clip:
            self.audio_clips[pos] = self._touch_audio(index, clip)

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

    def check_audio(self) -> None:
        """被本批改动过的音频片段：起点在时间线内。"""
        touched = [clip for clip in self.audio_clips if clip.id in self.last_operation]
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


def _audio_order(clip: AudioClip) -> tuple[int, int]:
    return clip.start_us, clip_number(clip.id)


def apply_operations(
    content: EditTimelineContent,
    next_clip_number: int,
    operations: Sequence[TimelineOperation],
    sources: EpisodeSources,
    *,
    next_audio_number: int,
    recommendation: Callable[[str, int], float | None] | None = None,
) -> AppliedBatch:
    """依次应用并校验整批操作。"""
    batch = _Batch(content, next_clip_number, next_audio_number, sources)
    deleted = set()
    for index, operation in enumerate(operations):
        if isinstance(operation, (SetTrim, SplitClip)) and operation.expected_video_version is not None:
            clip = batch.clips[batch._position(index, operation.clip)]
            version = operation.expected_video_version
            media = sources.media.get(clip.unit_id or "")
            if not clip.unit_id or not media or media.video_version != version:
                raise EditTimelineError("video_version_conflict", "视频版本已变更", action="reread_timeline")
            if isinstance(operation, SetTrim) and operation.use_recommended_out:
                out = recommendation(clip.unit_id, version) if recommendation else None
                trim = operation.trim
                if (
                    out is None
                    or trim is None
                    or not clip.trim
                    or trim.source_out != out
                    or trim.source_in != microseconds_to_seconds(clip.trim.in_us)
                    or not trim.source_in < out < microseconds_to_seconds(clip.trim.out_us)
                ):
                    raise EditTimelineError("recommendation_conflict", "裁尾建议已变更", action="reread_timeline")
        batch.apply(index, operation)
        # 同一批内刚插入又删除的片段从未发布，不列在客户端要移除的 ID 中。
        if isinstance(operation, DeleteClip) and clip_number(operation.clip) < next_clip_number:
            deleted.add(operation.clip)
        if isinstance(operation, DeleteAudio) and clip_number(operation.clip) < next_audio_number:
            deleted.add(operation.clip)
    batch.check_transition_windows()
    batch.check_audio()
    # 片段删除后它的改字不再有显示的地方，一并移除
    remaining = {clip.id for clip in batch.clips}
    return AppliedBatch(
        content=EditTimelineContent(
            clips=tuple(batch.clips),
            overlays=content.overlays,
            audio_clips=tuple(sorted(batch.audio_clips, key=_audio_order)),
            subtitle_overrides=tuple(batch.subtitles[key] for key in sorted(batch.subtitles) if key[0] in remaining),
        ),
        next_clip_number=batch.next_clip_number,
        next_audio_number=batch.next_audio_number,
        targets=frozenset(batch.targets),
        changed=frozenset(batch.last_operation) | batch.changed_subtitle_clips,
        deleted=frozenset(deleted),
    )


def restore_changes(before: EditTimelineContent, after: EditTimelineContent) -> tuple[frozenset[str], frozenset[str]]:
    """恢复整版时比较字段和共有片段的相对位置，返回受影响与删除的 ID。"""
    old = {clip.id: clip for clip in (*before.clips, *before.audio_clips)}
    new = {clip.id: clip for clip in (*after.clips, *after.audio_clips)}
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
    """剪辑片段在前、音频片段在后，各按编号排列。"""
    return tuple(sorted(clip_ids, key=lambda clip_id: (not clip_id.startswith("c"), clip_number(clip_id))))


__all__ = [
    "MAX_HOLD_MICROSECONDS",
    "MAX_TRANSITION_MICROSECONDS",
    "MIN_AUDIO_MICROSECONDS",
    "MIN_TRANSITION_MICROSECONDS",
    "MIN_TRIM_MICROSECONDS",
    "AddAudio",
    "AppliedBatch",
    "DeleteAudio",
    "DeleteClip",
    "InsertClip",
    "MoveClip",
    "PlaceNarration",
    "RebindMaterial",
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
    "UpdateAudio",
    "apply_operations",
    "default_source_volume",
    "restore_changes",
    "sorted_clip_ids",
]
