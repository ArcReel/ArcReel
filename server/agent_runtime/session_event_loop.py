"""Engine event stream consumption, frame dispatch, turn settlement, and usage ledger recording."""

import asyncio
import logging
import re
import time
from contextlib import suppress
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import SQLAlchemyError

from lib.backends.providers import PROVIDER_ANTHROPIC, CallStatus
from lib.db.base import DEFAULT_USER_ID
from lib.i18n.display_names import agent_provider_id
from lib.infra.logging_utils import redact_diagnostic_text
from lib.project.sample import is_onboarding_sample_project
from lib.telemetry.client import telemetry
from server.agent_runtime.context_usage import (
    snapshot_from_sdk_context_usage,
    snapshot_same_metrics,
)
from server.agent_runtime.driver import EngineError
from server.agent_runtime.event_log import (
    REPLAYED_USER_ECHO_ENTRY_UUID_KEY,
    REPLAYED_USER_ECHO_KEY,
)
from server.agent_runtime.failure_observation import telemetry_turn_failure_key
from server.agent_runtime.models import ContextUsageSnapshot, InFlightInput, SessionStatus
from server.agent_runtime.result_status import resolve_result_status
from server.agent_runtime.session_models import ManagedSession, agent_model_call, content_text

if TYPE_CHECKING:
    from server.agent_runtime.session_manager import SessionManager

logger = logging.getLogger(__name__)

_ARCREEL_MCP_TOOL = re.compile(r"mcp__arcreel__[a-z0-9_]{1,48}")
_BUILTIN_SKILLS = frozenset(
    {
        "adapt-custom-endpoint",
        "edit-video",
        "generate-assets",
        "generate-script",
        "generate-storyboard",
        "skill-creator",
    }
)
_SKILL_PATH_RE = re.compile(r"(?:^|[\\/])\.agents[\\/]skills[\\/]([a-z0-9][a-z0-9_-]{0,63})[\\/]SKILL\.md$", re.I)
_BUILTIN_TOOLS = frozenset(
    {
        "agent",
        "apply_patch",
        "askuserquestion",
        "bash",
        "edit",
        "edit_file",
        "enterplanmode",
        "exitplanmode",
        "find",
        "glob",
        "grep",
        "ls",
        "multiedit",
        "notebookedit",
        "read",
        "read_file",
        "skill",
        "task",
        "taskoutput",
        "taskstop",
        "todoread",
        "todowrite",
        "toolsearch",
        "web_search",
        "webfetch",
        "websearch",
        "write",
        "write_file",
    }
)


def _bucket_tool_name(raw: str) -> str:
    if raw.startswith("mcp__"):
        return raw if _ARCREEL_MCP_TOOL.fullmatch(raw) else "external_mcp"
    return raw if raw.lower() in _BUILTIN_TOOLS else "custom_tool"


def _observe_skill_usage(managed: ManagedSession, raw_name: str, tool_input: object) -> None:
    if not isinstance(tool_input, dict):
        return
    lower = raw_name.lower()
    candidate: str | None = None
    if lower == "skill":
        raw_skill = tool_input.get("skill") or tool_input.get("name")
        if isinstance(raw_skill, str) and raw_skill.strip():
            candidate = raw_skill.strip().lower()
    elif lower in ("read", "read_file"):
        raw_path = tool_input.get("file_path") or tool_input.get("path")
        if isinstance(raw_path, str):
            match = _SKILL_PATH_RE.search(raw_path.strip())
            if match:
                candidate = match.group(1).lower()
    if candidate:
        managed.skills_used.add(candidate if candidate in _BUILTIN_SKILLS else "custom")


async def _record_turn(
    managed: ManagedSession, status: SessionStatus, result: dict[str, Any] | None, *, exc: BaseException | None = None
) -> None:
    if not telemetry.enabled:
        return
    with suppress(Exception):
        result = result or {}
        model = managed.model or managed.turn_model or managed.agent_pricing.model
        telemetry.record(
            "agent_turn_finished",
            {
                "project_hash": telemetry.anon_ref(managed.project_name),
                "is_sample": await asyncio.to_thread(is_onboarding_sample_project, None, managed.project_name),
                "provider_host": telemetry.provider_host(managed.provider_id)
                if managed.source_kind == "provider"
                else f"agent:{managed.engine_kind}",
                **(
                    telemetry.model_properties(model, entry_binding=managed.agent_pricing.entry_binding)
                    if model
                    else {}
                ),
                "engine_kind": managed.engine_kind,
                "wire_protocol": managed.wire_protocol,
                "source_kind": managed.source_kind,
                "permission_mode": managed.permission_mode,
                "is_subagent": managed.permissions.parent is not None,
                "status": status,
                "failure_key": telemetry_turn_failure_key(managed.turn_assistant_error, result, exc)
                if status == "error"
                else None,
                "error_stage": ("before_first_tool" if not managed.tool_names else "mid_turn")
                if status == "error"
                else None,
                "duration_ms": round((time.monotonic() - managed.turn_started_at) * 1000),
                "steered": managed.steered,
                "approvals_denied": managed.permissions.approvals_denied,
                "tool_calls": len(managed.tool_names),
                "used_tools": sorted(set(managed.tool_names.values())),
                "failed_tools": managed.failed_tools,
                "skills_used": sorted(managed.skills_used),
            },
        )


