import json

import pytest

from lib.episode.episode_management import create_episode
from lib.episode.episode_source_commands import SourceEdit, read_episode_source, set_episode_source_text
from lib.project.project_manager import ProjectManager
from lib.script.script_batch_edit import ScriptBatchEditCommand, ScriptBatchEditor
from lib.script.script_history import script_revision
from lib.script.script_writer import ScriptWriter, WritingStopped


def _shot(text):
    return json.dumps({"novel_text": text, "characters_in_segment": [], "image_prompt": "远景", "video_prompt": "推近"})


@pytest.fixture
def book(tmp_path):
    pm = ProjectManager(tmp_path)
    pm.create_project("book", content_mode="narration")
    pm.create_project_metadata("book", "Book", "", "narration")

    def read():
        return pm.load_script("book", "episode_1.json")

    def edit(**op):
        command = ScriptBatchEditCommand.model_validate(
            {"episode": 1, "expected_revision": script_revision(read()), "operations": [op]}
        )
        assert ScriptBatchEditor(pm).execute("book", command).success

    return pm, read, edit


@pytest.mark.parametrize("append", [False, True])
async def test_completed_script_fills_only_gaps_as_a_separate_undo_group(book, append):
    pm, read, edit = book
    create_episode(pm, "book", source_text="甲乙")
    source = read_episode_source(pm, "book", 1)
    await ScriptWriter(pm, "book", source, "first", None).feed(_shot("甲") + _shot("乙"))
    a, b = read()["segments"]
    edit(op="update", id=a["segment_id"], fields={"video_prompt": "手改", "image_prompt": None})
    if append:
        edit(op="remove", id=b["segment_id"])
        source = set_episode_source_text(pm, "book", 1, SourceEdit(revision=source.revision, text="甲乙丙"))
    before = read()["segments"]
    writer = ScriptWriter(pm, "book", source, "next", None)
    await writer.feed((_shot("丙") if append else "") + _shot("甲"))
    first, last = read()["segments"]
    assert first == {**a, "video_prompt": "手改"}
    assert last["novel_text"] == ("丙" if append else "乙")
    edit(op="undo_generation", revision=script_revision(read()))
    assert read()["segments"] == before


async def test_resume_after_anchor_deletion_keeps_source_position_and_rejects_new_baseline(book):
    pm, read, edit = book
    create_episode(pm, "book", source_text="甲乙丙丁")
    source = read_episode_source(pm, "book", 1)
    await ScriptWriter(pm, "book", source, "first", None).feed(_shot("甲") + _shot("乙"))
    a, b = read()["segments"]
    edit(op="update", id=a["segment_id"], fields={"novel_text": "手改"})
    edit(op="remove", id=b["segment_id"])
    writer = ScriptWriter(pm, "book", source, "next", None)
    await writer.feed(_shot("丙"))
    assert [row["novel_text"] for row in read()["segments"]] == ["手改", "丙"]
    changed = set_episode_source_text(pm, "book", 1, SourceEdit(revision=source.revision, text="甲乙丙"))
    with pytest.raises(WritingStopped, match="writing_source_changed"):
        ScriptWriter(pm, "book", changed, "last", None)
