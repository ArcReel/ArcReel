import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from lib.episode.episode_management import create_episode
from lib.episode.episode_source_commands import SourceEdit, read_episode_source, set_episode_source_text
from lib.project.project_manager import ProjectManager
from lib.script.script_batch_edit import ScriptBatchEditCommand, ScriptBatchEditor
from lib.script.script_history import script_revision
from lib.script.script_writer import ScriptWriter, WritingStopped
from tests.invariant_profiles import io_property_settings


def _shot(text):
    return json.dumps({"novel_text": text, "characters_in_segment": [], "image_prompt": "远景", "video_prompt": "推近"})


def _book(tmp_path):
    pm = ProjectManager(tmp_path)
    pm.create_project("book", content_mode="narration")
    pm.create_project_metadata("book", "Book", "", "narration")

    def read():
        return pm.load_script("book", "episode_1.json")

    def edit(*, conflict=False, **op):
        command = ScriptBatchEditCommand.model_validate(
            {"episode": 1, "expected_revision": script_revision(read()), "operations": [op]}
        )
        result = ScriptBatchEditor(pm).execute("book", command)
        if conflict:
            assert not result.success
            assert result.problems[0].code == "revision_conflict"
        else:
            assert result.success, result.problems

    return pm, read, edit


@pytest.mark.parametrize("append", [False, True])
async def test_completed_script_fills_only_gaps_as_a_separate_undo_group(tmp_path, append):
    pm, read, edit = _book(tmp_path)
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


@pytest.mark.parametrize(
    ("text", "index", "excerpt", "remaining"),
    [("甲乙丙丁", 1, "乙丙丁", ""), ("甲乙丙丁", 0, "甲乙丙", "丁"), ("甲乙丙丙丙", 1, "丙丙", "丙丙丙")],
)
async def test_resume_skips_only_unambiguous_coverage_of_edited_shots(tmp_path, text, index, excerpt, remaining):
    pm, read, edit = _book(tmp_path)
    create_episode(pm, "book", source_text=text)
    source = read_episode_source(pm, "book", 1)
    await ScriptWriter(pm, "book", source, "first", None).feed(_shot("甲") + _shot("乙"))
    row = read()["segments"][index]
    edit(op="update", id=row["segment_id"], fields={"novel_text": excerpt, "video_prompt": "手改"})
    writer = ScriptWriter(pm, "book", source, "next", None)
    if remaining:
        await writer.feed(_shot(remaining))
    assert not writer.gaps
    rows = read()["segments"]
    assert rows[index] == {**row, "novel_text": excerpt, "video_prompt": "手改"}
    assert [r["novel_text"] for r in rows[2:]] == ([remaining] if remaining else [])


@pytest.mark.invariant
@io_property_settings()
@given(removed=st.lists(st.booleans(), min_size=1, max_size=6))
@example(removed=[True, True])
@example(removed=[False, True])
@example(removed=[False, False])
async def test_resume_keeps_processed_prefix_and_undo_preserves_manual_shot(removed):
    with TemporaryDirectory() as directory:
        pm, read, edit = _book(Path(directory))
        prefix = "甲乙丙丁戊己"[: len(removed)]
        create_episode(pm, "book", source_text=prefix + "甲庚辛")
        source = read_episode_source(pm, "book", 1)
        await ScriptWriter(pm, "book", source, "first", None).feed("".join(map(_shot, prefix)))
        rows = read()["segments"]
        for row, remove in zip(rows, removed, strict=True):
            if remove:
                edit(op="remove", id=row["segment_id"])
        if not any(removed):
            edit(op="insert", item={**rows[0], "novel_text": "手改"})
        elif not all(removed):
            edit(op="update", id=rows[removed.index(False)]["segment_id"], fields={"novel_text": "手改"})
        before = read()["segments"]
        await ScriptWriter(pm, "book", source, "next", None).feed(_shot("甲庚"))
        saved = read()["segments"]
        assert saved[:-1] == before
        assert saved[-1]["novel_text"] == "甲庚"
        changed = set_episode_source_text(pm, "book", 1, SourceEdit(revision=source.revision, text=prefix + "甲庚"))
        with pytest.raises(WritingStopped, match="writing_source_changed"):
            ScriptWriter(pm, "book", changed, "last", None)
        # 删掉本次生成的镜头会与整组撤销冲突，不能只撤回后半段。
        edit(op="undo_generation", revision=script_revision(read()), conflict=any(removed))
        assert read()["segments"] == (saved if any(removed) else before[:1])
