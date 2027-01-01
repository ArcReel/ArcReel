"""Read-only media picker entries. Saving creates a separate owned record."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lib.artifacts.version_manager import VersionManager
from lib.infra.path_safety import safe_join
from lib.material.materials import MaterialRecord, append_project_material, probe_record
from lib.material.project_media import list_project_media
from lib.material.storage import CONTENT_DIGEST, VersionSnapshotCorruptedError
from lib.material.work_files import ensure_work_file, hold_work_file
from lib.project.asset_derivatives import DERIVATIVE_RESOURCE_TYPES
from lib.project.resource_paths import resource_of_path, resource_relative_path

_CATEGORIES = {
    "characters": "asset_sheet",
    "scenes": "asset_sheet",
    "props": "asset_sheet",
    "products": "asset_sheet",
    **dict.fromkeys(sorted(DERIVATIVE_RESOURCE_TYPES), "asset_sheet"),
    "storyboards": "storyboard",
    "end_frames": "end_frame",
    "videos": "shot_video",
    "reference_videos": "shot_video",
    "grids": "grid",
}


def list_project_sources(
    project_dir: Path,
    *,
    limit: int = 50,
    offset: int = 0,
    source_category: str | None = None,
    media_type: str | None = None,
    q: str | None = None,
    sort: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> dict[str, Any]:
    entries = list_project_media(project_dir)
    currents = {
        (entry.resource_type, entry.resource_id, entry.version)
        for entry in entries
        if entry.formal and entry.resource_type
    }
    items = []
    seen = set()
    stamps: dict[str, float] = {}
    metadata = {entry.path: entry.updated_at for entry in entries}

    def add(kind: str, key: str, version: int | None, rel: str, current: bool):
        category = _CATEGORIES.get(kind)
        media = "video" if category == "shot_video" else "image"
        if (
            not category
            or (source_category and category != source_category)
            or (media_type and media_type != media)
            or (q and q.casefold() not in key.casefold())
        ):
            return
        if rel in seen:
            return
        if since or until or sort in ("newest", "oldest", "updated"):
            recorded = metadata.get(rel)
            try:
                if isinstance(recorded, str):
                    date = datetime.fromisoformat(recorded)
                    stamp = (date if date.tzinfo else date.replace(tzinfo=UTC)).timestamp()
                else:
                    stamp = safe_join(project_dir, rel).stat().st_mtime
            except OSError, ValueError:
                stamp = 0.0
            if (since and stamp < since.timestamp()) or (until and stamp > until.timestamp()):
                return
            stamps[rel] = stamp
        seen.add(rel)
        items.append(
            {
                "read_only": True,
                "source_category": category,
                "media_type": media,
                "resource_type": kind,
                "resource_id": key,
                "name": key,
                "version": version,
                "current": current,
                "relative_path": rel,
            }
        )

    for entry in entries:
        if entry.resource_type and entry.resource_id:
            if not entry.formal and (entry.resource_type, entry.resource_id, entry.version) in currents:
                continue
            add(entry.resource_type, entry.resource_id, entry.version, entry.path, entry.formal)
        elif resource := resource_of_path(entry.path):
            add(*resource, None, entry.path, True)
    for kind in _CATEGORIES:
        pattern = resource_relative_path(kind, "*/*" if kind in DERIVATIVE_RESOURCE_TYPES else "*")
        for file in sorted(project_dir.glob(pattern)):
            rel = file.relative_to(project_dir).as_posix()
            if rel not in seen and file.is_file() and not file.is_symlink() and (resource := resource_of_path(rel)):
                add(*resource, None, rel, True)
    items.sort(
        key=lambda item: (not item["current"], item["resource_type"], item["resource_id"], -(item["version"] or 0))
    )
    if sort == "name":
        items.sort(key=lambda row: row["name"].casefold())
    elif sort:
        items.sort(key=lambda row: stamps[row["relative_path"]], reverse=sort != "oldest")
    return {"items": items[offset : offset + limit], "total": len(items), "limit": limit, "offset": offset}


async def save_target_version_as_material(
    project_dir: Path, resource_type: str, resource_id: str, *, version: int | None = None, name: str | None = None
) -> MaterialRecord:
    def resolve():
        if resource_type not in _CATEGORIES:
            raise ValueError("unknown resource")
        manager = VersionManager(project_dir)
        history = manager.get_versions(resource_type, resource_id)
        number = version if version is not None else history.get("current_version")
        for record in history.get("versions", []):
            if record["version"] == number:
                return (
                    manager.resolve_snapshot_path(project_dir, resource_type, record["file"]),
                    number,
                    record,
                )
        rel = resource_relative_path(resource_type, resource_id)
        if version is not None or resource_of_path(rel) != (resource_type, resource_id) or ".." in rel.split("/"):
            raise FileNotFoundError(resource_id)
        return safe_join(project_dir, rel), None, None

    path, number, record = await asyncio.to_thread(resolve)
    prompt = record.get("prompt") if record else None
    with hold_work_file(path):
        await ensure_work_file(project_dir, path.relative_to(project_dir).as_posix())
        item = await probe_record(
            "project",
            path,
            name=name or resource_id,
            source_kind="saved_from_target",
            source_detail={"resource_type": resource_type, "resource_id": resource_id, "version": number},
            prompt=prompt if isinstance(prompt, str) else None,
        )
        expected = record.get(CONTENT_DIGEST) if record else None
        if isinstance(expected, str) and item.content_digest != expected:
            raise VersionSnapshotCorruptedError(resource_type, resource_id, number)
        return await append_project_material(project_dir, item, path)
