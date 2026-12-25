from typing import Any

from lib.edit_timeline import EditTimelineService, RevisionAuthor
from lib.edit_timeline.operations import TimelineOperationAdapter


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
