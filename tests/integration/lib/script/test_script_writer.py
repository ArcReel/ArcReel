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


def _book(tmp_path, mode="narration"):
    pm = ProjectManager(tmp_path)
    pm.create_project("book", content_mode=mode)
    pm.create_project_metadata("book", "Book", "", mode)

    def read():
        return pm.load_script("book", "episode_1.json")

    def edit(*, conflict=False, generation_id=None, **op):
        command = ScriptBatchEditCommand.model_validate(
            {"episode": 1, "expected_revision": script_revision(read()), "operations": [op]}
        )
        result = ScriptBatchEditor(pm).execute("book", command, generation_id=generation_id)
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
    [("甲乙丙丁", 0, "甲乙丙", "丁"), ("甲乙丙丙丙", 1, "丙丙", "丙丙丙")],
)
async def test_resume_skips_only_unambiguous_coverage_of_edited_shots(tmp_path, text, index, excerpt, remaining):
    pm, read, edit = _book(tmp_path)
    create_episode(pm, "book", source_text=text)
    source = read_episode_source(pm, "book", 1)
    await ScriptWriter(pm, "book", source, "first", None).feed(_shot("甲") + _shot("乙"))
    row = read()["segments"][index]
    edit(op="update", id=row["segment_id"], fields={"novel_text": excerpt, "video_prompt": "手改"})
    writer = ScriptWriter(pm, "book", source, "next", None)
    await writer.feed(_shot(remaining))
    assert not writer.gaps
    rows = read()["segments"]
    assert rows[index] == {**row, "novel_text": excerpt, "video_prompt": "手改"}
    assert [r["novel_text"] for r in rows[2:]] == [remaining]


@pytest.mark.invariant
@io_property_settings()
@given(
    stage=st.sampled_from(["stream", "resume", "between", "append"]),
    field=st.sampled_from(["novel_text", "video_prompt", "note"]),
)
@example(stage="resume", field="novel_text")
@example(stage="between", field="novel_text")
async def test_writing_rechecks_non_anchor_excerpts_before_each_batch(stage, field):
    with TemporaryDirectory() as directory:
        pm, read, edit = _book(Path(directory))
        create_episode(pm, "book", source_text="甲乙" if stage == "append" else "甲乙丙丁")
        source = read_episode_source(pm, "book", 1)
        writer = ScriptWriter(pm, "book", source, "first", None)
        await writer.feed(_shot("甲") + _shot("乙"))
        if stage == "append":
            source = set_episode_source_text(pm, "book", 1, SourceEdit(revision=source.revision, text="甲乙丙丁"))
        if stage != "stream":
            writer = ScriptWriter(pm, "book", source, "next", None)
        if stage == "between":
            await writer.feed(_shot("丙"))
        value = "甲乙丙丁" if field == "novel_text" else "手改"
        edit(op="update", id=read()["segments"][0]["segment_id"], fields={field: value})
        before = read()
        tail = "丁" if stage == "between" else "丙丁"
        if field == "novel_text":
            with pytest.raises(WritingStopped, match="writing_conflict"):
                await writer.feed(_shot(tail))
            assert read() == before
        else:
            await writer.feed(_shot(tail))
            assert read()["segments"][:-1] == before["segments"]
            assert read()["segments"][-1]["novel_text"] == tail


@pytest.mark.parametrize("case", ["interrupted", "remove_first", "already_complete"])
async def test_manual_completion_survives_append_and_undo(tmp_path, case, monkeypatch):
    from server.services.episodes.writing import execute_writing
    from server.services.runtime import ProjectScope, Services
    from tests.fakes import FakeTextGenerator, use_text_generator

    generator = FakeTextGenerator()
    use_text_generator(monkeypatch, generator.create)
    pm, read, edit = _book(tmp_path)
    create_episode(pm, "book", source_text="甲乙" if case == "already_complete" else "甲乙丙丁")
    source = read_episode_source(pm, "book", 1)
    await ScriptWriter(pm, "book", source, "first", None).feed(_shot("甲") + _shot("乙"))
    if case == "already_complete":
        source = set_episode_source_text(pm, "book", 1, SourceEdit(revision=source.revision, text="甲乙丙丁"))
    first, last = read()["segments"]
    edit(op="update", id=last["segment_id"], fields={"novel_text": "乙丙丁", "video_prompt": "手改"})
    if case == "remove_first":
        edit(op="remove", id=first["segment_id"])
    before = read()
    for task_id in ("finish", "again"):
        task = {
            "task_id": task_id,
            "user_id": "local",
            "payload": {"episode_id": 1, "source_revision": source.revision},
        }
        result = await execute_writing(task, ProjectScope("book", pm.data_root), Services.defaults(pm))
        assert result.problem is None
        if case == "already_complete":
            assert result.value == {"written_ids": [], "generation_id": task_id}
        assert not generator.requests
        assert script_revision(read()) == script_revision(before)
        assert read()["segments"] == before["segments"]

    if case == "already_complete":
        edit(op="remove", id=last["segment_id"])
        before = read()
    source = set_episode_source_text(pm, "book", 1, SourceEdit(revision=source.revision, text="甲乙丙丁戊"))
    for task_id in ("append", "after-undo"):
        writer = ScriptWriter(ProjectManager(tmp_path), "book", source, task_id, None)
        await writer.feed(_shot("戊"))
        assert not writer.gaps
        assert read()["segments"][:-1] == before["segments"]
        edit(op="undo_generation", revision=script_revision(read()))
        assert read()["segments"] == before["segments"]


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


