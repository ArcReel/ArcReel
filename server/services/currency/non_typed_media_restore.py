"""Non-typed media version restore shared by the Web route and Agent tools.

Covers image-family versioned resources: characters, scenes, props, products,
character derivatives, storyboards, and composite grids. Preserves the canonical
lock order (metadata/script/grid lock -> versions lock -> artifact manifest claim)
and guards asset writes with ``idle_asset_write`` plus ``local_work_files``.
"""

import asyncio
import logging
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from lib.artifacts.artifact_activation import (
    forget_current_resource_artifact,
    forget_unbound_grid_artifacts,
    forget_unbound_storyboard_artifacts,
    register_current_resource_artifact,
)
from lib.artifacts.artifact_manifest import ArtifactBasisDescriptor
from lib.artifacts.artifact_version_provenance import IMAGE_ARTIFACT_BASIS_FIELD, parse_image_version_basis
from lib.artifacts.formal_write import project_metadata_lock
from lib.artifacts.version_manager import KEPT_SHEET_BASIS_DIGEST, MANUAL_UPLOAD_VERSION_SOURCE, VersionManager
from lib.db.base import DEFAULT_USER_ID
from lib.db.engine import AsyncSessionFactory
from lib.generation.asset_admission import AssetTarget, idle_asset_write
from lib.generation.generation_queue import GenerationQueue, get_generation_queue
from lib.infra.api_errors import BadRequestError, ConflictError
from lib.infra.async_thread import run_sync_transaction
from lib.material.work_files import local_work_files
from lib.project.asset_derivatives import DerivativeSheetTarget, split_derivative_artifact_id
from lib.project.project_change_hints import ProjectChangeSource, project_change_source
from lib.project.project_manager import ProjectManager
from lib.project.resource_paths import CHARACTER_DERIVATIVE_RESOURCE_TYPE
from lib.script.grid.grid_access import ensure_grid_writable
from lib.script.grid.grid_manager import GridManager
from lib.script.grid.models import GridGeneration
from server.services.currency.typed_media_restore import resolve_media_file
from server.services.grid.grid_submission import grid_is_in_flight, grid_submission_section
from server.services.tasks.derivative_sheet_tasks import point_derivative_at_sheet

logger = logging.getLogger(__name__)

_RESOURCE_TO_ASSET_TYPE: dict[str, str] = {
    "characters": "character",
    "scenes": "scene",
    "props": "prop",
    "products": "product",
}

NON_TYPED_RESTORABLE_RESOURCE_TYPES = frozenset(
    {
        "storyboards",
        "characters",
        "scenes",
        "props",
        "products",
        "grids",
        CHARACTER_DERIVATIVE_RESOURCE_TYPE,
    }
)

_UPLOAD_CLAIMED_RESOURCE_TYPES = frozenset(
    {*_RESOURCE_TO_ASSET_TYPE, CHARACTER_DERIVATIVE_RESOURCE_TYPE, "storyboards"}
)


def _sync_grid_record(
    project_path: Path,
    resource_id: str,
    *,
    on_commit: Callable[[], None] | None = None,
    on_miss: Callable[[], None] | None = None,
) -> None:
    """还原联合图后复位宫格记录：内容已换回历史版本，旧的落格结果不再对应当前图。"""
    manager = GridManager(project_path)
    manager.update_formal(
        resource_id,
        lambda grid: grid.mark_composite_replaced(),
        on_commit=on_commit,
        on_miss=on_miss,
        ignore_invalid=True,
    )


def _commit_non_typed_restore_claim(
    *,
    resource_type: str,
    resource_id: str,
    file_path: str,
    project_path: Path,
    record: Mapping[str, Any] | None,
    owner_present: bool,
) -> None:
    """Apply the claim half of a non-typed restore inside its metadata locks."""
    if not owner_present:
        if resource_type == "storyboards":
            forget_unbound_storyboard_artifacts(project_path, resource_id)
        elif resource_type == "grids":
            forget_unbound_grid_artifacts(project_path, resource_id)
        else:
            forget_current_resource_artifact(
                project_path,
                resource_type=resource_type,
                resource_id=resource_id,
            )
        return

    if resource_type in _UPLOAD_CLAIMED_RESOURCE_TYPES and (record or {}).get("source") == MANUAL_UPLOAD_VERSION_SOURCE:
        register_current_resource_artifact(
            project_path,
            resource_type=resource_type,
            resource_id=resource_id,
        )
        return

    try:
        basis = parse_image_version_basis(resource_type, resource_id, record or {})
    except TypeError, ValueError:
        basis = None
    if basis is None:
        forget_current_resource_artifact(
            project_path,
            resource_type=resource_type,
            resource_id=resource_id,
        )
        return
    # 认可摘要只替换了生成依据里的描述。还原时不能用当前画风、原图或本体重新推算。
    kept = (record or {}).get(KEPT_SHEET_BASIS_DIGEST)
    if kept is not None and (resource_type in _UPLOAD_CLAIMED_RESOURCE_TYPES):
        basis = ArtifactBasisDescriptor(kind=basis.kind, kind_version=basis.kind_version, digest=kept)
    register_current_resource_artifact(
        project_path,
        resource_type=resource_type,
        resource_id=resource_id,
        artifact_path=file_path,
        basis=basis,
    )


