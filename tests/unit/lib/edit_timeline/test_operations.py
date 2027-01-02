"""剪辑批量操作的报错位置与修正提示。服务层另用真实项目检查失败后不写入修订。"""

from datetime import UTC, datetime
from typing import Any

import pytest

from lib.edit_timeline import EditTimelineError
from lib.edit_timeline.operations import TimelineOperationAdapter, apply_operations
from lib.edit_timeline.service import mechanical_content
from lib.edit_timeline.sources import EpisodeScriptUnits, EpisodeSources, ScriptUnit, UnitMedia
from lib.material.materials import MaterialRecord, material_path
from lib.speech.speech_composition import SpeechMode

_MUSIC = "mat_0123456789abcdef"


def _reject(operation: dict[str, Any], *, music: MaterialRecord | None = None) -> EditTimelineError:
    # 整段时长 3 秒。以实际媒体长度裁切，脚本计划时长不应放宽可编辑区间。
    script = EpisodeScriptUnits(
        episode=1,
        kind="video_units",
        units=(
            ScriptUnit("E1U1", SpeechMode.CHARACTER_SPEECH, 4_000_000),
            ScriptUnit("E1U2", SpeechMode.NARRATOR_VOICEOVER, 4_000_000),
            ScriptUnit("E1U3", SpeechMode.SILENT, 4_000_000),
        ),
    )
    sources = EpisodeSources(
        script=script,
        tts_narration=True,
        media={
            "E1U1": UnitMedia(1, 1_000_000, None),
            "E1U2": UnitMedia(1, 1_500_000, None),
            "E1U3": UnitMedia(1, 500_000, None),
        },
        materials={music.id: music} if music else {},
    )
    content = mechanical_content(sources)
    before = content.model_dump()
    operations = [
        TimelineOperationAdapter.validate_python({"op": "set_volume", "clip": "c1", "volume": 0.2}),
        TimelineOperationAdapter.validate_python(operation),
    ]
    with pytest.raises(EditTimelineError) as raised:
        apply_operations(content, 4, operations, sources, next_audio_number=1)
    assert content.model_dump() == before
    error = raised.value
    assert error.code == "operation_invalid"
    assert error.params["operation_index"] == 1
    assert "第 2 条操作" in str(error)
    return error


@pytest.mark.parametrize(
    ("operation", "clip_id", "field", "allowed"),
    [
        ({"op": "set_volume", "clip": "c2", "volume": 1.5}, "c2", "source_volume", "0–1"),
        ({"op": "split", "clip": "c2", "source_at": 1.45}, "c2", "source_at", "0.1 ≤ source_at ≤ 1.4"),
        ({"op": "set_hold", "clip": "c2", "hold": 12}, "c2", "hold", "0–10.0"),
        ({"op": "set_hold", "clip": "c2", "hold": 1e308}, "c2", "hold", "0–10.0"),
        (
            {"op": "set_trim", "clip": "c2", "trim": {"source_in": 0.2, "source_out": 1.8}},
            "c2",
            "trim",
            "0 ≤ source_in < source_out ≤ 1.5，且至少保留 0.1 秒",
        ),
        (
            {"op": "set_trim", "clip": "c2", "trim": {"source_in": 0, "source_out": 1e308}},
            "c2",
            "trim",
            "0 ≤ source_in < source_out ≤ 1.5，且至少保留 0.1 秒",
        ),
        (
            {"op": "set_transition", "clip": "c3", "transition": {"type": "dissolve", "duration": 0.5}},
            "c3",
            "transition",
            "不是最后一个的片段",
        ),
        (
            {"op": "set_transition", "clip": "c1", "transition": {"type": "dissolve", "duration": 3}},
            "c1",
            "transition.duration",
            "0.1–2.0",
        ),
        (
            {"op": "set_transition", "clip": "c1", "transition": {"type": "dissolve", "duration": 1e308}},
            "c1",
            "transition.duration",
            "0.1–2.0",
        ),
        ({"op": "move", "clip": "c9", "after": None}, "c9", "clip", "当前修订里的片段 ID"),
        ({"op": "insert", "unit_id": "E9U9", "after": "c1"}, None, "unit_id", "集（id=1）脚本中的视频单元 ID"),
    ],
)
def test_invalid_edit_identifies_clip_field_and_allowed_range(
    operation: dict[str, Any], clip_id: str | None, field: str, allowed: str
) -> None:
    error = _reject(operation)
    assert (error.params["clip_id"], error.params["field"], error.params["allowed"]) == (clip_id, field, allowed)


@pytest.mark.parametrize(
    ("operation", "field"),
    [
        ({"start": 3.0}, "start"),
        ({"start": 1e308}, "start"),
        ({"start": 0, "fade_in": 1e308}, "fade_in"),
        ({"start": 0, "fade_out": 1e308}, "fade_out"),
        ({"start": 0, "trim": {"source_in": 0, "source_out": 1e308}}, "trim"),
        ({"start": 1.5, "trim": {"source_in": 1.5, "source_out": 3}}, "trim"),
        ({"start": 1.5, "volume": 1.5}, "volume"),
    ],
)
def test_invalid_music_placement_identifies_field(operation: dict[str, Any], field: str) -> None:
    recorded = datetime(2026, 1, 1, tzinfo=UTC)
    music = MaterialRecord(
        id=_MUSIC,
        scope="project",
        media_type="audio",
        name="雨夜",
        relative_path=material_path("project", "audio", _MUSIC, ".wav"),
        extension=".wav",
        content_version_id="v1",
        content_digest="a" * 64,
        size_bytes=64044,
        duration_seconds=2.0,
        source_kind="upload",
        created_at=recorded,
        updated_at=recorded,
    )
    error = _reject({"op": "add_audio", "role": "music", "material_id": music.id, **operation}, music=music)
    assert error.params["field"] == field
