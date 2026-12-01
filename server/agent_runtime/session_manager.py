"""
Manages ClaudeSDKClient instances with background execution and reconnection support.
"""

import asyncio
import contextlib
import json
import logging
import os
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, ClassVar, Literal, Optional
from uuid import uuid4

from arcreel_catalog_core import ReasoningEffort
from lib.agent.agent_memory_paths import project_memory_dir
from lib.agent.credential_tiers import AgentPricing
from lib.agent.session_config import AgentSessionConfig, MissingAgentCredentialError
from lib.db.base import DEFAULT_USER_ID
from lib.i18n import DEFAULT_LOCALE
from lib.infra.data_root_layout import DataRootLayout
from lib.infra.logging_utils import redact_diagnostic_text
from lib.infra.path_safety import PathTraversalError, safe_join
from server.agent_runtime.agent_access_policy import AgentAccessPolicy
from server.agent_runtime.context_usage import (
    ContextUsageTracker,
    snapshot_from_sdk_context_usage,
    snapshot_same_metrics,
)
from server.agent_runtime.entry_pipeline import SessionEntryPipeline
from server.agent_runtime.event_log import (
    REPLAYED_USER_ECHO_ENTRY_UUID_KEY,
    REPLAYED_USER_ECHO_KEY,
    EventLogStore,
    build_user_entry,
)
from server.agent_runtime.failure_observation import (
    build_startup_failure_observation,
    failure_observation_json,
)
from server.agent_runtime.message_serialization import (
    is_main_turn_activity,
    message_to_dict,
    utc_now_iso,
)
from server.agent_runtime.models import (
    ContextUsageSnapshot,
    Heartbeat,
    LiveMessage,
    QueuedMessage,
    QueuedMessageState,
    SessionMeta,
    SessionStatus,
    SessionStreamEvent,
    SubscriptionReady,
    WithdrawalIntent,
)
from server.agent_runtime.options_assembler import OptionsAssembler, agent_pricing_of
from server.agent_runtime.result_status import resolve_result_status
from server.agent_runtime.sdk_frames import CommandLifecycle
from server.agent_runtime.session_actor import SessionActor, SessionCommand
from server.agent_runtime.session_store import SessionMetaStore
from server.agent_runtime.usage_extraction import ModelTurnUsage, TurnUsageMeter
from server.sse_channel import IDLE, EvictNonCriticalAndSignal, SseChannel, empty_stream

logger = logging.getLogger(__name__)

from claude_agent_sdk import ClaudeSDKClient
from claude_agent_sdk.types import (
    PermissionResultAllow,
    PermissionResultDeny,
    SettingSource,
)

from lib.backends.providers import PROVIDER_ANTHROPIC, CallStatus
from lib.billing.ledger import Ledger
from lib.billing.metering import Usage, token_usage
from lib.config.service import ConfigService
from lib.db import async_session_factory
from lib.db.repositories.usage_repo import AgentModelCall
from lib.i18n.display_names import agent_provider_id

SDK_AVAILABLE = True


_INBOX_BACKLOG_WARN_THRESHOLD = 100
_INBOX_BACKLOG_RESET_THRESHOLD = 50


def _is_ambiguous_hot_switch_error(exc: BaseException, *, actor_exited: bool) -> bool:
    """判断热切 set_model 失败后 CLI 实际模型状态是否可能已漂移。

    claude-agent-sdk 将控制请求超时包装为 `Exception("Control request timeout: ...") from TimeoutError`，
    传输/子进程异常则抛出 claude_agent_sdk 异常或 OSError；仅当 CLI 健康且明确拒绝时保留原 actor。
    """
    if actor_exited:
        return True
    seen: set[int] = set()
    curr: BaseException | None = exc
    while curr is not None and id(curr) not in seen:
        seen.add(id(curr))
        if isinstance(curr, (TimeoutError, OSError)):
            return True
        if type(curr).__module__.startswith("claude_agent_sdk"):
            return True
        if "control request timeout" in str(curr).lower():
            return True
        curr = curr.__cause__ if curr.__cause__ is not None else curr.__context__
    return False


class _StartupStderrCollector:
    """在 sdk_session_id 就绪前无损收集 stderr，随后停止并释放。"""

    def __init__(self) -> None:
        self._active = True
        self._lines: list[str] = []

    def __call__(self, line: str) -> None:
        logger.warning("claude_agent_sdk stderr: %s", redact_diagnostic_text(line))
        if self._active:
            self._lines.append(line)

    def render(self) -> str:
        return "\n".join(self._lines)

    def stop(self) -> None:
        self._active = False
        self._lines.clear()


class SessionCapacityError(Exception):
    """所有并发槽位已被 running 会话占满，无法创建新连接。"""


class UnrecordedMessageError(Exception):
    """同键重试命中的消息已被 Agent 接纳，但没能写入事件日志：不再送入 CLI，避免同一消息执行两次。"""


class QueuedMessageNotFoundError(Exception):
    """要撤回的消息不是本会话排队过的消息（或会话已不在内存中，排队消息随之清理）。"""


class QueuedMessageWithdrawalPendingError(Exception):
    """同一条排队消息的撤回仍在等待 CLI 答复。"""


class SessionBusyError(RuntimeError):
    """会话正在运行、有排队消息或有待回答问题，当前不允许切换模型/凭证/推理强度。"""


class SessionConfigSwitchError(RuntimeError):
    """会话配置切换（如热切模型）失败，已保留原状态。"""


SwitchMode = Literal["hot", "reconnect", "noop"]


WithdrawalOutcome = Literal["withdrawn", "accepted"]
"""撤回排队消息的结果：``withdrawn`` 已撤回并移出排队，``accepted`` 已被 Agent 接收、照常进入对话。"""

SendNowOutcome = Literal["sent", "accepted"]
"""立即发送的结果：``sent`` 已以 now 优先级重新送入，``accepted`` 已被 Agent 接收、不再重发。"""


class AgentStartupError(RuntimeError):
    """ClaudeSDKClient 启动失败时携带 SDK stderr 的异常。

    SDK 内部用 ``ProcessError`` 抛子进程非 0 退出，但其 ``stderr`` 字段写死为
    ``"Check stderr output for details"`` —— 真实 stderr 只能通过
    ``ClaudeAgentOptions.stderr`` 回调拿到。本异常把回调收集的 stderr 行打包
    透传给 router/前端，让用户能看到 SDK 给出的安装指引（例如 Windows 缺
    bash.exe / pwsh.exe 时的下载链接）。

    ``__str__`` 直接返回 message + stderr 的完整拼接，让 router 的通用
    ``except Exception: str(exc)`` 分支也能自动透传，不需要每条路径都加专门
    捕获。
    """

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


def _make_agent_startup_error(
    exc: BaseException,
    *,
    project_name: str,
    session_id: str | None,
    sdk_stderr: str = "",
) -> AgentStartupError:
    """在 runtime 边界统一保留、脱敏并包装启动阶段实际观测。"""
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


@dataclass
class PendingQuestion:
    """Tracks a pending AskUserQuestion request."""

    question_id: str
    payload: dict[str, Any]
    answer_future: asyncio.Future[dict[str, str]]


@dataclass(frozen=True)
class _ActorExitNotice:
    """Actor 的完成事件；异常随队列顺序交给 inbox processor 处理。"""

    error: BaseException | None = None


@dataclass(frozen=True)
class _CliIdleNotice:
    """CLI 报告空闲；``epoch`` 是读到这一帧时的进入 running 计数，由 inbox 在本轮条目之后处理。"""

    epoch: int


@dataclass(frozen=True)
class _CliBusyNotice:
    """CLI 报告开始工作，会话因此从非 running 切入：由 inbox 持久化并发出自主轮次通知。"""


@dataclass(frozen=True)
class _QueuedMessageSettled:
    """CLI 报告一条排队消息的去向（被并入一轮，或被丢弃），由 inbox 在此前的输出之后处理。"""

    lifecycle: CommandLifecycle
    preempted: bool = False
    """CLI 报告时有立即发送的消息尚未被接纳：这次丢弃来自被它打断的那一轮。"""


def _user_message_frame(
    content: str | list[dict[str, Any]], cli_uuid: str, *, priority: Literal["now"] | None = None
) -> dict[str, Any]:
    """送入 CLI 的用户消息帧。带 uuid 的消息才会有 ``command_lifecycle`` 帧，回放也保留这个 uuid。

    ``priority="now"`` 让 CLI 打断当前轮先处理这条消息（立即发送）。
    """
    frame: dict[str, Any] = {
        "type": "user",
        "message": {"role": "user", "content": content},
        "parent_tool_use_id": None,
        "uuid": cli_uuid,
    }
    if priority is not None:
        frame["priority"] = priority
    return frame


def _agent_model_call(usage: ModelTurnUsage) -> AgentModelCall:
    """一个模型一轮的用量转成记账输入：各次请求按用量契约各出一份计量，token 列记各次之和。"""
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


def _make_session_channel() -> SseChannel:
    """会话订阅广播通道：溢出策略为「逐出非关键消息 + 溢出信号」。

    关键消息（result/runtime_status/log_entry/log_turn_complete/queued_message）不得静默丢弃；订阅者
    队列彻底跟不上时其流被结束，流结束即重连信号（见 docs/adr/0046）。
    """
    return SseChannel(
        overflow=EvictNonCriticalAndSignal(
            is_critical=lambda message: message.get("type") in ManagedSession._CRITICAL_MESSAGE_TYPES,
        ),
    )


@dataclass
class _DetachedQueue:
    """``ManagedSession.detach_queued_messages`` 取走的排队消息与幂等记录。"""

    messages: list[QueuedMessage]
    sent_message_entries: dict[str, str]
    sent_client_keys: dict[str, str]