def _storyboard_grid_membership(resource_id: str, record: Mapping[str, Any]) -> tuple[str | None, int | None]:
    try:
        basis = parse_image_version_basis("storyboards", resource_id, record)
    except TypeError, ValueError:
        return None, None

    inputs = record[IMAGE_ARTIFACT_BASIS_FIELD]["inputs"]
    if basis.kind == "artifact-visual/grid-member":
        index = inputs["cell"].get("cell_index")
    elif basis.kind == "artifact-visual/stale-grid-member":
        index = inputs.get("cell_index")
    else:
        return None, None
    grid_id = inputs.get("group_id")
    if isinstance(grid_id, str) and type(index) is int:
        return grid_id, index
    return None, None


def restore_non_typed_version(
    *,
    project_manager: ProjectManager,
    versions: VersionManager,
    resource_type: str,
    project_name: str,
    resource_id: str,
    version: int,
    current_file: Path,
    file_path: str,
    project_path: Path,
    change_source: ProjectChangeSource,
) -> dict[str, Any]:
    """Restore metadata -> version bytes/pointer -> claim in canonical lock order.

    Asset rename, grid split, formal generation, and typed restore take metadata
    locks before the versions lock. Enter the same transaction first to avoid
    ABBA cycles and keep their nested rollback scopes intact.
    """
    restored: list[dict[str, Any]] = []

    def _restore(*, owner_present: bool) -> None:
        def _commit_claim(record: dict[str, Any]) -> None:
            _commit_non_typed_restore_claim(
                resource_type=resource_type,
                resource_id=resource_id,
                file_path=file_path,
                project_path=project_path,
                record=record,
                owner_present=owner_present,
            )

        restored.append(
            versions.restore_version(
                resource_type=resource_type,
                resource_id=resource_id,
                version=version,
                current_file=current_file,
                on_restore=_commit_claim,
            )
        )

    if resource_type == "storyboards":
        records = versions.get_versions(resource_type, resource_id)["versions"]
        target = next((record for record in records if record.get("version") == version), {})
        grid_id, cell_index = _storyboard_grid_membership(resource_id, target)
        scripts_dir = project_path / "scripts"
        script_names = [path.name for path in sorted(scripts_dir.glob("*.json"))] if scripts_dir.exists() else []
        with project_change_source(change_source):
            project_manager.update_scene_asset_across_scripts(
                project_name,
                script_names,
                resource_id,
                "storyboard_image",
                file_path,
                extra_assets={"grid_id": grid_id, "grid_cell_index": cell_index},
                on_commit=lambda: _restore(owner_present=True),
                on_miss=lambda: _restore(owner_present=False),
            )
    elif resource_type == CHARACTER_DERIVATIVE_RESOURCE_TYPE:
        owner_key, derivative_key = split_derivative_artifact_id(resource_id)
        try:
            with project_change_source(change_source):
                point_derivative_at_sheet(
                    project_name=project_name,
                    target=DerivativeSheetTarget(owner_key=owner_key, derivative_key=derivative_key),
                    on_commit=lambda _project_file: _restore(owner_present=True),
                    project_manager=project_manager,
                )
        except KeyError:
            with project_metadata_lock(project_path):
                _restore(owner_present=False)
    elif (asset_type := _RESOURCE_TO_ASSET_TYPE.get(resource_type)) is not None:
        try:
            with project_change_source(change_source):
                project_manager._update_asset_sheet(
                    asset_type,
                    project_name,
                    resource_id,
                    file_path,
                    on_commit=lambda _project_file: _restore(owner_present=True),
                )
        except KeyError:
            with project_metadata_lock(project_path):
                _restore(owner_present=False)
    elif resource_type == "grids":
        _sync_grid_record(
            project_path,
            resource_id,
            on_commit=lambda: _restore(owner_present=True),
            on_miss=lambda: _restore(owner_present=False),
        )
    else:
        with project_metadata_lock(project_path):
            _restore(owner_present=True)

    if len(restored) != 1:
        raise RuntimeError("non-typed restore metadata transaction skipped version selection")
    return restored[0]


