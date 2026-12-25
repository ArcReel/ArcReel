"""项目归档导入与导出路由。"""

import logging
import os
import tempfile
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask

logger = logging.getLogger(__name__)

from lib.db import async_session_factory
from lib.infra.api_errors import ApiError, NotFoundError
from lib.infra.async_thread import (
    EventLoopBridge,
    run_noninterruptible_sync,
    run_sync_transaction,
)
from lib.material.formal_objects import formal_commit_on
from lib.project.project_manager import get_project_manager
from lib.telemetry.client import telemetry
from server.http.auth import CurrentUser, create_download_token, verify_download_token
from server.http.i18n import Translator
from server.services.project.project_archive import (
    ProjectArchiveService,
    ProjectArchiveValidationError,
    provider_asset_link_archive_on,
)
from server.services.project.project_retirement import retire_project_on

router = APIRouter()
self_auth_router = APIRouter()


async def get_archive_service() -> ProjectArchiveService:
    bridge = EventLoopBridge.capture()
    return ProjectArchiveService(
        get_project_manager(),
        retire_project=retire_project_on(bridge, async_session_factory),
        formal_commit=formal_commit_on(bridge, async_session_factory),
        provider_asset_links=provider_asset_link_archive_on(bridge, async_session_factory),
    )


ArchiveServiceDep = Annotated[ProjectArchiveService, Depends(get_archive_service)]


def _cleanup_temp_file(path: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        return


@router.post("/projects/import")
async def import_project_archive(
    _t: Translator,
    archive_service: ArchiveServiceDep,
    file: UploadFile = File(...),
    conflict_policy: str = Form("prompt"),
    confirm_report: bool = Form(False),
):
    """从 ZIP 导入项目。

    导入包升级时有调整或没能带入的内容时，未带 ``confirm_report`` 的请求以 409 返回
    ``confirmation_required`` 与 ``migration_report``，不留下任何项目数据；用户确认后带上它重新提交。
    """
    upload_paths: list[str] = []
    try:
        raw_file = file.file

        def _write_upload() -> str:
            fd, path = tempfile.mkstemp(prefix="arcreel-upload-", suffix=".zip")
            upload_paths.append(path)
            with os.fdopen(fd, "wb") as target:
                while True:
                    chunk = raw_file.read(1024 * 1024)
                    if not chunk:
                        break
                    target.write(chunk)
            return path

        upload_path = await run_sync_transaction(_write_upload)

        def _sync():
            return archive_service.import_project_archive(
                Path(upload_path),
                uploaded_filename=file.filename,
                conflict_policy=conflict_policy,
                confirm_report=confirm_report,
                translate=_t,
            )

        result = await run_sync_transaction(_sync)
        if conflict_policy != "overwrite":
            telemetry.record(
                "project_created",
                {
                    "project_hash": telemetry.anon_ref(result.project_name),
                    "source": "webui",
                    "content_type": result.project.get("content_mode"),
                    "source_type": "backup",
                },
            )
        return {
            "success": True,
            "project_name": result.project_name,
            "project": result.project,
            "warnings": [warning.render(_t) for warning in result.warnings],
            "conflict_resolution": result.conflict_resolution,
            "diagnostics": result.diagnostics,
        }
    except ProjectArchiveValidationError as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": exc.detail.render(_t),
                "errors": exc.render_errors(_t),
                "warnings": exc.render_warnings(_t),
                "diagnostics": exc.diagnostics_payload(_t),
                **exc.extra,
            },
        )
    except ApiError:
        raise
    except Exception:
        logger.exception("请求处理失败")
        return JSONResponse(
            status_code=500,
            content={"detail": _t("internal_server_error"), "errors": [], "warnings": []},
        )
    finally:
        await file.close()
        for path in upload_paths:
            await run_noninterruptible_sync(_cleanup_temp_file, path)


@router.post("/projects/{name}/duplicate")
async def duplicate_project(name: str, _t: Translator, archive_service: ArchiveServiceDep):
    """在服务端复制完整备份，沿用导入校验和重名分配，不在浏览器中暂存大文件。"""

    def _copy():
        path, filename, exported = archive_service.export_project_with_diagnostics(name, scope="full")
        try:
            result = archive_service.import_project_archive(
                path, uploaded_filename=filename, conflict_policy="rename", translate=_t
            )
            diagnostics = exported.to_export_payload(_t)
            for bucket, items in result.diagnostics.items():
                diagnostics[bucket].extend(item for item in items if item not in diagnostics[bucket])
            return {"name": result.project_name, "diagnostics": diagnostics}
        finally:
            _cleanup_temp_file(str(path))

    try:
        async with archive_service.export_materials_held(name, scope="full"):
            return await run_sync_transaction(_copy)
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc
    except ProjectArchiveValidationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail.render(_t)) from exc


@router.post("/projects/{name}/export/token")
async def create_export_token(
    name: str,
    current_user: CurrentUser,
    _t: Translator,
    archive_service: ArchiveServiceDep,
    scope: str = Query("full"),
):
    """签发短时效下载 token，用于浏览器原生下载认证。"""
    if scope == "current_only":
        scope = "current"
    if scope not in ("full", "current"):
        raise HTTPException(status_code=422, detail=_t("scope_invalid"))

    def _sync():
        if not get_project_manager().project_exists(name):
            raise HTTPException(status_code=404, detail=_t("project_not_found", name=name))
        return archive_service.get_export_diagnostics(name, scope=scope, translate=_t)

    async with archive_service.export_materials_held(name, scope=scope):
        diagnostics = await run_sync_transaction(_sync)
    username = current_user.sub
    download_token = create_download_token(username, name)
    return {
        "download_token": download_token,
        "expires_in": 300,
        "diagnostics": diagnostics,
    }


@self_auth_router.get("/projects/{name}/export")
async def export_project_archive(
    name: str,
    _t: Translator,
    archive_service: ArchiveServiceDep,
    download_token: str = Query(...),
    scope: str = Query("full"),
):
    """将项目导出为 ZIP。需要 download_token 认证（通过 POST /export/token 获取）。"""
    if scope == "current_only":
        scope = "current"
    if scope not in ("full", "current"):
        raise HTTPException(status_code=422, detail=_t("scope_invalid"))

    import jwt as pyjwt

    try:
        verify_download_token(download_token, name)
    except pyjwt.ExpiredSignatureError as exc:
        raise HTTPException(status_code=401, detail=_t("download_expired")) from exc
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=_t("download_token_mismatch")) from exc
    except pyjwt.InvalidTokenError as exc:
        raise HTTPException(status_code=401, detail=_t("download_token_invalid")) from exc

    archive_paths: list[Path] = []

    def _export() -> tuple[Path, str]:
        archive_path, download_name = archive_service.export_project(name, scope=scope)
        archive_paths.append(archive_path)
        return archive_path, download_name

    handed_off = False
    try:
        async with archive_service.export_materials_held(name, scope=scope):
            archive_path, download_name = await run_sync_transaction(_export)
        response = FileResponse(
            archive_path,
            media_type="application/zip",
            filename=download_name,
            background=BackgroundTask(_cleanup_temp_file, str(archive_path)),
        )
        handed_off = True
        return response
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc
    finally:
        if not handed_off:
            for path in archive_paths:
                await run_noninterruptible_sync(_cleanup_temp_file, str(path))
