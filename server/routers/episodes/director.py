"""按分集、分镜绑定的 3D 导演台。"""

import asyncio
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Header, Request, Response, UploadFile

from lib.infra.api_errors import ApiError, UnprocessableError
from lib.infra.async_thread import run_sync_transaction
from server.http.auth import reject_embedded_agent
from server.http.i18n import Translator
from server.services.director import compositions
from server.services.director.scenes import (
    CameraSelection,
    DirectorState,
    SaveDraft,
    Shot,
    read_state,
    require_enabled,
    save_draft,
)

router = APIRouter(prefix="/projects/{project_name}/episodes/{episode}/shots/{resource_id}/director")
type Target = Annotated[Shot, Depends(Shot)]


@router.get("")
async def get_director(shot: Target) -> DirectorState:
    return await asyncio.to_thread(read_state, shot)


@router.put("/draft")
async def put_director_draft(shot: Target, body: SaveDraft) -> DirectorState:
    return await run_sync_transaction(save_draft, shot, body)


@router.post("/preview")
async def preview_director(shot: Target, body: CameraSelection, translate: Translator) -> compositions.Preview:
    preview = await compositions.preview(shot, body)
    preview.warnings = [translate(key) for key in preview.warnings]
    return preview


@router.post("/apply", dependencies=[Depends(reject_embedded_agent)])
async def apply_director(
    request: Request,
    shot: Target,
    binding_token: Annotated[str, Form(min_length=1, max_length=128)],
    expected_revision: Annotated[int, Form(ge=0)],
    expected_script_fingerprint: Annotated[str, Form(min_length=1, max_length=128)],
    scene_digest: Annotated[str, Form(min_length=1, max_length=128)],
    camera_id: Annotated[str, Form(min_length=1, max_length=64)],
    image: Annotated[UploadFile, File()],
) -> DirectorState:
    require_enabled()
    fields = await request.form()
    if len(fields.multi_items()) != len(compositions.ApplyRequest.model_fields) + 1:
        raise UnprocessableError("request_invalid")
    body = compositions.ApplyRequest(
        binding_token=binding_token,
        expected_revision=expected_revision,
        expected_script_fingerprint=expected_script_fingerprint,
        scene_digest=scene_digest,
        camera_id=camera_id,
    )
    limit = compositions.MAX_IMAGE_BYTES
    if image.size is not None and image.size > limit:
        raise ApiError("upload_too_large", status_code=413, max_mb=limit // (1024 * 1024))
    return await compositions.apply(shot, body, await image.read(limit + 1))


@router.delete("/applied", dependencies=[Depends(reject_embedded_agent)])
async def delete_director_composition(shot: Target, if_match: Annotated[str, Header(min_length=1)]) -> DirectorState:
    fingerprint = if_match[1:-1] if if_match.startswith('"') and if_match.endswith('"') else if_match
    return await compositions.remove(shot, fingerprint)


@router.get("/applied")
async def get_director_composition(shot: Target, request: Request):
    snapshot = await asyncio.to_thread(compositions.applied, shot)
    if snapshot is None:
        return None
    scene, digest = snapshot
    path = request.app.url_path_for(
        "get_director_image",
        project_name=shot.project_name,
        episode=shot.episode,
        resource_id=shot.resource_id,
        digest=digest,
    )
    return {"scene": scene, "image_url": quote(path)}


@router.get("/applied/image/{digest}.png")
async def get_director_image(shot: Target, digest: str) -> Response:
    data = await compositions.image(shot, digest)
    return Response(
        data,
        media_type="image/png",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )
