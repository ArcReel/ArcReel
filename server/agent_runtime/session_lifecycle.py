"""Handle opening, account verification, resident installation, eviction, and teardown."""

import asyncio
import contextlib
import logging
import time
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from arcreel_catalog_core import ReasoningEffort
from lib.agent.permissions import SESSION_ALLOWABLE_CATEGORIES, ApprovalCategory, PermissionMode
from lib.agent.protocols import AgentCredentialType, AgentSourceKind, WireProtocol
from lib.agent.session_config import (
    CrossEngineSwitchUnsupportedError,
    MissingAgentError,
    ResolvedRuntimeSource,
    evaluate_agent_model_capability,
    resolve_session_runtime_source,
)
from lib.config.repository import SystemSettingRepository
from lib.db.base import DEFAULT_USER_ID
from lib.db.models.agent import Agent
from lib.infra.logging_utils import redact_diagnostic_text
from lib.project.project_manager import ProjectManager
from server.agent_runtime.auth_probe_cache import probe_driver_auth, record_driver_account_ref
from server.agent_runtime.authorization import SessionPermissions
from server.agent_runtime.cli_manager import get_explicit_cli_paths_from_settings
from server.agent_runtime.context_usage import ContextUsageTracker
from server.agent_runtime.driver import (
    AgentEngineDriver,
    ApprovalRequest,
    ApprovalResolution,
    CapabilityUnsupportedError,
    EngineAccountMismatchError,
    EngineConnectionError,
    EngineError,
    EngineSessionSpec,
)
from server.agent_runtime.drivers.base import cancel_and_drain_tasks
from server.agent_runtime.entry_pipeline import SessionEntryPipeline
from server.agent_runtime.models import SessionMeta
from server.agent_runtime.session_models import (
    ManagedSession,
    PendingApproval,
    PendingQuestion,
    SessionArchivedError,
    SessionBusyError,
    SessionCapacityError,
    build_append_system_prompt,
    build_process_env_overrides,
    credential_fingerprint_async,
    load_session_mcp_servers,
    make_agent_startup_error,
    same_credential_fingerprint,
)
from server.agent_runtime.usage_extraction import TurnUsageMeter
from server.services.decision_service import active_target
from server.services.sse_channel import SseChannel

if TYPE_CHECKING:
    from server.agent_runtime.session_manager import SessionManager

logger = logging.getLogger(__name__)


