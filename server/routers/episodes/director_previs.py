"""Shot-scoped, disposable preview exports. No generated_assets or task writes."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from starlette.requests import ClientDisconnect

from lib.infra.api_errors import ApiError, UnprocessableError
from server.http.auth import reject_embedded_agent
from server.services.director import previs_export
from server.services.director.scenes import Shot, read_state, require_enabled

router = APIRouter(prefix="/projects/{project_name}/episodes/{episode}/shots/{resource_id}/director")


@router.post("/previs", dependencies=[Depends(reject_embedded_agent)], response_class=Response)
async def export_director_previs(
    request: Request, shot: Annotated[Shot, Depends(Shot)], spec: Annotated[previs_export.Spec, Query()]
) -> Response:
    require_enabled()
    state = await asyncio.to_thread(read_state, shot)
    w, h = map(int, state.aspect_ratio.split(":"))
    if abs(spec.width * h - spec.height * w) > max(w, h):
        raise UnprocessableError("director_image_invalid")
    if request.headers.get("content-type") != "application/octet-stream":
        raise ApiError("request_invalid", status_code=415)
    try:
        video = await previs_export.encode(spec, request.stream(), request.is_disconnected)
    except ClientDisconnect as exc:
        raise ApiError("request_invalid", status_code=499) from exc
    return Response(
        video,
        media_type="video/mp4",
        headers={"Cache-Control": "private, no-store", "Content-Disposition": 'attachment; filename="previs.mp4"'},
    )