@dataclass
class ManagedSession:
    """A managed ClaudeSDKClient session."""

    session_id: str
    actor: "SessionActor"
    status: SessionStatus = "idle"
    project_name: str = ""
    sdk_id_event: asyncio.Event = field(default_factory=asyncio.Event)
    resolved_sdk_id: str | None = None
    channel: SseChannel = field(default_factory=_make_session_channel)
    pending_questions: dict[str, PendingQuestion] = field(default_factory=dict)
    queued_messages: list[QueuedMessage] = field(default_factory=list)
    sent_message_entries: dict[str, str] = field(default_factory=dict)
    sent_client_keys: dict[str, str] = field(default_factory=dict)
    now_messages_in_flight: set[str] = field(default_factory=set)
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    entry_pipeline: SessionEntryPipeline | None = None
    pending_initial_user_entry: dict[str, Any] | None = None
    initial_user_log_entry: dict[str, Any] | None = None
    initial_user_entry_error: Exception | None = None
    last_user_prompt: str = ""
    turn_usage_recorded: bool = True
    agent_pricing: AgentPricing = field(default_factory=AgentPricing)
    credential_id: int | None = None
    model: str | None = None
    reasoning_effort: ReasoningEffort | None = None
    usage_meter: TurnUsageMeter = field(default_factory=lambda: TurnUsageMeter(resumed=False))
    context_usage: ContextUsageSnapshot | None = None
    persisted_context_usage: ContextUsageSnapshot | None = None
    context_usage_epoch: int = 0
    context_usage_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    context_usage_tracker: ContextUsageTracker = field(default_factory=ContextUsageTracker)
    interrupt_requested: bool = False
    last_activity: float | None = None
    turn_outcome: SessionStatus | None = None
    last_turn_result: dict[str, Any] | None = None
    _running_epoch: int = 0
    _cli_idle_epoch: int | None = None
    _inbox_stopped: bool = False
    _cleanup_task: asyncio.Task | None = None
    _inbox: asyncio.Queue = field(default_factory=asyncio.Queue)
    _inbox_warned: bool = False
    _process_task: asyncio.Task | None = None
    _interrupting: bool = False

    _CRITICAL_MESSAGE_TYPES: ClassVar[set[str]] = {
        "result",
        "runtime_status",
        "log_entry",
        "log_turn_complete",
        "queued_message",
        "session_config",
        "context_usage",
    }

    def enter_running(self) -> bool:
        """消息送达 CLI 或读到 CLI 开始工作：会话进入 running。返回本次是否从非 running 切入。

        同步执行（发送路径与 actor 回调都在事件循环上），这一刻起闲置清理与驱逐就都把会话
        当作进行中，此前读出的 idle 随之过时。
        """
        self._running_epoch += 1
        self.last_activity = time.monotonic()
        if self._cleanup_task is not None and not self._cleanup_task.done():
            self._cleanup_task.cancel()
            self._cleanup_task = None
        if self.status == "running":
            return False
        self.status = "running"
        self.turn_outcome = None
        self.last_turn_result = None
        return True

    def abandon_running(self, epoch: int) -> None:
        """一次 ``enter_running`` 没把消息送到 CLI，``epoch`` 是进入前的计数。

        计数不回退，否则之后的进入会与此前读出的 idle 重号。期间没有其他进入 running 的信号、
        CLI 在这次进入之前或期间已报 idle 时，按当前计数补一次 idle 通知：此前读出的 idle 可能
        已被当作过时忽略，此后也不会再有 idle 结算进行中的轮次。
        """
        if self._running_epoch != epoch + 1 or self._cli_idle_epoch not in (epoch, epoch + 1):
            return
        self._cli_idle_epoch = self._running_epoch
        self._inbox.put_nowait(_CliIdleNotice(epoch=self._running_epoch))

    def _on_actor_message(self, msg: dict[str, Any]) -> None:
        """SessionActor 的 on_message 回调。同步，内存操作，不 await。

        职责：向订阅者广播消息。

        **离开 running 不在此处做**——CLI 报 idle 后由 inbox 在本轮条目全部处理完
        之后切换（见 SessionManager._settle_cli_idle），状态才不会先于末条条目到达。

        pending_questions 注册由 SessionManager._handle_special_message 处理。
        """
        self.channel.broadcast(msg)

    async def send_query(self, message: dict[str, Any], sdk_session_id: str = "default") -> None:
        """把用户消息帧交给 CLI 后立即返回：CLI 自行排队、并入当前轮或另开一轮，消息由 actor 在后台持续读取。"""
        self.enter_running()
        cmd = SessionCommand(type="query", message=message, session_id=sdk_session_id)
        await self.actor.enqueue(cmd)
        await cmd.done.wait()
        if cmd.error is not None:
            self.status = "error"
            raise cmd.error

    def find_queued_message(
        self, *, cli_uuid: str | None = None, message_id: str | None = None
    ) -> QueuedMessage | None:
        for queued in self.queued_messages:
            if queued.cli_uuid == cli_uuid or queued.id == message_id:
                return queued
        return None

    def remove_queued_message(self, queued: QueuedMessage, **broadcast_fields: Any) -> None:
        """移出排队列表并广播；已不在列表中时什么也不做。``broadcast_fields`` 随移出广播一同下发。"""
        if queued not in self.queued_messages:
            return
        self.queued_messages.remove(queued)
        self.channel.broadcast({"type": "queued_message", "op": "remove", "id": queued.id, **broadcast_fields})

    def move_queued_message_first(self, queued: QueuedMessage) -> None:
        """把一条排队消息移到最前并重播整份快照：立即发送后托盘顺序跟随 CLI 的处理顺序。已不在列表中时什么也不做。"""
        if queued not in self.queued_messages or self.queued_messages[0] is queued:
            return
        self.queued_messages.remove(queued)
        self.queued_messages.insert(0, queued)
        self.channel.broadcast(
            {
                "type": "queued_message",
                "op": "reorder",
                "messages": [item.to_payload() for item in self.queued_messages],
            }
        )

    def discard_queued_message(self, queued: QueuedMessage, **broadcast_fields: Any) -> None:
        """排队消息未被接纳就离开：移出并释放幂等键，同键重试会重新送入。"""
        self.remove_queued_message(queued, **broadcast_fields)
        if queued.client_key is not None and self.sent_client_keys.get(queued.client_key) == queued.id:
            del self.sent_client_keys[queued.client_key]

    def withdraw_queued_message(self, queued: QueuedMessage) -> None:
        """排队消息按用户撤回离开：移出广播带上撤回意图，编辑时附上内容，发起撤回的页面据此退回输入框。

        撤回成功的答复与 CLI 的 cancelled 帧谁先处理都走这里，重复调用什么也不做。
        """
        if queued not in self.queued_messages:
            return
        assert queued.withdrawal is not None
        queued.withdrawn = True
        fields: dict[str, Any] = {"withdrawn": queued.withdrawal}
        if queued.withdrawal == "edit":
            fields["message"] = queued.to_payload()
        self.discard_queued_message(queued, **fields)

    def was_sent(self, message_id: str) -> bool:
        """这条消息曾作为排队消息送入本会话的 CLI。"""
        return message_id in self.sent_message_entries.values()

    def drop_queued_messages(self, *, state: QueuedMessageState | None = None) -> None:
        """排队消息不会再被处理：丢弃并广播。``state`` 只丢弃该状态的消息，缺省全部丢弃。"""
        for queued in list(self.queued_messages):
            if state is None or queued.state == state:
                self.discard_queued_message(queued)

    def mark_queued_messages_unsent(self) -> None:
        """CLI 已退出：仍在排队的消息转为「未发送」并广播，留给用户决定发送、编辑或删除。"""
        for queued in self.queued_messages:
            if queued.state != "queued":
                continue
            queued.state = "unsent"
            queued.withdrawal = None
            self.channel.broadcast({"type": "queued_message", "op": "upsert", "message": queued.to_payload()})

    @property
    def actor_exited(self) -> bool:
        task = self.actor.task
        return task is not None and task.done()

    def detach_queued_messages(self) -> _DetachedQueue:
        """取走排队消息与幂等记录，不广播：重建连接时交给新的会话对象，托盘保持原样。"""
        detached = _DetachedQueue(
            messages=self.queued_messages,
            sent_message_entries=self.sent_message_entries,
            sent_client_keys=self.sent_client_keys,
        )
        self.queued_messages = []
        self.sent_message_entries = {}
        self.sent_client_keys = {}
        return detached

    def adopt_queued_messages(self, detached: _DetachedQueue) -> None:
        self.queued_messages[:0] = detached.messages
        self.sent_message_entries = {**detached.sent_message_entries, **self.sent_message_entries}
        self.sent_client_keys = {**detached.sent_client_keys, **self.sent_client_keys}

    async def send_interrupt(self) -> None:
        if self._interrupting:
            return
        self._interrupting = True
        try:
            cmd = SessionCommand(type="interrupt")
            await self.actor.enqueue(cmd)
            await cmd.done.wait()
            if cmd.error is not None:
                raise cmd.error
        finally:
            self._interrupting = False

    async def send_set_model(self, model: str | None) -> None:
        cmd = SessionCommand(type="set_model", model=model)
        await self.actor.enqueue(cmd)
        await cmd.done.wait()
        if cmd.error is not None:
            raise cmd.error

    async def get_context_usage(self, *, max_wait_seconds: float | None = None) -> dict[str, Any] | None:
        cmd = SessionCommand(type="get_context_usage", max_wait_seconds=max_wait_seconds)
        await self.actor.enqueue(cmd)
        if max_wait_seconds is not None:
            try:
                async with asyncio.timeout(max_wait_seconds):
                    await cmd.done.wait()
            except TimeoutError as exc:
                if not cmd.done.is_set():
                    cmd.complete(exc)
                raise
        else:
            await cmd.done.wait()
        if cmd.error is not None:
            raise cmd.error
        return cmd.context_usage

    async def send_disconnect(self) -> None:
        cmd = SessionCommand(type="disconnect", interrupt_first=self.status == "running")
        await self.actor.enqueue(cmd)
        await cmd.done.wait()
        await self.actor.wait()
        if self.status == "idle":
            self.status = "closed"

    def add_pending_question(self, payload: dict[str, Any]) -> PendingQuestion:
        """Register a pending AskUserQuestion payload."""
        question_id = str(payload.get("question_id") or f"aq_{uuid4().hex}")
        payload["question_id"] = question_id
        future: asyncio.Future[dict[str, str]] = asyncio.get_running_loop().create_future()
        pending = PendingQuestion(
            question_id=question_id,
            payload=payload,
            answer_future=future,
        )
        self.pending_questions[question_id] = pending
        return pending

    def resolve_pending_question(self, question_id: str, answers: dict[str, str]) -> bool:
        """Resolve a pending AskUserQuestion with user answers."""
        pending = self.pending_questions.pop(question_id, None)
        if not pending:
            return False
        if not pending.answer_future.done():
            pending.answer_future.set_result(answers)
        return True

    def cancel_pending_questions(self, reason: str = "session closed") -> None:
        """Cancel all pending AskUserQuestion waiters."""
        for pending in list(self.pending_questions.values()):
            if not pending.answer_future.done():
                pending.answer_future.set_exception(RuntimeError(reason))
        self.pending_questions.clear()

    def get_pending_question_payloads(self) -> list[dict[str, Any]]:
        """Return unresolved AskUserQuestion payloads for reconnect snapshot."""
        return [pending.payload for pending in self.pending_questions.values()]


_RESULT_STATUS_FIELDS = ("subtype", "stop_reason", "is_error", "api_error_status")


def _cli_session_state(msg: dict[str, Any]) -> str | None:
    """CLI 的 ``session_state_changed`` 帧报告的状态（idle / running / requires_action）；其他帧为 None。"""
    if msg.get("type") != "system" or msg.get("subtype") != "session_state_changed":
        return None
    data = msg.get("data")
    state = data.get("state") if isinstance(data, dict) else None
    return state if isinstance(state, str) else None


