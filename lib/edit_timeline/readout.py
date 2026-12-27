"""剪辑时间线的读取投影：服务端算好的时长、绝对起点、旁白起止与结构类 issues。

投影是纯函数：输入一个修订与一集的素材事实，输出以秒为单位（最多三位小数）的读取结果。
字幕缺字按随包字幕字体的字符覆盖表判断，覆盖表只读一次。
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from lib.edit_timeline.audio import place_audio
from lib.edit_timeline.materials import duration_us, resolve
from lib.edit_timeline.model import (
    VOICEOVER_SOURCE_VOLUME,
    AudioRole,
    ClipSlot,
    EditClip,
    EditTimelineDocument,
    MaterialClipSource,
    TimelineRevision,
    microseconds_to_seconds,
)
from lib.edit_timeline.sources import EpisodeSources
from lib.edit_timeline.subtitles import clip_subtitles, subtitle_bounds, timed_subtitles
from lib.jianying_draft.placement import stack_tracks
from lib.speech.speech_composition import SpeechMode
from lib.subtitle_style.font import missing_glyphs


class IssueSeverity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    BLOCKING = "blocking"


class IssueScope(StrEnum):
    """issue 影响的渲染版本：全部版本，或只影响带旁白版本。"""

    ALL = "all"
    WITH_NARRATION = "with_narration"


class IssueCode(StrEnum):
    VIDEO_SHORT = "video_short"
    RANGE_UNKNOWN = "range_unknown"
    VIDEO_UNREADABLE = "video_unreadable"
    UNIT_DELETED = "unit_deleted"
    UNIT_UNUSED = "unit_unused"
    VIDEO_MISSING = "video_missing"
    HOLD_TOO_LONG = "hold_too_long"
    NARRATION_MISSING = "narration_missing"
    NARRATION_OVERRUN = "narration_overrun"
    NARRATION_SOURCE_COLLISION = "narration_source_collision"
    SUBTITLE_MISSING_GLYPHS = "subtitle_missing_glyphs"
    MATERIAL_MISSING = "material_missing"


ISSUE_LEVELS: dict[IssueCode, tuple[IssueSeverity, IssueScope]] = {
    IssueCode.VIDEO_SHORT: (IssueSeverity.BLOCKING, IssueScope.ALL),
    IssueCode.RANGE_UNKNOWN: (IssueSeverity.BLOCKING, IssueScope.ALL),
    IssueCode.VIDEO_UNREADABLE: (IssueSeverity.BLOCKING, IssueScope.ALL),
    IssueCode.UNIT_DELETED: (IssueSeverity.BLOCKING, IssueScope.ALL),
    IssueCode.UNIT_UNUSED: (IssueSeverity.INFO, IssueScope.ALL),
    IssueCode.VIDEO_MISSING: (IssueSeverity.BLOCKING, IssueScope.ALL),
    IssueCode.HOLD_TOO_LONG: (IssueSeverity.WARNING, IssueScope.ALL),
    IssueCode.NARRATION_MISSING: (IssueSeverity.BLOCKING, IssueScope.WITH_NARRATION),
    IssueCode.NARRATION_OVERRUN: (IssueSeverity.WARNING, IssueScope.WITH_NARRATION),
    IssueCode.NARRATION_SOURCE_COLLISION: (IssueSeverity.WARNING, IssueScope.WITH_NARRATION),
    IssueCode.SUBTITLE_MISSING_GLYPHS: (IssueSeverity.WARNING, IssueScope.ALL),
    IssueCode.MATERIAL_MISSING: (IssueSeverity.BLOCKING, IssueScope.ALL),
}
"""每种 issue 的固定级别与影响范围；读取结果与出片前的阻断检查共用这张表。"""

HOLD_WARNING_MICROSECONDS = 2_000_000
"""单个剪辑片段的定格延长超过这个时长即报定格过长。"""


class _View(BaseModel):
    model_config = ConfigDict(frozen=True)


class TimelineIssue(_View):
    code: IssueCode
    severity: IssueSeverity
    applies_to: IssueScope
    clip_ids: tuple[str, ...] = ()
    unit_id: str | None = None
    params: dict[str, Any] = {}


def timeline_issue(
    code: IssueCode, *, clip_ids: tuple[str, ...] = (), unit_id: str | None = None, **params: Any
) -> TimelineIssue:
    severity, scope = ISSUE_LEVELS[code]
    return TimelineIssue(
        code=code, severity=severity, applies_to=scope, clip_ids=clip_ids, unit_id=unit_id, params=params
    )


type ClipStatus = Literal[
    "ready", "missing", "video_missing", "unit_deleted", "video_short", "range_unknown", "video_unreadable"
]


class TrimView(_View):
    source_in: float
    source_out: float
    basis_version: int | None


class TransitionView(_View):
    type: str
    duration: float


class NarrationView(_View):
    """旁白从承载片段的起点开始；配音时长未知（没有旁白配音）时 ``end`` 为 None。"""

    start: float
    end: float | None


class SubtitleLineView(_View):
    """片段镜头的一句字幕：``index`` 是镜头内第几句（从 0 起），``text`` 是这条剪法实际显示的文字。

    逐条改字用片段 ID 加 ``index`` 定位，``source`` 作为原句核对；不需要按时间或切点推算。
    """

    index: int
    source: str
    text: str


class ClipView(_View):
    """剪辑片段的读取形态。

    缺片、换短或已删镜头仍保留原区间，旧稿无法还原的区间标为 range_unknown。
    ``source_duration`` 是 current 视频的全长，没有可用视频或时长探测不出时为 None。
    ``subtitles`` 仅列出实际出现的字幕，保留镜头内的原句序号。
    """

    id: str
    unit_id: str | None
    source_kind: Literal["shot", "material"]
    material_id: str | None = None
    content_version_id: str | None = None
    media_type: Literal["video", "image"] = "video"
    name: str | None = None
    status: ClipStatus
    start: float
    duration: float
    video_version: int | None
    video_resource_type: str | None = None
    source_duration: float | None
    missing: float | None
    trim: TrimView | None
    source_volume: float
    hold: float
    carries_narration: bool
    narration: NarrationView | None
    reason: str | None
    transition_to_next: TransitionView | None
    subtitles: tuple[SubtitleLineView, ...] = ()


class AudioView(_View):
    """音频片段的读取形态。``end`` 是截到时间线末尾后的实际结束时间，片段完全落在末尾之后时等于 ``start``；
    ``fade_in`` / ``fade_out`` 是摆放后实际生效的淡入淡出（配乐截断处固定淡出、超出片段时长时缩短），片段完全落在
    末尾之后时是所设的值；``name`` 是所引用音频的名称，音频不在项目里时为 None。"""

    id: str
    material_id: str
    content_version_id: str | None
    role: AudioRole
    lane: int
    status: Literal["ready", "missing"]
    name: str | None
    source_duration: float | None
    start: float
    end: float
    source_in: float
    source_out: float
    volume: float
    fade_in: float
    fade_out: float


class TimelineIdentity(_View):
    id: str
    name: str
    episode: int


class SubtitleOverrideView(_View):
    """字幕逐条改字；``active`` 为 False 表示原句已改或不在当前显示区间内，改字仍保留。"""

    clip: str
    index: int
    unit_id: str
    source: str
    text: str
    active: bool


class EditTimelineReadout(_View):
    timeline: TimelineIdentity
    revision: int
    latest_revision: int
    duration: float
    clips: tuple[ClipView, ...]
    schema_version: Literal[3] = 3
    audio_clips: tuple[AudioView, ...]
    subtitle_overrides: tuple[SubtitleOverrideView, ...]
    issues: tuple[TimelineIssue, ...]


def _clip_view(
    clip: EditClip, sources: EpisodeSources, start_us: int, subtitles: tuple[SubtitleLineView, ...]
) -> ClipView:
    unit = sources.unit(clip.unit_id)
    media = sources.media.get(clip.unit_id or "")
    status: ClipStatus = "ready"
    narration = None
    missing = None
    ref = clip.source if isinstance(clip.source, MaterialClipSource) else None
    material = resolve(sources.materials, ref) if ref else None
    if ref:
        if not material or (ref.media_type == "video" and clip.trim and clip.trim.out_us > duration_us(material)):
            status = "missing"
            missing = microseconds_to_seconds(clip.duration_us)
    elif unit is None or media is None:
        status = "unit_deleted"
    else:
        if clip.trim is None:
            status = "range_unknown"
        elif media.video_version is None:
            status = "video_missing"
        elif media.video_duration_us is None:
            status = "video_unreadable"
        elif media.video_duration_us < clip.trim.out_us:
            status = "video_short"
            missing = microseconds_to_seconds(clip.trim.missing_us(media.video_duration_us))
        if clip.carries_narration and unit.speech_mode is SpeechMode.NARRATOR_VOICEOVER:
            end_us = start_us + media.narration_duration_us if media.narration_duration_us is not None else None
            narration = NarrationView(
                start=microseconds_to_seconds(start_us),
                end=microseconds_to_seconds(end_us) if end_us is not None else None,
            )
    trim = clip.trim
    return ClipView(
        id=clip.id,
        unit_id=clip.unit_id,
        source_kind=clip.source.kind,
        material_id=ref.material_id if ref else None,
        content_version_id=ref.content_version_id if ref else None,
        media_type=ref.media_type if ref else "video",
        name=material.name if material else None,
        status=status,
        start=microseconds_to_seconds(start_us),
        duration=microseconds_to_seconds(clip.duration_us),
        video_resource_type=sources.script.video_resource_type if clip.unit_id else None,
        video_version=media.video_version if media is not None else None,
        missing=missing,
        source_duration=material.duration_seconds
        if material
        else (
            microseconds_to_seconds(media.video_duration_us)
            if media is not None and media.video_version is not None and media.video_duration_us is not None
            else None
        ),
        trim=(
            TrimView(
                source_in=microseconds_to_seconds(trim.in_us),
                source_out=microseconds_to_seconds(trim.out_us),
                basis_version=trim.basis_version,
            )
            if trim is not None
            else None
        ),
        source_volume=clip.source_volume,
        hold=microseconds_to_seconds(clip.hold_us),
        carries_narration=clip.carries_narration,
        narration=narration,
        reason=clip.reason,
        transition_to_next=(
            TransitionView(
                type=clip.transition_to_next.type.value,
                duration=microseconds_to_seconds(clip.transition_to_next.duration_us),
            )
            if clip.transition_to_next is not None
            else None
        ),
        subtitles=subtitles,
    )


def _structural_issues(clips: list[ClipView], sources: EpisodeSources) -> list[TimelineIssue]:
    issues: list[TimelineIssue] = []
    used: set[str] = set()
    for clip in clips:
        if clip.status == "missing":
            issues.append(timeline_issue(IssueCode.MATERIAL_MISSING, clip_ids=(clip.id,), material_id=clip.material_id))
            continue
        if clip.status != "ready":
            params = {}
            if clip.missing is not None:
                params = {
                    "missing": clip.missing,
                    "start": round(clip.start + clip.duration - clip.hold - clip.missing, 3),
                }
            issues.append(timeline_issue(IssueCode(clip.status), clip_ids=(clip.id,), unit_id=clip.unit_id, **params))
        if clip.status == "unit_deleted":
            continue
        if clip.unit_id:
            used.add(clip.unit_id)
        if clip.hold > microseconds_to_seconds(HOLD_WARNING_MICROSECONDS):
            issues.append(
                timeline_issue(
                    IssueCode.HOLD_TOO_LONG,
                    clip_ids=(clip.id,),
                    unit_id=clip.unit_id,
                    hold=clip.hold,
                    limit=microseconds_to_seconds(HOLD_WARNING_MICROSECONDS),
                )
            )
        missing = missing_glyphs("\n".join(line.text for line in clip.subtitles))
        if missing:
            issues.append(
                timeline_issue(
                    IssueCode.SUBTITLE_MISSING_GLYPHS, clip_ids=(clip.id,), unit_id=clip.unit_id, characters=missing
                )
            )
    issues.extend(
        timeline_issue(IssueCode.UNIT_UNUSED, unit_id=unit.unit_id)
        for unit in sources.script.units
        if unit.unit_id not in used
    )
    return issues


@dataclass(frozen=True, slots=True)
class _Narration:
    carrier: ClipSlot
    position: int
    end_us: int


def _narration_issues(placed: list[ClipSlot], sources: EpisodeSources, total_us: int) -> list[TimelineIssue]:
    """旁白配音缺失、越界与可能与原声相撞；只在 TTS 配音项目里检查。

    旁白从承载片段的起点开始，按配音实测时长延伸，可以覆盖后续片段。越界指与下一段旁白重叠或超出时间线末尾；
    相撞指旁白延伸到台词单位的片段，或原声音量高于画外音默认值的片段上。
    """
    if not sources.tts_narration:
        return []
    issues: list[TimelineIssue] = []
    narrations: list[_Narration] = []
    for position, item in enumerate(placed):
        clip = item.clip
        unit = sources.unit(clip.unit_id)
        media = sources.media.get(clip.unit_id or "")
        if not clip.carries_narration or unit is None or media is None:
            continue
        if unit.speech_mode is not SpeechMode.NARRATOR_VOICEOVER:
            continue
        if media.narration_duration_us is None:
            issues.append(timeline_issue(IssueCode.NARRATION_MISSING, clip_ids=(clip.id,), unit_id=clip.unit_id))
            continue
        narrations.append(_Narration(item, position, item.start_us + media.narration_duration_us))
    for index, narration in enumerate(narrations):
        carrier = narration.carrier.clip
        following = narrations[index + 1] if index + 1 < len(narrations) else None
        if following is not None and narration.end_us > following.carrier.start_us:
            overlap_us = min(narration.end_us, following.end_us) - following.carrier.start_us
            issues.append(
                timeline_issue(
                    IssueCode.NARRATION_OVERRUN,
                    clip_ids=(carrier.id, following.carrier.clip.id),
                    unit_id=carrier.unit_id,
                    cause="next_narration",
                    next_unit_id=following.carrier.clip.unit_id,
                    overlap=microseconds_to_seconds(overlap_us),
                )
            )
        if narration.end_us > total_us:
            issues.append(
                timeline_issue(
                    IssueCode.NARRATION_OVERRUN,
                    clip_ids=(carrier.id,),
                    unit_id=carrier.unit_id,
                    cause="timeline_end",
                    overflow=microseconds_to_seconds(narration.end_us - total_us),
                )
            )
        for item in placed[narration.position + 1 :]:
            if item.start_us >= narration.end_us:
                break
            unit = sources.unit(item.clip.unit_id)
            if item.duration_us == 0 or unit is None:
                continue
            if unit.speech_mode is SpeechMode.CHARACTER_SPEECH:
                cause = "dialogue"
            elif item.clip.source_volume > VOICEOVER_SOURCE_VOLUME:
                cause = "source_volume"
            else:
                continue
            issues.append(
                timeline_issue(
                    IssueCode.NARRATION_SOURCE_COLLISION,
                    clip_ids=(carrier.id, item.clip.id),
                    unit_id=carrier.unit_id,
                    cause=cause,
                    other_unit_id=item.clip.unit_id,
                    source_volume=item.clip.source_volume,
                    overlap=microseconds_to_seconds(
                        min(narration.end_us, item.start_us + item.duration_us) - item.start_us
                    ),
                )
            )
    return issues


def project_readout(
    document: EditTimelineDocument, revision: TimelineRevision, sources: EpisodeSources
) -> EditTimelineReadout:
    placed = list(revision.content.slots())
    cursor_us = placed[-1].start_us + placed[-1].duration_us if placed else 0
    bounds = subtitle_bounds(revision.content)
    overrides = revision.content.subtitle_index()
    tracks = {}
    for key, media in sources.media.items():
        unit = sources.unit(key)
        if not unit or not unit.subtitle_sentences:
            continue
        voice = (
            media.narration_duration_us
            if sources.tts_narration and unit.speech_mode is SpeechMode.NARRATOR_VOICEOVER
            else None
        )
        tracks[key] = (
            timed_subtitles(unit.subtitle_sentences, voice or media.video_duration_us or bounds.get(key)),
            bool(voice),
        )
    clips = []
    active = set()
    units = {}
    for slot in placed:
        clip = slot.clip
        units[clip.id] = clip.unit_id or ""
        cues, follows = tracks.get(clip.unit_id or "", ((), False))
        lines = []
        for cue in clip_subtitles(slot, cues, overrides, follows_narration=follows):
            if cue.start_us >= cursor_us:
                continue
            lines.append(SubtitleLineView(index=cue.sentence, source=cue.source_text or cue.text, text=cue.text))
            if cue.source_text is not None:
                active.add((clip.id, cue.sentence))
        clips.append(_clip_view(clip, sources, slot.start_us, tuple(lines)))
    placements = {placed.clip_id: placed for placed in place_audio(revision.content.audio_clips, cursor_us)}
    lanes = {sound.clip_id: i for i, track in enumerate(stack_tracks(tuple(placements.values()))) for sound in track}
    audio = tuple(
        AudioView(
            id=item.id,
            material_id=item.material_id,
            content_version_id=item.content_version_id,
            role=item.role,
            lane=lanes.get(item.id, 0),
            status="ready" if media and item.out_us <= duration_us(media) else "missing",
            name=media.name if media else None,
            source_duration=media.duration_seconds if media else None,
            start=microseconds_to_seconds(item.start_us),
            end=microseconds_to_seconds(placed.end_us if placed is not None else item.start_us),
            source_in=microseconds_to_seconds(item.in_us),
            source_out=microseconds_to_seconds(item.out_us),
            volume=item.volume,
            fade_in=microseconds_to_seconds(placed.fade_in_us if placed is not None else item.fade_in_us),
            fade_out=microseconds_to_seconds(placed.fade_out_us if placed is not None else item.fade_out_us),
        )
        for item in sorted(revision.content.audio_clips, key=lambda item: item.start_us)
        for media in (resolve(sources.materials, item),)
        for placed in (placements.get(item.id),)
    )
    return EditTimelineReadout(
        timeline=TimelineIdentity(id=document.id, name=document.name, episode=document.episode),
        revision=revision.number,
        latest_revision=document.latest.number,
        duration=microseconds_to_seconds(cursor_us),
        clips=tuple(clips),
        audio_clips=audio,
        subtitle_overrides=tuple(
            SubtitleOverrideView(
                clip=item.clip,
                index=item.index,
                unit_id=units.get(item.clip, ""),
                source=item.source,
                text=item.text,
                active=(item.clip, item.index) in active,
            )
            for item in revision.content.subtitle_overrides
        ),
        issues=(
            *_structural_issues(clips, sources),
            *_narration_issues(placed, sources, cursor_us),
            *(
                timeline_issue(IssueCode.MATERIAL_MISSING, clip_ids=(sound.id,), material_id=sound.material_id)
                for sound in audio
                if sound.status == "missing"
            ),
        ),
    )


__all__ = [
    "HOLD_WARNING_MICROSECONDS",
    "ISSUE_LEVELS",
    "AudioView",
    "ClipStatus",
    "ClipView",
    "EditTimelineReadout",
    "IssueCode",
    "IssueScope",
    "IssueSeverity",
    "NarrationView",
    "TimelineIdentity",
    "TimelineIssue",
    "TransitionView",
    "TrimView",
    "project_readout",
    "timeline_issue",
]
