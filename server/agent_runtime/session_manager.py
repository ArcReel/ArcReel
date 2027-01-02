"""Multi-engine SessionManager coordinating live agent sessions."""

import asyncio
import contextlib
import logging
import time
import weakref
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from arcreel_catalog_core import ReasoningEffort
from lib.agent.permissions import DEFAULT_PERMISSION_MODE, PermissionMode
from lib.agent.protocols import AgentCredentialType, AgentSourceKind, WireProtocol
from lib.agent.session_config import AgentSessionConfig
from lib.billing.ledger import Ledger
from lib.db import async_session_factory
from lib.db.models.session import SessionInput
from lib.db.repositories.wakeup_delivery_repo import WakeupDeliveryRecord
from lib.i18n import DEFAULT_LOCALE
from lib.infra.api_errors import UnprocessableError
from lib.infra.data_root_layout import DataRootLayout
from server.agent_runtime.delegated_runner import DriverDelegatedSessionRunner
from server.agent_runtime.delegation import SessionTokenIssuer
from server.agent_runtime.driver import (
    ApprovalResolution,
    DriverRegistry,
    InputReceipt,
    SkillInvocation,
    SkillReference,
)
from server.agent_runtime.event_log import EventLogStore
from server.agent_runtime.keyed_locks import KeyedLocks
from server.agent_runtime.models import (
    ContextUsageSnapshot,
    Heartbeat,
    InFlightInput,
    LiveMessage,
    SessionMeta,
    SessionState,
    SessionStatus,
    SessionStreamEvent,
    SubscriptionReady,
    turn_outcome,
)
from server.agent_runtime.session_config_switcher import SessionConfigSwitcher
from server.agent_runtime.session_event_loop import SessionEventLoop
from server.agent_runtime.session_inputs import SessionInputs, payload
from server.agent_runtime.session_lifecycle import SessionLifecycle
from server.agent_runtime.session_models import (
    AgentStartupError,
    ManagedSession,
    PendingApproval,
    PendingQuestion,
    QueuedMessageNotFoundError,
    SessionArchivedError,
    SessionBusyError,
    SessionCapacityError,
    SessionConfigSwitchError,
    SessionTranscriptTransferError,
    SwitchMode,
    UnrecordedMessageError,
    default_driver_registry,
    make_session_channel,
)
from server.agent_runtime.session_queue_ops import DeliveryOutcome, SessionQueueOps
from server.agent_runtime.session_store import SessionMetaStore
from server.agent_runtime.slash_commands import resolve_skills
from server.agent_runtime.wakeup_delivery import (
    WAKEUP_CLIENT_KEY_PREFIX,
    wakeup_client_key,
)
from server.services.sse_channel import IDLE, SseChannel, empty_stream

logger = logging.getLogger(__name__)


