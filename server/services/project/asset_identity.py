"""Guard the project asset identity transactions shared by Web and Agent."""

import asyncio
from pathlib import Path
from typing import Any

from lib.artifacts.artifact_activation import active_artifact_currency_resolver
from lib.artifacts.artifact_currency import ArtifactComparer
from lib.artifacts.artifact_manifest import ArtifactStatus
from lib.db.engine import AsyncSessionFactory
from lib.generation.asset_admission import AssetTarget, idle_asset_write
from lib.infra.api_errors import NotFoundError
from lib.infra.async_thread import run_sync_transaction
from lib.project import asset_trash
from lib.project.asset_derivatives import (
    derivative_artifact_key,
    derivative_table,
    ensure_derivative_table,
    find_derivative_name,
)
from lib.project.asset_merge import AssetMergeReport
from lib.project.asset_rename import AssetRenameNotFoundError, AssetRenameReport
from lib.project.asset_types import (
    ASSET_SPECS,
    AssetSpec,
    asset_name_comparison_key,
    find_project_asset_name,
    resolve_asset_key,
    resolve_asset_type,
    validate_asset_name,
)
from lib.project.project_change_hints import ProjectChangeSource, project_change_source
from lib.project.project_manager import ProjectManager


async def rename_project_asset(
    manager: ProjectManager,
    project_name: str,
    table: str,
    old_name: str,
    new_name: str,
    *,
    dry_run: bool = False,
    session_factory: AsyncSessionFactory | None = None,
) -> AssetRenameReport:
    asset_type = resolve_asset_type(table)
    targets = (
        ()
        if dry_run
        else (
            AssetTarget(asset_type, old_name, "whole_asset"),
            AssetTarget(asset_type, validate_asset_name(new_name), "whole_asset"),
        )
    )
    async with idle_asset_write(project_name, *targets, session_factory=session_factory):
        return await run_sync_transaction(
            manager.rename_asset, project_name, table, old_name, new_name, dry_run=dry_run
        )


async def merge_project_asset(
    manager: ProjectManager,
    project_name: str,
    table: str,
    source: str,
    target: str,
    *,
    as_derivative: bool = False,
    dry_run: bool = False,
    session_factory: AsyncSessionFactory | None = None,
) -> AssetMergeReport:
    asset_type = resolve_asset_type(table)
    targets = (
        ()
        if dry_run
        else tuple(AssetTarget(asset_type, asset_name_comparison_key(name), "whole_asset") for name in (source, target))
    )
    async with idle_asset_write(project_name, *targets, session_factory=session_factory):
        return await run_sync_transaction(
            manager.merge_asset, project_name, table, source, target, as_derivative=as_derivative, dry_run=dry_run
        )


async def delete_project_asset(
    manager: ProjectManager,
    project_name: str,
    table: str,
    name: str,
    *,
    session_factory: AsyncSessionFactory | None = None,
) -> None:
    target = AssetTarget(resolve_asset_type(table), name, "whole_asset")
    async with idle_asset_write(project_name, target, session_factory=session_factory):
        await run_sync_transaction(manager.delete_asset, project_name, table, name)


def derivative_status_view(
    entry: dict[str, Any], *, owner_key: str, spec: AssetSpec, resolver: ArtifactComparer
) -> dict[str, dict[str, Any]]:
    """Read derivative sheets and compare their currency against the active manifest."""
    derivatives: dict[str, dict[str, Any]] = {}
    for name, derivative in derivative_table(entry).items():
        if not isinstance(derivative, dict):
            continue
        sheet = derivative.get(spec.sheet_field)
        sheet_path = sheet if isinstance(sheet, str) and sheet else ""
        stale = False
        artifact_status = ArtifactStatus.MISSING
        if sheet_path:
            comparison = resolver.compare(
                derivative_artifact_key(asset_name_comparison_key(owner_key), asset_name_comparison_key(name)),
                artifact_path=sheet_path,
            )
            stale = comparison.status is ArtifactStatus.STALE
            artifact_status = comparison.status
        derivatives[name] = {
            "description": derivative.get("description", ""),
            spec.sheet_field: sheet_path,
            "stale": stale,
            "artifact_status": artifact_status.value,
        }
    return derivatives


