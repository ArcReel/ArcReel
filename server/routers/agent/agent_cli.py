"""Agent CLI three-layer lifecycle REST API (status, explicit path, verified managed install, controlled update)."""

import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from lib.agent.cli_lifecycle import (
    CliInstallChannel,
    CliLifecycleError,
    CliPathInvalidError,
    CliPathUnsafeError,
    CliResolutionSource,
    CliUpdatePolicy,
    get_engine_cli_spec,
    validate_explicit_cli_path,
)
from lib.config.repository import SystemSettingRepository
from lib.db import get_async_session
from lib.infra.api_errors import ApiError, NotFoundError, UnprocessableError
from lib.infra.logging_utils import redact_diagnostic_text
from server.agent_runtime.cli_manager import (
    CliEngineStatus,
    CliJobState,
    CliJobStatus,
    CliLifecycleManager,
    get_cli_lifecycle_manager,
    get_explicit_cli_paths_from_settings,
)
from server.http.auth import reject_embedded_agent
from server.http.i18n import Translator

router = APIRouter(prefix="/agent/cli", tags=["Agent CLI 生命周期"])

DbDep = Annotated[AsyncSession, Depends(get_async_session)]


def get_cli_manager() -> CliLifecycleManager:
    return get_cli_lifecycle_manager()


CliManagerDep = Annotated[CliLifecycleManager, Depends(get_cli_manager)]


class CliJobResponse(BaseModel):
    job_id: str
    engine_kind: str
    action: Literal["install", "update"]
    status: CliJobState
    stage: str
    progress_percent: int
    version: str | None = None
    message: str | None = None
    error: str | None = None
    diagnostic: str | None = None
    started_at: str = ""
    finished_at: str | None = None


class CliEngineStatusResponse(BaseModel):
    engine_kind: str
    display_name: str
    installed: bool
    resolved_path: str | None = None
    real_path: str | None = None
    resolved_source: CliResolutionSource
    explicit_path: str | None = None
    version: str | None = None
    install_channel: CliInstallChannel
    update_policy: CliUpdatePolicy
    supports_managed_distribution: bool
    managed_version: str | None = None
    managed_versions: list[str] = Field(default_factory=list)
    active_lease_count: int = 0
    update_command: list[str] | None = None
    manual_install_hint: str = ""
    node_available: bool | None = None
    active_job: CliJobResponse | None = None


class CliStatusListResponse(BaseModel):
    engines: list[CliEngineStatusResponse]


class SetExplicitCliPathRequest(BaseModel):
    cli_path: str | None = None


class CliActionRequest(BaseModel):
    version: str | None = None


def _job_to_response(job: CliJobStatus, translate: Translator) -> CliJobResponse:
    return CliJobResponse(
        job_id=job.job_id,
        engine_kind=job.engine_kind,
        action=job.action,
        status=job.status,
        stage=job.stage,
        progress_percent=job.progress_percent,
        version=job.version,
        message=job.message,
        error=translate(job.error) if job.error else None,
        diagnostic=job.diagnostic,
        started_at=job.started_at,
        finished_at=job.finished_at,
    )


def _status_to_response(item: CliEngineStatus, translate: Translator) -> CliEngineStatusResponse:
    return CliEngineStatusResponse(
        engine_kind=item.engine_kind,
        display_name=item.display_name,
        installed=item.installed,
        resolved_path=item.resolved_path,
        real_path=item.real_path,
        resolved_source=item.resolved_source,
        explicit_path=item.explicit_path,
        version=item.version,
        install_channel=item.install_channel,
        update_policy=item.update_policy,
        supports_managed_distribution=item.supports_managed_distribution,
        managed_version=item.managed_version,
        managed_versions=list(item.managed_versions),
        active_lease_count=item.active_lease_count,
        update_command=list(item.update_command) if item.update_command else None,
        manual_install_hint=item.manual_install_hint,
        node_available=item.node_available,
        active_job=_job_to_response(item.active_job, translate) if item.active_job else None,
    )


