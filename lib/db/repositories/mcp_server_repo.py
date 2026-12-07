"""Async repository for the unified MCP server registry."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path

from sqlalchemy import select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from lib.db.base import DEFAULT_USER_ID
from lib.db.models.mcp_server import McpServer
from lib.infra.async_thread import run_sync_transaction
from lib.infra.secret_store import SecretStore
from lib.mcp_registry.credentials import protect_launch_credentials, protect_stored_launch_credentials
from lib.mcp_registry.models import (
    ENV_VAR_TOKEN_RE,
    LAUNCH_SECRET_PREFIX,
    McpRegistryValidationError,
    McpScope,
    ResolvedMcpServer,
    normalize_mcp_server_name,
    normalize_oauth_relay_mode,
    normalize_override_mode,
    normalize_scope,
    normalize_transport,
    partition_plain_and_secret_mapping,
    remaining_missing_secrets,
    resolve_effective_mcp_servers,
    validate_http_url,
)


class _Unset:
    pass


UNSET = _Unset()
_UNSET = UNSET


class McpServerRepository:
    """CRUD and 3-layer effective resolution for ``mcp_servers``."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        data_root: Path | None = None,
        secret_store: SecretStore | None = None,
    ) -> None:
        self._session = session
        self._secret_store = secret_store or SecretStore(data_root=data_root)

    async def get(self, server_id: int, *, user_id: str = DEFAULT_USER_ID) -> McpServer | None:
        stmt = select(McpServer).where(McpServer.id == server_id, McpServer.user_id == user_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_for_update(self, server_id: int, *, user_id: str) -> McpServer | None:
        filters = (McpServer.id == server_id, McpServer.user_id == user_id)
        sqlite_without_row_locks = self._session.get_bind().dialect.name == "sqlite"
        if sqlite_without_row_locks:
            stmt = (
                update(McpServer)
                .where(*filters)
                .values(id=McpServer.id, updated_at=McpServer.updated_at)
                .returning(McpServer)
            )
            return (await self._session.scalars(stmt.execution_options(populate_existing=True))).one_or_none()
        locked = select(McpServer).where(*filters).with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(locked)).one_or_none()

    async def get_by_scope_name(
        self,
        *,
        scope: str,
        scope_id: str,
        name: str,
        user_id: str = DEFAULT_USER_ID,
    ) -> McpServer | None:
        norm_scope, norm_scope_id = normalize_scope(scope, scope_id)
        norm_name = normalize_mcp_server_name(name)
        stmt = select(McpServer).where(
            McpServer.user_id == user_id,
            McpServer.scope == norm_scope,
            McpServer.scope_id == norm_scope_id,
            McpServer.name == norm_name,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_rows(
        self,
        *,
        scope: McpScope | None = None,
        scope_id: str | None = None,
        user_id: str = DEFAULT_USER_ID,
    ) -> list[McpServer]:
        stmt = select(McpServer).where(McpServer.user_id == user_id)
        if scope is not None:
            stmt = stmt.where(McpServer.scope == scope)
        if scope_id is not None:
            stmt = stmt.where(McpServer.scope_id == scope_id)
        stmt = stmt.order_by(McpServer.scope.asc(), McpServer.scope_id.asc(), McpServer.name.asc())
        return list((await self._session.execute(stmt)).scalars().all())

    async def resolve_effective(
        self,
        *,
        project_name: str | None = None,
        session_id: str | None = None,
        user_id: str = DEFAULT_USER_ID,
        include_disabled: bool = False,
        decrypt_secrets: bool = True,
        host_env: Mapping[str, str] | None = None,
    ) -> list[ResolvedMcpServer]:
        scopes = [("instance", "")]
        if project_name:
            scopes.append(("project", project_name))
        if session_id:
            scopes.append(("session", session_id))
        stmt = (
            select(McpServer)
            .where(McpServer.user_id == user_id, tuple_(McpServer.scope, McpServer.scope_id).in_(scopes))
            .execution_options(populate_existing=True)
        )
        rows_by_scope: dict[str, list[McpServer]] = defaultdict(list)
        for row in (await self._session.scalars(stmt)).all():
            rows_by_scope[row.scope].append(row)
        return await asyncio.to_thread(
            resolve_effective_mcp_servers,
            instance_rows=rows_by_scope["instance"],
            project_rows=rows_by_scope["project"],
            session_rows=rows_by_scope["session"],
            secret_store=self._secret_store,
            host_env=host_env,
            include_disabled=include_disabled,
            decrypt_secrets=decrypt_secrets,
        )

    async def create(
        self,
        *,
        name: str,
        transport: str = "stdio",
        scope: str = "instance",
        scope_id: str = "",
        display_name: str | None = None,
        enabled: bool = True,
        override_mode: str = "define",
        command: str | None = None,
        args: Sequence[str] | None = None,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        secret_env: Mapping[str, str] | None = None,
        url: str | None = None,
        headers: Mapping[str, str] | None = None,
        secret_headers: Mapping[str, str] | None = None,
        oauth_enabled: bool = False,
        oauth_relay_mode: str = "direct",
        oauth_client_id: str | None = None,
        oauth_client_secret: str | None = None,
        oauth_authorization_url: str | None = None,
        oauth_token_url: str | None = None,
        oauth_scopes: Sequence[str] | None = None,
        source: str = "manual",
        missing_secret_keys: Sequence[str] | None = None,
        user_id: str = DEFAULT_USER_ID,
    ) -> McpServer:
        norm_name = normalize_mcp_server_name(name)
        norm_scope, norm_scope_id = normalize_scope(scope, scope_id)
        norm_transport = normalize_transport(transport)
        norm_override = normalize_override_mode(override_mode)
        norm_relay = normalize_oauth_relay_mode(oauth_relay_mode)

        if norm_override == "define":
            if norm_transport == "stdio" and not (command and command.strip()):
                raise McpRegistryValidationError("mcp_command_required")
            if norm_transport == "http":
                if not (url and url.strip()):
                    raise McpRegistryValidationError("mcp_url_required")
                url = validate_http_url(url)
        elif url and url.strip():
            url = validate_http_url(url)

        plain_env, raw_secret_env = partition_plain_and_secret_mapping(env, secret_env, kind="env")
        plain_headers, raw_secret_headers = partition_plain_and_secret_mapping(headers, secret_headers, kind="header")

        args, url, launch_secrets = protect_launch_credentials(
            args or (),
            url,
            reserved=(*plain_env, *raw_secret_env, *plain_headers, *raw_secret_headers, *(missing_secret_keys or ())),
        )
        raw_secret_env.update(launch_secrets)

        def _encrypt_all() -> tuple[dict[str, str], dict[str, str], str | None]:
            return (
                self._secret_store.encrypt_mapping(raw_secret_env),
                self._secret_store.encrypt_mapping(raw_secret_headers),
                (
                    self._secret_store.encrypt(oauth_client_secret)
                    if oauth_client_secret and oauth_client_secret.strip()
                    else None
                ),
            )

        enc_env, enc_headers, enc_oauth_secret = await run_sync_transaction(_encrypt_all)

        cleaned_missing = remaining_missing_secrets(
            missing_secret_keys or (),
            env=plain_env,
            secret_env=enc_env,
            headers=plain_headers,
            secret_headers=enc_headers,
            has_oauth_secret=bool(enc_oauth_secret),
            launch_values=(*args, url or ""),
        )

        row = McpServer(
            user_id=user_id,
            scope=norm_scope,
            scope_id=norm_scope_id,
            name=norm_name,
            display_name=(display_name.strip() or None) if isinstance(display_name, str) else None,
            transport=norm_transport,
            enabled=bool(enabled),
            override_mode=norm_override,
            command=command.strip() if isinstance(command, str) and command.strip() else None,
            args_json=args,
            cwd=cwd.strip() if isinstance(cwd, str) and cwd.strip() else None,
            env_json=plain_env,
            secret_env_json=enc_env,
            url=url,
            headers_json=plain_headers,
            secret_headers_json=enc_headers,
            oauth_enabled=bool(oauth_enabled),
            oauth_relay_mode=norm_relay,
            oauth_client_id=oauth_client_id.strip()
            if isinstance(oauth_client_id, str) and oauth_client_id.strip()
            else None,
            oauth_client_secret_enc=enc_oauth_secret,
            oauth_authorization_url=(
                validate_http_url(oauth_authorization_url)
                if isinstance(oauth_authorization_url, str) and oauth_authorization_url.strip()
                else None
            ),
            oauth_token_url=(
                validate_http_url(oauth_token_url)
                if isinstance(oauth_token_url, str) and oauth_token_url.strip()
                else None
            ),
            oauth_scopes_json=[str(s).strip() for s in oauth_scopes if str(s).strip()] if oauth_scopes else [],
            source=source.strip() or "manual",
            needs_secrets=bool(cleaned_missing),
            missing_secret_keys_json=cleaned_missing,
        )
        self._session.add(row)
        await self._session.flush()
        return row

    async def update(
        self,
        row: McpServer,
        *,
        display_name: str | _Unset | None = _UNSET,
        transport: str | _Unset = _UNSET,
        enabled: bool | _Unset = _UNSET,
        override_mode: str | _Unset = _UNSET,
        command: str | _Unset | None = _UNSET,
        args: Sequence[str] | _Unset = _UNSET,
        cwd: str | _Unset | None = _UNSET,
        env: Mapping[str, str] | _Unset = _UNSET,
        secret_env: Mapping[str, str] | _Unset = _UNSET,
        clear_secret_env_keys: Sequence[str] | None = None,
        url: str | _Unset | None = _UNSET,
        headers: Mapping[str, str] | _Unset = _UNSET,
        secret_headers: Mapping[str, str] | _Unset = _UNSET,
        clear_secret_header_keys: Sequence[str] | None = None,
        oauth_enabled: bool | _Unset = _UNSET,
        oauth_relay_mode: str | _Unset = _UNSET,
        oauth_client_id: str | _Unset | None = _UNSET,
        oauth_client_secret: str | _Unset | None = _UNSET,
        clear_oauth_client_secret: bool = False,
        oauth_authorization_url: str | _Unset | None = _UNSET,
        oauth_token_url: str | _Unset | None = _UNSET,
        oauth_scopes: Sequence[str] | _Unset = _UNSET,
    ) -> McpServer:
        if row.source.startswith("imported:"):
            for key in row.missing_secret_keys_json or ():
                if key.startswith(("arg:", "arg[", "url:")) and any(
                    not isinstance(values, _Unset) and values.get(key)
                    for values in (env, secret_env, headers, secret_headers)
                ):
                    raise McpRegistryValidationError("mcp_legacy_import_location_missing")
        if not isinstance(display_name, _Unset):
            row.display_name = (display_name.strip() or None) if isinstance(display_name, str) else None
        if not isinstance(transport, _Unset):
            row.transport = normalize_transport(transport)
        if not isinstance(enabled, _Unset):
            row.enabled = bool(enabled)
        if not isinstance(override_mode, _Unset):
            row.override_mode = normalize_override_mode(override_mode)
        if not isinstance(command, _Unset):
            row.command = command.strip() if isinstance(command, str) and command.strip() else None
        stored_args, stored_url, legacy_secrets = protect_stored_launch_credentials(row)
        row.args_json, row.url = stored_args, stored_url
        if not isinstance(args, _Unset):
            row.args_json = [str(a) for a in args]
        if not isinstance(cwd, _Unset):
            row.cwd = cwd.strip() if isinstance(cwd, str) and cwd.strip() else None
        if not isinstance(url, _Unset):
            row.url = validate_http_url(url) if isinstance(url, str) and url.strip() else None

        previous_secret_env = row.secret_env_json or {}
        existing_secret_env = dict(previous_secret_env)
        protected_args, row.url, launch_secrets = protect_launch_credentials(
            row.args_json,
            row.url,
            reserved=(
                *existing_secret_env,
                *(row.env_json or {}),
                *(row.missing_secret_keys_json or ()),
                *({} if isinstance(env, _Unset) else env),
                *({} if isinstance(secret_env, _Unset) else secret_env),
            ),
        )
        row.args_json = protected_args
        if legacy_secrets:
            refs = {
                match[1] for value in (*protected_args, row.url or "") for match in ENV_VAR_TOKEN_RE.finditer(value)
            }
            launch_secrets.update(
                (k, v)
                for k, v in legacy_secrets.items()
                if k in refs and k not in (clear_secret_env_keys or ()) and k not in launch_secrets
            )
        if launch_secrets:
            secret_env = {**launch_secrets, **({} if isinstance(secret_env, _Unset) else secret_env)}
        for key in clear_secret_env_keys or ():
            existing_secret_env.pop(key, None)
        if not isinstance(env, _Unset) or not isinstance(secret_env, _Unset):
            plain_in = row.env_json or {} if isinstance(env, _Unset) else env
            sec_in = {} if isinstance(secret_env, _Unset) else secret_env
            plain_env, newly_secret_env = partition_plain_and_secret_mapping(plain_in, sec_in, kind="env")
            for key in plain_env:
                existing_secret_env.pop(key, None)
            row.env_json = plain_env
            if newly_secret_env:
                encrypted_new_env = await run_sync_transaction(self._secret_store.encrypt_mapping, newly_secret_env)
                existing_secret_env.update(encrypted_new_env)
        row.secret_env_json = existing_secret_env

        existing_secret_headers = dict(row.secret_headers_json or {})
        for key in clear_secret_header_keys or ():
            existing_secret_headers.pop(key, None)
        if not isinstance(headers, _Unset) or not isinstance(secret_headers, _Unset):
            plain_hdr_in = row.headers_json or {} if isinstance(headers, _Unset) else headers
            sec_hdr_in = {} if isinstance(secret_headers, _Unset) else secret_headers
            plain_headers, newly_secret_headers = partition_plain_and_secret_mapping(
                plain_hdr_in, sec_hdr_in, kind="header"
            )
            replaced = {key.lower() for key in (*plain_headers, *newly_secret_headers)}
            existing_secret_headers = {k: v for k, v in existing_secret_headers.items() if k.lower() not in replaced}
            row.headers_json = plain_headers
            if newly_secret_headers:
                encrypted_new_headers = await run_sync_transaction(
                    self._secret_store.encrypt_mapping, newly_secret_headers
                )
                existing_secret_headers.update(encrypted_new_headers)
        row.secret_headers_json = existing_secret_headers

        if not isinstance(oauth_enabled, _Unset):
            row.oauth_enabled = bool(oauth_enabled)
        if not isinstance(oauth_relay_mode, _Unset):
            row.oauth_relay_mode = normalize_oauth_relay_mode(oauth_relay_mode)
        if not isinstance(oauth_client_id, _Unset):
            row.oauth_client_id = (
                oauth_client_id.strip() if isinstance(oauth_client_id, str) and oauth_client_id.strip() else None
            )
        if clear_oauth_client_secret:
            row.oauth_client_secret_enc = None
        elif not isinstance(oauth_client_secret, _Unset) and oauth_client_secret and oauth_client_secret.strip():
            row.oauth_client_secret_enc = await run_sync_transaction(self._secret_store.encrypt, oauth_client_secret)
        if not isinstance(oauth_authorization_url, _Unset):
            row.oauth_authorization_url = (
                validate_http_url(oauth_authorization_url)
                if isinstance(oauth_authorization_url, str) and oauth_authorization_url.strip()
                else None
            )
        if not isinstance(oauth_token_url, _Unset):
            row.oauth_token_url = (
                validate_http_url(oauth_token_url)
                if isinstance(oauth_token_url, str) and oauth_token_url.strip()
                else None
            )
        if not isinstance(oauth_scopes, _Unset):
            row.oauth_scopes_json = [str(s).strip() for s in oauth_scopes if str(s).strip()]

        if row.override_mode == "define":
            if row.transport == "stdio" and not row.command:
                raise McpRegistryValidationError("mcp_command_required")
            if row.transport == "http" and not row.url:
                raise McpRegistryValidationError("mcp_url_required")

        remaining_missing = remaining_missing_secrets(
            [*(row.missing_secret_keys_json or ()), *(LAUNCH_SECRET_PREFIX + key for key in previous_secret_env)],
            env=row.env_json or {},
            secret_env=existing_secret_env,
            headers=row.headers_json or {},
            secret_headers=existing_secret_headers,
            has_oauth_secret=bool(row.oauth_client_secret_enc),
            launch_values=(*protected_args, row.url or ""),
        )
        row.missing_secret_keys_json = remaining_missing
        row.needs_secrets = bool(remaining_missing)

        await self._session.flush()
        return row

    async def delete(self, row: McpServer) -> None:
        await self._session.delete(row)
        await self._session.flush()


__all__ = ["UNSET", "McpServerRepository"]
