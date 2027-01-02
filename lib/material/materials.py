"""Owned project materials. Unversioned image locators participate in the same journal as the index."""

import asyncio
import hashlib
import json
import math
import os
import secrets
import shutil
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Sequence
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from lib.artifacts.formal_write import formal_write_transaction, project_metadata_lock
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.bgm.library import BGM_EXTENSIONS, is_bgm_id, read_bgm_library
from lib.bgm.loudness import LoudnessMeasurementError, measure_integrated_loudness
from lib.db.base import utc_now
from lib.infra.async_thread import EventLoopBridge, run_sync_transaction
from lib.infra.content_digest import sha256_file
from lib.infra.data_root_layout import GLOBAL_MATERIALS_DIRNAME
from lib.infra.ffmpeg import ffmpeg_executable
from lib.infra.image_utils import IMAGE_FORMAT_SUFFIXES, inspect_image
from lib.infra.json_io import atomic_write_json, load_json
from lib.infra.media_probe import probe_media
from lib.infra.path_safety import safe_join
from lib.infra.project_write_journal import track_write
from lib.material.formal_objects import (
    ProjectRetiringError,
    add_reference,
    formal_commit,
    project_holder,
    project_is_retiring,
    reconcile_and_collect,
    stores_extension_remotely,
)
from lib.material.project_media import (
    collect_displaced_media,
    commit_unversioned_media_file,
    ensure_project_media_store,
    project_media_path_occupied,
)
from lib.material.storage import (
    MediaLocator,
    ObjectLocator,
    VersionSnapshotCorruptedError,
    new_content_version_id,
    normalize_media_extension,
)
from lib.project import project_trash
from lib.project.project_change_hints import emit_project_change_hint

type MediaType = Literal["image", "video", "audio"]
type SourceKind = Literal[
    "generated", "upload", "import", "saved_from_target", "adopted_from_global", "promoted_from_project", "legacy_bgm"
]
type Scope = Literal["project", "global"]
INDEX = "materials/index.json"
MEDIA_DIRS = {"image": "images", "video": "videos", "audio": "audio"}


def media_type_for(extension: str) -> MediaType:
    if stores_extension_remotely(extension):
        return "image"
    if extension == ".mp4":
        return "video"
    if extension in BGM_EXTENSIONS:
        return "audio"
    raise ValueError("unsupported media type")


def material_path(scope: Scope, media_type: MediaType, material_id: str, extension: str) -> str:
    base = "materials" if scope == "project" else GLOBAL_MATERIALS_DIRNAME
    return f"{base}/{MEDIA_DIRS[media_type]}/{material_id}{extension}"


def new_id() -> str:
    return "mat_" + secrets.token_hex(8)


class MaterialRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    id: str = Field(pattern=r"^mat_[0-9a-f]{16}$")
    scope: Scope
    media_type: MediaType
    name: str = Field(min_length=1, max_length=255)
    favorite: bool = False
    relative_path: str
    extension: str
    content_version_id: str = Field(min_length=1)
    content_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    size_bytes: int = Field(ge=0)
    storage: dict[str, Any] | None = None
    width: int | None = None
    height: int | None = None
    duration_seconds: float | None = None
    has_audio: bool | None = None
    loudness_lufs: float | None = None
    source_kind: SourceKind
    source_detail: dict[str, Any] | None = None
    prompt: str | None = None
    generation_params: dict[str, Any] | None = None
    created_by_user_id: str | None = None
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="after")
    def validate_path(self) -> Self:
        if (
            media_type_for(self.extension) != self.media_type
            or normalize_media_extension(self.extension) != self.extension
        ):
            raise ValueError("invalid material extension")
        expected = material_path(self.scope, self.media_type, self.id, self.extension)
        if self.source_kind == "legacy_bgm":
            key = (self.source_detail or {}).get("bgm_id")
            if self.scope != "project" or self.media_type != "audio" or not is_bgm_id(key):
                raise ValueError("invalid BGM material")
            expected = f"bgm/{key}{self.extension}"
        if self.relative_path != expected:
            raise ValueError("invalid material path")
        if self.storage is not None:
            if self.media_type != "image":
                raise ValueError("remote material must be an image")
            ObjectLocator.from_strict_record(self.storage)
        return self

    def locator(self) -> MediaLocator:
        return MediaLocator(
            self.relative_path,
            self.content_version_id,
            self.content_digest,
            self.extension,
            ObjectLocator.from_record(self.storage),
        )

    def changed(self, **changes: Any) -> Self:
        return self.model_validate({**self.model_dump(), **changes})

    def copy_to(self, scope: Scope, name: str | None) -> Self:
        id_ = new_id()
        now = utc_now()
        return self.changed(
            scope=scope,
            id=id_,
            name=name.strip() if name else self.name,
            favorite=False,
            content_version_id=new_content_version_id(),
            source_kind="adopted_from_global" if scope == "project" else "promoted_from_project",
            source_detail={"material_id": self.id},
            created_at=now,
            updated_at=now,
            relative_path=material_path(scope, self.media_type, id_, self.extension),
        )


