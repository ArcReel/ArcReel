"""Episode shot status and explicit image selection under an edited prompt."""

import asyncio
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, PositiveInt

from lib.infra.api_errors import ConflictError, NotFoundError
from lib.infra.async_thread import run_sync_transaction
from lib.project.project_change_hints import project_change_source
from lib.project.project_manager import get_project_manager
from server.services.currency.shot_currency import episode_shot_status, keep_storyboard_image

router = APIRouter()


class KeepStoryboardRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    episode_id: PositiveInt
    unit_id: str
    keep_token: str


@router.get("/projects/{project_name}/episodes/{episode}/shot-status")
async def get_status(project_name: str, episode: int) -> dict[str, Any]:
    try:
        status = await asyncio.to_thread(episode_shot_status, get_project_manager(), project_name, episode)
    except FileNotFoundError:
        status = None
    if status is None:
        raise NotFoundError("episode_not_found", episode=episode)
    return status


@router.post("/projects/{project_name}/storyboards/keep")
async def keep(project_name: str, request: KeepStoryboardRequest) -> dict[str, str]:
    with project_change_source("webui"):
        try:
            kept = await run_sync_transaction(
                keep_storyboard_image, get_project_manager(), project_name, **request.model_dump()
            )
        except FileNotFoundError:
            kept = False
    if not kept:
        raise ConflictError("storyboard_changed")
    return {"unit_id": request.unit_id}
