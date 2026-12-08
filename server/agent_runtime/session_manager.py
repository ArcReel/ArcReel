"""Multi-engine SessionManager and DriverDelegatedSessionRunner."""

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, ClassVar, Literal
from uuid import uuid4

from sqlalchemy import select

from arcreel_catalog_core import ReasoningEffort
from lib.agent.agent_memory_paths import project_memory_dir
from lib.agent.permissions import (
    DEFAULT_PERMISSION_MODE,
    PermissionMode,
)
from lib.agent.pricing import AgentPricing, UpstreamApiBinding, build_anthropic_env
from lib.agent.protocols import AgentCredentialType, AgentSourceKind, WireProtocol
from lib.agent.session_config import (
    AgentSessionConfig,
    CrossEngineSwitchUnsupportedError,
    InvalidAgentConnectionSelectionError,
    MissingAgentConnectionError,
    ResolvedRuntimeSource,
    resolve_agent_session_defaults,
    resolve_session_runtime_source,
    resolve_switch_target,
)
from lib.backends.providers import PROVIDER_ANTHROPIC, CallStatus
from lib.billing.ledger import Ledger
from lib.billing.metering import Usage, token_usage
from lib.config.env_keys import ANTHROPIC_ENV_KEYS, OTHER_PROVIDER_ENV_KEYS, PROVIDER_SECRET_KEYS
from lib.config.repository import SystemSettingRepository
from lib.db import async_session_factory
from lib.db.base import DEFAULT_USER_ID
from lib.db.engine import AsyncSessionFactory
from lib.db.models.agent_connection import AgentConnection
from lib.db.models.config import SystemSetting
from lib.db.repositories.mcp_server_repo import McpServerRepository
from lib.db.repositories.usage_repo import AgentModelCall
from lib.db.repositories.wakeup_delivery_repo import WakeupDeliveryRecord
from lib.i18n import DEFAULT_LOCALE
from lib.i18n.display_names import agent_provider_id
from lib.infra.async_thread import run_sync_transaction
from lib.infra.data_root_layout import DataRootLayout
from lib.infra.logging_utils import redact_diagnostic_text
from lib.mcp_registry.models import ResolvedMcpServer
from server.agent_runtime.cli_manager import get_explicit_cli_paths_from_settings
from server.agent_runtime.context_usage import (
    ContextUsageTracker,
    snapshot_from_sdk_context_usage,
    snapshot_same_metrics,
)
from server.agent_runtime.delegation import (
    DelegatedExecutionOutcome,
    DelegatedSessionSpec,
    SessionTokenIssuer,
)
from server.agent_runtime.driver import (
    AgentEngineDriver,
    ApprovalRequest,
    ApprovalResolution,
    CapabilityUnsupportedError,
    DriverRegistry,
    EngineAccountMismatchError,
    EngineConnectionError,
    EngineInputNotSentError,
    EngineSessionHandle,
    EngineSessionSpec,
    InputReceipt,
)
from server.agent_runtime.drivers.acp import AcpEngineDriver
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver, copy_claude_thread_for_switch
from server.agent_runtime.drivers.codex import CodexDriver
from server.agent_runtime.drivers.pi import PiDriver
from server.agent_runtime.entry_pipeline import SessionEntryPipeline
from server.agent_runtime.event_log import (
    REPLAYED_USER_ECHO_ENTRY_UUID_KEY,
    REPLAYED_USER_ECHO_KEY,
    EventLogStore,
    SdkMessageNormalizer,
    build_user_entry,
)
from server.agent_runtime.failure_observation import (
    build_startup_failure_observation,
    failure_observation_json,
)
from server.agent_runtime.models import (
    ContextUsageSnapshot,
    Heartbeat,
    LiveMessage,
    QueuedMessage,
    SessionMeta,
    SessionStatus,
    SessionStreamEvent,
    SubscriptionReady,
    WithdrawalIntent,
)
from server.agent_runtime.result_status import resolve_result_status
from server.agent_runtime.session_store import SessionMetaStore
from server.agent_runtime.usage_extraction import ModelTurnUsage, TurnUsageMeter
from server.agent_runtime.wakeup_delivery import (
    ENTRY_SUBTYPE_WAKEUP_TERMINAL_RESULT,
    WAKEUP_CLIENT_KEY_PREFIX,
    wakeup_client_key,
    wakeup_presentation_client_key,
)
from server.auth import EMBEDDED_AGENT_SUB, create_token, is_auth_enabled
from server.sse_channel import IDLE, EvictNonCriticalAndSignal, SseChannel, empty_stream

logger = logging.getLogger(__name__)

APPROVAL_ALWAYS_SETTING_KEY = "agent_approval_always_rules"
_EMBEDDED_AGENT_TOKEN_EXPIRY_SECONDS = 15 * 60
_DEFAULT_EMBEDDED_API_BASE = "http://127.0.0.1:1241/api/v1"


class SessionCapacityError(Exception):
    """All concurrent session slots are occupied by running sessions."""


class UnrecordedMessageError(Exception):
    """Message was already accepted by the engine but failed to persist to the event log."""


class QueuedMessageNotFoundError(Exception):
    """Queued message not found in the active session."""


class QueuedMessageWithdrawalPendingError(Exception):
    """Withdrawal for this queued message is already in progress."""


class SessionBusyError(RuntimeError):
    """Session is running, has queued messages, or has pending questions/approvals."""


class SessionConfigSwitchError(RuntimeError):
    """Atomic session config switch failed; previous handle and config preserved."""


class SessionTranscriptTransferError(SessionConfigSwitchError):
    """Native history cannot move to the target connection; the user must start a new session."""


class SessionArchivedError(RuntimeError):
    """Legacy archived session is read-only and cannot continue chatting."""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        super().__init__(f"session {session_id} is archived read-only")


class AgentStartupError(RuntimeError):
    """Engine session startup failed with sanitized diagnostic observation."""

    def __init__(
        self,
        message: str,
        sdk_stderr: str = "",
        *,
        failure_observation: dict[str, Any] | None = None,
    ) -> None:
        self.message = message
        self.sdk_stderr = sdk_stderr
        self.failure_observation = failure_observation
        super().__init__(self._compose())

    def _compose(self) -> str:
        if self.sdk_stderr:
            return f"{self.message}\n\n{self.sdk_stderr}"
        return self.message


SwitchMode = Literal["hot", "reconnect", "noop"]
WithdrawalOutcome = Literal["withdrawn", "accepted"]
SendNowOutcome = Literal["sent", "accepted"]


def _make_agent_startup_error(
    exc: BaseException,
    *,
    project_name: str,
    session_id: str | None,
    sdk_stderr: str = "",
) -> AgentStartupError:
    failure = build_startup_failure_observation(
        exc,
        project_name=project_name,
        session_id=session_id,
        sdk_stderr=sdk_stderr,
    )
    logger.error(
        "Agent 启动失败 project_name=%s session_id=%s failure_observation=%s",
        project_name,
        session_id,
        failure_observation_json(failure),
    )
    return AgentStartupError(
        redact_diagnostic_text(exc),
        sdk_stderr=redact_diagnostic_text(sdk_stderr),
        failure_observation=failure,
    )


def _agent_model_call(usage: ModelTurnUsage) -> AgentModelCall:
    total = usage.total
    return AgentModelCall(
        model=usage.model,
        requests=tuple(
            Usage(
                quantities=token_usage(
                    input_tokens=request.total_input,
                    output_tokens=request.output,
                    cache_read_tokens=request.cache_read,
                    cache_write_5m_tokens=request.cache_write_5m,
                    cache_write_1h_tokens=request.cache_write_1h,
                )
            )
            for request in usage.requests
        ),
        input_tokens=total.total_input,
        output_tokens=total.output,
        cache_read_tokens=total.cache_read,
        cache_write_5m_tokens=total.cache_write_5m,
        cache_write_1h_tokens=total.cache_write_1h,
    )


def _content_text(content: str | list[dict[str, Any]]) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(str(block.get("text", "")) for block in content if block.get("type") == "text")


def _extract_title_from_content(content: str | list[dict[str, Any]], max_len: int = 80) -> str:
    text = " ".join(_content_text(content).split()).strip()
    if len(text) <= max_len:
        return text
    return text[: max_len - 1] + "…"


def _approval_rule_key(category: str, tool_name: str) -> str:
    return f"{category}:{tool_name.strip().lower()}"


def _parse_always_rules(raw: str | None) -> set[str]:
    if not raw or not raw.strip():
        return set()
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return {str(item) for item in data if isinstance(item, str) and item}
    except ValueError:
        pass
    return set()


def _make_session_channel() -> SseChannel:
    return SseChannel(
        overflow=EvictNonCriticalAndSignal(
            is_critical=lambda message: message.get("type") in ManagedSession._CRITICAL_MESSAGE_TYPES,
        ),
    )


def _default_driver_registry() -> DriverRegistry:
    registry = DriverRegistry()
    registry.register(ClaudeCodeDriver())
    registry.register(CodexDriver())
    registry.register(PiDriver())
    registry.register(AcpEngineDriver())
    return registry


