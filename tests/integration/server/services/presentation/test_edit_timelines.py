"""剪辑时间线工具：经 get_timeline / manage_timeline / edit_timeline 验证作者记录与生命周期操作。"""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from lib.bgm.service import BgmLibraryService
from lib.db.base import DEFAULT_USER_ID
from lib.project.project_manager import ProjectManager
from server.agent_toolset.edit_timelines import (
    EDIT_TIMELINE,
    GET_TIMELINE,
    MANAGE_TIMELINE,
)
from server.services.presentation.edit_timelines import BgmListItem, ManageTimelineRequest, TimelineQueryResult
from server.services.runtime import CallerContext
from tests.factories import wav_bytes
from tests.integration.server.agent_tool_support import ToolHarness, run_declared_tool


@pytest.mark.parametrize(
    ("caller", "author"),
    [
        (CallerContext(user_id=DEFAULT_USER_ID, source="session_mcp", session_id="s1"), "arcreel_agent"),
        (CallerContext(user_id=DEFAULT_USER_ID, source="mcp"), "external_agent"),
    ],
)
async def test_created_revision_records_author(tmp_path: Path, caller: CallerContext, author: str) -> None:
    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    pm.save_script("demo", {"episode": 1, "title": "E1", "content_mode": "narration", "segments": []}, "episode_1.json")
    ctx = ToolHarness("demo", tmp_path, pm, caller=caller)

    created = await run_declared_tool(
        MANAGE_TIMELINE, ctx, {"action": "create", "from": "script", "episode": 1, "name": "完整版"}
    )
    listed = await run_declared_tool(GET_TIMELINE, ctx, {"view": "list", "episode": 1})

    assert created.problem is None
    assert listed.value is not None
    [summary] = listed.value.payload
    assert summary.updated_by.kind == author
    stored = json.loads(
        (tmp_path / "projects" / "demo" / "edit_timelines" / "episode_1" / f"{summary.id}.json").read_text()
    )
    assert all("agent_turn" not in revision for revision in stored["revisions"])


@pytest.fixture
def harness(tmp_path: Path) -> ToolHarness:
    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    pm.save_script("demo", {"episode": 1, "title": "E1", "content_mode": "narration", "segments": []}, "episode_1.json")
    caller = CallerContext(user_id=DEFAULT_USER_ID, source="session_mcp")
    return ToolHarness("demo", tmp_path, pm, caller=caller)


async def test_create_from_timeline_copies_into_the_same_episode(harness: ToolHarness) -> None:
    created = await run_declared_tool(
        MANAGE_TIMELINE, harness, {"action": "create", "from": "script", "episode": 1, "name": "完整版"}
    )
    assert created.value is not None
    source_id = created.value.payload.timeline.id

    copied = await run_declared_tool(
        MANAGE_TIMELINE,
        harness,
        {"action": "create", "from": "timeline", "timeline": source_id, "revision": 1, "name": "副本"},
    )
    duplicate = await run_declared_tool(
        MANAGE_TIMELINE,
        harness,
        {"action": "create", "from": "timeline", "timeline": source_id, "name": "副本"},
    )
    missing_revision = await run_declared_tool(
        MANAGE_TIMELINE,
        harness,
        {"action": "create", "from": "timeline", "timeline": source_id, "revision": 4, "name": "另一份"},
    )

    assert copied.problem is None
    assert copied.value is not None
    readout = copied.value.payload
    assert (readout.timeline.name, readout.timeline.episode, readout.revision) == ("副本", 1, 1)
    assert readout.timeline.id != source_id
    assert duplicate.problem is not None
    assert duplicate.problem.code == "timeline_name_conflict"
    assert missing_revision.problem is not None
    assert missing_revision.problem.code == "revision_not_found"


