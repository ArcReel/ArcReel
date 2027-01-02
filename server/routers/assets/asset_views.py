"""Per-look reference views. A missing derivative selects the base look."""

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from lib.artifacts.artifact_activation import forget_current_resource_artifact
from lib.artifacts.generation_input import asset_view_input, project_input_observation
from lib.artifacts.version_manager import MANUAL_UPLOAD_VERSION_SOURCE, VersionManager
from lib.config.resolver import ConfigResolver
from lib.db import async_session_factory
from lib.generation.asset_admission import AssetTarget, idle_asset_write
from lib.generation.generation_queue import get_generation_queue
from lib.generation.spec import resolve_target_settings
from lib.infra.api_errors import ApiError, BadRequestError, NotFoundError
from lib.infra.async_thread import run_sync_transaction
from lib.infra.image_utils import convert_image_bytes_to_png
from lib.infra.path_safety import safe_join
from lib.infra.project_write_journal import track_write
from lib.material.formal_objects import formal_commit
from lib.project.asset_views import VIEWS_FIELD, AssetViewTarget
from lib.project.project_change_hints import project_change_source
from lib.project.project_manager import get_project_manager
from server.http.auth import CurrentUser
from server.routers.generation.generate import _require_i2i_image_provider_configured
from server.services.currency.upload_finalize import (
    UploadTooLargeError,
    UploadValidationError,
    stage_uploaded_bytes,
    validate_upload,
)
from server.services.media.asset_views import Slot, plan_views, quote_views
from server.services.media.batch_submission import submit_web_task
from server.services.tasks.asset_view_tasks import view_commit_callback

router = APIRouter(prefix="/projects/{project_name}/characters/{owner}/views")


class ViewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slots: list[Slot] | None = Field(default=None, min_length=1, max_length=3)
    overwrite_existing: bool = False


def _target(owner: str, derivative: str | None, slot: str) -> AssetViewTarget:
    try:
        return AssetViewTarget("character", owner, derivative, slot)
    except ValueError as exc:
        raise BadRequestError("request_invalid") from exc


def _load(project_name: str, target: AssetViewTarget) -> tuple[dict, Path]:
    pm = get_project_manager()
    try:
        project = pm.load_project(project_name)
        return resolve_target_settings(project, target.entry(project)), pm.get_project_path(project_name)
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=project_name) from exc
    except KeyError as exc:
        raise NotFoundError("asset_not_found", name=target.subject_id) from exc


def _plan(project_name: str, owner: str, derivative: str | None, request: ViewRequest, slot: Slot | None):
    anchor = _target(owner, derivative, slot or "closeup")
    return plan_views(
        get_project_manager(),
        project_name,
        anchor.subject_id,
        [slot] if slot else request.slots,
        overwrite=request.overwrite_existing or slot is not None,
        pack=slot is None,
    )


@router.post("/preview")
async def preview_views(
    project_name: str, owner: str, request: ViewRequest, derivative: str | None = None, slot: Slot | None = None
):
    plan = await asyncio.to_thread(_plan, project_name, owner, derivative, request, slot)
    if not plan.targets:
        return {
            "slots": [],
            "prompts": [],
            "calls": 0,
            "mode": "per_slot",
            "resolution": None,
            "estimated_cost": None,
            "unpriced_count": 0,
        }
    quoted = await quote_views(plan, ConfigResolver(async_session_factory), async_session_factory)
    return {
        "slots": plan.slots,
        "prompts": quoted.prompts,
        "calls": len(quoted.prompts),
        "mode": quoted.mode,
        "resolution": quoted.resolution,
        **quoted.price.to_payload(),
    }


@router.post("/generate-pack")
@router.post("/{slot}/generate")
async def generate_views(
    project_name: str,
    owner: str,
    user: CurrentUser,
    request: ViewRequest | None = None,
    derivative: str | None = None,
    slot: Slot | None = None,
):
    options = request or ViewRequest()
    plan = await asyncio.to_thread(_plan, project_name, owner, derivative, options, slot)
    if not plan.targets:
        return {"success": True, "task_id": None, "slots": []}
    provider = await _require_i2i_image_provider_configured(plan.project)
    return await submit_web_task(
        get_generation_queue(), project_name, user.id, plan.task("webui"), provider_id=provider
    )


def _lock(project_name: str, target: AssetViewTarget):
    return idle_asset_write(
        project_name,
        AssetTarget(
            "character",
            target.owner_key,
            "derivative_image" if target.derivative_key else "image",
            target.derivative_key,
        ),
    )


@router.post("/{slot}/upload")
async def upload_view(project_name: str, owner: str, slot: Slot, file: UploadFile, derivative: str | None = None):
    target = _target(owner, derivative, slot)
    try:
        maximum = validate_upload(file.filename, file.size, kind="image")
        content = await file.read(maximum + 1)
        if len(content) > maximum:
            raise UploadTooLargeError(maximum)
        png = await asyncio.to_thread(convert_image_bytes_to_png, content)
    except UploadValidationError as exc:
        raise ApiError(exc.key, status_code=exc.status_code, **exc.params) from exc
    except ValueError as exc:
        raise BadRequestError("invalid_image_file") from exc

    def install():
        project, root = _load(project_name, target)
        assembled = asset_view_input(project, target=target, observation=project_input_observation(root))
        current = safe_join(root, target.path)
        staged = stage_uploaded_bytes(png, current)
        try:
            activate = view_commit_callback(
                target=target,
                project_name=project_name,
                project_manager=get_project_manager(),
                versions=VersionManager(root),
                prompt="",
                basis=assembled.expected_basis(),
                task_id=None,
                outcome_box=[],
            )
            return activate(
                staged, current, {"source": MANUAL_UPLOAD_VERSION_SOURCE, "original_filename": file.filename}
            )
        finally:
            staged.unlink(missing_ok=True)

    async with _lock(project_name, target), formal_commit(project_name):
        with project_change_source("webui"):
            version = await run_sync_transaction(install)
    return {"success": True, "version": version, "path": target.path}


@router.delete("/{slot}")
async def delete_view(project_name: str, owner: str, slot: Slot, derivative: str | None = None):
    target = _target(owner, derivative, slot)

    def remove():
        _, root = _load(project_name, target)

        def clear(project: dict[str, Any]):
            row = target.entry(project)
            row.get(VIEWS_FIELD, {}).pop(slot, None)

        def unselect(_: Path):
            current = safe_join(root, target.path)
            versions = VersionManager(root)
            selected = versions.get_current_version(target.resource_type, target.resource_id)

            def forget() -> None:
                forget_current_resource_artifact(
                    root, resource_type=target.resource_type, resource_id=target.resource_id
                )

            if selected:
                if not versions.reject_current_version(
                    target.resource_type,
                    target.resource_id,
                    rejected_version=selected,
                    restore_version=0,
                    current_file=current,
                    on_reject=forget,
                    record_activity=False,
                ):
                    raise ApiError("asset_sheet_changed", status_code=409)
            else:
                track_write(current)
                current.unlink(missing_ok=True)
                forget()

        get_project_manager().update_project(project_name, clear, on_commit=unselect)

    async with _lock(project_name, target):
        with project_change_source("webui"):
            await run_sync_transaction(remove)
    return {"success": True}