class MaterialIndex(BaseModel):
    schema_version: Literal[1] = 1
    items: list[MaterialRecord]

    @model_validator(mode="after")
    def unique(self) -> Self:
        if (
            any(m.scope != "project" for m in self.items)
            or len({m.id for m in self.items}) != len(self.items)
            or len({m.relative_path for m in self.items}) != len(self.items)
        ):
            raise ValueError("invalid project material index")
        return self


_INDEX_CACHE_MAX_ENTRIES = 64
_RACY_MTIME_WINDOW_NS = 50_000_000
_INDEX_CACHE_LOCK = threading.Lock()


@dataclass(frozen=True, slots=True)
class _IndexCacheEntry:
    stamp: tuple[int, int, int, int, int]
    content_hash: bytes
    items: tuple[MaterialRecord, ...]


_INDEX_CACHE: OrderedDict[Path, _IndexCacheEntry] = OrderedDict()


def _file_stamp(st: os.stat_result) -> tuple[int, int, int, int, int]:
    return (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)


def _needs_content_verification(st: os.stat_result) -> bool:
    if st.st_mtime_ns % 1_000_000 == 0 and st.st_ctime_ns % 1_000_000 == 0:
        return True
    now_ns = time.time_ns()
    return abs(now_ns - st.st_mtime_ns) < _RACY_MTIME_WINDOW_NS or abs(now_ns - st.st_ctime_ns) < _RACY_MTIME_WINDOW_NS


def _invalidate_index_cache(path: Path) -> None:
    with _INDEX_CACHE_LOCK:
        _INDEX_CACHE.pop(path, None)


def _store_index_cache(path: Path, entry: _IndexCacheEntry) -> None:
    with _INDEX_CACHE_LOCK:
        _INDEX_CACHE[path] = entry
        _INDEX_CACHE.move_to_end(path)
        while len(_INDEX_CACHE) > _INDEX_CACHE_MAX_ENTRIES:
            _INDEX_CACHE.popitem(last=False)


def clear_index_cache() -> None:
    """Clear the bounded in-process MaterialIndex cache."""
    with _INDEX_CACHE_LOCK:
        _INDEX_CACHE.clear()


def _index_path(root: Path) -> Path:
    path = safe_join(root, INDEX)
    if path != root.resolve() / INDEX:
        raise ValueError("invalid material index path")
    return path


def read_index(root: Path) -> list[MaterialRecord]:
    path = _index_path(root)
    try:
        st = path.stat()
    except FileNotFoundError:
        _invalidate_index_cache(path)
        return []
    stamp = _file_stamp(st)
    with _INDEX_CACHE_LOCK:
        cached = _INDEX_CACHE.get(path)
        if cached is not None and cached.stamp == stamp:
            _INDEX_CACHE.move_to_end(path)
        else:
            cached = None

    if cached is not None and not _needs_content_verification(st):
        return list(cached.items)

    try:
        with path.open("rb") as handle:
            st_read = os.fstat(handle.fileno())
            raw = handle.read()
    except FileNotFoundError:
        _invalidate_index_cache(path)
        return []

    read_stamp = _file_stamp(st_read)
    content_hash = hashlib.blake2b(raw, digest_size=16).digest()
    if cached is not None and cached.stamp == read_stamp and cached.content_hash == content_hash:
        return list(cached.items)

    data = json.loads(raw.decode("utf-8"))
    items = tuple(MaterialIndex.model_validate(data).items)
    _store_index_cache(path, _IndexCacheEntry(stamp=read_stamp, content_hash=content_hash, items=items))
    return list(items)


