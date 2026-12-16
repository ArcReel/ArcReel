"""导演台环境资源。挂载时沿用导演台的用户鉴权与项目迁移门禁。"""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile

from lib.director.imports import MAX_BYTES
from lib.infra.api_errors import ApiError, UnprocessableError
from server.http.auth import reject_embedded_agent
from server.services.director import imports
from server.services.director.scenes import Shot, require_enabled

router = APIRouter(prefix="/projects/{project_name}/episodes/{episode}/shots/{resource_id}/director/imports")
type Target = Annotated[Shot, Depends(Shot)]


@router.get("")
async def director_import_catalog(shot: Target) -> imports.Catalog:
    return await asyncio.to_thread(imports.catalog, shot)


@router.post("", dependencies=[Depends(reject_embedded_agent)])
async def publish_director_import(
    request: Request,
    shot: Target,
    binding_token: Annotated[str, Form(min_length=1, max_length=128)],
    file: Annotated[UploadFile | None, File()] = None,
    scene: Annotated[str | None, Form(min_length=1, max_length=256)] = None,
) -> dict[str, str]:
    require_enabled()
    fields = await request.form()
    if len(fields.multi_items()) != 2 or (file is None) == (scene is None):
        raise UnprocessableError("request_invalid")
    if file and file.size is not None and file.size > MAX_BYTES:
        raise ApiError("upload_too_large", status_code=413, max_mb=MAX_BYTES // (1024 * 1024))
    data = await file.read(MAX_BYTES + 1) if file else None
    return {"file": await imports.publish(shot, binding_token, data=data, scene=scene)}


@router.get("/{file}")
async def get_director_import(shot: Target, file: str) -> Response:
    data = await imports.read(shot, file)
    media = {"glb": "model/gltf-binary", "png": "image/png", "jpg": "image/jpeg"}
    return Response(
        data,
        media_type=media[file.rsplit(".", 1)[1]],
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )
