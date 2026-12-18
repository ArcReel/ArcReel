"""Agent CLI resolution REST API (status and explicit executable path)."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from lib.agent.cli_lifecycle import (
    CliPathInvalidError,
    CliResolutionSource,
    get_engine_cli_spec,
)
from lib.config.repository import SystemSettingRepository
from lib.db import get_async_session
from lib.infra.api_errors import NotFoundError, UnprocessableError
from server.agent_runtime.cli_manager import (
    CliEngineStatus,
    CliLifecycleManager,
    get_cli_lifecycle_manager,
    get_explicit_cli_paths_from_settings,
)
from server.http.auth import reject_embedded_agent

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


class CliStatusListResponse(BaseModel):
    engines: list[CliEngineStatusResponse]


class SetExplicitCliPathRequest(BaseModel):
    cli_path: str | None = None


def _status_to_response(item: CliEngineStatus) -> CliEngineStatusResponse:
    return CliEngineStatusResponse(
        engine_kind=item.engine_kind,
        display_name=item.display_name,
        installed=item.installed,
        resolved_path=item.resolved_path,
        real_path=item.real_path,
        resolved_source=item.resolved_source,
        explicit_path=item.explicit_path,
        version=item.version,
        manual_install_hint=item.manual_install_hint,
        node_available=item.node_available,
    )


def _require_engine_spec(engine_kind: str):
    try:
        return get_engine_cli_spec(engine_kind)
    except ValueError as exc:
        raise NotFoundError("cli_engine_unknown", engine=engine_kind) from exc


@router.get("/status", response_model=CliStatusListResponse, dependencies=[Depends(reject_embedded_agent)])
async def list_cli_statuses(db: DbDep, manager: CliManagerDep) -> CliStatusListResponse:
    settings = await SystemSettingRepository(db).get_all()
    explicit_paths = get_explicit_cli_paths_from_settings(settings)
    statuses = await manager.get_all_statuses(explicit_paths=explicit_paths)
    return CliStatusListResponse(engines=[_status_to_response(s) for s in statuses])


@router.put(
    "/{engine_kind}/path", response_model=CliEngineStatusResponse, dependencies=[Depends(reject_embedded_agent)]
)
async def set_explicit_cli_path(
    engine_kind: str,
    req: SetExplicitCliPathRequest,
    db: DbDep,
    manager: CliManagerDep,
) -> CliEngineStatusResponse:
    spec = _require_engine_spec(engine_kind)
    cleaned = (req.cli_path or "").strip()
    try:
        await manager.set_explicit_path(spec, cleaned or None, db)
    except CliPathInvalidError as exc:
        if exc.message_key == "cli_path_missing":
            raise UnprocessableError("cli_path_missing", path=exc.path or cleaned) from exc
        raise UnprocessableError("cli_path_absolute") from exc

    refreshed = await manager.get_engine_status(engine_kind, explicit_path=cleaned or None)
    return _status_to_response(refreshed)


__all__ = ["get_cli_manager", "router"]
