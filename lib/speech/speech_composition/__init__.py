"""Unified speech ownership for video generation units."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from lib.script.reference_video.text_parser import (
    SpeechMark,
    find_malformed_mention,
    inspect_say_residue,
    normalize_prompt_source,
    split_prompt_lines,
    split_speech_line,
    strip_non_empty_mentions,
)


class SpeechOwner(StrEnum):
    """The entity responsible for delivering one utterance."""

    CHARACTER = "character"
    NARRATOR = "narrator"


class SpeechMode(StrEnum):
    """The exclusive speech ownership mechanically derived for one video unit."""

    CHARACTER_SPEECH = "character_speech"
    NARRATOR_VOICEOVER = "narrator_voiceover"
    SILENT = "silent"


class SpeechProblemCode(StrEnum):
    """Stable problem codes shared by Web and Agent adapters."""

    MIXED_SPEECH = "mixed_speech"
    NEEDS_REPLAN = "needs_replan"
    PARSE_FAILED = "parse_failed"
    EMPTY_SPEAKER = "empty_speaker"


class SpeechProblemReason(StrEnum):
    """Closed reasons that explain why preparation is unsafe."""

    CHARACTER_AND_NARRATOR_MIXED = "character_and_narrator_mixed"
    UNIT_MARKED_NEEDS_REPLAN = "unit_marked_needs_replan"
    SPEECH_INPUT_UNPARSEABLE = "speech_input_unparseable"
    CHARACTER_SPEAKER_EMPTY = "character_speaker_empty"


class SpeechProblemAction(StrEnum):
    """Closed next actions for repairing a speech problem."""

    REPLAN_UNIT = "replan_unit"
    FIX_INPUT = "fix_input"
    ASSIGN_SPEAKER = "assign_speaker"


@dataclass(frozen=True, slots=True)
class SpeechFieldLocation:
    """A source field position; ``line`` is zero-based when present."""

    path: tuple[str | int, ...]
    line: int | None = None


@dataclass(frozen=True, slots=True)
class SpeechProblem:
    """A machine-readable blocker with unit and source-field locations."""

    code: SpeechProblemCode
    unit_id: str
    locations: tuple[SpeechFieldLocation, ...]
    reason: SpeechProblemReason
    action: SpeechProblemAction


@dataclass(frozen=True, slots=True)
class SpeechInputUtterance:
    """Structure-only utterance translated by an input adapter."""

    text: str
    speaker: str | None
    speaker_required: bool
    location: SpeechFieldLocation


@dataclass(frozen=True, slots=True)
class SpeechUtterance:
    """One ordered piece of spoken content with mechanically derived ownership."""

    owner: SpeechOwner
    text: str
    speaker: str | None
    location: SpeechFieldLocation


@dataclass(frozen=True, slots=True)
class SpeechUnitSnapshot:
    """Content-skeleton-neutral input consumed by :class:`SpeechComposition`."""

    unit_id: str
    entries: tuple[SpeechInputUtterance, ...]
    problems: tuple[SpeechProblem, ...] = ()


@dataclass(frozen=True, slots=True)
class SpeechPreparation:
    """Speech ownership result for one video generation unit."""

    unit_id: str
    mode: SpeechMode | None
    utterances: tuple[SpeechUtterance, ...]
    problems: tuple[SpeechProblem, ...] = ()


@dataclass(frozen=True, slots=True)
class SpeechAdmission:
    """Structured generation admission derived from one script unit."""

    preparation: SpeechPreparation

    @property
    def allowed(self) -> bool:
        return not self.preparation.problems

    @property
    def unit_id(self) -> str:
        return self.preparation.unit_id

    @property
    def mode(self) -> SpeechMode | None:
        return self.preparation.mode

    @property
    def problems(self) -> tuple[SpeechProblem, ...]:
        return self.preparation.problems

    def to_dict(self) -> dict[str, object]:
        """Return the transport-neutral payload shared by Web and Agent adapters."""

        return {
            "allowed": self.allowed,
            "unit_id": self.unit_id,
            "mode": self.mode.value if self.mode is not None else None,
            "problems": [
                {
                    "code": problem.code.value,
                    "unit_id": problem.unit_id,
                    "locations": [
                        {"path": list(location.path), "line": location.line} for location in problem.locations
                    ],
                    "reason": problem.reason.value,
                    "action": problem.action.value,
                }
                for problem in self.problems
            ],
        }


class SpeechAdmissionError(ValueError):
    """A structured speech blocker that transport adapters can serialize."""

    def __init__(self, admission: SpeechAdmission) -> None:
        self.admission = admission
        codes = ", ".join(problem.code.value for problem in admission.problems)
        super().__init__(f"unit {admission.unit_id} speech admission blocked: {codes}")


class SpeechComposition:
    """Derive unit-wide speech facts from a content-neutral snapshot."""

    @staticmethod
    def prepare(snapshot: SpeechUnitSnapshot) -> SpeechPreparation:
        problems = list(snapshot.problems)
        utterances: list[SpeechUtterance] = []
        for entry in snapshot.entries:
            speaker = entry.speaker.strip() if isinstance(entry.speaker, str) else ""
            if entry.speaker_required and not speaker:
                problems.append(_empty_speaker_problem(snapshot.unit_id, entry.location))
            owner = SpeechOwner.CHARACTER if speaker or entry.speaker_required else SpeechOwner.NARRATOR
            utterances.append(
                SpeechUtterance(
                    owner=owner,
                    text=entry.text,
                    speaker=speaker or None,
                    location=entry.location,
                )
            )

        owners = {entry.owner for entry in utterances}
        if owners == {SpeechOwner.CHARACTER, SpeechOwner.NARRATOR}:
            problems.append(
                SpeechProblem(
                    code=SpeechProblemCode.MIXED_SPEECH,
                    unit_id=snapshot.unit_id,
                    locations=tuple(entry.location for entry in utterances),
                    reason=SpeechProblemReason.CHARACTER_AND_NARRATOR_MIXED,
                    action=SpeechProblemAction.REPLAN_UNIT,
                )
            )

        if problems:
            mode = None
        elif owners == {SpeechOwner.CHARACTER}:
            mode = SpeechMode.CHARACTER_SPEECH
        elif owners == {SpeechOwner.NARRATOR}:
            mode = SpeechMode.NARRATOR_VOICEOVER
        else:
            mode = SpeechMode.SILENT
        return SpeechPreparation(snapshot.unit_id, mode, tuple(utterances), tuple(problems))


_MISSING = object()


def _empty_speaker_problem(unit_id: str, location: SpeechFieldLocation) -> SpeechProblem:
    return SpeechProblem(
        code=SpeechProblemCode.EMPTY_SPEAKER,
        unit_id=unit_id,
        locations=(location,),
        reason=SpeechProblemReason.CHARACTER_SPEAKER_EMPTY,
        action=SpeechProblemAction.ASSIGN_SPEAKER,
    )


def _parse_problem(unit_id: str, location: SpeechFieldLocation) -> SpeechProblem:
    return SpeechProblem(
        code=SpeechProblemCode.PARSE_FAILED,
        unit_id=unit_id,
        locations=(location,),
        reason=SpeechProblemReason.SPEECH_INPUT_UNPARSEABLE,
        action=SpeechProblemAction.FIX_INPUT,
    )


def _initial_problems(source: Mapping[str, object], unit_id: str, id_field: str) -> list[SpeechProblem]:
    problems: list[SpeechProblem] = []
    if not unit_id.strip():
        problems.append(_parse_problem(unit_id, SpeechFieldLocation((id_field,))))
    needs_replan = source.get("needs_replan")
    if needs_replan is True:
        problems.append(
            SpeechProblem(
                code=SpeechProblemCode.NEEDS_REPLAN,
                unit_id=unit_id,
                locations=(SpeechFieldLocation(("needs_replan",)),),
                reason=SpeechProblemReason.UNIT_MARKED_NEEDS_REPLAN,
                action=SpeechProblemAction.REPLAN_UNIT,
            )
        )
    elif needs_replan is not None and not isinstance(needs_replan, bool):
        problems.append(_parse_problem(unit_id, SpeechFieldLocation(("needs_replan",))))
    if "utterances" in source:
        problems.append(_parse_problem(unit_id, SpeechFieldLocation(("utterances",))))
    return problems


def _append_inline_say_speech(
    entries: list[SpeechInputUtterance],
    problems: list[SpeechProblem],
    unit_id: str,
    prompt_text: object,
    field_name: str,
    *,
    check_mentions: bool = False,
) -> None:
    if not isinstance(prompt_text, str):
        return
    for line_index, line in enumerate(split_prompt_lines(prompt_text)):
        location = SpeechFieldLocation((field_name,), line_index)
        parts = split_speech_line(line)
        entries.extend(
            SpeechInputUtterance(
                speaker=part.speaker or None,
                speaker_required=True,
                text=part.text,
                location=location,
            )
            for part in parts
            if isinstance(part, SpeechMark)
        )
        prose = "".join(strip_non_empty_mentions(part) for part in parts if isinstance(part, str))
        has_malformed_mention = check_mentions and any(
            find_malformed_mention(part) is not None for part in parts if isinstance(part, str)
        )
        say_issue = inspect_say_residue(prose)
        if say_issue is not None:
            if say_issue[0] == "empty_speaker":
                entries.append(
                    SpeechInputUtterance(
                        speaker=None,
                        speaker_required=True,
                        text=say_issue[1],
                        location=location,
                    )
                )
            else:
                problems.append(_parse_problem(unit_id, location))
        elif has_malformed_mention:
            problems.append(_parse_problem(unit_id, location))


def _append_optional_voiceover(
    entries: list[SpeechInputUtterance],
    problems: list[SpeechProblem],
    unit_id: str,
    source: Mapping[str, object],
    field_name: str = "voiceover",
) -> None:
    voiceover = source.get(field_name)
    if voiceover is None:
        return
    if not isinstance(voiceover, str):
        problems.append(_parse_problem(unit_id, SpeechFieldLocation((field_name,))))
        return
    cleaned = normalize_prompt_source(voiceover)
    if cleaned.strip():
        entries.append(
            SpeechInputUtterance(
                speaker=None,
                speaker_required=False,
                text=cleaned,
                location=SpeechFieldLocation((field_name,)),
            )
        )


def adapt_narration_segment(segment: Mapping[str, object]) -> SpeechUnitSnapshot:
    unit_id = segment.get("segment_id")
    normalized_unit_id = unit_id if isinstance(unit_id, str) else ""
    text = segment.get("novel_text")
    problems = _initial_problems(segment, normalized_unit_id, "segment_id")
    entries: list[SpeechInputUtterance] = []
    _append_inline_say_speech(entries, problems, normalized_unit_id, segment.get("video_prompt"), "video_prompt")
    cleaned_novel = normalize_prompt_source(text) if isinstance(text, str) else ""
    if cleaned_novel.strip():
        entries.append(
            SpeechInputUtterance(
                speaker=None,
                speaker_required=False,
                text=cleaned_novel,
                location=SpeechFieldLocation(("novel_text",)),
            )
        )
    else:
        problems.append(_parse_problem(normalized_unit_id, SpeechFieldLocation(("novel_text",))))
    return SpeechUnitSnapshot(normalized_unit_id, tuple(entries), tuple(problems))


def adapt_drama_scene(scene: Mapping[str, object]) -> SpeechUnitSnapshot:
    unit_id = scene.get("scene_id")
    normalized_unit_id = unit_id if isinstance(unit_id, str) else ""
    entries: list[SpeechInputUtterance] = []
    problems = _initial_problems(scene, normalized_unit_id, "scene_id")
    _append_inline_say_speech(entries, problems, normalized_unit_id, scene.get("video_prompt"), "video_prompt")
    _append_optional_voiceover(entries, problems, normalized_unit_id, scene)
    return SpeechUnitSnapshot(normalized_unit_id, tuple(entries), tuple(problems))


def adapt_ad_shot(shot: Mapping[str, object]) -> SpeechUnitSnapshot:
    """Translate an ad storyboard shot's dialogue and voiceover fields."""

    unit_id = shot.get("shot_id")
    normalized_unit_id = unit_id if isinstance(unit_id, str) else ""
    entries: list[SpeechInputUtterance] = []
    problems = _initial_problems(shot, normalized_unit_id, "shot_id")
    _append_inline_say_speech(entries, problems, normalized_unit_id, shot.get("video_prompt"), "video_prompt")
    voiceover = shot.get("voiceover_text", _MISSING)
    if isinstance(voiceover, str):
        cleaned_vo = normalize_prompt_source(voiceover)
        if cleaned_vo.strip():
            entries.append(
                SpeechInputUtterance(
                    speaker=None,
                    speaker_required=False,
                    text=cleaned_vo,
                    location=SpeechFieldLocation(("voiceover_text",)),
                )
            )
    else:
        problems.append(_parse_problem(normalized_unit_id, SpeechFieldLocation(("voiceover_text",))))
    return SpeechUnitSnapshot(normalized_unit_id, tuple(entries), tuple(problems))


