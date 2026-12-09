"""Session runtime errors, ManagedSession state, and driver launch helpers."""

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Literal

from arcreel_catalog_core import ReasoningEffort
from lib.agent.agent_memory_paths import project_memory_dir
from lib.agent.permissions import (
    DEFAULT_PERMISSION_MODE,
    PermissionMode,
)
from lib.agent.pricing import AgentPricing, UpstreamApiBinding, build_anthropic_env
from lib.agent.protocols import AgentCredentialType, AgentSourceKind, WireProtocol
from lib.billing.metering import Usage, token_usage
from lib.config.env_keys import ANTHROPIC_ENV_KEYS, OTHER_PROVIDER_ENV_KEYS, PROVIDER_SECRET_KEYS
from lib.db.engine import AsyncSessionFactory
from lib.db.repositories.mcp_server_repo import McpServerRepository
from lib.db.repositories.usage_repo import AgentModelCall
from lib.infra.logging_utils import redact_diagnostic_text
from lib.mcp_registry.models import ResolvedMcpServer
from server.agent_runtime.context_usage import (
    ContextUsageTracker,
)
from server.agent_runtime.driver import (
    ApprovalRequest,
    ApprovalResolution,
    DriverRegistry,
    EngineSessionHandle,
)
from server.agent_runtime.drivers.acp import AcpEngineDriver
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver
from server.agent_runtime.drivers.codex import CodexDriver
from server.agent_runtime.drivers.pi import PiDriver
from server.agent_runtime.entry_pipeline import SessionEntryPipeline
from server.agent_runtime.failure_observation import (
    build_startup_failure_observation,
    failure_observation_json,
)
from server.agent_runtime.models import (
    ContextUsageSnapshot,
    QueuedMessage,
    SessionStatus,
)
from server.agent_runtime.usage_extraction import ModelTurnUsage, TurnUsageMeter
from server.http.auth import EMBEDDED_AGENT_SUB, create_token, is_auth_enabled
from server.services.sse_channel import EvictNonCriticalAndSignal, SseChannel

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


__all__ = [
    "APPROVAL_ALWAYS_SETTING_KEY",
    "AgentStartupError",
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
    "SessionTranscriptTransferError",
    "SwitchMode",
    "UnrecordedMessageError",
    "WithdrawalOutcome",
    "_agent_model_call",
    "_approval_rule_key",
    "_build_append_system_prompt",
    "_build_process_env_overrides",
    "_content_text",
    "_credential_fingerprint",
    "_credential_fingerprint_async",
    "_default_driver_registry",
    "_extract_title_from_content",
    "_load_session_mcp_servers",
    "_make_agent_startup_error",
    "_make_session_channel",
    "_parse_always_rules",
    "_same_credential_fingerprint",
]
