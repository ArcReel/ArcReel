"""剪辑时间线的 BGM 片段：在真实临时项目上经公开服务命令验证增删改、摆放规则、读取形态与乐观并发。"""

from typing import Any

import pytest

from lib.bgm.service import BgmLibraryService
from lib.edit_timeline import EditTimelineError, EditTimelineService, RevisionAuthor
from lib.edit_timeline.operations import TimelineOperationAdapter
from lib.material.materials import find_bgm_material, get_project_material
from lib.project.project_manager import ProjectManager
from tests.factories import wav_bytes

AGENT = RevisionAuthor(kind="arcreel_agent")


@pytest.fixture
async def bgm_id(pm: ProjectManager) -> str:
    """一首 2 秒的 BGM。"""
    track = await BgmLibraryService(pm).upload("demo", filename="雨夜.wav", content=wav_bytes(2.0, tone_hz=330))
    return find_bgm_material(pm.get_project_path("demo"), track.id).id


async def _create(service: EditTimelineService) -> str:
    created = await service.create_from_script("demo", episode=1, name="初剪", author=AGENT)
    return created.timeline.id


async def _edit(service: EditTimelineService, timeline_id: str, base_revision: int, *operations: dict[str, Any]):
    return await service.edit(
        "demo",
        timeline_id,
        base_revision=base_revision,
        summary="调整 BGM",
        operations=[TimelineOperationAdapter.validate_python(operation) for operation in operations],
        author=AGENT,
    )


def _rows(bgm: tuple[Any, ...]) -> list[tuple[Any, ...]]:
    return [
        (
            clip.id,
            clip.name,
            clip.start,
            clip.end,
            clip.source_in,
            clip.source_out,
            clip.volume,
            clip.fade_in,
            clip.fade_out,
        )
        for clip in bgm
    ]


@pytest.mark.usefixtures("three_clips")
async def test_inserted_bgm_takes_defaults_and_is_cut_at_the_timeline_end(
    service: EditTimelineService, bgm_id: str
) -> None:
    timeline_id = await _create(service)

    result = await _edit(
        service,
        timeline_id,
        1,
        {
            "op": "add_audio",
            "role": "music",
            "material_id": bgm_id,
            "start": 0,
            "trim": {"source_in": 0, "source_out": 1.5},
        },
        {"op": "add_audio", "role": "music", "material_id": bgm_id, "start": 1.5, "volume": 0.4, "fade_in": 0.5},
    )

    assert result.revision == 2
    assert [clip.id for clip in result.audio_clips] == ["a1", "a2"]
    readout = await service.read("demo", timeline_id)
    assert readout.duration == 3.0
    assert [clip.source_duration for clip in readout.audio_clips] == [2.0, 2.0]
    assert _rows(readout.audio_clips) == [
        ("a1", "雨夜", 0.0, 1.5, 0.0, 1.5, 0.25, 0.75, 0.75),
        ("a2", "雨夜", 1.5, 3.0, 0.0, 2.0, 0.4, 0.5, 1.0),
    ]
    assert [issue for issue in readout.issues if issue.code.value == "material_missing"] == []


@pytest.mark.usefixtures("three_clips")
async def test_set_and_delete_bgm_change_only_the_named_clip(service: EditTimelineService, bgm_id: str) -> None:
    timeline_id = await _create(service)
    await _edit(
        service,
        timeline_id,
        1,
        {
            "op": "add_audio",
            "role": "music",
            "material_id": bgm_id,
            "start": 0,
            "trim": {"source_in": 0, "source_out": 1},
        },
        {
            "op": "add_audio",
            "role": "music",
            "material_id": bgm_id,
            "start": 1.5,
            "trim": {"source_in": 0, "source_out": 1},
        },
    )

    result = await _edit(
        service,
        timeline_id,
        2,
        {
            "op": "update_audio",
            "clip": "a1",
            "start": 0.2,
            "trim": {"source_in": 0.5, "source_out": 1.5},
            "volume": 0.6,
            "fade_out": 0,
        },
        {"op": "delete_audio", "clip": "a2"},
        {"op": "add_audio", "role": "music", "material_id": bgm_id, "start": 1.5},
        {"op": "delete_audio", "clip": "a3"},
    )
    assert result.deleted_clip_ids == ("a2",)

    readout = await service.read("demo", timeline_id)
    assert _rows(readout.audio_clips) == [("a1", "雨夜", 0.2, 1.2, 0.5, 1.5, 0.6, 1.0, 0.0)]


@pytest.mark.usefixtures("three_clips")
@pytest.mark.parametrize(
    ("operation", "field"),
    [
        ({"start": 3.0}, "start"),
        ({"start": 1.5, "trim": {"source_in": 1.5, "source_out": 3}}, "trim"),
        ({"start": 1.5, "volume": 1.5}, "volume"),
    ],
)
async def test_invalid_bgm_placement_rejects_the_whole_batch(
    service: EditTimelineService, bgm_id: str, operation: dict[str, Any], field: str
) -> None:
    timeline_id = await _create(service)
    await _edit(
        service,
        timeline_id,
        1,
        {
            "op": "add_audio",
            "role": "music",
            "material_id": bgm_id,
            "start": 0,
            "trim": {"source_in": 0, "source_out": 1},
        },
    )

    with pytest.raises(EditTimelineError) as raised:
        await _edit(
            service,
            timeline_id,
            2,
            {"op": "set_volume", "clip": "c1", "volume": 0.5},
            {"op": "add_audio", "role": "music", "material_id": bgm_id, **operation},
        )

    assert raised.value.code == "operation_invalid"
    assert raised.value.params["operation_index"] == 1
    assert raised.value.params["field"] == field
    assert (await service.read("demo", timeline_id)).revision == 2


@pytest.mark.usefixtures("three_clips")
async def test_unknown_bgm_is_rejected_with_where_to_find_valid_ids(service: EditTimelineService) -> None:
    timeline_id = await _create(service)

    with pytest.raises(EditTimelineError) as raised:
        await _edit(
            service, timeline_id, 1, {"op": "add_audio", "role": "music", "material_id": "bgm-0000abcd", "start": 0}
        )

    assert raised.value.code == "operation_invalid"
    assert raised.value.params["field"] == "material_id"
    assert "get_timeline" in raised.value.params["allowed"]
    assert "materials" in raised.value.params["allowed"]


@pytest.mark.usefixtures("three_clips")
async def test_bgm_whose_entry_disappears_reads_as_a_blocking_issue(
    pm: ProjectManager, service: EditTimelineService, bgm_id: str
) -> None:
    timeline_id = await _create(service)
    await _edit(
        service,
        timeline_id,
        1,
        {
            "op": "add_audio",
            "role": "music",
            "material_id": bgm_id,
            "start": 0,
            "trim": {"source_in": 0, "source_out": 1},
        },
    )
    (pm.get_project_path("demo") / get_project_material(pm.get_project_path("demo"), bgm_id).relative_path).unlink()

    readout = await service.read("demo", timeline_id)

    issues = [issue for issue in readout.issues if issue.code.value == "material_missing"]
    assert [(issue.severity.value, issue.clip_ids, issue.params) for issue in issues] == [
        ("blocking", ("a1",), {"material_id": bgm_id})
    ]
    assert readout.audio_clips[0].name is None
    assert readout.audio_clips[0].source_duration is None
