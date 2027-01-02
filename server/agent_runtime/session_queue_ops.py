"""Session turn submission, wakeup delivery, queued message operations, approvals, and interrupts."""

import logging
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from arcreel_catalog_core import ReasoningEffort
from lib.agent.permissions import DEFAULT_PERMISSION_MODE, SESSION_ALLOWABLE_CATEGORIES, PermissionMode
from lib.agent.protocols import AgentCredentialType, AgentSourceKind, WireProtocol
from lib.db.base import DEFAULT_USER_ID
from lib.db.models.session import SessionInput
from lib.i18n import DEFAULT_LOCALE
from lib.infra.api_errors import ConflictError, UnprocessableError
from lib.infra.async_thread import settle_transaction
from server.agent_runtime.driver import (
    ApprovalResolution,
    CapabilityUnsupportedError,
    EngineInputNotSentError,
    InputReceipt,
    SkillInvocation,
    SkillUnavailableError,
)
from server.agent_runtime.event_log import build_user_entry
from server.agent_runtime.models import (
    InFlightInput,
    SessionMeta,
    SessionStatus,
)
from server.agent_runtime.session_inputs import payload
from server.agent_runtime.session_models import (
    ManagedSession,
    QueuedMessageNotFoundError,
    content_text,
    extract_title_from_content,
)
from server.agent_runtime.slash_commands import is_non_steerable_command

if TYPE_CHECKING:
    from server.agent_runtime.session_manager import SessionManager

logger = logging.getLogger(__name__)

type DeliveryOutcome = Literal["sent", "queued", "unknown"]


