"""assets 全局资产库路由。

库里的图片与项目内容版本共用素材存储契约（``lib.material.global_library``）：新保存的图片按全局设置写本地或
对象存储，条目记下摘要、内容身份与远端定位；从项目保存（``from-project``）与应用到项目（``apply-to-project``）
统一经 ``server/services/assets/global_library.py`` 执行，与 Agent MCP 工具共用同一实现。
"""

import asyncio
import logging
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError

from lib.asset_library.links import delete_holder_links
from lib.db import async_session_factory
from lib.db.repositories.asset_repo import AssetRepository
from lib.infra.api_errors import NotFoundError
from lib.infra.async_thread import run_noninterruptible_async, run_sync_transaction
from lib.material.formal_objects import ObjectHolder, asset_library_holder, release_holder
from lib.material.global_library import (
    NO_IMAGE_COLUMNS,
    GlobalImage,
    GlobalImageWriter,
    forget_global_images,
    global_image_commit,
    library_entry_lock,
    library_holder,
)
from lib.project.asset_types import (
    GLOBAL_LIBRARY_ASSET_TYPES,
    ProjectAssetNameConflictError,
    localize_asset_type,
    validate_asset_name,
)
from lib.project.project_manager import get_project_manager
from server.http.i18n import Translator
from server.routers.assets._asset_errors import localize_project_asset_name_conflict
from server.services.assets.global_library import (
    GlobalAssetConflictError,
    GlobalAssetInvalidError,
    GlobalAssetLoadProjectError,
    GlobalAssetNotFoundError,
    apply_global_assets_to_project_service,
    delete_global_asset_files,
    list_global_assets_service,
    save_project_asset_to_global_library_service,
    serialize_global_asset,
)
from server.services.project.project_titles import project_titles

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/assets", tags=["全局资产库"])

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
ALLOWED_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def _validate_asset_name(name: str, _t: Translator, *, enforce_max_length: bool = True) -> str:
    """HTTP 边界包装：路径不安全的名字（分隔符 / 空字节 / ..）返回 400。"""
    try:
        return validate_asset_name(name, enforce_max_length=enforce_max_length)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=_t("asset_invalid_name", name=name)) from exc


async def _serialize_one(repo: AssetRepository, asset) -> dict:
    """读出一条资产的衍生并连同本体序列化（含来源项目标题）。"""
    derivatives = await repo.list_derivatives(asset.id)
    title: str | None = None
    if asset.source_project:
        titles = await asyncio.to_thread(
            project_titles, get_project_manager(), [asset.source_project], fallback_to_name=True
        )
        title = titles.get(asset.source_project)
    return serialize_global_asset(
        asset, derivatives, await repo.list_views(asset.id), include_source_title=True, source_project_title=title
    )


async def _read_upload(file: UploadFile, _t: Translator) -> tuple[bytes, str]:
    """校验上传的图片，返回字节与扩展名（415/413 先于任何写入）。"""
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_EXTS:
        raise HTTPException(status_code=415, detail=_t("asset_unsupported_format"))

    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=_t("asset_upload_too_large"))
    return data, ext


def _content_ids(images: Iterable[GlobalImage | None]) -> list[str]:
    return [image.content_id for image in images if image is not None and image.content_id]


async def _forget_after_commit(holder: ObjectHolder, images: Iterable[GlobalImage | None]) -> None:
    """条目已不再使用这些图片：撤下条目的对象引用。条目改动已经提交，撤下失败只记日志，引用多留只会让对象多保留。"""
    try:
        await forget_global_images(holder, images, session_factory=async_session_factory)
    except Exception:
        logger.warning("撤下全局资产库条目的对象引用失败 holder=%s", holder, exc_info=True)


async def _release_after_delete(holder: ObjectHolder) -> None:
    """条目已删除：撤下它名下的全部对象引用。删除已经提交，撤下失败只记日志，引用多留只会让对象多保留。"""
    try:
        await release_holder(holder, session_factory=async_session_factory)
    except Exception:
        logger.warning("撤下已删除库条目的对象引用失败 holder=%s", holder, exc_info=True)


async def _discard(writer: GlobalImageWriter) -> None:
    """条目没有写成：撤下引用、删掉本次落盘的文件。取消也要做完，否则留下无主的文件与引用。"""
    await run_noninterruptible_async(writer.discard())


