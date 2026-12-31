"""Single-layer child sessions, scoped tokens and persistent completion deliveries."""

import asyncio
import logging
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator

from lib.agent.permissions import PERMISSION_MODES, PermissionMode, PermissionModeUnsupportedError
from lib.agent.session_config import InvalidAgentSelectionError, MissingAgentError
from lib.db import safe_session_factory
from lib.db.repositories.wakeup_delivery_repo import WakeupDeliveryRecord, WakeupDeliveryRepository
from lib.i18n import DEFAULT_LOCALE
from lib.infra.logging_utils import redact_diagnostic_text
from server.agent_runtime.authorization import DELEGATE_TASK_TOOL_NAME, SessionPermissions
from server.agent_runtime.delegation_targets import DelegatedRuntime, DelegateTaskTarget
from server.agent_runtime.driver import EngineCapabilities
from server.agent_runtime.event_log import (
    ENTRY_SUBTYPE_SUBAGENT_OUTCOME,
    ENTRY_TYPE_ASSISTANT,
    ENTRY_TYPE_SYSTEM,
    EventLogStore,
)
from server.agent_runtime.keyed_locks import KeyedLocks
from server.agent_runtime.message_serialization import utc_now_iso
from server.agent_runtime.session_models import content_text
from server.agent_runtime.wakeup_delivery import WakeupDeliveryCoordinator
from server.services.runtime import CallerContext, ProjectScope, ToolOutcome, ToolProblem

logger = logging.getLogger(__name__)

DEFAULT_WAIT_TIMEOUT_SECONDS = 60.0
MAX_WAIT_TIMEOUT_SECONDS = 300.0
_PARTIAL_SUMMARY_CHARS = 2000
_RUNNING_NEXT = "Completion wakes this session. Do not poll in a loop. Continue other work or end your turn."

DelegatedRole = Literal["general"]
DelegatedMode = Literal["async", "wait"]
TerminalStatus = Literal["completed", "failed", "cancelled", "interrupted"]


class DelegateTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    role: DelegatedRole = "general"
    task: str = Field(min_length=1, max_length=20000)
    target: DelegateTaskTarget | None = None
    permission_mode: PermissionMode | Literal["inherit"] = "inherit"
    mode: DelegatedMode = "async"
    title: str | None = Field(default=None, min_length=1, max_length=200)
    timeout_seconds: float | None = Field(default=None, gt=0, le=MAX_WAIT_TIMEOUT_SECONDS)
    client_request_id: str | None = Field(default=None, min_length=1, max_length=256)
    include_third_party_mcp: bool = False

    @field_validator("target", mode="before", json_schema_input_type=DelegateTaskTarget | str | None)
    @classmethod
    def _decode_target(cls, value: Any) -> Any:
        return DelegateTaskTarget.model_validate_json(value) if isinstance(value, str) else value

    @model_validator(mode="after")
    def _validate_mode_options(self) -> DelegateTaskRequest:
        if self.mode == "async" and self.timeout_seconds is not None:
            raise ValueError("mode='async' 不接受 timeout_seconds 参数")
        return self


def resolve_child_permission_mode(
    parent: PermissionMode,
    requested: PermissionMode | Literal["inherit"],
    caps: EngineCapabilities,
    *,
    parent_native_auto: bool = False,
) -> PermissionMode | ToolProblem:
    if requested != "inherit":
        if PERMISSION_MODES.index(requested) > PERMISSION_MODES.index(parent):
            return ToolProblem(
                "permission_mode_escalation_denied", f"Child mode {requested} exceeds parent mode {parent}"
            )
        if requested not in caps.supported_permission_modes:
            return ToolProblem(
                "invalid_request",
                f"{caps.engine_kind} does not support {requested}. "
                f"Supported modes: {', '.join(caps.supported_permission_modes)}",
            )
    try:
        resolved = caps.resolve_permission_mode(parent if requested == "inherit" else requested)
    except PermissionModeUnsupportedError as exc:
        return ToolProblem("invalid_request", str(exc))
    if resolved == "auto" and parent == "auto" and parent_native_auto and not caps.native_auto:
        return caps.resolve_permission_mode("auto-accept-edits")
    return resolved