def adapt_video_unit(unit: Mapping[str, object]) -> SpeechUnitSnapshot:
    unit_id = unit.get("unit_id")
    normalized_unit_id = unit_id if isinstance(unit_id, str) else ""
    entries: list[SpeechInputUtterance] = []
    problems = _initial_problems(unit, normalized_unit_id, "unit_id")
    text = unit.get("text")
    if not isinstance(text, str):
        problems.append(_parse_problem(normalized_unit_id, SpeechFieldLocation(("text",))))
        return SpeechUnitSnapshot(normalized_unit_id, tuple(entries), tuple(problems))
    _append_inline_say_speech(entries, problems, normalized_unit_id, text, "text", check_mentions=True)
    _append_optional_voiceover(entries, problems, normalized_unit_id, unit)
    return SpeechUnitSnapshot(normalized_unit_id, tuple(entries), tuple(problems))


_SKELETON_ADAPTERS: dict[str, Callable[[Mapping[str, object]], SpeechUnitSnapshot]] = {
    "segments": adapt_narration_segment,
    "scenes": adapt_drama_scene,
    "shots": adapt_ad_shot,
    "video_units": adapt_video_unit,
}


def admit_script_unit(
    skeleton_kind: str,
    unit: Mapping[str, object],
    *,
    ignore_marker: bool = False,
) -> SpeechAdmission:
    """Evaluate one script unit through the adapter registered for its skeleton."""

    try:
        adapter = _SKELETON_ADAPTERS[skeleton_kind]
    except KeyError as exc:
        raise ValueError(f"未知剧本骨架: {skeleton_kind!r}") from exc
    source = dict(unit)
    if ignore_marker:
        source.pop("needs_replan", None)
    return SpeechAdmission(SpeechComposition.prepare(adapter(source)))


