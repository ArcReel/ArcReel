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
    from lib.artifacts.planner_context import selected_media_record
    from lib.artifacts.version_manager import VersionManager
    from lib.artifacts.video_draft import DraftUpgradeBinding, ProviderDraftRef, parse_video_stage
    from lib.project.project_manager import find_episode
    from lib.script.script_skeleton import resolve_kind_items
    from server.services.tasks.draft_upgrade_tasks import resolve_draft_binding_for_ref

    def _collect_draft_refs() -> dict[tuple[str, str], ProviderDraftRef]:
        pm = get_project_manager()
        project = pm.load_project(project_name)
        filename = (find_episode(project, episode) or {}).get("script_file")
        if not filename:
            return {}
        script = pm.load_script_readonly(project_name, filename)
        items, field, kind = resolve_kind_items(script)
        uids = [item[field] for item in items if isinstance(item, dict) and item.get(field)]
        video = "reference_videos" if kind == "video_units" else "videos"
        histories = VersionManager(pm.get_project_path(project_name)).resource_records((video, uid) for uid in uids)
        refs: dict[tuple[str, str], ProviderDraftRef] = {}
        for uid in uids:
            rec = selected_media_record(histories.get(video, {}).get(uid, {}))
            if rec is None:
                continue
            stage = parse_video_stage(rec)
            if stage.role == "draft" and stage.draft_ref is not None:
                refs.setdefault((stage.draft_ref.provider_id, stage.draft_ref.provider_model_id), stage.draft_ref)
        return refs

    try:
        refs = await asyncio.to_thread(_collect_draft_refs)
        draft_bindings: dict[tuple[str, str], DraftUpgradeBinding | None] | None = None
        if refs:
            draft_bindings = {key: await resolve_draft_binding_for_ref(ref) for key, ref in refs.items()}
        status = await asyncio.to_thread(
            lambda: episode_shot_status(get_project_manager(), project_name, episode, draft_bindings=draft_bindings)
        )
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