async def _locate_version_work_file(
    project_manager: ProjectManager,
    project_name: str,
    resource_type: str,
    resource_id: str,
    version: int,
) -> tuple[Path, str | None]:
    """定位待还原快照，调用方在取回与整个还原期间登记使用。"""

    def _locate() -> tuple[Path, str | None]:
        project_path = project_manager.get_project_path(project_name)
        records = VersionManager(project_path).get_versions(resource_type, resource_id)["versions"]
        record = next((item for item in records if item.get("version") == version), None)
        file = record.get("file") if isinstance(record, dict) else None
        return project_path, file if isinstance(file, str) else None

    return await asyncio.to_thread(_locate)


async def restore_non_typed_media_resource(
    *,
    project_manager: ProjectManager,
    project_name: str,
    resource_type: str,
    resource_id: str,
    version: int,
    change_source: ProjectChangeSource = "webui",
    session_factory: AsyncSessionFactory | None = None,
    queue: GenerationQueue | None = None,
    user_id: str = DEFAULT_USER_ID,
) -> dict[str, Any]:
    """把一个非 typed 媒体资源切回指定历史版本。"""
    if resource_type not in NON_TYPED_RESTORABLE_RESOURCE_TYPES:
        raise BadRequestError("unsupported_resource_type", resource_type=resource_type)

    def _read_writable_grid(project_path: Path) -> GridGeneration | None:
        ensure_grid_writable(project_manager.load_project(project_name))
        try:
            return GridManager(project_path).get(resource_id)
        except ValueError, KeyError, TypeError:
            return None

    def _sync() -> dict[str, Any]:
        project_path = project_manager.get_project_path(project_name)
        vm = VersionManager(project_path)
        current_file, file_path = resolve_media_file(resource_type, resource_id, project_path)
        result = restore_non_typed_version(
            project_manager=project_manager,
            versions=vm,
            resource_type=resource_type,
            project_name=project_name,
            resource_id=resource_id,
            version=version,
            current_file=current_file,
            file_path=file_path,
            project_path=project_path,
            change_source=change_source,
        )

        asset_fingerprints: dict[str, int] = {}
        if current_file.exists():
            asset_fingerprints[file_path] = current_file.stat().st_mtime_ns

        return {
            "success": True,
            **result,
            "file_path": file_path,
            "asset_fingerprints": asset_fingerprints,
        }

    targets: list[AssetTarget] = []
    if resource_type == CHARACTER_DERIVATIVE_RESOURCE_TYPE:
        owner, derivative = split_derivative_artifact_id(resource_id)
        targets.append(AssetTarget("character", owner, "derivative_image", derivative))
    elif (asset_type := _RESOURCE_TO_ASSET_TYPE.get(resource_type)) is not None:
        targets.append(AssetTarget(asset_type, resource_id, "image"))

    try:
        async with idle_asset_write(project_name, *targets, session_factory=session_factory):
            project_path, file = await _locate_version_work_file(
                project_manager, project_name, resource_type, resource_id, version
            )
            async with local_work_files(
                project_path, [file] if file is not None else [], session_factory=session_factory
            ):
                if resource_type != "grids":
                    return await run_sync_transaction(_sync)
                async with grid_submission_section(project_name):
                    grid = await asyncio.to_thread(_read_writable_grid, project_path)
                    if grid is not None and await grid_is_in_flight(
                        grid, queue=queue or get_generation_queue(), project_name=project_name, user_id=user_id
                    ):
                        raise ConflictError("grid_generation_in_progress", grid_id=resource_id)
                    return await run_sync_transaction(_sync)
    except ValueError as exc:
        logger.warning("版本还原请求非法: %s", exc)
        raise BadRequestError("request_invalid") from exc


__all__ = [
    "NON_TYPED_RESTORABLE_RESOURCE_TYPES",
    "restore_non_typed_media_resource",
    "restore_non_typed_version",
]
