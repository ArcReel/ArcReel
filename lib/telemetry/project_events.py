import asyncio
from collections.abc import Mapping
from contextlib import suppress
from typing import TYPE_CHECKING, Literal

from lib.project.sample import is_onboarding_sample_project, is_sample_metadata
from lib.telemetry.client import telemetry

if TYPE_CHECKING:
    from lib.project.project_manager import ProjectManager


type ProjectSource = Literal["webui", "agent", "mcp", "session_mcp", "unknown"]


async def record_project_event(
    event: Literal["project_created", "timeline_created", "delivery_completed", "delivery_blocked"],
    project_name: str,
    *,
    manager: ProjectManager | None = None,
    metadata: Mapping[str, object] | None = None,
    **properties: object,
) -> None:
    if not telemetry.enabled:
        return
    with suppress(Exception):
        sample = (
            is_sample_metadata(metadata)
            if metadata is not None
            else await asyncio.to_thread(is_onboarding_sample_project, manager, project_name)
        )
        telemetry.record(event, {"project_hash": telemetry.anon_ref(project_name), "is_sample": sample, **properties})