def write_index(root: Path, items: list[MaterialRecord]) -> None:
    path = _index_path(root)
    path.parent.mkdir(exist_ok=True)
    index = MaterialIndex(items=items)
    payload = index.model_dump(mode="json")
    before_stamp: tuple[int, int, int, int, int] | None = None
    with suppress(OSError):
        before_stamp = _file_stamp(path.stat())
    _invalidate_index_cache(path)
    atomic_write_json(path, payload)
    try:
        with path.open("rb") as handle:
            st_after = os.fstat(handle.fileno())
            after_stamp = _file_stamp(st_after)
            if after_stamp == before_stamp:
                return
            content_hash = hashlib.blake2b(handle.read(), digest_size=16).digest()
    except OSError:
        return
    _store_index_cache(path, _IndexCacheEntry(stamp=after_stamp, content_hash=content_hash, items=tuple(index.items)))


def prepare_legacy_bgm(root: Path, project: dict[str, Any]) -> list[MaterialRecord] | None:
    """Preserve the stable BGM paths consumed by existing timeline revisions."""
    tracks = read_bgm_library(project)
    if not tracks:
        return None
    items = read_index(root)
    existing = {m.relative_path for m in items}
    for track in tracks.values():
        if track.file in existing:
            continue
        path = safe_join(root, track.file)
        if path != root.resolve() / track.file or not path.is_file():
            continue
        try:
            created = datetime.fromisoformat(track.uploaded_at)
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
        except ValueError:
            created = utc_now()
        items.append(
            MaterialRecord(
                id=new_id(),
                scope="project",
                media_type="audio",
                name=track.name,
                relative_path=track.file,
                extension=path.suffix,
                content_version_id=new_content_version_id(),
                content_digest=sha256_file(path),
                size_bytes=path.stat().st_size,
                duration_seconds=track.duration,
                loudness_lufs=track.integrated_lufs,
                source_kind="legacy_bgm",
                source_detail={"bgm_id": track.id},
                created_at=created,
                updated_at=created,
            )
        )
    return items if len(items) > len(existing) else None


def register_legacy_bgm(root: Path, project: dict[str, Any]) -> None:
    with project_metadata_lock(root):
        if items := prepare_legacy_bgm(root, project):
            with formal_write_transaction(root / INDEX):
                write_index(root, items)


def _items(root: Path) -> list[MaterialRecord]:
    with project_metadata_lock(root, journal=False):
        project = load_json(root / "project.json")
        if project.get("bgm"):
            register_legacy_bgm(root, project)
        return read_index(root)


def find_bgm_material(project_dir: Path, bgm_id: str) -> MaterialRecord:
    for item in _items(project_dir):
        if item.source_kind == "legacy_bgm" and (item.source_detail or {}).get("bgm_id") == bgm_id:
            return item
    raise FileNotFoundError(bgm_id)


def _find(items: list[MaterialRecord], material_id: str) -> MaterialRecord:
    for item in items:
        if item.id == material_id:
            return item
    raise FileNotFoundError(material_id)


def get_project_material(project_dir: Path, material_id: str) -> MaterialRecord:
    return _find(_items(project_dir), material_id)


def list_project_materials(
    project_dir: Path,
    *,
    limit: int = 50,
    offset: int = 0,
    media_type: str | None = None,
    source_kind: str | None = None,
    favorite: bool | None = None,
    q: str | None = None,
    sort: str = "newest",
    since: datetime | None = None,
    until: datetime | None = None,
) -> dict[str, Any]:
    items = [
        m
        for m in _items(project_dir)
        if (media_type is None or m.media_type == media_type)
        and (source_kind is None or m.source_kind == source_kind)
        and (since is None or m.created_at >= since)
        and (until is None or m.created_at <= until)
        and (favorite is None or m.favorite == favorite)
        and (not q or q.casefold() in m.name.casefold() or q.casefold() in (m.prompt or "").casefold())
    ]
    items.sort(key=lambda m: m.id)
    if sort == "name":
        items.sort(key=lambda m: m.name.casefold())
    else:
        items.sort(
            key=lambda m: (m.updated_at if sort == "updated" else m.created_at).timestamp(), reverse=sort != "oldest"
        )
    return {"items": items[offset : offset + limit], "total": len(items), "limit": limit, "offset": offset}


