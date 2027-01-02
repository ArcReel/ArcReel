"""本地全局资产库服务：查询、从项目保存到全局库、从全局库应用到项目。

严格限定为本地跨项目复用（数据库 ``Asset`` / ``AssetDerivative`` 与本地全局资产池 / 已配置对象存储）：
绝不发起或隐含任何供应商素材库上传请求。
HTTP 路由（``server/routers/assets/assets.py``）与 Agent MCP 工具
（``server/agent_toolset/global_asset_library.py``）共用本模块的唯一实现。
"""

import asyncio
import contextlib
import logging
import os
import shutil
import tempfile
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from lib.artifacts.artifact_activation import register_artifact_entries_atomically, resolve_current_artifact_target
from lib.artifacts.artifact_manifest import ArtifactKey
from lib.artifacts.version_manager import MANUAL_UPLOAD_VERSION_SOURCE, InstalledVersionCommit, VersionManager
from lib.asset_library.links import LinkHolder, copy_usable_links, delete_holder_links
from lib.db.engine import AsyncSessionFactory
from lib.db.models.asset import Asset, AssetDerivative, AssetView
from lib.db.models.asset_library import ProviderAssetLink
from lib.db.repositories.asset_repo import AssetRepository
from lib.generation.asset_admission import (
    AssetResourceBusy,
    AssetTarget,
    asset_admission_locks,
    check_asset_write,
    idle_asset_write,
)
from lib.infra.async_thread import EventLoopBridge, run_noninterruptible_async, run_sync_transaction
from lib.material.formal_objects import ObjectHolder, asset_library_holder, formal_commit
from lib.material.global_library import (
    NO_IMAGE_COLUMNS,
    GlobalImage,
    GlobalImageWriter,
    ensure_global_image,
    forget_global_images,
    global_image_commit,
    library_entry_lock,
    library_holder,
)
from lib.material.storage import CONTENT_DIGEST, CONTENT_VERSION_ID
from lib.material.work_files import MaterialFetchFailedError, ensure_work_file, hold_work_file
from lib.project.asset_derivatives import (
    derivative_artifact_id,
    derivative_artifact_key,
    derivative_resource_type,
    derivative_sheet_relative_path,
    derivative_table,
    find_derivative_name,
)
from lib.project.asset_types import (
    ASSET_SPECS,
    BUCKET_KEY,
    DERIVATIVES_FIELD,
    GLOBAL_LIBRARY_ASSET_TYPES,
    SHEET_KEY,
    ProjectAssetNameConflictError,
    find_project_asset_name,
    resolve_asset_key,
    validate_asset_name,
)
from lib.project.asset_views import VIEWS_FIELD, AssetViewTarget, view_targets
from lib.project.project_change_hints import ProjectChangeSource, project_change_source
from lib.project.project_manager import ProjectManager
from server.services.project.project_titles import project_titles

logger = logging.getLogger(__name__)


class GlobalAssetInvalidError(ValueError):
    """全局资产库参数校验错误。"""

    def __init__(self, code: str, message: str, *, asset_name: str | None = None):
        super().__init__(message)
        self.code = code
        self.asset_name = asset_name


class GlobalAssetNotFoundError(LookupError):
    """来源项目、目标项目或来源资产不存在。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class GlobalAssetLoadProjectError(RuntimeError):
    """读取项目数据失败（非项目不存在）。"""


class GlobalAssetConflictError(RuntimeError):
    """全局资产库同名冲突或覆盖目标已变化。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        existing: dict[str, Any] | None = None,
        asset_name: str | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.existing = existing
        self.asset_name = asset_name


def serialize_global_asset(
    asset: Asset,
    derivatives: Sequence[AssetDerivative] = (),
    views: Sequence[AssetView] = (),
    *,
    include_source_title: bool = False,
    source_project_title: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": asset.id,
        "type": asset.type,
        "name": asset.name,
        "description": asset.description,
        "voice_style": asset.voice_style,
        "image_path": asset.image_path,
        "audio_path": asset.audio_path,
        "source_project": asset.source_project,
    }
    if include_source_title:
        payload["source_project_title"] = source_project_title
    payload["updated_at"] = asset.updated_at.isoformat() if asset.updated_at else None
    by_look: dict[str, dict[str, str]] = {}
    for view in views:
        by_look.setdefault(view.derivative_name, {})[view.slot] = view.image_path
    if "" in by_look:
        payload[VIEWS_FIELD] = by_look[""]
    payload["derivatives"] = [
        {
            "name": d.name,
            "description": d.description,
            "image_path": d.image_path,
            **({VIEWS_FIELD: by_look[d.name]} if d.name in by_look else {}),
        }
        for d in derivatives
    ]
    return payload


async def _serialize_one(
    repo: AssetRepository,
    asset: Asset,
    *,
    project_manager: ProjectManager | None = None,
    include_source_title: bool = False,
) -> dict[str, Any]:
    derivatives = await repo.list_derivatives(asset.id)
    title: str | None = None
    if include_source_title and asset.source_project and project_manager is not None:
        titles = await asyncio.to_thread(project_titles, project_manager, [asset.source_project], fallback_to_name=True)
        title = titles.get(asset.source_project)
    return serialize_global_asset(
        asset,
        derivatives,
        await repo.list_views(asset.id),
        include_source_title=include_source_title,
        source_project_title=title,
    )