class DelegateTaskResult(BaseModel):
    task_id: str
    delivery_id: str
    role: DelegatedRole = "general"
    mode: DelegatedMode
    status: Literal["queued", "starting", "running"] | TerminalStatus = "queued"
    engine_kind: str | None = None
    model: str | None = None
    title: str | None = None
    summary: str | None = None
    started_at: str | None = None
    completed_at: str | None = None
    error: str | None = None

    @computed_field
    @property
    def delegated_session_id(self) -> str:
        return self.task_id

    @computed_field
    @property
    def work_state(self) -> Literal["working", "result_available"]:
        return "working" if self.status in ("queued", "starting", "running") else "result_available"

    @computed_field
    @property
    def next(self) -> str | None:
        return _RUNNING_NEXT if self.work_state == "working" and self.mode == "async" else None

    @classmethod
    def from_delivery(cls, row: WakeupDeliveryRecord) -> DelegateTaskResult:
        payload = row.terminal_payload or {}
        assert row.delegated_session_id
        return cls(
            task_id=row.delegated_session_id,
            delivery_id=row.delivery_id,
            mode=payload.get("mode", "async"),
            status=payload.get("status", "interrupted"),
            engine_kind=payload.get("target_engine_kind"),
            model=payload.get("target_model"),
            title=payload.get("title"),
            summary=payload.get("summary"),
            error=payload.get("error"),
            started_at=payload.get("started_at", row.created_at),
            completed_at=payload.get("completed_at", row.updated_at),
        )


@dataclass(slots=True)
class _LiveTask:
    result: DelegateTaskResult
    task: asyncio.Task[None] | None = None
    cancellation: Literal["cancelled", "interrupted"] | None = None
    partial_summary: str = ""
    problem: ToolProblem | None = None


@dataclass(frozen=True, slots=True)
class DelegatedExecutionOutcome:
    """Result returned by a :class:`DelegatedSessionRunner`."""

    status: TerminalStatus
    summary: str
    error: str | None = None


@dataclass(frozen=True, slots=True)
class DelegatedSessionSpec:
    """Inputs handed to a :class:`DelegatedSessionRunner` to execute one child session."""

    delegated_session_id: str
    parent_session_id: str
    parent_tool_call_id: str | None
    project_name: str
    data_root: Path
    user_id: str
    role: DelegatedRole
    task: str
    title: str | None
    mcp_url: str
    mcp_bearer_token: str
    emit_event: Callable[[dict[str, Any]], Awaitable[None]]
    permissions: SessionPermissions | None = None
    locale: str = DEFAULT_LOCALE
    target: DelegateTaskTarget | None = None
    runtime: DelegatedRuntime | None = None
    permission_mode: PermissionMode | Literal["inherit"] = "inherit"
    include_third_party_mcp: bool = False
    on_running: Callable[[], None] | None = None


def _runner_failure_outcome(exc: Exception) -> DelegatedExecutionOutcome:
    """执行器异常会进入日志、工具响应、事件日志与投递表：只保留脱敏后的单行摘要，不带堆栈。"""
    detail = redact_diagnostic_text(f"{type(exc).__name__}: {exc}")
    return DelegatedExecutionOutcome(status="failed", summary=detail, error=detail)


class DelegatedSessionRunner(Protocol):
    """Engine-agnostic executor for a single delegated child session."""

    async def capabilities(
        self, parent_session_id: str, mode: PermissionMode, search: str | None
    ) -> dict[str, Any]: ...

    async def resolve_child_source(
        self, parent_session_id: str, target: DelegateTaskTarget | None
    ) -> DelegatedRuntime: ...

    async def run_delegated_session(self, spec: DelegatedSessionSpec) -> DelegatedExecutionOutcome: ...