def require_script_unit_admitted(
    skeleton_kind: str,
    unit: Mapping[str, object],
    *,
    ignore_marker: bool = False,
) -> SpeechAdmission:
    """Return admission or raise a structured blocker before any side effect."""

    admission = admit_script_unit(skeleton_kind, unit, ignore_marker=ignore_marker)
    if not admission.allowed:
        raise SpeechAdmissionError(admission)
    return admission


def video_unit_replan_problems(
    unit: Mapping[str, object],
    *,
    ignore_marker: bool = False,
) -> tuple[SpeechProblem, ...]:
    """Return the shared planning blockers for a self-contained video unit.

    ``ignore_marker`` is for repair flows that must evaluate the edited content without
    letting the durable ``needs_replan`` marker make itself impossible to clear.
    """
    return admit_script_unit("video_units", unit, ignore_marker=ignore_marker).problems


def replan_marked_only_for_mixed_speech(skeleton_kind: str, unit: Mapping[str, object]) -> bool:
    """单位带 ``needs_replan``，且去掉标记后发声准入只因台词与画外音混合而不通过。

    这类单位的存量视频照常补录、按常规判时效，单位本身仍需重新规划；其余原因
    带标记的单位，以及这类单位的分镜图、配音与呈现，仍不是正式产物。
    """
    if unit.get("needs_replan") is not True:
        return False
    problems = admit_script_unit(skeleton_kind, unit, ignore_marker=True).problems
    return bool(problems) and all(problem.code is SpeechProblemCode.MIXED_SPEECH for problem in problems)