async def test_source_spans_survive_duplicate_passages_and_edits(tmp_path):
    pm, read, edit = _book(tmp_path)
    create_episode(pm, "book", source_text="🌧\n雨。\n夜。\n雨。")
    source = read_episode_source(pm, "book", 1)
    await ScriptWriter(pm, "book", source, "first", None).feed(
        _shot("🌧") + _shot("雨。") + _shot("夜。") + _shot("雨。")
    )

    def spans():
        return [row["source_anchor"] for row in read()["segments"]]

    assert spans()[1::2] == [{"start": 2, "end": 4}, {"start": 8, "end": 10}]
    selected = {**json.loads(_shot("雨。")), "source_anchor": {"start": 8, "end": 10}}
    edit(op="insert_after", after_id=None, item=selected)
    assert spans()[0] == {"start": 8, "end": 10}
    source = set_episode_source_text(
        pm, "book", 1, SourceEdit(revision=source.revision, text="清晨🌧\n雨。\n夜。\n雨。")
    )
    assert spans()[0] == spans()[-1] == {"start": 10, "end": 12}
    source = set_episode_source_text(pm, "book", 1, SourceEdit(revision=source.revision, text="清晨🌧\n雨。\n夜。"))
    assert spans()[0] == spans()[-1] == {"start": 0, "end": 0}
    assert spans()[2] == {"start": 4, "end": 6}
    set_episode_source_text(pm, "book", 1, SourceEdit(revision=source.revision, text="晨光\n雨。\n天黑了。"))
    assert spans()[2] == {"start": 3, "end": 5}
    assert spans()[-1] == {"start": 0, "end": 0}


async def test_writer_fills_the_other_occurrence_after_selecting_second_passage(tmp_path):
    pm, read, edit = _book(tmp_path)
    create_episode(pm, "book", source_text="雨。\n雨。")
    source = read_episode_source(pm, "book", 1)
    pm.save_script("book", {"episode": 1, "title": "雨", "segments": []}, "episode_1.json")
    edit(op="insert", item={**json.loads(_shot("雨。")), "source_anchor": {"start": 3, "end": 5}})
    selected = read()["segments"][0]
    await ScriptWriter(pm, "book", source, "first", None).feed(_shot("雨。"))
    first, second = read()["segments"]
    assert first["source_anchor"] == {"start": 0, "end": 2}
    assert second == selected


async def test_edited_anchor_does_not_cover_another_identical_passage(tmp_path):
    pm, read, edit = _book(tmp_path)
    create_episode(pm, "book", source_text="甲乙。\n甲乙。")
    source = read_episode_source(pm, "book", 1)
    pm.save_script("book", {"episode": 1, "title": "甲乙", "segments": []}, "episode_1.json")
    edit(op="insert", item={**json.loads(_shot("甲乙。")), "source_anchor": {"start": 0, "end": 3}})
    source = set_episode_source_text(pm, "book", 1, SourceEdit(revision=source.revision, text="甲丙。\n甲乙。"))
    assert read()["segments"][0]["source_anchor"] == {"start": 0, "end": 3}
    writer = ScriptWriter(pm, "book", source, "next", None)
    await writer.feed(_shot("甲丙。") + _shot("甲乙。"))
    assert read()["segments"][-1]["source_anchor"] == {"start": 4, "end": 7}


@pytest.mark.parametrize("action", ["undo", "undo_generation", "restore"])
@pytest.mark.parametrize("mode", ["drama", "narration"])
def test_history_reanchors_after_source_prepend(tmp_path, action, mode):
    pm, read, edit = _book(tmp_path, mode)
    create_episode(pm, "book", source_text="门开。风吹。雨停。")
    source = read_episode_source(pm, "book", 1)
    if mode == "drama":
        kind, key = "scenes", "scene_id"
        shot = {"source_text": "风吹。", "characters_in_scene": []}
    else:
        kind, key = "segments", "segment_id"
        shot = json.loads(_shot("风吹。"))
    pm.save_script("book", {"episode": 1, "title": "风", kind: []}, "episode_1.json")
    edit(op="append", items=[shot])
    before = read()
    row = before[kind][0]
    assert row["source_anchor"] == {"start": 3, "end": 6}
    edit(op="update", id=row[key], fields={"note": "temporary"}, generation_id="draft")
    target = script_revision(before if action == "restore" else read())
    source = set_episode_source_text(pm, "book", 1, SourceEdit(revision=source.revision, text="天黑。" + source.text))
    assert read()[kind][0]["source_anchor"] == {"start": 6, "end": 9}
    edit(op=action, revision=target)
    restored = read()[kind][0]
    assert not restored.get("note")
    span = restored["source_anchor"]
    assert span == {"start": 6, "end": 9}
    assert source.text[span["start"] : span["end"]] == "风吹。"


