"""字幕逐条改字：按「片段 + 镜头内第几句」存为剪法覆盖，预览与静图预演按修订读取，台词与配音不动。"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from lib.edit_timeline import EditTimelineError, EditTimelineService, RevisionAuthor
from lib.edit_timeline.operations import TimelineOperationAdapter
from lib.infra.json_io import load_json
from lib.project.project_manager import ProjectManager
from server.services.presentation.timeline_preview import TimelinePreviewService

AUTHOR = RevisionAuthor(kind="creator", user_id="u1")


async def _edit(service: EditTimelineService, timeline_id: str, base: int, *operations: dict[str, Any]):
    return await service.edit(
        "demo",
        timeline_id,
        base_revision=base,
        summary="改字幕",
        operations=[TimelineOperationAdapter.validate_python(operation) for operation in operations],
        author=AUTHOR,
    )


def _subtitle(clip: str, source: str, text: str | None, index: int | None = None) -> dict[str, Any]:
    return {"op": "set_subtitle", "clip": clip, "index": index, "source": source, "text": text}


def _lines(media) -> list[tuple[str, int, str, str | None]]:
    return [(item.clip_id, item.sentence, item.text, item.source_text) for item in media.schedule.subtitles]


def _voiceover(pm: ProjectManager, text: str) -> None:
    script = pm.load_script("demo", "episode_1.json")
    script["video_units"][1]["text"] = text
    pm.save_script("demo", script, "episode_1.json")


async def test_override_follows_the_revision_without_touching_the_script(
    pm: ProjectManager, service: EditTimelineService, install_video: Callable[[str, float], None]
) -> None:
    install_video("E1U1", 1.0)
    script_path = pm.get_project_path("demo") / "scripts" / "episode_1.json"
    script_before = script_path.read_bytes()
    created = await service.create_from_script("demo", episode=1, name="初剪", author=AUTHOR)
    timeline_id = created.timeline.id
    preview = TimelinePreviewService(pm)

    written = await _edit(service, timeline_id, created.revision, _subtitle("c1", "你好", "  您好  "))

    def first(media) -> list[tuple[str, int, str, str | None]]:
        return [line for line in _lines(media) if line[0] == "c1"]

    assert first(await preview.media("demo", timeline_id)) == [("c1", 0, "您好", "你好")]
    assert first(await preview.media("demo", timeline_id, images_only=True)) == [("c1", 0, "您好", "你好")]
    assert first(await preview.media("demo", timeline_id, revision=created.revision)) == [("c1", 0, "你好", None)]
    readout = await service.read("demo", timeline_id)
    assert [(item.clip, item.index, item.text, item.active) for item in readout.subtitle_overrides] == [
        ("c1", 0, "您好", True)
    ]
    assert script_path.read_bytes() == script_before

    reverted = await _edit(service, timeline_id, written.revision, _subtitle("c1", "你好", None))
    assert first(await preview.media("demo", timeline_id, revision=reverted.revision)) == [("c1", 0, "你好", None)]

    restored = await service.restore(
        "demo", timeline_id, base_revision=reverted.revision, revision=written.revision, author=AUTHOR
    )
    original = await service.restore(
        "demo", timeline_id, base_revision=restored.revision, revision=created.revision, author=AUTHOR
    )
    assert [(clip.id, clip.subtitles[0].text) for clip in original.clips] == [("c1", "你好")]
    assert [(clip.id, clip.subtitles[0].text) for clip in restored.clips] == [("c1", "您好")]
    history = await service.list_revisions("demo", timeline_id)
    assert [item.changed_clip_ids for item in history.revisions[1:]] == [("c1",)] * 4


async def test_only_the_selected_sentence_changes_among_repeats_reuse_and_split(
    pm: ProjectManager, service: EditTimelineService, install_video: Callable[[str, float], None]
) -> None:
    _voiceover(pm, "{等等。船来了。等等。}")
    install_video("E1U2", 1.5)
    created = await service.create_from_script("demo", episode=1, name="初剪", author=AUTHOR)
    timeline_id = created.timeline.id
    preview = TimelinePreviewService(pm)
    reused = await _edit(
        service, timeline_id, created.revision, {"op": "insert", "unit_id": "E1U2", "after": "c3", "trim": None}
    )
    readout = await service.read("demo", timeline_id)
    locators = [(line.index, line.source) for line in readout.clips[1].subtitles]
    assert (readout.clips[1].id, locators) == ("c2", [(0, "等等。"), (1, "船来了。"), (2, "等等。")])

    with pytest.raises(EditTimelineError) as caught:
        await _edit(service, timeline_id, reused.revision, _subtitle("c2", "等等。", "等一下。"))
    assert (caught.value.params["field"], caught.value.params["allowed"]) == (
        "index",
        "0: 等等。 / 1: 船来了。 / 2: 等等。",
    )

    changed = await _edit(service, timeline_id, reused.revision, _subtitle("c2", "等等。", "等一下。", index=2))
    for images_only in (False, True):
        media = await preview.media("demo", timeline_id, images_only=images_only)
        assert [line[1:3] for line in _lines(media) if line[0] in ("c2", "c4")] == [
            (0, "等等。"),
            (1, "船来了。"),
            (2, "等一下。"),
            (0, "等等。"),
            (1, "船来了。"),
            (2, "等等。"),
        ]
    history = await preview.media("demo", timeline_id, revision=reused.revision)
    assert [line[2] for line in _lines(history) if line[0] == "c2"] == ["等等。", "船来了。", "等等。"]

    # 分割：后半段沿用改字；删掉它时改字一并移除
    split = await _edit(
        service,
        timeline_id,
        changed.revision,
        {"op": "split", "clip": "c2", "source_at": 0.75},
    )
    media = await preview.media("demo", timeline_id)
    assert [line[:3] for line in _lines(media) if line[0] == "c5"][-1] == ("c5", 2, "等一下。")
    readout = await service.read("demo", timeline_id)
    assert [(line.index, line.text) for line in readout.clips[2].subtitles] == [(1, "船来了。"), (2, "等一下。")]
    assert [(item.clip, item.active) for item in readout.subtitle_overrides] == [("c2", False), ("c5", True)]
    # 拉回原切点后，前段重新显示先前裁掉的那句改字。
    await _edit(
        service,
        timeline_id,
        split.revision,
        {"op": "delete", "clip": "c5"},
        {"op": "set_trim", "clip": "c2", "trim": {"source_in": 0, "source_out": 1.5}},
    )
    readout = await service.read("demo", timeline_id)
    assert [(item.clip, item.index, item.active) for item in readout.subtitle_overrides] == [("c2", 2, True)]
    assert readout.clips[1].subtitles[-1].text == "等一下。"

    # 台词变了：第 2 句不再是原句时改字失效，不会套到别的句子上；台词改回后恢复
    _voiceover(pm, "{船来了。等等。}")
    readout = await service.read("demo", timeline_id)
    assert [item.active for item in readout.subtitle_overrides] == [False]
    assert [line.text for line in readout.clips[1].subtitles] == ["船来了。", "等等。"]
    _voiceover(pm, "{等等。船来了。等等。}")
    assert [item.active for item in (await service.read("demo", timeline_id)).subtitle_overrides] == [True]


def _editor_with_concurrent_script_change(pm: ProjectManager, text: str) -> EditTimelineService:
    """取到第一份脚本快照后，另一位作者立即保存新台词。"""
    changed = False

    def read(path: Path) -> dict:
        nonlocal changed
        script = load_json(path)
        if not changed:
            changed = True
            _voiceover(pm, text)
        return script

    return EditTimelineService(ProjectManager(pm.data_root, script_reader=read))


async def test_script_change_during_media_load_rejects_entire_subtitle_batch(
    pm: ProjectManager, service: EditTimelineService
) -> None:
    created = await service.create_from_script("demo", episode=1, name="初剪", author=AUTHOR)
    timeline_id = created.timeline.id
    editor = _editor_with_concurrent_script_change(pm, "{下雨了}")
    with pytest.raises(EditTimelineError) as error:
        await _edit(
            editor,
            timeline_id,
            created.revision,
            {"op": "insert", "unit_id": "E1U2", "after": "c2"},
            _subtitle("c4", "风起了", "起风了", 0),
        )

    assert error.value.code == "operation_invalid"
    params = error.value.params
    assert (params["operation_index"], params["field"], params["allowed"]) == (1, "source", "0: 下雨了")
    detail = await service.read("demo", timeline_id)
    assert detail.revision == created.revision
    assert [clip.id for clip in detail.clips] == ["c1", "c2", "c3"]
    assert not detail.subtitle_overrides


async def test_unique_source_moves_during_media_load_and_receipt_uses_current_sentences(
    pm: ProjectManager, service: EditTimelineService
) -> None:
    created = await service.create_from_script("demo", episode=1, name="初剪", author=AUTHOR)
    editor = _editor_with_concurrent_script_change(pm, "{下雨了。风起了}")

    written = await _edit(editor, created.timeline.id, created.revision, _subtitle("c2", "风起了", "起风了"))

    assert [line.text for line in written.clips[0].subtitles] == ["下雨了。", "起风了"]
    detail = await service.read("demo", created.timeline.id)
    assert [(item.index, item.active) for item in detail.subtitle_overrides] == [(1, True)]


async def test_unknown_source_sentence_lists_the_unit_sentences(
    pm: ProjectManager, service: EditTimelineService, install_video: Callable[[str, float], None]
) -> None:
    install_video("E1U1", 1.0)
    created = await service.create_from_script("demo", episode=1, name="初剪", author=AUTHOR)

    with pytest.raises(EditTimelineError) as caught:
        await _edit(service, created.timeline.id, created.revision, _subtitle("c1", "再见", "您好"))

    assert caught.value.code == "operation_invalid"
    assert (caught.value.params["field"], caught.value.params["allowed"]) == ("source", "0: 你好")
    assert (await service.read("demo", created.timeline.id)).revision == created.revision


@pytest.mark.parametrize("same_batch", [True, False])
async def test_adjacent_insert_does_not_copy_subtitles(service: EditTimelineService, same_batch: bool) -> None:
    created = await service.create_from_script("demo", episode=1, name="初剪", author=AUTHOR)
    timeline_id = created.timeline.id
    trim = {"op": "set_trim", "clip": "c1", "trim": {"source_in": 0, "source_out": 2}}
    insert = {"op": "insert", "unit_id": "E1U1", "after": "c1", "trim": {"source_in": 2, "source_out": 4}}
    changed = await _edit(service, timeline_id, created.revision, _subtitle("c1", "你好", "您好"))
    if same_batch:
        await _edit(service, timeline_id, changed.revision, trim, insert)
    else:
        trimmed = await _edit(service, timeline_id, changed.revision, trim)
        await _edit(service, timeline_id, trimmed.revision, insert)
    detail = await service.read("demo", timeline_id)
    assert [(clip.id, clip.subtitles[0].text) for clip in detail.clips[:2]] == [("c1", "您好"), ("c4", "你好")]


async def test_revoke_inactive_override_only_by_saved_source(pm: ProjectManager, service: EditTimelineService) -> None:
    created = await service.create_from_script("demo", episode=1, name="初剪", author=AUTHOR)
    timeline_id = created.timeline.id
    changed = await _edit(service, timeline_id, created.revision, _subtitle("c2", "风起了", "起风了"))
    _voiceover(pm, "{下雨了}")
    for source, text in (("风起了", "大风"), ("下雨了", None)):
        with pytest.raises(EditTimelineError) as error:
            await _edit(service, timeline_id, changed.revision, _subtitle("c2", source, text, 0))
        assert error.value.params["field"] == "source"
    await _edit(service, timeline_id, changed.revision, _subtitle("c2", "风起了", None, 0))
    _voiceover(pm, "{风起了}")
    detail = await service.read("demo", timeline_id)
    assert not detail.subtitle_overrides
    assert detail.clips[1].subtitles[0].text == "风起了"


@pytest.mark.parametrize(("source", "text", "affected"), [("A", "😀", "c2"), ("😀", "A", "c4")])
async def test_missing_glyphs_follow_visible_subtitles_per_clip(
    pm: ProjectManager, service: EditTimelineService, source: str, text: str, affected: str
) -> None:
    _voiceover(pm, "{" + source + "}")
    created = await service.create_from_script("demo", episode=1, name="初剪", author=AUTHOR)
    await _edit(
        service,
        created.timeline.id,
        created.revision,
        {"op": "insert", "unit_id": "E1U2", "after": "c2"},
        _subtitle("c2", source, text),
    )
    detail = await service.read("demo", created.timeline.id)
    issues = [issue for issue in detail.issues if issue.code == "subtitle_missing_glyphs"]
    assert [(issue.clip_ids, issue.params["characters"]) for issue in issues] == [((affected,), "😀")]