def refresh_video_unit_replan_state(
    unit: dict[str, object],
    *,
    allow_clear: bool = True,
) -> None:
    """Refresh ``needs_replan`` after a planning edit."""
    duration = unit.get("duration_seconds")
    text = unit.get("text")
    if (
        not isinstance(text, str)
        or not text.strip()
        or not isinstance(duration, int)
        or isinstance(duration, bool)
        or duration <= 0
    ):
        unit["needs_replan"] = True
        return
    if video_unit_replan_problems(unit, ignore_marker=True):
        unit["needs_replan"] = True
    elif allow_clear:
        unit.pop("needs_replan", None)


__all__ = [
    "SpeechAdmission",
    "SpeechAdmissionError",
    "SpeechComposition",
    "SpeechFieldLocation",
    "SpeechInputUtterance",
    "SpeechMode",
    "SpeechOwner",
    "SpeechPreparation",
    "SpeechProblem",
    "SpeechProblemAction",
    "SpeechProblemCode",
    "SpeechProblemReason",
    "SpeechUnitSnapshot",
    "SpeechUtterance",
    "adapt_ad_shot",
    "adapt_drama_scene",
    "adapt_narration_segment",
    "adapt_video_unit",
    "admit_script_unit",
    "refresh_video_unit_replan_state",
    "replan_marked_only_for_mixed_speech",
    "require_script_unit_admitted",
    "video_unit_replan_problems",
]