def _require_engine_spec(engine_kind: str):
    try:
        return get_engine_cli_spec(engine_kind)
    except ValueError as exc:
        raise NotFoundError("cli_engine_unknown", engine=engine_kind) from exc


@router.get("/status", response_model=CliStatusListResponse, dependencies=[Depends(reject_embedded_agent)])
async def list_cli_statuses(db: DbDep, manager: CliManagerDep, translate: Translator) -> CliStatusListResponse:
    settings = await SystemSettingRepository(db).get_all()
    explicit_paths = get_explicit_cli_paths_from_settings(settings)
    statuses = await manager.get_all_statuses(explicit_paths=explicit_paths)
    return CliStatusListResponse(engines=[_status_to_response(s, translate) for s in statuses])


@router.put(
    "/{engine_kind}/path", response_model=CliEngineStatusResponse, dependencies=[Depends(reject_embedded_agent)]
)
async def set_explicit_cli_path(
    engine_kind: str,
    req: SetExplicitCliPathRequest,
    db: DbDep,
    manager: CliManagerDep,
    translate: Translator,
) -> CliEngineStatusResponse:
    spec = _require_engine_spec(engine_kind)
    cleaned = (req.cli_path or "").strip()
    if cleaned:
        try:
            await asyncio.to_thread(
                validate_explicit_cli_path,
                cleaned,
                data_root=manager.data_root,
                require_exists=True,
            )
        except CliPathUnsafeError as exc:
            raise UnprocessableError("cli_path_unsafe") from exc
        except CliPathInvalidError as exc:
            if exc.message_key == "cli_path_missing":
                raise UnprocessableError("cli_path_missing", path=exc.path or cleaned) from exc
            raise UnprocessableError("cli_path_absolute") from exc

    repo = SystemSettingRepository(db)
    if cleaned:
        await repo.upsert(spec.setting_path_key, cleaned)
    else:
        await repo.delete(spec.setting_path_key)
    await db.commit()

    refreshed = await manager.get_engine_status(engine_kind, explicit_path=cleaned or None)
    return _status_to_response(refreshed, translate)


@router.post("/{engine_kind}/install", response_model=CliJobResponse, dependencies=[Depends(reject_embedded_agent)])
async def install_managed_cli(
    engine_kind: str,
    manager: CliManagerDep,
    translate: Translator,
    req: CliActionRequest | None = None,
) -> CliJobResponse:
    _require_engine_spec(engine_kind)
    try:
        job = await manager.start_managed_install(engine_kind, version=req.version if req else None)
    except CliLifecycleError as exc:
        raise ApiError(exc.message_key, status_code=exc.status_code).with_diagnostic(
            {"message": redact_diagnostic_text(exc)}
        ) from exc
    return _job_to_response(job, translate)


@router.post("/{engine_kind}/update", response_model=CliJobResponse, dependencies=[Depends(reject_embedded_agent)])
async def update_agent_cli(
    engine_kind: str,
    db: DbDep,
    manager: CliManagerDep,
    translate: Translator,
    req: CliActionRequest | None = None,
) -> CliJobResponse:
    spec = _require_engine_spec(engine_kind)
    settings = await SystemSettingRepository(db).get_all()
    explicit_path = (settings.get(spec.setting_path_key) or "").strip() or None
    try:
        job = await manager.start_controlled_update(
            engine_kind,
            explicit_path=explicit_path,
            version=req.version if req else None,
        )
    except CliLifecycleError as exc:
        raise ApiError(exc.message_key, status_code=exc.status_code).with_diagnostic(
            {"message": redact_diagnostic_text(exc)}
        ) from exc
    return _job_to_response(job, translate)


@router.get("/jobs/{job_id}", response_model=CliJobResponse)
async def get_cli_job(job_id: str, manager: CliManagerDep, translate: Translator) -> CliJobResponse:
    job = manager.get_job(job_id)
    if job is None:
        raise NotFoundError("cli_job_missing")
    return _job_to_response(job, translate)


__all__ = ["get_cli_manager", "router"]