def _build_append_system_prompt(*, project_name: str, project_cwd: Path, data_root: Path, locale: str) -> str:
    del data_root
    mem_dir = project_memory_dir(project_cwd)
    parts = [
        f"Current ArcReel project: `{project_name}` (workspace directory: `{project_cwd}`).",
        f"Project memory directory: `{mem_dir}`.",
        f"Preferred user response locale: `{locale}`.",
        "Use the bound `arcreel` MCP tools to inspect and update project assets, scripts, storyboards, timelines, generation tasks, and dual-scope LLM Wiki memory (`list/search/read/write/delete_project_memory` and `list/search/read/write/delete_user_memory`).",
    ]
    return "\n".join(parts)


async def _load_session_mcp_servers(
    session_factory: AsyncSessionFactory,
    *,
    data_root: Path,
    project_name: str,
    session_id: str | None,
    user_id: str,
) -> tuple[ResolvedMcpServer, ...]:
    """解析会话启动时要注入的已启用 MCP 服务（实例 → 项目 → 会话三层合并，密钥已解密）。"""
    async with session_factory() as db:
        repo = McpServerRepository(db, data_root=data_root)
        resolved = await repo.resolve_effective(
            project_name=project_name,
            session_id=session_id,
            user_id=user_id,
            include_disabled=False,
            decrypt_secrets=True,
        )
        return tuple(resolved)


def _build_process_env_overrides(
    *,
    api_binding: UpstreamApiBinding | None,
    model: str | None,
    role: Literal["main", "general", "review"],
) -> dict[str, str]:
    """Build strict subprocess env overrides isolating media secrets and scoping ``ARCREEL_API_TOKEN``."""
    env: dict[str, str] = {}
    for key in OTHER_PROVIDER_ENV_KEYS:
        env[key] = ""
    for key in PROVIDER_SECRET_KEYS:
        env[key] = ""
    for key in ANTHROPIC_ENV_KEYS:
        env[key] = ""
    env["ARCREEL_UPSTREAM_API_KEY"] = ""
    env["ARCREEL_UPSTREAM_BASE_URL"] = ""

    if api_binding is not None:
        if api_binding.wire_protocol == "anthropic":
            env.update(build_anthropic_env(api_binding, model))
        else:
            api_key = api_binding.api_key.strip()
            if api_key:
                env["ARCREEL_UPSTREAM_API_KEY"] = api_key
            if api_binding.base_url.strip():
                env["ARCREEL_UPSTREAM_BASE_URL"] = api_binding.base_url.strip()

    env["ARCREEL_API_TOKEN"] = ""
    if role == "main":
        env["ARCREEL_EMBEDDED_AGENT"] = "1"
        env["ARCREEL_API_BASE"] = (os.environ.get("ARCREEL_API_BASE") or _DEFAULT_EMBEDDED_API_BASE).rstrip("/")
        if is_auth_enabled():
            env["ARCREEL_API_TOKEN"] = create_token(
                EMBEDDED_AGENT_SUB, expiry_seconds=_EMBEDDED_AGENT_TOKEN_EXPIRY_SECONDS
            )

    return env


@dataclass
class PendingQuestion:
    question_id: str
    payload: dict[str, Any]
    answer_future: asyncio.Future[dict[str, str]]


@dataclass
class PendingApproval:
    approval_id: str
    request: ApprovalRequest
    decision_future: asyncio.Future[ApprovalResolution]
    submitting: bool = False


_CREDENTIAL_FINGERPRINT_SALT = secrets.token_bytes(16)


def _credential_fingerprint(binding: UpstreamApiBinding | None) -> str | None:
    if binding is None:
        return None
    values = json.dumps((binding.api_key, binding.base_url, binding.billing_mode)).encode()
    return hashlib.scrypt(values, salt=_CREDENTIAL_FINGERPRINT_SALT, n=16384, r=8, p=1).hex()


async def _credential_fingerprint_async(binding: UpstreamApiBinding | None) -> str | None:
    if binding is None:
        return None
    return await asyncio.to_thread(_credential_fingerprint, binding)


def _same_credential_fingerprint(left: str | None, right: str | None) -> bool:
    if left is None or right is None:
        return left is right
    return hmac.compare_digest(left, right)


