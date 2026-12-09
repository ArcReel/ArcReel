"""Engine event stream consumption, frame dispatch, turn settlement, and usage ledger recording."""

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import SQLAlchemyError

from lib.backends.providers import PROVIDER_ANTHROPIC, CallStatus
from lib.db.base import DEFAULT_USER_ID
from lib.i18n.display_names import agent_provider_id
from lib.infra.logging_utils import redact_diagnostic_text
from server.agent_runtime.context_usage import (
    snapshot_from_sdk_context_usage,
    snapshot_same_metrics,
)
from server.agent_runtime.driver import EngineError
from server.agent_runtime.event_log import (
    REPLAYED_USER_ECHO_ENTRY_UUID_KEY,
    REPLAYED_USER_ECHO_KEY,
)
from server.agent_runtime.models import ContextUsageSnapshot, QueuedMessage, SessionStatus
from server.agent_runtime.result_status import resolve_result_status
from server.agent_runtime.session_models import ManagedSession, agent_model_call, content_text

if TYPE_CHECKING:
    from server.agent_runtime.session_manager import SessionManager

logger = logging.getLogger(__name__)


class SessionEventLoop:
    """Consume live driver event frames and settle turns, context usage, and billing."""

    def __init__(self, host: SessionManager) -> None:
        self._host = host

    async def consume_handle_events(self, managed: ManagedSession) -> None:
        try:
            async for frame in managed.handle.events():
                if frame.get("subtype") == "session_state_changed" and frame.get("state") == "idle":
                    await self.handle_engine_frame(managed, frame)
                else:
                    async with managed.send_lock:
                        if self._host.sessions.get(managed.session_id) is not managed:
                            break
                        await self.handle_engine_frame(managed, frame)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Top-level background event-loop boundary: log full traceback, settle usage/status
            # to error, detach resident, notify subscribers, and tear down the failed handle.
            logger.exception("引擎事件流异常 session_id=%s", managed.session_id)
            async with managed.send_lock:
                if self._host.sessions.get(managed.session_id) is not managed:
                    return
                try:
                    await self.record_turn_usage(managed, "error")
                    await self._host.meta_store.update_status(managed.session_id, "error")
                finally:
                    managed.status = "error"
                    self._host._lifecycle.detach_resident(managed)
                    managed.channel.broadcast(
                        {
                            "type": "runtime_status",
                            "session_id": managed.session_id,
                            "status": "error",
                            "subtype": "engine_error",
                            "is_error": True,
                            "error": redact_diagnostic_text(exc),
                        }
                    )
                    await self._host._lifecycle.teardown_managed(managed)
        finally:
            async with managed.send_lock:
                if self._host.sessions.get(managed.session_id) is managed:
                    await self.settle_disconnected_turn(managed)
                    self._host._lifecycle.detach_resident(managed)
                    await self._host._lifecycle.teardown_managed(managed)

    async def settle_disconnected_turn(self, managed: ManagedSession) -> None:
        if managed.status != "running":
            return
        final_status: SessionStatus = (
            resolve_result_status(managed.turn_result)
            if managed.turn_result is not None
            else ("interrupted" if managed.interrupt_requested else "idle")
        )
        managed.status = final_status
        try:
            await self._host.meta_store.update_status(managed.session_id, final_status)
        except SQLAlchemyError, OSError:
            logger.warning(
                "persisting session status=%s failed for session_id=%s", final_status, managed.session_id, exc_info=True
            )
        managed.channel.broadcast({"type": "runtime_status", "session_id": managed.session_id, "status": final_status})

    async def handle_engine_frame(self, managed: ManagedSession, frame: dict[str, Any]) -> None:
        managed.last_activity = time.monotonic()
        msg_type = frame.get("type")

        if msg_type == "system" and frame.get("subtype") == "session_state_changed":
            state = str(frame.get("state") or "").strip().lower()
            if state == "running":
                managed.engine_turn_open = True
                was_idle = managed.enter_running()
                if was_idle:
                    await self._host.meta_store.update_status(managed.session_id, "running")
                    if self._host._autonomous_turn_listener is not None:
                        try:
                            self._host._autonomous_turn_listener(managed.project_name, managed.session_id)
                        except RuntimeError, ValueError, OSError, LookupError:
                            logger.warning(
                                "autonomous turn listener failed project=%s session_id=%s",
                                managed.project_name,
                                managed.session_id,
                                exc_info=True,
                            )
            elif state == "idle" and managed.engine_turn_open:
                await self.settle_turn_idle(managed)
            return

        if msg_type == "command_lifecycle":
            await self.handle_command_lifecycle(managed, frame)
            return

        if msg_type == "user":
            cli_uuid = frame.get("uuid")
            if isinstance(cli_uuid, str):
                unrecorded = self._host._unrecorded_inputs.get(managed.session_id, {})
                for accepted in tuple(unrecorded.values()):
                    if accepted is not None and accepted.cli_uuid == cli_uuid:
                        managed.sent_message_entries[cli_uuid] = accepted.id
                        await self.record_accepted_input(managed, accepted)
                        break
            if isinstance(cli_uuid, str) and cli_uuid in managed.sent_message_entries:
                content = frame.get("content")
                if isinstance(content, str | list):
                    managed.last_user_prompt = content_text(content)
                entry_uuid = managed.sent_message_entries[cli_uuid]
                replayed = {
                    **frame,
                    REPLAYED_USER_ECHO_KEY: True,
                    REPLAYED_USER_ECHO_ENTRY_UUID_KEY: entry_uuid,
                }
                if managed.entry_pipeline is not None:
                    await managed.entry_pipeline.handle_message(replayed)
                return

        if msg_type in ("assistant", "conversation_reset"):
            managed.usage_meter.observe(frame)
            if managed.context_usage_tracker.observe_message(frame):
                await self.update_context_usage_from_turn(managed)
        elif msg_type == "result":
            model_usage = frame.get("model_usage")
            managed.context_usage_tracker.observe_result_model_usage(model_usage)
            resolved_status = resolve_result_status(frame, interrupt_requested=managed.interrupt_requested)
            frame = {**frame, "session_status": resolved_status}
            managed.turn_result = frame
            managed.interrupt_requested = False
            await self.record_turn_usage(managed, resolved_status, model_usage=model_usage)
            await self.update_context_usage_from_turn(managed)

        if managed.entry_pipeline is not None:
            await managed.entry_pipeline.handle_message(frame)

    async def record_accepted_input(self, managed: ManagedSession, message: QueuedMessage) -> None:
        assert managed.entry_pipeline is not None
        key = message.client_key
        if key is not None:
            self._host._unrecorded_inputs.setdefault(managed.session_id, {})[key] = message
        await managed.entry_pipeline.append_user_entry(message.entry, client_key=key)
        if key is not None:
            try:
                recorded = await self._host.event_log_store.find_by_client_key(managed.session_id, key)
            except SQLAlchemyError, OSError:
                logger.exception("无法确认已接纳消息的日志条目 session_id=%s", managed.session_id)
                return
            if recorded is not None:
                unrecorded = self._host._unrecorded_inputs.get(managed.session_id, {})
                unrecorded.pop(key, None)
                if not unrecorded:
                    self._host._unrecorded_inputs.pop(managed.session_id, None)

    async def handle_command_lifecycle(self, managed: ManagedSession, frame: dict[str, Any]) -> None:
        cmd_uuid = frame.get("command_uuid")
        if not isinstance(cmd_uuid, str):
            return
        queued = managed.find_queued_message(cli_uuid=cmd_uuid)
        if queued is None:
            return
        state = frame.get("state")
        if state in ("started", "accepted"):
            if state == "started":
                managed.last_user_prompt = content_text(queued.content)
            await self.record_accepted_input(managed, queued)
        elif state in ("cancelled", "dropped"):
            if queued.withdrawal == "send_now":
                self._host._queue_ops.confirm_send_now_withdrawal(managed, queued)
                return
            queued.withdrawn = True
        else:
            return
        managed.queued_messages.remove(queued)
        payload: dict[str, Any] = {
            "type": "queued_message",
            "op": "remove",
            "id": queued.id,
            "withdrawn": queued.withdrawn,
        }
        if queued.withdrawn:
            payload["message"] = queued.to_payload() if queued.withdrawal == "edit" else None
        managed.channel.broadcast(payload)
        self._host._notify_wakeup_release(managed.session_id, queued)

    async def settle_turn_idle(self, managed: ManagedSession) -> None:
        async with managed.send_lock:
            if self._host.sessions.get(managed.session_id) is not managed or managed.status != "running":
                return
            managed.engine_turn_open = False
            result_frame, managed.turn_result = managed.turn_result, None
            final_status: SessionStatus = (
                resolve_result_status(result_frame)
                if result_frame is not None
                else ("interrupted" if managed.interrupt_requested else "completed")
            )
            managed.interrupt_requested = False
            managed.status = final_status
            await self._host.meta_store.update_status(managed.session_id, final_status)
            epoch = managed._running_epoch
            revision = self._host.config_revision(managed.session_id)
            handle = managed.handle
            model = managed.model
        snap = None
        if handle.capabilities.supports_context_usage:
            try:
                async with asyncio.timeout(2.0):
                    raw_usage = await handle.get_context_usage()
                snap = snapshot_from_sdk_context_usage(raw_usage, fallback_model=model)
            except EngineError, OSError, TimeoutError, RuntimeError, ValueError, TypeError, KeyError, ArithmeticError:
                logger.debug("采集空闲上下文用量失败 session_id=%s", managed.session_id, exc_info=True)
        async with managed.send_lock:
            resident = self._host.sessions.get(managed.session_id)
            if resident is None or resident.handle is not handle or resident._running_epoch != epoch:
                return
            if snap is not None and self._host.config_revision(managed.session_id) == revision:
                await self.publish_context_usage(managed, snap)
            payload: dict[str, Any] = {
                "type": "runtime_status",
                "session_id": managed.session_id,
                "status": final_status,
            }
            if result_frame is not None:
                payload["subtype"] = result_frame.get("subtype")
                payload["stop_reason"] = result_frame.get("stop_reason")
                payload["is_error"] = bool(result_frame.get("is_error"))
            managed.channel.broadcast(payload)

    async def record_turn_usage(
        self,
        managed: ManagedSession,
        status: SessionStatus,
        *,
        model_usage: object = None,
    ) -> None:
        prompt, managed.last_user_prompt = managed.last_user_prompt, ""
        turn_usages = managed.usage_meter.close_turn(model_usage)
        if not turn_usages:
            return
        call_status = (
            CallStatus.CANCELLED
            if status == "interrupted"
            else (CallStatus.FAILED if status == "error" else CallStatus.SUCCESS)
        )
        if managed.source_kind == "provider" and managed.provider_id:
            provider_tag = managed.provider_id
        elif managed.connection_id is not None:
            provider_tag = agent_provider_id(managed.connection_id)
        else:
            provider_tag = PROVIDER_ANTHROPIC
        try:
            await self._host._ledger.record_agent_turn(
                project_name=managed.project_name,
                session_id=managed.session_id,
                prompt=prompt or None,
                user_id=DEFAULT_USER_ID,
                provider=provider_tag,
                pricing=managed.agent_pricing,
                status=call_status,
                calls=[agent_model_call(u) for u in turn_usages],
                billing_mode=managed.billing_mode,
            )
        except SQLAlchemyError, OSError, ValueError, RuntimeError:
            logger.exception("记录 Agent 轮次用量失败 session_id=%s", managed.session_id)

    async def update_context_usage_from_turn(self, managed: ManagedSession) -> None:
        snap = managed.context_usage_tracker.build_fallback_snapshot()
        if snap is not None:
            await self.publish_context_usage(managed, snap)

    async def publish_context_usage(self, managed: ManagedSession, snap: ContextUsageSnapshot) -> None:
        if self._host.sessions.get(managed.session_id) is not managed or snapshot_same_metrics(
            managed.context_usage, snap
        ):
            return
        managed.context_usage = snap
        managed.channel.broadcast(
            {
                "type": "context_usage",
                "session_id": managed.session_id,
                "context_usage": snap.model_dump(mode="json"),
            }
        )
        if not snapshot_same_metrics(managed.persisted_context_usage, snap):
            managed.persisted_context_usage = snap
            try:
                await self._host.meta_store.update_context_usage(managed.session_id, snap)
            except SQLAlchemyError, OSError:
                logger.debug("persisting context usage failed session_id=%s", managed.session_id, exc_info=True)
