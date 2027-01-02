"""Authenticated owned materials and read-only project sources."""

import asyncio
import shutil
import tempfile
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Query, UploadFile
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, Field

from lib.generation.user_events import subscribe_user_events
from lib.infra.async_thread import run_sync_transaction
from lib.material import global_materials, materials
from lib.material.sources import list_project_sources, save_target_version_as_material
from lib.material.storage import normalize_media_extension
from lib.project.project_change_hints import project_change_source
from lib.project.project_manager import get_project_manager
from lib.project.project_migration_guard import assert_project_migration_ok
from lib.project.reference_index import inspect_material_impact
from server.http.auth import (
    CurrentUserInfo,
    get_current_user,
    is_auth_enabled,
    oauth2_scheme_optional,
    reject_embedded_agent,
    require_bearer_user,
)
from server.http.i18n import Translator
from server.routers.generation import free_generation
from server.services.media.material_upload import fingerprint, stage_upload
from server.services.project.end_frame import EndFrameError
from server.services.project.material_apply import apply_material_to_target


async def _errors(_t: Translator):
    with project_change_source("webui"):
        try:
            yield
        except FileNotFoundError as exc:
            raise HTTPException(404, _t("material_not_found")) from exc
        except EndFrameError as exc:
            raise HTTPException(exc.status_code, _t(exc.key, **exc.params)) from exc
        except ValueError as exc:
            raise HTTPException(422, _t("material_invalid")) from exc


router = APIRouter(dependencies=[Depends(_errors), Depends(reject_embedded_agent)])
PROJECT = "/projects/{project_name}/materials"
GLOBAL = "/materials/global"


def _project(project_name: str) -> Path:
    manager = get_project_manager()
    assert_project_migration_ok(project_name, manager)
    return manager.get_project_path(project_name)


def _data_root() -> Path:
    return get_project_manager().data_root


Project = Annotated[Path, Depends(_project)]
Root = Annotated[Path, Depends(_data_root)]
User = Annotated[CurrentUserInfo, Depends(get_current_user)]


class Filters(BaseModel):
    limit: int = Field(50, ge=1, le=200)
    offset: int = Field(0, ge=0)
    media_type: materials.MediaType | None = None
    source_kind: materials.SourceKind | None = None
    favorite: bool | None = None
    q: str | None = None
    sort: Literal["newest", "oldest", "name", "updated"] = "newest"


class Rename(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=255)


class Changes(Rename):
    favorite: bool | None = None


class FromTarget(Rename):
    resource_type: str
    resource_id: str
    version: int | None = Field(None, ge=1)


class GlobalFromTarget(FromTarget, extra="forbid"):
    operation_id: str = Field(min_length=1, max_length=128, pattern=r"^\S+$")


class Adopt(Rename):
    material_id: str


class DeleteBatch(BaseModel):
    material_ids: list[str] = Field(min_length=1, max_length=200)


class Apply(BaseModel):
    target_kind: Literal["asset_sheet", "storyboard", "end_frame", "style_reference"]
    asset_type: str | None = None
    asset_name: str | None = None
    derivative_name: str | None = None
    script_file: str | None = None
    unit_id: str | None = None


@router.get(PROJECT)
async def project_list(project: Project, filters: Annotated[Filters, Query()]):
    return await asyncio.to_thread(materials.list_project_materials, project, **filters.model_dump())