class IssuedTokenLike(Protocol):
    @property
    def token(self) -> str: ...


class SessionTokenIssuer(Protocol):
    def issue(
        self,
        *,
        session_id: str,
        project_name: str,
        data_root: Path,
        user_id: str,
        locale: str = DEFAULT_LOCALE,
        role: Literal["main", "general"],
        parent_session_id: str | None = None,
        parent_tool_call_id: str | None = None,
        permissions: SessionPermissions | None = None,
        engine_kind: str = "unknown",
    ) -> IssuedTokenLike: ...

    def revoke(self, token: str) -> bool: ...

    def revoke_session(self, session_id: str) -> int: ...


class DelegatedTaskOrchestrator:
    """Coordinates single-layer delegated child sessions, scoped tokens, sub-timelines, and wakeups."""

    def __init__(
        self,
        *,
        token_registry: SessionTokenIssuer,
        mcp_url_provider: Callable[[], str],
        runner: DelegatedSessionRunner | None = None,
        wakeup_coordinator: WakeupDeliveryCoordinator | None = None,
        event_log_store: EventLogStore | None = None,
        session_factory=None,
        on_subtimeline_entry: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self._token_registry = token_registry
        self._mcp_url_provider = mcp_url_provider
        self._runner = runner
        self._wakeup_coordinator = wakeup_coordinator
        self._event_log_store = event_log_store
        self._session_factory = session_factory or safe_session_factory
        self._on_subtimeline_entry = on_subtimeline_entry
        self._live: dict[tuple[str, str], _LiveTask] = {}
        self._recent: OrderedDict[tuple[str, str], DelegateTaskResult] = OrderedDict()
        self._admissions = KeyedLocks()

    async def drain(self) -> None:
        while self._live:
            await asyncio.gather(*(live.task for live in self._live.values() if live.task), return_exceptions=True)

    async def stop(self) -> None:
        for live in self._live.values():
            if live.result.work_state == "working":
                self._cancel(live, "interrupted")
            elif live.task:
                live.task.cancel()
        await self.drain()

    async def capabilities(
        self, parent_session_id: str, mode: PermissionMode, search: str | None
    ) -> ToolOutcome[dict[str, Any]]:
        if self._runner is None:
            return ToolOutcome(problem=ToolProblem("delegated_runner_unavailable", "当前运行时未注册子会话执行器"))
        try:
            return ToolOutcome(value=await self._runner.capabilities(parent_session_id, mode, search))
        except InvalidAgentSelectionError as exc:
            return ToolOutcome(problem=ToolProblem("invalid_request", str(exc)))

    async def task_status(self, parent_session_id: str, task_id: str) -> ToolOutcome[DelegateTaskResult]:
        key = (parent_session_id, task_id)
        if live := self._live.get(key):
            return ToolOutcome(value=live.result.model_copy())
        if recent := self._recent.get(key):
            return ToolOutcome(value=recent.model_copy())
        async with self._session_factory() as db:
            row = await WakeupDeliveryRepository(db).get_delegated(parent_session_id, task_id)
        if row is None:
            return ToolOutcome(problem=ToolProblem("task_not_found", "当前会话没有该委派任务"))
        return ToolOutcome(value=DelegateTaskResult.from_delivery(row))

    def _cancel(self, live: _LiveTask, status: Literal["cancelled", "interrupted"]) -> None:
        if live.cancellation is None:
            live.cancellation = status
            self._token_registry.revoke_session(live.result.task_id)
            if live.task and live.result.status != "queued":
                live.task.cancel()

    async def task_cancel(self, parent_session_id: str, task_id: str) -> ToolOutcome[DelegateTaskResult]:
        live = self._live.get((parent_session_id, task_id))
        if live and live.result.work_state == "working":
            self._cancel(live, "cancelled")
            if live.task:
                await asyncio.shield(live.task)
        return await self.task_status(parent_session_id, task_id)

    async def delegate(
        self,
        request: DelegateTaskRequest,
        *,
        scope: ProjectScope,
        caller: CallerContext,
        parent_permissions: SessionPermissions | None = None,
        locale: str = DEFAULT_LOCALE,
    ) -> ToolOutcome[DelegateTaskResult]:
        if caller.parent_session_id is not None or caller.role != "main":
            return ToolOutcome(problem=ToolProblem("nested_delegation_forbidden", "仅主会话可以委派子任务"))
        if not caller.session_id:
            return ToolOutcome(problem=ToolProblem("session_context_required", "委派需要父会话"))
        if self._runner is None:
            return ToolOutcome(problem=ToolProblem("delegated_runner_unavailable", "当前运行时未注册子会话执行器"))
        if parent_permissions and (not parent_permissions.ready or parent_permissions.unavailable):
            return ToolOutcome(problem=ToolProblem("permission_denied", "父会话尚未就绪或已关闭"))

        parent_id = caller.session_id
        identity = (
            uuid.uuid5(uuid.NAMESPACE_URL, f"{parent_id}\0{request.client_request_id}")
            if request.client_request_id
            else uuid.uuid4()
        )
        task_id = f"sub-{identity.hex}"
        async with self._admissions.lock_for(task_id):
            if request.client_request_id:
                existing = await self.task_status(parent_id, task_id)
                if existing.value:
                    return existing
            try:
                runtime = await self._runner.resolve_child_source(parent_id, request.target)
            except (InvalidAgentSelectionError, MissingAgentError) as exc:
                return ToolOutcome(problem=ToolProblem("invalid_request", redact_diagnostic_text(str(exc))))

            parent_mode = parent_permissions.mode if parent_permissions else "approval-required"
            mode = resolve_child_permission_mode(parent_mode, request.permission_mode, runtime.capabilities)
            if isinstance(mode, ToolProblem):
                return ToolOutcome(problem=mode)

            tool_id = caller.tool_call_id or f"delegate-{uuid.uuid4().hex[:12]}"
            delivery_id = uuid.uuid4().hex
            mcp_url = self._mcp_url_provider()
            async with self._session_factory() as db:
                delivery = await WakeupDeliveryRepository(db).create(
                    origin_session_id=parent_id,
                    project_name=scope.project_name,
                    operation=f"{DELEGATE_TASK_TOOL_NAME}:{request.role}",
                    source_kind="delegated_task",
                    tool_call_id=tool_id,
                    delegated_session_id=task_id,
                    user_id=caller.user_id,
                    delivery_id=delivery_id,
                )
            if delivery.delivery_id != delivery_id:
                return ToolOutcome(value=DelegateTaskResult.from_delivery(delivery))

            result = DelegateTaskResult(
                task_id=task_id,
                delivery_id=delivery_id,
                mode=request.mode,
                title=request.title,
                engine_kind=runtime.source.engine_kind,
                model=runtime.source.model,
            )
            live = _LiveTask(result)
            permissions = SessionPermissions(
                ready=False,
                mode=mode,
                prompt=parent_permissions.prompt if parent_permissions else None,
                parent_tool_use_id=tool_id,
                parent=parent_permissions,
            )
            issued = self._token_registry.issue(
                permissions=permissions,
                session_id=task_id,
                project_name=scope.project_name,
                data_root=scope.data_root,
                user_id=caller.user_id,
                role=request.role,
                locale=locale,
                parent_session_id=parent_id,
                parent_tool_call_id=tool_id,
                engine_kind=runtime.source.engine_kind,
            )

            async def emit(entry: dict[str, Any]) -> None:
                if request.mode == "wait" and entry.get("type") == ENTRY_TYPE_ASSISTANT:
                    text = content_text((entry.get("message") or entry).get("content") or []).strip()
                    if text:
                        live.partial_summary = f"{live.partial_summary}\n{text}".lstrip()[-_PARTIAL_SUMMARY_CHARS:]
                await self._record_subtimeline_entry(
                    parent_id, {**entry, "parent_tool_use_id": tool_id, "delegated_session_id": task_id}
                )

            def running() -> None:
                result.status = "running"

            spec = DelegatedSessionSpec(
                delegated_session_id=task_id,
                parent_session_id=parent_id,
                parent_tool_call_id=tool_id,
                project_name=scope.project_name,
                data_root=scope.data_root,
                user_id=caller.user_id,
                role=request.role,
                task=request.task,
                title=request.title,
                mcp_url=mcp_url,
                mcp_bearer_token=issued.token,
                emit_event=emit,
                locale=locale,
                permissions=permissions,
                target=request.target,
                runtime=runtime,
                permission_mode=request.permission_mode,
                include_third_party_mcp=request.include_third_party_mcp,
                on_running=running,
            )
            key = (parent_id, task_id)
            self._live[key] = live
            live.task = asyncio.create_task(
                self._run_child(self._runner, spec, live, request.timeout_seconds), name=f"delegate-{task_id}"
            )
            live.task.add_done_callback(lambda _: self._live.pop(key, None))

        if request.mode == "wait":
            try:
                await asyncio.shield(live.task)
            except asyncio.CancelledError:
                if result.work_state == "working":
                    self._cancel(live, "interrupted")
                raise
            if live.problem:
                return ToolOutcome(problem=live.problem)
        return ToolOutcome(value=result.model_copy())

    async def _run_child(
        self, runner: DelegatedSessionRunner, spec: DelegatedSessionSpec, live: _LiveTask, timeout_seconds: float | None
    ) -> None:
        result = live.result
        result.status = "starting"
        result.started_at = utc_now_iso()
        timeout = (timeout_seconds or DEFAULT_WAIT_TIMEOUT_SECONDS) if result.mode == "wait" else None
        deadline = asyncio.timeout(timeout)
        try:
            if live.cancellation:
                raise asyncio.CancelledError
            async with deadline:
                outcome = await runner.run_delegated_session(spec)
        except asyncio.CancelledError:
            outcome = DelegatedExecutionOutcome(live.cancellation or "interrupted", live.partial_summary)
        except Exception as exc:
            if isinstance(exc, TimeoutError) and timeout is not None and deadline.expired():
                live.problem = ToolProblem(
                    "delegated_task_timeout",
                    f"托管子任务等待超过 {timeout:g} 秒仍未完成；长任务请改用 mode='async'",
                    action="use_async_mode",
                    params={
                        "delegated_session_id": result.task_id,
                        "timeout_seconds": timeout,
                        "partial_summary": live.partial_summary,
                    },
                )
                outcome = DelegatedExecutionOutcome("failed", live.partial_summary, live.problem.code)
            elif isinstance(exc, InvalidAgentSelectionError):
                live.problem = ToolProblem("invalid_request", redact_diagnostic_text(str(exc)))
                outcome = DelegatedExecutionOutcome("failed", live.problem.detail, live.problem.code)
            else:
                outcome = _runner_failure_outcome(exc)
                logger.error(
                    "%s委派子任务执行失败 delegated_session_id=%s error=%s",
                    "同步" if result.mode == "wait" else "异步",
                    result.task_id,
                    outcome.error,
                )
        finally:
            self._token_registry.revoke_session(result.task_id)

        result.status = live.cancellation or outcome.status
        result.completed_at = utc_now_iso()
        result.summary, result.error = outcome.summary, outcome.error
        self._recent[spec.parent_session_id, result.task_id] = result
        if len(self._recent) > 256:
            self._recent.popitem(last=False)
        target = {"target_engine_kind": result.engine_kind, "target_model": result.model, "title": result.title}
        entry = {
            "type": ENTRY_TYPE_SYSTEM,
            "subtype": ENTRY_SUBTYPE_SUBAGENT_OUTCOME,
            "tool_use_id": spec.parent_tool_call_id,
            "delegated_session_id": result.task_id,
            "role": spec.role,
            "task_status": result.status,
            "summary": result.summary,
            "description": spec.title or spec.role,
            "uuid": f"subagent-outcome-{spec.parent_tool_call_id or result.task_id}",
            "timestamp": result.completed_at,
            **target,
        }
        if live.problem and live.problem.code == "delegated_task_timeout":
            entry.update(task_status="timeout", timeout_seconds=timeout)
        await self._record_subtimeline_entry(spec.parent_session_id, entry)
        payload = {
            "kind": "delegated_task",
            "operation": f"{DELEGATE_TASK_TOOL_NAME}:{spec.role}",
            "ok": result.status == "completed",
            **result.model_dump(exclude_computed_fields=True, exclude={"model", "engine_kind", "delivery_id"}),
            "delegated_session_id": result.task_id,
            **target,
        }
        if result.status in ("cancelled", "interrupted") or result.mode == "wait":
            reason = (
                f"delegated_task_{result.status}"
                if result.status in ("cancelled", "interrupted")
                else "synchronous_result"
            )
            await self._suppress_delivery(result.delivery_id, reason=reason, terminal_payload=payload)
            return
        await self._deliver(result.delivery_id, payload)

    async def _suppress_delivery(
        self,
        delivery_id: str,
        *,
        reason: str,
        terminal_payload: dict[str, Any],
    ) -> None:
        delay = 0.05
        for attempt in range(3):
            try:
                async with self._session_factory() as db:
                    await WakeupDeliveryRepository(db).mark_suppressed(
                        delivery_id,
                        reason=reason,
                        terminal_payload=terminal_payload,
                    )
                return
            except Exception:
                if attempt == 2:
                    logger.exception("委派子任务终态抑制落库失败，保留已得结果 delivery_id=%s", delivery_id)
                    return
                await asyncio.sleep(delay)
                delay *= 2

    async def _deliver(self, delivery_id: str, terminal_payload: dict[str, Any]) -> None:
        delay = 0.05
        attempts = 0
        while True:
            try:
                if self._wakeup_coordinator is not None:
                    await self._wakeup_coordinator.on_delegated_task_terminal(delivery_id, terminal_payload)
                else:
                    async with self._session_factory() as db:
                        await WakeupDeliveryRepository(db).save_terminal_payload(delivery_id, terminal_payload)
                return
            except Exception:
                attempts += 1
                if attempts == 3:
                    logger.exception("异步委派子任务终态落库或唤醒失败，将退避重试 delivery_id=%s", delivery_id)
            if attempts >= 3 and self._wakeup_coordinator is not None:
                try:
                    async with self._session_factory() as db:
                        await WakeupDeliveryRepository(db).save_terminal_payload(delivery_id, terminal_payload)
                    return
                except Exception:
                    logger.warning("异步委派子任务兜底落库失败，将重试 delivery_id=%s", delivery_id)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)

    async def _record_subtimeline_entry(self, parent_session_id: str, entry: dict[str, Any]) -> None:
        if self._event_log_store is None:
            return
        try:
            appended = await self._event_log_store.append(parent_session_id, [entry])
            if appended and self._on_subtimeline_entry is not None:
                self._on_subtimeline_entry(parent_session_id, appended[0])
        except Exception:
            logger.debug("记录子时间线条目失败 session_id=%s", parent_session_id, exc_info=True)


def delegate_task_summary(result: DelegateTaskResult) -> str:
    if result.work_state == "working":
        return f"已受理子会话 {result.task_id}，状态 {result.status}。{result.next or ''}"
    return f"子会话 {result.task_id}（{result.status}）：{result.summary or ''}"