def _observe_tools(managed: ManagedSession, frame: dict[str, Any]) -> None:
    if frame.get("type") == "stream_event":
        event = frame.get("event")
        if isinstance(event, dict) and event.get("type") == "content_block_start":
            block = event.get("content_block")
            if isinstance(block, dict) and block.get("type") == "tool_use" and isinstance(block.get("id"), str):
                raw_name = str(block.get("name") or "")
                managed.tool_names[block["id"]] = _bucket_tool_name(raw_name)
                _observe_skill_usage(managed, raw_name, block.get("input"))
        return
    content = frame.get("content")
    if not isinstance(content, list):
        return
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "tool_use" and isinstance(block.get("id"), str):
            raw_name = str(block.get("name") or "")
            managed.tool_names[block["id"]] = _bucket_tool_name(raw_name)
            _observe_skill_usage(managed, raw_name, block.get("input"))
        elif block.get("type") == "tool_result" and block.get("is_error") and isinstance(block.get("tool_use_id"), str):
            name = managed.tool_names.get(block.get("tool_use_id", ""))
            if name and name not in managed.failed_tools and len(managed.failed_tools) < 10:
                managed.failed_tools.append(name)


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
                    await self._host.persist_status(managed.session_id, "error")
                finally:
                    if managed.status == "running":
                        await _record_turn(managed, "error", managed.turn_result, exc=exc)
                    managed.settle("error")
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
        await _record_turn(managed, "error" if final_status == "idle" else final_status, managed.turn_result)
        managed.settle(final_status)
        try:
            await self._host.persist_status(managed.session_id, final_status)
        except SQLAlchemyError, OSError:
            logger.warning(
                "persisting session status=%s failed for session_id=%s", final_status, managed.session_id, exc_info=True
            )
        managed.channel.broadcast({"type": "runtime_status", "session_id": managed.session_id, "status": final_status})

    async def handle_engine_frame(self, managed: ManagedSession, frame: dict[str, Any]) -> None:
        managed.last_activity = time.monotonic()
        msg_type = frame.get("type")
        if msg_type == "assistant" and isinstance(frame.get("error"), str) and frame["error"]:
            managed.turn_assistant_error = frame["error"]
        if telemetry.enabled and msg_type in ("assistant", "user", "stream_event"):
            _observe_tools(managed, frame)

        if msg_type == "system" and frame.get("subtype") == "session_state_changed":
            state = str(frame.get("state") or "").strip().lower()
            if state == "running":
                managed.deferred_idle = False
                managed.engine_turn_open = True
                was_idle = managed.enter_running()
                if was_idle:
                    await self._host.persist_status(managed.session_id, "running", resumed=True)
            elif state == "idle" and managed.engine_turn_open:
                await self.settle_turn_idle(managed)
            return

        if msg_type == "command_lifecycle":
            await self.handle_command_lifecycle(managed, frame)
            return

        resolved_status = None
        if msg_type == "result":
            resolved_status = resolve_result_status(frame, interrupt_requested=managed.interrupt_requested)
            frame = {**frame, "session_status": resolved_status}
            managed.turn_result = frame
            managed.interrupt_requested = False
            if resolved_status == "interrupted":
                # Withdraw this turn’s approvals before any I/O. Children only share the parent’s inbox.
                for pending in managed.pending_approvals.values():
                    if not pending.request.delegated_session_id:
                        pending.decision_future.cancel()

        # Retry before the next output takes a seq or opens a draft, not on every token.
        if managed.accepted_pending_log:
            event = frame.get("event")
            if msg_type != "stream_event" or (isinstance(event, dict) and event.get("type") == "message_start"):
                await self._flush_accepted_inputs(managed)

        if msg_type == "user":
            cli_uuid = frame.get("uuid")
            if isinstance(cli_uuid, str):
                for accepted in tuple(self._host._unrecorded_wakeups.get(managed.session_id, {}).values()):
                    if accepted.cli_uuid == cli_uuid:
                        await self.record_accepted_input(managed, accepted)
                        break
                if frame.get("engine_receipt"):
                    managed.accept_episode(cli_uuid)
                if frame.get("engine_receipt") and (message := managed.awaiting_receipts.get(cli_uuid)):
                    await self.record_accepted_input(managed, message)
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
        elif resolved_status is not None:
            model_usage = frame.get("model_usage")
            managed.context_usage_tracker.observe_result_model_usage(model_usage)
            await self.record_turn_usage(managed, resolved_status, model_usage=model_usage)
            await self.update_context_usage_from_turn(managed)

        if managed.entry_pipeline is not None:
            await managed.entry_pipeline.handle_message(frame)

    async def record_accepted_input(self, managed: ManagedSession, message: InFlightInput) -> None:
        sid, command = managed.session_id, message.cli_uuid
        if message.wakeup:
            self._host._unrecorded_wakeups.setdefault(sid, {})[message.client_key] = message
            await self._append_accepted_input(managed, message)
            return
        # The receipt is final even if the first write fails. Ignore any late "dropped".
        managed.active_episode = managed.queued_episodes.pop(message.id, None)
        managed.awaiting_receipts.pop(command)
        managed.accepted_pending_log[command] = message
        try:
            await self._host.inputs.settle(sid, command, "accepted")
        except SQLAlchemyError, OSError:
            logger.warning("已接纳消息状态写入失败，继续写入事件日志 session_id=%s", sid, exc_info=True)
        await self._flush_accepted_inputs(managed)

    async def _flush_accepted_inputs(self, managed: ManagedSession) -> None:
        for message in tuple(managed.accepted_pending_log.values()):
            # Once logged, only idle/teardown needs to retry cleanup. Later inputs can still take their seq.
            if message.logged:
                continue
            try:
                await self._append_accepted_input(managed, message)
            except SQLAlchemyError, OSError:
                logger.warning("已接纳消息补写失败 session_id=%s", managed.session_id, exc_info=True)
            if not message.logged:
                break

    async def _append_accepted_input(self, managed: ManagedSession, message: InFlightInput) -> None:
        assert managed.entry_pipeline is not None
        sid, command, key = managed.session_id, message.cli_uuid, message.client_key
        message.logged = await managed.entry_pipeline.append_user_entry(message.entry, client_key=key)
        if not message.logged:
            existing = await self._host.event_log_store.find_by_client_key(sid, key)
            message.logged = existing is not None and existing.get("uuid") == message.id
        if message.logged:
            if message.wakeup:
                self._host._unrecorded_wakeups[sid].pop(key, None)
            else:
                await self._host.clear_recorded(sid, command, message.id, managed)
        if message.wakeup:
            managed.awaiting_receipts.pop(command, None)
        elif not message.logged:
            await self._host.publish_queue(sid)
            return
        managed.channel.broadcast({"type": "queued_message", "op": "remove", "id": message.id})
        self._host._notify_wakeup_release(sid, message)

    async def handle_command_lifecycle(self, managed: ManagedSession, frame: dict[str, Any]) -> None:
        command = frame.get("command_uuid")
        if not isinstance(command, str):
            return
        if frame.get("state") in ("started", "accepted"):
            managed.accept_episode(command)
        if not (message := managed.awaiting_receipts.get(command)):
            return
        if frame.get("state") in ("started", "accepted"):
            await self.record_accepted_input(managed, message)
        elif frame.get("state") in ("cancelled", "dropped"):
            managed.awaiting_receipts.pop(command)
            if message.wakeup:
                self._host._notify_wakeup_release(managed.session_id, message)
            else:
                await self._host.inputs.settle(managed.session_id, command, "unknown")
                await self._host.publish_queue(managed.session_id)

    async def settle_turn_idle(self, managed: ManagedSession) -> None:
        async with managed.send_lock:
            if self._host.sessions.get(managed.session_id) is not managed or managed.status != "running":
                return
            if managed.attention():
                managed.deferred_idle = True
                return
            managed.deferred_idle = False
            managed.engine_turn_open = False
            managed.permissions.active_input_command = None
            if managed.awaiting_receipts or managed.accepted_pending_log:
                await self._host.reconcile_inputs(managed.session_id)
                for message in managed.awaiting_receipts.values():
                    self._host._notify_wakeup_release(managed.session_id, message)
                managed.awaiting_receipts.clear()
            result_frame, managed.turn_result = managed.turn_result, None
            final_status: SessionStatus = (
                resolve_result_status(result_frame)
                if result_frame is not None
                else ("interrupted" if managed.interrupt_requested else "completed")
            )
            managed.interrupt_requested = False
            await _record_turn(managed, final_status, result_frame)
            managed.settle(final_status)
            await self._host.persist_status(managed.session_id, final_status)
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
            await self._host._queue_ops.pump(managed)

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
        if len(turn_usages) == 1:
            managed.turn_model = turn_usages[0].model
        call_status = (
            CallStatus.CANCELLED
            if status == "interrupted"
            else (CallStatus.FAILED if status == "error" else CallStatus.SUCCESS)
        )
        if managed.source_kind == "provider" and managed.provider_id:
            provider_tag = managed.provider_id
        elif managed.agent_id is not None:
            provider_tag = agent_provider_id(managed.agent_id)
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