@pytest.mark.parametrize(
    "arguments",
    [
        {"action": "create", "from": "script", "name": "完整版"},
        {"action": "create", "from": "script", "episode": 1, "timeline": "tl-0000abcd", "name": "完整版"},
        {"action": "create", "from": "script", "episode": 1, "revision": 1, "name": "完整版"},
        {"action": "create", "from": "timeline", "name": "副本"},
        {"action": "create", "from": "timeline", "timeline": "tl-0000abcd", "episode": 1, "name": "副本"},
        {"action": "create", "from": "blank", "name": "副本"},
        {"action": "rename", "timeline": "tl-0000abcd"},
        {"action": "restore_revision", "timeline": "tl-0000abcd"},
    ],
)
def test_manage_request_requires_the_arguments_of_its_action(arguments: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ManageTimelineRequest.model_validate(arguments)


async def test_rename_list_revisions_and_restore_through_the_tools(harness: ToolHarness) -> None:
    created = await run_declared_tool(
        MANAGE_TIMELINE, harness, {"action": "create", "from": "script", "episode": 1, "name": "完整版"}
    )
    assert created.value is not None
    timeline_id = created.value.payload.timeline.id

    renamed = await run_declared_tool(
        MANAGE_TIMELINE, harness, {"action": "rename", "timeline": timeline_id, "name": "定稿"}
    )
    listed = await run_declared_tool(GET_TIMELINE, harness, {"view": "list", "episode": 1})
    detail = await run_declared_tool(GET_TIMELINE, harness, {"view": "detail", "timeline": timeline_id})
    history = await run_declared_tool(GET_TIMELINE, harness, {"view": "revisions", "timeline": timeline_id})
    unchanged = await run_declared_tool(
        MANAGE_TIMELINE, harness, {"action": "restore_revision", "timeline": timeline_id, "revision": 1}
    )

    assert renamed.value is not None
    assert renamed.value.payload.name == "定稿"
    assert listed.value is not None
    assert [item.name for item in listed.value.payload] == ["定稿"]
    assert detail.value is not None
    assert detail.value.payload.timeline.name == "定稿"
    assert history.value is not None
    assert [(item.number, item.author.kind) for item in history.value.payload.revisions] == [(1, "arcreel_agent")]
    assert unchanged.problem is not None
    assert unchanged.problem.code == "revision_unchanged"


async def test_place_narration_moves_the_carrier_through_the_edit_tool(tmp_path: Path) -> None:
    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    segments = [
        {
            "segment_id": segment_id,
            "novel_text": text,
            "duration_seconds": 4,
            "characters_in_segment": [],
            "video_prompt": "Clouds move",
        }
        for segment_id, text in (("E1S01", "风起了"), ("E1S02", "雨停了"))
    ]
    pm.save_script(
        "demo", {"episode": 1, "title": "E1", "content_mode": "narration", "segments": segments}, "episode_1.json"
    )
    harness = ToolHarness("demo", tmp_path, pm, caller=CallerContext(user_id=DEFAULT_USER_ID, source="mcp"))
    created = await run_declared_tool(
        MANAGE_TIMELINE, harness, {"action": "create", "from": "script", "episode": 1, "name": "完整版"}
    )
    assert created.value is not None

    edited = await run_declared_tool(
        EDIT_TIMELINE,
        harness,
        {
            "timeline": created.value.payload.timeline.id,
            "base_revision": 1,
            "summary": "旁白改挂到补插的镜头上",
            "operations": [
                {"op": "insert", "unit_id": "E1S01", "after": "c2"},
                {"op": "place_narration", "clip": "c3"},
            ],
        },
    )

    assert edited.problem is None
    assert edited.value is not None


async def test_get_timeline_bgm_reports_id_name_and_duration_in_upload_order(tmp_path: Path) -> None:
    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    harness = ToolHarness("demo", tmp_path, pm, caller=CallerContext(user_id=DEFAULT_USER_ID, source="mcp"))
    service = BgmLibraryService(harness.pm)
    first = await service.upload("demo", filename="雨夜.wav", content=wav_bytes(1.0, tone_hz=330))
    second = await service.upload("demo", filename="追逐.mp3.wav", content=wav_bytes(2.0, tone_hz=440))

    listed = await run_declared_tool(GET_TIMELINE, harness, {"view": "bgm"})

    assert listed.problem is None
    assert listed.value == TimelineQueryResult(
        view="bgm",
        payload=(
            BgmListItem(id=first.id, name="雨夜", duration=1.0),
            BgmListItem(id=second.id, name="追逐.mp3", duration=2.0),
        ),
    )
    assert GET_TIMELINE.summary is not None
    assert first.id in (GET_TIMELINE.summary(listed.value) or "")


async def test_empty_library_says_where_bgm_comes_from(tmp_path: Path) -> None:
    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    harness = ToolHarness("demo", tmp_path, pm, caller=CallerContext(user_id=DEFAULT_USER_ID, source="mcp"))

    listed = await run_declared_tool(GET_TIMELINE, harness, {"view": "bgm"})

    assert listed.value == TimelineQueryResult(view="bgm", payload=())
    assert GET_TIMELINE.summary is not None
    assert "BGM 轨" in (GET_TIMELINE.summary(listed.value) or "")
