"""Atomic session configuration switching (hot switch, reconnect, and offline verification)."""

import contextlib
import logging
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import SQLAlchemyError

from arcreel_catalog_core import ReasoningEffort
from lib.agent.permissions import PERMISSION_MODES, PermissionMode, permission_fallback_reason
from lib.agent.pricing import UpstreamApiBinding
from lib.agent.protocols import AgentCredentialType, AgentSourceKind, WireProtocol
from lib.agent.session_config import (
    AgentSessionConfig,
    MissingAgentConnectionError,
    ResolvedRuntimeSource,
)
from lib.db.base import DEFAULT_USER_ID
from lib.db.models.agent_connection import AgentConnection
from lib.i18n import DEFAULT_LOCALE
from lib.infra.async_thread import run_sync_transaction
from lib.infra.logging_utils import redact_diagnostic_text
from server.agent_runtime.cli_manager import get_explicit_cli_paths_from_settings
from server.agent_runtime.context_usage import ContextUsageTracker
from server.agent_runtime.driver import (
    AgentEngineDriver,
    CapabilityUnsupportedError,
    EngineAccountMismatchError,
    EngineError,
    EngineSessionSpec,
)
from server.agent_runtime.drivers.claude_code import copy_claude_thread_for_switch
from server.agent_runtime.models import SessionMeta
from server.agent_runtime.session_models import (
    AgentStartupError,
    ManagedSession,
    SessionArchivedError,
    SessionBusyError,
    SessionConfigSwitchError,
    SessionTranscriptTransferError,
    SwitchMode,
    build_process_env_overrides,
    make_agent_startup_error,
)

if TYPE_CHECKING:
    from server.agent_runtime.session_manager import SessionManager

logger = logging.getLogger(__name__)