@router.get("")
async def list_assets(
    type: str | None = None,
    q: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """按 offset 分页列出资产。

    ``total`` 是当前类型与搜索词下的匹配总数，用于判断是否还有下一页；``counts`` 只跟随搜索词、
    不跟随类型筛选，各类型标签据此显示当前搜索下的匹配数，没打开过的标签也不例外。
    """
    normalized_type = type or None
    if normalized_type is not None and normalized_type not in GLOBAL_LIBRARY_ASSET_TYPES:
        async with async_session_factory() as s:
            matched = await AssetRepository(s).count_by_type(q=q)
        counts = {asset_type: matched.get(asset_type, 0) for asset_type in sorted(GLOBAL_LIBRARY_ASSET_TYPES)}
        return {"items": [], "total": 0, "counts": counts}
    return await list_global_assets_service(
        async_session_factory,
        asset_type=normalized_type,
        query=q,
        limit=limit,
        offset=offset,
        project_manager=get_project_manager(),
        include_source_title=True,
    )


@router.get("/by-name")
async def find_asset_by_name(type: str, name: str, _t: Translator):
    if type not in GLOBAL_LIBRARY_ASSET_TYPES:
        raise HTTPException(status_code=400, detail=_t("asset_invalid_type"))
    asset_name = _validate_asset_name(name, _t, enforce_max_length=False)
    async with async_session_factory() as s:
        asset = await AssetRepository(s).get_by_type_name(type, asset_name)
    return {"asset": {"id": asset.id, "type": asset.type, "name": asset.name} if asset is not None else None}


@router.get("/{asset_id}")
async def get_asset(asset_id: str, _t: Translator):
    async with async_session_factory() as s:
        repo = AssetRepository(s)
        a = await repo.get_by_id(asset_id)
        if not a:
            raise HTTPException(status_code=404, detail=_t("asset_not_found", name=asset_id))
        return {"asset": await _serialize_one(repo, a)}


@router.post("")
async def create_asset(
    _t: Translator,
    type: str = Form(...),
    name: str = Form(...),
    description: str = Form(""),
    voice_style: str = Form(""),
    image: UploadFile | None = File(None),
):
    if type not in GLOBAL_LIBRARY_ASSET_TYPES:
        raise HTTPException(status_code=400, detail=_t("asset_invalid_type"))
    name = _validate_asset_name(name, _t)

    upload = await _read_upload(image, _t) if image is not None and image.filename else None

    asset_id = str(uuid.uuid4())
    holder = asset_library_holder(asset_id)
    data_root = get_project_manager().data_root
    async with global_image_commit(
        data_root, holder, saves_images=upload is not None, session_factory=async_session_factory
    ) as writer:
        try:
            saved = await run_sync_transaction(writer.save_bytes, upload[0], type, upload[1]) if upload else None
            await writer.hold()
            async with async_session_factory() as s:
                repo = AssetRepository(s)
                try:
                    a = await repo.create(
                        asset_id=asset_id,
                        type=type,
                        name=name,
                        description=description,
                        voice_style=voice_style,
                        source_project=None,
                        **(saved.columns() if saved else NO_IMAGE_COLUMNS),
                    )
                    await writer.commit(s)
                    await s.refresh(a)
                except IntegrityError as exc:
                    await s.rollback()
                    raise HTTPException(status_code=409, detail=_t("asset_already_exists", name=name)) from exc
        except BaseException:
            await _discard(writer)
            raise

    return {"asset": serialize_global_asset(a, include_source_title=True)}


class UpdateAssetRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    voice_style: str | None = None


@router.patch("/{asset_id}")
async def update_asset(
    asset_id: str,
    req: UpdateAssetRequest,
    _t: Translator,
):
    patch = {k: v for k, v in req.model_dump().items() if v is not None}
    if "name" in patch:
        patch["name"] = _validate_asset_name(patch["name"], _t)
    async with library_entry_lock(asset_id), async_session_factory() as s:
        repo = AssetRepository(s)
        a = await repo.get_by_id(asset_id)
        if not a:
            raise HTTPException(status_code=404, detail=_t("asset_not_found", name=asset_id))
        if "name" in patch and patch["name"] != a.name and await repo.exists(a.type, patch["name"]):
            raise HTTPException(status_code=409, detail=_t("asset_already_exists", name=patch["name"]))
        try:
            a = await repo.update(asset_id, **patch)
            await s.commit()
            await s.refresh(a)
        except IntegrityError as exc:
            await s.rollback()
            raise HTTPException(status_code=409, detail=_t("asset_already_exists", name=patch.get("name", ""))) from exc
        payload = await _serialize_one(repo, a)
    return {"asset": payload}


@router.delete("/{asset_id}", status_code=204)
async def delete_asset(asset_id: str):
    async with library_entry_lock(asset_id), async_session_factory() as s:
        repo = AssetRepository(s)
        a = await repo.get_by_id(asset_id)
        if a:
            derivatives = await repo.list_derivatives(asset_id)
            stored_files = [d.image_path for d in derivatives if d.image_path]
            stored_files.extend(v.image_path for v in await repo.list_views(asset_id))
            stored_files.extend(path for path in (a.image_path, a.audio_path) if path)
            holder = asset_library_holder(asset_id)
            await delete_holder_links(s, project_name=library_holder(asset_id))
            await repo.delete(asset_id)
            await s.commit()
            await _release_after_delete(holder)
            await delete_global_asset_files(get_project_manager(), stored_files)
    return


@router.post("/{asset_id}/image")
async def replace_image(
    asset_id: str,
    _t: Translator,
    image: UploadFile = File(...),
):
    async with library_entry_lock(asset_id):
        async with async_session_factory() as s:
            repo = AssetRepository(s)
            a = await repo.get_by_id(asset_id)
            if not a:
                raise HTTPException(status_code=404, detail=_t("asset_not_found", name=asset_id))
            old_image = GlobalImage.of(a)
            asset_type = a.type

        data, ext = await _read_upload(image, _t)

        holder = asset_library_holder(asset_id)
        committed = False
        new_image: GlobalImage | None = None
        async with global_image_commit(
            get_project_manager().data_root, holder, session_factory=async_session_factory
        ) as writer:
            try:
                new_image = await run_sync_transaction(writer.save_bytes, data, asset_type, ext)
                await writer.hold()
                async with async_session_factory() as s:
                    repo = AssetRepository(s)
                    await delete_holder_links(
                        s, project_name=library_holder(asset_id), content_version_ids=_content_ids([old_image])
                    )
                    a = await repo.update(asset_id, **new_image.columns())
                    await writer.commit(s)
                    committed = True
                    await s.refresh(a)
                    payload = await _serialize_one(repo, a)
            finally:
                if not committed:
                    await _discard(writer)
                else:
                    await _forget_after_commit(holder, [old_image])
                    if old_image is not None and new_image is not None and old_image.path != new_image.path:
                        await delete_global_asset_files(get_project_manager(), [old_image.path])

    return {"asset": payload}


class FromProjectRequest(BaseModel):
    project_name: str
    resource_type: str
    resource_id: str
    override_name: str | None = None
    overwrite: bool = False
    overwrite_asset_id: str | None = None


@router.post("/from-project")
async def from_project(
    req: FromProjectRequest,
    _t: Translator,
):
    try:
        return await save_project_asset_to_global_library_service(
            get_project_manager(),
            async_session_factory,
            project_name=req.project_name,
            resource_type=req.resource_type,
            resource_id=req.resource_id,
            override_name=req.override_name or None,
            overwrite=req.overwrite,
            overwrite_asset_id=req.overwrite_asset_id,
            include_source_title=True,
        )
    except GlobalAssetInvalidError as exc:
        if exc.code == "asset_invalid_name":
            raise HTTPException(status_code=400, detail=_t("asset_invalid_name", name=exc.asset_name or "")) from exc
        raise HTTPException(status_code=400, detail=_t(exc.code)) from exc
    except GlobalAssetNotFoundError as exc:
        if exc.code == "project_not_found":
            raise NotFoundError("project_not_found", name=req.project_name) from exc
        raise HTTPException(
            status_code=404,
            detail=_t(
                "asset_source_resource_not_found",
                project=req.project_name,
                kind=localize_asset_type(req.resource_type, _t),
                name=req.resource_id,
            ),
        ) from exc
    except GlobalAssetLoadProjectError as exc:
        raise HTTPException(status_code=500, detail=_t("asset_load_project_failed")) from exc
    except GlobalAssetConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail={"message": _t(exc.code, name=exc.asset_name or ""), "existing": exc.existing},
        ) from exc


class ApplyToProjectRequest(BaseModel):
    asset_ids: list[str]
    target_project: str
    conflict_policy: str = "skip"


@router.post("/apply-to-project")
async def apply_to_project(
    req: ApplyToProjectRequest,
    _t: Translator,
):
    try:
        return await apply_global_assets_to_project_service(
            get_project_manager(),
            async_session_factory,
            target_project=req.target_project,
            asset_ids=req.asset_ids,
            conflict_policy=req.conflict_policy,
            change_source="webui",
            resource_busy_message=_t("apply_failed_resource_busy"),
        )
    except GlobalAssetInvalidError as exc:
        raise HTTPException(status_code=400, detail=_t(exc.code)) from exc
    except GlobalAssetNotFoundError as exc:
        raise NotFoundError("asset_target_project_not_found", project=req.target_project) from exc
    except ProjectAssetNameConflictError as exc:
        raise HTTPException(status_code=409, detail=localize_project_asset_name_conflict(exc, _t)) from exc
