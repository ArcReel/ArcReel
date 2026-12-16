"""环境素材按项目复用；写入不修改分镜或草稿，应用选择仍走草稿修订检查。"""

import asyncio
import tempfile
from pathlib import Path

from pydantic import BaseModel

from lib.director.imports import MAX_BYTES, PREFIX, is_import, preflight
from lib.director.store import managed_path
from lib.infra.api_errors import ApiError, ConflictError, NotFoundError, UnprocessableError
from lib.infra.async_thread import run_sync_transaction
from lib.infra.content_digest import sha256_file
from lib.material.formal_objects import ObjectContentStorage, formal_commit, stores_extension_remotely
from lib.material.project_media import (
    commit_unversioned_media_bytes,
    get_unversioned_media_locator,
    list_unversioned_media_locators,
)
from lib.material.storage import ObjectLocator
from lib.material.work_files import ensure_work_file, hold_work_file
from lib.project.resource_paths import resource_of_path
from server.services.director.scenes import Shot, require_enabled


class Catalog(BaseModel):
    binding_token: str
    files: list[str]
    scenes: list[str]


def _scenes(project: dict) -> dict[str, str]:
    result = {}
    for name, asset in (project.get("scenes") or {}).items():
        relative = asset.get("scene_sheet") if isinstance(asset, dict) else None
        if isinstance(relative, str) and "\\" not in relative and "\x00" not in relative:
            resource = resource_of_path(relative)
            if resource and resource[0] == "scenes":
                result[name] = relative
    return result


def catalog(shot: Shot) -> Catalog:
    require_enabled()
    with shot.open() as bound:
        root = bound.store.root
        # 可移植归档不依赖原项目的本地 SQLite 定位表。缓存被清理的图片则从远端定位补齐。
        directory = managed_path(root, PREFIX)
        files = {f.name for f in directory.glob("*") if is_import(f.name) and not f.is_symlink() and f.is_file()}
        for locator in list_unversioned_media_locators(root, remote_only=True, prefix=PREFIX):
            file = locator.path.removeprefix(PREFIX)
            if is_import(file) and locator.digest == file[:64]:
                files.add(file)
        return Catalog(binding_token=bound.token, files=sorted(files), scenes=sorted(_scenes(bound.project)))


def _location(shot: Shot, token: str | None = None, scene: str | None = None) -> tuple[Path, str | None]:
    with shot.open(require_binding=True) as bound:
        if token is not None and bound.token != token:
            raise ConflictError("director_conflict")
        source = _scenes(bound.project).get(scene) if scene is not None else None
        if scene is not None and source is None:
            raise NotFoundError("director_snapshot_invalid")
        return bound.store.root, source


def _load(root: Path, relative: str) -> bytes:
    path = managed_path(root, relative)
    if not path.is_file():
        raise NotFoundError("director_snapshot_invalid")
    with path.open("rb") as stream:
        return stream.read(MAX_BYTES + 1)


async def _fetch(root: Path, relative: str) -> bytes:
    path = await asyncio.to_thread(managed_path, root, relative)
    with hold_work_file(path):
        await ensure_work_file(root, relative)
        return await asyncio.to_thread(_load, root, relative)


async def read(shot: Shot, file: str) -> bytes:
    require_enabled()
    if not is_import(file):
        raise NotFoundError("director_snapshot_invalid")
    root, _ = await asyncio.to_thread(_location, shot)
    data = await _fetch(root, PREFIX + file)
    if await asyncio.to_thread(preflight, data) != file:
        raise ConflictError("director_snapshot_invalid")
    return data


def _stage(storage: ObjectContentStorage, root: Path, file: str, data: bytes) -> ObjectLocator | None:
    with tempfile.TemporaryDirectory(prefix="arcreel-set-") as folder:
        path = Path(folder) / file
        path.write_bytes(data)
        return storage.persist_unversioned(root, path, PREFIX + file).stored


def _commit(
    shot: Shot, token: str, file: str, data: bytes, stored: ObjectLocator | None, scene: str | None, source: str | None
) -> str:
    with shot.open(write=True) as bound:
        require_enabled()
        root = bound.store.root
        if bound.token != token:
            raise ConflictError("director_conflict")
        if (
            scene is not None
            and source is not None
            and (_scenes(bound.project).get(scene) != source or sha256_file(managed_path(root, source)) != file[:64])
        ):
            raise ConflictError("director_conflict")
        relative = PREFIX + file
        path = managed_path(root, relative)
        locator = get_unversioned_media_locator(root, relative)
        digest = file[:64]
        if path.exists() and (not path.is_file() or sha256_file(path) != digest):
            raise ConflictError("director_snapshot_invalid")
        if locator:
            if locator.digest != digest:
                raise ConflictError("director_snapshot_invalid")
            if locator.stored or path.is_file():
                return file
        commit_unversioned_media_bytes(root, relative, data, retain_stored=stored, retain_digest=digest)
        return file


async def publish(shot: Shot, token: str, *, data: bytes | None = None, scene: str | None = None) -> str:
    require_enabled()
    if (data is None) == (scene is None):
        raise UnprocessableError("request_invalid")
    root, source = await asyncio.to_thread(_location, shot, token, scene)
    try:
        if source is not None:
            data = await _fetch(root, source)
        if data is None:
            raise UnprocessableError("request_invalid")
        file = await asyncio.to_thread(preflight, data)
        if source and file.endswith(".glb"):
            raise UnprocessableError("request_invalid")
        async with formal_commit(shot.project_name) as storage:
            stored = None
            if storage and stores_extension_remotely(Path(file).suffix):
                stored = await run_sync_transaction(_stage, storage, root, file, data)
            return await run_sync_transaction(_commit, shot, token, file, data, stored, scene, source)
    except OSError as exc:
        raise ApiError("director_write_failed", status_code=500) from exc
