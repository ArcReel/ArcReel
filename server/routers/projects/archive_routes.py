"""项目归档导入与导出路由。"""

import atexit
import contextlib
import hashlib
import logging
import os
import tempfile
import threading
import time
import weakref
from collections import OrderedDict
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from starlette.types import Receive, Scope, Send

logger = logging.getLogger(__name__)

from lib.db import async_session_factory
from lib.infra.api_errors import ApiError, NotFoundError
from lib.infra.async_thread import (
    EventLoopBridge,
    run_noninterruptible_sync,
    run_sync_transaction,
)
from lib.infra.runtime_context import bind_runtime_containers, get_runtime_container, set_runtime_container
from lib.material.formal_objects import formal_commit_on
from lib.material.work_files import load_project_json
from lib.project.project_manager import get_project_manager
from lib.telemetry.client import telemetry
from server.http.auth import (
    DOWNLOAD_TOKEN_EXPIRY_SECONDS,
    CurrentUser,
    create_download_token,
    verify_download_token,
)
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


class _CleanupFileResponse(FileResponse):
    """FileResponse that always removes its temporary archive even on client disconnect or cancellation."""

    def __init__(self, path: Path, *, filename: str, media_type: str = "application/zip") -> None:
        super().__init__(path, media_type=media_type, filename=filename)
        self._cleanup_path = str(path)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await run_noninterruptible_sync(_cleanup_temp_file, self._cleanup_path)


PREPARED_EXPORT_MAX_ENTRIES = 8

_ProjectIdentity = tuple[int, int, str | None]


def _project_identity(name: str) -> _ProjectIdentity:
    manager = get_project_manager()
    project_dir = manager.get_project_path(name)
    if not (project_dir / manager.PROJECT_FILE).is_file():
        raise FileNotFoundError(name)
    directory = project_dir.stat()
    # A deleted directory's inode can be reused immediately on recreation.
    metadata = load_project_json(project_dir).get("metadata")
    created = metadata.get("created_at") if isinstance(metadata, dict) else None
    return directory.st_dev, directory.st_ino, created


@dataclass
class _PreparedExport:
    project_name: str
    project_identity: _ProjectIdentity
    scope: str
    archive_path: Path
    download_name: str
    expires_at: float
    timer: threading.Timer | None = None


def _hash_download_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


_LIVE_PREPARED_EXPORT_STORES: weakref.WeakSet[PreparedExportStore] = weakref.WeakSet()


class PreparedExportStore:
    """Short-lived store handing off an archive built during POST /export/token to GET /export.

    Entries are single-use, bounded in count, and deterministically unlinked on consume,
    TTL expiry, LRU eviction, or process shutdown.
    """

    def __init__(
        self,
        *,
        max_entries: int = PREPARED_EXPORT_MAX_ENTRIES,
        default_ttl_seconds: float = DOWNLOAD_TOKEN_EXPIRY_SECONDS,
    ) -> None:
        self._max_entries = max(1, max_entries)
        self._default_ttl_seconds = default_ttl_seconds
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, _PreparedExport] = OrderedDict()
        _LIVE_PREPARED_EXPORT_STORES.add(self)

    def put(
        self,
        download_token: str,
        *,
        project_name: str,
        project_identity: _ProjectIdentity,
        scope: str,
        archive_path: Path,
        download_name: str,
        ttl_seconds: float | None = None,
    ) -> None:
        ttl = self._default_ttl_seconds if ttl_seconds is None else ttl_seconds
        if ttl <= 0:
            _cleanup_temp_file(str(archive_path))
            return
        token_key = _hash_download_token(download_token)
        now = time.monotonic()
        entry = _PreparedExport(
            project_name=project_name,
            project_identity=project_identity,
            scope=scope,
            archive_path=archive_path,
            download_name=download_name,
            expires_at=now + ttl,
        )
        timer = threading.Timer(ttl, self._expire_entry, args=(token_key, entry))
        timer.daemon = True
        entry.timer = timer

        to_cleanup: list[Path] = []
        with self._lock:
            to_cleanup.extend(self._purge_expired_locked(now))
            replaced = self._entries.pop(token_key, None)
            if replaced is not None:
                if replaced.timer is not None:
                    replaced.timer.cancel()
                to_cleanup.append(replaced.archive_path)
            while len(self._entries) >= self._max_entries:
                _, evicted = self._entries.popitem(last=False)
                if evicted.timer is not None:
                    evicted.timer.cancel()
                to_cleanup.append(evicted.archive_path)
            self._entries[token_key] = entry
            timer.start()

        for path in to_cleanup:
            _cleanup_temp_file(str(path))

    def take(self, download_token: str, *, project_name: str, scope: str) -> _PreparedExport | None:
        token_key = _hash_download_token(download_token)
        now = time.monotonic()
        to_cleanup: list[Path] = []
        chosen: _PreparedExport | None = None
        with self._lock:
            to_cleanup.extend(self._purge_expired_locked(now))
            candidate = self._entries.get(token_key)
            if candidate is not None and candidate.project_name == project_name and candidate.scope == scope:
                chosen = self._entries.pop(token_key)
                if chosen.timer is not None:
                    chosen.timer.cancel()
        for path in to_cleanup:
            _cleanup_temp_file(str(path))
        if chosen is None or not chosen.archive_path.is_file():
            return None
        return chosen

    def purge_expired(self) -> int:
        now = time.monotonic()
        with self._lock:
            to_cleanup = self._purge_expired_locked(now)
        for path in to_cleanup:
            _cleanup_temp_file(str(path))
        return len(to_cleanup)

    def clear(self) -> None:
        with self._lock:
            entries = list(self._entries.values())
            self._entries.clear()
        for entry in entries:
            if entry.timer is not None:
                entry.timer.cancel()
            _cleanup_temp_file(str(entry.archive_path))

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def _purge_expired_locked(self, now: float) -> list[Path]:
        expired_keys = [key for key, entry in self._entries.items() if now >= entry.expires_at]
        to_cleanup: list[Path] = []
        for key in expired_keys:
            entry = self._entries.pop(key)
            if entry.timer is not None:
                entry.timer.cancel()
            to_cleanup.append(entry.archive_path)
        return to_cleanup

    def _expire_entry(self, token_key: str, expected: _PreparedExport) -> None:
        removed: _PreparedExport | None = None
        with self._lock:
            if self._entries.get(token_key) is expected:
                removed = self._entries.pop(token_key)
        if removed is not None:
            _cleanup_temp_file(str(removed.archive_path))