class SessionQueueOps:
    """Coordinate turn inputs, wakeups, queued message actions, approvals, questions, and interrupts."""

    def __init__(self, host: SessionManager) -> None:
        self._host = host

    @staticmethod
    async def _send_turn(
        managed: ManagedSession,
        content: str | list[dict[str, Any]],
        command: str,
        episode_id: int | None,
        skills: tuple[SkillInvocation, ...],
    ) -> None:
        # 部分驱动同步回执，另一些稍后通过 command_lifecycle 或 user 帧确认。
        managed.pending_episode = (command, episode_id)
        try:
            receipt = await managed.handle.send_message(content, message_uuid=command, skills=skills)
        except EngineInputNotSentError:
            # 其他中断可能发生在写入之后，仍需等待相同命令的接纳回执。
            managed.pending_episode = None
            raise
        if receipt.accepted_by_engine and not receipt.queued:
            managed.accept_episode(receipt.message_uuid)

    async def send_new_session(
        self,
        project_name: str,
        content: str | list[dict[str, Any]],
        *,
        locale: str = DEFAULT_LOCALE,
        user_id: str = DEFAULT_USER_ID,
        user_entry: dict[str, Any] | None = None,
        episode_id: int | None = None,
        client_key: str | None = None,
        source_kind: AgentSourceKind = "direct",
        agent_id: int | None = None,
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
            agent_id=agent_id,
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
        skills = await self._host.resolve_skills(project_name, runtime_source.agent_id, resolved_engine_kind, entry)
        resolved_title = title if title is not None else extract_title_from_content(content)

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
            user_id=user_id,
        )
        try:
            await self._host.meta_store.create(
                project_name,
                session_id,
                user_id=user_id,
                title=resolved_title,
                episode_id=episode_id,
                fork_parent_session_id=fork_parent_session_id,
                fork_anchor_uuid=fork_anchor_uuid,
                source_kind=managed.source_kind,
                engine_kind=managed.engine_kind,
                agent_id=managed.agent_id,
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
            await self._host.persist_status(session_id, "running")
            try:
                await self._send_turn(managed, content, cli_uuid, episode_id, skills)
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
        title: str | None = None,
        locale: str = DEFAULT_LOCALE,
        user_entry: dict[str, Any] | None = None,
        episode_id: int | None = None,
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
            skills = await self._host.resolve_skills(managed.project_name, managed.agent_id, managed.engine_kind, entry)
            cli_uuid = str(uuid4())
            if not meta.title:
                if title is None:
                    title = extract_title_from_content(content)
                if title:
                    try:
                        await self._host.meta_store.update_title(session_id, title, expected="")
                    except SQLAlchemyError, OSError:
                        logger.debug("persisting session title failed session_id=%s", session_id, exc_info=True)

            if managed.status == "running" or managed.attention() or await self._host.active_inputs(session_id):
                row = await self._host.inputs.enqueue(session_id, entry, client_key)
                if episode_id is not None:
                    managed.queued_episodes[row.id] = episode_id
                message = payload(row)
                managed.channel.broadcast({"type": "queued_message", "op": "upsert", "message": message})
                return {"queued_message": message}

            authoritative, created = await self._host.event_log_store.append_user_entry(
                session_id, entry, client_key=client_key
            )
            if not created:
                return {"entry": authoritative}

            async def record_send(*, confirmed: bool) -> None:
                managed.sent_message_entries[cli_uuid] = str(entry["uuid"])
                managed.channel.broadcast({"type": "log_entry", "session_id": session_id, "entry": authoritative})
                if confirmed:
                    managed.last_user_prompt = content_text(content)
                managed.enter_running()
                await self._persist_running(session_id)

            try:
                await self._send_turn(managed, content, cli_uuid, episode_id, skills)
            except EngineInputNotSentError:
                await self._host.event_log_store.retract_unsent_entry(session_id, authoritative["seq"])
                raise
            except BaseException:
                # The write may have reached the engine. Keep live subscribers in sync with the retained log entry.
                await record_send(confirmed=False)
                raise
            await record_send(confirmed=True)
            return {"entry": authoritative}

    async def _persist_running(self, session_id: str, *, resumed: bool = False) -> None:
        """A metadata write failure cannot undo an input already sent to the engine."""
        try:
            await self._host.persist_status(session_id, "running", resumed=resumed)
        except SQLAlchemyError, OSError:
            logger.exception("消息发送后会话状态写入失败 session_id=%s", session_id)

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

            accepted = self._host._unrecorded_wakeups.get(session_id, {}).get(client_key)
            if accepted:
                return InputReceipt(message_uuid=accepted.cli_uuid, accepted_by_engine=True)
            if managed.status == "running" or managed.attention() or await self._host.active_inputs(session_id):
                return InputReceipt(message_uuid="", accepted_by_engine=False)

            cli_uuid = str(uuid4())
            queued = InFlightInput(entry=user_entry, cli_uuid=cli_uuid, client_key=client_key, wakeup=True)
            receipt = await managed.handle.send_message(content, message_uuid=cli_uuid)
            managed.sent_message_entries[cli_uuid] = queued.id
            if receipt.message_uuid == cli_uuid and receipt.accepted_by_engine and not receipt.queued:
                managed.last_user_prompt = content
                managed.enter_running()
                await self._host._event_loop.record_accepted_input(managed, queued)
                await self._persist_running(session_id)
                return receipt

            managed.awaiting_receipts[cli_uuid] = queued
            managed.enter_running()
            await self._persist_running(session_id)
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
    ) -> Literal["accepted"]:
        managed = self._host.sessions.get(session_id)
        if managed is None:
            raise FileNotFoundError(f"session {session_id} is not active")
        pending = managed.pending_approvals.get(approval_id)
        if pending is None:
            raise FileNotFoundError(f"pending approval {approval_id} not found")
        if pending.decision_future.done():
            raise FileNotFoundError(f"approval {approval_id} was already resolved")
        if resolution.decision == "allow_session":
            category = pending.request.category
            if category not in SESSION_ALLOWABLE_CATEGORIES:
                raise ValueError(f"allow_session is unavailable for {category}")
            managed.session_allowed_rules.add(category)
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

    async def reconcile_inputs(self, session_id: str | None, *, owner: ManagedSession | None = None) -> None:
        """Only a confirmed input enters the log. A transport write alone is ambiguous."""
        managed = owner or (self._host.sessions.get(session_id) if session_id else None)
        rows = await self._host.inputs.unsettled(session_id)
        if managed and managed.accepted_pending_log:
            # Both flush and reconciliation assign seqs in receipt order, even for reverse send-now.
            order = {cmd: i for i, cmd in enumerate(managed.accepted_pending_log)}
            rows.sort(key=lambda item: order.get(item[0].command_id or "", len(order)))
        for row, recorded in rows:
            sid, command = row.session_id, row.command_id
            assert command
            # Another handle can already be delivering under the same session ID during teardown.
            if owner is not None and command not in owner.sent_message_entries:
                continue
            if not recorded and (
                self._host.input_accepted(row, owner=managed) or await self._host.inputs.has_task_receipt(row)
            ):
                recorded, _ = await self._host.event_log_store.append_user_entry(
                    sid, row.entry, client_key=row.client_key
                )
                self._host.broadcast_external_entry(sid, recorded)
            if recorded and recorded.get("uuid") == row.id:
                await self._host.clear_recorded(sid, command, row.id, managed)
            else:
                await self._host.inputs.settle(sid, command, "unknown")
                if managed:
                    managed.accepted_pending_log.pop(command, None)
        if session_id:
            await self._host.publish_queue(session_id)

    async def send_queued_message_now(
        self, meta: SessionMeta, mid: str, revision: int | None, locale: str
    ) -> DeliveryOutcome | Literal["next"]:
        sid = meta.id
        row = next((item for item in await self._host.inputs.pending(sid) if item.id == mid), None)
        if row is None or row.state != "queued" or (revision is not None and row.revision != revision):
            raise QueuedMessageNotFoundError(mid)
        managed = await self._host._lifecycle.ensure_resident(sid, meta=meta, locale=locale)
        async with managed.send_lock:
            if managed.status == "running" and is_non_steerable_command(
                row.entry["content"], engine_kind=managed.engine_kind
            ):
                raise ConflictError("compact_must_wait")
            if (
                managed.attention()
                or managed.interrupt_requested
                or (
                    managed.status == "running"
                    and (
                        not managed.handle.capabilities.supports_steer
                        or (row.entry.get("skill_refs") and managed.engine_kind != "codex")
                    )
                )
            ):
                await self._host.inputs.change(sid, mid, position=0, revision=row.revision)
                await self._host.publish_queue(sid)
                return "next"
            return await self.deliver(managed, row, steer=managed.status == "running")

    async def pump(self, managed: ManagedSession) -> None:
        """Called with send_lock held, after a turn or the last outstanding interaction."""
        sid = managed.session_id
        while self._host.sessions.get(sid) is managed and not self._host.streams_stopped.is_set():
            if managed.status == "running" or managed.attention():
                return
            rows = await self._host.active_inputs(sid)
            if not rows or any(row.state != "queued" for row in rows):
                self._host._invalid_skill_heads.pop(sid, None)
                return
            head = rows[0]
            try:
                await self.deliver(managed, head, steer=False)
                self._host._invalid_skill_heads.pop(sid, None)
            except UnprocessableError, SkillUnavailableError:
                current = await self._host.active_inputs(sid)
                if not current or current[0].id != head.id or current[0].revision != head.revision:
                    continue
                self._host._invalid_skill_heads[sid] = (head.id, head.revision)
                await self._host.publish_queue(sid)
            except QueuedMessageNotFoundError:
                # An edit or deletion won the claim. Read the new head under the same send lock.
                continue
            return

    async def deliver(self, managed: ManagedSession, row: SessionInput, *, steer: bool) -> DeliveryOutcome:
        sid = managed.session_id
        if self._host.sessions.get(sid) is not managed:
            raise QueuedMessageNotFoundError(row.id)
        blocks = row.entry["content"]
        content = blocks[0]["text"] if len(blocks) == 1 and blocks[0]["type"] == "text" else blocks
        skills = await self._host.resolve_skills(managed.project_name, managed.agent_id, managed.engine_kind, row.entry)
        command = await self._host.inputs.claim(row)
        if not command:
            raise QueuedMessageNotFoundError(row.id)
        try:
            await self._host.publish_queue(sid)
        except BaseException:
            # No call to the engine yet, including when the caller cancelled the snapshot read.
            await settle_transaction(self._host.inputs.settle(sid, command, "queued"))
            raise
        if managed.attention() or self._host.streams_stopped.is_set():
            await settle_transaction(self._host.inputs.settle(sid, command, "queued"))
            await self._host.publish_queue(sid)
            return "queued"

        msg = InFlightInput(row.entry, command, row.client_key)
        managed.awaiting_receipts[command] = msg
        managed.sent_message_entries[command] = row.id
        # A tool started by an earlier turn must never confirm an interjection.
        if not steer:
            managed.permissions.active_input_command = command
        try:
            receipt = await managed.handle.send_message(
                content,
                message_uuid=command,
                priority="now" if steer else None,
                skills=skills,
            )
        except EngineInputNotSentError as exc:
            managed.awaiting_receipts.pop(command, None)
            managed.sent_message_entries.pop(command, None)
            if not steer:
                managed.permissions.active_input_command = None
            await self._host.inputs.settle(sid, command, "queued")
            await self._host.publish_queue(sid)
            if isinstance(exc, SkillUnavailableError):
                raise
            return "queued"
        except BaseException as exc:
            if not steer:
                # A later turn's tools cannot confirm this uncertain delivery.
                managed.permissions.active_input_command = None
            await self._host.inputs.settle(sid, command, "unknown")
            await self._host.publish_queue(sid)
            if not isinstance(exc, Exception):
                raise
            logger.warning("无法确认引擎是否接纳消息 session_id=%s", sid)
            return "unknown"
        if steer:
            managed.steered = True
        else:
            managed.last_user_prompt = content_text(content)
            managed.enter_running()
        # A synchronous receipt may be the only proof of acceptance. Record it before any status write.
        if receipt.message_uuid == command and receipt.accepted_by_engine and not receipt.queued:
            await self._host._event_loop.record_accepted_input(managed, msg)
        if not steer:
            await self._persist_running(sid, resumed=True)
            managed.channel.broadcast({"type": "runtime_status", "session_id": sid, "status": "running"})
        return "sent"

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
                for pending in list(managed.pending_approvals.values()):
                    if (
                        pending.request.loopback
                        and not pending.request.delegated_session_id
                        and not pending.decision_future.done()
                    ):
                        await self.respond_approval(
                            session_id, pending.approval_id, ApprovalResolution(decision="deny")
                        )
            except BaseException:
                managed.interrupt_requested = False
                raise
            return managed.status