class SessionConfigSwitcher:
    """Coordinate atomic live/offline session config switches with rollback."""

    def __init__(self, host: SessionManager) -> None:
        self._host = host

    async def switch_session_config(
        self,
        session_id: str,
        meta: SessionMeta,
        *,
        target_source_kind: AgentSourceKind = "direct",
        target_connection_id: int | None = None,
        target_provider_id: str | None = None,
        target_credential_type: AgentCredentialType | None = None,
        target_credential_id: int | None = None,
        target_wire_protocol: WireProtocol | None = None,
        target_engine_kind: str | None = None,
        target_state_namespace: str | None = None,
        target_model: str | None,
        target_reasoning_effort: ReasoningEffort | None,
        target_permission_mode: PermissionMode,
        locale: str = DEFAULT_LOCALE,
        extra_broadcast: dict[str, Any] | None = None,
        defaults: AgentSessionConfig | None = None,
    ) -> SwitchMode:
        """Atomically switch session config: apply/reconnect engine FIRST, persist DB ONLY on success."""
        if meta.archived_readonly:
            raise SessionArchivedError(session_id)

        managed = self._host.sessions.get(session_id)
        if managed is not None and not managed.can_evict():
            raise SessionBusyError(f"session {session_id} is busy")
        initial_epoch = managed._running_epoch if managed is not None else None

        runtime_source, settings = await self._host._lifecycle.load_runtime_source_and_settings(
            source_kind=target_source_kind,
            connection_id=target_connection_id,
            provider_id=target_provider_id,
            credential_type=target_credential_type,
            credential_id=target_credential_id,
            wire_protocol=target_wire_protocol,
            engine_kind=target_engine_kind or meta.engine_kind,
            state_namespace=target_state_namespace,
            model=target_model,
        )
        connection = runtime_source.connection
        api_binding = runtime_source.api_binding
        resolved_engine_kind = runtime_source.engine_kind
        driver = self._host.drivers.require(resolved_engine_kind)

        same_source = (
            target_source_kind == meta.source_kind
            and target_connection_id == meta.connection_id
            and target_provider_id == meta.provider_id
            and target_credential_type == meta.credential_type
            and target_credential_id == meta.credential_id
            and target_wire_protocol == meta.wire_protocol
            and (api_binding.state_namespace if api_binding else None) == meta.state_namespace
        )
        same_model = target_model == meta.model
        same_effort = target_reasoning_effort == meta.reasoning_effort
        caps = managed.handle.capabilities if same_source and managed else driver.capabilities
        effective_permission = caps.resolve_permission_mode(target_permission_mode)
        same_permission = effective_permission == meta.permission_mode

        if same_source and same_model and same_effort and same_permission:
            if defaults is not None:
                await self._host.meta_store.update_config(
                    session_id,
                    source_kind=target_source_kind,
                    connection_id=target_connection_id,
                    provider_id=target_provider_id,
                    credential_type=target_credential_type,
                    credential_id=target_credential_id,
                    wire_protocol=target_wire_protocol,
                    state_namespace=api_binding.state_namespace if api_binding else None,
                    model=target_model,
                    reasoning_effort=target_reasoning_effort,
                    permission_mode=effective_permission,
                    engine_kind=resolved_engine_kind,
                    defaults=defaults,
                )
            if managed:
                managed.permissions.activate(target_permission_mode, caps)
            return "noop"

        switch_mode: SwitchMode = "reconnect"
        new_managed: ManagedSession | None = None
        clear_context = not (same_source and same_model)

        resume_thread = meta.engine_thread_id
        target_account = meta.account_ref if same_source else (connection.account_ref if connection else None)
        if not same_source and resolved_engine_kind == meta.engine_kind == "claude_code":
            await self._transfer_claude_transcript(
                session_id=session_id,
                meta=meta,
                api_binding=api_binding,
                connection=connection,
                resume_thread=resume_thread,
            )

        if managed is not None:
            can_hot_switch = (
                same_source and same_effort and (same_model or managed.handle.capabilities.supports_hot_model_switch)
            )
            if (
                not same_model
                and resolved_engine_kind == "claude_code"
                and api_binding is not None
                and api_binding.wire_protocol == "anthropic"
                and not api_binding.is_official_anthropic
            ):
                can_hot_switch = False
            # Claude only permits bypassPermissions if launched with the bypass flag.
            if resolved_engine_kind == "claude_code" and not same_permission and effective_permission == "full-access":
                can_hot_switch = False
            if can_hot_switch:
                switch_mode = "hot"
            else:
                new_managed = await self._apply_reconnect_switch(
                    session_id=session_id,
                    managed=managed,
                    meta=meta,
                    driver=driver,
                    runtime_source=runtime_source,
                    settings=settings,
                    resolved_engine_kind=resolved_engine_kind,
                    target_model=target_model,
                    target_reasoning_effort=target_reasoning_effort,
                    effective_permission=effective_permission,
                    locale=locale,
                    resume_thread=resume_thread,
                    target_account=target_account,
                )
                effective_permission = new_managed.permission_mode
                switch_mode = "reconnect"
        else:
            target_account = await self._verify_offline_switch_account(
                session_id=session_id,
                meta=meta,
                driver=driver,
                runtime_source=runtime_source,
                settings=settings,
                resolved_engine_kind=resolved_engine_kind,
                target_model=target_model,
                target_reasoning_effort=target_reasoning_effort,
                effective_permission=effective_permission,
                locale=locale,
                target_account=target_account,
            )

        rev = await self._commit_config_switch(
            session_id=session_id,
            meta=meta,
            managed=managed,
            initial_epoch=initial_epoch,
            new_managed=new_managed,
            switch_mode=switch_mode,
            runtime_source=runtime_source,
            target_source_kind=target_source_kind,
            target_connection_id=target_connection_id,
            target_provider_id=target_provider_id,
            target_credential_type=target_credential_type,
            target_credential_id=target_credential_id,
            target_wire_protocol=target_wire_protocol,
            resolved_engine_kind=resolved_engine_kind,
            target_model=target_model,
            target_reasoning_effort=target_reasoning_effort,
            effective_permission=effective_permission,
            same_source=same_source,
            same_model=same_model,
            same_permission=same_permission,
            new_account_ref=new_managed.account_ref if new_managed is not None else target_account,
            clear_context=clear_context,
            defaults=defaults,
        )

        if resident := new_managed or managed:
            effective_permission = resident.permission_mode
            resident.permissions.fallback_reason = permission_fallback_reason(
                target_permission_mode, effective_permission
            )
        if new_managed is not None and managed is not None:
            await self._host._lifecycle.teardown_managed(managed, close_channel=False)

        self._broadcast_session_config(
            session_id=session_id,
            rev=rev,
            target_source_kind=target_source_kind,
            resolved_engine_kind=resolved_engine_kind,
            target_connection_id=target_connection_id,
            target_provider_id=target_provider_id,
            target_credential_type=target_credential_type,
            target_credential_id=target_credential_id,
            target_wire_protocol=target_wire_protocol,
            target_model=target_model,
            target_reasoning_effort=target_reasoning_effort,
            effective_permission=effective_permission,
            driver=driver,
            clear_context=clear_context,
            extra_broadcast={
                **(extra_broadcast or {}),
                "permission_fallback_reason": permission_fallback_reason(target_permission_mode, effective_permission),
            },
        )
        return switch_mode

    async def _transfer_claude_transcript(
        self,
        *,
        session_id: str,
        meta: SessionMeta,
        api_binding: UpstreamApiBinding | None,
        connection: AgentConnection | None,
        resume_thread: str | None,
    ) -> None:
        source_ref: AgentConnection | UpstreamApiBinding | str | None
        if meta.source_kind == "provider" and meta.state_namespace:
            source_ref = meta.state_namespace
        else:
            try:
                prev_source, _ = await self._host._lifecycle.load_runtime_source_and_settings(
                    source_kind=meta.source_kind,
                    connection_id=meta.connection_id,
                    provider_id=meta.provider_id,
                    credential_type=meta.credential_type,
                    credential_id=meta.credential_id,
                    wire_protocol=meta.wire_protocol,
                    engine_kind=meta.engine_kind,
                    state_namespace=meta.state_namespace,
                    model=meta.model,
                )
                source_ref = prev_source.api_binding or prev_source.connection
            except MissingAgentConnectionError:
                source_ref = meta.state_namespace
        target_ref: AgentConnection | UpstreamApiBinding | None = api_binding or connection
        try:
            await run_sync_transaction(
                copy_claude_thread_for_switch,
                source_ref,
                target_ref,
                data_root=self._host.data_root,
                project_cwd=self._host._project_cwd(meta.project_name),
                thread_id=resume_thread,
                has_history=await self._host.event_log_store.has_entries(session_id),
            )
        except ValueError as exc:
            raise SessionTranscriptTransferError(f"Claude transcript transfer failed: {exc}") from exc
        except OSError as exc:
            raise SessionConfigSwitchError(f"Claude transcript copy failed: {exc}") from exc

    async def _apply_hot_switch_locked(
        self,
        *,
        managed: ManagedSession,
        same_model: bool,
        same_permission: bool,
        target_model: str | None,
        effective_permission: PermissionMode,
    ) -> None:
        try:
            if not same_model:
                await managed.handle.set_model(target_model)
            if not same_permission:
                await managed.handle.set_permission_mode(effective_permission)
        except Exception as exc:
            raise SessionConfigSwitchError(f"hot config switch failed: {exc}") from exc

    async def _close_hot_switch_resident(self, *, session_id: str, managed: ManagedSession, reason: str) -> None:
        if self._host.sessions.get(session_id) is managed:
            await self._host._lifecycle.close_session(session_id, reason=reason)

    async def _rollback_hot_apply(
        self,
        *,
        session_id: str,
        managed: ManagedSession,
        meta: SessionMeta,
        same_model: bool,
        same_permission: bool,
    ) -> None:
        # ACP cannot revert to an unset default model (`None`) and may silently ignore
        # permission relaxation rejections, so close the handle when rollback cannot be
        # verified on the remote engine.
        can_verify_model = same_model or meta.model is not None
        can_verify_permission = same_permission or managed.engine_kind != "acp"
        if not (can_verify_model and can_verify_permission):
            await self._close_hot_switch_resident(
                session_id=session_id, managed=managed, reason="hot switch rollback unverified"
            )
            return
        rollback_failed = False
        async with managed.send_lock:
            if self._host.sessions.get(session_id) is not managed:
                return
            try:
                if not same_model:
                    await managed.handle.set_model(meta.model)
                if not same_permission:
                    await managed.handle.set_permission_mode(meta.permission_mode)
            except BaseException:
                logger.warning("hot config switch rollback failed session_id=%s", session_id, exc_info=True)
                rollback_failed = True
        if rollback_failed:
            await self._close_hot_switch_resident(
                session_id=session_id, managed=managed, reason="hot switch rollback failed"
            )

    async def _apply_reconnect_switch(
        self,
        *,
        session_id: str,
        managed: ManagedSession,
        meta: SessionMeta,
        driver: AgentEngineDriver,
        runtime_source: ResolvedRuntimeSource,
        settings: dict[str, str],
        resolved_engine_kind: str,
        target_model: str | None,
        target_reasoning_effort: ReasoningEffort | None,
        effective_permission: PermissionMode,
        locale: str,
        resume_thread: str | None,
        target_account: str | None,
    ) -> ManagedSession:
        if await self._host.event_log_store.has_entries(session_id) and not driver.capabilities.supports_cold_resume:
            raise CapabilityUnsupportedError("cold_resume", engine_kind=driver.engine_kind)
        try:
            return await self._host._lifecycle.open_handle_for_session(
                session_id=session_id,
                project_name=meta.project_name,
                runtime_source=runtime_source,
                settings=settings,
                engine_kind=resolved_engine_kind,
                model=target_model,
                reasoning_effort=target_reasoning_effort,
                permission_mode=effective_permission,
                locale=locale,
                resume_thread_id=resume_thread,
                expected_account_ref=target_account,
                existing_channel=managed.channel,
                existing_allowed_rules=managed.session_allowed_rules,
            )
        except (
            EngineAccountMismatchError,
            MissingAgentConnectionError,
            AgentStartupError,
            CapabilityUnsupportedError,
        ):
            raise
        except (EngineError, OSError, TimeoutError, SQLAlchemyError, ValueError, RuntimeError, KeyError) as exc:
            raise SessionConfigSwitchError(f"reconnect config switch failed: {exc}") from exc

    async def _verify_offline_switch_account(
        self,
        *,
        session_id: str,
        meta: SessionMeta,
        driver: AgentEngineDriver,
        runtime_source: ResolvedRuntimeSource,
        settings: dict[str, str],
        resolved_engine_kind: str,
        target_model: str | None,
        target_reasoning_effort: ReasoningEffort | None,
        effective_permission: PermissionMode,
        locale: str,
        target_account: str | None,
    ) -> str | None:
        connection = runtime_source.connection
        api_binding = runtime_source.api_binding
        is_oauth = connection is not None and connection.auth_mode == "oauth"
        explicit_cli_path = get_explicit_cli_paths_from_settings(settings).get(resolved_engine_kind)
        live_account = await self._host._lifecycle.resolve_live_account_ref(driver, connection, explicit_cli_path)
        expected_account = target_account or (connection.account_ref if is_oauth and connection is not None else None)
        if is_oauth and expected_account and live_account is None:
            stderr_lines: list[str] = []

            def _on_identity_stderr(line: str) -> None:
                logger.warning("agent engine stderr (%s): %s", resolved_engine_kind, redact_diagnostic_text(line))
                if len(stderr_lines) < 200:
                    stderr_lines.append(line)

            identity_spec = EngineSessionSpec(
                explicit_cli_path=explicit_cli_path,
                session_id=session_id,
                project_name=meta.project_name,
                project_cwd=self._host._project_cwd(meta.project_name),
                data_root=self._host.data_root,
                user_id=DEFAULT_USER_ID,
                role="main",
                connection=connection,
                api_binding=api_binding,
                model=target_model,
                reasoning_effort=target_reasoning_effort,
                permission_mode=effective_permission,
                locale=locale,
                env_overrides=build_process_env_overrides(
                    api_binding=api_binding,
                    model=target_model,
                    role="main",
                ),
                pricing=runtime_source.pricing,
                on_stderr=_on_identity_stderr,
            )
            try:
                return await self._host._lifecycle.verify_live_account_via_initialize(
                    driver=driver,
                    spec=identity_spec,
                    expected_account_ref=expected_account,
                )
            except EngineAccountMismatchError:
                raise
            except (EngineError, OSError, TimeoutError, RuntimeError, ValueError) as exc:
                raise make_agent_startup_error(
                    exc,
                    project_name=meta.project_name,
                    session_id=session_id,
                    sdk_stderr="\n".join(stderr_lines),
                ) from exc
        self._host._lifecycle.verify_account_identity(target_account, live_account)
        return live_account

    async def _commit_config_switch(
        self,
        *,
        session_id: str,
        meta: SessionMeta,
        managed: ManagedSession | None,
        initial_epoch: int | None,
        new_managed: ManagedSession | None,
        switch_mode: SwitchMode,
        runtime_source: ResolvedRuntimeSource,
        target_source_kind: AgentSourceKind,
        target_connection_id: int | None,
        target_provider_id: str | None,
        target_credential_type: AgentCredentialType | None,
        target_credential_id: int | None,
        target_wire_protocol: WireProtocol | None,
        resolved_engine_kind: str,
        target_model: str | None,
        target_reasoning_effort: ReasoningEffort | None,
        effective_permission: PermissionMode,
        same_source: bool,
        same_model: bool,
        same_permission: bool,
        new_account_ref: str | None,
        clear_context: bool,
        defaults: AgentSessionConfig | None,
    ) -> int:
        api_binding = runtime_source.api_binding
        final_namespace = api_binding.state_namespace if api_binding is not None else None
        hot_applied = False
        commit_started = False

        def _ensure_switch_still_idle() -> None:
            if managed is not None:
                if (
                    self._host.sessions.get(session_id) is not managed
                    or managed._running_epoch != initial_epoch
                    or not managed.can_evict()
                ):
                    raise SessionBusyError(f"session {session_id} became busy during config switch")
            elif self._host.sessions.get(session_id) is not None:
                raise SessionBusyError(f"session {session_id} became active during config switch")

        try:
            async with managed.send_lock if managed is not None else contextlib.nullcontext():
                _ensure_switch_still_idle()
                if managed is not None and switch_mode == "hot":
                    hot_applied = True
                    await self._apply_hot_switch_locked(
                        managed=managed,
                        same_model=same_model,
                        same_permission=same_permission,
                        target_model=target_model,
                        effective_permission=effective_permission,
                    )
                    effective_permission = managed.handle.capabilities.resolve_permission_mode(effective_permission)
                    _ensure_switch_still_idle()
                commit_started = True
                updated = await self._host.meta_store.update_config(
                    session_id,
                    source_kind=target_source_kind,
                    connection_id=target_connection_id,
                    provider_id=target_provider_id,
                    credential_type=target_credential_type,
                    credential_id=target_credential_id,
                    wire_protocol=target_wire_protocol,
                    state_namespace=final_namespace,
                    model=target_model,
                    reasoning_effort=target_reasoning_effort,
                    permission_mode=effective_permission,
                    engine_kind=resolved_engine_kind,
                    account_ref=new_account_ref,
                    account_ref_provided=not same_source,
                    engine_thread_id=new_managed.handle.engine_thread_id if new_managed else None,
                    clear_context_usage=clear_context,
                    defaults=defaults,
                )
                if not updated:
                    raise FileNotFoundError(session_id)
                if managed is not None and PERMISSION_MODES.index(effective_permission) < PERMISSION_MODES.index(
                    managed.permission_mode
                ):
                    (new_managed or managed).session_allowed_rules.clear()
                if new_managed is not None and managed is not None:
                    self._host._lifecycle.install_resident(new_managed)
                elif managed is not None:
                    managed.agent_pricing = runtime_source.pricing
                    managed.billing_mode = runtime_source.billing_mode
                    managed.model = target_model
                    managed.reasoning_effort = target_reasoning_effort
                    managed.permissions.activate(effective_permission, managed.handle.capabilities)
                    if clear_context:
                        managed.context_usage_tracker = ContextUsageTracker(pricing=runtime_source.pricing)
                        managed.context_usage = None
                        managed.persisted_context_usage = None

                rev = self._host._config_revisions.get(session_id, 0) + 1
                self._host._config_revisions[session_id] = rev
                return rev
        except BaseException as exc:
            if new_managed is not None:
                await self._host._lifecycle.teardown_managed(new_managed)
            elif managed is not None and hot_applied:
                if commit_started:
                    # Once DB commit was entered, rollback could desync the live handle from a
                    # committed DB row (e.g. post-commit cancellation or unverified ACP revert);
                    # close the resident so the next turn reloads the persisted truth.
                    await self._close_hot_switch_resident(
                        session_id=session_id, managed=managed, reason="config commit failed"
                    )
                else:
                    await self._rollback_hot_apply(
                        session_id=session_id,
                        managed=managed,
                        meta=meta,
                        same_model=same_model,
                        same_permission=same_permission,
                    )
            if isinstance(exc, (SessionBusyError, SessionConfigSwitchError)):
                raise
            if isinstance(exc, Exception):
                raise make_agent_startup_error(
                    exc, project_name=meta.project_name, session_id=session_id, sdk_stderr=""
                ) from exc
            raise

    def _broadcast_session_config(
        self,
        *,
        session_id: str,
        rev: int,
        target_source_kind: AgentSourceKind,
        resolved_engine_kind: str,
        target_connection_id: int | None,
        target_provider_id: str | None,
        target_credential_type: AgentCredentialType | None,
        target_credential_id: int | None,
        target_wire_protocol: WireProtocol | None,
        target_model: str | None,
        target_reasoning_effort: ReasoningEffort | None,
        effective_permission: PermissionMode,
        driver: AgentEngineDriver,
        clear_context: bool,
        extra_broadcast: dict[str, Any] | None,
    ) -> None:
        channel = (
            self._host.sessions[session_id].channel
            if session_id in self._host.sessions
            else self._host._pending_channels.get(session_id)
        )
        if channel is None:
            return
        channel.broadcast(
            {
                "type": "session_config",
                "session_id": session_id,
                "config_epoch": self._host._config_epoch,
                "config_revision": rev,
                "source_kind": target_source_kind,
                "engine_kind": resolved_engine_kind,
                "connection_id": target_connection_id,
                "provider_id": target_provider_id,
                "credential_type": target_credential_type,
                "credential_id": target_credential_id,
                "wire_protocol": target_wire_protocol,
                "model": target_model,
                "reasoning_effort": target_reasoning_effort,
                "permission_mode": effective_permission,
                "capabilities": (
                    self._host.sessions[session_id].handle.capabilities
                    if session_id in self._host.sessions
                    else driver.capabilities
                ).model_dump(mode="json"),
                **(extra_broadcast or {}),
            }
        )
        if clear_context:
            channel.broadcast({"type": "context_usage", "session_id": session_id, "context_usage": None})