def _link_holder(image: GlobalImage | None, holder: str, resource_type: str, resource_id: str) -> LinkHolder | None:
    if image is None or image.content_id is None or image.digest is None:
        return None
    return LinkHolder(
        project_name=holder,
        content_version_id=image.content_id,
        content_digest=image.digest,
        resource_type=resource_type,
        resource_id=resource_id,
        version=0,
        locator_path=image.path,
    )


def _content_ids(images: Iterable[GlobalImage | None]) -> list[str]:
    return [image.content_id for image in images if image is not None and image.content_id]


def _row_images(
    asset: Asset, derivatives: Iterable[AssetDerivative], views: Iterable[AssetView]
) -> list[GlobalImage | None]:
    return [GlobalImage.of(asset), *(GlobalImage.of(d) for d in derivatives), *(GlobalImage.of(v) for v in views)]


async def _forget_after_commit(
    holder: ObjectHolder,
    images: Iterable[GlobalImage | None],
    *,
    session_factory: AsyncSessionFactory | None = None,
) -> None:
    try:
        await forget_global_images(holder, images, session_factory=session_factory)
    except Exception:
        logger.warning("撤下全局资产库条目的对象引用失败 holder=%s", holder, exc_info=True)


async def _discard(writer: GlobalImageWriter) -> None:
    await run_noninterruptible_async(writer.discard())


def _project_file_if_present(project_dir: Path, rel_path: str) -> Path | None:
    if not rel_path:
        return None
    try:
        ProjectManager._safe_subpath(project_dir, rel_path)
    except ValueError, FileNotFoundError:
        return None
    candidate = project_dir / rel_path
    return candidate if candidate.is_file() else None


def _content_id_from_record(record: dict[str, Any] | None) -> str | None:
    if record:
        content_version_id, digest = record.get(CONTENT_VERSION_ID), record.get(CONTENT_DIGEST)
        if isinstance(content_version_id, str) and isinstance(digest, str):
            return content_version_id
    return None


@dataclass(frozen=True)
class _Source:
    path: Path | None
    content_version_id: str | None


def _declared_views(kind: str, owner: str, resource: dict[str, Any]) -> Iterable[AssetViewTarget]:
    if not ASSET_SPECS[kind].view_slots:
        return
    for look, row in [(None, resource), *derivative_table(resource).items()]:
        views = row.get(VIEWS_FIELD) if isinstance(row, dict) else None
        if isinstance(views, dict):
            for target in view_targets(kind, owner, look):
                if views.get(target.view_slot) == target.path:
                    yield target


type _LocatedSources = tuple[
    _Source, list[tuple[str, str, _Source]], Path | None, list[tuple[AssetViewTarget, _Source]]
]


def _locate_sources(
    source_project_dir: Path,
    resource_type: str,
    resource_key: str,
    resource: dict[str, Any],
) -> _LocatedSources:
    sheet_key = SHEET_KEY[resource_type]
    bucket_key = BUCKET_KEY[resource_type]
    needed_keys: list[tuple[str, str]] = []

    def _resolve_path(rel: object, version_type: str, version_id: str) -> tuple[Path | None, str, str]:
        if not isinstance(rel, str):
            return None, version_type, version_id
        path = _project_file_if_present(source_project_dir, rel)
        if path is not None:
            needed_keys.append((version_type, version_id))
        return path, version_type, version_id

    sheet_spec = _resolve_path(resource.get(sheet_key) or "", bucket_key, resource_key)

    derivative_specs: list[tuple[str, str, tuple[Path | None, str, str]]] = []
    if ASSET_SPECS[resource_type].supports_derivatives:
        for raw_name, raw_derivative in derivative_table(resource).items():
            if not isinstance(raw_derivative, dict):
                continue
            try:
                derivative_name = validate_asset_name(raw_name)
            except ValueError:
                logger.warning("save_asset_to_global_library: skip derivative with unsafe name: %r", raw_name)
                continue
            raw_description = raw_derivative.get("description")
            derivative_specs.append(
                (
                    derivative_name,
                    raw_description if isinstance(raw_description, str) else "",
                    _resolve_path(
                        raw_derivative.get(sheet_key),
                        derivative_resource_type(resource_type),
                        derivative_artifact_id(resource_key, raw_name),
                    ),
                )
            )

    audio_rel = resource.get("reference_audio") or "" if resource_type == "character" else ""
    source_audio_path: Path | None = None
    if audio_rel:
        candidate = _project_file_if_present(source_project_dir, audio_rel)
        audio_refs_dir = source_project_dir / "characters" / "refs_audio"
        if candidate is not None and os.path.realpath(candidate.parent) == os.path.realpath(audio_refs_dir):
            source_audio_path = candidate

    view_specs = [
        (v, _resolve_path(v.path, v.resource_type, v.resource_id))
        for v in _declared_views(resource_type, resource_key, resource)
    ]

    current_records = VersionManager(source_project_dir).get_current_records_bulk(needed_keys) if needed_keys else {}

    def _build_source(spec: tuple[Path | None, str, str]) -> _Source:
        path, version_type, version_id = spec
        if path is None:
            return _Source(None, None)
        return _Source(path, _content_id_from_record(current_records.get((version_type, version_id))))

    sheet = _build_source(sheet_spec)
    derivative_sources = [
        (derivative_name, derivative_description, _build_source(spec))
        for derivative_name, derivative_description, spec in derivative_specs
    ]
    views = [(v, _build_source(spec)) for v, spec in view_specs]
    return sheet, derivative_sources, source_audio_path, views