@router.get(PROJECT + "/sources")
async def sources(
    project: Project,
    source_category: str | None = None,
    media_type: materials.MediaType | None = None,
    q: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    return await asyncio.to_thread(
        list_project_sources,
        project,
        source_category=source_category,
        media_type=media_type,
        q=q,
        limit=limit,
        offset=offset,
    )


@router.get(GLOBAL)
async def global_list(filters: Annotated[Filters, Query()]):
    return await global_materials.list_global_materials(**filters.model_dump())


async def _upload(
    root: Path,
    file: UploadFile,
    user: CurrentUserInfo,
    name: str | None,
    *,
    scope: materials.Scope,
    source_kind: materials.SourceKind = "upload",
):
    filename = Path(file.filename or "")
    extension = normalize_media_extension(filename.suffix)
    materials.media_type_for(extension)
    temp = await asyncio.to_thread(tempfile.TemporaryDirectory)
    try:
        path = Path(str(temp.name)) / ("upload" + extension)

        def stage():
            with path.open("wb") as out:
                shutil.copyfileobj(file.file, out)

        await run_sync_transaction(stage)
        create = (
            materials.create_project_material_from_file
            if scope == "project"
            else global_materials.create_global_material_from_file
        )
        return await create(root, path, name=name or filename.stem, source_kind=source_kind, created_by_user_id=user.id)
    finally:
        await asyncio.to_thread(temp.cleanup)


@router.post(PROJECT + "/upload-ticket")
async def upload_ticket(
    project: Project,
    root: Root,
    file: UploadFile,
    user: User,
    token: Annotated[str | None, Depends(oauth2_scheme_optional)],
):
    if not token:
        raise HTTPException(401)
    if not is_auth_enabled():
        user = await require_bearer_user(token)
    return await run_sync_transaction(
        stage_upload, root, project.name, user.id, fingerprint(token), file.filename or "", file.file
    )


@router.post(PROJECT + "/upload")
async def upload_project(
    project: Project,
    file: UploadFile,
    user: User,
    name: str | None = Form(None),
    source_kind: Literal["upload", "import", "generated"] = Form("upload"),
):
    return await _upload(project, file, user, name, scope="project", source_kind=source_kind)


@router.post(GLOBAL + "/upload")
async def upload_global(root: Root, file: UploadFile, user: User, name: str | None = Form(None)):
    return await _upload(root, file, user, name, scope="global")


@router.post(PROJECT + "/save-from-target")
async def save_target(project: Project, body: FromTarget):
    return await save_target_version_as_material(project, **body.model_dump())


@router.post(PROJECT + "/save-to-global")
async def save_to_global(project: Project, root: Root, user: User, body: GlobalFromTarget):
    return await global_materials.save_target_to_global(root, project, created_by_user_id=user.id, **body.model_dump())


@router.post(PROJECT + "/adopt-global")
async def adopt(project: Project, root: Root, body: Adopt):
    return await global_materials.adopt_global_to_project(root, project, body.material_id, name=body.name)


@router.post(PROJECT + "/{material_id}/promote-global")
async def promote(project: Project, root: Root, material_id: str, body: Rename | None = None):
    return await global_materials.promote_project_to_global(
        root, project, material_id, name=body.name if body else None
    )


@router.patch(PROJECT + "/{material_id}")
async def patch_project(project: Project, material_id: str, body: Changes):
    return await run_sync_transaction(materials.update_project_material, project, material_id, **body.model_dump())


@router.patch(GLOBAL + "/{material_id}")
async def patch_global(material_id: str, body: Changes):
    return await global_materials.update_global_material(material_id, **body.model_dump())


@router.get(PROJECT + "/{material_id}/impact")
async def impact(project: Project, material_id: str):
    return await inspect_material_impact(project, material_id)


@router.post(PROJECT + "/{material_id}/apply")
async def apply(project: Project, material_id: str, body: Apply):
    return await apply_material_to_target(project, material_id, **body.model_dump())


@router.delete("/projects/{project_name}/bgm/{bgm_id}")
async def delete_bgm(project: Project, bgm_id: str):
    item = await asyncio.to_thread(materials.find_bgm_material, project, bgm_id)
    return await delete_project(project, item.id)


@router.delete(PROJECT + "/{material_id}")
async def delete_project(project: Project, material_id: str):
    record = await materials.delete_project_material(project, material_id)
    return {"success": True, "trash_id": record.id}


@router.delete(GLOBAL + "/{material_id}")
async def delete_global(root: Root, material_id: str):
    await global_materials.delete_global_material(root, material_id)
    return {"success": True}


async def _batch(root: Path, body: DeleteBatch, *, scope: materials.Scope):
    deleted = []
    missing = []
    trash_ids = []
    for key in dict.fromkeys(body.material_ids):
        try:
            if scope == "global":
                await global_materials.delete_global_material(root, key)
            else:
                trash_ids.append((await materials.delete_project_material(root, key)).id)
            deleted.append(key)
        except FileNotFoundError:
            missing.append(key)
    return {"deleted": deleted, "missing": missing, "trash_ids": trash_ids}


@router.post(PROJECT + "/batch-delete")
async def batch_project(project: Project, body: DeleteBatch):
    return await _batch(project, body, scope="project")


@router.post(GLOBAL + "/batch-delete")
async def batch_global(root: Root, body: DeleteBatch):
    return await _batch(root, body, scope="global")


@router.get("/events/stream", response_class=EventSourceResponse)
async def user_stream(user: User):
    with subscribe_user_events(user.id) as events:
        yield ServerSentEvent(event="ready", data={})
        while True:
            yield ServerSentEvent(event="change", data=await events.get())


router.include_router(free_generation.router)