def test_undo_relocates_removed_shot_without_a_live_selection(tmp_path):
    pm, read, edit = _book(tmp_path, "drama")
    create_episode(pm, "book", source_text="门开。风吹。雨停。")
    source = read_episode_source(pm, "book", 1)
    pm.save_script("book", {"episode": 1, "title": "风", "scenes": []}, "episode_1.json")
    edit(op="append", items=[{"source_text": "风吹。", "characters_in_scene": []}])
    edit(op="remove", id=read()["scenes"][0]["scene_id"])
    set_episode_source_text(pm, "book", 1, SourceEdit(revision=source.revision, text="天黑。" + source.text))
    edit(op="undo", revision=script_revision(read()))
    assert read()["scenes"][0]["source_anchor"] == {"start": 6, "end": 9}


def test_adapted_patch_keeps_explicit_selection_and_undo(tmp_path):
    pm, read, edit = _book(tmp_path, "drama")
    create_episode(pm, "book", source_text="门开。风吹。雨停。")
    pm.save_script("book", {"episode": 1, "title": "风", "scenes": []}, "episode_1.json")
    selection = {"start": 3, "end": 6}
    edit(op="append", items=[{"source_text": "一阵凉意", "characters_in_scene": [], "source_anchor": selection}])
    scene = read()["scenes"][0]
    assert scene["source_anchor"] == selection
    edit(op="update", id=scene["scene_id"], fields={"source_anchor": {"start": 0, "end": 9}})
    assert read()["scenes"][0]["source_anchor"] == {"start": 0, "end": 9}
    edit(op="undo", revision=script_revision(read()))
    assert read()["scenes"][0]["source_anchor"] == selection


@pytest.mark.parametrize("ending", ["。", "！？；…”’）", ".!?;\"')"])
def test_adapted_patch_covers_sentence_endings(tmp_path, ending):
    pm, read, edit = _book(tmp_path, "drama")
    first = "清晨，天亮了" + ending
    text = first + "远处，大门打开了。"
    create_episode(pm, "book", source_text=text)
    pm.save_script("book", {"episode": 1, "title": "晨", "scenes": []}, "episode_1.json")
    shot = {"characters_in_scene": [], "image_prompt": "清晨", "video_prompt": "拉远"}
    edit(op="append", items=[{**shot, "source_text": excerpt} for excerpt in ("清晨天亮了", "远处大门打开了")])
    assert [row["source_anchor"] for row in read()["scenes"]] == [
        {"start": 0, "end": len(first)},
        {"start": len(first), "end": len(text)},
    ]
    assert not ScriptWriter(pm, "book", read_episode_source(pm, "book", 1), "resume", None).gaps


async def test_adapted_drama_covers_contiguous_source_without_copying_it(tmp_path):
    pm = ProjectManager(tmp_path)
    pm.create_project("book", content_mode="drama")
    pm.create_project_metadata("book", "Book", "", "drama")
    first = "夜色渐深，远处传来几声犬吠。他推门而入。"
    second = "母亲放下手里的活，抬起头看他。"
    create_episode(pm, "book", source_text=first + second)
    source = read_episode_source(pm, "book", 1)
    writer = ScriptWriter(pm, "book", source, "first", None)
    shot = {"characters_in_scene": [], "image_prompt": "室内", "video_prompt": "缓推"}
    await writer.feed(json.dumps({**shot, "source_text": "夜色渐深……推门而入"}))
    boundary = {"start": len(first), "end": len(first + second)}
    await writer.feed(json.dumps({**shot, "source_text": "母子重逢", "source_anchor": boundary}))
    scenes = pm.load_script("book", "episode_1.json")["scenes"]
    assert [row["source_anchor"] for row in scenes] == [{"start": 0, "end": len(first)}, boundary]
    assert not ScriptWriter(pm, "book", source, "resume", None).gaps


async def test_writer_rechecks_changed_source_range_before_next_batch(tmp_path):
    pm = ProjectManager(tmp_path)
    pm.create_project("book", content_mode="drama")
    pm.create_project_metadata("book", "Book", "", "drama")
    create_episode(pm, "book", source_text="门开。风吹。雨停。")
    writer = ScriptWriter(pm, "book", read_episode_source(pm, "book", 1), "draft", None)
    shot = {"characters_in_scene": [], "image_prompt": "室内", "video_prompt": "拉远"}
    await writer.feed(json.dumps({**shot, "source_text": "门开。"}) + json.dumps({**shot, "source_text": "风吹。"}))
    command = ScriptBatchEditCommand.model_validate(
        {
            "episode": 1,
            "expected_revision": 1,
            "operations": [{"op": "update", "id": "E1S01", "fields": {"source_anchor": {"start": 0, "end": 9}}}],
        }
    )
    assert ScriptBatchEditor(pm).execute("book", command).success
    with pytest.raises(WritingStopped, match="writing_conflict"):
        await writer.feed(json.dumps({**shot, "source_text": "雨停。"}))
    assert len(pm.load_script("book", "episode_1.json")["scenes"]) == 2