class SessionLifecycle:
    """Own handle opening, resident installation, capacity/idle eviction, and teardown."""

    def __init__(self, host: SessionManager) -> None:
        self._host = host

    def _idle_cutoff(self, managed: ManagedSession) -> float:
        timeout = self._host.idle_timeout_seconds
        if timeout is None:
            if managed.channel.subscriber_count:
                timeout = 12 * 60 * 60
            else:
                timeout = 120 if managed.handle.capabilities.supports_cold_resume else 1800
        return time.monotonic() - timeout

    async def evict_idle_sessions(self) -> None:
        for managed in list(self._host.sessions.values()):
            if managed.can_evict(idle_before=self._idle_cutoff(managed)):
                await self.close_resident(managed, reason="idle timeout", only_if_idle=True, check_timeout=True)

    async def evict_if_at_capacity(self, *, excluding: str | None = None) -> None:
        # An explicit host limit is optional. Legacy persisted settings are ignored.
        max_sessions = self._host.max_sessions
        if max_sessions is None:
            return
        while len(self._host.sessions) >= max_sessions:
            candidates = (m for sid, m in self._host.sessions.items() if sid != excluding and m.can_evict())
            oldest = min(candidates, key=lambda m: m.last_activity, default=None)
            if oldest is None:
                raise SessionCapacityError("all session slots are busy")
            await self.close_resident(oldest, reason="capacity eviction", only_if_idle=True)

    async def load_runtime_source_and_settings(
        self,
        *,
        source_kind: AgentSourceKind = "direct",
        agent_id: int | None = None,
        provider_id: str | None = None,
        credential_type: AgentCredentialType | None = None,
        credential_id: int | None = None,
        wire_protocol: WireProtocol | None = None,
        engine_kind: str | None = None,
        state_namespace: str | None = None,
        model: str | None = None,
    ) -> tuple[ResolvedRuntimeSource, dict[str, str]]:
        factory = self._host._db_session_factory()
        async with factory() as db:
            settings = await SystemSettingRepository(db).get_all()
            source = await resolve_session_runtime_source(
                db,
                source_kind=source_kind,
                agent_id=agent_id,
                provider_id=provider_id,
                credential_type=credential_type,
                credential_id=credential_id,
                wire_protocol=wire_protocol,
                engine_kind=engine_kind,
                state_namespace=state_namespace,
                model=model,
            )
            return source, settings

    async def resolve_live_account_ref(
        self,
        driver: AgentEngineDriver,
        connection: Agent | None,
        instance_cli_path: str | None,
    ) -> str | None:
        if connection is None:
            return None
        if connection.source_kind != "oauth":
            return connection.account_ref
        try:
            probe = await probe_driver_auth(
                self._host.drivers,
                driver,
                cli_path=connection.cli_path or instance_cli_path,
                state_dir=connection.state_dir,
                require_metadata=False,
                require_rate_limits=False,
                require_version=False,
            )
            if probe.logged_in and probe.account_ref:
                return probe.account_ref
        except EngineError, OSError, TimeoutError, RuntimeError, ValueError, OverflowError:
            logger.debug("探测订阅账号身份失败 engine=%s", driver.engine_kind, exc_info=True)
        return None

    @staticmethod
    def note_account_change(expected_account_ref: str | None, actual_account_ref: str | None) -> None:
        if expected_account_ref and actual_account_ref != expected_account_ref:
            logger.warning(
                "Session subscription account changed (expected=%s actual=%s); continuing with current login",
                expected_account_ref,
                actual_account_ref,
            )

    def _issue_mcp_token(
        self,
        session_id: str,
        project_name: str,
        permissions: SessionPermissions,
        user_id: str,
        locale: str,
        *,
        engine_kind: str = "unknown",
    ) -> tuple[str | None, str | None]:
        if self._host._mcp_token_registry is None or self._host._mcp_url_provider is None:
            return None, None
        try:
            mcp_url = self._host._mcp_url_provider()
            issued = self._host._mcp_token_registry.issue(
                session_id=session_id,
                project_name=project_name,
                data_root=self._host.data_root,
                user_id=user_id,
                role="main",
                locale=locale,
                permissions=permissions,
                engine_kind=engine_kind,
            )
            return mcp_url, issued.token
        except RuntimeError, ValueError, OSError:
            logger.warning("无法签发会话级回环 MCP 令牌，降级为无 MCP 启动 session_id=%s", session_id, exc_info=True)
            return None, None

    def _make_interactive_handlers(
        self,
        session_id: str,
        managed_holder: list[ManagedSession],
    ):
        async def _settle_after_response(managed: ManagedSession) -> None:
            self._host.notify_activity(session_id)
            if (
                managed.deferred_idle
                and not managed.interrupt_requested
                and self._host.sessions.get(session_id) is managed
            ):
                await self._host._event_loop.settle_turn_idle(managed)

        async def _on_question(payload: dict[str, Any]) -> dict[str, str]:
            managed = managed_holder[0]
            question_id = str(payload.get("question_id") or f"q-{uuid4().hex[:12]}")
            normalized_payload = {
                **payload,
                "question_id": question_id,
                "session_id": session_id,
            }
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[dict[str, str]] = loop.create_future()
            managed.pending_questions[question_id] = PendingQuestion(
                question_id=question_id,
                payload=normalized_payload,
                answer_future=fut,
            )
            managed.channel.broadcast({"type": "ask_user_question", **normalized_payload})
            self._host.notify_activity(session_id)
            try:
                return await fut
            finally:
                managed.pending_questions.pop(question_id, None)
                await _settle_after_response(managed)

        async def _on_approval(request: ApprovalRequest) -> ApprovalResolution:
            managed = managed_holder[0]
            # A driver callback may arrive between the interrupted result and idle.
            if not request.delegated_session_id and (managed.turn_result or {}).get("session_status") == "interrupted":
                return ApprovalResolution(decision="deny")
            request = request.model_copy(update={"session_id": session_id})
            if request.category in SESSION_ALLOWABLE_CATEGORIES and request.category in managed.session_allowed_rules:
                return ApprovalResolution(decision="allow_once")

            loop = asyncio.get_running_loop()
            fut: asyncio.Future[ApprovalResolution] = loop.create_future()
            managed.pending_approvals[request.approval_id] = PendingApproval(
                approval_id=request.approval_id,
                request=request,
                decision_future=fut,
            )
            managed.channel.broadcast(
                {
                    "type": "approval",
                    "session_id": session_id,
                    "approval": request.model_dump(mode="json"),
                }
            )
            self._host.notify_activity(session_id)
            try:
                return await fut
            except BaseException:
                if fut.cancelled() or not fut.done() or fut.exception() is not None:
                    managed.channel.broadcast(
                        {
                            "type": "approval_resolved",
                            "session_id": session_id,
                            "approval_id": request.approval_id,
                            "decision": "cancelled",
                        }
                    )
                raise
            finally:
                managed.pending_approvals.pop(request.approval_id, None)
                await _settle_after_response(managed)

        return _on_question, _on_approval

    async def open_handle_for_session(
        self,
        *,
        session_id: str,
        project_name: str,
        runtime_source: ResolvedRuntimeSource,
        settings: dict[str, str],
        engine_kind: str,
        model: str | None,
        reasoning_effort: ReasoningEffort | None,
        permission_mode: PermissionMode,
        locale: str,
        user_id: str = DEFAULT_USER_ID,
        resume_thread_id: str | None = None,
        fork_from_thread_id: str | None = None,
        fork_anchor_uuid: str | None = None,
        expected_account_ref: str | None = None,
        existing_channel: SseChannel | None = None,
        existing_allowed_rules: set[ApprovalCategory] | None = None,
    ) -> ManagedSession:
        connection = runtime_source.connection
        api_binding = runtime_source.api_binding
        driver = self._host.drivers.require(engine_kind)
        effective_permission = driver.capabilities.resolve_permission_mode(permission_mode)
        is_oauth = connection is not None and connection.source_kind == "oauth"
        explicit_cli_path = get_explicit_cli_paths_from_settings(settings).get(driver.engine_kind)
        live_account_ref = await self.resolve_live_account_ref(driver, connection, explicit_cli_path)
        if live_account_ref is not None or not is_oauth:
            self.note_account_change(expected_account_ref, live_account_ref)

        project_cwd = self._host._project_cwd(project_name)
        await asyncio.to_thread(lambda: ProjectManager(self._host.data_root).sync_session_profile(project_cwd))
        pricing = runtime_source.pricing
        if reasoning_effort is None:
            reasoning_effort = evaluate_agent_model_capability(
                provider_id=pricing.provider_id, model=model, entry_binding=pricing.entry_binding
            ).default_effort
        billing_mode = runtime_source.billing_mode
        env_overrides = build_process_env_overrides(api_binding=api_binding, model=model, role="main")

        stderr_lines: list[str] = []

        def _on_stderr(line: str) -> None:
            logger.warning("agent engine stderr (%s): %s", engine_kind, redact_diagnostic_text(line))
            if len(stderr_lines) < 200:
                stderr_lines.append(line)

        managed_holder: list[ManagedSession] = []
        on_question, on_approval = self._make_interactive_handlers(session_id, managed_holder)

        permissions = SessionPermissions(mode=effective_permission, prompt=on_approval, ready=False)
        mcp_url, mcp_token = self._issue_mcp_token(
            session_id, project_name, permissions, user_id, locale, engine_kind=driver.engine_kind
        )
        handle = None
        self._host.starting.add(session_id)
        try:
            effective_mcp_servers = await load_session_mcp_servers(
                self._host._db_session_factory(),
                data_root=self._host.data_root,
                project_name=project_name,
                session_id=session_id,
                user_id=user_id,
            )

            prompt = partial(
                build_append_system_prompt,
                decision_target=await active_target(),
                project_name=project_name,
                project_cwd=project_cwd,
                data_root=self._host.data_root,
                locale=locale,
                user_id=user_id,
            )
            deferred = driver.engine_kind == "acp"
            spec = EngineSessionSpec(
                session_id=session_id,
                project_name=project_name,
                project_cwd=project_cwd,
                data_root=self._host.data_root,
                user_id=user_id,
                role="main",
                agent_id=runtime_source.agent_id,
                connection=connection,
                api_binding=api_binding,
                model=model,
                reasoning_effort=reasoning_effort,
                permission_mode=effective_permission,
                locale=locale,
                mcp_url=mcp_url,
                mcp_bearer_token=mcp_token,
                mcp_servers=effective_mcp_servers,
                explicit_cli_path=explicit_cli_path,
                resume_thread_id=resume_thread_id,
                fork_from_thread_id=fork_from_thread_id,
                fork_anchor_uuid=fork_anchor_uuid,
                append_system_prompt="" if deferred else await asyncio.to_thread(prompt),
                deferred_system_prompt=prompt if deferred else None,
                deferred_runtime_context=partial(prompt, compact=True) if deferred else None,
                env_overrides=env_overrides,
                pricing=pricing,
                on_stderr=_on_stderr,
                on_question=on_question,
                on_approval=permissions.engine_approval,
            )

            if is_oauth and live_account_ref is not None:
                spec = replace(spec, verified_account_ref=live_account_ref)

            handle = await driver.open_session(spec)
            fingerprint = await credential_fingerprint_async(api_binding)
            channel = existing_channel or self._host._get_or_create_channel(session_id)
            managed = ManagedSession(
                session_id=session_id,
                handle=handle,
                engine_kind=driver.engine_kind,
                project_name=project_name,
                channel=channel,
                session_allowed_rules=set(existing_allowed_rules or ()),
                agent_pricing=pricing,
                billing_mode=billing_mode,
                credential_fingerprint=fingerprint,
                source_kind=runtime_source.source_kind,
                agent_id=runtime_source.agent_id,
                provider_id=api_binding.provider_id if api_binding is not None else None,
                credential_type=api_binding.credential_type if api_binding is not None else None,
                credential_id=api_binding.credential_id if api_binding is not None else None,
                wire_protocol=api_binding.wire_protocol if api_binding is not None else None,
                state_namespace=api_binding.state_namespace if api_binding is not None else None,
                account_ref=live_account_ref,
                permissions=permissions,
                model=model,
                reasoning_effort=reasoning_effort,
                mcp_token=mcp_token,
                usage_meter=TurnUsageMeter(resumed=bool(resume_thread_id)),
                context_usage_tracker=ContextUsageTracker(pricing=pricing),
            )
            managed.entry_pipeline = SessionEntryPipeline(
                self._host.event_log_store,
                session_id_provider=lambda: session_id,
                broadcast=channel.broadcast,
                project_name_provider=lambda: project_name,
            )
            managed_holder.append(managed)

            await handle.start()
            managed.reasoning_effort = getattr(handle, "active_reasoning_effort", managed.reasoning_effort)
            permissions.activate(permission_mode, handle.capabilities)
            if permissions.fallback_reason:
                managed.session_allowed_rules.clear()
            actual_account_ref = (handle.account_ref or live_account_ref) if is_oauth else live_account_ref
            if is_oauth and connection is not None and handle.account_ref:
                record_driver_account_ref(
                    self._host.drivers,
                    driver,
                    account_ref=handle.account_ref,
                    cli_path=connection.cli_path or explicit_cli_path,
                    state_dir=connection.state_dir,
                )
            self.note_account_change(expected_account_ref, actual_account_ref)
            managed.account_ref = actual_account_ref or expected_account_ref
        except BaseException as exc:
            self._abort_startup(session_id)
            if self._host._mcp_token_registry is not None and mcp_token:
                self._host._mcp_token_registry.revoke(mcp_token)
            if handle is not None:
                try:
                    await handle.close()
                except EngineError, OSError, TimeoutError, RuntimeError:
                    logger.debug("failed closing handle after startup error session_id=%s", session_id, exc_info=True)
            if isinstance(exc, (EngineAccountMismatchError, CapabilityUnsupportedError)) or not isinstance(
                exc, Exception
            ):
                raise
            raise make_agent_startup_error(
                exc,
                project_name=project_name,
                session_id=session_id,
                sdk_stderr="\n".join(stderr_lines),
            ) from exc

        # Keep the channel pinned across the caller's metadata writes until install or rollback.
        return managed

    def _abort_startup(self, session_id: str) -> None:
        self._host.starting.discard(session_id)
        pending = self._host._pending_channels.get(session_id)
        if pending is not None and not pending.has_subscribers:
            self._host._pending_channels.pop(session_id)

    def install_resident(self, managed: ManagedSession) -> None:
        self._host.starting.discard(managed.session_id)
        if self._host._pending_channels.get(managed.session_id) is managed.channel:
            self._host._pending_channels.pop(managed.session_id)
        self._host.sessions[managed.session_id] = managed
        managed._event_task = asyncio.create_task(
            self._host._event_loop.consume_handle_events(managed),
            name=f"agent-events-{managed.session_id[:8]}",
        )
        if managed.status == "running":
            self._host.notify_activity(managed.session_id)

    def revoke_mcp_token(self, managed: ManagedSession) -> None:
        if self._host._mcp_token_registry is not None and managed.mcp_token:
            self._host._mcp_token_registry.revoke(managed.mcp_token)
        managed.mcp_token = None
        managed.permissions.closed = True

    async def ensure_resident(
        self,
        session_id: str,
        *,
        meta: SessionMeta,
        locale: str,
        resumable: bool = True,
        fork_from_thread_id: str | None = None,
        fork_anchor_uuid: str | None = None,
    ) -> ManagedSession:
        if meta.archived_readonly:
            raise SessionArchivedError(session_id)
        resident = self._host.sessions.get(session_id)
        if resident is None:
            await self.evict_if_at_capacity(excluding=session_id)
        elif meta.source_kind != "provider" and meta.agent_id is None:
            async with resident.send_lock:
                if (current := self._host.sessions.get(session_id)) is not None:
                    return current

        try:
            runtime_source, settings = await self.load_runtime_source_and_settings(
                source_kind=meta.source_kind,
                agent_id=meta.agent_id,
                provider_id=meta.provider_id,
                credential_type=meta.credential_type,
                credential_id=meta.credential_id,
                wire_protocol=meta.wire_protocol,
                engine_kind=meta.engine_kind,
                state_namespace=meta.state_namespace,
                model=meta.model,
            )
        except MissingAgentError:
            if resident is not None:
                async with resident.send_lock:
                    if self._host.sessions.get(session_id) is not resident or resident.status == "running":
                        raise
                    self.detach_resident(resident)
                await self.teardown_managed(resident)
            raise

        expected_fingerprint = (
            await credential_fingerprint_async(runtime_source.api_binding)
            if resident is not None and meta.source_kind == "provider"
            else None
        )
        async with resident.send_lock if resident else contextlib.nullcontext():
            current = self._host.sessions.get(session_id)
            if current is not None:
                credential_changed = meta.source_kind == "provider" and not same_credential_fingerprint(
                    current.credential_fingerprint, expected_fingerprint
                )
                if credential_changed and current.status == "running":
                    raise SessionBusyError(
                        "Credential was updated while a turn is running; retry once the current turn finishes."
                    )
                if current is not resident or not credential_changed:
                    return current
                if (
                    not current.handle.capabilities.supports_cold_resume
                    and await self._host.event_log_store.has_entries(session_id)
                ):
                    return current
            else:
                # A database outage may have outlasted both the idle and teardown reconciliation.
                await self._host.reconcile_inputs(session_id)
            managed = await self.resume_resident(
                session_id,
                meta,
                runtime_source,
                settings,
                locale=locale,
                resumable=resumable,
                fork_from_thread_id=fork_from_thread_id,
                fork_anchor_uuid=fork_anchor_uuid,
                resident=current,
            )
            if current is not None:
                self.detach_resident(current)
            self.install_resident(managed)
        if current is not None:
            await self.teardown_managed(current, close_channel=False)
        return managed

    async def resume_resident(
        self,
        session_id: str,
        meta: SessionMeta,
        runtime_source: ResolvedRuntimeSource,
        settings: dict[str, str],
        *,
        locale: str,
        resumable: bool,
        fork_from_thread_id: str | None,
        fork_anchor_uuid: str | None,
        resident: ManagedSession | None,
    ) -> ManagedSession:
        engine_kind = runtime_source.engine_kind
        driver = self._host.drivers.require(engine_kind)
        resume_thread_id = meta.engine_thread_id if resumable and not fork_from_thread_id else None

        bound_engine = meta.engine_kind
        if (resume_thread_id or fork_from_thread_id) and bound_engine not in (None, "legacy_sdk", engine_kind):
            raise CrossEngineSwitchUnsupportedError(current_engine=bound_engine, target_engine=engine_kind)

        if resumable and not fork_from_thread_id and await self._host.event_log_store.has_entries(session_id):
            if not driver.capabilities.supports_cold_resume:
                raise CapabilityUnsupportedError("cold_resume", engine_kind=driver.engine_kind)
            if not resume_thread_id:
                exc = EngineConnectionError("Cannot restore recorded history without a native thread binding")
                raise make_agent_startup_error(exc, project_name=meta.project_name, session_id=session_id) from exc

        managed = await self.open_handle_for_session(
            session_id=session_id,
            project_name=meta.project_name,
            runtime_source=runtime_source,
            settings=settings,
            engine_kind=engine_kind,
            model=meta.model,
            reasoning_effort=meta.reasoning_effort,
            permission_mode=meta.permission_mode,
            locale=locale,
            user_id=meta.user_id,
            resume_thread_id=resume_thread_id,
            fork_from_thread_id=fork_from_thread_id,
            fork_anchor_uuid=fork_anchor_uuid,
            expected_account_ref=meta.account_ref,
            existing_channel=resident.channel if resident else None,
            existing_allowed_rules=resident.session_allowed_rules if resident else None,
        )
        managed.last_outcome = meta.last_outcome
        try:
            conn = runtime_source.connection
            account_changed = (
                not meta.archived_readonly
                and bool(managed.account_ref)
                and (
                    (bool(meta.account_ref) and managed.account_ref != meta.account_ref)
                    or (
                        conn is not None
                        and conn.source_kind == "oauth"
                        and bool(conn.account_ref)
                        and conn.account_ref != managed.account_ref
                    )
                )
            )
            if (
                managed.handle.engine_thread_id
                or managed.account_ref
                or managed.permission_mode != meta.permission_mode
            ):
                updated = await self._host.meta_store.update_engine_binding(
                    session_id,
                    engine_thread_id=managed.handle.engine_thread_id,
                    account_ref=managed.account_ref,
                    engine_kind=managed.engine_kind,
                    permission_mode=managed.permission_mode,
                )
                if not updated:
                    raise FileNotFoundError(session_id)
            effort_changed = managed.reasoning_effort != meta.reasoning_effort
            if (
                managed.permissions.fallback_reason
                or managed.handle.capabilities != driver.capabilities
                or account_changed
                or effort_changed
            ):
                rev = self._host.config_revision(session_id) + 1
                self._host._config_revisions[session_id] = rev
                managed.channel.broadcast(
                    {
                        "type": "session_config",
                        "session_id": session_id,
                        "config_epoch": self._host.config_epoch,
                        "config_revision": rev,
                        **meta.config_payload(),
                        "reasoning_effort": managed.reasoning_effort,
                        "engine_kind": managed.engine_kind,
                        "permission_mode": managed.permission_mode,
                        "permission_fallback_reason": managed.permissions.fallback_reason,
                        "account_changed": account_changed,
                        "capabilities": managed.handle.capabilities.model_dump(mode="json"),
                    }
                )
        except BaseException as exc:
            await self.teardown_managed(managed)
            if isinstance(exc, Exception):
                raise make_agent_startup_error(exc, project_name=meta.project_name, session_id=session_id) from exc
            raise
        return managed

    @staticmethod
    def _cancel_interactions(managed: ManagedSession) -> None:
        for pq in list(managed.pending_questions.values()):
            if not pq.answer_future.done():
                pq.answer_future.cancel()
        managed.pending_questions.clear()
        for pa in list(managed.pending_approvals.values()):
            if not pa.decision_future.done():
                pa.decision_future.cancel()
        managed.pending_approvals.clear()

    def detach_resident(self, managed: ManagedSession) -> None:
        sid = managed.session_id
        if self._host.sessions.get(sid) is not managed:
            return
        if managed.attention():
            self._cancel_interactions(managed)
        self._host.notify_activity(sid, detached=True)
        self._host.sessions.pop(sid)
        if managed.channel.has_subscribers:
            self._host._pending_channels[sid] = managed.channel
        for message in managed.awaiting_receipts.values():
            self._host._notify_wakeup_release(sid, message)

    async def close_session(self, session_id: str, *, reason: str = "") -> None:
        managed = self._host.sessions.get(session_id)
        if managed is not None:
            await self.close_resident(managed, reason=reason)

    async def close_resident(
        self,
        managed: ManagedSession,
        *,
        reason: str,
        only_if_idle: bool = False,
        check_timeout: bool = False,
    ) -> None:
        async with managed.send_lock:
            if self._host.sessions.get(managed.session_id) is not managed:
                return
            if only_if_idle and not managed.can_evict(
                idle_before=self._idle_cutoff(managed) if check_timeout else None
            ):
                return
            was_running = managed.status == "running"
            await self._host._event_loop.settle_disconnected_turn(managed)
            self.detach_resident(managed)
        logger.debug("关闭会话 session_id=%s reason=%s", managed.session_id, reason)
        await self.teardown_managed(managed, interrupt_first=was_running)

    async def teardown_managed(
        self, managed: ManagedSession, *, close_channel: bool = False, interrupt_first: bool = False
    ) -> None:
        if managed._event_task is None:  # The candidate was rolled back before installation.
            self._abort_startup(managed.session_id)
        self.revoke_mcp_token(managed)
        self._cancel_interactions(managed)
        try:
            if managed.accepted_pending_log or any(not msg.wakeup for msg in managed.awaiting_receipts.values()):
                await self._host.reconcile_inputs(managed.session_id, owner=managed)
        except Exception:
            # Persisted inputs can still be reconciled on startup. Do not abort shutdown of other sessions.
            logger.exception("拆卸会话时输入对账失败 session_id=%s", managed.session_id)
        finally:
            await self._close_handle(managed, close_channel=close_channel, interrupt_first=interrupt_first)

    async def _close_handle(self, managed: ManagedSession, *, close_channel: bool, interrupt_first: bool) -> None:
        try:
            await managed.handle.close(interrupt_first=interrupt_first or managed.status == "running")
        except EngineError, OSError, TimeoutError, RuntimeError:
            logger.debug("handle close failed during teardown session_id=%s", managed.session_id, exc_info=True)

        if (
            managed._event_task is not None
            and managed._event_task is not asyncio.current_task()
            and not managed._event_task.done()
        ):
            await cancel_and_drain_tasks((managed._event_task,))

        if close_channel:
            managed.channel.end_streams()

    async def shutdown_gracefully(self) -> None:
        self._host.stop_streams()
        if self._host._patrol_task is not None and not self._host._patrol_task.done():
            await cancel_and_drain_tasks((self._host._patrol_task,))
        for sid in list(self._host.sessions):
            await self.close_session(sid, reason="server shutdown")
        self._host._pending_channels.clear()
        self._host._unrecorded_wakeups.clear()