async def _copy_into_global_pool(
    project_manager: ProjectManager,
    source: Path,
    asset_type: str,
    default_ext: str,
    *,
    written: list[str],
) -> str:
    ext = source.suffix.lower() or default_ext

    def _copy() -> str:
        target = project_manager.get_global_assets_root() / asset_type / f"{uuid.uuid4().hex}{ext}"
        rel_path = target.relative_to(project_manager.data_root).as_posix()
        written.append(rel_path)
        shutil.copyfile(source, target)
        return rel_path

    return await run_sync_transaction(_copy)


async def delete_global_asset_files(project_manager: ProjectManager, rel_paths: Iterable[str]) -> None:
    paths = list(rel_paths)
    if not paths:
        return

    def _delete_all() -> None:
        for rel_path in paths:
            path = project_manager.data_root / rel_path
            try:
                path.unlink()
            except FileNotFoundError:
                continue
            except OSError:
                logger.warning("delete global asset file failed: %s", rel_path)

    await run_sync_transaction(_delete_all)


async def _copy_links(
    session: AsyncSession,
    project_name: str,
    source: _Source,
    image: tuple[str, GlobalImage | None],
    resource_type: str,
    resource_id: str,
) -> None:
    """仅复制本地数据库已有的可用关联记录，不调用供应商接口或上传素材。"""
    holder, saved = image
    target = _link_holder(saved, holder, resource_type, resource_id)
    if source.content_version_id is None or target is None:
        return
    await copy_usable_links(
        session, source_project=project_name, source_content_version_id=source.content_version_id, target=target
    )


async def list_global_assets_service(
    session_factory: AsyncSessionFactory,
    *,
    asset_type: str | None = None,
    query: str | None = None,
    limit: int = 50,
    offset: int = 0,
    project_manager: ProjectManager | None = None,
    include_source_title: bool = False,
) -> dict[str, Any]:
    if asset_type is not None and asset_type not in GLOBAL_LIBRARY_ASSET_TYPES:
        raise GlobalAssetInvalidError("asset_invalid_type", f"不支持的全局资产类型: {asset_type}")
    async with session_factory() as session:
        repo = AssetRepository(session)
        items = await repo.list(type=asset_type, q=query, limit=limit, offset=offset)
        by_asset = await repo.list_derivatives_by_asset_ids([a.id for a in items])
        views = await repo.views_by_asset([a.id for a in items])
        matched = await repo.count_by_type(q=query)
    counts = {kind: matched.get(kind, 0) for kind in sorted(GLOBAL_LIBRARY_ASSET_TYPES)}
    titles: dict[str, str] = {}
    if include_source_title and project_manager is not None:
        titles = await asyncio.to_thread(
            project_titles, project_manager, (a.source_project for a in items), fallback_to_name=True
        )
    return {
        "items": [
            serialize_global_asset(
                a,
                by_asset.get(a.id, ()),
                views.get(a.id, ()),
                include_source_title=include_source_title,
                source_project_title=titles.get(a.source_project) if a.source_project else None,
            )
            for a in items
        ],
        "total": matched.get(asset_type, 0) if asset_type else sum(counts.values()),
        "counts": counts,
    }


async def save_project_asset_to_global_library_service(
    project_manager: ProjectManager,
    session_factory: AsyncSessionFactory,
    *,
    project_name: str,
    resource_type: str,
    resource_id: str,
    override_name: str | None = None,
    overwrite: bool = False,
    overwrite_asset_id: str | None = None,
    include_source_title: bool = False,
) -> dict[str, Any]:
    if resource_type not in GLOBAL_LIBRARY_ASSET_TYPES:
        raise GlobalAssetInvalidError("asset_invalid_type", f"不支持的全局资产类型: {resource_type}")

    target = AssetTarget(resource_type, resource_id, "image")
    async with idle_asset_write(project_name, target, session_factory=session_factory):
        try:
            project = await asyncio.to_thread(project_manager.load_project, project_name)
        except FileNotFoundError as exc:
            raise GlobalAssetNotFoundError("project_not_found", f"项目 '{project_name}' 不存在") from exc
        except Exception as exc:
            logger.exception("Failed to load project '%s' for save_to_global_library", project_name)
            raise GlobalAssetLoadProjectError(f"加载项目 '{project_name}' 失败") from exc

        bucket_key = BUCKET_KEY[resource_type]
        bucket = project.get(bucket_key) or {}
        resource_key = resolve_asset_key(bucket, resource_id)
        resource = bucket.get(resource_key) if resource_key is not None else None
        if resource_key is None or not isinstance(resource, dict):
            raise GlobalAssetNotFoundError(
                "asset_not_found",
                f"项目 '{project_name}' 中不存在 {resource_type}/{resource_id}",
            )

        candidate_name = resource_key if override_name is None else override_name
        try:
            asset_name = validate_asset_name(candidate_name)
        except ValueError as exc:
            raise GlobalAssetInvalidError(
                "asset_invalid_name", f"资产名不合法: {exc}", asset_name=candidate_name
            ) from exc

        sheet_key = SHEET_KEY[resource_type]
        source_rels = [
            resource.get(sheet_key),
            *(v.path for v in _declared_views(resource_type, resource_key, resource)),
        ]
        if ASSET_SPECS[resource_type].supports_derivatives:
            source_rels.extend(
                raw.get(sheet_key) for raw in derivative_table(resource).values() if isinstance(raw, dict)
            )
        source_project_dir = await asyncio.to_thread(project_manager.get_project_path, project_name)
        with contextlib.ExitStack() as holds:
            for rel in source_rels:
                if isinstance(rel, str) and rel:
                    holds.enter_context(hold_work_file(source_project_dir / rel))
                    await ensure_work_file(source_project_dir, rel, session_factory=session_factory)
            located = await asyncio.to_thread(
                _locate_sources, source_project_dir, resource_type, resource_key, resource
            )

            locked_id = overwrite_asset_id if overwrite else None
            for _ in range(3):
                lock = library_entry_lock(locked_id) if locked_id is not None else contextlib.nullcontext()
                async with lock:
                    try:
                        return await _write_from_project(
                            project_manager=project_manager,
                            session_factory=session_factory,
                            project_name=project_name,
                            resource_type=resource_type,
                            resource=resource,
                            located=located,
                            asset_name=asset_name,
                            overwrite=overwrite,
                            overwrite_asset_id=overwrite_asset_id,
                            locked_id=locked_id,
                            include_source_title=include_source_title,
                        )
                    except _LockExistingEntry as retry:
                        locked_id = retry.asset_id
            raise GlobalAssetConflictError(
                "asset_overwrite_target_changed",
                f"本地全局资产库覆盖目标「{asset_name}」已变化，请重新查询后确认",
                asset_name=asset_name,
            )