class SessionManager:
    """Manages all active ClaudeSDKClient instances."""

    DEFAULT_ALLOWED_TOOLS: ClassVar[list[str]] = [
        "Skill",
        "Task",
        "Bash",
        "BashOutput",
        "KillBash",
        "Read",
        "Write",
        "Edit",
        "Grep",
        "Glob",
        "WebFetch",
        "AskUserQuestion",
    ]
    DEFAULT_SETTING_SOURCES: ClassVar[list[SettingSource]] = ["project"]

    def __init__(
        self,
        project_root: Path,
        meta_store: SessionMetaStore,
        data_root: Path | None = None,
        in_docker: bool = False,
        sandbox_enabled: bool = True,
        event_log_store: EventLogStore | None = None,
        sdk_id_timeout: float = 60.0,
        session_actor_shutdown_timeout: float = 30.0,
    ):
        self.event_log_store = event_log_store or EventLogStore()
        self._sdk_id_timeout = sdk_id_timeout
        self.project_root = Path(project_root)
        self.data_root = (
            Path(data_root).resolve(strict=False)
            if data_root is not None
            else (self.project_root / "projects").resolve()
        )
        self.layout = DataRootLayout(self.data_root)
        self.meta_store = meta_store
        self.sessions: dict[str, ManagedSession] = {}
        self.streams_stopped = asyncio.Event()
        self._channels: dict[str, SseChannel] = {}
        self._autonomous_turn_listener: Callable[[str, str], None] | None = None
        self._disconnecting: dict[str, asyncio.Event] = {}
        self._session_actor_shutdown_timeout: float = session_actor_shutdown_timeout
        self._config_epoch: str = uuid4().hex
        self._config_revisions: dict[str, int] = {}
        self._connect_locks: dict[str, asyncio.Lock] = {}
        self._project_root_resolved = self.project_root.resolve()
        profile_override = os.getenv("ARCREEL_PROFILE_DIR", "").strip()
        if profile_override:
            self._agent_profile_root = Path(profile_override).expanduser().resolve(strict=False)
        else:
            self._agent_profile_root = (self._project_root_resolved / "agent_runtime_profile").resolve(strict=False)
        self.access_policy = AgentAccessPolicy(
            project_root=self._project_root_resolved,
            data_root=self.data_root,
            agent_profile_root=self._agent_profile_root,
            sandbox_enabled=sandbox_enabled,
            in_docker=in_docker,
        )
        self._load_config()
        self.ledger = Ledger(session_factory=getattr(meta_store, "_session_factory", None))
        self._options_assembler = OptionsAssembler(
            data_root=self.data_root,
            allowed_tools=self.DEFAULT_ALLOWED_TOOLS,
            setting_sources=self.DEFAULT_SETTING_SOURCES,
            access_policy_provider=lambda: self.access_policy,
            max_turns_provider=lambda: self.max_turns,
            resolve_project_cwd=self._resolve_project_cwd,
            session_factory_provider=lambda: getattr(self, "_session_factory", None),
            user_id_provider=lambda: getattr(self, "_user_id", DEFAULT_USER_ID),
        )

    def configure_sandbox_runtime(self, *, in_docker: bool, sandbox_enabled: bool) -> None:
        """startup 期注入平台运行时事实（Docker 嵌套、内核沙箱可用性）。

        ``in_docker`` 透传 SandboxSettings.enableWeakerNestedSandbox；
        ``sandbox_enabled=False``（Windows 回退）关闭 SDK SandboxSettings 并把
        Bash 工具调用切到代码白名单路径。AgentAccessPolicy 不可变，整体换新
        而非戳改字段——hook / options 构建都在调用时读 ``self.access_policy``，
        换新即对后续所有会话与工具调用生效。
        """
        self.access_policy = replace(
            self.access_policy,
            in_docker=bool(in_docker),
            sandbox_enabled=bool(sandbox_enabled),
        )

    def _load_config(self) -> None:
        """Load configuration from environment (sync fallback)."""
        max_turns_env = os.environ.get("ASSISTANT_MAX_TURNS", "").strip()
        self.max_turns = int(max_turns_env) if max_turns_env else None

    async def refresh_config(self) -> None:
        """Reload configuration from ConfigService (DB), falling back to env."""
        try:
            from lib.config.service import ConfigService
            from lib.db import async_session_factory

            async with async_session_factory() as session:
                svc = ConfigService(session)
                raw = await svc.get_setting("assistant_max_turns", "")
                raw = raw.strip()
                if raw:
                    self.max_turns = int(raw)
                    return
        except Exception:
            logger.warning("从 DB 加载 assistant 配置失败，回退到环境变量", exc_info=True)
        self._load_config()

    async def _build_options(
        self,
        project_name: str,
        resume_id: str | None = None,
        can_use_tool: Callable[[str, dict[str, Any], Any], Any] | None = None,
        locale: str = DEFAULT_LOCALE,
        stderr: Callable[[str], None] | None = None,
        session_id: str | None = None,
        credential_id: int | None = None,
        model: str | None = None,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> Any:
        """委派给 ``OptionsAssembler.build``——SessionManager 不再直接构建 options 与
        hook，仅调用装配器；凭证注入、prompt 装配、hook 工厂均由装配器持有。"""
        return await self._options_assembler.build(
            project_name,
            resume_id=resume_id,
            can_use_tool=can_use_tool,
            locale=locale,
            stderr=stderr,
            session_id=session_id,
            credential_id=credential_id,
            model=model,
            reasoning_effort=reasoning_effort,
        )

    def _build_session_store(self):
        """委派给装配器的 session store 单例。AssistantService 经此拿到与 SDK options
        同一份 store 实例（同一 per-user 命名空间），读写共享缓存。"""
        return self._options_assembler.build_session_store()

    def _resolve_project_cwd(self, project_name: str) -> Path:
        """Resolve and validate per-session project working directory."""
        try:
            project_cwd = safe_join(self.layout.projects_dir, project_name)
        except PathTraversalError as exc:
            raise ValueError("invalid project name") from exc
        if not project_cwd.exists() or not project_cwd.is_dir():
            raise FileNotFoundError(f"project not found: {project_name}")
        return project_cwd

    def _build_entry_pipeline(self, managed: "ManagedSession") -> SessionEntryPipeline:
        """构建会话的事件日志写入点管道。

        session_id 用 provider 现取：新会话在 sdk_session_id 就绪前为 None，
        管道自动跳过（该窗口内只有 init 系统消息，本就不入日志）。
        """
        return SessionEntryPipeline(
            self.event_log_store,
            session_id_provider=lambda: managed.resolved_sdk_id,
            project_name_provider=lambda: managed.project_name,
            broadcast=managed.channel.broadcast,
        )

    def _make_actor_message_callback(
        self,
        managed_ref: list["ManagedSession | None"],
    ) -> Callable[[Any], None]:
        """Sync on_message callback shared by send_new_session and get_or_connect.

        Runs inside the actor task. Order is load-bearing:
        CLI replays of user messages skip broadcast but still queue the message
        for async sdk_session_id capture; _handle_special_message must mutate
        result messages with `session_status` before subscribers see them via
        broadcast; _inbox hand-off last so async post-processing never
        observes a message that hasn't been broadcast yet.
        """

        def _on_message(raw_msg: Any) -> None:
            managed = managed_ref[0]
            if managed is None:
                return
            msg_dict = message_to_dict(raw_msg)
            entry_uuid = (
                managed.sent_message_entries.get(str(msg_dict.get("uuid"))) if msg_dict.get("type") == "user" else None
            )
            if entry_uuid is not None:
                msg_dict[REPLAYED_USER_ECHO_KEY] = True
                msg_dict[REPLAYED_USER_ECHO_ENTRY_UUID_KEY] = entry_uuid
                managed._inbox.put_nowait(msg_dict)
                return
            self._handle_special_message(managed, msg_dict)
            managed._on_actor_message(msg_dict)
            managed._inbox.put_nowait(msg_dict)
            cli_state = _cli_session_state(msg_dict)
            if cli_state == "idle":
                managed._cli_idle_epoch = managed._running_epoch
                managed._inbox.put_nowait(_CliIdleNotice(epoch=managed._running_epoch))
            elif (
                (cli_state in ("running", "requires_action") or is_main_turn_activity(msg_dict))
                and not managed._inbox_stopped
                and managed.enter_running()
            ):
                managed._inbox.put_nowait(_CliBusyNotice())

        return _on_message

    @staticmethod
    def _make_command_lifecycle_callback(
        managed_ref: list["ManagedSession | None"],
    ) -> Callable[[CommandLifecycle], None]:
        """CLI 报告排队消息的去向：交给 inbox，排在此前读出的输出之后处理。"""

        def _on_command_lifecycle(lifecycle: CommandLifecycle) -> None:
            managed = managed_ref[0]
            if managed is None or lifecycle.state in ("queued", "completed"):
                return
            preempted = bool(managed.now_messages_in_flight)
            managed.now_messages_in_flight.discard(lifecycle.command_uuid)
            if managed.find_queued_message(cli_uuid=lifecycle.command_uuid) is None:
                return
            managed._inbox.put_nowait(_QueuedMessageSettled(lifecycle, preempted=preempted))

        return _on_command_lifecycle

    def _make_actor_done_callback(
        self,
        managed: "ManagedSession",
    ) -> Callable[[asyncio.Task], None]:
        """Actor task done_callback: push inbox sentinel + persist error state.

        On actor task exit the inbox processor is signalled via None sentinel
        so it can drain cleanly. If the actor died with an exception, we flip
        the session to `error` in memory and schedule a meta_store persist so
        the DB doesn't stay stuck on `running` after a crash.
        """

        def _on_done(task: asyncio.Task) -> None:
            error: BaseException | None = None
            if not task.cancelled():
                error = task.exception()
                if error is not None:
                    logger.warning(
                        "session actor 异常退出 session_id=%s: %s",
                        managed.session_id,
                        redact_diagnostic_text(error),
                    )
            try:
                managed._inbox.put_nowait(_ActorExitNotice(error=error))
            except Exception:
                logger.debug("inbox sentinel push failed", exc_info=True)

        return _on_done

    async def send_new_session(
        self,
        project_name: str,
        content: str | list[dict[str, Any]],
        *,
        locale: str = DEFAULT_LOCALE,
        user_entry: dict[str, Any] | None = None,
        client_key: str | None = None,
        credential_id: int | None = None,
        model: str | None = None,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> str:
        """Create a new session via send-first: start actor, send query, wait for sdk_session_id.

        ``user_entry`` 是本条用户消息的事件日志条目（写入点定型后的形态）；
        sdk_session_id 就绪后由 inbox 任务先写日志（seq 0）再放行等待，权威
        条目落在 ``managed.initial_user_log_entry`` 供受理响应回传。
        """
        if not SDK_AVAILABLE:
            exc = RuntimeError("claude_agent_sdk is not installed")
            raise _make_agent_startup_error(exc, project_name=project_name, session_id=None) from exc

        await self._ensure_capacity()
        temp_id = uuid4().hex
        managed_ref: list[ManagedSession | None] = [None]

        startup_stderr = _StartupStderrCollector()

        try:
            options = await self._build_options(
                project_name,
                resume_id=None,
                can_use_tool=await self._build_can_use_tool_callback(temp_id, managed_ref),
                locale=locale,
                stderr=startup_stderr,
                credential_id=credential_id,
                model=model,
                reasoning_effort=reasoning_effort,
            )
        except MissingAgentCredentialError:
            startup_stderr.stop()
            raise
        except Exception as exc:
            sdk_stderr = startup_stderr.render()
            startup_stderr.stop()
            raise _make_agent_startup_error(
                exc,
                project_name=project_name,
                session_id=None,
                sdk_stderr=sdk_stderr,
            ) from exc
        actor = SessionActor(
            client_factory=lambda: ClaudeSDKClient(options=options),
            on_message=self._make_actor_message_callback(managed_ref),
            on_command_lifecycle=self._make_command_lifecycle_callback(managed_ref),
        )

        pricing = agent_pricing_of(options)
        effective_credential_id = credential_id if credential_id is not None else pricing.credential_id
        managed = ManagedSession(
            session_id=temp_id,
            actor=actor,
            status="running",
            project_name=project_name,
            agent_pricing=pricing,
            credential_id=effective_credential_id,
            model=model,
            reasoning_effort=reasoning_effort,
            context_usage_tracker=ContextUsageTracker(pricing=pricing),
        )
        if user_entry is not None:
            managed.pending_initial_user_entry = {"entry": user_entry, "client_key": client_key}
        managed.entry_pipeline = self._build_entry_pipeline(managed)
        managed_ref[0] = managed
        managed.last_activity = time.monotonic()
        self.sessions[temp_id] = managed

        try:
            await actor.start()
        except Exception as exc:
            sdk_stderr = startup_stderr.render()
            startup_error = _make_agent_startup_error(
                exc, project_name=project_name, session_id=None, sdk_stderr=sdk_stderr
            )
            self.sessions.pop(temp_id, None)
            startup_stderr.stop()
            raise startup_error from exc
        actor.add_done_callback(self._make_actor_done_callback(managed))

        managed._process_task = asyncio.create_task(
            self._process_inbox(managed),
            name=f"inbox-{temp_id}",
        )

        async def _cleanup_on_error() -> None:
            """Unified cleanup for failure paths after _process_task spawn.

            Runs send_disconnect first (which causes actor to exit and
            _on_actor_done to push the None sentinel, letting _process_inbox
            finish naturally), bounded by _session_actor_shutdown_timeout so an
            SDK-side hang does not stall this error-only cleanup path on the
            graceful wait — on timeout the actor is cancelled so it does not leak
            with the failed session; then belt-and-suspenders cancels the
            processor in case it is stuck elsewhere.
            """
            self.sessions.pop(temp_id, None)
            self.sessions.pop(managed.session_id, None)
            self._release_channel(managed.session_id)
            try:
                await asyncio.wait_for(managed.send_disconnect(), timeout=self._session_actor_shutdown_timeout)
            except TimeoutError:
                logger.warning(
                    "send_disconnect on error path 超时，走 cancel 兜底 session_id=%s",
                    temp_id,
                )
                await managed.actor.cancel_and_wait()
            except Exception:
                logger.exception(
                    "send_disconnect on error path failed session_id=%s",
                    temp_id,
                )
            if managed.status == "running":
                managed.status = "error"
            if managed._process_task is not None and not managed._process_task.done():
                managed._process_task.cancel()
                await asyncio.gather(managed._process_task, return_exceptions=True)
            startup_stderr.stop()

        cli_uuid = str(uuid4())
        if user_entry is not None:
            managed.sent_message_entries[cli_uuid] = str(user_entry["uuid"])
        managed.last_user_prompt = _content_text(content)
        managed.turn_usage_recorded = False

        try:
            await managed.send_query(_user_message_frame(content, cli_uuid))
        except Exception as exc:
            sdk_stderr = startup_stderr.render()
            startup_error = _make_agent_startup_error(
                exc, project_name=project_name, session_id=None, sdk_stderr=sdk_stderr
            )
            await _cleanup_on_error()
            raise startup_error from exc

        event_task = asyncio.create_task(managed.sdk_id_event.wait())
        processor_task = managed._process_task
        assert processor_task is not None
        watch_tasks: set[asyncio.Task] = {event_task, processor_task}
        actor_task = actor.task
        try:
            await asyncio.wait(
                watch_tasks,
                timeout=self._sdk_id_timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            if not event_task.done():
                event_task.cancel()

        if not managed.sdk_id_event.is_set():
            startup_exception = None
            if processor_task.done() and not processor_task.cancelled():
                try:
                    startup_exception = processor_task.result()
                except Exception as exc:
                    startup_exception = exc
            if actor_task is not None and actor_task.done():
                logger.error("session actor 提前退出，未获得 sdk_session_id temp_id=%s", temp_id)
            else:
                logger.error("等待 sdk_session_id 超时 temp_id=%s", temp_id)
            managed.cancel_pending_questions("session creation timed out")
            sdk_stderr = startup_stderr.render()
            await _cleanup_on_error()
            if startup_exception is not None:
                raise _make_agent_startup_error(
                    startup_exception,
                    project_name=project_name,
                    session_id=None,
                    sdk_stderr=sdk_stderr,
                ) from startup_exception
            raise TimeoutError("SDK 会话创建超时")

        startup_stderr.stop()

        sdk_id = managed.resolved_sdk_id
        assert sdk_id is not None
        assert managed.session_id == sdk_id

        if managed.initial_user_entry_error is not None:
            managed.cancel_pending_questions("initial user entry persist failed")
            managed.status = "error"
            await _cleanup_on_error()
            try:
                await self.meta_store.update_status(sdk_id, "error")
            except Exception:
                logger.exception("持久化 error 状态失败 session_id=%s", sdk_id)
            raise RuntimeError("新会话首条用户消息写入事件日志失败") from managed.initial_user_entry_error

        return sdk_id

    async def _process_inbox(self, managed: ManagedSession) -> BaseException | None:
        """Drain ManagedSession._inbox and run async post-processing.

        Replaces the async tail of _consume_messages. The synchronous bits
        (state machine, buffer add, broadcast, _handle_special_message,
        replay tagging) already ran inside the actor's on_message
        callback, so this coroutine only handles:
        - sdk_session_id capture (DB create, tag, key swap, event set)
        - writing a queued message to the log once the CLI starts it
        - _finalize_turn on result messages
        - leaving running when the CLI reports idle or the actor exits
        - terminal status on cancel/error
        """
        try:
            while True:
                msg_dict = await managed._inbox.get()
                if isinstance(msg_dict, _ActorExitNotice):
                    managed.mark_queued_messages_unsent()
                    if msg_dict.error is not None:
                        if managed.resolved_sdk_id is not None:
                            await self._mark_session_terminal(managed, "error", "session actor failed")
                        else:
                            managed.status = "error"
                    elif managed.status == "running" and managed.resolved_sdk_id is not None:
                        await self._mark_session_terminal(
                            managed, managed.turn_outcome or "interrupted", "session actor exited"
                        )
                    return msg_dict.error
                if isinstance(msg_dict, _CliIdleNotice):
                    if managed.initial_user_entry_error is None:
                        await self._settle_cli_idle(managed, msg_dict.epoch)
                    continue
                if isinstance(msg_dict, _CliBusyNotice):
                    await self._persist_cli_resumed(managed)
                    continue
                if isinstance(msg_dict, _QueuedMessageSettled):
                    await self._settle_queued_message(managed, msg_dict.lifecycle, preempted=msg_dict.preempted)
                    continue
                if msg_dict is None:
                    return None
                depth = managed._inbox.qsize()
                if not managed._inbox_warned and depth >= _INBOX_BACKLOG_WARN_THRESHOLD:
                    managed._inbox_warned = True
                    logger.warning(
                        "inbox backlog 过深 session_id=%s depth=%d (async post-processing 跟不上)",
                        managed.session_id,
                        depth,
                    )
                elif managed._inbox_warned and depth <= _INBOX_BACKLOG_RESET_THRESHOLD:
                    managed._inbox_warned = False
                if managed.resolved_sdk_id is None:
                    try:
                        await self._on_sdk_session_id_received(managed, None, msg_dict)
                    except Exception:
                        logger.exception(
                            "sdk_session_id 处理失败 session_id=%s",
                            managed.session_id,
                        )
                if is_main_turn_activity(msg_dict):
                    managed.turn_outcome = None
                if managed.entry_pipeline is not None and managed.resolved_sdk_id is not None:
                    await managed.entry_pipeline.handle_message(msg_dict)
                managed.usage_meter.observe(msg_dict)
                if managed.context_usage_tracker.observe_message(msg_dict):
                    await self._publish_context_usage(managed, managed.context_usage_tracker.build_fallback_snapshot())
                if msg_dict.get("type") == "result":
                    if managed.initial_user_entry_error is not None:
                        continue
                    try:
                        await self._finalize_turn(managed, msg_dict)
                    except Exception:
                        logger.exception(
                            "_finalize_turn 失败，走 error 终态兜底 session_id=%s",
                            managed.session_id,
                        )
                        managed._inbox_stopped = True
                        with contextlib.suppress(Exception):
                            await self._mark_session_terminal(managed, "error", "finalize failed")
                        return None
        except asyncio.CancelledError:
            if managed.status == "running":
                try:
                    await self._mark_session_terminal(
                        managed, managed.turn_outcome or "interrupted", "session interrupted"
                    )
                except Exception:
                    logger.exception(
                        "_mark_session_terminal 在 cancel 路径失败 session_id=%s",
                        managed.session_id,
                    )
            raise
        except Exception:
            logger.exception("_process_inbox 异常 session_id=%s", managed.session_id)
            managed._inbox_stopped = True
            try:
                await self._mark_session_terminal(managed, "error", "session error")
            except Exception:
                logger.debug("_mark_session_terminal cleanup failed", exc_info=True)
            raise

    async def get_or_connect(
        self,
        session_id: str,
        *,
        meta: SessionMeta | None = None,
        locale: str = DEFAULT_LOCALE,
        resumable: bool = True,
    ) -> ManagedSession:
        """Get existing managed session or spin up an actor for resumed session.

        ``locale`` only shapes the system prompt of a session's first turn: the
        system prompt is snapshotted into the session on its first request
        (``SystemPromptPreset.snapshot``), so a resumed session keeps the language
        regulation it started with and an already-resident session returns from
        cache. Here it matters for ``resumable=False`` sessions, which start fresh.

        ``resumable=False`` 用于元数据行已建、transcript 却是空的会话（改写第一条
        消息分叉出的分支）：这类会话没有历史可 resume，改以 ``session_id=`` 预指定
        身份开一个全新会话。首轮跑完 transcript 即存在，之后照常按 resume 复活。
        """
        async with self._connection_lock(session_id):
            cached, detached = await self._retire_exited_session(session_id)
            if cached is not None:
                return cached
            try:
                managed = await self._connect_resumed_session(session_id, meta=meta, locale=locale, resumable=resumable)
            except BaseException:
                channel = self._channels.get(session_id)
                if detached is not None and channel is not None:
                    for queued in detached.messages:
                        channel.broadcast({"type": "queued_message", "op": "remove", "id": queued.id})
                raise
            if detached is not None:
                managed.adopt_queued_messages(detached)
            return managed

    @contextlib.asynccontextmanager
    async def _connection_lock(self, session_id: str) -> AsyncGenerator[None]:
        while True:
            lock = self._connect_locks.setdefault(session_id, asyncio.Lock())
            async with lock:
                if self._connect_locks.get(session_id) is lock:
                    try:
                        yield
                    finally:
                        if session_id not in self.sessions:
                            self._connect_locks.pop(session_id, None)
                    return

    async def _retire_exited_session(self, session_id: str) -> tuple[ManagedSession | None, _DetachedQueue | None]:
        """连接锁内调用：返回仍可用的常驻会话，或在没有可用会话时返回需要转入新连接的排队消息。

        正在驱逐的会话等驱逐完成，此后按冷会话重建。actor 已退出（CLI 退出、会话尚未被清理）的会话
        先等 inbox 处理完退出通知，再取走排队消息（不广播，「未发送」消息留在托盘、不自动重发）并驱逐它。
        """
        detached: _DetachedQueue | None = None
        while (cached := self.sessions.get(session_id)) is not None:
            eviction = self._disconnecting.get(session_id)
            if eviction is not None:
                await eviction.wait()
                continue
            if not cached.actor_exited:
                return cached, None
            if cached._process_task is not None and not cached._process_task.done():
                await asyncio.wait({cached._process_task})
                continue
            cached.mark_queued_messages_unsent()
            detached = cached.detach_queued_messages()
            await self._evict_one(cached)
        return None, detached

    async def _connect_resumed_session(
        self, session_id: str, *, meta: SessionMeta | None, locale: str, resumable: bool
    ) -> ManagedSession:
        """按冷会话路径启动 actor 并登记会话，调用方持有连接锁。"""
        if meta is None:
            meta = await self.meta_store.get(session_id)
            if meta is None:
                raise FileNotFoundError(f"session not found: {session_id}")

        if not SDK_AVAILABLE:
            exc = RuntimeError("claude_agent_sdk is not installed")
            raise _make_agent_startup_error(exc, project_name=meta.project_name, session_id=session_id) from exc

        await self._ensure_capacity()
        managed_ref: list[ManagedSession | None] = [None]

        startup_stderr = _StartupStderrCollector()

        try:
            options = await self._build_options(
                meta.project_name,
                meta.id if resumable else None,
                can_use_tool=await self._build_can_use_tool_callback(session_id, managed_ref),
                locale=locale,
                stderr=startup_stderr,
                session_id=None if resumable else meta.id,
                credential_id=meta.credential_id,
                model=meta.model,
                reasoning_effort=meta.reasoning_effort,
            )
        except MissingAgentCredentialError:
            startup_stderr.stop()
            raise
        except Exception as exc:
            sdk_stderr = startup_stderr.render()
            startup_stderr.stop()
            raise _make_agent_startup_error(
                exc,
                project_name=meta.project_name,
                session_id=session_id,
                sdk_stderr=sdk_stderr,
            ) from exc
        actor = SessionActor(
            client_factory=lambda: ClaudeSDKClient(options=options),
            on_message=self._make_actor_message_callback(managed_ref),
            on_command_lifecycle=self._make_command_lifecycle_callback(managed_ref),
        )

        resumed_status: SessionStatus = (
            meta.status if meta.status in ("idle", "running", "interrupted", "error", "closed") else "idle"
        )
        pricing = agent_pricing_of(options)
        effective_credential_id = meta.credential_id if meta.credential_id is not None else pricing.credential_id
        managed = ManagedSession(
            session_id=meta.id,
            actor=actor,
            status=resumed_status,
            project_name=meta.project_name,
            agent_pricing=pricing,
            credential_id=effective_credential_id,
            model=meta.model,
            reasoning_effort=meta.reasoning_effort,
            usage_meter=TurnUsageMeter(resumed=resumable),
            context_usage=meta.context_usage,
            persisted_context_usage=meta.context_usage,
            context_usage_tracker=ContextUsageTracker(pricing=pricing),
            resolved_sdk_id=meta.id,
            channel=self._session_channel(meta.id),
        )
        managed.sdk_id_event.set()
        managed.entry_pipeline = self._build_entry_pipeline(managed)
        managed_ref[0] = managed
        managed.last_activity = time.monotonic()
        self.sessions[session_id] = managed

        try:
            await actor.start()
        except BaseException as exc:
            if self.sessions.get(session_id) is managed:
                self.sessions.pop(session_id)
                self._release_channel(session_id)
            await actor.cancel_and_wait()
            if not isinstance(exc, Exception):
                raise
            raise _make_agent_startup_error(
                exc, project_name=meta.project_name, session_id=session_id, sdk_stderr=startup_stderr.render()
            ) from exc
        finally:
            startup_stderr.stop()

        actor.add_done_callback(self._make_actor_done_callback(managed))

        managed._process_task = asyncio.create_task(
            self._process_inbox(managed),
            name=f"inbox-{session_id}",
        )
        return managed

    async def find_accepted_message(self, session_id: str, client_key: str) -> dict[str, Any] | None:
        """按幂等键查询会话内已受理的消息（排队中或已入日志），不触发连接或投递。"""
        managed = self.sessions.get(session_id)
        if managed is not None:
            async with managed.send_lock:
                return await self._find_sent_message(managed, session_id, client_key)
        entry = await self.event_log_store.find_by_client_key(session_id, client_key)
        return {"entry": entry} if entry is not None else None

    async def send_message(
        self,
        session_id: str,
        content: str | list[dict[str, Any]],
        *,
        meta: SessionMeta | None = None,
        locale: str = DEFAULT_LOCALE,
        user_entry: dict[str, Any] | None = None,
        client_key: str | None = None,
        resumable: bool = True,
    ) -> dict[str, Any]:
        """把一条用户消息立即交给会话的 CLI，有轮次在跑时同样送入，由 CLI 排队或并入当前轮。

        消息先成为排队消息，返回 ``{"queued_message": ...}``；CLI 开始处理它（``command_lifecycle``
        的 started）时才写入事件日志、分配 seq（见 ``_settle_queued_message``）。``user_entry`` 是被
        接纳时写入的用户条目，缺省时按 ``content`` 构造。同一 ``client_key`` 的重试不再送 CLI：仍在
        排队时返回同一条排队消息，已入日志时返回权威条目 ``{"entry": ...}``。

        ``locale`` is forwarded to ``get_or_connect``; it shapes the system
        prompt only when the revival starts a fresh session (see there).
        ``resumable`` 透传给 ``get_or_connect``，见其文档。
        """
        exited = self.sessions.get(session_id)
        if client_key is not None and exited is not None and exited.actor_exited:
            async with exited.send_lock:
                accepted = await self._find_sent_message(exited, session_id, client_key)
            if accepted is not None:
                return accepted

        while True:
            managed = await self.get_or_connect(session_id, meta=meta, locale=locale, resumable=resumable)
            managed.last_activity = time.monotonic()

            async with managed.send_lock:
                if client_key is not None:
                    accepted = await self._find_sent_message(managed, session_id, client_key)
                    if accepted is not None:
                        return accepted

                if self.sessions.get(session_id) is not managed or session_id in self._disconnecting:
                    meta = None
                    continue
                if user_entry is None:
                    user_entry = build_user_entry(
                        [{"type": "text", "text": content}] if isinstance(content, str) else content
                    )
                queued = QueuedMessage(entry=user_entry, cli_uuid=str(uuid4()), content=content, client_key=client_key)
                managed.queued_messages.append(queued)
                if client_key is not None:
                    managed.sent_client_keys[client_key] = queued.id
                await self._deliver_queued_message(managed, queued, on_failure=managed.discard_queued_message)
                return {"queued_message": queued.to_payload()}

    async def _deliver_queued_message(
        self,
        managed: ManagedSession,
        queued: QueuedMessage,
        *,
        on_failure: Callable[[QueuedMessage], None],
        priority: Literal["now"] | None = None,
    ) -> None:
        """把已登记在排队列表里的消息交给 CLI；投递失败时先调 ``on_failure`` 撤回登记，再抛出。
        ``priority="now"`` 让 CLI 打断当前轮先处理它（立即发送）。

        调用方持有 ``managed.send_lock``。
        """
        session_id = managed.session_id
        cli_uuid = queued.cli_uuid
        managed.sent_message_entries[cli_uuid] = queued.id
        managed.channel.broadcast({"type": "queued_message", "op": "upsert", "message": queued.to_payload()})
        epoch = managed._running_epoch
        turn_in_progress = not managed.enter_running()

        delivering = False
        try:
            await self.meta_store.update_status(session_id, "running")
            live = self.sessions.get(session_id)
            if live is not managed:
                await self.meta_store.update_status(session_id, managed.status if live is None else live.status)
                raise RuntimeError("session evicted while the message was being delivered")
            delivering = True
            await managed.send_query(
                _user_message_frame(queued.content, cli_uuid, priority=priority), sdk_session_id=session_id
            )
        except Exception as exc:
            logger.error("会话消息处理失败: %s", redact_diagnostic_text(exc))
            on_failure(queued)
            if turn_in_progress:
                if not delivering:
                    managed.abandon_running(epoch)
                raise
            if session_id in self._disconnecting or self.sessions.get(session_id) is not managed:
                raise
            managed.status = "error"
            try:
                await self.meta_store.update_status(session_id, "error")
            except Exception:
                logger.exception("持久化 error 状态失败 session_id=%s", session_id)
            managed.channel.broadcast({"type": "runtime_status", "status": "error", "reason": "send failed"})
            raise

    async def _find_sent_message(
        self, managed: ManagedSession, session_id: str, client_key: str
    ) -> dict[str, Any] | None:
        """按幂等键找已受理的消息：仍在排队时返回排队消息，已入日志时返回权威条目；未受理过返回 None。

        已被接纳但日志写入失败时抛 ``UnrecordedMessageError``，不把同一消息再送一次。

        调用方持有 send_lock 直到投递或失败回滚完成，排队表只包含此前已完成投递的消息。
        """
        entry_uuid = managed.sent_client_keys.get(client_key)
        if entry_uuid is not None:
            queued = managed.find_queued_message(message_id=entry_uuid)
            if queued is not None:
                return {"queued_message": queued.to_payload()}
        entry = await self.event_log_store.find_by_client_key(session_id, client_key)
        if entry is not None:
            return {"entry": entry}
        if entry_uuid is not None:
            raise UnrecordedMessageError(f"message {entry_uuid} was accepted but not recorded")
        return None

    async def _settle_queued_message(
        self, managed: ManagedSession, lifecycle: CommandLifecycle, *, preempted: bool = False
    ) -> None:
        """CLI 报告排队消息的去向：started 即被接纳，写入事件日志后移出排队列表。

        在 inbox 序上执行，条目排在此前已产生的输出之后；先广播条目、再广播移出，
        客户端看到它从托盘消失时，时间线上已经有它。已写入日志的消息不在排队列表里，
        之后的 cancelled（被打断那一轮的首条消息也会收到）不再处理。
        """
        queued = managed.find_queued_message(cli_uuid=lifecycle.command_uuid)
        if queued is None:
            return
        if lifecycle.state == "started":
            text = _content_text(queued.entry.get("content", []))
            managed.last_user_prompt = text if managed.turn_usage_recorded else f"{managed.last_user_prompt}\n{text}"
            managed.turn_usage_recorded = False
            if managed.entry_pipeline is not None:
                await managed.entry_pipeline.append_user_entry(queued.entry, client_key=queued.client_key)
            managed.remove_queued_message(queued)
            return
        if queued.withdrawal == "send_now":
            await self._redeliver_in_inbox(managed, queued, lifecycle.command_uuid, priority="now")
            return
        if queued.withdrawal is not None:
            managed.withdraw_queued_message(queued)
            return
        if preempted and lifecycle.state == "cancelled":
            await self._redeliver_in_inbox(managed, queued, lifecycle.command_uuid)
            return
        logger.warning(
            "排队消息未被 CLI 处理 session_id=%s state=%s message_id=%s",
            managed.session_id,
            lifecycle.state,
            queued.id,
        )
        managed.discard_queued_message(queued)

    async def withdraw_queued_message(
        self, session_id: str, message_id: str, intent: WithdrawalIntent
    ) -> tuple[WithdrawalOutcome, QueuedMessage | None]:
        """按用户的编辑 / 删除撤回一条排队消息：经 actor 向 CLI 撤回，撤回成功才移出排队。

        返回 ``("withdrawn", 消息)``：已从 CLI 队列撤回并移出排队，同时释放幂等键。返回
        ``("accepted", None)``：CLI 已取走这条消息，它照常进入对话；之后 CLI 若仍报 cancelled，
        按记下的 ``intent`` 收尾（见 ``_settle_queued_message``）。不是本会话排队过的消息时抛
        ``QueuedMessageNotFoundError``；同一条消息的撤回仍在等待 CLI 答复时抛
        ``QueuedMessageWithdrawalPendingError``。
        """
        located = self._locate_queued_message(session_id, message_id)
        if located is None:
            return "accepted", None
        managed, queued = located
        if queued.state == "unsent":
            queued.withdrawal = intent
            managed.withdraw_queued_message(queued)
            return "withdrawn", queued
        if await self._cancel_in_cli(managed, queued, intent):
            managed.withdraw_queued_message(queued)
        if queued.withdrawn:
            return "withdrawn", queued
        return "accepted", None

    async def send_queued_message_now(
        self,
        session_id: str,
        message_id: str,
        *,
        before_deliver: Callable[[], Awaitable[SessionMeta | None]] | None = None,
    ) -> SendNowOutcome:
        """立即发送一条排队消息：先向 CLI 撤回，撤回成功以新的 uuid、``now`` 优先级重新送入。

        CLI 打断当前轮先处理它；它仍是同一条排队消息（id、幂等键不变），被接纳时照常写入日志。
        返回 ``"sent"``：已重新送入。返回 ``"accepted"``：CLI 已取走这条消息，不再重发，它照常
        进入对话；之后 CLI 若仍报 cancelled，以 ``now`` 优先级重新送入。异常同 ``withdraw_queued_message``。
        """
        located = self._locate_queued_message(session_id, message_id)
        if located is None:
            return "accepted"
        meta: SessionMeta | None = None
        if before_deliver is not None:
            meta = await before_deliver()
            located = self._locate_queued_message(session_id, message_id)
            if located is None:
                return "accepted"
        managed, queued = located
        if queued.state == "unsent":
            await self.resend_queued_message(session_id, message_id, meta=meta)
            return "sent"
        cancelled_uuid = queued.cli_uuid
        if await self._cancel_in_cli(managed, queued, "send_now"):
            await self._redeliver_after_cancel(managed, queued, cancelled_uuid, priority="now")
        return "sent" if queued.cli_uuid != cancelled_uuid else "accepted"

    def _locate_queued_message(self, session_id: str, message_id: str) -> tuple[ManagedSession, QueuedMessage] | None:
        """找到用户要撤回或立即发送的排队消息；已离开排队、进入对话时返回 None。"""
        managed = self.sessions.get(session_id)
        queued = managed.find_queued_message(message_id=message_id) if managed is not None else None
        if managed is None or queued is None:
            if managed is not None and managed.was_sent(message_id):
                return None
            raise QueuedMessageNotFoundError(f"queued message {message_id} not found in session {session_id}")
        if queued.withdrawing:
            raise QueuedMessageWithdrawalPendingError(f"queued message {message_id} is being withdrawn")
        return managed, queued

    @staticmethod
    async def _cancel_in_cli(
        managed: ManagedSession, queued: QueuedMessage, intent: WithdrawalIntent | Literal["send_now"]
    ) -> bool:
        """记下撤回意图并经 actor 向 CLI 撤回，返回 CLI 是否把它移出了队列。

        此前的撤回已被 CLI 答复失败时不再问 CLI，只换成最新的意图并返回 False。
        """
        previous_intent = queued.withdrawal
        queued.withdrawal = intent
        if previous_intent is not None:
            return False

        queued.withdrawing = True
        try:
            async with managed.send_lock:
                cmd = SessionCommand(type="cancel", message_uuid=queued.cli_uuid)
                await managed.actor.enqueue(cmd)
            await cmd.done.wait()
        finally:
            queued.withdrawing = False
        if cmd.error is not None:
            queued.withdrawal = None
            raise cmd.error
        return bool(cmd.cancelled)

    async def _redeliver_in_inbox(
        self,
        managed: ManagedSession,
        queued: QueuedMessage,
        cancelled_uuid: str,
        *,
        priority: Literal["now"] | None = None,
    ) -> None:
        """inbox 上的重新送入：送入失败时消息已转为「未发送」，不让 inbox 随之退出。"""
        with contextlib.suppress(Exception):
            await self._redeliver_after_cancel(managed, queued, cancelled_uuid, priority=priority)

    async def _redeliver_after_cancel(
        self,
        managed: ManagedSession,
        queued: QueuedMessage,
        cancelled_uuid: str,
        *,
        priority: Literal["now"] | None = None,
    ) -> None:
        """CLI 把排队消息移出了队列、它还没进入对话：换一个 uuid 原样再送入，仍是同一条排队消息。

        ``cancelled_uuid`` 是被移出的那次送入所带的 uuid。撤回答复与 CLI 的 cancelled 帧都会触发
        重送，先到的一方同步换掉 uuid，另一方随之什么也不做。送入失败时消息转为「未发送」。
        """
        if queued.cli_uuid != cancelled_uuid or queued not in managed.queued_messages:
            return
        queued.cli_uuid = str(uuid4())
        queued.withdrawal = None

        def _not_delivered(failed: QueuedMessage) -> None:
            managed.now_messages_in_flight.discard(failed.cli_uuid)
            failed.state = "unsent"
            managed.channel.broadcast({"type": "queued_message", "op": "upsert", "message": failed.to_payload()})

        async with managed.send_lock:
            if queued not in managed.queued_messages:
                return
            if priority == "now":
                managed.now_messages_in_flight.add(queued.cli_uuid)
                managed.move_queued_message_first(queued)
            await self._deliver_queued_message(managed, queued, on_failure=_not_delivered, priority=priority)

    async def resend_queued_message(
        self,
        session_id: str,
        message_id: str,
        *,
        meta: SessionMeta | None = None,
        locale: str = DEFAULT_LOCALE,
    ) -> QueuedMessage:
        """把一条「未发送」消息重新交给 CLI：仍是同一条排队消息（``id``、幂等键不变），换新的 ``cli_uuid``。

        CLI 已退出时先断开旧连接、复活会话，未发送的消息随之转入新连接，托盘保持原样。消息已重新
        交给 CLI（状态为 ``queued``）时不再送一次，原样返回。投递失败时消息回到「未发送」。不是本会话
        的排队消息时抛 ``QueuedMessageNotFoundError``。
        """
        managed = self.sessions.get(session_id)
        queued = managed.find_queued_message(message_id=message_id) if managed is not None else None
        if managed is None or queued is None:
            raise QueuedMessageNotFoundError(f"queued message {message_id} not found in session {session_id}")
        if queued.state != "unsent":
            return queued
        if managed.actor_exited:
            managed = await self.get_or_connect(session_id, meta=meta, locale=locale)
            if managed.find_queued_message(message_id=message_id) is not queued or queued.state != "unsent":
                raise QueuedMessageNotFoundError(f"queued message {message_id} not found in session {session_id}")

        def _back_to_unsent(failed: QueuedMessage) -> None:
            failed.state = "unsent"
            managed.channel.broadcast({"type": "queued_message", "op": "upsert", "message": failed.to_payload()})

        async with managed.send_lock:
            if queued not in managed.queued_messages:
                raise QueuedMessageNotFoundError(f"queued message {message_id} not found in session {session_id}")
            if queued.state != "unsent":
                return queued
            queued.state = "queued"
            queued.cli_uuid = str(uuid4())
            await self._deliver_queued_message(managed, queued, on_failure=_back_to_unsent)
        return queued

    def _assert_idle_for_config_switch(self, session_id: str, meta: SessionMeta) -> ManagedSession | None:
        managed = self.sessions.get(session_id)
        status = managed.status if managed is not None else meta.status
        if status == "running":
            raise SessionBusyError(f"session {session_id} is running")
        if managed is not None and (managed.queued_messages or managed.pending_questions):
            raise SessionBusyError(f"session {session_id} has queued messages or pending questions")
        return managed

    @property
    def config_epoch(self) -> str:
        return self._config_epoch

    def config_revision(self, session_id: str) -> int:
        return self._config_revisions.get(session_id, 0)

    def forget_config_revision(self, session_id: str) -> None:
        self._config_revisions.pop(session_id, None)

    def _broadcast_session_config(
        self,
        session_id: str,
        *,
        credential_id: int | None,
        model: str | None,
        reasoning_effort: ReasoningEffort | None,
        switch_mode: SwitchMode,
        extra: dict[str, Any] | None = None,
    ) -> None:
        self._config_revisions[session_id] = self.config_revision(session_id) + 1
        managed = self.sessions.get(session_id)
        channel = managed.channel if managed is not None else self._channels.get(session_id)
        if channel is None:
            return
        payload: dict[str, Any] = {
            "type": "session_config",
            "config_epoch": self._config_epoch,
            "config_revision": self.config_revision(session_id),
            "session_id": session_id,
            "credential_id": credential_id,
            "model": model,
            "reasoning_effort": reasoning_effort,
            "switch_mode": switch_mode,
        }
        if extra:
            payload.update(extra)
        channel.broadcast(payload)

    async def switch_session_config(
        self,
        session_id: str,
        meta: SessionMeta,
        *,
        target_credential_id: int | None,
        target_model: str | None,
        target_reasoning_effort: ReasoningEffort | None,
        locale: str = DEFAULT_LOCALE,
        extra_broadcast: dict[str, Any] | None = None,
        defaults: AgentSessionConfig | None = None,
    ) -> SwitchMode:
        """空闲串行切换会话凭证、主对话模型或推理强度。

        - 同凭证且生效推理强度不变时：常驻会话经 SDK ``set_model()`` 热切；失败保留旧状态。
        - 推理强度变更、跨凭证切换或冷会话配置变更：断开旧子进程（若有）并立即经 ``resume``
          重连；重连失败保留旧持久化状态与上下文快照，不写入新配置。
        """
        managed = self._assert_idle_for_config_switch(session_id, meta)

        async def persist(clear_usage: bool) -> None:
            await self.meta_store.update_config(
                session_id,
                credential_id=target_credential_id,
                model=target_model,
                reasoning_effort=target_reasoning_effort,
                clear_context_usage=clear_usage,
                defaults=defaults,
            )

        is_warm = managed is not None and session_id not in self._disconnecting and not managed.actor_exited
        current = managed if is_warm and managed is not None else meta
        same_cred = target_credential_id == current.credential_id
        same_effort = target_reasoning_effort == current.reasoning_effort
        model_or_cred_changed = not same_cred or target_model != current.model
        broadcast_extra = dict(extra_broadcast or {})
        if model_or_cred_changed:
            broadcast_extra["context_usage"] = None
        if is_warm and same_cred and same_effort:
            assert managed is not None
            persist_or_switch_started = False
            evict_on_ambiguous_switch_error = False
            try:
                async with managed.send_lock:
                    if self.sessions.get(session_id) is not managed or session_id in self._disconnecting:
                        raise SessionBusyError(f"session {session_id} is disconnecting")
                    if managed.status == "running" or managed.queued_messages or managed.pending_questions:
                        raise SessionBusyError(f"session {session_id} became busy before switch")
                    persist_or_switch_started = True
                    if target_model != managed.model:
                        try:
                            await managed.send_set_model(target_model)
                        except Exception as exc:
                            if _is_ambiguous_hot_switch_error(exc, actor_exited=managed.actor_exited):
                                evict_on_ambiguous_switch_error = True
                            raise SessionConfigSwitchError(redact_diagnostic_text(exc)) from exc
                        managed.model = target_model
                        managed.context_usage_epoch += 1
                        managed.context_usage = None
                        managed.context_usage_tracker.reset()
                        mode: SwitchMode = "hot"
                    else:
                        mode = "noop"
                    async with managed.context_usage_lock:
                        await persist(model_or_cred_changed)
                        if model_or_cred_changed:
                            managed.persisted_context_usage = None
            except SessionBusyError:
                raise
            except SessionConfigSwitchError:
                if evict_on_ambiguous_switch_error:
                    await self._evict_one(managed, reason="session config switch outcome ambiguous")
                raise
            except BaseException:
                if persist_or_switch_started:
                    await self._evict_one(managed, reason="session config persist failed")
                raise
            self._broadcast_session_config(
                session_id,
                credential_id=target_credential_id,
                model=target_model,
                reasoning_effort=target_reasoning_effort,
                switch_mode=mode,
                extra=broadcast_extra,
            )
            return mode

        async with self._connection_lock(session_id):
            if self.sessions.get(session_id) is not managed or session_id in self._disconnecting:
                raise SessionBusyError(f"session {session_id} changed before reconnect")
            if is_warm:
                assert managed is not None
                cleanup = managed._cleanup_task
                if cleanup is not None and not cleanup.done():
                    cleanup.cancel()
                    await asyncio.gather(cleanup, return_exceptions=True)
                if self.sessions.get(session_id) is not managed or session_id in self._disconnecting:
                    raise SessionBusyError(f"session {session_id} is disconnecting")
                self._assert_idle_for_config_switch(session_id, meta)
                await self._evict_one(managed, reason="session config changed")
                changed = True
            else:
                if managed is not None and managed.actor_exited:
                    await self._evict_one(managed)
                changed = model_or_cred_changed or not same_effort

            if not changed:
                await persist(False)
                self._broadcast_session_config(
                    session_id,
                    credential_id=target_credential_id,
                    model=target_model,
                    reasoning_effort=target_reasoning_effort,
                    switch_mode="noop",
                    extra=broadcast_extra,
                )
                return "noop"

            meta = await self.meta_store.get(session_id) or meta
            preview_update: dict[str, Any] = {
                "status": meta.status
                if meta.status in ("completed", "idle", "interrupted", "error", "closed")
                else "idle",
                "credential_id": target_credential_id,
                "model": target_model,
                "reasoning_effort": target_reasoning_effort,
            }
            if model_or_cred_changed:
                preview_update["context_usage"] = None
            preview_meta = meta.model_copy(update=preview_update)
            reconnected = await self._connect_resumed_session(
                session_id, meta=preview_meta, locale=locale, resumable=True
            )
            try:
                await persist(model_or_cred_changed)
            except BaseException:
                await self._evict_one(reconnected, reason="session config persist failed")
                raise
            self._schedule_cleanup(session_id)
            self._broadcast_session_config(
                session_id,
                credential_id=target_credential_id,
                model=target_model,
                reasoning_effort=target_reasoning_effort,
                switch_mode="reconnect",
                extra=broadcast_extra,
            )
            return "reconnect"

    async def interrupt_session(self, session_id: str) -> SessionStatus:
        """Interrupt a running session via the actor."""
        meta = await self.meta_store.get(session_id)
        if meta is None:
            raise FileNotFoundError(f"session not found: {session_id}")

        managed = self.sessions.get(session_id)
        if managed is None:
            if meta.status == "running":
                await self.meta_store.update_status(session_id, "interrupted")
                return "interrupted"
            return meta.status

        if managed.status != "running":
            return managed.status

        managed.interrupt_requested = True
        managed.cancel_pending_questions("session interrupted by user")

        try:
            await managed.send_interrupt()
        except Exception:
            logger.exception("发送 interrupt 命令失败 session_id=%s", session_id)
            managed.status = "error"
            return managed.status

        managed.last_activity = time.monotonic()
        return managed.status

    def _handle_special_message(self, managed: ManagedSession, msg_dict: dict[str, Any]) -> None:
        """Handle result messages before broadcast."""
        if msg_dict.get("type") == "result":
            msg_dict["session_status"] = self._resolve_result_status(
                msg_dict,
                interrupt_requested=managed.interrupt_requested,
                preempted=bool(managed.now_messages_in_flight),
            )
            managed.interrupt_requested = False
        elif msg_dict.get("type") == "system" and msg_dict.get("subtype") == "init":
            self._check_auto_memory_path(managed, msg_dict)

    def _check_auto_memory_path(self, managed: ManagedSession, init_msg: dict[str, Any]) -> None:
        """核对 init 上报的 auto memory 目录与装配时重定向的项目记忆目录是否一致。

        不符只记 error、会话照开：重定向没生效的后果是笔记落回原生派生目录，
        创作照常进行，把会话拦下来的代价远大于记错地方。围栏也不追随上报路径——
        放行范围按预期路径编译，跟着实际值走等于让子进程的自述扩大可写范围。

        ``memory_paths`` 是 CLI init 消息的 @internal 字段，缺失（旧 CLI、
        auto memory 被关）时不判定，只有明确上报了一个不同的目录才算不符。
        """
        raw = init_msg.get("data")
        data = raw if isinstance(raw, dict) else init_msg
        memory_paths = data.get("memory_paths")
        if not isinstance(memory_paths, dict):
            return
        reported = memory_paths.get("auto")
        if not reported:
            return
        try:
            expected = project_memory_dir(self._resolve_project_cwd(managed.project_name))
        except (ValueError, FileNotFoundError):
            return
        if Path(str(reported)).resolve(strict=False) == expected.resolve(strict=False):
            return
        logger.error(
            "auto memory 目录与装配预期不符，项目记忆笔记将落到别处",
            extra={
                "session_id": managed.session_id,
                "project_name": managed.project_name,
                "expected_auto_memory_dir": str(expected),
                "reported_auto_memory_dir": str(reported),
            },
        )

    def set_autonomous_turn_listener(self, listener: Callable[[str, str], None] | None) -> None:
        """注册会话因 CLI 自主开启新一轮而回到 running 时的通知（参数：项目名、会话 id）。"""
        self._autonomous_turn_listener = listener

    async def _persist_cli_resumed(self, managed: ManagedSession) -> None:
        """会话未经发送回到 running（CLI 报告开始工作或开启了新一轮）：持久化并通知。

        典型来源是后台任务完成后 CLI 自主开启的一轮。打开着的会话面板经常驻的 entry 流
        收到这一轮；通知供会话列表等其他视图得知会话回到 running。
        """
        try:
            await self.meta_store.update_status(managed.session_id, "running")
        except Exception:
            logger.exception("持久化自主轮次 running 状态失败 session_id=%s", managed.session_id)
        managed.channel.broadcast({"type": "runtime_status", "status": "running", "reason": "cli resumed"})
        listener = self._autonomous_turn_listener
        if listener is None:
            return
        try:
            listener(managed.project_name, managed.session_id)
        except Exception:
            logger.exception("自主轮次通知失败 session_id=%s", managed.session_id)

    async def _finalize_turn(self, managed: ManagedSession, result_msg: dict[str, Any]) -> None:
        """一轮的 result 收尾：记下这一轮的结局与用量，不切换会话状态。

        result 只代表一轮结束，CLI 可能紧接着开启下一轮；会话离开 running 以 CLI 报 idle 为准
        （见 _settle_cli_idle）。
        """
        managed.cancel_pending_questions("session completed")
        explicit = str(result_msg.get("session_status") or "").strip()
        outcome: SessionStatus = (
            explicit
            if explicit in ("completed", "error", "interrupted")
            else self._resolve_result_status(
                result_msg,
                interrupt_requested=managed.interrupt_requested,
            )
        )
        managed.turn_outcome = outcome
        managed.last_turn_result = result_msg
        managed.last_activity = time.monotonic()
        if outcome == "error":
            logger.warning(
                "assistant session result error",
                extra={
                    "session_id": managed.session_id,
                    "subtype": result_msg.get("subtype"),
                    "is_error": result_msg.get("is_error"),
                    "api_error_status": result_msg.get("api_error_status"),
                    "stop_reason": result_msg.get("stop_reason"),
                },
            )
        try:
            await self._record_assistant_usage(managed, result_msg, outcome)
        except Exception:
            logger.exception("记录 assistant usage 失败 session_id=%s", managed.session_id)
        managed.context_usage_tracker.observe_result_model_usage(result_msg.get("model_usage"))
        fallback_snapshot = managed.context_usage_tracker.build_fallback_snapshot()
        if fallback_snapshot is not None:
            await self._publish_context_usage(managed, fallback_snapshot)
        managed.turn_usage_recorded = True
        managed.interrupt_requested = False

    async def _publish_context_usage(
        self,
        managed: ManagedSession,
        snapshot: ContextUsageSnapshot | None,
    ) -> None:
        """原子更新、持久化并广播会话的上下文窗口快照；指标未变时跳过冗余写入。"""
        if self.sessions.get(managed.session_id) is not managed:
            return
        if (
            not managed.context_usage_lock.locked()
            and snapshot_same_metrics(managed.context_usage, snapshot)
            and snapshot_same_metrics(managed.persisted_context_usage, snapshot)
        ):
            return
        managed.context_usage_epoch += 1
        epoch = managed.context_usage_epoch
        managed.context_usage = snapshot
        async with managed.context_usage_lock:
            if epoch != managed.context_usage_epoch or self.sessions.get(managed.session_id) is not managed:
                return
            if managed.resolved_sdk_id is not None and hasattr(self.meta_store, "update_context_usage"):
                try:
                    if await self.meta_store.update_context_usage(managed.resolved_sdk_id, snapshot):
                        managed.persisted_context_usage = snapshot
                except Exception:
                    logger.exception("持久化会话 context_usage 失败 session_id=%s", managed.resolved_sdk_id)
            if (
                epoch != managed.context_usage_epoch
                or managed.context_usage is not snapshot
                or self.sessions.get(managed.session_id) is not managed
            ):
                return
        managed.channel.broadcast(
            {
                "type": "context_usage",
                "session_id": managed.session_id,
                "context_usage": snapshot.model_dump(mode="json") if snapshot is not None else None,
            }
        )

    context_usage_timeout: float = 3.0

    async def _refresh_idle_context_usage(self, managed: ManagedSession, epoch: int) -> None:
        """会话空闲时优先整组采用 SDK ``get_context_usage()``；不可用时保留既有回退快照。"""
        if (
            managed.actor.task is None
            or managed.actor_exited
            or epoch != managed._running_epoch
            or managed.status == "running"
        ):
            return
        cred_id = managed.credential_id
        model = managed.model
        try:
            raw = await managed.get_context_usage(max_wait_seconds=self.context_usage_timeout)
        except TimeoutError:
            logger.debug("空闲查询 SDK get_context_usage 超时，保留回退快照 session_id=%s", managed.session_id)
            return
        except Exception as exc:
            logger.debug(
                "空闲查询 SDK get_context_usage 失败，保留回退快照 session_id=%s error=%s",
                managed.session_id,
                redact_diagnostic_text(exc),
            )
            return
        if (
            epoch != managed._running_epoch
            or managed.credential_id != cred_id
            or managed.model != model
            or self.sessions.get(managed.session_id) is not managed
        ):
            return
        sdk_snapshot = snapshot_from_sdk_context_usage(raw, fallback_model=model)
        if sdk_snapshot is not None:
            await self._publish_context_usage(managed, sdk_snapshot)

    async def _settle_cli_idle(self, managed: ManagedSession, epoch: int) -> None:
        """CLI 报 idle：会话离开 running，状态取最近一轮的结局。

        在 inbox 序上执行，本轮条目都已处理完。读到 idle 之后又有消息送达、或 CLI 又报告
        开始工作时，这个 idle 已过时，会话保持 running 等下一个 idle。
        """
        if managed.status != "running" or epoch != managed._running_epoch:
            return
        status: SessionStatus = managed.turn_outcome or "completed"
        managed.status = status
        managed.last_activity = time.monotonic()
        managed.interrupt_requested = False
        await self.meta_store.update_status(managed.session_id, status)
        if epoch != managed._running_epoch:
            if managed.status == "running":
                await self.meta_store.update_status(managed.session_id, "running")
            return
        result = managed.last_turn_result or {}
        managed.channel.broadcast(
            {
                "type": "runtime_status",
                "status": status,
                "reason": "cli idle",
                **{key: result[key] for key in _RESULT_STATUS_FIELDS if key in result},
            }
        )
        await self._refresh_idle_context_usage(managed, epoch)
        self._schedule_cleanup(managed.session_id)

    async def _record_assistant_usage(
        self,
        managed: ManagedSession,
        result_msg: dict[str, Any],
        final_status: SessionStatus,
    ) -> None:
        """一轮的用量：每个有用量的模型写一条供应商调用记录，按会话连接时注入的 Agent 凭证及其当时的倍率与绑定计价。"""
        usages = managed.usage_meter.close_turn(result_msg.get("model_usage"))
        if not usages:
            return

        if final_status == "completed":
            status = CallStatus.SUCCESS
        elif final_status == "interrupted":
            status = CallStatus.CANCELLED
        else:
            status = CallStatus.FAILED

        pricing = managed.agent_pricing
        credential_id = pricing.credential_id
        await self.ledger.record_agent_turn(
            project_name=managed.project_name,
            session_id=managed.session_id,
            prompt=managed.last_user_prompt,
            user_id=getattr(self, "_user_id", DEFAULT_USER_ID),
            provider=agent_provider_id(credential_id) if credential_id is not None else PROVIDER_ANTHROPIC,
            pricing=pricing,
            status=status,
            calls=[_agent_model_call(usage) for usage in usages],
        )

    async def _mark_session_terminal(self, managed: ManagedSession, status: SessionStatus, reason: str) -> None:
        """Set terminal status on abnormal consumer exit."""
        managed.drop_queued_messages(state="queued")
        managed.cancel_pending_questions(reason)
        managed.status = status
        managed.last_activity = time.monotonic()
        await self.meta_store.update_status(managed.session_id, status)
        managed.interrupt_requested = False

        if status == "interrupted" and managed.entry_pipeline is not None:
            try:
                await managed.entry_pipeline.append_interrupt()
            except Exception:
                logger.exception("中断条目写入事件日志失败 session_id=%s", managed.resolved_sdk_id)

        managed.channel.broadcast(
            {
                "type": "runtime_status",
                "status": status,
                "reason": reason,
            }
        )
        self._schedule_cleanup(managed.session_id)

    def _schedule_cleanup(self, session_id: str) -> None:
        """Schedule delayed cleanup for a non-running session."""
        managed = self.sessions.get(session_id)
        if managed is None or session_id in self._disconnecting:
            return
        if managed._cleanup_task is not None and not managed._cleanup_task.done():
            managed._cleanup_task.cancel()
        managed._cleanup_task = asyncio.create_task(self._cleanup_idle(session_id))

    async def _cleanup_idle(self, session_id: str) -> None:
        try:
            delay = await self._get_cleanup_delay()
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        managed = self.sessions.get(session_id)
        if managed is None:
            return
        if managed.status == "running":
            return
        if managed.status in ("idle", "interrupted", "error", "completed"):
            managed._cleanup_task = None
            await self._evict_one(managed)

    async def close_session(self, session_id: str, *, reason: str = "session closed") -> None:
        """Public close entry — gracefully tears down the actor and removes the session."""
        while True:
            eviction = self._disconnecting.get(session_id)
            if eviction is not None:
                await eviction.wait()
                continue
            managed = self.sessions.get(session_id)
            if managed is None:
                return
            await self._evict_one(managed, reason=reason)
            return

    async def _evict_one(self, managed: ManagedSession, *, reason: str = "session closed") -> None:
        """Gracefully disconnect an actor, cancel as fallback, and remove from registry."""
        session_id = managed.session_id
        if session_id in self._disconnecting or self.sessions.get(session_id) is not managed:
            return
        self._disconnecting[session_id] = asyncio.Event()
        try:
            managed.cancel_pending_questions(reason)
            if managed._cleanup_task is not None and not managed._cleanup_task.done():
                managed._cleanup_task.cancel()
                with contextlib.suppress(BaseException):
                    await managed._cleanup_task

            try:
                await asyncio.wait_for(
                    managed.send_disconnect(),
                    timeout=self._session_actor_shutdown_timeout,
                )
            except TimeoutError:
                logger.warning(
                    "actor disconnect 超时，走 cancel 兜底 session_id=%s",
                    session_id,
                )
                await managed.actor.cancel_and_wait()
                managed.status = "interrupted"
            except Exception:
                logger.exception("actor 关停异常 session_id=%s", session_id)
                managed.status = "error"

            with contextlib.suppress(Exception):
                managed._inbox.put_nowait(None)
            if managed._process_task is not None and not managed._process_task.done():
                try:
                    await asyncio.wait_for(managed._process_task, timeout=5.0)
                except TimeoutError:
                    managed._process_task.cancel()
                    with contextlib.suppress(BaseException):
                        await managed._process_task
                except BaseException:
                    logger.exception(
                        "_process_inbox 退出异常 session_id=%s",
                        session_id,
                    )

            managed.drop_queued_messages()
            if managed.resolved_sdk_id is not None:
                if managed.status == "running":
                    managed.status = managed.turn_outcome or "interrupted"
                if managed.status in ("completed", "interrupted", "error"):
                    with contextlib.suppress(BaseException):
                        await self.meta_store.update_status(managed.resolved_sdk_id, managed.status)
        finally:
            self.sessions.pop(session_id, None)
            self._release_channel(session_id)
            lock = self._connect_locks.get(session_id)
            if lock is not None and not lock.locked():
                del self._connect_locks[session_id]
            self._disconnecting.pop(session_id).set()

    async def _get_cleanup_delay(self) -> int:
        """返回会话清理延迟秒数，默认 300（5 分钟）。"""
        try:
            async with async_session_factory() as session:
                svc = ConfigService(session)
                val = await svc.get_setting("agent_session_cleanup_delay_seconds", "300")
            return max(int(val), 10)
        except Exception:
            logger.warning("读取 cleanup delay 配置失败，使用默认值", exc_info=True)
            return 300

    async def _get_max_concurrent(self) -> int:
        """返回最大并发会话数，默认 5。"""
        try:
            async with async_session_factory() as session:
                svc = ConfigService(session)
                val = await svc.get_setting("agent_max_concurrent_sessions", "5")
            return max(int(val), 1)
        except Exception:
            logger.warning("读取 max_concurrent 配置失败，使用默认值", exc_info=True)
            return 5

    async def _ensure_capacity(self) -> None:
        """确保有空余并发槽位，必要时淘汰最久未活跃的非 running 会话。"""
        max_concurrent = await self._get_max_concurrent()
        active = [s for s in self.sessions.values() if s.session_id not in self._disconnecting]

        if len(active) < max_concurrent:
            return

        evictable = sorted(
            [s for s in active if s.status != "running"],
            key=lambda s: s.last_activity or 0,
        )

        if evictable:
            victim = evictable[0]
            logger.info(
                "并发上限，淘汰 session_id=%s (status=%s)",
                victim.session_id,
                victim.status,
            )
            try:
                await self._evict_one(victim)
            except Exception as exc:
                logger.error(
                    "淘汰会话失败，无法释放并发槽位 session_id=%s",
                    victim.session_id,
                    exc_info=True,
                )
                raise SessionCapacityError("存在未能关闭的空闲会话，当前无法释放并发槽位，请稍后重试") from exc
            return

        raise SessionCapacityError(f"当前有{len(active)}个正在进行的会话，已达到最大上限，请稍后重试")

    _PATROL_INTERVAL = 300

    async def _patrol_once(self) -> None:
        """单次巡检：清理所有超时的非 running 会话。"""
        cleanup_delay = await self._get_cleanup_delay()
        now = time.monotonic()
        for sid, managed in list(self.sessions.items()):
            if managed.status == "running" or sid in self._disconnecting:
                continue
            activity_age = now - (managed.last_activity or 0)
            if activity_age > cleanup_delay * 2:
                logger.info("巡检兜底清理会话 session_id=%s status=%s", sid, managed.status)
                try:
                    m = self.sessions.get(sid)
                    if m is not None:
                        await self._evict_one(m)
                except Exception:
                    logger.warning(
                        "巡检兜底清理失败 session_id=%s",
                        sid,
                        exc_info=True,
                    )

    async def _patrol_loop(self) -> None:
        """后台定期巡检循环。"""
        while True:
            await asyncio.sleep(self._PATROL_INTERVAL)
            try:
                await self._patrol_once()
            except Exception:
                logger.warning("巡检循环异常", exc_info=True)

    def start_patrol(self) -> None:
        """启动巡检后台任务（应在应用 startup 时调用）。"""
        self._patrol_task = asyncio.create_task(self._patrol_loop())

    @staticmethod
    def _resolve_result_status(
        result_message: dict[str, Any],
        interrupt_requested: bool = False,
        preempted: bool = False,
    ) -> SessionStatus:
        """Map SDK result subtype/is_error to runtime session status."""
        return resolve_result_status(result_message, interrupt_requested=interrupt_requested, preempted=preempted)

    async def _handle_ask_user_question(
        self,
        managed: Optional["ManagedSession"],
        tool_name: str,
        input_data: dict[str, Any],
    ) -> Any:
        """Handle AskUserQuestion tool invocation within can_use_tool callback."""
        if managed is None:
            return PermissionResultAllow(updated_input=input_data)
        if managed.session_id in self._disconnecting:
            return PermissionResultDeny(message="session closed", interrupt=True)

        raw_questions = input_data.get("questions")
        questions = raw_questions if isinstance(raw_questions, list) else []
        payload = {
            "type": "ask_user_question",
            "question_id": f"aq_{uuid4().hex}",
            "tool_name": tool_name,
            "questions": questions,
            "timestamp": utc_now_iso(),
        }
        pending = managed.add_pending_question(payload)
        managed.channel.broadcast(payload)

        try:
            answers = await pending.answer_future
        except Exception as exc:
            return PermissionResultDeny(
                message=str(exc) or "session interrupted by user",
                interrupt=True,
            )
        merged_input = dict(input_data or {})
        merged_input["answers"] = answers
        return PermissionResultAllow(updated_input=merged_input)

    async def _build_can_use_tool_callback(
        self,
        session_id: str,
        managed_ref: list[Optional["ManagedSession"]] | None = None,
    ):
        """Create per-session can_use_tool callback (default-deny).

        This is step 5 (final fallback) in the SDK permission chain:
        Hooks → Deny rules → Permission mode → Allow rules → canUseTool.
        Only reached when prior steps don't resolve the decision.

        File access control uses the PreToolUse hook (step 1) because it
        fires for ALL tool calls.  Read/Glob/Grep are resolved by allow
        rules (step 4) and never reach this callback.

        This callback handles AskUserQuestion (async user interaction) and
        denies everything else as a whitelist fallback.

        Args:
            session_id: Initial session ID (may be temp_id for new sessions).
            managed_ref: Mutable single-element list holding the ManagedSession.
                When provided, the callback resolves the session via this
                reference instead of looking up session_id in self.sessions,
                so it survives the temp_id → sdk_id key swap.
        """

        async def _can_use_tool(
            tool_name: str,
            input_data: dict[str, Any],
            _context: Any,
        ) -> Any:
            normalized_tool = str(tool_name or "").strip().lower()

            if normalized_tool == "askuserquestion":
                managed = managed_ref[0] if managed_ref else self.sessions.get(session_id)
                return await self._handle_ask_user_question(
                    managed,
                    tool_name,
                    input_data,
                )

            if not self.access_policy.sandbox_enabled and tool_name == "Bash":
                cmd = str((input_data or {}).get("command") or "").strip()
                if self.access_policy.is_bash_command_whitelisted(cmd):
                    return PermissionResultAllow(updated_input=input_data)
                return PermissionResultDeny(
                    message=self.access_policy.format_bash_whitelist_deny_message(cmd),
                )
            if not self.access_policy.sandbox_enabled and tool_name in ("BashOutput", "KillBash"):
                return PermissionResultAllow(updated_input=input_data)

            reason = getattr(_context, "decision_reason", None)
            reason_line = f"上游决策原因: {reason}\n" if reason else ""
            hint = (
                f"未授权的工具调用: {tool_name}"
                f"({json.dumps(input_data, ensure_ascii=False)[:200]})\n"
                f"{reason_line}"
                "请检查工具名是否正确，以及 file_path / 命令是否触发了 "
                "settings.json 的 deny 规则或 PreToolUse hook（跨项目/cwd 外写/代码扩展名）。"
            )
            return PermissionResultDeny(message=hint)

        return _can_use_tool

    async def _on_sdk_session_id_received(
        self,
        managed: ManagedSession,
        message: Any,
        msg_dict: dict[str, Any],
    ) -> None:
        """Handle sdk_session_id from stream. For new sessions: create DB record + signal event."""
        sdk_id = self._extract_sdk_session_id(message, msg_dict)
        if not sdk_id:
            return
        if managed.resolved_sdk_id is not None:
            return

        managed.resolved_sdk_id = sdk_id

        if not managed.sdk_id_event.is_set():
            registered = managed.session_id in self.sessions
            if registered:
                self._channels[sdk_id] = managed.channel
            try:
                if (
                    managed.credential_id is not None
                    or managed.model is not None
                    or managed.reasoning_effort is not None
                ):
                    await self.meta_store.create(
                        managed.project_name,
                        sdk_id,
                        credential_id=managed.credential_id,
                        model=managed.model,
                        reasoning_effort=managed.reasoning_effort,
                    )
                else:
                    await self.meta_store.create(managed.project_name, sdk_id)
            except BaseException:
                if registered and self._channels.get(sdk_id) is managed.channel:
                    del self._channels[sdk_id]
                raise
            await self.meta_store.update_status(sdk_id, "running")
            pending_user = managed.pending_initial_user_entry
            if pending_user is not None:
                managed.pending_initial_user_entry = None
                try:
                    authoritative, _created = await self.event_log_store.append_user_entry(
                        sdk_id,
                        pending_user["entry"],
                        client_key=pending_user.get("client_key"),
                    )
                    managed.initial_user_log_entry = authoritative
                    managed.channel.broadcast({"type": "log_entry", "session_id": sdk_id, "entry": authoritative})
                except Exception as exc:
                    managed.initial_user_entry_error = exc
                    logger.exception("新会话用户条目写入事件日志失败 session_id=%s", sdk_id)
            old_id = managed.session_id
            if old_id != sdk_id and old_id in self.sessions:
                del self.sessions[old_id]
                managed.session_id = sdk_id
                self.sessions[sdk_id] = managed
            managed.sdk_id_event.set()

    @staticmethod
    def _extract_sdk_session_id(message: Any, msg_dict: dict[str, Any]) -> str | None:
        """Extract SDK session id from either serialized payload or raw object.

        CLI 的 system 消息（init / status / api_retry）把 ``session_id`` 放在
        ``data`` 里而非顶层。首轮 API 请求失败（凭证无效触发 CLI 退避重试）时
        流里只有这类消息，id 必须能从 init 解析出来，否则新会话只能等超时。
        """
        sdk_id = msg_dict.get("session_id") or msg_dict.get("sessionId")
        if sdk_id:
            return str(sdk_id)
        data = msg_dict.get("data")
        if isinstance(data, dict):
            nested = data.get("session_id") or data.get("sessionId")
            if nested:
                return str(nested)
        raw_sdk_id = getattr(message, "session_id", None) or getattr(message, "sessionId", None)
        if raw_sdk_id:
            return str(raw_sdk_id)
        return None

    def get_draft_state(self, session_id: str) -> dict[str, Any]:
        """流式预览态（draft）重连首帧快照：当前累积态 + rev 过滤门槛。

        ``rev`` 在无活跃 draft 时也返回：订阅与快照之间已入队的旧 delta
        （rev <= 门槛）由客户端按 rev 丢弃，不做内容比对。
        """
        managed = self.sessions.get(session_id)
        if managed is None or managed.entry_pipeline is None:
            return {"draft": None, "rev": 0}
        draft = managed.entry_pipeline.draft
        return {"draft": draft.snapshot(), "rev": draft.rev}

    def find_queued_message_by_client_key(self, session_id: str, client_key: str) -> dict[str, Any] | None:
        """幂等键对应的消息仍在排队时返回 ``{"queued_message": ...}``，否则 None。"""
        managed = self.sessions.get(session_id)
        if managed is None:
            return None
        entry_uuid = managed.sent_client_keys.get(client_key)
        queued = managed.find_queued_message(message_id=entry_uuid) if entry_uuid is not None else None
        return {"queued_message": queued.to_payload()} if queued is not None else None

    def get_queued_messages_snapshot(self, session_id: str) -> list[dict[str, Any]]:
        """排队消息快照（按发送顺序），entry 流开场下发；会话不常驻时为空。"""
        managed = self.sessions.get(session_id)
        if managed is None:
            return []
        return [queued.to_payload() for queued in managed.queued_messages]

    def get_context_usage_snapshot(self, session_id: str) -> ContextUsageSnapshot | None:
        """返回常驻会话内存中最新的上下文窗口快照；非常驻时返回 None。"""
        managed = self.sessions.get(session_id)
        if managed is None:
            return None
        return managed.context_usage

    async def get_pending_questions_snapshot(self, session_id: str) -> list[dict[str, Any]]:
        """Get unresolved AskUserQuestion payloads for reconnect."""
        managed = self.sessions.get(session_id)
        if not managed:
            return []
        return managed.get_pending_question_payloads()

    async def answer_user_question(
        self,
        session_id: str,
        question_id: str,
        answers: dict[str, str],
    ) -> None:
        """Resolve AskUserQuestion answers for a running session."""
        managed = self.sessions.get(session_id)
        if managed is None:
            raise ValueError("会话未运行或无待回答问题")
        if managed.status != "running" and question_id not in managed.pending_questions:
            raise ValueError("会话未运行或无待回答问题")
        if not managed.resolve_pending_question(question_id, answers):
            raise ValueError("未找到待回答的问题")

    def reset_streams(self) -> None:
        self.streams_stopped = asyncio.Event()

    def stop_streams(self) -> None:
        self.streams_stopped.set()
        channels = set(self._channels.values())
        channels.update(session.channel for session in self.sessions.values())
        for channel in channels:
            channel.end_streams()

    def _session_channel(self, session_id: str) -> SseChannel:
        """取会话的广播通道，没有就登记一个新的。"""
        channel = self._channels.get(session_id)
        if channel is None:
            channel = _make_session_channel()
            self._channels[session_id] = channel
        return channel

    def _release_channel(self, session_id: str) -> None:
        """会话离开常驻集合或订阅者离开后调用：两者都没有了才摘除通道。"""
        channel = self._channels.get(session_id)
        if channel is None or channel.has_subscribers or session_id in self.sessions:
            return
        del self._channels[session_id]

    def _subscribe(self, session_id: str) -> tuple[SseChannel, asyncio.Queue]:
        """Register a live-message queue for a session.

        不复活冷会话：面板开着不该占用 CLI 并发名额。订阅挂在会话的通道上，
        会话之后由发送复活时沿用同一个通道，订阅者照常收到广播。

        Private: the only consumer is :meth:`stream_messages`, which owns the
        deterministic unsubscribe via its context-manager ``__aexit__``.
        """
        managed = self.sessions.get(session_id)
        channel = managed.channel if managed is not None else self._session_channel(session_id)
        return channel, channel.subscribe()

    async def _unsubscribe(self, channel: SseChannel, session_id: str, queue: asyncio.Queue) -> None:
        """Remove a queue from a session's subscriber channel."""
        await channel.unsubscribe(queue)
        self._release_channel(session_id)

    @contextlib.asynccontextmanager
    async def stream_messages(
        self, session_id: str, *, idle_timeout: float = 20.0
    ) -> AsyncGenerator[AsyncIterator[SessionStreamEvent]]:
        """Subscribe to a session's messages as a self-cleaning async iterator.

        Yields an async iterator producing semantic events, in order:

        - a :class:`SubscriptionReady` barrier (always the first event) marking
          that the subscription is established — broadcasts after it are gap-free,
        - a :class:`LiveMessage` per broadcast message,
        - a :class:`Heartbeat` whenever *idle_timeout* elapses with no message
          (consumers run liveness / disconnect self-checks on it).

        The subscription outlives the session's residency: it survives eviction
        and keeps receiving once the session is revived. Shutdown or a queue
        dropped under backpressure ends the stream. Stream end is
        the reconnect signal; no overflow event reaches consumers (the overflow
        sentinel is internal to :class:`SseChannel`).

        Subscription, queue draining and unsubscribe all live behind this seam;
        cleanup is carried deterministically by ``__aexit__`` (see ADR-0046).
        Consume as ``async with stream_messages(...) as stream: async for event
        in stream``.
        """
        if self.streams_stopped.is_set():
            yield empty_stream()
            return
        channel, queue = self._subscribe(session_id)

        async def _iter() -> AsyncIterator[SessionStreamEvent]:
            if self.streams_stopped.is_set():
                return
            yield SubscriptionReady()
            async for item in channel.iterate(queue, idle_timeout=idle_timeout):
                yield Heartbeat() if item is IDLE else LiveMessage(message=item)

        try:
            yield _iter()
        finally:
            await self._unsubscribe(channel, session_id, queue)

    async def get_status(self, session_id: str) -> SessionStatus | None:
        """Get session status."""
        if session_id in self.sessions:
            return self.sessions[session_id].status
        meta = await self.meta_store.get(session_id)
        return meta.status if meta else None

    async def shutdown_gracefully(self) -> None:
        """Drain sessions and in-progress evictions before stopping the patrol."""
        await asyncio.gather(
            *(self._evict_one(managed) for managed in self.sessions.values()),
            return_exceptions=True,
        )
        await asyncio.gather(*(eviction.wait() for eviction in self._disconnecting.values()))

        patrol = getattr(self, "_patrol_task", None)
        if patrol is not None and not patrol.done():
            patrol.cancel()
            await asyncio.gather(patrol, return_exceptions=True)
