from pathlib import Path
from typing import Any

from lib.edit_timeline import EditTimelineService, RevisionAuthor
from lib.edit_timeline.operations import TimelineOperationAdapter
from lib.project.project_manager import ProjectManager


def make_timeline_project(tmp_path: Path, *, aspect_ratio: str | None = None) -> ProjectManager:
    """参考生视频项目，第 1 集依次为台词单元 E1U1、画外音单元 E1U2、无人声单元 E1U3，编排时长各 4 秒。"""
    manager = ProjectManager(str(tmp_path / "projects"))
    manager.create_project("demo")
    manager.create_project_metadata("demo", "Demo", "Anime", "narration")
    manager.upsert_assets("demo", "characters", {"角色A": {"description": "主角"}})
    settings = {"generation_mode": "reference_video"}
    if aspect_ratio is not None:
        settings["aspect_ratio"] = aspect_ratio
    manager.update_project("demo", lambda project: project.update(settings))
    units: list[dict[str, Any]] = [
        {"unit_id": "E1U1", "text": '@[角色A] 站立 <say who="角色A">你好</say>', "duration_seconds": 4},
        {"unit_id": "E1U2", "text": "风吹草动", "voiceover": "风起了", "duration_seconds": 4},
        {"unit_id": "E1U3", "text": "推门进屋", "duration_seconds": 4},
    ]
    manager.save_script(
        "demo",
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "generation_mode": "reference_video",
            "summary": "摘要",
            "novel": {"title": "小说", "chapter": "第一章"},
            "video_units": units,
        },
        "episode_1.json",
    )
    return manager


async def create_timeline(service: EditTimelineService, *, author: RevisionAuthor) -> str:
    created = await service.create_from_script("demo", episode=1, name="初剪", author=author)
    return created.timeline.id


async def edit_timeline(
    service: EditTimelineService,
    timeline_id: str,
    base_revision: int,
    *operations: dict[str, Any],
    summary: str,
    author: RevisionAuthor,
):
    return await service.edit(
        "demo",
        timeline_id,
        base_revision=base_revision,
        summary=summary,
        operations=[TimelineOperationAdapter.validate_python(operation) for operation in operations],
        author=author,
    )