class _LockExistingEntry(Exception):
    def __init__(self, asset_id: str) -> None:
        super().__init__(asset_id)
        self.asset_id = asset_id


async def _write_from_project(
    *,
    project_manager: ProjectManager,
    session_factory: AsyncSessionFactory,
    project_name: str,
    resource_type: str,
    resource: dict[str, Any],
    located: _LocatedSources,
    asset_name: str,
    overwrite: bool,
    overwrite_asset_id: str | None,
    locked_id: str | None,
    include_source_title: bool,
) -> dict[str, Any]:
    sheet_source, derivative_sources, source_audio_path, view_sources = located
    description = str(resource.get("description") or "")
    voice_style = str(resource.get("voice_style") or "") if resource_type == "character" else ""

    async with session_factory() as session:
        repo = AssetRepository(session)
        existing = await repo.get_by_type_name(resource_type, asset_name)
        stale_views = await repo.list_views(existing.id) if existing else []
        stale_derivatives = await repo.list_derivatives(existing.id) if existing is not None else []
    if existing is not None and not overwrite:
        raise GlobalAssetConflictError(
            "asset_already_exists",
            f"本地全局资产库中已存在同名 {resource_type}「{asset_name}」；如需覆盖请传 overwrite=true",
            existing=serialize_global_asset(
                existing, stale_derivatives, stale_views, include_source_title=include_source_title
            ),
            asset_name=asset_name,
        )
    if overwrite and overwrite_asset_id is not None and (existing is None or existing.id != overwrite_asset_id):
        raise GlobalAssetConflictError(
            "asset_overwrite_target_changed",
            f"本地全局资产库覆盖目标「{asset_name}」已变化，请重新查询后确认",
            existing=(
                serialize_global_asset(
                    existing, stale_derivatives, stale_views, include_source_title=include_source_title
                )
                if existing is not None
                else None
            ),
            asset_name=asset_name,
        )

    if existing is not None and existing.id != locked_id:
        raise _LockExistingEntry(existing.id)

    has_images = (
        bool(view_sources)
        or sheet_source.path is not None
        or any(src.path is not None for _n, _d, src in derivative_sources)
    )
    data_root = project_manager.data_root
    asset_id = existing.id if existing is not None else str(uuid.uuid4())
    holder = library_holder(asset_id)
    bucket_key = BUCKET_KEY[resource_type]

    stale_images = _row_images(existing, stale_derivatives, stale_views) if existing is not None else []
    committed = False
    async with global_image_commit(
        data_root, asset_library_holder(asset_id), saves_images=has_images, session_factory=session_factory
    ) as writer:
        try:
            sheet_image = (
                await run_sync_transaction(writer.save, sheet_source.path, resource_type, ".png")
                if sheet_source.path is not None
                else None
            )
            new_audio_path: str | None = None
            if source_audio_path is not None:
                new_audio_path = await _copy_into_global_pool(
                    project_manager,
                    source_audio_path,
                    resource_type,
                    ".wav",
                    written=writer.written,
                )

            derivative_rows: list[tuple[str, str, str | None]] = []
            derivative_fields: dict[str, dict[str, Any]] = {}
            derivative_images: list[tuple[str, _Source, GlobalImage]] = []
            for derivative_name, derivative_description, derivative_source in derivative_sources:
                derivative_image: GlobalImage | None = None
                if derivative_source.path is not None:
                    derivative_image = await run_sync_transaction(
                        writer.save, derivative_source.path, resource_type, ".png"
                    )
                    derivative_images.append((derivative_name, derivative_source, derivative_image))
                columns = derivative_image.columns() if derivative_image else dict(NO_IMAGE_COLUMNS)
                derivative_rows.append((derivative_name, derivative_description, columns.pop("image_path")))
                derivative_fields[derivative_name] = columns
            view_images = []
            for view, source in view_sources:
                if source.path is not None:
                    image = await run_sync_transaction(writer.save, source.path, resource_type, ".png")
                    view_images.append((view, source, image))
            await writer.hold()

            try:
                async with session_factory() as session:
                    repo = AssetRepository(session)
                    image_columns = sheet_image.columns() if sheet_image else NO_IMAGE_COLUMNS
                    if existing is not None:
                        await delete_holder_links(
                            session,
                            project_name=library_holder(asset_id),
                            content_version_ids=_content_ids(stale_images),
                        )
                        asset_row = await repo.update(
                            existing.id,
                            description=description,
                            voice_style=voice_style,
                            audio_path=new_audio_path,
                            source_project=project_name,
                            **image_columns,
                        )
                    else:
                        asset_row = await repo.create(
                            asset_id=asset_id,
                            type=resource_type,
                            name=asset_name,
                            description=description,
                            voice_style=voice_style,
                            audio_path=new_audio_path,
                            source_project=project_name,
                            **image_columns,
                        )
                    await repo.replace_derivatives(asset_row.id, derivative_rows, derivative_fields)
                    await repo.replace_views(
                        asset_row.id,
                        [(v.derivative_key or "", v.view_slot, img.columns()) for v, _, img in view_images],
                    )
                    for v, src, img in view_images:
                        library_view = AssetViewTarget(resource_type, asset_row.id, v.derivative_key, v.view_slot)
                        await _copy_links(
                            session, project_name, src, (holder, img), v.resource_type, library_view.resource_id
                        )
                    await _copy_links(
                        session, project_name, sheet_source, (holder, sheet_image), bucket_key, asset_row.id
                    )
                    for derivative_name, derivative_source, derivative_image in derivative_images:
                        await _copy_links(
                            session,
                            project_name,
                            derivative_source,
                            (holder, derivative_image),
                            derivative_resource_type(resource_type),
                            derivative_artifact_id(asset_row.id, derivative_name),
                        )
                    await writer.commit(session)
                    committed = True
                    await session.refresh(asset_row)
                    payload = await _serialize_one(
                        repo,
                        asset_row,
                        project_manager=project_manager,
                        include_source_title=include_source_title,
                    )
            except IntegrityError as exc:
                if committed:
                    raise
                if existing is None:
                    async with session_factory() as session:
                        repo = AssetRepository(session)
                        concurrent = await repo.get_by_type_name(resource_type, asset_name)
                        if concurrent is not None:
                            if overwrite and overwrite_asset_id is None:
                                raise _LockExistingEntry(concurrent.id) from exc
                            raise GlobalAssetConflictError(
                                "asset_already_exists",
                                f"本地全局资产库中已存在同名 {resource_type}「{asset_name}」",
                                existing=await _serialize_one(
                                    repo,
                                    concurrent,
                                    project_manager=project_manager,
                                    include_source_title=include_source_title,
                                ),
                                asset_name=asset_name,
                            ) from exc
                raise GlobalAssetConflictError(
                    "asset_already_exists",
                    f"本地全局资产库中已存在同名 {resource_type}「{asset_name}」",
                    asset_name=asset_name,
                ) from exc
        finally:
            if not committed:
                await _discard(writer)
            elif existing is not None:
                await _forget_after_commit(
                    asset_library_holder(asset_id), stale_images, session_factory=session_factory
                )
                await delete_global_asset_files(
                    project_manager,
                    [path for path in (existing.image_path, existing.audio_path) if path]
                    + [d.image_path for d in stale_derivatives if d.image_path]
                    + [v.image_path for v in stale_views],
                )

    return {"asset": payload}


