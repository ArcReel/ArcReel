"""Global materials and independent cross-scope copies."""

import asyncio
from pathlib import Path
from typing import Any

from lib.db.base import DEFAULT_USER_ID, as_utc, utc_now
from lib.db.models.material import GlobalMaterial
from lib.db.repositories.material_repo import MaterialRepository
from lib.generation.user_events import emit_user_event
from lib.infra.async_thread import run_noninterruptible_async, run_sync_transaction
from lib.infra.content_digest import canonical_json_digest
from lib.material.formal_objects import add_reference, formal_commit, global_material_holder, release_holder
from lib.material.global_library import ensure_global_material_file, library_entry_lock
from lib.material.materials import (
    MaterialRecord,
    ReferenceUnavailable,
    append_project_material,
    from_bytes,
    get_project_material,
    install_copy,
    probe_record,
)
from lib.material.sources import prepare_target_material
from lib.material.storage import ObjectLocator
from lib.material.work_files import ensure_work_file, hold_work_file


def _record(row: GlobalMaterial) -> MaterialRecord:
    values = {field: getattr(row, field) for field in MaterialRecord.model_fields if field != "scope"}
    return MaterialRecord.model_validate(
        {**values, "scope": "global", "created_at": as_utc(row.created_at), "updated_at": as_utc(row.updated_at)}
    )


async def get_global_material(material_id: str) -> MaterialRecord:
    from lib.db import async_session_factory

    async with async_session_factory() as session:
        return _record(await MaterialRepository(session).get(material_id))


async def list_global_materials(**filters: Any) -> dict[str, Any]:
    from lib.db import async_session_factory

    async with async_session_factory() as session:
        items, total = await MaterialRepository(session).page(**filters)
        return {
            "items": [_record(row) for row in items],
            "total": total,
            "limit": filters.get("limit", 50),
            "offset": filters.get("offset", 0),
        }


async def update_global_material(
    material_id: str, *, name: str | None = None, favorite: bool | None = None
) -> MaterialRecord:
    from lib.db import async_session_factory

    async with library_entry_lock(material_id), async_session_factory() as session:
        row = await MaterialRepository(session).get(material_id)
        if name is not None:
            row.name = name.strip()
        if favorite is not None:
            row.favorite = favorite
        row.updated_at = utc_now()
        item = _record(row)
        await session.commit()
        return item


async def delete_global_material(data_root: Path, material_id: str) -> None:
    from lib.db import async_session_factory

    async def delete() -> None:
        async with library_entry_lock(material_id), async_session_factory() as session:
            row = await MaterialRepository(session).get(material_id)
            item = _record(row)
            await session.delete(row)
            await session.commit()
            emit_user_event(
                item.created_by_user_id or DEFAULT_USER_ID,
                {"entity_type": "material", "action": "material_deleted", "entity_id": item.id},
            )
            await release_holder(global_material_holder(material_id))
            await asyncio.to_thread((data_root / item.relative_path).unlink, missing_ok=True)

    await run_noninterruptible_async(delete())


async def _publish(root: Path, item: MaterialRecord, source: Path | None) -> MaterialRecord:
    from lib.db import async_session_factory

    holder = global_material_holder(item.id)
    target = root / item.relative_path
    written = False
    async with (
        library_entry_lock(item.id),
        formal_commit(holder, target=None if source and item.media_type == "image" else "local") as storage,
    ):
        try:
            if source is not None:
                await run_sync_transaction(install_copy, root, source, item)
                written = True
                locator = await run_sync_transaction(storage.store, target, item.content_digest) if storage else None
                item = item.changed(storage=locator.to_record() if locator else None)
            else:
                locator = ObjectLocator.from_strict_record(item.storage)
            if locator and not await add_reference(locator, holder, item.content_version_id):
                raise ReferenceUnavailable
            async with async_session_factory() as session:
                session.add(GlobalMaterial(**item.model_dump(exclude={"scope"})))
                await session.commit()
            emit_user_event(
                item.created_by_user_id or DEFAULT_USER_ID,
                {"entity_type": "material", "action": "material_created", "entity_id": item.id},
            )
            return item
        except BaseException:
            await release_holder(holder)
            if written:
                await asyncio.to_thread(target.unlink, missing_ok=True)
            raise


async def create_global_material_from_file(data_root: Path, source: Path, **metadata: Any) -> MaterialRecord:
    item = await probe_record("global", source, **metadata)
    return await run_noninterruptible_async(_publish(data_root, item, source))


async def create_global_material_from_bytes(
    data_root: Path, data: bytes, filename: str, **metadata: Any
) -> MaterialRecord:
    return await from_bytes(create_global_material_from_file, data_root, data, filename, **metadata)


async def adopt_global_to_project(
    data_root: Path, project_dir: Path, material_id: str, *, name: str | None = None
) -> MaterialRecord:
    async with library_entry_lock(material_id):
        source = await get_global_material(material_id)
        item = source.copy_to("project", name)
        if source.storage:
            try:
                return await append_project_material(project_dir, item, None)
            except ReferenceUnavailable:
                pass
        with hold_work_file(data_root / source.relative_path) as path:
            await ensure_global_material_file(data_root, source.relative_path)
            return await append_project_material(project_dir, item, path)


async def save_target_to_global(
    data_root: Path,
    project_dir: Path,
    resource_type: str,
    resource_id: str,
    *,
    operation_id: str,
    created_by_user_id: str,
    version: int | None = None,
    name: str | None = None,
) -> MaterialRecord:
    # Use the request, not the resolved current version: a retry may arrive after a replacement.
    key = canonical_json_digest(
        [created_by_user_id, project_dir.name, resource_type, resource_id, version, name, operation_id]
    )
    material_id = "mat_" + key[:16]
    async with library_entry_lock("save:" + material_id):
        try:
            return await get_global_material(material_id)
        except FileNotFoundError:
            pass
        async with prepare_target_material(
            project_dir,
            resource_type,
            resource_id,
            scope="global",
            version=version,
            name=name,
            material_id=material_id,
            created_by_user_id=created_by_user_id,
        ) as (item, path):
            if item.storage:
                try:
                    return await run_noninterruptible_async(_publish(data_root, item, None))
                except ReferenceUnavailable:
                    pass
            # Clean up any leftover file from a process crash before the DB commit on the same operation_id.
            await asyncio.to_thread((data_root / item.relative_path).unlink, missing_ok=True)
            return await run_noninterruptible_async(_publish(data_root, item, path))


async def promote_project_to_global(
    data_root: Path, project_dir: Path, material_id: str, *, name: str | None = None
) -> MaterialRecord:
    source = await asyncio.to_thread(get_project_material, project_dir, material_id)
    item = source.copy_to("global", name)
    if source.storage:
        try:
            return await run_noninterruptible_async(_publish(data_root, item, None))
        except ReferenceUnavailable:
            pass
    with hold_work_file(project_dir / source.relative_path) as path:
        await ensure_work_file(project_dir, source.relative_path)
        return await run_noninterruptible_async(_publish(data_root, item, path))
