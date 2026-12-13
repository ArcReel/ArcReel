"""一集有没有排队或执行中的任务：改动要移除或退下切出集之前的检查，Web 路由与 Agent 工具共用。"""

import asyncio

from lib.edit_timeline.service import EditTimelineService
from lib.edit_timeline.store import EditTimelineStore
from lib.episode.episode_ids import episode_ids_in_record
from lib.generation.generation_queue import GenerationQueue
from lib.generation.render_lane import is_render_task_type
from lib.project.project_manager import ProjectManager, get_project_manager


async def episode_has_active_tasks(
    queue: GenerationQueue, project_name: str, episode: int, *, projects: ProjectManager | None = None
) -> bool:
    """确认删除前检查在途任务，并核对本集时间线可能漏释放的终态引用。"""
    manager = projects or await asyncio.to_thread(get_project_manager)

    def timeline_ids() -> set[str]:
        if not manager.project_exists(project_name):
            return set()
        return set(EditTimelineStore(manager, project_name).timeline_ids(episode))

    timelines = await asyncio.to_thread(timeline_ids)
    for status in ("queued", "running"):
        page = 1
        while True:
            listing = await queue.list_tasks(project_name=project_name, status=status, page=page, page_size=200)
            items = listing.get("items") or []
            for task in items:
                record = {key: task.get(key) for key in ("resource_id", "script_file", "payload")}
                # 已受理的成片和剪映任务只记录时间线 ID，不能改写载荷或去重身份。
                if is_render_task_type(task.get("task_type")):
                    timeline_id = (task.get("payload") or {}).get("timeline_id")
                    if isinstance(timeline_id, str) and timeline_id in timelines:
                        return True
                if episode in episode_ids_in_record(record):
                    return True
            if len(items) < 200:
                break
            page += 1
    editor = EditTimelineService(manager, queue=queue)
    for timeline_id in timelines:
        await editor.reconcile_render_pins(project_name, timeline_id)
    return False


__all__ = ["episode_has_active_tasks"]
