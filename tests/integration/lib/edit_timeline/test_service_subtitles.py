"""字幕逐条改字：只存为剪法的覆盖文字，预览与静图预演按修订读取，台词与配音不动。"""

from collections.abc import Callable

import pytest

from lib.edit_timeline import EditTimelineError, EditTimelineService, RevisionAuthor
from lib.edit_timeline.operations import TimelineOperationAdapter
from lib.project.project_manager import ProjectManager
from server.services.presentation.timeline_preview import TimelinePreviewService

AUTHOR = RevisionAuthor(kind="creator", user_id="u1")


async def _set(service: EditTimelineService, timeline_id: str, base: int, text: str | None, source: str = "你好"):
    operation = {"op": "set_subtitle", "unit_id": "E1U1", "source": source, "text": text}
    return await service.edit(
        "demo",
        timeline_id,
        base_revision=base,
        summary="改字幕",
        operations=[TimelineOperationAdapter.validate_python(operation)],
        author=AUTHOR,
    )


async def test_override_follows_the_revision_without_touching_the_script(
    pm: ProjectManager, service: EditTimelineService, install_video: Callable[[str, float], None]
) -> None:
    install_video("E1U1", 1.0)
    script_path = pm.get_project_path("demo") / "scripts" / "episode_1.json"
    script_before = script_path.read_bytes()
    created = await service.create_from_script("demo", episode=1, name="初剪", author=AUTHOR)
    timeline_id = created.timeline.id
    preview = TimelinePreviewService(pm)

    written = await _set(service, timeline_id, created.revision, "  您好  ")

    def lines(media) -> list[tuple[str, str, str | None]]:
        return [
            (item.clip_id, item.text, item.source_text) for item in media.schedule.subtitles if item.clip_id == "c1"
        ]

    assert lines(await preview.media("demo", timeline_id)) == [("c1", "您好", "你好")]
    assert lines(await preview.media("demo", timeline_id, images_only=True)) == [("c1", "您好", "你好")]
    assert lines(await preview.media("demo", timeline_id, revision=created.revision)) == [("c1", "你好", None)]
    readout = await service.read("demo", timeline_id)
    assert [(item.source, item.text, item.active) for item in readout.subtitle_overrides] == [("你好", "您好", True)]
    assert script_path.read_bytes() == script_before

    reverted = await _set(service, timeline_id, written.revision, None)
    assert lines(await preview.media("demo", timeline_id, revision=reverted.revision)) == [("c1", "你好", None)]


async def test_unknown_source_sentence_lists_the_unit_sentences(
    pm: ProjectManager, service: EditTimelineService, install_video: Callable[[str, float], None]
) -> None:
    install_video("E1U1", 1.0)
    created = await service.create_from_script("demo", episode=1, name="初剪", author=AUTHOR)

    with pytest.raises(EditTimelineError) as caught:
        await _set(service, created.timeline.id, created.revision, "您好", source="再见")

    assert caught.value.code == "operation_invalid"
    assert caught.value.params["field"] == "source"
    assert caught.value.params["allowed"] == "你好"
    assert (await service.read("demo", created.timeline.id)).revision == created.revision