def list_character_derivatives_sync(
    manager: ProjectManager,
    project_name: str,
    *,
    character_name: str | None = None,
) -> dict[str, dict[str, dict[str, Any]]]:
    """Read character derivatives and their sheet currency status.

    Returns ``{canonical_character_name: {derivative_name: {description, character_sheet, stale, artifact_status}}}``.
    Raises ``KeyError`` if ``character_name`` is specified and does not exist.
    """
    spec = ASSET_SPECS["character"]
    project = manager.load_project(project_name)
    project_dir = manager.get_project_path(project_name)
    bucket = project.get(spec.bucket_key)
    if not isinstance(bucket, dict):
        bucket = {}

    if character_name is not None:
        owner_key = resolve_asset_key(bucket, character_name)
        entry = bucket.get(owner_key) if owner_key is not None else None
        if owner_key is None or not isinstance(entry, dict):
            raise KeyError(character_name)
        owners = [(owner_key, entry)]
    else:
        owners = [(name, entry) for name, entry in bucket.items() if isinstance(entry, dict)]

    resolver = active_artifact_currency_resolver(project_dir, project)
    result: dict[str, dict[str, dict[str, Any]]] = {}
    for owner_key, entry in owners:
        derivatives = derivative_status_view(entry, owner_key=owner_key, spec=spec, resolver=resolver)
        if character_name is not None or derivatives:
            result[owner_key] = derivatives
    return result


async def rename_character_derivative_service(
    manager: ProjectManager,
    project_name: str,
    character_name: str,
    old_name: str,
    new_name: str,
    *,
    change_source: ProjectChangeSource = "worker",
    session_factory: AsyncSessionFactory | None = None,
) -> tuple[str, str, str]:
    validated_new = validate_asset_name(new_name)
    project = await asyncio.to_thread(manager.load_project, project_name)
    characters = project.get("characters") or {}
    match = find_project_asset_name({"characters": characters}, character_name)
    if match is None:
        raise KeyError(character_name)
    old_key = find_derivative_name(derivative_table(characters[match.name]), asset_name_comparison_key(old_name))
    if old_key is None:
        raise AssetRenameNotFoundError(old_name)
    owner = match.name
    target = AssetTarget("character", owner, "derivative_image", old_key)

    def _sync() -> None:
        with project_change_source(change_source):
            manager.rename_asset_derivative("character", project_name, owner, old_key, validated_new)

    async with idle_asset_write(project_name, target, session_factory=session_factory):
        await run_sync_transaction(_sync)
    return owner, old_key, validated_new


async def delete_character_derivative_service(
    manager: ProjectManager,
    project_name: str,
    character_name: str,
    derivative_name: str,
    *,
    change_source: ProjectChangeSource = "worker",
    session_factory: AsyncSessionFactory | None = None,
) -> tuple[str, str]:
    """Delete a character derivative and move its media/version history into project trash."""
    deleted: list[str] = []
    before: dict[str, bytes] = {}
    resolved_owner: list[str] = []

    def _sync() -> tuple[str, str]:
        project_dir = manager.get_project_path(project_name)
        spec = ASSET_SPECS["character"]
        with project_change_source(change_source):
            bucket = manager.load_project(project_name).get(spec.bucket_key)
            owner_key = resolve_asset_key(bucket, character_name)
            if owner_key is not None:
                resolved_owner.append(owner_key)

            def _mutate(entry: dict[str, Any]) -> None:
                table = ensure_derivative_table(entry)
                key = resolve_asset_key(table, derivative_name)
                if key is None:
                    raise NotFoundError("asset_derivative_not_found", name=derivative_name)
                before.update(asset_trash.state_before(project_dir))
                del table[key]
                deleted.append(key)

            def _on_commit(_project_file: Path) -> None:
                if resolved_owner and deleted:
                    asset_trash.trash_asset_derivative(project_dir, resolved_owner[0], deleted[0], before)

            manager.update_asset_entry(
                "character",
                project_name,
                character_name,
                _mutate,
                on_commit=_on_commit,
                formal_paths=asset_trash.state_paths(project_dir),
            )
        return resolved_owner[0], deleted[0]

    target = AssetTarget("character", character_name, "derivative_image", derivative_name)
    async with idle_asset_write(project_name, target, session_factory=session_factory):
        return await run_sync_transaction(_sync)


async def list_character_derivatives_async(
    manager: ProjectManager,
    project_name: str,
    *,
    character_name: str | None = None,
) -> dict[str, dict[str, dict[str, Any]]]:
    return await asyncio.to_thread(
        list_character_derivatives_sync,
        manager,
        project_name,
        character_name=character_name,
    )