def _applied_sheet_version(resource_type: str, resource_id: str, sheet_file: Path) -> InstalledVersionCommit:
    return InstalledVersionCommit(
        resource_type=resource_type,
        resource_id=resource_id,
        prompt="",
        current_file=sheet_file,
        metadata={"source": MANUAL_UPLOAD_VERSION_SOURCE},
    )


async def _discard_copied_links(session_factory: AsyncSessionFactory, link_ids: list[int]) -> None:
    if not link_ids:
        return
    try:
        async with session_factory() as session:
            for link_id in link_ids:
                orphan = await session.get(ProviderAssetLink, link_id)
                if orphan is not None:
                    await session.delete(orphan)
            await session.commit()
    except Exception:
        logger.warning("应用失败后未能删除复制的关联 %s", link_ids, exc_info=True)


async def apply_global_assets_to_project_service(
    project_manager: ProjectManager,
    session_factory: AsyncSessionFactory,
    *,
    target_project: str,
    asset_ids: Sequence[str],
    conflict_policy: str = "skip",
    change_source: ProjectChangeSource = "worker",
    resource_busy_message: str | None = None,
) -> dict[str, Any]:
    if conflict_policy not in {"skip", "overwrite", "rename"}:
        raise GlobalAssetInvalidError("asset_invalid_conflict_policy", f"不支持的冲突策略: {conflict_policy}")
    deduped_ids = list(dict.fromkeys(asset_ids))

    try:
        project = await asyncio.to_thread(project_manager.load_project, target_project)
    except FileNotFoundError as exc:
        raise GlobalAssetNotFoundError("project_not_found", f"目标项目 '{target_project}' 不存在") from exc

    succeeded: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []

    project_dir = await asyncio.to_thread(project_manager.get_project_path, target_project)
    occupied: dict[str, dict[str, None]] = {}
    for spec in ASSET_SPECS.values():
        bucket = project.get(spec.bucket_key)
        if isinstance(bucket, dict):
            occupied[spec.bucket_key] = dict.fromkeys(name for name in bucket if isinstance(name, str))

    data_root = project_manager.data_root
    created_staging_roots: list[Path] = []

    def _create_staging_root() -> Path:
        root = Path(tempfile.mkdtemp(prefix="arcreel_apply_stage_"))
        created_staging_roots.append(root)
        return root

    try:
        staging_root = await run_sync_transaction(_create_staging_root)
        plans: list[dict[str, Any]] = []
        for idx, asset_id in enumerate(deduped_ids):
            async with library_entry_lock(asset_id):
                async with session_factory() as session:
                    repo = AssetRepository(session)
                    a = await repo.get_by_id(asset_id)
                    views = await repo.list_views(asset_id) if a is not None else []
                    derivatives = await repo.list_derivatives(asset_id) if a is not None else []
                if a is None:
                    failed.append({"id": asset_id, "reason": "not_found"})
                    continue

                bucket_key = BUCKET_KEY[a.type]
                sheet_key = SHEET_KEY[a.type]
                try:
                    requested_name = desired_name = validate_asset_name(a.name)
                except ValueError:
                    failed.append({"id": a.id, "reason": "invalid_name"})
                    continue

                existing = find_project_asset_name(occupied, desired_name)
                if existing is not None:
                    same_entry = existing.is_entry(a.type, desired_name)
                    if conflict_policy == "skip":
                        skipped.append({"id": a.id, "name": a.name})
                        continue
                    if conflict_policy == "rename":
                        base_name = desired_name
                        i = 2
                        while find_project_asset_name(occupied, f"{base_name} ({i})") is not None:
                            i += 1
                        desired_name = f"{base_name} ({i})"
                    elif not same_entry:
                        failed.append({"id": a.id, "reason": "project_name_conflict"})
                        continue

                entry_stage_dir = staging_root / str(idx)
                with contextlib.ExitStack() as holds:
                    fetch_failed = False
                    for image in _row_images(a, derivatives, views):
                        if image is not None:
                            holds.enter_context(hold_work_file(data_root / image.path))
                            try:
                                await ensure_global_image(data_root, image.path, session_factory=session_factory)
                            except MaterialFetchFailedError as exc:
                                logger.warning(
                                    "apply_to_project: asset %s remote image fetch failed: %s (%s)",
                                    a.id,
                                    image.path,
                                    exc,
                                )
                                fetch_failed = True
                                break

                    def _stage_entry_files(
                        asset_row: Asset = a,
                        asset_derivatives: Sequence[AssetDerivative] = derivatives,
                        asset_views: Sequence[AssetView] = views,
                        stage_dir: Path = entry_stage_dir,
                    ) -> tuple[dict[str, Path], str | None]:
                        required_paths: list[tuple[str, str]] = [(v.image_path, "image_missing") for v in asset_views]
                        if asset_row.image_path:
                            required_paths.append((asset_row.image_path, "image_missing"))
                        if asset_row.type == "character" and asset_row.audio_path:
                            required_paths.append((asset_row.audio_path, "audio_missing"))
                        if ASSET_SPECS[asset_row.type].supports_derivatives:
                            required_paths.extend(
                                (derivative.image_path, "image_missing")
                                for derivative in asset_derivatives
                                if derivative.image_path
                            )
                        if not required_paths:
                            return {}, None
                        staged: dict[str, Path] = {}
                        stage_dir.mkdir(parents=True, exist_ok=True)
                        for file_idx, (rel_path, missing_reason) in enumerate(required_paths):
                            src = data_root / rel_path
                            if not src.is_file():
                                logger.warning(
                                    "apply_to_project: asset %s file missing on disk (%s): %s",
                                    asset_row.id,
                                    missing_reason,
                                    rel_path,
                                )
                                return {}, missing_reason
                            if rel_path in staged:
                                continue
                            ext = src.suffix.lower() or (".wav" if missing_reason == "audio_missing" else ".png")
                            dst = stage_dir / f"{file_idx}{ext}"
                            try:
                                src_file = src.open("rb")
                            except OSError as exc:
                                logger.warning(
                                    "apply_to_project: asset %s file unreadable (%s): %s (%s)",
                                    asset_row.id,
                                    missing_reason,
                                    rel_path,
                                    exc,
                                )
                                return {}, missing_reason
                            with src_file, dst.open("wb") as dst_file:
                                while True:
                                    try:
                                        chunk = src_file.read(64 * 1024)
                                    except OSError as exc:
                                        logger.warning(
                                            "apply_to_project: asset %s file unreadable (%s): %s (%s)",
                                            asset_row.id,
                                            missing_reason,
                                            rel_path,
                                            exc,
                                        )
                                        return {}, missing_reason
                                    if not chunk:
                                        break
                                    dst_file.write(chunk)
                            staged[rel_path] = dst
                        return staged, None

                    if fetch_failed:
                        staged_files, missing_reason = {}, "image_missing"
                    else:
                        staged_files, missing_reason = await run_sync_transaction(_stage_entry_files)

            if missing_reason is not None:
                failed.append({"id": a.id, "reason": missing_reason})
                continue

            copy_src: Path | None = None
            if a.image_path:
                staged_src = staged_files[a.image_path]
                ext = staged_src.suffix.lower() or ".png"
                rel_sheet = f"{bucket_key}/{desired_name}{ext}"
                try:
                    ProjectManager._safe_subpath(project_dir, rel_sheet)
                except ValueError:
                    failed.append({"id": a.id, "reason": "invalid_name"})
                    continue
                copy_src = staged_src

            copy_audio_src: Path | None = None
            if a.type == "character" and a.audio_path:
                staged_audio_src = staged_files[a.audio_path]
                audio_ext = staged_audio_src.suffix.lower() or ".wav"
                rel_audio = f"characters/refs_audio/{desired_name}{audio_ext}"
                try:
                    ProjectManager._safe_subpath(project_dir, rel_audio)
                except ValueError:
                    failed.append({"id": a.id, "reason": "invalid_name"})
                    continue
                copy_audio_src = staged_audio_src

            derivative_plans: list[dict[str, Any]] = []
            if ASSET_SPECS[a.type].supports_derivatives:
                for derivative in derivatives:
                    derivative_src = staged_files[derivative.image_path] if derivative.image_path else None
                    derivative_plans.append(
                        {
                            "name": derivative.name,
                            "description": derivative.description,
                            "copy_src": derivative_src,
                            "image": GlobalImage.of(derivative),
                        }
                    )

            occupied.setdefault(bucket_key, {})[desired_name] = None
            plans.append(
                {
                    "asset": a,
                    "requested_name": requested_name,
                    "bucket_key": bucket_key,
                    "sheet_key": sheet_key,
                    "copy_src": copy_src,
                    "copy_audio_src": copy_audio_src,
                    "derivatives": derivative_plans,
                    "views": [(v, staged_files[v.image_path]) for v in views],
                    "image": GlobalImage.of(a),
                }
            )

        file_copies: list[tuple[Path, Path]] = []
        bridge = EventLoopBridge.capture()
        overwrite = conflict_policy == "overwrite"

        class _AllOverwriteTargetsBusy(Exception):
            pass

        def _apply_all(data: dict[str, Any]) -> None:
            applied_plans: list[dict[str, Any]] = []
            for plan in plans:
                a_ = plan["asset"]
                bk = plan["bucket_key"]
                sk = plan["sheet_key"]
                name_ = plan["requested_name"]
                existing = find_project_asset_name(data, name_)
                if existing is not None:
                    if conflict_policy == "skip":
                        skipped.append({"id": a_.id, "name": a_.name})
                        continue
                    if conflict_policy == "rename":
                        base_name = name_
                        index = 2
                        while find_project_asset_name(data, f"{base_name} ({index})") is not None:
                            index += 1
                        name_ = f"{base_name} ({index})"
                        existing = None
                    elif not existing.is_entry(a_.type, name_):
                        raise ProjectAssetNameConflictError(name_, existing, a_.type)
                    else:
                        try:
                            bridge.run(
                                check_asset_write(
                                    target_project,
                                    AssetTarget(a_.type, existing.name, "whole_asset"),
                                    session_factory=session_factory,
                                )
                            )
                        except AssetResourceBusy:
                            busy_item: dict[str, Any] = {"id": a_.id, "reason": "resource_busy"}
                            if resource_busy_message is not None:
                                busy_item["message"] = resource_busy_message
                            failed.append(busy_item)
                            continue

                plan["desired_name"] = name_
                plan["derivative_sheet_names"] = []
                plan["installed_sheets"] = []
                plan["link_targets"] = []
                target_sheet = target_audio = None
                if plan["copy_src"] is not None:
                    extension = plan["copy_src"].suffix.lower() or ".png"
                    target_sheet = f"{bk}/{name_}{extension}"
                    file_copies.append((plan["copy_src"], project_dir / target_sheet))
                if plan["copy_audio_src"] is not None:
                    extension = plan["copy_audio_src"].suffix.lower() or ".wav"
                    target_audio = f"characters/refs_audio/{name_}{extension}"
                    file_copies.append((plan["copy_audio_src"], project_dir / target_audio))

                payload: dict[str, Any] = {"description": a_.description or ""}
                if a_.type == "character":
                    payload["voice_style"] = a_.voice_style or ""
                    if target_audio:
                        payload["reference_audio"] = target_audio
                        payload["voice_updated_at"] = datetime.now(UTC).isoformat()
                if target_sheet:
                    payload[sk] = target_sheet
                if bk not in data or not isinstance(data.get(bk), dict):
                    data[bk] = {}
                key = existing.name if existing is not None and existing.asset_type == a_.type else name_
                if target_sheet:
                    plan["installed_sheets"].append(_applied_sheet_version(bk, key, project_dir / target_sheet))
                    plan["link_targets"].append((bk, key, plan["image"]))
                if ASSET_SPECS[a_.type].supports_derivatives:
                    previous = data[bk].get(key)
                    inherited = previous.get(DERIVATIVES_FIELD) if isinstance(previous, dict) else None
                    table = dict(inherited) if isinstance(inherited, dict) else {}
                    incoming: dict[str, dict[str, Any]] = {}
                    for derivative in plan["derivatives"]:
                        derivative_name = derivative["name"]
                        derivative_key = (
                            find_derivative_name(table, derivative_name)
                            or find_derivative_name(incoming, derivative_name)
                            or derivative_name
                        )
                        incoming[derivative_key] = derivative
                    for derivative_key, derivative in incoming.items():
                        derivative_sheet = ""
                        if derivative["copy_src"] is not None:
                            relative = derivative_sheet_relative_path(a_.type, name_, derivative_key)
                            try:
                                ProjectManager._safe_subpath(project_dir, relative)
                            except ValueError:
                                logger.warning("apply_to_project: unsafe derivative sheet path %r", relative)
                            else:
                                derivative_sheet = relative
                                file_copies.append((derivative["copy_src"], project_dir / relative))
                                plan["derivative_sheet_names"].append(derivative_key)
                        if derivative_sheet:
                            derivative_id = derivative_artifact_id(key, derivative_key)
                            plan["installed_sheets"].append(
                                _applied_sheet_version(
                                    derivative_resource_type(a_.type), derivative_id, project_dir / derivative_sheet
                                )
                            )
                            plan["link_targets"].append(
                                (derivative_resource_type(a_.type), derivative_id, derivative["image"])
                            )
                        existing_derivative = table.get(derivative_key)
                        merged = dict(existing_derivative) if isinstance(existing_derivative, dict) else {}
                        merged["description"] = derivative["description"]
                        merged[sk] = derivative_sheet
                        table[derivative_key] = merged
                    payload[DERIVATIVES_FIELD] = table
                plan["view_keys"] = []
                for view, staged in plan["views"]:
                    look = (
                        find_derivative_name(payload[DERIVATIVES_FIELD], view.derivative_name)
                        if view.derivative_name
                        else None
                    )
                    if view.derivative_name and not look:
                        raise ValueError("Library view has no matching look")
                    target = AssetViewTarget(a_.type, key, look, view.slot)
                    row = payload[DERIVATIVES_FIELD][look] if look else payload
                    row.setdefault(VIEWS_FIELD, {})[view.slot] = target.path
                    destination = Path(ProjectManager._safe_subpath(project_dir, target.path))
                    file_copies.append((staged, destination))
                    plan["installed_sheets"].append(
                        _applied_sheet_version(target.resource_type, target.resource_id, destination)
                    )
                    plan["link_targets"].append((target.resource_type, target.resource_id, GlobalImage.of(view)))
                    plan["view_keys"].append(target.artifact_key)
                data[bk][key] = payload
                applied_plans.append(plan)

            plans[:] = applied_plans
            if overwrite and not plans:
                raise _AllOverwriteTargetsBusy

        if plans:

            def _register_imported_sheet_claims() -> None:
                owner_keys = {ArtifactKey.asset_sheet(plan["asset"].type, plan["desired_name"]) for plan in plans}
                derivative_keys = {
                    derivative_artifact_key(plan["asset"].type, plan["desired_name"], derivative_name)
                    for plan in plans
                    for derivative_name in plan["derivative_sheet_names"]
                }
                owner_entries = {key: resolve_current_artifact_target(project_dir, key) for key in owner_keys}
                derivative_entries = {
                    key: resolve_current_artifact_target(project_dir, key, pending_entries=owner_entries)
                    for key in derivative_keys
                }
                entries = owner_entries | derivative_entries
                for plan in plans:
                    for key in plan["view_keys"]:
                        entries[key] = resolve_current_artifact_target(project_dir, key, pending_entries=entries)
                register_artifact_entries_atomically(project_dir, entries)

            copied_links: list[int] = []

            async def _record_links(targets: list[tuple[str, str, LinkHolder]]) -> None:
                link_ids: list[int] = []
                async with session_factory() as session:
                    connection = await session.connection()
                    if connection.dialect.name == "sqlite":
                        await connection.exec_driver_sql("BEGIN IMMEDIATE")
                    for source_holder, source_content_id, holder in targets:
                        copies = await copy_usable_links(
                            session,
                            source_project=source_holder,
                            source_content_version_id=source_content_id,
                            target=holder,
                        )
                        await session.flush()
                        link_ids.extend(link.id for link in copies)
                    await session.commit()
                    copied_links.extend(link_ids)

            def _copy_links_to_applied_versions() -> None:
                manager = VersionManager(project_dir)
                targets: list[tuple[str, str, LinkHolder]] = []
                for plan in plans:
                    source_holder = library_holder(plan["asset"].id)
                    for resource_type, resource_id, image in plan["link_targets"]:
                        if image is None or image.content_id is None:
                            continue
                        current = manager.get_current_version(resource_type, resource_id)
                        holder = LinkHolder.of(
                            target_project, manager.ensure_content_version(resource_type, resource_id, current)
                        )
                        if holder is not None:
                            targets.append((source_holder, image.content_id, holder))
                if targets:
                    bridge.run(_record_links(targets))

            def _after_versions_committed() -> None:
                _copy_links_to_applied_versions()
                _register_imported_sheet_claims()

            def _select_imported_sheets(_project_file: Path) -> None:
                commits = [commit for plan in plans for commit in plan["installed_sheets"]]
                if not commits:
                    _register_imported_sheet_claims()
                    return
                VersionManager(project_dir).commit_installed_versions(commits, on_commit=_after_versions_committed)

            async def _commit_plans() -> None:
                try:
                    async with formal_commit(target_project, session_factory=session_factory):
                        with project_change_source(change_source):
                            await run_sync_transaction(
                                project_manager.update_project_with_file_copies,
                                target_project,
                                _apply_all,
                                file_copies,
                                on_commit=_select_imported_sheets,
                            )
                except _AllOverwriteTargetsBusy:
                    pass
                except BaseException:
                    await _discard_copied_links(session_factory, copied_links)
                    raise

            targets = (
                [AssetTarget(plan["asset"].type, plan["requested_name"], "whole_asset") for plan in plans]
                if overwrite
                else []
            )
            async with asset_admission_locks(target_project, *targets):
                await run_noninterruptible_async(_commit_plans())

        succeeded.extend({"id": plan["asset"].id, "name": plan["desired_name"]} for plan in plans)
        return {"succeeded": succeeded, "skipped": skipped, "failed": failed}
    finally:
        for root in created_staging_roots:
            await run_noninterruptible_async(asyncio.to_thread(shutil.rmtree, root, True))


__all__ = [
    "GlobalAssetConflictError",
    "GlobalAssetInvalidError",
    "GlobalAssetLoadProjectError",
    "GlobalAssetNotFoundError",
    "apply_global_assets_to_project_service",
    "delete_global_asset_files",
    "list_global_assets_service",
    "save_project_asset_to_global_library_service",
    "serialize_global_asset",
]