_PREPARED_EXPORT_STORE_SLOT = "prepared_export_store"


def _default_prepared_export_store() -> PreparedExportStore:
    return PreparedExportStore()


def get_prepared_export_store() -> PreparedExportStore:
    """Return the active :class:`PreparedExportStore` container."""
    return get_runtime_container(_PREPARED_EXPORT_STORE_SLOT, _default_prepared_export_store)


def set_prepared_export_store(store: PreparedExportStore) -> PreparedExportStore:
    """Install *store* as the active prepared-export store and return the previous one."""
    return set_runtime_container(_PREPARED_EXPORT_STORE_SLOT, store, _default_prepared_export_store)


@contextlib.contextmanager
def bind_prepared_export_store(store: PreparedExportStore | None = None) -> Generator[PreparedExportStore]:
    """Bind an isolated :class:`PreparedExportStore` and clean it up on exit."""
    next_store = store if store is not None else PreparedExportStore()
    with bind_runtime_containers({_PREPARED_EXPORT_STORE_SLOT: next_store}):
        try:
            yield next_store
        finally:
            next_store.clear()


def shutdown_prepared_exports() -> None:
    """Clear all prepared export temp archives on application or process shutdown."""
    for store in list(_LIVE_PREPARED_EXPORT_STORES):
        store.clear()


atexit.register(shutdown_prepared_exports)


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
        if result.conflict_resolution != "overwritten":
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

    archive_paths: list[Path] = []

    def _sync() -> tuple[Path, str, dict[str, list[dict]], _ProjectIdentity]:
        try:
            identity = _project_identity(name)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=_t("project_not_found", name=name)) from exc
        archive_path, download_name, exported = archive_service.export_project_with_diagnostics(name, scope=scope)
        archive_paths.append(archive_path)
        return archive_path, download_name, exported.to_export_payload(_t), identity

    stored = False
    try:
        async with archive_service.export_materials_held(name, scope=scope):
            archive_path, download_name, diagnostics, identity = await run_sync_transaction(_sync)
        username = current_user.sub
        download_token = create_download_token(username, name)
        await run_noninterruptible_sync(
            lambda: get_prepared_export_store().put(
                download_token,
                project_name=name,
                project_identity=identity,
                scope=scope,
                archive_path=archive_path,
                download_name=download_name,
            )
        )
        stored = True
        return {
            "download_token": download_token,
            "expires_in": DOWNLOAD_TOKEN_EXPIRY_SECONDS,
            "diagnostics": diagnostics,
        }
    finally:
        if not stored:
            for path in archive_paths:
                await run_noninterruptible_sync(_cleanup_temp_file, str(path))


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
    prepared = await run_noninterruptible_sync(
        lambda: get_prepared_export_store().take(download_token, project_name=name, scope=scope)
    )
    if prepared is not None:
        archive_paths.append(prepared.archive_path)

    def _export() -> tuple[Path, str]:
        archive_path, download_name = archive_service.export_project(name, scope=scope)
        archive_paths.append(archive_path)
        return archive_path, download_name

    handed_off = False
    try:
        if prepared is not None:
            if await run_sync_transaction(_project_identity, name) != prepared.project_identity:
                raise FileNotFoundError(name)
            archive_path, download_name = prepared.archive_path, prepared.download_name
        else:
            async with archive_service.export_materials_held(name, scope=scope):
                archive_path, download_name = await run_sync_transaction(_export)
        response = _CleanupFileResponse(archive_path, filename=download_name)
        handed_off = True
        return response
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=name) from exc
    finally:
        if not handed_off:
            for path in archive_paths:
                await run_noninterruptible_sync(_cleanup_temp_file, str(path))
