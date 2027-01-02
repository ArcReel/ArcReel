"""Agent CLI status, version checks, executable paths and managed installations."""

import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from lib.agent.cli_lifecycle import (
    MANAGED_ENGINE_KINDS,
    CliPathInvalidError,
    CliResolutionSource,
    get_engine_cli_spec,
    resolve_cli_executable,
)
from lib.config.repository import SystemSettingRepository
from lib.db import get_async_session
from lib.db.repositories.agent_repo import AgentRepository
from lib.infra.api_errors import ConflictError, NotFoundError, UnprocessableError
from lib.market.sources import PROXY_PREFIX_SETTING
from server.agent_runtime.auth_probe_cache import invalidate_driver_auth_probe
from server.agent_runtime.cli_installer import CliJob, supports_install
from server.agent_runtime.cli_manager import (
    CliEngineStatus,
    CliLifecycleManager,
    get_cli_lifecycle_manager,
    get_explicit_cli_paths_from_settings,
)
from server.agent_runtime.cli_updates import CliUpdateStatus
from server.http.auth import reject_embedded_agent
from server.routers.agent.agent_config import RegistryDep

router = APIRouter(prefix="/agent/cli", tags=["Agent CLI 生命周期"])

DbDep = Annotated[AsyncSession, Depends(get_async_session)]


def get_cli_manager() -> CliLifecycleManager:
    return get_cli_lifecycle_manager()


CliManagerDep = Annotated[CliLifecycleManager, Depends(get_cli_manager)]


class CliEngineStatusResponse(BaseModel):
    engine_kind: str
    display_name: str
    installed: bool
    resolved_path: str | None = None
    real_path: str | None = None
    resolved_source: CliResolutionSource
    explicit_path: str | None = None
    version: str | None = None
    manual_install_hint: str = ""
    node_available: bool | None = None
    can_install: bool
    job: CliJob | None = None
    latest_version: str | None = None
    update_status: CliUpdateStatus = "unknown"
    checked_at: str | None = None
    in_use: bool = False


class CliStatusListResponse(BaseModel):
    engines: list[CliEngineStatusResponse]


class CheckCliUpdatesRequest(BaseModel):
    force: bool = True


class SetExplicitCliPathRequest(BaseModel):
    cli_path: str | None = None


def _status_to_response(item: CliEngineStatus) -> CliEngineStatusResponse:
    return CliEngineStatusResponse.model_validate(item, from_attributes=True)


async def _in_use_engine_kinds(db: AsyncSession) -> set[str]:
    agents = await AgentRepository(db).list_for_user()
    return {
        agent.engine_kind
        for agent in agents
        if not (agent.engine_kind == "acp" and agent.source_kind == "local_acp" and agent.preset_id != "antigravity")
    }


def _require_engine_spec(engine_kind: str):
    try:
        return get_engine_cli_spec(engine_kind)
    except ValueError as exc:
        raise NotFoundError("cli_engine_unknown", engine=engine_kind) from exc


@router.get("/status", response_model=CliStatusListResponse, dependencies=[Depends(reject_embedded_agent)])
async def list_cli_statuses(db: DbDep, manager: CliManagerDep) -> CliStatusListResponse:
    settings = await SystemSettingRepository(db).get_all()
    statuses = await manager.get_all_statuses(
        explicit_paths=get_explicit_cli_paths_from_settings(settings),
        in_use_engines=await _in_use_engine_kinds(db),
        proxy_prefix=settings.get(PROXY_PREFIX_SETTING, ""),
    )
    return CliStatusListResponse(engines=[_status_to_response(s) for s in statuses])


@router.post("/check-updates", response_model=CliStatusListResponse, dependencies=[Depends(reject_embedded_agent)])
async def check_cli_updates(
    db: DbDep,
    manager: CliManagerDep,
    registry: RegistryDep,
    req: CheckCliUpdatesRequest = Body(default_factory=CheckCliUpdatesRequest),
) -> CliStatusListResponse:
    if req.force:
        for engine_kind in MANAGED_ENGINE_KINDS:
            invalidate_driver_auth_probe(registry, engine_kind)
    settings = await SystemSettingRepository(db).get_all()
    statuses = await manager.check_updates(
        explicit_paths=get_explicit_cli_paths_from_settings(settings),
        in_use_engines=await _in_use_engine_kinds(db),
        force=req.force,
        proxy_prefix=settings.get(PROXY_PREFIX_SETTING, ""),
    )
    return CliStatusListResponse(engines=[_status_to_response(s) for s in statuses])


@router.put(
    "/{engine_kind}/path", response_model=CliEngineStatusResponse, dependencies=[Depends(reject_embedded_agent)]
)
async def set_explicit_cli_path(
    engine_kind: str,
    req: SetExplicitCliPathRequest,
    db: DbDep,
    manager: CliManagerDep,
    registry: RegistryDep,
) -> CliEngineStatusResponse:
    spec = _require_engine_spec(engine_kind)
    cleaned = (req.cli_path or "").strip()
    try:
        await manager.set_explicit_path(spec, cleaned or None, db)
    except CliPathInvalidError as exc:
        if exc.message_key == "cli_path_missing":
            raise UnprocessableError("cli_path_missing", path=exc.path or cleaned) from exc
        raise UnprocessableError("cli_path_absolute") from exc
    invalidate_driver_auth_probe(registry, engine_kind)

    refreshed = await manager.get_engine_status(
        engine_kind,
        explicit_path=cleaned or None,
        in_use=engine_kind in await _in_use_engine_kinds(db),
        proxy_prefix=await SystemSettingRepository(db).get(PROXY_PREFIX_SETTING),
    )
    return _status_to_response(refreshed)


@router.post("/{engine_kind}/jobs/{action}", status_code=202, dependencies=[Depends(reject_embedded_agent)])
async def start_cli_job(
    engine_kind: str,
    action: Literal["install", "update"],
    db: DbDep,
    manager: CliManagerDep,
    registry: RegistryDep,
) -> CliJob:
    _require_engine_spec(engine_kind)
    settings = await SystemSettingRepository(db).get_all()
    paths = get_explicit_cli_paths_from_settings(settings)
    resolved = await asyncio.to_thread(
        resolve_cli_executable,
        engine_kind,
        explicit_path=(paths.get(engine_kind) or "").strip() or None,
        data_root=manager.data_root,
    )
    if not supports_install(engine_kind) or resolved.source == "explicit":
        raise UnprocessableError("cli_manual_required")
    job = manager.start_job(engine_kind, action, proxy_prefix=settings.get(PROXY_PREFIX_SETTING, ""))
    if not job:
        raise ConflictError("cli_job_conflict")
    invalidate_driver_auth_probe(registry, engine_kind)
    manager.add_job_done_callback(engine_kind, lambda: invalidate_driver_auth_probe(registry, engine_kind))
    return job


@router.get("/{engine_kind}/job", dependencies=[Depends(reject_embedded_agent)])
async def get_cli_job(engine_kind: str, manager: CliManagerDep) -> CliJob | None:
    _require_engine_spec(engine_kind)
    return manager.jobs.get(engine_kind)


@router.delete("/{engine_kind}/jobs/{job_id}", dependencies=[Depends(reject_embedded_agent)])
async def cancel_cli_job(engine_kind: str, job_id: str, manager: CliManagerDep) -> CliJob:
    job = await manager.cancel_job(engine_kind, job_id)
    if not job:
        raise NotFoundError("cli_job_missing")
    return job


__all__ = ["get_cli_manager", "router"]