class SessionManager:
    """Multi-engine session manager coordinating drivers, MCP tokens, approvals, billing, and SSE channels."""

    def __init__(
        self,
        project_root: Path,
        meta_store: SessionMetaStore,
        *,
        data_root: Path | None = None,
        event_log_store: EventLogStore | None = None,
        drivers: DriverRegistry | None = None,
        skill_lookup: Callable[[str, int], Awaitable[list[dict[str, Any]]]] | None = None,
        max_sessions: int | None = None,
        idle_timeout_seconds: float | None = None,
    ) -> None:
        self.project_root = Path(project_root)
        self.data_root = Path(data_root) if data_root is not None else DataRootLayout.current().root
        self.meta_store = meta_store
        self.skill_lookup = skill_lookup
        self.event_log_store = event_log_store or EventLogStore()
        self.drivers = drivers or default_driver_registry()
        self.max_sessions: int | None = max(1, max_sessions) if max_sessions is not None else None
        self.idle_timeout_seconds: float | None = idle_timeout_seconds

        self.starting: set[str] = set()
        self.sessions: dict[str, ManagedSession] = {}
        self.inputs = SessionInputs(self._db_session_factory())
        self._reconcile_locks = KeyedLocks()
        self._queue_reads: weakref.WeakValueDictionary[str, set[str]] = weakref.WeakValueDictionary()
        self._invalid_skill_heads: dict[str, tuple[str, int]] = {}
        self._unrecorded_wakeups: dict[str, dict[str, InFlightInput]] = {}
        self._wakeup_reconcile: Callable[[str], None] | None = None
        self._pending_channels: dict[str, SseChannel] = {}
        self._config_epoch = str(uuid4())
        self._config_revisions: dict[str, int] = {}
        self._streams_stopped = asyncio.Event()
        self._patrol_task: asyncio.Task[None] | None = None
        self._activity_listener: Callable[[str, dict[str, Any]], None] | None = None
        self._mcp_token_registry: SessionTokenIssuer | None = None
        self._mcp_url_provider: Callable[[], str] | None = None
        self._ledger = Ledger(session_factory=self._db_session_factory())

        self._lifecycle = SessionLifecycle(self)
        self._event_loop = SessionEventLoop(self)
        self._config_switcher = SessionConfigSwitcher(self)
        self._queue_ops = SessionQueueOps(self)

    @property
    def streams_stopped(self) -> asyncio.Event:
        return self._streams_stopped

    @property
    def config_epoch(self) -> str:
        return self._config_epoch

    def config_revision(self, session_id: str) -> int:
        return self._config_revisions.get(session_id, 0)

    def forget_config_revision(self, session_id: str) -> None:
        self._config_revisions.pop(session_id, None)
        self._unrecorded_wakeups.pop(session_id, None)

    def configure_session_mcp(
        self,
        token_registry: SessionTokenIssuer | None,
        mcp_url_provider: Callable[[], str] | None,
    ) -> None:
        """Wire the loopback MCP token registry and URL provider for embedded sessions."""
        self._mcp_token_registry = token_registry
        self._mcp_url_provider = mcp_url_provider

    def set_wakeup_reconcile_listener(self, listener: Callable[[str], None] | None) -> None:
        self._wakeup_reconcile = listener

    def _notify_wakeup_release(self, session_id: str, queued: InFlightInput) -> None:
        if self._wakeup_reconcile is not None and (queued.client_key or "").startswith(WAKEUP_CLIENT_KEY_PREFIX):
            self._wakeup_reconcile(session_id)

    def set_activity_listener(self, listener: Callable[[str, dict[str, Any]], None] | None) -> None:
        """订阅会话状态与待确认事项的变化，供项目事件流投影到侧栏。"""
        self._activity_listener = listener

    def session_state(self, session_id: str, status: SessionStatus) -> SessionState:
        managed = self.sessions.get(session_id)
        if managed is not None:
            return managed.state(status)
        return SessionState(
            last_outcome=turn_outcome(status),
            process_status="starting" if session_id in self.starting else "detached",
        )

    def notify_activity(
        self,
        session_id: str,
        *,
        status: SessionStatus | None = None,
        resumed: bool = False,
        detached: bool = False,
        title: str | None = None,
        fallback: SessionMeta | None = None,
    ) -> None:
        """广播会话的当前状态和待确认事项。resumed 表示引擎自行开始了新一轮（例如唤醒投递）。"""
        listener = self._activity_listener
        managed = self.sessions.get(session_id)
        session = managed or fallback
        if listener is None or session is None or not session.project_name:
            return
        status = status or session.status
        state = self.session_state(session_id, status)
        if detached:
            state.process_status = "detached"
            state.activity = "idle"
        payload = {
            "session_id": session_id,
            "status": status,
            "attention": managed.attention() if managed else None,
            **state.model_dump(),
            "resumed": resumed,
            **({"title": title} if title is not None else {}),
        }
        try:
            listener(session.project_name, payload)
        except RuntimeError, ValueError, OSError, LookupError:
            logger.warning("会话活动广播失败 session_id=%s", session_id, exc_info=True)

    async def persist_status(self, session_id: str, status: SessionStatus, *, resumed: bool = False) -> None:
        """持久化会话状态并广播；所有状态迁移都经过这里，侧栏才能在面板关闭时读到。"""
        await self.meta_store.update_status(session_id, status)
        self.notify_activity(session_id, status=status, resumed=resumed)

    def reset_streams(self) -> None:
        self._streams_stopped.clear()

    def stop_streams(self) -> None:
        self._streams_stopped.set()
        for managed in list(self.sessions.values()):
            managed.channel.end_streams()
        for channel in list(self._pending_channels.values()):
            channel.end_streams()

    def start_patrol(self) -> None:
        if self._patrol_task is not None and not self._patrol_task.done():
            return
        self._patrol_task = asyncio.create_task(self._patrol_loop(), name="agent-session-patrol")

    async def _patrol_loop(self) -> None:
        while not self._streams_stopped.is_set():
            await asyncio.sleep(5.0)
            await self.evict_idle_sessions()

    async def evict_idle_sessions(self) -> None:
        await self._lifecycle.evict_idle_sessions()

    async def resolve_skills(
        self, project: str, agent_id: int | None, engine: str | None, entry: dict[str, Any]
    ) -> tuple[SkillInvocation, ...]:
        if not entry.get("skill_refs"):
            return ()
        if not self.skill_lookup or agent_id is None or not engine:
            raise UnprocessableError("skill_reference_invalid")
        refs = [SkillReference.model_validate(ref) for ref in entry["skill_refs"]]
        text = entry["content"][-1].get("text", "")
        return resolve_skills(text, refs, await self.skill_lookup(project, agent_id), engine)

    def _db_session_factory(self):
        return getattr(self.meta_store, "_session_factory", None) or async_session_factory

    def _project_cwd(self, project_name: str) -> Path:
        return DataRootLayout(self.data_root).projects_dir / project_name

    def _get_or_create_channel(self, session_id: str) -> SseChannel:
        managed = self.sessions.get(session_id)
        if managed is not None:
            return managed.channel
        channel = self._pending_channels.get(session_id)
        if channel is None:
            channel = make_session_channel()
            self._pending_channels[session_id] = channel
        return channel

    def broadcast_title(self, meta: SessionMeta, title: str) -> None:
        self.notify_activity(meta.id, title=title, fallback=meta)
        managed = self.sessions.get(meta.id)
        channel = managed.channel if managed else self._pending_channels.get(meta.id)
        if channel is not None:
            channel.broadcast({"type": "session_title", "session_id": meta.id, "title": title})

    def broadcast_external_entry(self, session_id: str, entry: dict[str, Any]) -> None:
        """Broadcast an externally appended event-log entry (wakeup presentation or sub-timeline)."""
        channel = (
            self.sessions[session_id].channel if session_id in self.sessions else self._pending_channels.get(session_id)
        )
        if channel is not None:
            channel.broadcast({"type": "log_entry", "session_id": session_id, "entry": entry})

    @contextlib.asynccontextmanager
    async def stream_messages(
        self,
        session_id: str,
        *,
        idle_timeout: float = 20.0,
    ) -> AsyncGenerator[AsyncIterator[SessionStreamEvent]]:
        if self._streams_stopped.is_set():
            yield empty_stream()
            return
        channel = self._get_or_create_channel(session_id)
        queue = channel.subscribe()

        async def _iter() -> AsyncGenerator[SessionStreamEvent]:
            yield SubscriptionReady()
            async with contextlib.aclosing(channel.iterate(queue, idle_timeout=idle_timeout)) as items:
                async for item in items:
                    if item is IDLE:
                        yield Heartbeat()
                    elif isinstance(item, dict):
                        yield LiveMessage(message=item)

        stream = _iter()
        try:
            yield stream
        finally:
            if channel.unsubscribe_nowait(queue):
                # Start a full grace period when the final viewer leaves, even
                # if the turn finished hours ago. Channels survive handle swaps.
                managed = self.sessions.get(session_id)
                if managed is not None and managed.channel is channel:
                    managed.last_activity = time.monotonic()
                elif session_id not in self.starting and self._pending_channels.get(session_id) is channel:
                    self._pending_channels.pop(session_id)
            with contextlib.suppress(RuntimeError):
                await stream.aclose()

    async def get_status(self, session_id: str) -> SessionStatus | None:
        managed = self.sessions.get(session_id)
        if managed is not None:
            return managed.status
        meta = await self.meta_store.get(session_id)
        return meta.status if meta is not None else None

    def get_draft_state(self, session_id: str) -> dict[str, Any]:
        managed = self.sessions.get(session_id)
        if managed is None or managed.entry_pipeline is None:
            return {"draft": None, "rev": 0}
        return {
            "draft": managed.entry_pipeline.draft.snapshot(),
            "rev": managed.entry_pipeline.draft.rev,
        }

    async def active_inputs(self, session_id: str) -> list[SessionInput]:
        """Unknown deliveries remain visible for reconciliation but no longer hold the queue."""
        return [row for row in await self.inputs.unrecorded(session_id) if row.state != "unknown"]

    def input_accepted(self, row: SessionInput, *, owner: ManagedSession | None = None) -> bool:
        managed = owner or self.sessions.get(row.session_id)
        return row.state == "accepted" or (
            managed is not None and row.command_id is not None and row.command_id in managed.accepted_pending_log
        )

    async def clear_recorded(self, sid: str, command: str, message_id: str, managed: ManagedSession | None) -> None:
        """Once the log owns the input, only physical cleanup remains retryable."""
        if (recorded := self._queue_reads.get(sid)) is not None:
            recorded.add(message_id)
        pending = managed.accepted_pending_log.get(command) if managed is not None else None
        if pending:
            pending.logged = True
        try:
            await self.inputs.settle(sid, command, "recorded")
        except SQLAlchemyError, OSError:
            logger.warning("已入日志的消息仍待清理 session_id=%s", sid, exc_info=True)
            return
        if managed:
            managed.accepted_pending_log.pop(command, None)

    async def get_queued_messages_snapshot(self, session_id: str) -> list[dict[str, Any]]:
        # An edit can read the queue before a concurrent log commit, then publish
        # after it. Remember handoffs only while overlapping snapshots are in flight.
        recorded = self._queue_reads.setdefault(session_id, set())
        invalid = self._invalid_skill_heads.get(session_id)
        messages = []
        for row in await self.inputs.unrecorded(session_id):
            if row.id in recorded:
                continue
            message = payload(row)
            if self.input_accepted(row):
                message["state"] = "accepted"
            if invalid == (row.id, row.revision):
                message["skill_invalid"] = True
            messages.append(message)
        return messages

    async def resume_queued_delivery(self, managed: ManagedSession) -> None:
        async with managed.send_lock:
            await self._queue_ops.pump(managed)

    async def publish_queue(self, session_id: str) -> None:
        managed = self.sessions.get(session_id)
        channel = managed.channel if managed else self._pending_channels.get(session_id)
        if channel is not None:
            messages = await self.get_queued_messages_snapshot(session_id)
            channel.broadcast({"type": "queued_message", "op": "reorder", "messages": messages})

    async def retire_session(self, meta: SessionMeta) -> None:
        """Revoke the old engine's MCP access and update other open tabs after branching."""
        sid = meta.id
        await self.close_session(sid, reason="session superseded")
        if channel := self._pending_channels.get(sid):
            self._config_revisions[sid] = self.config_revision(sid) + 1
            channel.broadcast(
                {
                    "type": "session_config",
                    "session_id": sid,
                    "config_epoch": self.config_epoch,
                    "config_revision": self.config_revision(sid),
                    **meta.config_payload(),
                    "archived_readonly": True,
                }
            )

    async def reconcile_inputs(self, session_id: str | None = None, *, owner: ManagedSession | None = None) -> None:
        # An EOF detaches the old handle before teardown. Reopen must let that
        # owner assign log seqs first. Never acquire a send lock inside this lock.
        async with self._reconcile_locks.lock_for(session_id) if session_id else contextlib.nullcontext():
            await self._queue_ops.reconcile_inputs(session_id, owner=owner)

    async def get_pending_questions_snapshot(self, session_id: str) -> list[dict[str, Any]]:
        managed = self.sessions.get(session_id)
        if managed is None:
            return []
        return [dict(q.payload) for q in managed.pending_questions.values() if not q.answer_future.done()]

    def holds_queued_message(self, session_id: str, client_key: str) -> bool:
        """常驻会话的引擎队列里仍有该 client_key 的待处理消息（已交给引擎、尚未开始处理）。"""
        managed = self.sessions.get(session_id)
        if managed is None:
            return False
        return any(q.client_key == client_key for q in managed.awaiting_receipts.values())

    async def get_pending_approvals_snapshot(self, session_id: str) -> list[dict[str, Any]]:
        managed = self.sessions.get(session_id)
        if managed is None:
            return []
        return [
            a.request.model_dump(mode="json")
            for a in managed.pending_approvals.values()
            if not a.decision_future.done()
        ]

    def get_context_usage_snapshot(self, session_id: str) -> ContextUsageSnapshot | None:
        managed = self.sessions.get(session_id)
        return managed.context_usage if managed is not None else None

    async def find_accepted_message(self, session_id: str, client_key: str) -> dict[str, Any] | None:
        row = await self.inputs.find(session_id, client_key)
        entry = await self.event_log_store.find_by_client_key(session_id, client_key)
        if entry is not None and (row is None or entry.get("uuid") == row.id):
            return {"entry": entry}
        if row is not None:
            if self.input_accepted(row):
                raise UnrecordedMessageError(client_key)
            return {"queued_message": payload(row)}
        return None

    async def confirm_wakeup_received(self, delivery: WakeupDeliveryRecord) -> bool:
        key = wakeup_client_key(delivery.delivery_id)
        return self._unrecorded_wakeups.get(delivery.origin_session_id, {}).get(key) is not None

    async def send_new_session(
        self,
        project_name: str,
        content: str | list[dict[str, Any]],
        *,
        locale: str = DEFAULT_LOCALE,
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
        return await self._queue_ops.send_new_session(
            project_name,
            content,
            locale=locale,
            user_entry=user_entry,
            episode_id=episode_id,
            client_key=client_key,
            source_kind=source_kind,
            agent_id=agent_id,
            provider_id=provider_id,
            credential_type=credential_type,
            credential_id=credential_id,
            wire_protocol=wire_protocol,
            engine_kind=engine_kind,
            state_namespace=state_namespace,
            model=model,
            reasoning_effort=reasoning_effort,
            permission_mode=permission_mode,
            fork_parent_session_id=fork_parent_session_id,
            fork_anchor_uuid=fork_anchor_uuid,
            title=title,
        )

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
        return await self._queue_ops.send_message(
            session_id,
            content,
            meta=meta,
            title=title,
            locale=locale,
            user_entry=user_entry,
            episode_id=episode_id,
            client_key=client_key,
            resumable=resumable,
            fork_from_thread_id=fork_from_thread_id,
            fork_anchor_uuid=fork_anchor_uuid,
        )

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
        return await self._queue_ops.send_wakeup_message(
            session_id,
            content,
            meta=meta,
            client_key=client_key,
            user_entry=user_entry,
            locale=locale,
        )

    async def answer_user_question(self, session_id: str, question_id: str, answers: dict[str, str]) -> None:
        await self._queue_ops.answer_user_question(session_id, question_id, answers)

    async def respond_approval(
        self,
        session_id: str,
        approval_id: str,
        resolution: ApprovalResolution,
    ) -> Literal["accepted"]:
        return await self._queue_ops.respond_approval(session_id, approval_id, resolution)

    async def send_queued_message_now(
        self, meta: SessionMeta, message_id: str, revision: int | None, locale: str
    ) -> DeliveryOutcome | Literal["next"]:
        return await self._queue_ops.send_queued_message_now(meta, message_id, revision, locale)

    async def interrupt_session(self, session_id: str) -> SessionStatus:
        return await self._queue_ops.interrupt_session(session_id)

    async def switch_session_config(
        self,
        session_id: str,
        meta: SessionMeta,
        *,
        target_source_kind: AgentSourceKind = "direct",
        target_agent_id: int | None = None,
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
        return await self._config_switcher.switch_session_config(
            session_id,
            meta,
            target_source_kind=target_source_kind,
            target_agent_id=target_agent_id,
            target_provider_id=target_provider_id,
            target_credential_type=target_credential_type,
            target_credential_id=target_credential_id,
            target_wire_protocol=target_wire_protocol,
            target_engine_kind=target_engine_kind,
            target_state_namespace=target_state_namespace,
            target_model=target_model,
            target_reasoning_effort=target_reasoning_effort,
            target_permission_mode=target_permission_mode,
            locale=locale,
            extra_broadcast=extra_broadcast,
            defaults=defaults,
        )

    async def close_session(self, session_id: str, *, reason: str = "") -> None:
        await self._lifecycle.close_session(session_id, reason=reason)

    async def shutdown_gracefully(self) -> None:
        await self._lifecycle.shutdown_gracefully()


__all__ = [
    "AgentStartupError",
    "DriverDelegatedSessionRunner",
    "ManagedSession",
    "PendingApproval",
    "PendingQuestion",
    "QueuedMessageNotFoundError",
    "SessionArchivedError",
    "SessionBusyError",
    "SessionCapacityError",
    "SessionConfigSwitchError",
    "SessionManager",
    "SessionTranscriptTransferError",
    "SwitchMode",
    "UnrecordedMessageError",
]
