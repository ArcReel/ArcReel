"""读取指定时间线与分集，为预览和分镜导出排定素材。"""

import asyncio

from lib.edit_timeline.preview import TimelinePreviewMedia as TimelinePreviewMedia
from lib.edit_timeline.preview import preview_media
from lib.edit_timeline.sources import PendingMedia, prepare_media
from lib.edit_timeline.store import EditTimelineStore
from lib.project.project_manager import ProjectManager
from server.services.presentation.timeline_units import load_episode_items


class TimelinePreviewService:
    def __init__(self, projects: ProjectManager) -> None:
        self._projects = projects

    async def media(
        self, project_name: str, timeline_id: str, *, revision: int | None = None, images_only: bool = False
    ) -> TimelinePreviewMedia:
        pending: PendingMedia = {}
        preview = await asyncio.to_thread(
            self._schedule, project_name, timeline_id, revision, images_only, None if images_only else pending
        )
        if not pending:
            return preview
        await prepare_media(self._projects, project_name, pending)
        return await asyncio.to_thread(self._schedule, project_name, timeline_id, revision, images_only, None)

    def _schedule(
        self, project_name: str, timeline_id: str, revision: int | None, images_only: bool, pending: PendingMedia | None
    ) -> TimelinePreviewMedia:
        document, target = EditTimelineStore(self._projects, project_name).load(timeline_id, revision)
        project = self._projects.load_project(project_name)
        root = self._projects.get_project_path(project_name)
        kind, items = load_episode_items(self._projects, project_name, project, document.episode)
        return preview_media(root, project, document, target, kind, items, images_only=images_only, pending=pending)