def _inspect(path: Path, kind: MediaType, expected_digest: str | None, source: dict[str, Any] | None) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError(path.name)
    facts: dict[str, Any] = {"size_bytes": path.stat().st_size, "content_digest": sha256_file(path)}
    if expected_digest is not None and facts["content_digest"] != expected_digest and source:
        raise VersionSnapshotCorruptedError(source["resource_type"], source["resource_id"], source["version"])
    if kind == "image":
        with path.open("rb") as stream:
            image_format, (width, height) = inspect_image(stream, formats=IMAGE_FORMAT_SUFFIXES)
        if path.suffix.lower() not in IMAGE_FORMAT_SUFFIXES[image_format]:
            raise ValueError("unsupported image")
        facts.update(width=width, height=height)
    return facts


async def probe_record(
    scope: Scope,
    path: Path,
    *,
    name: str | None = None,
    material_id: str | None = None,
    expected_digest: str | None = None,
    source_kind: SourceKind = "upload",
    source_detail: dict[str, Any] | None = None,
    prompt: str | None = None,
    generation_params: dict[str, Any] | None = None,
    created_by_user_id: str | None = None,
) -> MaterialRecord:
    ext = normalize_media_extension(path.suffix)
    kind = media_type_for(ext)
    facts = await asyncio.to_thread(_inspect, path, kind, expected_digest, source_detail)
    if kind != "image":
        probe = await probe_media(path)
        stream = probe.first_stream(kind)
        if not stream or not stream.duration_seconds:
            raise ValueError("invalid media")
        facts.update(duration_seconds=stream.duration_seconds)
        if kind == "video":
            facts.update(width=stream.width, height=stream.height, has_audio=probe.first_stream("audio") is not None)
        else:
            try:
                loudness = await measure_integrated_loudness(
                    await asyncio.to_thread(ffmpeg_executable), path, duration_seconds=stream.duration_seconds
                )
                if math.isfinite(loudness) and loudness > -70:
                    facts.update(loudness_lufs=loudness)
            except LoudnessMeasurementError:
                pass
    id_ = material_id or new_id()
    now = utc_now()
    return MaterialRecord(
        scope=scope,
        id=id_,
        media_type=kind,
        name=(name if name is not None else path.stem).strip(),
        relative_path=material_path(scope, kind, id_, ext),
        extension=ext,
        content_version_id=new_content_version_id(),
        source_kind=source_kind,
        source_detail=source_detail,
        prompt=prompt,
        generation_params=generation_params,
        created_by_user_id=created_by_user_id,
        created_at=now,
        updated_at=now,
        **facts,
    )


