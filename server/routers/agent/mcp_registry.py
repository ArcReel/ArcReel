"""Unified MCP service registry REST API (instance -> project -> session scopes, read-only local discovery)."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from lib.db import get_async_session
from lib.db.base import dt_to_iso
from lib.db.models.mcp_server import McpServer
from lib.db.repositories.mcp_server_repo import UNSET, McpServerRepository
from lib.infra.api_errors import ConflictError, NotFoundError
from lib.mcp_registry.credentials import protect_launch_credentials, protect_stored_launch_credentials
from lib.mcp_registry.discovery import CliDiscoverySource, DiscoveredMcpServer, discover_local_cli_mcp_servers
from lib.mcp_registry.models import (
    LAUNCH_SECRET_PREFIX,
    McpOAuthRelayMode,
    McpOverrideMode,
    McpScope,
    McpTransport,
    ResolvedMcpServer,
    normalize_oauth_relay_mode,
    normalize_override_mode,
    normalize_scope,
    normalize_transport,
)
from lib.project.project_manager import get_project_manager
from server.http.auth import CurrentUserInfo, get_current_user, reject_embedded_agent

router = APIRouter(prefix="/mcp-servers", tags=["MCP 服务"])

DbDep = Annotated[AsyncSession, Depends(get_async_session)]
UserDep = Annotated[CurrentUserInfo, Depends(get_current_user)]


class McpOAuthMetadataResponse(BaseModel):
    enabled: bool = False
    relay_mode: McpOAuthRelayMode = "direct"
    client_id: str | None = None
    has_client_secret: bool = False
    authorization_url: str | None = None
    token_url: str | None = None
    scopes: list[str] = Field(default_factory=list)


class McpServerResponse(BaseModel):
    id: int
    scope: McpScope
    scope_id: str
    name: str
    display_name: str | None = None
    transport: McpTransport
    enabled: bool
    override_mode: McpOverrideMode
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    cwd: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    secret_env_keys: list[str] = Field(default_factory=list)
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    secret_header_keys: list[str] = Field(default_factory=list)
    oauth: McpOAuthMetadataResponse = Field(default_factory=McpOAuthMetadataResponse)
    source: str = "manual"
    needs_secrets: bool = False
    missing_secret_keys: list[str] = Field(default_factory=list)
    missing_launch_secret_keys: list[str] = Field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None


class EffectiveMcpServerResponse(BaseModel):
    name: str
    display_name: str | None = None
    transport: McpTransport
    enabled: bool
    effective_scope: McpScope
    inherited_from_scope: McpScope | None = None
    source_server_id: int | None = None
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    cwd: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    secret_env_keys: list[str] = Field(default_factory=list)
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    secret_header_keys: list[str] = Field(default_factory=list)
    oauth: McpOAuthMetadataResponse = Field(default_factory=McpOAuthMetadataResponse)
    needs_secrets: bool = False
    missing_secret_keys: list[str] = Field(default_factory=list)


class McpServerListResponse(BaseModel):
    servers: list[McpServerResponse]
    effective: list[EffectiveMcpServerResponse] = Field(default_factory=list)


class McpOAuthMetadataInput(BaseModel):
    enabled: bool = False
    relay_mode: McpOAuthRelayMode = "direct"
    client_id: str | None = None
    client_secret: str | None = None
    clear_client_secret: bool = False
    authorization_url: str | None = None
    token_url: str | None = None
    scopes: list[str] = Field(default_factory=list)


class CreateMcpServerRequest(BaseModel):
    name: str
    scope: McpScope = "instance"
    scope_id: str = ""
    display_name: str | None = None
    transport: McpTransport = "stdio"
    enabled: bool = True
    override_mode: McpOverrideMode = "define"
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    cwd: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    secret_env: dict[str, str] = Field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    secret_headers: dict[str, str] = Field(default_factory=dict)
    oauth: McpOAuthMetadataInput | None = None


class UpdateMcpServerRequest(BaseModel):
    display_name: str | None = None
    transport: McpTransport | None = None
    enabled: bool | None = None
    override_mode: McpOverrideMode | None = None
    command: str | None = None
    args: list[str] | None = None
    cwd: str | None = None
    env: dict[str, str] | None = None
    secret_env: dict[str, str] | None = None
    clear_secret_env_keys: list[str] = Field(default_factory=list)
    url: str | None = None
    headers: dict[str, str] | None = None
    secret_headers: dict[str, str] | None = None
    clear_secret_header_keys: list[str] = Field(default_factory=list)
    oauth: McpOAuthMetadataInput | None = None


class DiscoveredMcpServerResponse(BaseModel):
    source_cli: CliDiscoverySource
    source_path: str
    name: str
    transport: McpTransport
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    cwd: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    stripped_secret_keys: list[str] = Field(default_factory=list)
    oauth_enabled: bool = False
    oauth_client_id: str | None = None
    already_configured: bool = False


class DiscoverMcpServersResponse(BaseModel):
    discovered: list[DiscoveredMcpServerResponse]


class ImportMcpSelection(BaseModel):
    source_cli: CliDiscoverySource
    name: str


class ImportMcpServersRequest(BaseModel):
    scope: McpScope = "instance"
    scope_id: str = ""
    items: list[ImportMcpSelection]
    overwrite: bool = False


class ImportMcpServersResponse(BaseModel):
    imported: list[McpServerResponse]
    skipped: list[str] = Field(default_factory=list)


def _row_to_response(row: McpServer) -> McpServerResponse:
    norm_scope, _ = normalize_scope(row.scope, row.scope_id if row.scope != "instance" else None)
    args, url, legacy_secrets = protect_stored_launch_credentials(row)
    return McpServerResponse(
        id=row.id,
        scope=norm_scope,
        scope_id=row.scope_id,
        name=row.name,
        display_name=row.display_name,
        transport=normalize_transport(row.transport),
        enabled=bool(row.enabled),
        override_mode=normalize_override_mode(row.override_mode),
        command=row.command,
        args=args,
        cwd=row.cwd,
        env=dict(row.env_json or {}),
        secret_env_keys=sorted({*(row.secret_env_json or {}), *legacy_secrets}),
        url=url,
        headers=dict(row.headers_json or {}),
        secret_header_keys=sorted((row.secret_headers_json or {}).keys()),
        oauth=McpOAuthMetadataResponse(
            enabled=bool(row.oauth_enabled),
            relay_mode=normalize_oauth_relay_mode(row.oauth_relay_mode),
            client_id=row.oauth_client_id,
            has_client_secret=bool(row.oauth_client_secret_enc),
            authorization_url=row.oauth_authorization_url,
            token_url=row.oauth_token_url,
            scopes=list(row.oauth_scopes_json or []),
        ),
        source=row.source,
        needs_secrets=bool(row.needs_secrets),
        missing_secret_keys=[key.removeprefix(LAUNCH_SECRET_PREFIX) for key in row.missing_secret_keys_json or ()],
        missing_launch_secret_keys=[
            key.removeprefix(LAUNCH_SECRET_PREFIX)
            for key in row.missing_secret_keys_json or ()
            if key.startswith(LAUNCH_SECRET_PREFIX)
        ],
        created_at=dt_to_iso(row.created_at),
        updated_at=dt_to_iso(row.updated_at),
    )


def _resolved_to_response(item: ResolvedMcpServer) -> EffectiveMcpServerResponse:
    args, url, legacy_secrets = protect_launch_credentials(
        item.args,
        item.url,
        reserved=(*item.env, *item.secret_env_keys, *item.headers, *item.secret_header_keys, *item.missing_secret_keys),
    )
    return EffectiveMcpServerResponse(
        name=item.name,
        display_name=item.display_name,
        transport=item.transport,
        enabled=item.enabled,
        effective_scope=item.effective_scope,
        inherited_from_scope=item.inherited_from_scope,
        source_server_id=item.source_server_id,
        command=item.command,
        args=args,
        cwd=item.cwd,
        env=dict(item.env),
        secret_env_keys=sorted({*item.secret_env_keys, *legacy_secrets}),
        url=url,
        headers=dict(item.headers),
        secret_header_keys=list(item.secret_header_keys),
        oauth=McpOAuthMetadataResponse(
            enabled=item.oauth.enabled,
            relay_mode=item.oauth.relay_mode,
            client_id=item.oauth.client_id,
            has_client_secret=item.has_oauth_client_secret,
            authorization_url=item.oauth.authorization_url,
            token_url=item.oauth.token_url,
            scopes=list(item.oauth.scopes),
        ),
        needs_secrets=item.needs_secrets,
        missing_secret_keys=list(item.missing_secret_keys),
    )


def _discovered_to_response(item: DiscoveredMcpServer, *, configured_names: set[str]) -> DiscoveredMcpServerResponse:
    return DiscoveredMcpServerResponse(
        source_cli=item.source_cli,
        source_path=item.source_path,
        name=item.name,
        transport=item.transport,
        command=item.command,
        args=list(item.args),
        cwd=item.cwd,
        env=dict(item.env),
        url=item.url,
        headers=dict(item.headers),
        stripped_secret_keys=list(item.stripped_secret_keys),
        oauth_enabled=item.oauth_enabled,
        oauth_client_id=item.oauth_client_id,
        already_configured=item.name in configured_names,
    )


@router.get("", response_model=McpServerListResponse)
async def list_mcp_servers(
    db: DbDep,
    user: UserDep,
    scope: McpScope | None = Query(default=None),
    scope_id: str | None = Query(default=None),
    project_name: str | None = Query(default=None),
    session_id: str | None = Query(default=None),
    include_effective: bool = Query(default=True),
) -> McpServerListResponse:
    repo = McpServerRepository(db)
    rows = await repo.list_rows(scope=scope, scope_id=scope_id, user_id=user.id)
    effective: list[EffectiveMcpServerResponse] = []
    if include_effective or project_name or session_id:
        resolved = await repo.resolve_effective(
            project_name=project_name,
            session_id=session_id,
            user_id=user.id,
            include_disabled=True,
            decrypt_secrets=False,
        )
        effective = [_resolved_to_response(item) for item in resolved]
    return McpServerListResponse(
        servers=[_row_to_response(row) for row in rows],
        effective=effective,
    )


async def _require_live_project_scope(scope: str, scope_id: str | None) -> None:
    project_name = (scope_id or "").strip()
    if scope.strip().lower() != "project" or not project_name:
        return
    try:
        exists = await asyncio.to_thread(get_project_manager().project_exists, project_name)
    except ValueError:
        exists = False
    if not exists:
        raise NotFoundError("project_not_found", name=project_name)


@router.post(
    "",
    dependencies=[Depends(reject_embedded_agent)],
    response_model=McpServerResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_mcp_server(
    req: CreateMcpServerRequest,
    db: DbDep,
    user: UserDep,
) -> McpServerResponse:
    await _require_live_project_scope(req.scope, req.scope_id)
    repo = McpServerRepository(db)
    oauth = req.oauth
    try:
        row = await repo.create(
            name=req.name,
            scope=req.scope,
            scope_id=req.scope_id,
            display_name=req.display_name,
            transport=req.transport,
            enabled=req.enabled,
            override_mode=req.override_mode,
            command=req.command,
            args=req.args,
            cwd=req.cwd,
            env=req.env,
            secret_env=req.secret_env,
            url=req.url,
            headers=req.headers,
            secret_headers=req.secret_headers,
            oauth_enabled=oauth.enabled if oauth else False,
            oauth_relay_mode=oauth.relay_mode if oauth else "direct",
            oauth_client_id=oauth.client_id if oauth else None,
            oauth_client_secret=oauth.client_secret if oauth else None,
            oauth_authorization_url=oauth.authorization_url if oauth else None,
            oauth_token_url=oauth.token_url if oauth else None,
            oauth_scopes=oauth.scopes if oauth else (),
            user_id=user.id,
        )
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise ConflictError("mcp_name_conflict", name=req.name) from exc
    return _row_to_response(row)


@router.patch("/{server_id}", dependencies=[Depends(reject_embedded_agent)], response_model=McpServerResponse)
async def update_mcp_server(
    server_id: int,
    req: UpdateMcpServerRequest,
    db: DbDep,
    user: UserDep,
) -> McpServerResponse:
    repo = McpServerRepository(db)
    row = await repo.get_for_update(server_id, user_id=user.id)
    if row is None:
        raise NotFoundError("mcp_server_not_found")

    fields = req.model_fields_set
    oauth = req.oauth
    oauth_fields = oauth.model_fields_set if oauth is not None else set()

    updated = await repo.update(
        row,
        display_name=req.display_name if "display_name" in fields else UNSET,
        transport=req.transport if "transport" in fields and req.transport is not None else UNSET,
        enabled=req.enabled if "enabled" in fields and req.enabled is not None else UNSET,
        override_mode=req.override_mode if "override_mode" in fields and req.override_mode is not None else UNSET,
        command=req.command if "command" in fields else UNSET,
        args=req.args if "args" in fields and req.args is not None else UNSET,
        cwd=req.cwd if "cwd" in fields else UNSET,
        env=req.env if "env" in fields and req.env is not None else UNSET,
        secret_env=req.secret_env if "secret_env" in fields and req.secret_env is not None else UNSET,
        clear_secret_env_keys=req.clear_secret_env_keys,
        url=req.url if "url" in fields else UNSET,
        headers=req.headers if "headers" in fields and req.headers is not None else UNSET,
        secret_headers=(req.secret_headers if "secret_headers" in fields and req.secret_headers is not None else UNSET),
        clear_secret_header_keys=req.clear_secret_header_keys,
        oauth_enabled=oauth.enabled if oauth is not None and "enabled" in oauth_fields else UNSET,
        oauth_relay_mode=oauth.relay_mode if oauth is not None and "relay_mode" in oauth_fields else UNSET,
        oauth_client_id=oauth.client_id if oauth is not None and "client_id" in oauth_fields else UNSET,
        oauth_client_secret=oauth.client_secret if oauth is not None and "client_secret" in oauth_fields else UNSET,
        clear_oauth_client_secret=bool(oauth.clear_client_secret) if oauth is not None else False,
        oauth_authorization_url=(
            oauth.authorization_url if oauth is not None and "authorization_url" in oauth_fields else UNSET
        ),
        oauth_token_url=oauth.token_url if oauth is not None and "token_url" in oauth_fields else UNSET,
        oauth_scopes=oauth.scopes if oauth is not None and "scopes" in oauth_fields else UNSET,
    )
    await db.commit()
    return _row_to_response(updated)


@router.delete("/{server_id}", dependencies=[Depends(reject_embedded_agent)], status_code=status.HTTP_204_NO_CONTENT)
async def delete_mcp_server(
    server_id: int,
    db: DbDep,
    user: UserDep,
) -> None:
    repo = McpServerRepository(db)
    row = await repo.get(server_id, user_id=user.id)
    if row is None:
        raise NotFoundError("mcp_server_not_found")
    await repo.delete(row)
    await db.commit()


@router.get("/discover", response_model=DiscoverMcpServersResponse)
async def discover_local_mcp_servers(
    db: DbDep,
    user: UserDep,
    scope: McpScope = Query(default="instance"),
    scope_id: str = Query(default=""),
) -> DiscoverMcpServersResponse:
    norm_scope, norm_scope_id = normalize_scope(scope, scope_id)

    discovered = await asyncio.to_thread(discover_local_cli_mcp_servers)
    repo = McpServerRepository(db)
    existing = await repo.list_rows(scope=norm_scope, scope_id=norm_scope_id, user_id=user.id)
    configured_names = {row.name for row in existing}
    return DiscoverMcpServersResponse(
        discovered=[_discovered_to_response(item, configured_names=configured_names) for item in discovered]
    )


@router.post("/import", dependencies=[Depends(reject_embedded_agent)], response_model=ImportMcpServersResponse)
async def import_local_mcp_servers(
    req: ImportMcpServersRequest,
    db: DbDep,
    user: UserDep,
) -> ImportMcpServersResponse:
    norm_scope, norm_scope_id = normalize_scope(req.scope, req.scope_id)
    await _require_live_project_scope(norm_scope, norm_scope_id)

    discovered = await asyncio.to_thread(discover_local_cli_mcp_servers)
    by_key = {(item.source_cli, item.name): item for item in discovered}
    repo = McpServerRepository(db)

    imported: list[McpServerResponse] = []
    skipped: list[str] = []

    selected: dict[str, DiscoveredMcpServer] = {}
    for selection in req.items:
        candidate = by_key.get((selection.source_cli, selection.name))
        if candidate is None:
            skipped.append(selection.name)
            continue
        # 同一作用域按名称唯一。覆盖时保留最后一项，避免导入后又删除已返回的记录。
        if candidate.name in selected:
            skipped.append(candidate.name)
            if not req.overwrite:
                continue
        selected[candidate.name] = candidate

    for candidate in selected.values():
        existing = await repo.get_by_scope_name(
            scope=norm_scope,
            scope_id=norm_scope_id,
            name=candidate.name,
            user_id=user.id,
        )
        if existing is not None:
            if not req.overwrite:
                skipped.append(candidate.name)
                continue
            await repo.delete(existing)
        row = await repo.create(
            name=candidate.name,
            scope=norm_scope,
            scope_id=norm_scope_id,
            transport=candidate.transport,
            enabled=candidate.enabled,
            override_mode="define",
            command=candidate.command,
            args=candidate.args,
            cwd=candidate.cwd,
            env=candidate.env,
            url=candidate.url,
            headers=candidate.headers,
            oauth_enabled=candidate.oauth_enabled,
            oauth_client_id=candidate.oauth_client_id,
            oauth_authorization_url=candidate.oauth_authorization_url,
            oauth_token_url=candidate.oauth_token_url,
            oauth_scopes=candidate.oauth_scopes,
            source=f"imported:{candidate.source_cli}",
            missing_secret_keys=[
                LAUNCH_SECRET_PREFIX + key if key in candidate.launch_secret_keys else key
                for key in candidate.stripped_secret_keys
            ],
            user_id=user.id,
        )
        imported.append(_row_to_response(row))
    await db.commit()

    return ImportMcpServersResponse(imported=imported, skipped=skipped)


__all__ = ["router"]
