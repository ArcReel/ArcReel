import pytest

from lib.episode.episode_management import create_episode
from lib.episode.episode_source_commands import SourceEdit, read_episode_source, set_episode_source_text
from lib.project.project_manager import ProjectManager
from lib.script.script_batch_edit import ScriptBatchEditCommand, ScriptBatchEditor
from lib.script.script_history import script_revision


def _shot(text):
    return {"novel_text": text, "characters_in_segment": [], "image_prompt": "远景", "video_prompt": "推近"}


def _book(tmp_path, mode="narration"):
    pm = ProjectManager(tmp_path)
    pm.create_project("book", content_mode=mode)
    pm.create_project_metadata("book", "Book", "", mode)

    def read():
        return pm.load_script("book", "episode_1.json")

    def edit(*, generation_id=None, **op):
        command = ScriptBatchEditCommand.model_validate(
            {"episode": 1, "expected_revision": script_revision(read()), "operations": [op]}
        )
        result = ScriptBatchEditor(pm).execute("book", command, generation_id=generation_id)
        assert result.success, result.problems

    return pm, read, edit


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
        shot = _shot("风吹。")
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


def test_source_spans_survive_duplicate_passages_and_edits(tmp_path):
    pm, read, edit = _book(tmp_path)
    create_episode(pm, "book", source_text="🌧\n雨。\n夜。\n雨。")
    source = read_episode_source(pm, "book", 1)
    pm.save_script("book", {"episode": 1, "title": "雨", "segments": []}, "episode_1.json")
    edit(op="append", items=[_shot(text) for text in ("🌧", "雨。", "夜。", "雨。")])

    def spans():
        return [row["source_anchor"] for row in read()["segments"]]

    assert spans()[1::2] == [{"start": 2, "end": 4}, {"start": 8, "end": 10}]
    selected = {**_shot("雨。"), "source_anchor": {"start": 8, "end": 10}}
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


def test_edited_anchor_does_not_cover_another_identical_passage(tmp_path):
    pm, read, edit = _book(tmp_path)
    create_episode(pm, "book", source_text="甲乙。\n甲乙。")
    source = read_episode_source(pm, "book", 1)
    pm.save_script("book", {"episode": 1, "title": "甲乙", "segments": []}, "episode_1.json")
    edit(op="insert", item={**_shot("甲乙。"), "source_anchor": {"start": 0, "end": 3}})
    set_episode_source_text(pm, "book", 1, SourceEdit(revision=source.revision, text="甲丙。\n甲乙。"))
    assert read()["segments"][0]["source_anchor"] == {"start": 0, "end": 3}
    edit(op="append", items=[_shot("甲乙。")])
    assert [row["source_anchor"] for row in read()["segments"]] == [
        {"start": 0, "end": 3},
        {"start": 4, "end": 7},
    ]
