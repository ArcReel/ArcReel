"""Apply an owned image through the same commit boundaries as manual uploads."""

import asyncio
from pathlib import Path

from lib.artifacts.version_manager import VersionManager
from lib.generation.asset_admission import AssetTarget, idle_asset_write
from lib.infra.async_thread import run_sync_transaction
from lib.infra.image_utils import normalize_storyboard_upload
from lib.infra.path_safety import safe_join
from lib.material.formal_objects import formal_commit
from lib.material.materials import get_project_material
from lib.material.work_files import ensure_work_file, hold_work_file
from lib.project.asset_types import ASSET_SPECS, validate_asset_name
from lib.project.project_change_hints import emit_project_change_hint
from lib.project.project_manager import get_project_manager
from lib.project.resource_paths import resource_relative_path
from lib.script.storyboard_sequence import find_storyboard_item, get_storyboard_items
from server.services.currency.upload_finalize import (
    commit_manual_storyboard_upload,
    install_manual_asset_sheet_upload,
    install_manual_derivative_upload,
    resolve_derivative_upload_target,
    stage_uploaded_bytes,
)
from server.services.project.end_frame import set_end_frame_from_bytes
from server.services.project.style_reference import save_style_reference


async def apply_material_to_target(
    project_dir: Path,
    material_id: str,
    *,
    target_kind: str,
    asset_type: str | None = None,
    asset_name: str | None = None,
    derivative_name: str | None = None,
    script_file: str | None = None,
    unit_id: str | None = None,
) -> dict:
    name = project_dir.name
    manager = get_project_manager()
    item = await asyncio.to_thread(get_project_material, project_dir, material_id)
    if item.media_type != "image":
        raise ValueError("target requires an image")
    with hold_work_file(project_dir / item.relative_path) as path:
        await ensure_work_file(project_dir, item.relative_path)
        png = await asyncio.to_thread(lambda: normalize_storyboard_upload(path.read_bytes()))
    if target_kind == "asset_sheet" and asset_type in ASSET_SPECS and asset_name:
        owner = validate_asset_name(asset_name)
        async with idle_asset_write(
            name, AssetTarget(asset_type, owner, "derivative_image" if derivative_name else "image", derivative_name)
        ):
            if derivative_name:
                if not ASSET_SPECS[asset_type].supports_derivatives:
                    raise ValueError("invalid derivative type")
                upload = await asyncio.to_thread(
                    resolve_derivative_upload_target, manager, name, asset_type, owner, derivative_name
                )
                await install_manual_derivative_upload(
                    project_name=name, upload=upload, png_bytes=png, original_filename=item.name
                )
                rel = upload.target.sheet_path
            else:
                rel = resource_relative_path(ASSET_SPECS[asset_type].bucket_key, owner)
                async with formal_commit(name):
                    installed = await run_sync_transaction(
                        install_manual_asset_sheet_upload,
                        project_manager=manager,
                        project_name=name,
                        asset_type=asset_type,
                        name=owner,
                        sheet_path=rel,
                        content=png,
                        original_filename=item.name,
                        require_asset=True,
                    )
                    if installed is None:
                        raise FileNotFoundError(owner)
    elif target_kind == "storyboard" and script_file and unit_id:
        rel = resource_relative_path("storyboards", unit_id)

        staged_files: list[Path] = []

        def stage():
            items, field, *_ = get_storyboard_items(manager.load_script(name, script_file))
            if find_storyboard_item(items, field, unit_id) is None:
                raise FileNotFoundError(unit_id)
            target = safe_join(project_dir, rel)
            staged_path = stage_uploaded_bytes(png, target)
            staged_files.append(staged_path)
            return target, staged_path, VersionManager(project_dir)

        try:
            target, staged, versions = await run_sync_transaction(stage)
        except BaseException:
            from lib.infra.async_thread import run_noninterruptible_sync

            for path in staged_files:
                await run_noninterruptible_sync(path.unlink, missing_ok=True)
            raise
        await commit_manual_storyboard_upload(
            project_name=name,
            script_file=script_file,
            shot_id=unit_id,
            asset_path=rel,
            staged_image=staged,
            current_image=target,
            versions=versions,
            original_filename=item.name,
        )
    elif target_kind == "end_frame" and script_file and unit_id:
        rel = await set_end_frame_from_bytes(
            project_name=name, script_file=script_file, shot_id=unit_id, content=png, projects=manager
        )
    elif target_kind == "style_reference":
        rel, _ = await save_style_reference(manager, name, png, ".png")
        return {"success": True, "relative_path": rel}
    else:
        raise ValueError("missing target identifiers")
    emit_project_change_hint(name, source="webui", changed_paths=[rel, "project.json"])
    return {"success": True, "relative_path": rel}