@dataclass
class ManagedSession:
    """In-memory state of an active multi-engine session."""

    session_id: str
    handle: EngineSessionHandle
    engine_kind: str
    status: SessionStatus = "idle"
    project_name: str = ""
    channel: SseChannel = field(default_factory=_make_session_channel)
    pending_questions: dict[str, PendingQuestion] = field(default_factory=dict)
    pending_approvals: dict[str, PendingApproval] = field(default_factory=dict)
    session_allowed_rules: set[str] = field(default_factory=set)
    queued_messages: list[QueuedMessage] = field(default_factory=list)
    sent_message_entries: dict[str, str] = field(default_factory=dict)
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    entry_pipeline: SessionEntryPipeline | None = None
    initial_user_log_entry: dict[str, Any] | None = None
    last_user_prompt: str = ""
    agent_pricing: AgentPricing = field(default_factory=AgentPricing)
    billing_mode: str = "metered"
    credential_fingerprint: str | None = None
    source_kind: AgentSourceKind = "direct"
    connection_id: int | None = None
    provider_id: str | None = None
    credential_type: AgentCredentialType | None = None
    credential_id: int | None = None
    wire_protocol: WireProtocol | None = None
    state_namespace: str | None = None
    account_ref: str | None = None
    permission_mode: PermissionMode = DEFAULT_PERMISSION_MODE
    model: str | None = None
    reasoning_effort: ReasoningEffort | None = None
    mcp_token: str | None = None
    engine_turn_open: bool = False
    usage_meter: TurnUsageMeter = field(default_factory=lambda: TurnUsageMeter(resumed=False))
    context_usage: ContextUsageSnapshot | None = None
    persisted_context_usage: ContextUsageSnapshot | None = None
    context_usage_tracker: ContextUsageTracker = field(default_factory=ContextUsageTracker)
    interrupt_requested: bool = False
    last_activity: float = field(default_factory=time.monotonic)
    turn_result: dict[str, Any] | None = None
    _event_task: asyncio.Task[None] | None = None
    _running_epoch: int = 0

    _CRITICAL_MESSAGE_TYPES: ClassVar[set[str]] = {
        "result",
        "runtime_status",
        "log_entry",
        "log_turn_complete",
        "queued_message",
        "session_config",
        "context_usage",
        "ask_user_question",
        "approval",
        "approval_resolved",
    }

    def enter_running(self) -> bool:
        self._running_epoch += 1
        self.last_activity = time.monotonic()
        if self.status == "running":
            return False
        self.status = "running"
        self.turn_result = None
        return True

    def can_evict(self, *, idle_before: float | None = None) -> bool:
        return (
            self.status != "running"
            and not self.queued_messages
            and not self.pending_questions
            and not self.pending_approvals
            and (idle_before is None or self.last_activity < idle_before)
        )

    def find_queued_message(
        self, *, cli_uuid: str | None = None, message_id: str | None = None
    ) -> QueuedMessage | None:
        for queued in self.queued_messages:
            if (cli_uuid is not None and queued.cli_uuid == cli_uuid) or (
                message_id is not None and queued.id == message_id
            ):
                return queued
        return None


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
        max_sessions: int | None = None,
        idle_timeout_seconds: float | None = None,
    ) -> None:
        self.project_root = Path(project_root)
        self.data_root = Path(data_root) if data_root is not None else DataRootLayout.current().root
        self.meta_store = meta_store
        self.event_log_store = event_log_store or EventLogStore()
        self.drivers = drivers or _default_driver_registry()
        self.max_sessions: int | None = max(1, max_sessions) if max_sessions is not None else None
        self.idle_timeout_seconds: float | None = idle_timeout_seconds

        self.sessions: dict[str, ManagedSession] = {}
        self._pending_messages: dict[str, list[QueuedMessage]] = {}
        self._unrecorded_inputs: dict[str, dict[str, QueuedMessage | None]] = {}
        self._wakeup_reconcile: Callable[[str], None] | None = None
        self._pending_channels: dict[str, SseChannel] = {}
        self._config_epoch = str(uuid4())
        self._config_revisions: dict[str, int] = {}
        self._streams_stopped = asyncio.Event()
        self._patrol_task: asyncio.Task[None] | None = None
        self._autonomous_turn_listener: Callable[[str, str], None] | None = None
        self._mcp_token_registry: SessionTokenIssuer | None = None
        self._mcp_url_provider: Callable[[], str] | None = None
        self._ledger = Ledger(session_factory=self._db_session_factory())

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
        self._pending_messages.pop(session_id, None)
        self._unrecorded_inputs.pop(session_id, None)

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

    def _notify_wakeup_release(self, session_id: str, queued: QueuedMessage) -> None:
        if self._wakeup_reconcile is not None and (queued.client_key or "").startswith(WAKEUP_CLIENT_KEY_PREFIX):
            self._wakeup_reconcile(session_id)

    def set_autonomous_turn_listener(self, listener: Callable[[str, str], None] | None) -> None:
        self._autonomous_turn_listener = listener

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
            await asyncio.sleep(60.0)
            await self.evict_idle_sessions()

    async def _resolve_max_sessions(self) -> int:
        if self.max_sessions is not None:
            return max(1, self.max_sessions)
        try:
            factory = self._db_session_factory()
            async with factory() as db:
                raw = await SystemSettingRepository(db).get("agent_max_concurrent_sessions")
            return max(1, int(raw)) if raw else 5
        except Exception:
            logger.warning("读取 agent_max_concurrent_sessions 配置失败，使用默认值 5", exc_info=True)
            return 5

    async def _resolve_idle_timeout_seconds(self) -> float:
        if self.idle_timeout_seconds is not None:
            return float(self.idle_timeout_seconds)
        try:
            factory = self._db_session_factory()
            async with factory() as db:
                raw = await SystemSettingRepository(db).get("agent_session_cleanup_delay_seconds")
            return float(max(10, int(raw))) if raw else 300.0
        except Exception:
            logger.warning("读取 agent_session_cleanup_delay_seconds 配置失败，使用默认值 300", exc_info=True)
            return 300.0

    async def evict_idle_sessions(self) -> None:
        idle_timeout = await self._resolve_idle_timeout_seconds()
        cutoff = time.monotonic() - idle_timeout
        for managed in list(self.sessions.values()):
            if managed.can_evict(idle_before=cutoff):
                await self._close_resident(managed, reason="idle timeout", only_if_idle=True, idle_before=cutoff)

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
            channel = _make_session_channel()
            self._pending_channels[session_id] = channel
        return channel

    def broadcast_external_entry(self, session_id: str, entry: dict[str, Any]) -> None:
        """Broadcast an externally appended event-log entry (wakeup presentation or sub-timeline)."""
        channel = (
            self.sessions[session_id].channel if session_id in self.sessions else self._pending_channels.get(session_id)
        )
        if entry.get("subtype") == ENTRY_SUBTYPE_WAKEUP_TERMINAL_RESULT:
            key = wakeup_client_key(str(entry.get("delivery_id")))
            managed = self.sessions.get(session_id)
            messages = managed.queued_messages if managed else self._pending_messages.get(session_id, [])
            for queued in tuple(messages):
                if queued.client_key == key and queued.state == "unsent":
                    messages.remove(queued)
                    if channel is not None:
                        channel.broadcast({"type": "queued_message", "op": "remove", "id": queued.id})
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

        async def _iter() -> AsyncIterator[SessionStreamEvent]:
            yield SubscriptionReady()
            async for item in channel.iterate(queue, idle_timeout=idle_timeout):
                if item is IDLE:
                    yield Heartbeat()
                elif isinstance(item, dict):
                    yield LiveMessage(message=item)

        try:
            yield _iter()
        finally:
            await channel.unsubscribe(queue)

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

    def get_queued_messages_snapshot(self, session_id: str) -> list[dict[str, Any]]:
        managed = self.sessions.get(session_id)
        messages = managed.queued_messages if managed else self._pending_messages.get(session_id, [])
        return [q.to_payload() for q in messages if not q.withdrawn]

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
        return any(
            q.client_key == client_key and not q.withdrawn and q.state == "queued" for q in managed.queued_messages
        )

    async def get_pending_approvals_snapshot(self, session_id: str) -> list[dict[str, Any]]:
        managed = self.sessions.get(session_id)
        if managed is None:
            return []
        return [
            a.request.model_dump(mode="json")
            for a in managed.pending_approvals.values()
            if not a.submitting and not a.decision_future.done()
        ]

    def get_context_usage_snapshot(self, session_id: str) -> ContextUsageSnapshot | None:
        managed = self.sessions.get(session_id)
        return managed.context_usage if managed is not None else None

    def find_queued_message_by_client_key(self, session_id: str, client_key: str) -> dict[str, Any] | None:
        managed = self.sessions.get(session_id)
        messages = managed.queued_messages if managed else self._pending_messages.get(session_id, [])
        for q in messages:
            if q.client_key == client_key and not q.withdrawn:
                return {"queued_message": q.to_payload()}
        return None

    async def find_accepted_message(self, session_id: str, client_key: str) -> dict[str, Any] | None:
        queued = self.find_queued_message_by_client_key(session_id, client_key)
        if queued is not None:
            return queued
        entry = await self.event_log_store.find_by_client_key(session_id, client_key)
        if entry is not None:
            return {"entry": entry}
        if client_key in self._unrecorded_inputs.get(session_id, {}):
            raise UnrecordedMessageError(client_key)
        return None

    async def confirm_wakeup_received(self, delivery: WakeupDeliveryRecord) -> bool:
        key = wakeup_client_key(delivery.delivery_id)
        return self._unrecorded_inputs.get(delivery.origin_session_id, {}).get(key) is not None

    async def _load_runtime_source_and_settings(
        self,
        *,
        source_kind: AgentSourceKind = "direct",
        connection_id: int | None = None,
        provider_id: str | None = None,
        credential_type: AgentCredentialType | None = None,
        credential_id: int | None = None,
        wire_protocol: WireProtocol | None = None,
        engine_kind: str | None = None,
        state_namespace: str | None = None,
        model: str | None = None,
    ) -> tuple[ResolvedRuntimeSource, dict[str, str]]:
        factory = self._db_session_factory()
        async with factory() as db:
            settings = await SystemSettingRepository(db).get_all()
            source = await resolve_session_runtime_source(
                db,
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
            return source, settings

    async def _resolve_live_account_ref(
        self,
        driver: AgentEngineDriver,
        connection: AgentConnection | None,
        instance_cli_path: str | None,
    ) -> str | None:
        if connection is None:
            return None
        if connection.auth_mode != "oauth":
            return connection.account_ref
        try:
            probe = await driver.probe_auth(
                cli_path=connection.cli_path or instance_cli_path, state_dir=connection.state_dir
            )
            if probe.logged_in and probe.account_ref:
                return probe.account_ref
        except Exception:
            logger.debug("探测订阅账号身份失败 engine=%s", driver.engine_kind, exc_info=True)
        return None

    @staticmethod
    def _verify_account_identity(expected_account_ref: str | None, actual_account_ref: str | None) -> None:
        if expected_account_ref and actual_account_ref != expected_account_ref:
            raise EngineAccountMismatchError(
                expected_account_ref=expected_account_ref,
                actual_account_ref=actual_account_ref,
            )

    async def _load_always_allowed_rules(self) -> set[str]:
        factory = self._db_session_factory()
        async with factory() as db:
            raw = await SystemSettingRepository(db).get(APPROVAL_ALWAYS_SETTING_KEY)
        return _parse_always_rules(raw)

    async def _persist_always_allowed_rule(self, rule_key: str) -> None:
        factory = self._db_session_factory()
        async with factory() as db, db.begin():
            repo = SystemSettingRepository(db)
            await repo.insert_if_absent(APPROVAL_ALWAYS_SETTING_KEY, "[]")
            locked = (
                select(SystemSetting.value).where(SystemSetting.key == APPROVAL_ALWAYS_SETTING_KEY).with_for_update()
            )
            rules = _parse_always_rules(await db.scalar(locked))
            rules.add(rule_key)
            await repo.upsert(APPROVAL_ALWAYS_SETTING_KEY, json.dumps(sorted(rules)))

    async def _evict_if_at_capacity(self, *, excluding: str | None = None) -> None:
        max_sessions = await self._resolve_max_sessions()
        while len(self.sessions) >= max_sessions:
            candidates = (m for sid, m in self.sessions.items() if sid != excluding and m.can_evict())
            oldest = min(candidates, key=lambda m: m.last_activity, default=None)
            if oldest is None:
                raise SessionCapacityError("all session slots are busy")
            await self._close_resident(oldest, reason="capacity eviction", only_if_idle=True)

    async def _verify_live_account_via_initialize(
        self,
        *,
        driver: AgentEngineDriver,
        spec: EngineSessionSpec,
        expected_account_ref: str,
    ) -> str:
        identity_spec = replace(
            spec,
            resume_thread_id=None,
            fork_from_thread_id=None,
            fork_anchor_uuid=None,
            verified_account_ref=None,
            mcp_url=None,
            mcp_bearer_token=None,
            mcp_servers=(),
            on_question=None,
            on_approval=None,
        )
        identity_handle = await driver.open_session(identity_spec)
        try:
            await identity_handle.start()
            live_account_ref = identity_handle.account_ref
            self._verify_account_identity(expected_account_ref, live_account_ref)
        finally:
            await identity_handle.close()
        assert live_account_ref is not None
        return live_account_ref

    async def _open_handle_for_session(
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
        resume_thread_id: str | None = None,
        fork_from_thread_id: str | None = None,
        fork_anchor_uuid: str | None = None,
        expected_account_ref: str | None = None,
        existing_channel: SseChannel | None = None,
        existing_allowed_rules: set[str] | None = None,
    ) -> ManagedSession:
        connection = runtime_source.connection
        api_binding = runtime_source.api_binding
        driver = self.drivers.require(engine_kind)
        effective_permission = driver.capabilities.resolve_permission_mode(permission_mode)
        is_oauth = connection is not None and connection.auth_mode == "oauth"
        explicit_cli_path = get_explicit_cli_paths_from_settings(settings).get(driver.engine_kind)
        live_account_ref = await self._resolve_live_account_ref(driver, connection, explicit_cli_path)
        if live_account_ref is not None or not is_oauth:
            self._verify_account_identity(expected_account_ref, live_account_ref)

        project_cwd = self._project_cwd(project_name)
        pricing = runtime_source.pricing
        billing_mode = runtime_source.billing_mode
        env_overrides = _build_process_env_overrides(
            api_binding=api_binding,
            model=model,
            role="main",
        )

        mcp_url: str | None = None
        mcp_token: str | None = None
        if self._mcp_token_registry is not None and self._mcp_url_provider is not None:
            try:
                mcp_url = self._mcp_url_provider()
                issued = self._mcp_token_registry.issue(
                    session_id=session_id,
                    project_name=project_name,
                    data_root=self.data_root,
                    user_id=DEFAULT_USER_ID,
                    role="main",
                )
                mcp_token = issued.token
            except Exception:
                logger.warning(
                    "无法签发会话级回环 MCP 令牌，降级为无 MCP 启动 session_id=%s", session_id, exc_info=True
                )
                mcp_url = None
                mcp_token = None

        stderr_lines: list[str] = []

        def _on_stderr(line: str) -> None:
            logger.warning("agent engine stderr (%s): %s", engine_kind, redact_diagnostic_text(line))
            if len(stderr_lines) < 200:
                stderr_lines.append(line)

        managed_holder: list[ManagedSession] = []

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
            try:
                return await fut
            finally:
                managed.pending_questions.pop(question_id, None)

        async def _on_approval(request: ApprovalRequest) -> ApprovalResolution:
            managed = managed_holder[0]
            rule_key = _approval_rule_key(request.category, request.tool_name)
            if rule_key in managed.session_allowed_rules:
                return ApprovalResolution(decision="allow_once")
            always_rules = await self._load_always_allowed_rules()
            if rule_key in always_rules:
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
            try:
                return await fut
            except Exception, asyncio.CancelledError:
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

        handle = None
        try:
            effective_mcp_servers = await _load_session_mcp_servers(
                self._db_session_factory(),
                data_root=self.data_root,
                project_name=project_name,
                session_id=session_id,
                user_id=DEFAULT_USER_ID,
            )

            spec = EngineSessionSpec(
                session_id=session_id,
                project_name=project_name,
                project_cwd=project_cwd,
                data_root=self.data_root,
                user_id=DEFAULT_USER_ID,
                role="main",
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
                append_system_prompt=_build_append_system_prompt(
                    project_name=project_name,
                    project_cwd=project_cwd,
                    data_root=self.data_root,
                    locale=locale,
                ),
                env_overrides=env_overrides,
                pricing=pricing,
                on_stderr=_on_stderr,
                on_question=_on_question,
                on_approval=_on_approval,
            )

            if (
                is_oauth
                and expected_account_ref
                and live_account_ref is None
                and (resume_thread_id or fork_from_thread_id)
            ):
                live_account_ref = await self._verify_live_account_via_initialize(
                    driver=driver,
                    spec=spec,
                    expected_account_ref=expected_account_ref,
                )

            if is_oauth and live_account_ref is not None:
                spec = replace(spec, verified_account_ref=live_account_ref)

            handle = await driver.open_session(spec)
            fingerprint = await _credential_fingerprint_async(api_binding)
            channel = existing_channel or self._get_or_create_channel(session_id)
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
                connection_id=connection.id if connection is not None else None,
                provider_id=api_binding.provider_id if api_binding is not None else None,
                credential_type=api_binding.credential_type if api_binding is not None else None,
                credential_id=api_binding.credential_id if api_binding is not None else None,
                wire_protocol=api_binding.wire_protocol if api_binding is not None else None,
                state_namespace=api_binding.state_namespace if api_binding is not None else None,
                account_ref=live_account_ref,
                permission_mode=effective_permission,
                model=model,
                reasoning_effort=reasoning_effort,
                mcp_token=mcp_token,
                usage_meter=TurnUsageMeter(resumed=bool(resume_thread_id)),
                context_usage_tracker=ContextUsageTracker(pricing=pricing),
            )
            managed.entry_pipeline = SessionEntryPipeline(
                self.event_log_store,
                session_id_provider=lambda: session_id,
                broadcast=channel.broadcast,
                project_name_provider=lambda: project_name,
            )
            managed_holder.append(managed)

            await handle.start()
            actual_account_ref = (handle.account_ref or live_account_ref) if is_oauth else live_account_ref
            if is_oauth and actual_account_ref is None and connection is not None:
                expected_account_ref = expected_account_ref or connection.account_ref
            self._verify_account_identity(expected_account_ref, actual_account_ref)
            managed.account_ref = actual_account_ref
        except BaseException as exc:
            pending_channel = self._pending_channels.get(session_id)
            if pending_channel is not None and not pending_channel.has_subscribers:
                self._pending_channels.pop(session_id, None)
            if self._mcp_token_registry is not None and mcp_token:
                self._mcp_token_registry.revoke(mcp_token)
            if handle is not None:
                with contextlib.suppress(Exception):
                    await handle.close()
            if isinstance(exc, (EngineAccountMismatchError, CapabilityUnsupportedError)) or not isinstance(
                exc, Exception
            ):
                raise
            raise _make_agent_startup_error(
                exc,
                project_name=project_name,
                session_id=session_id,
                sdk_stderr="\n".join(stderr_lines),
            ) from exc

        return managed

    def _install_resident(self, managed: ManagedSession) -> None:
        self._pending_channels.pop(managed.session_id, None)
        managed.queued_messages.extend(self._pending_messages.pop(managed.session_id, []))
        self.sessions[managed.session_id] = managed
        managed._event_task = asyncio.create_task(
            self._consume_handle_events(managed),
            name=f"agent-events-{managed.session_id[:8]}",
        )

    def _revoke_mcp_token(self, managed: ManagedSession) -> None:
        if self._mcp_token_registry is not None and managed.mcp_token:
            self._mcp_token_registry.revoke(managed.mcp_token)
        managed.mcp_token = None

    async def _consume_handle_events(self, managed: ManagedSession) -> None:
        try:
            async for frame in managed.handle.events():
                if frame.get("subtype") == "session_state_changed" and frame.get("state") == "idle":
                    await self._handle_engine_frame(managed, frame)
                else:
                    async with managed.send_lock:
                        if self.sessions.get(managed.session_id) is not managed:
                            break
                        await self._handle_engine_frame(managed, frame)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("引擎事件流异常 session_id=%s", managed.session_id)
            async with managed.send_lock:
                if self.sessions.get(managed.session_id) is not managed:
                    return
                try:
                    await self._record_turn_usage(managed, "error")
                    await self.meta_store.update_status(managed.session_id, "error")
                finally:
                    managed.status = "error"
                    self._detach_resident(managed)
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
                    await self._teardown_managed(managed)
        finally:
            async with managed.send_lock:
                if self.sessions.get(managed.session_id) is managed:
                    await self._settle_disconnected_turn(managed)
                    self._detach_resident(managed)
                    await self._teardown_managed(managed)

    async def _settle_disconnected_turn(self, managed: ManagedSession) -> None:
        if managed.status != "running":
            return
        final_status: SessionStatus = (
            resolve_result_status(managed.turn_result)
            if managed.turn_result is not None
            else ("interrupted" if managed.interrupt_requested else "idle")
        )
        managed.status = final_status
        with contextlib.suppress(Exception):
            await self.meta_store.update_status(managed.session_id, final_status)
        managed.channel.broadcast({"type": "runtime_status", "session_id": managed.session_id, "status": final_status})

    async def _handle_engine_frame(self, managed: ManagedSession, frame: dict[str, Any]) -> None:
        managed.last_activity = time.monotonic()
        msg_type = frame.get("type")

        if msg_type == "system" and frame.get("subtype") == "session_state_changed":
            state = str(frame.get("state") or "").strip().lower()
            if state == "running":
                managed.engine_turn_open = True
                was_idle = managed.enter_running()
                if was_idle:
                    await self.meta_store.update_status(managed.session_id, "running")
                    if self._autonomous_turn_listener is not None:
                        with contextlib.suppress(Exception):
                            self._autonomous_turn_listener(managed.project_name, managed.session_id)
            elif state == "idle" and managed.engine_turn_open:
                await self._settle_turn_idle(managed)
            return

        if msg_type == "command_lifecycle":
            await self._handle_command_lifecycle(managed, frame)
            return

        if msg_type == "user":
            cli_uuid = frame.get("uuid")
            if isinstance(cli_uuid, str):
                unrecorded = self._unrecorded_inputs.get(managed.session_id, {})
                for accepted in tuple(unrecorded.values()):
                    if accepted is not None and accepted.cli_uuid == cli_uuid:
                        managed.sent_message_entries[cli_uuid] = accepted.id
                        await self._record_accepted_input(managed, accepted)
                        break
            if isinstance(cli_uuid, str) and cli_uuid in managed.sent_message_entries:
                content = frame.get("content")
                if isinstance(content, str | list):
                    managed.last_user_prompt = _content_text(content)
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
                await self._update_context_usage_from_turn(managed)
        elif msg_type == "result":
            model_usage = frame.get("model_usage")
            managed.context_usage_tracker.observe_result_model_usage(model_usage)
            resolved_status = resolve_result_status(frame, interrupt_requested=managed.interrupt_requested)
            frame = {**frame, "session_status": resolved_status}
            managed.turn_result = frame
            managed.interrupt_requested = False
            await self._record_turn_usage(managed, resolved_status, model_usage=model_usage)
            await self._update_context_usage_from_turn(managed)

        if managed.entry_pipeline is not None:
            await managed.entry_pipeline.handle_message(frame)

    async def _record_accepted_input(self, managed: ManagedSession, message: QueuedMessage) -> None:
        assert managed.entry_pipeline is not None
        key = message.client_key
        if key is not None:
            self._unrecorded_inputs.setdefault(managed.session_id, {})[key] = message
        await managed.entry_pipeline.append_user_entry(message.entry, client_key=key)
        if key is not None:
            try:
                recorded = await self.event_log_store.find_by_client_key(managed.session_id, key)
            except Exception:
                logger.exception("无法确认已接纳消息的日志条目 session_id=%s", managed.session_id)
                return
            if recorded is not None:
                unrecorded = self._unrecorded_inputs.get(managed.session_id, {})
                unrecorded.pop(key, None)
                if not unrecorded:
                    self._unrecorded_inputs.pop(managed.session_id, None)

    async def _handle_command_lifecycle(self, managed: ManagedSession, frame: dict[str, Any]) -> None:
        cmd_uuid = frame.get("command_uuid")
        if not isinstance(cmd_uuid, str):
            return
        queued = managed.find_queued_message(cli_uuid=cmd_uuid)
        if queued is None:
            return
        state = frame.get("state")
        if state in ("started", "accepted"):
            if state == "started":
                managed.last_user_prompt = _content_text(queued.content)
            await self._record_accepted_input(managed, queued)
        elif state in ("cancelled", "dropped"):
            if queued.withdrawal == "send_now":
                self._confirm_send_now_withdrawal(managed, queued)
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
        self._notify_wakeup_release(managed.session_id, queued)

    async def _settle_turn_idle(self, managed: ManagedSession) -> None:
        async with managed.send_lock:
            if self.sessions.get(managed.session_id) is not managed or managed.status != "running":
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
            await self.meta_store.update_status(managed.session_id, final_status)
            epoch = managed._running_epoch
            revision = self.config_revision(managed.session_id)
            handle = managed.handle
            model = managed.model
        snap = None
        if handle.capabilities.supports_context_usage:
            try:
                async with asyncio.timeout(2.0):
                    raw_usage = await handle.get_context_usage()
                snap = snapshot_from_sdk_context_usage(raw_usage, fallback_model=model)
            except Exception:
                logger.debug("采集空闲上下文用量失败 session_id=%s", managed.session_id, exc_info=True)
        async with managed.send_lock:
            resident = self.sessions.get(managed.session_id)
            if resident is None or resident.handle is not handle or resident._running_epoch != epoch:
                return
            if snap is not None and self.config_revision(managed.session_id) == revision:
                await self._publish_context_usage(managed, snap)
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

    async def _record_turn_usage(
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
            await self._ledger.record_agent_turn(
                project_name=managed.project_name,
                session_id=managed.session_id,
                prompt=prompt or None,
                user_id=DEFAULT_USER_ID,
                provider=provider_tag,
                pricing=managed.agent_pricing,
                status=call_status,
                calls=[_agent_model_call(u) for u in turn_usages],
                billing_mode=managed.billing_mode,
            )
        except Exception:
            logger.exception("记录 Agent 轮次用量失败 session_id=%s", managed.session_id)

    async def _update_context_usage_from_turn(self, managed: ManagedSession) -> None:
        snap = managed.context_usage_tracker.build_fallback_snapshot()
        if snap is not None:
            await self._publish_context_usage(managed, snap)

    async def _publish_context_usage(self, managed: ManagedSession, snap: ContextUsageSnapshot) -> None:
        if self.sessions.get(managed.session_id) is not managed or snapshot_same_metrics(managed.context_usage, snap):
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
            with contextlib.suppress(Exception):
                await self.meta_store.update_context_usage(managed.session_id, snap)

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
        await self._evict_if_at_capacity()
        runtime_source, settings = await self._load_runtime_source_and_settings(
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
        resolved_title = title or _extract_title_from_content(content)

        managed = await self._open_handle_for_session(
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
            await self.meta_store.create(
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
            authoritative, _ = await self.event_log_store.append_user_entry(
                session_id,
                entry,
                client_key=client_key,
            )
            managed.initial_user_log_entry = authoritative
            managed.channel.broadcast({"type": "log_entry", "session_id": session_id, "entry": authoritative})

            cli_uuid = str(uuid4())
            managed.sent_message_entries[cli_uuid] = str(authoritative["uuid"])
            managed.last_user_prompt = _content_text(content)
            managed.enter_running()
            await self.meta_store.update_status(session_id, "running")
            try:
                await managed.handle.send_message(content, message_uuid=cli_uuid)
            except EngineInputNotSentError:
                raise
            except Exception, asyncio.CancelledError:
                self._install_resident(managed)
                raise
        except BaseException:
            if self.sessions.get(session_id) is managed:
                raise
            await self._teardown_managed(managed)
            with contextlib.suppress(Exception):
                await self.event_log_store.delete_session(session_id)
            with contextlib.suppress(Exception):
                await self.meta_store.delete(session_id)
            raise

        self._install_resident(managed)
        return session_id

    async def _ensure_resident(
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
        resident = self.sessions.get(session_id)
        if resident is None:
            await self._evict_if_at_capacity(excluding=session_id)
        elif meta.source_kind != "provider" and meta.connection_id is None:
            async with resident.send_lock:
                if (current := self.sessions.get(session_id)) is not None:
                    return current

        try:
            runtime_source, settings = await self._load_runtime_source_and_settings(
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
        except MissingAgentConnectionError:
            if resident is not None:
                async with resident.send_lock:
                    if self.sessions.get(session_id) is not resident or resident.status == "running":
                        raise
                    self._detach_resident(resident)
                await self._teardown_managed(resident)
            raise

        expected_fingerprint = (
            await _credential_fingerprint_async(runtime_source.api_binding)
            if resident is not None and meta.source_kind == "provider"
            else None
        )
        async with resident.send_lock if resident else contextlib.nullcontext():
            current = self.sessions.get(session_id)
            if current is not None:
                credential_changed = meta.source_kind == "provider" and not _same_credential_fingerprint(
                    current.credential_fingerprint, expected_fingerprint
                )
                if credential_changed and current.status == "running":
                    raise SessionBusyError(
                        "Credential was updated while a turn is running; retry once the current turn finishes."
                    )
                if current is not resident or current.status == "running" or not credential_changed:
                    return current
                if not current.handle.capabilities.supports_cold_resume and await self.event_log_store.has_entries(
                    session_id
                ):
                    return current
            managed = await self._resume_resident(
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
                self._detach_resident(current)
            self._install_resident(managed)
        if current is not None:
            await self._teardown_managed(current, close_channel=False)
        return managed

    async def _resume_resident(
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
        driver = self.drivers.require(engine_kind)
        resume_thread_id = meta.engine_thread_id if resumable and not fork_from_thread_id else None

        bound_engine = meta.engine_kind
        if (resume_thread_id or fork_from_thread_id) and bound_engine not in (None, "legacy_sdk", engine_kind):
            raise CrossEngineSwitchUnsupportedError(current_engine=bound_engine, target_engine=engine_kind)

        if resumable and not fork_from_thread_id and await self.event_log_store.has_entries(session_id):
            if not driver.capabilities.supports_cold_resume:
                raise CapabilityUnsupportedError("cold_resume", engine_kind=driver.engine_kind)
            if not resume_thread_id:
                exc = EngineConnectionError("Cannot restore recorded history without a native thread binding")
                raise _make_agent_startup_error(exc, project_name=meta.project_name, session_id=session_id) from exc

        managed = await self._open_handle_for_session(
            session_id=session_id,
            project_name=meta.project_name,
            runtime_source=runtime_source,
            settings=settings,
            engine_kind=engine_kind,
            model=meta.model,
            reasoning_effort=meta.reasoning_effort,
            permission_mode=meta.permission_mode,
            locale=locale,
            resume_thread_id=resume_thread_id,
            fork_from_thread_id=fork_from_thread_id,
            fork_anchor_uuid=fork_anchor_uuid,
            expected_account_ref=meta.account_ref,
            existing_channel=resident.channel if resident else None,
            existing_allowed_rules=resident.session_allowed_rules if resident else None,
        )
        try:
            if (
                managed.handle.engine_thread_id
                or managed.account_ref
                or managed.permission_mode != meta.permission_mode
            ):
                updated = await self.meta_store.update_engine_binding(
                    session_id,
                    engine_thread_id=managed.handle.engine_thread_id,
                    account_ref=managed.account_ref,
                    engine_kind=managed.engine_kind,
                    permission_mode=managed.permission_mode,
                )
                if not updated:
                    raise FileNotFoundError(session_id)
        except BaseException as exc:
            await self._teardown_managed(managed)
            if isinstance(exc, Exception):
                raise _make_agent_startup_error(exc, project_name=meta.project_name, session_id=session_id) from exc
            raise
        return managed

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
        managed = await self._ensure_resident(
            session_id,
            meta=meta,
            locale=locale,
            resumable=resumable,
            fork_from_thread_id=fork_from_thread_id,
            fork_anchor_uuid=fork_anchor_uuid,
        )
        async with managed.send_lock:
            if client_key:
                existing = await self.find_accepted_message(session_id, client_key)
                if existing is not None:
                    return existing

            entry = user_entry or build_user_entry(
                [{"type": "text", "text": content}] if isinstance(content, str) else content
            )
            cli_uuid = str(uuid4())
            if not meta.title:
                title = _extract_title_from_content(content)
                if title:
                    with contextlib.suppress(Exception):
                        await self.meta_store.update_title(session_id, title)

            queued = None
            authoritative = None
            if managed.status == "running":
                queued = QueuedMessage(entry=entry, cli_uuid=cli_uuid, content=content, client_key=client_key)
            else:
                authoritative, created = await self.event_log_store.append_user_entry(
                    session_id, entry, client_key=client_key
                )
                if not created:
                    return {"entry": authoritative}

            uncertain = None
            try:
                await managed.handle.send_message(content, message_uuid=cli_uuid)
            except EngineInputNotSentError:
                if authoritative is not None:
                    await self.event_log_store.retract_unsent_entry(session_id, authoritative["seq"])
                raise
            except (Exception, asyncio.CancelledError) as exc:
                uncertain = exc

            managed.sent_message_entries[cli_uuid] = str(entry["uuid"])
            if queued is not None:
                managed.queued_messages.append(queued)
                managed.channel.broadcast({"type": "queued_message", "op": "upsert", "message": queued.to_payload()})
                accepted = {"queued_message": queued.to_payload()}
            else:
                assert authoritative is not None
                managed.channel.broadcast({"type": "log_entry", "session_id": session_id, "entry": authoritative})
                managed.last_user_prompt = _content_text(content)
                managed.enter_running()
                await self.meta_store.update_status(session_id, "running")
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
        managed = await self._ensure_resident(session_id, meta=meta, locale=locale, resumable=True)
        async with managed.send_lock:
            existing = await self.event_log_store.find_by_client_key(session_id, client_key)
            if existing is not None:
                return InputReceipt(message_uuid=str(existing.get("uuid") or ""), accepted_by_engine=True, queued=False)

            unrecorded = self._unrecorded_inputs.get(session_id, {})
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
                await self._record_accepted_input(managed, queued)
                try:
                    await self.meta_store.update_status(session_id, "running")
                except Exception:
                    logger.exception("已接纳唤醒的会话状态写入失败 session_id=%s", session_id)
                return receipt

            managed.queued_messages.append(queued)
            managed.channel.broadcast({"type": "queued_message", "op": "upsert", "message": queued.to_payload()})
            return InputReceipt(message_uuid=cli_uuid, accepted_by_engine=False, queued=True)

    async def answer_user_question(self, session_id: str, question_id: str, answers: dict[str, str]) -> None:
        managed = self.sessions.get(session_id)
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
        managed = self.sessions.get(session_id)
        if managed is None:
            raise FileNotFoundError(f"session {session_id} is not active")
        pending = managed.pending_approvals.get(approval_id)
        if pending is None:
            raise FileNotFoundError(f"pending approval {approval_id} not found")
        if pending.submitting or pending.decision_future.done():
            raise FileNotFoundError(f"approval {approval_id} was already resolved")
        pending.submitting = True
        rule_key = _approval_rule_key(pending.request.category, pending.request.tool_name)
        try:
            if resolution.decision == "allow_always":
                await self._persist_always_allowed_rule(rule_key)
                if pending.decision_future.done():
                    return "rule_saved"
        except Exception as exc:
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
        managed = self.sessions.get(session_id)
        messages = managed.queued_messages if managed else self._pending_messages.get(session_id, [])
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
        channel = managed.channel if managed else self._pending_channels.get(session_id)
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
        self._notify_wakeup_release(session_id, queued)
        return "withdrawn", queued

    async def resend_queued_message(
        self,
        session_id: str,
        message_id: str,
        *,
        meta: SessionMeta,
        locale: str = DEFAULT_LOCALE,
    ) -> QueuedMessage:
        if not any(item["id"] == message_id for item in self.get_queued_messages_snapshot(session_id)):
            raise QueuedMessageNotFoundError(message_id)
        managed = await self._ensure_resident(session_id, meta=meta, locale=locale)
        async with managed.send_lock:
            queued = managed.find_queued_message(message_id=message_id)
            if queued is None or queued.withdrawn:
                raise QueuedMessageNotFoundError(message_id)
            if queued.state == "queued":
                return queued
            recorded = queued.client_key and await self.event_log_store.find_by_client_key(
                session_id, queued.client_key
            )
            if not recorded and queued.client_key and queued.client_key.startswith(WAKEUP_CLIENT_KEY_PREFIX):
                delivery_id = queued.client_key.removeprefix(WAKEUP_CLIENT_KEY_PREFIX)
                recorded = await self.event_log_store.find_by_client_key(
                    session_id, wakeup_presentation_client_key(delivery_id)
                )
            if recorded:
                managed.queued_messages.remove(queued)
                managed.channel.broadcast({"type": "queued_message", "op": "remove", "id": queued.id})
                raise QueuedMessageNotFoundError(message_id)
            await self._redeliver(managed, queued)
            return queued

    async def _redeliver(
        self, managed: ManagedSession, queued: QueuedMessage, *, priority: Literal["now"] | None = None
    ) -> None:
        managed.sent_message_entries[queued.cli_uuid] = queued.id
        queued.state = "queued"
        try:
            await managed.handle.send_message(queued.content, message_uuid=queued.cli_uuid, priority=priority)
        except EngineInputNotSentError:
            managed.sent_message_entries.pop(queued.cli_uuid, None)
            queued.state = "unsent"
            self._notify_wakeup_release(managed.session_id, queued)
            raise
        finally:
            managed.channel.broadcast({"type": "queued_message", "op": "upsert", "message": queued.to_payload()})

    def _confirm_send_now_withdrawal(self, managed: ManagedSession, queued: QueuedMessage) -> None:
        managed.sent_message_entries.pop(queued.cli_uuid, None)
        queued.cli_uuid = str(uuid4())
        queued.state = "unsent"
        queued.withdrawal = None
        sid = managed.session_id
        resident = self.sessions.get(sid)
        if resident is not managed:
            messages = resident.queued_messages if resident else self._pending_messages.setdefault(sid, [])
            messages.append(queued)
            unknown = self._unrecorded_inputs.get(sid, {})
            if queued.client_key is not None and unknown.get(queued.client_key) is None:
                unknown.pop(queued.client_key, None)
                if not unknown:
                    self._unrecorded_inputs.pop(sid, None)
        channel = resident.channel if resident else self._pending_channels.get(sid)
        if channel is not None:
            channel.broadcast({"type": "queued_message", "op": "upsert", "message": queued.to_payload()})

    async def send_queued_message_now(
        self,
        session_id: str,
        message_id: str,
        *,
        before_deliver: Callable[[], Awaitable[SessionMeta]] | None = None,
    ) -> SendNowOutcome:
        managed = self.sessions.get(session_id)
        if managed is None:
            raise QueuedMessageNotFoundError(message_id)
        queued = managed.find_queued_message(message_id=message_id)
        if queued is None or queued.withdrawn:
            raise QueuedMessageNotFoundError(message_id)
        if before_deliver is not None:
            await before_deliver()
        if self.sessions.get(session_id) is not managed or queued not in managed.queued_messages:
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
                    self._confirm_send_now_withdrawal(managed, queued)
                if self.sessions.get(session_id) is not managed:
                    raise EngineInputNotSentError("Engine disconnected before redelivery")
                queued.withdrawal = None
                await self._redeliver(managed, queued, priority="now")
            return "sent"
        finally:
            queued.withdrawing = False

    async def interrupt_session(self, session_id: str) -> SessionStatus:
        managed = self.sessions.get(session_id)
        if managed is None:
            meta = await self.meta_store.get(session_id)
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

        managed = self.sessions.get(session_id)
        if managed is not None and not managed.can_evict():
            raise SessionBusyError(f"session {session_id} is busy")

        runtime_source, settings = await self._load_runtime_source_and_settings(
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
        driver = self.drivers.require(resolved_engine_kind)
        effective_permission = driver.capabilities.resolve_permission_mode(target_permission_mode)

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
        same_permission = effective_permission == meta.permission_mode

        if same_source and same_model and same_effort and same_permission:
            if defaults is not None:
                await self.meta_store.update_config(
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
            return "noop"

        switch_mode: SwitchMode = "reconnect"
        new_managed: ManagedSession | None = None
        clear_context = not (same_source and same_model)

        resume_thread = meta.engine_thread_id
        target_account = meta.account_ref if same_source else (connection.account_ref if connection else None)
        if not same_source and resolved_engine_kind == meta.engine_kind == "claude_code":
            source_ref: AgentConnection | UpstreamApiBinding | str | None
            if meta.source_kind == "provider" and meta.state_namespace:
                source_ref = meta.state_namespace
            else:
                try:
                    prev_source, _ = await self._load_runtime_source_and_settings(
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
                    data_root=self.data_root,
                    project_cwd=self._project_cwd(meta.project_name),
                    thread_id=resume_thread,
                    has_history=await self.event_log_store.has_entries(session_id),
                )
            except ValueError as exc:
                raise SessionTranscriptTransferError(f"Claude transcript transfer failed: {exc}") from exc
            except OSError as exc:
                raise SessionConfigSwitchError(f"Claude transcript copy failed: {exc}") from exc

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
            if can_hot_switch:
                try:
                    if not same_model:
                        await managed.handle.set_model(target_model)
                    if not same_permission:
                        await managed.handle.set_permission_mode(effective_permission)
                    switch_mode = "hot"
                except BaseException as exc:
                    try:
                        if not same_model:
                            await managed.handle.set_model(meta.model)
                        if not same_permission:
                            await managed.handle.set_permission_mode(meta.permission_mode)
                    except BaseException:
                        await self.close_session(session_id, reason="hot switch rollback failed")
                    if not isinstance(exc, Exception):
                        raise
                    raise SessionConfigSwitchError(f"hot config switch failed: {exc}") from exc
            else:
                if await self.event_log_store.has_entries(session_id) and not driver.capabilities.supports_cold_resume:
                    raise CapabilityUnsupportedError("cold_resume", engine_kind=driver.engine_kind)
                try:
                    new_managed = await self._open_handle_for_session(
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
                    switch_mode = "reconnect"
                except (
                    EngineAccountMismatchError,
                    MissingAgentConnectionError,
                    AgentStartupError,
                    CapabilityUnsupportedError,
                ):
                    raise
                except Exception as exc:
                    raise SessionConfigSwitchError(f"reconnect config switch failed: {exc}") from exc
        else:
            is_oauth = connection is not None and connection.auth_mode == "oauth"
            explicit_cli_path = get_explicit_cli_paths_from_settings(settings).get(resolved_engine_kind)
            live_account = await self._resolve_live_account_ref(driver, connection, explicit_cli_path)
            expected_account = target_account or (
                connection.account_ref if is_oauth and connection is not None else None
            )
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
                    project_cwd=self._project_cwd(meta.project_name),
                    data_root=self.data_root,
                    user_id=DEFAULT_USER_ID,
                    role="main",
                    connection=connection,
                    api_binding=api_binding,
                    model=target_model,
                    reasoning_effort=target_reasoning_effort,
                    permission_mode=effective_permission,
                    locale=locale,
                    env_overrides=_build_process_env_overrides(
                        api_binding=api_binding,
                        model=target_model,
                        role="main",
                    ),
                    pricing=runtime_source.pricing,
                    on_stderr=_on_identity_stderr,
                )
                try:
                    live_account = await self._verify_live_account_via_initialize(
                        driver=driver,
                        spec=identity_spec,
                        expected_account_ref=expected_account,
                    )
                except EngineAccountMismatchError:
                    raise
                except Exception as exc:
                    raise _make_agent_startup_error(
                        exc,
                        project_name=meta.project_name,
                        session_id=session_id,
                        sdk_stderr="\n".join(stderr_lines),
                    ) from exc
            else:
                self._verify_account_identity(target_account, live_account)
            target_account = live_account

        new_account_ref = new_managed.account_ref if new_managed is not None else target_account
        final_namespace = api_binding.state_namespace if api_binding is not None else None
        try:
            async with managed.send_lock if managed is not None else contextlib.nullcontext():
                updated = await self.meta_store.update_config(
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
                if new_managed is not None and managed is not None:
                    self._install_resident(new_managed)
                elif managed is not None:
                    managed.agent_pricing = runtime_source.pricing
                    managed.billing_mode = runtime_source.billing_mode
                    managed.model = target_model
                    managed.reasoning_effort = target_reasoning_effort
                    managed.permission_mode = effective_permission
                    if clear_context:
                        managed.context_usage_tracker = ContextUsageTracker(pricing=runtime_source.pricing)
                        managed.context_usage = None
                        managed.persisted_context_usage = None

                rev = self._config_revisions.get(session_id, 0) + 1
                self._config_revisions[session_id] = rev
        except BaseException as exc:
            if new_managed is not None:
                await self._teardown_managed(new_managed)
            elif managed is not None and switch_mode == "hot":
                await self.close_session(session_id, reason="config commit failed")
            if isinstance(exc, Exception):
                raise _make_agent_startup_error(
                    exc, project_name=meta.project_name, session_id=session_id, sdk_stderr=""
                ) from exc
            raise

        if new_managed is not None and managed is not None:
            await self._teardown_managed(managed, close_channel=False)
        channel = (
            self.sessions[session_id].channel if session_id in self.sessions else self._pending_channels.get(session_id)
        )
        if channel is not None:
            channel.broadcast(
                {
                    "type": "session_config",
                    "session_id": session_id,
                    "config_epoch": self._config_epoch,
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
                    "capabilities": driver.capabilities.model_dump(mode="json"),
                    **(extra_broadcast or {}),
                }
            )
            if clear_context:
                channel.broadcast({"type": "context_usage", "session_id": session_id, "context_usage": None})
        return switch_mode

    def _detach_resident(self, managed: ManagedSession) -> None:
        sid = managed.session_id
        if self.sessions.get(sid) is not managed:
            return
        self.sessions.pop(sid)
        if managed.channel.has_subscribers:
            self._pending_channels[sid] = managed.channel
        for queued in managed.queued_messages:
            if queued.withdrawn:
                continue
            if queued.state == "unsent":
                self._pending_messages.setdefault(sid, []).append(queued)
            else:
                if queued.client_key is not None:
                    self._unrecorded_inputs.setdefault(sid, {}).setdefault(queued.client_key, None)
                managed.channel.broadcast({"type": "queued_message", "op": "remove", "id": queued.id})
                self._notify_wakeup_release(sid, queued)

    async def close_session(self, session_id: str, *, reason: str = "") -> None:
        managed = self.sessions.get(session_id)
        if managed is not None:
            await self._close_resident(managed, reason=reason)

    async def _close_resident(
        self,
        managed: ManagedSession,
        *,
        reason: str,
        only_if_idle: bool = False,
        idle_before: float | None = None,
    ) -> None:
        async with managed.send_lock:
            if self.sessions.get(managed.session_id) is not managed:
                return
            if only_if_idle and not managed.can_evict(idle_before=idle_before):
                return
            was_running = managed.status == "running"
            await self._settle_disconnected_turn(managed)
            self._detach_resident(managed)
        logger.debug("关闭会话 session_id=%s reason=%s", managed.session_id, reason)
        await self._teardown_managed(managed, interrupt_first=was_running)

    async def _teardown_managed(
        self, managed: ManagedSession, *, close_channel: bool = False, interrupt_first: bool = False
    ) -> None:
        self._revoke_mcp_token(managed)
        for pq in list(managed.pending_questions.values()):
            if not pq.answer_future.done():
                pq.answer_future.cancel()
        managed.pending_questions.clear()
        for pa in list(managed.pending_approvals.values()):
            if not pa.decision_future.done():
                pa.decision_future.cancel()
        managed.pending_approvals.clear()

        with contextlib.suppress(Exception):
            await managed.handle.close(interrupt_first=interrupt_first or managed.status == "running")

        if (
            managed._event_task is not None
            and managed._event_task is not asyncio.current_task()
            and not managed._event_task.done()
        ):
            managed._event_task.cancel()
            with contextlib.suppress(BaseException):
                await managed._event_task

        if close_channel:
            managed.channel.end_streams()

    async def shutdown_gracefully(self) -> None:
        self.stop_streams()
        if self._patrol_task is not None and not self._patrol_task.done():
            self._patrol_task.cancel()
            with contextlib.suppress(BaseException):
                await self._patrol_task
        for sid in list(self.sessions):
            await self.close_session(sid, reason="server shutdown")
        self._pending_channels.clear()
        self._pending_messages.clear()
        self._unrecorded_inputs.clear()


class DriverDelegatedSessionRunner:
    """Production ``DelegatedSessionRunner`` running single-layer child sessions on ``DriverRegistry``."""

    def __init__(
        self,
        *,
        drivers: DriverRegistry,
        meta_store: SessionMetaStore,
        session_factory=None,
        ledger: Ledger | None = None,
    ) -> None:
        self._drivers = drivers
        self._meta_store = meta_store
        self._session_factory = (
            session_factory or getattr(meta_store, "_session_factory", None) or async_session_factory
        )
        self._ledger = ledger or Ledger(session_factory=self._session_factory)

    async def run_delegated_session(self, spec: DelegatedSessionSpec) -> DelegatedExecutionOutcome:
        runtime_source, settings, model = await self._resolve_child_source(spec)
        engine_kind = runtime_source.engine_kind
        driver = self._drivers.require(engine_kind)

        project_cwd = DataRootLayout(spec.data_root).projects_dir / spec.project_name
        env_overrides = _build_process_env_overrides(
            api_binding=runtime_source.api_binding,
            model=model,
            role=spec.role,
        )
        role_prompt = (
            "You are a read-only visual/content review child agent. "
            "Use ONLY the read-only MCP tools to inspect assets/scripts/videos and return a clear review summary. "
            "Do NOT attempt to modify files or enqueue paid generation."
            if spec.role == "review"
            else "You are a managed general child agent for a bounded subtask. "
            "Complete the assigned task using the provided ArcReel MCP tools and return a concise summary."
        )
        child_mcp_servers: tuple[ResolvedMcpServer, ...] = ()
        if spec.role != "review":
            child_mcp_servers = await _load_session_mcp_servers(
                self._session_factory,
                data_root=spec.data_root,
                project_name=spec.project_name,
                session_id=spec.parent_session_id,
                user_id=spec.user_id or DEFAULT_USER_ID,
            )

        engine_spec = EngineSessionSpec(
            session_id=spec.delegated_session_id,
            project_name=spec.project_name,
            project_cwd=project_cwd,
            data_root=spec.data_root,
            user_id=spec.user_id,
            role=spec.role,
            connection=runtime_source.connection,
            api_binding=runtime_source.api_binding,
            model=model,
            permission_mode="full-access",
            mcp_url=spec.mcp_url,
            mcp_bearer_token=spec.mcp_bearer_token,
            mcp_servers=child_mcp_servers,
            explicit_cli_path=get_explicit_cli_paths_from_settings(settings).get(engine_kind),
            append_system_prompt=role_prompt,
            env_overrides=env_overrides,
            pricing=runtime_source.pricing,
        )

        handle = await driver.open_session(engine_spec)
        normalizer = SdkMessageNormalizer(capture_failures=False)
        usage_meter = TurnUsageMeter(resumed=False)
        result_model_usage: object = None
        final_texts: list[str] = []
        result_text: str | None = None
        result_seen = False
        is_error = False

        try:
            await handle.start()
            await handle.send_message(spec.task, message_uuid=str(uuid4()))
            async for frame in handle.events():
                msg_type = frame.get("type")
                if msg_type == "assistant":
                    usage_meter.observe(frame)
                for entry in normalizer.normalize(
                    frame,
                    project_name=spec.project_name,
                    session_id=spec.parent_session_id,
                ):
                    await spec.emit_event(entry)
                if msg_type == "assistant":
                    for block in frame.get("content") or []:
                        if isinstance(block, dict) and block.get("type") == "text":
                            text = str(block.get("text") or "").strip()
                            if text:
                                final_texts.append(text)
                elif msg_type == "result":
                    result_seen = True
                    result_model_usage = frame.get("model_usage")
                    if frame.get("is_error"):
                        is_error = True
                    raw_res = frame.get("result")
                    if isinstance(raw_res, str) and raw_res.strip():
                        result_text = raw_res.strip()
                    break
        finally:
            with contextlib.suppress(Exception):
                await handle.close()
            status = CallStatus.FAILED if is_error or not result_seen else CallStatus.SUCCESS
            await self._record_child_usage(spec, runtime_source, usage_meter, result_model_usage, status)

        summary = result_text or (final_texts[-1] if final_texts else "")
        if not result_seen:
            return DelegatedExecutionOutcome(
                status="failed",
                summary="\n".join(final_texts) or "Delegated child session ended before its result",
                error="Delegated child session ended before its result",
            )
        if is_error:
            return DelegatedExecutionOutcome(
                status="failed",
                summary=summary or "Delegated child session failed",
                error=summary or "Delegated child session failed",
            )
        return DelegatedExecutionOutcome(status="completed", summary=summary or "Completed")

    async def _record_child_usage(
        self,
        spec: DelegatedSessionSpec,
        runtime_source: ResolvedRuntimeSource,
        usage_meter: TurnUsageMeter,
        model_usage: object,
        status: CallStatus,
    ) -> None:
        """子会话用量计入发起委派的父会话，按子会话所用来源的计价与 billing_mode 入账。"""
        turn_usages = usage_meter.close_turn(model_usage)
        if not turn_usages:
            return
        if runtime_source.api_binding is not None:
            provider_tag = runtime_source.api_binding.provider_id
        elif runtime_source.connection is not None:
            provider_tag = agent_provider_id(runtime_source.connection.id)
        else:
            provider_tag = PROVIDER_ANTHROPIC
        try:
            await self._ledger.record_agent_turn(
                project_name=spec.project_name,
                session_id=spec.parent_session_id,
                prompt=spec.task,
                user_id=spec.user_id or DEFAULT_USER_ID,
                provider=provider_tag,
                pricing=runtime_source.pricing,
                status=status,
                calls=[_agent_model_call(u) for u in turn_usages],
                billing_mode=runtime_source.billing_mode,
            )
        except Exception:
            logger.exception("记录委派子会话用量失败 delegated_session_id=%s", spec.delegated_session_id)

    async def _resolve_child_source(
        self,
        spec: DelegatedSessionSpec,
    ) -> tuple[ResolvedRuntimeSource, dict[str, str], str | None]:
        if spec.role == "general" and (spec.provider_id is not None or spec.connection_id is not None):
            raise InvalidAgentConnectionSelectionError(
                "Delegated general child sessions must inherit parent credentials and cannot switch provider_id or connection_id"
            )
        parent_meta = await self._meta_store.get(spec.parent_session_id)
        async with self._session_factory() as db:
            settings = await SystemSettingRepository(db).get_all()
            if spec.provider_id is not None:
                cfg = AgentSessionConfig(source_kind="provider", provider_id=spec.provider_id)
            elif spec.connection_id is not None:
                try:
                    cfg = AgentSessionConfig(connection_id=int(spec.connection_id))
                except ValueError as exc:
                    raise EngineConnectionError(f"invalid delegated connection_id: {spec.connection_id!r}") from exc
            elif parent_meta is not None and (parent_meta.provider_id or parent_meta.connection_id is not None):
                cfg = AgentSessionConfig(
                    source_kind=parent_meta.source_kind,
                    connection_id=parent_meta.connection_id,
                    provider_id=parent_meta.provider_id,
                    credential_type=parent_meta.credential_type,
                    credential_id=parent_meta.credential_id,
                    state_namespace=parent_meta.state_namespace,
                    engine_kind=parent_meta.engine_kind,
                    wire_protocol=parent_meta.wire_protocol,
                    model=parent_meta.model,
                )
            else:
                cfg, _, _ = await resolve_agent_session_defaults(db, enabled_drivers=self._drivers.engine_kinds)

            if cfg.source_kind == "provider" and any(
                value is not None for value in (spec.provider_id, spec.model, spec.wire_protocol, spec.engine_kind)
            ):
                resolved = await resolve_switch_target(
                    db,
                    cfg,
                    enabled_drivers=self._drivers.engine_kinds,
                    provider_id_provided=spec.provider_id is not None,
                    provider_id=spec.provider_id,
                    model_provided=spec.model is not None,
                    model=spec.model,
                    wire_protocol_provided=spec.wire_protocol is not None,
                    wire_protocol=spec.wire_protocol,
                    engine_kind_provided=spec.engine_kind is not None,
                    engine_kind=spec.engine_kind,
                )
                assert resolved.api_binding is not None
                source = ResolvedRuntimeSource(
                    source_kind="provider",
                    engine_kind=resolved.config.engine_kind or "claude_code",
                    model=resolved.config.model,
                    billing_mode=resolved.api_binding.billing_mode,
                    pricing=resolved.pricing,
                    connection=None,
                    api_binding=resolved.api_binding,
                )
                return source, settings, resolved.config.model

            effective_model = spec.model or cfg.model
            source = await resolve_session_runtime_source(
                db,
                source_kind=cfg.source_kind,
                connection_id=cfg.connection_id,
                provider_id=cfg.provider_id,
                credential_type=cfg.credential_type,
                credential_id=cfg.credential_id,
                wire_protocol=cfg.wire_protocol,
                engine_kind=cfg.engine_kind,
                state_namespace=cfg.state_namespace,
                model=effective_model,
            )
            if source.source_kind == "direct" and (
                source.engine_kind not in self._drivers.engine_kinds
                or (spec.engine_kind is not None and spec.engine_kind != source.engine_kind)
            ):
                raise InvalidAgentConnectionSelectionError(
                    f"direct connection requires enabled engine {source.engine_kind!r}"
                )
            return source, settings, effective_model or source.model


__all__ = [
    "APPROVAL_ALWAYS_SETTING_KEY",
    "AgentStartupError",
    "DriverDelegatedSessionRunner",
    "ManagedSession",
    "PendingApproval",
    "PendingQuestion",
    "QueuedMessageNotFoundError",
    "QueuedMessageWithdrawalPendingError",
    "SendNowOutcome",
    "SessionArchivedError",
    "SessionBusyError",
    "SessionCapacityError",
    "SessionConfigSwitchError",
    "SessionManager",
    "SessionTranscriptTransferError",
    "SwitchMode",
    "UnrecordedMessageError",
    "WithdrawalOutcome",
]
