"""剪辑时间线的片段摆放：截取依据版本、定格、旁白落点与字幕窗口、末尾截断，以及剪映草稿按需分轨。"""

from lib.edit_timeline.model import ClipTrim, EditClip, EditTimelineContent
from lib.jianying_draft.placement import (
    PlacedNarration,
    PlacedSubtitle,
    UnitCue,
    UnitMaterial,
    place_timeline,
    stack_tracks,
)

S = 1_000_000


def _unit(
    unit_id: str,
    *,
    version: int = 2,
    duration_us: int = 4 * S,
    gain: float = 1.0,
    cues: tuple[UnitCue, ...] = (),
    narration_us: int | None = None,
) -> UnitMaterial:
    return UnitMaterial(
        unit_id=unit_id,
        video_path=f"versions/videos/{unit_id}_v{version}.mp4",
        video_version=version,
        video_duration_us=duration_us,
        source_gain=gain,
        subtitles=cues,
        narration_path=f"versions/audio/{unit_id}_v1.wav" if narration_us is not None else None,
        narration_duration_us=narration_us,
    )


def _clip(clip_id: str, unit_id: str, **fields: object) -> EditClip:
    fields.setdefault("trim", ClipTrim(in_us=0, out_us=(2 if unit_id == "U1" else 1) * S))
    return EditClip.model_validate(
        {"id": clip_id, "source": {"kind": "shot", "unit_id": unit_id}, "source_volume": 1.0, **fields}
    )


def test_preview_does_not_apply_transitions_across_a_clip_without_a_known_range() -> None:
    fade = {"type": "dissolve", "duration_us": 400_000}
    content = EditTimelineContent(
        clips=(
            _clip("c1", "U1", transition_to_next=fade),
            _clip("c2", "U2", trim=None, transition_to_next=fade),
            _clip("c3", "U1"),
        )
    )

    first, last = place_timeline(content, {"U1": _unit("U1")}, allow_gaps=True).clips
    assert (first.clip_id, first.transition_to_next, first.fade_out_us) == ("c1", None, 0)
    assert (last.clip_id, last.start_us, last.fade_in_us) == ("c3", 2 * S, 0)


def test_narration_starts_at_its_carrying_clip_keeps_its_overlap_and_is_cut_at_the_end() -> None:
    content = EditTimelineContent(
        clips=(
            _clip("c1", "U1", carries_narration=True),
            _clip("c2", "U2", carries_narration=True),
            _clip("c3", "U1"),
        )
    )
    units = {
        "U1": _unit("U1", duration_us=2 * S, narration_us=3 * S),
        "U2": _unit("U2", duration_us=1 * S, narration_us=5 * S),
    }

    placement = place_timeline(content, units)

    assert placement.duration_us == 5 * S
    assert placement.narrations == (
        PlacedNarration("c1", "versions/audio/U1_v1.wav", 0, 3 * S),
        PlacedNarration("c2", "versions/audio/U2_v1.wav", 2 * S, 3 * S),
    )


def test_subtitles_follow_narration_only_on_the_carrying_clip() -> None:
    cues = (UnitCue(0, 1 * S, "一"), UnitCue(1 * S, 2 * S, "二二"))
    content = EditTimelineContent(
        clips=(
            _clip("c1", "U1", trim=ClipTrim(in_us=1 * S, out_us=2 * S, basis_version=2), carries_narration=True),
            _clip("c2", "U1"),
        )
    )

    placement = place_timeline(content, {"U1": _unit("U1", cues=cues, narration_us=3 * S)})

    assert placement.subtitles == (
        PlacedSubtitle(0, 1 * S, "一", "c1", sentence=0),
        PlacedSubtitle(1 * S, 2 * S, "二二", "c1", sentence=1),
    )


def test_source_time_subtitles_show_only_inside_each_clips_window() -> None:
    cues = (UnitCue(0, 1 * S, "甲"), UnitCue(1 * S, 2 * S, "乙"), UnitCue(3 * S, 1 * S, "丙"))
    content = EditTimelineContent(
        clips=(
            _clip("c1", "U1", trim=ClipTrim(in_us=1_500_000, out_us=3_500_000, basis_version=2), hold_us=S),
            _clip("c2", "U1", trim=ClipTrim(in_us=0, out_us=500_000, basis_version=2)),
        )
    )

    placement = place_timeline(content, {"U1": _unit("U1", cues=cues)})

    assert placement.subtitles == (
        PlacedSubtitle(0, 1_500_000, "乙", "c1", sentence=1),
        PlacedSubtitle(1_500_000, 500_000, "丙", "c1", sentence=2),
        PlacedSubtitle(3 * S, 500_000, "甲", "c2", sentence=0),
    )


def test_overlapping_items_are_stacked_onto_the_fewest_tracks_without_overlap_inside_a_track() -> None:
    subtitles = (
        PlacedSubtitle(0, 3 * S, "甲", "c2"),
        PlacedSubtitle(1 * S, 3 * S, "乙", "c1"),
        PlacedSubtitle(2 * S, 1 * S, "丙", "c1"),
        PlacedSubtitle(3 * S, 1 * S, "丁", "c1"),
        PlacedSubtitle(3_500_000, 1 * S, "戊", "c1"),
    )

    tracks = stack_tracks(subtitles)

    assert [[item.text for item in track] for track in tracks] == [["甲", "丁"], ["乙"], ["丙", "戊"]]
    assert stack_tracks(()) == ()