def install_copy(root: Path, source: Path, item: MaterialRecord) -> Path:
    """Stream large files and publish verified bytes in one rename."""
    target = safe_join(root, item.relative_path)
    if target != root.resolve() / item.relative_path or target.exists():
        raise FileExistsError(item.relative_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(dir=target.parent, prefix=".material-")
    tmp = Path(filename)
    try:
        with os.fdopen(fd, "wb") as out, source.open("rb") as src:
            shutil.copyfileobj(src, out)
            out.flush()
            os.fsync(out.fileno())
        if sha256_file(tmp) != item.content_digest:
            raise ValueError("source changed")
        if item.scope == "project":
            track_write(target)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return target


def _append(root: Path, item: MaterialRecord, source: Path | None, bridge: EventLoopBridge) -> MaterialRecord:
    store = ensure_project_media_store(root)
    with project_metadata_lock(root), formal_write_transaction(root / INDEX):
        if project_is_retiring(root):
            raise ProjectRetiringError()
        items = read_index(root)
        if project_media_path_occupied(root, item.relative_path):
            raise FileExistsError(item.relative_path)
        if source is None:
            locator = ObjectLocator.from_strict_record(item.storage)
            if not bridge.run(add_reference(locator, project_holder(root.name), item.content_version_id)):
                raise ReferenceUnavailable
            store.put_media_locator(
                item.relative_path,
                digest=item.content_digest,
                extension=item.extension,
                stored=locator,
                content_id=item.content_version_id,
            )
        else:
            if item.media_type != "image":
                source = install_copy(root, source, item)
            loc = commit_unversioned_media_file(root, item.relative_path, source, content_id=item.content_version_id)
            if loc.digest != item.content_digest:
                raise ValueError("source changed")
            item = item.changed(storage=loc.stored.to_record() if loc.stored else None)
        write_index(root, [*items, item])
    emit_project_change_hint(root.name, changed_paths=[INDEX])
    return item


class ReferenceUnavailable(Exception):
    """A source object cannot be reused on the current connection."""


async def append_project_material(root: Path, item: MaterialRecord, source: Path | None) -> MaterialRecord:
    async with (
        collect_displaced_media(),
        formal_commit(project_holder(root.name), target=None if source and item.media_type == "image" else "local"),
    ):
        try:
            return await run_sync_transaction(_append, root, item, source, EventLoopBridge.capture())
        except BaseException:
            if source is None:
                await reconcile_and_collect(root.name, root)
            raise


async def create_project_material_from_file(project_dir: Path, source: Path, **metadata: Any) -> MaterialRecord:
    return await append_project_material(project_dir, await probe_record("project", source, **metadata), source)


def update_project_material(
    project_dir: Path, material_id: str, *, name: str | None = None, favorite: bool | None = None
) -> MaterialRecord:
    root = project_dir
    with project_metadata_lock(root), formal_write_transaction(root / INDEX):
        items = _items(root)
        old = _find(items, material_id)
        item = old.changed(
            name=name.strip() if name is not None else old.name,
            favorite=old.favorite if favorite is None else favorite,
            updated_at=utc_now(),
        )
        if item.source_kind == "legacy_bgm" and name is not None:
            if len(item.name) > 80:
                raise ValueError("BGM name too long")
            project = load_json(root / "project.json")
            project["bgm"][(item.source_detail or {})["bgm_id"]]["name"] = item.name
            atomic_write_json(root / "project.json", project)
        write_index(root, [item if m.id == item.id else m for m in items])
    emit_project_change_hint(root.name, changed_paths=[INDEX, "project.json"])
    return item


async def delete_project_material(
    project_dir: Path, material_id: str, *, require_unreferenced: bool = False, session_factory: Any = None
) -> project_trash.TrashRecord:
    from lib.generation.generation_admission import admission_file_lock

    def delete():
        root = project_dir
        with project_metadata_lock(root), formal_write_transaction(root / INDEX):
            items = _items(root)
            item = _find(items, material_id)
            rel = item.relative_path
            path = safe_join(root, rel)
            if path != root.resolve() / rel:
                raise ValueError("invalid material path")
            if require_unreferenced:
                from lib.infra.api_errors import ConflictError
                from lib.project.reference_index import scan_material_references

                refs = scan_material_references(root, item)
                if refs["active_usages"] or refs["current_timelines"]:
                    raise ConflictError("file_view_delete_not_allowed", path=rel)
            obj: dict[str, Any] = {"kind": "project_material", "material": item.model_dump(mode="json")}
            if item.source_kind == "legacy_bgm":
                project = load_json(root / "project.json")
                key = (item.source_detail or {})["bgm_id"]
                from lib.artifacts.manifest_storage import ProjectArtifactManifestAdapter
                from lib.bgm.library import bgm_key

                obj["bgm"] = project["bgm"].pop(key)
                ProjectArtifactManifestAdapter(root).delete_entry(bgm_key(key))
                atomic_write_json(root / "project.json", project)
            loc = SQLiteHistory(root).delete_media_locator(rel)
            if item.storage and loc is None:
                loc = item.locator()
            record = project_trash.record_deletion(
                root, obj, [rel] if path.is_file() else [], media_locators=[loc] if loc else []
            )
            write_index(root, [m for m in items if m.id != item.id])
            return record

    async with admission_file_lock("material", project_dir.name, material_id):
        if require_unreferenced:
            from lib.infra.api_errors import ConflictError
            from lib.project.reference_index import find_active_tasks_referencing_material

            current = await asyncio.to_thread(get_project_material, project_dir, material_id)
            if await find_active_tasks_referencing_material(project_dir.name, current, session_factory=session_factory):
                raise ConflictError("file_view_delete_not_allowed", path=current.relative_path)
        record = await run_sync_transaction(delete)
    await reconcile_and_collect(project_dir.name, project_dir)
    emit_project_change_hint(project_dir.name, changed_paths=[INDEX, "project.json"])
    return record


async def delete_project_materials_batch(
    project_dir: Path,
    material_ids: Sequence[str],
) -> dict[str, list[str]]:
    from lib.generation.generation_admission import admission_file_lock

    unique_ids = list(dict.fromkeys(material_ids))
    if not unique_ids:
        return {"deleted": [], "missing": [], "trash_ids": []}

    def delete_batch() -> tuple[list[str], list[str], list[str]]:
        root = project_dir
        with project_metadata_lock(root):
            items = _items(root)
            by_id = {item.id: item for item in items}
            targets: list[MaterialRecord] = []
            missing: list[str] = []
            for mid in unique_ids:
                item = by_id.get(mid)
                if item is None:
                    missing.append(mid)
                else:
                    targets.append(item)
            if not targets:
                return [], missing, []

            resolved_root = root.resolve()
            has_legacy_bgm = any(item.source_kind == "legacy_bgm" for item in targets)
            tx_paths = [root / INDEX]
            if has_legacy_bgm:
                tx_paths.extend([root / "project.json", root / ".arcreel_artifacts.json"])

            with formal_write_transaction(*tx_paths):
                project: dict[str, Any] | None = load_json(root / "project.json") if has_legacy_bgm else None
                manifest = None
                bgm_key_fn = None
                if has_legacy_bgm:
                    from lib.artifacts.manifest_storage import ProjectArtifactManifestAdapter
                    from lib.bgm.library import bgm_key

                    manifest = ProjectArtifactManifestAdapter(root)
                    bgm_key_fn = bgm_key

                history = SQLiteHistory(root)
                records: list[project_trash.TrashRecord] = []
                deleted_ids: list[str] = []
                deleted_set: set[str] = set()
                last_idx = len(targets) - 1
                try:
                    for idx, item in enumerate(targets):
                        rel = item.relative_path
                        path = safe_join(root, rel)
                        if path != resolved_root / rel:
                            raise ValueError("invalid material path")
                        obj: dict[str, Any] = {"kind": "project_material", "material": item.model_dump(mode="json")}
                        if item.source_kind == "legacy_bgm":
                            assert project is not None
                            assert manifest is not None
                            assert bgm_key_fn is not None
                            key = (item.source_detail or {})["bgm_id"]
                            obj["bgm"] = project["bgm"].pop(key)
                            manifest.delete_entry(bgm_key_fn(key))
                        loc = history.delete_media_locator(rel)
                        if item.storage and loc is None:
                            loc = item.locator()
                        record = project_trash.record_deletion(
                            root,
                            obj,
                            [rel] if path.is_file() else [],
                            media_locators=[loc] if loc else [],
                            notify=idx == last_idx,
                        )
                        records.append(record)
                        deleted_ids.append(item.id)
                        deleted_set.add(item.id)
                    if has_legacy_bgm and project is not None:
                        atomic_write_json(root / "project.json", project)
                    write_index(root, [m for m in items if m.id not in deleted_set])
                except BaseException:
                    _invalidate_index_cache(_index_path(root))
                    for record in reversed(records):
                        with suppress(Exception):
                            project_trash.withdraw(root, record.id)
                    raise
                return deleted_ids, missing, [record.id for record in records]

    async with AsyncExitStack() as locks:
        for mid in sorted(unique_ids):
            await locks.enter_async_context(admission_file_lock("material", project_dir.name, mid))
        deleted, missing, trash_ids = await run_sync_transaction(delete_batch)

    if deleted:
        await reconcile_and_collect(project_dir.name, project_dir)
        emit_project_change_hint(project_dir.name, changed_paths=[INDEX, "project.json"])
    return {"deleted": deleted, "missing": missing, "trash_ids": trash_ids}
