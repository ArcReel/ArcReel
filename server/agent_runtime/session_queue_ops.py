"""Session turn submission, wakeup delivery, queued message operations, approvals, and interrupts."""

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from arcreel_catalog_core import ReasoningEffort
from lib.agent.permissions import DEFAULT_PERMISSION_MODE, PermissionMode
from lib.agent.protocols import AgentCredentialType, AgentSourceKind, WireProtocol
from lib.i18n import DEFAULT_LOCALE
from server.agent_runtime.driver import (
    ApprovalResolution,
    CapabilityUnsupportedError,
    EngineInputNotSentError,
    InputReceipt,
)
from server.agent_runtime.event_log import build_user_entry
from server.agent_runtime.models import (
    QueuedMessage,
    SessionMeta,
    SessionStatus,
    WithdrawalIntent,
)
from server.agent_runtime.session_models import (
    ManagedSession,
    QueuedMessageNotFoundError,
    QueuedMessageWithdrawalPendingError,
    SendNowOutcome,
    UnrecordedMessageError,
    WithdrawalOutcome,
    approval_rule_key,
    content_text,
    extract_title_from_content,
)
from server.agent_runtime.wakeup_delivery import (
    WAKEUP_CLIENT_KEY_PREFIX,
    wakeup_presentation_client_key,
)

if TYPE_CHECKING:
    from server.agent_runtime.session_manager import SessionManager

logger = logging.getLogger(__name__)


class SessionQueueOps:
    """Coordinate turn inputs, wakeups, queued message actions, approvals, questions, and interrupts."""

    def __init__(self, host: SessionManager) -> None:
        self._host = host

    async def send_new_session(
        self,
        project_name: str,
        content: str | list[dict[str, Any]],
        *,
        locale: str = DEFAULT_LOCALE,
        user_entry: dict[str, Any] | None = None,
        client_key: str | None = None,
        source_kind: AgentSourceKind = "direct",
        connection_id: int | None = None,
        provider_id: str | None = None,
        credential_type: AgentCredentialType | None = None,
        credential_id: int | None = None,
        wire_protocol: WireProtocol | None = None,
        engine_kind: str | None = None,
        state_namespace: str | None = None,
        model: str | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        permission_mode: PermissionMode = DEFAULT_PERMISSION_MODE,
        fork_parent_session_id: str | None = None,
        fork_anchor_uuid: str | None = None,
        title: str | None = None,
    ) -> str:
        """Create a brand-new ArcReel-owned session, open its engine handle, and send the first turn."""
        await self._host._lifecycle.evict_if_at_capacity()
        runtime_source, settings = await self._host._lifecycle.load_runtime_source_and_settings(
            source_kind=source_kind,
            connection_id=connection_id,
            provider_id=provider_id,
            credential_type=credential_type,
            credential_id=credential_id,
            wire_protocol=wire_protocol,
            engine_kind=engine_kind,
            state_namespace=state_namespace,
            model=model,
        )
        resolved_engine_kind = runtime_source.engine_kind
        resolved_model = model or runtime_source.model
        session_id = str(uuid4())
        entry = user_entry or build_user_entry(
            [{"type": "text", "text": content}] if isinstance(content, str) else content
        )
        resolved_title = title or extract_title_from_content(content)

        managed = await self._host._lifecycle.open_handle_for_session(
            session_id=session_id,
            project_name=project_name,
            runtime_source=runtime_source,
            settings=settings,
            engine_kind=resolved_engine_kind,
            model=resolved_model,
            reasoning_effort=reasoning_effort,
            permission_mode=permission_mode,
            locale=locale,
        )
        try:
            await self._host.meta_store.create(
                project_name,
                session_id,
                title=resolved_title,
                fork_parent_session_id=fork_parent_session_id,
                fork_anchor_uuid=fork_anchor_uuid,
                source_kind=managed.source_kind,
                engine_kind=managed.engine_kind,
                connection_id=managed.connection_id,
                provider_id=managed.provider_id,
                credential_type=managed.credential_type,
                credential_id=managed.credential_id,
                wire_protocol=managed.wire_protocol,
                state_namespace=managed.state_namespace,
                engine_thread_id=managed.handle.engine_thread_id,
                account_ref=managed.account_ref,
                permission_mode=managed.permission_mode,
                archived_readonly=False,
                model=resolved_model,
                reasoning_effort=reasoning_effort,
            )
            authoritative, _ = await self._host.event_log_store.append_user_entry(
                session_id,
                entry,
                client_key=client_key,
            )
            managed.initial_user_log_entry = authoritative
            managed.channel.broadcast({"type": "log_entry", "session_id": session_id, "entry": authoritative})

            cli_uuid = str(uuid4())
            managed.sent_message_entries[cli_uuid] = str(authoritative["uuid"])
            managed.last_user_prompt = content_text(content)
            managed.enter_running()
            await self._host.meta_store.update_status(session_id, "running")
            try:
                await managed.handle.send_message(content, message_uuid=cli_uuid)
            except EngineInputNotSentError:
                raise
            except BaseException:
                self._host._lifecycle.install_resident(managed)
                raise
        except BaseException:
            if self._host.sessions.get(session_id) is managed:
                raise
            await self._host._lifecycle.teardown_managed(managed)
            try:
                await self._host.event_log_store.delete_session(session_id)
            except SQLAlchemyError, OSError:
                logger.warning("rollback event log cleanup failed session_id=%s", session_id, exc_info=True)
            try:
                await self._host.meta_store.delete(session_id)
            except SQLAlchemyError, OSError:
                logger.warning("rollback session metadata cleanup failed session_id=%s", session_id, exc_info=True)
            raise

        self._host._lifecycle.install_resident(managed)
        return session_id

    async def send_message(
        self,
        session_id: str,
        content: str | list[dict[str, Any]],
        *,
        meta: SessionMeta,
        locale: str = DEFAULT_LOCALE,
        user_entry: dict[str, Any] | None = None,
        client_key: str | None = None,
        resumable: bool = True,
        fork_from_thread_id: str | None = None,
        fork_anchor_uuid: str | None = None,
    ) -> dict[str, Any]:
        managed = await self._host._lifecycle.ensure_resident(
            session_id,
            meta=meta,
            locale=locale,
            resumable=resumable,
            fork_from_thread_id=fork_from_thread_id,
            fork_anchor_uuid=fork_anchor_uuid,
        )
        async with managed.send_lock:
            if client_key:
                existing = await self._host.find_accepted_message(session_id, client_key)
                if existing is not None:
                    return existing

            entry = user_entry or build_user_entry(
                [{"type": "text", "text": content}] if isinstance(content, str) else content
            )
            cli_uuid = str(uuid4())
            if not meta.title:
                title = extract_title_from_content(content)
                if title:
                    try:
                        await self._host.meta_store.update_title(session_id, title)
                    except SQLAlchemyError, OSError:
                        logger.debug("persisting session title failed session_id=%s", session_id, exc_info=True)

            queued = None
            authoritative = None
            if managed.status == "running":
                queued = QueuedMessage(entry=entry, cli_uuid=cli_uuid, content=content, client_key=client_key)
            else:
                authoritative, created = await self._host.event_log_store.append_user_entry(
                    session_id, entry, client_key=client_key
                )
                if not created:
                    return {"entry": authoritative}

            uncertain: BaseException | None = None
            try:
                await managed.handle.send_message(content, message_uuid=cli_uuid)
            except EngineInputNotSentError:
                if authoritative is not None:
                    await self._host.event_log_store.retract_unsent_entry(session_id, authoritative["seq"])
                raise
            except BaseException as exc:
                uncertain = exc

            managed.sent_message_entries[cli_uuid] = str(entry["uuid"])
            if queued is not None:
                managed.queued_messages.append(queued)
                managed.channel.broadcast({"type": "queued_message", "op": "upsert", "message": queued.to_payload()})
                accepted = {"queued_message": queued.to_payload()}
            else:
                assert authoritative is not None
                managed.channel.broadcast({"type": "log_entry", "session_id": session_id, "entry": authoritative})
                managed.last_user_prompt = content_text(content)
                managed.enter_running()
                await self._host.meta_store.update_status(session_id, "running")
                accepted = {"entry": authoritative}
            if uncertain is not None:
                raise uncertain
            return accepted

    async def send_wakeup_message(
        self,
        session_id: str,
        content: str,
        *,
        meta: SessionMeta,
        client_key: str,
        user_entry: dict[str, Any],
        locale: str = DEFAULT_LOCALE,
    ) -> InputReceipt:
        """Deliver an autonomous completion wakeup and return the engine's explicit acceptance receipt."""
        managed = await self._host._lifecycle.ensure_resident(session_id, meta=meta, locale=locale, resumable=True)
        async with managed.send_lock:
            existing = await self._host.event_log_store.find_by_client_key(session_id, client_key)
            if existing is not None:
                return InputReceipt(message_uuid=str(existing.get("uuid") or ""), accepted_by_engine=True, queued=False)

            unrecorded = self._host._unrecorded_inputs.get(session_id, {})
            if client_key in unrecorded:
                accepted = unrecorded[client_key]
                if accepted is None:
                    raise UnrecordedMessageError(client_key)
                return InputReceipt(message_uuid=accepted.cli_uuid, accepted_by_engine=True)

            cli_uuid = str(uuid4())
            queued = QueuedMessage(entry=user_entry, cli_uuid=cli_uuid, content=content, client_key=client_key)
            receipt = await managed.handle.send_message(content, message_uuid=cli_uuid)
            managed.sent_message_entries[cli_uuid] = queued.id
            if receipt.accepted_by_engine and managed.status != "running":
                managed.last_user_prompt = content
                managed.enter_running()
                await self._host._event_loop.record_accepted_input(managed, queued)
                try:
                    await self._host.meta_store.update_status(session_id, "running")
                except SQLAlchemyError, OSError:
                    logger.exception("已接纳唤醒的会话状态写入失败 session_id=%s", session_id)
                return receipt

            managed.queued_messages.append(queued)
            managed.channel.broadcast({"type": "queued_message", "op": "upsert", "message": queued.to_payload()})
            return InputReceipt(message_uuid=cli_uuid, accepted_by_engine=False, queued=True)

    async def answer_user_question(self, session_id: str, question_id: str, answers: dict[str, str]) -> None:
        managed = self._host.sessions.get(session_id)
        if managed is None:
            raise FileNotFoundError(f"session {session_id} is not active")
        pending = managed.pending_questions.get(question_id)
        if pending is None:
            raise FileNotFoundError(f"pending question {question_id} not found")
        if not pending.answer_future.done():
            pending.answer_future.set_result(dict(answers))

    async def respond_approval(
        self,
        session_id: str,
        approval_id: str,
        resolution: ApprovalResolution,
    ) -> Literal["accepted", "rule_saved"]:
        managed = self._host.sessions.get(session_id)
        if managed is None:
            raise FileNotFoundError(f"session {session_id} is not active")
        pending = managed.pending_approvals.get(approval_id)
        if pending is None:
            raise FileNotFoundError(f"pending approval {approval_id} not found")
        if pending.submitting or pending.decision_future.done():
            raise FileNotFoundError(f"approval {approval_id} was already resolved")
        pending.submitting = True
        rule_key = approval_rule_key(pending.request.category, pending.request.tool_name)
        try:
            if resolution.decision == "allow_always":
                await self._host._lifecycle.persist_always_allowed_rule(rule_key)
                if pending.decision_future.done():
                    return "rule_saved"
        except (SQLAlchemyError, OSError, ValueError, RuntimeError) as exc:
            if not pending.decision_future.done():
                pending.decision_future.set_exception(exc)
            raise
        finally:
            pending.submitting = False
        if resolution.decision in ("allow_session", "allow_always"):
            managed.session_allowed_rules.add(rule_key)
        pending.decision_future.set_result(resolution)
        managed.channel.broadcast(
            {
                "type": "approval_resolved",
                "session_id": session_id,
                "approval_id": approval_id,
                "decision": resolution.decision,
            }
        )
        return "accepted"

    async def withdraw_queued_message(
        self,
        session_id: str,
        message_id: str,
        intent: WithdrawalIntent,
    ) -> tuple[WithdrawalOutcome, QueuedMessage | None]:
        managed = self._host.sessions.get(session_id)
        messages = managed.queued_messages if managed else self._host._pending_messages.get(session_id, [])
        queued = next((item for item in messages if item.id == message_id and not item.withdrawn), None)
        if queued is None:
            raise QueuedMessageNotFoundError(message_id)
        if queued.withdrawing:
            raise QueuedMessageWithdrawalPendingError(message_id)

        queued.withdrawal = intent
        if queued.state == "queued":
            if managed is None:
                raise QueuedMessageNotFoundError(message_id)
            if not managed.handle.capabilities.supports_queue_withdrawal:
                queued.withdrawal = None
                raise CapabilityUnsupportedError("queue_withdrawal", engine_kind=managed.engine_kind)
            queued.withdrawing = True
            try:
                cancelled = await managed.handle.cancel_queued_message(queued.cli_uuid)
            finally:
                queued.withdrawing = False
            if not cancelled:
                return "accepted", None
            if queued.withdrawn:
                return "withdrawn", queued

        queued.withdrawn = True
        if queued in messages:
            messages.remove(queued)
        channel = managed.channel if managed else self._host._pending_channels.get(session_id)
        if channel is not None:
            channel.broadcast(
                {
                    "type": "queued_message",
                    "op": "remove",
                    "id": queued.id,
                    "withdrawn": True,
                    "message": queued.to_payload() if intent == "edit" else None,
                }
            )
        self._host._notify_wakeup_release(session_id, queued)
        return "withdrawn", queued

    async def resend_queued_message(
        self,
        session_id: str,
        message_id: str,
        *,
        meta: SessionMeta,
        locale: str = DEFAULT_LOCALE,
    ) -> QueuedMessage:
        if not any(item["id"] == message_id for item in self._host.get_queued_messages_snapshot(session_id)):
            raise QueuedMessageNotFoundError(message_id)
        managed = await self._host._lifecycle.ensure_resident(session_id, meta=meta, locale=locale)
        async with managed.send_lock:
            queued = managed.find_queued_message(message_id=message_id)
            if queued is None or queued.withdrawn:
                raise QueuedMessageNotFoundError(message_id)
            if queued.state == "queued":
                return queued
            recorded = queued.client_key and await self._host.event_log_store.find_by_client_key(
                session_id, queued.client_key
            )
            if not recorded and queued.client_key and queued.client_key.startswith(WAKEUP_CLIENT_KEY_PREFIX):
                delivery_id = queued.client_key.removeprefix(WAKEUP_CLIENT_KEY_PREFIX)
                recorded = await self._host.event_log_store.find_by_client_key(
                    session_id, wakeup_presentation_client_key(delivery_id)
                )
            if recorded:
                managed.queued_messages.remove(queued)
                managed.channel.broadcast({"type": "queued_message", "op": "remove", "id": queued.id})
                raise QueuedMessageNotFoundError(message_id)
            await self.redeliver(managed, queued)
            return queued

    async def redeliver(
        self, managed: ManagedSession, queued: QueuedMessage, *, priority: Literal["now"] | None = None
    ) -> None:
        managed.sent_message_entries[queued.cli_uuid] = queued.id
        queued.state = "queued"
        try:
            await managed.handle.send_message(queued.content, message_uuid=queued.cli_uuid, priority=priority)
        except EngineInputNotSentError:
            managed.sent_message_entries.pop(queued.cli_uuid, None)
            queued.state = "unsent"
            self._host._notify_wakeup_release(managed.session_id, queued)
            raise
        finally:
            managed.channel.broadcast({"type": "queued_message", "op": "upsert", "message": queued.to_payload()})

    def confirm_send_now_withdrawal(self, managed: ManagedSession, queued: QueuedMessage) -> None:
        managed.sent_message_entries.pop(queued.cli_uuid, None)
        queued.cli_uuid = str(uuid4())
        queued.state = "unsent"
        queued.withdrawal = None
        sid = managed.session_id
        resident = self._host.sessions.get(sid)
        if resident is not managed:
            messages = resident.queued_messages if resident else self._host._pending_messages.setdefault(sid, [])
            messages.append(queued)
            unknown = self._host._unrecorded_inputs.get(sid, {})
            if queued.client_key is not None and unknown.get(queued.client_key) is None:
                unknown.pop(queued.client_key, None)
                if not unknown:
                    self._host._unrecorded_inputs.pop(sid, None)
        channel = resident.channel if resident else self._host._pending_channels.get(sid)
        if channel is not None:
            channel.broadcast({"type": "queued_message", "op": "upsert", "message": queued.to_payload()})

    async def send_queued_message_now(
        self,
        session_id: str,
        message_id: str,
        *,
        before_deliver: Callable[[], Awaitable[SessionMeta]] | None = None,
    ) -> SendNowOutcome:
        managed = self._host.sessions.get(session_id)
        if managed is None:
            raise QueuedMessageNotFoundError(message_id)
        queued = managed.find_queued_message(message_id=message_id)
        if queued is None or queued.withdrawn:
            raise QueuedMessageNotFoundError(message_id)
        if before_deliver is not None:
            await before_deliver()
        if self._host.sessions.get(session_id) is not managed or queued not in managed.queued_messages:
            raise QueuedMessageNotFoundError(message_id)
        if queued.withdrawing:
            raise QueuedMessageWithdrawalPendingError(message_id)
        if queued.state == "queued" and not managed.handle.capabilities.supports_queue_withdrawal:
            raise CapabilityUnsupportedError("queue_withdrawal", engine_kind=managed.engine_kind)
        queued.withdrawal = "send_now"
        queued.withdrawing = True
        try:
            cancelled = queued.state == "unsent" or await managed.handle.cancel_queued_message(queued.cli_uuid)
            async with managed.send_lock:
                if queued not in managed.queued_messages:
                    return "accepted"
                if queued.state == "queued":
                    if not cancelled:
                        return "accepted"
                    self.confirm_send_now_withdrawal(managed, queued)
                if self._host.sessions.get(session_id) is not managed:
                    raise EngineInputNotSentError("Engine disconnected before redelivery")
                queued.withdrawal = None
                await self.redeliver(managed, queued, priority="now")
            return "sent"
        finally:
            queued.withdrawing = False

    async def interrupt_session(self, session_id: str) -> SessionStatus:
        managed = self._host.sessions.get(session_id)
        if managed is None:
            meta = await self._host.meta_store.get(session_id)
            return meta.status if meta is not None else "idle"
        async with managed.send_lock:
            if managed.status != "running" or managed.interrupt_requested:
                return managed.status
            if not managed.handle.capabilities.supports_interrupt:
                raise CapabilityUnsupportedError("interrupt", engine_kind=managed.engine_kind)
            managed.interrupt_requested = True
            try:
                await managed.handle.interrupt()
            except BaseException:
                managed.interrupt_requested = False
                raise
            return managed.status
