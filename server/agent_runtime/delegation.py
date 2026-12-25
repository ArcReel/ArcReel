"""Single-layer managed orchestration (``delegate_task``) for embedded sessions.

Main sessions (``role="main"``, ``parent_session_id=None``) may delegate bounded subtasks to a
single-layer child session:

- ``role="general"``: server issues a revocable loopback MCP token with session-allowed tools
  minus ``delegate_task`` for long source reading, multi-episode preparation, and concise summary.

Child sessions are physically barred from invoking ``delegate_task`` (both omitted from
``tools/list`` and rejected on direct call). ``mode="async"`` reuses the persistent
``agent_wakeup_deliveries`` state machine; ``mode="wait"`` awaits short tasks directly.
Sub-timeline events reuse the existing ``parent_tool_use_id`` + ``subagent_outcome`` convention.
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from lib.db import safe_session_factory
from lib.db.base import dt_to_iso, utc_now
from lib.db.repositories.wakeup_delivery_repo import WakeupDeliveryRepository
from lib.i18n import DEFAULT_LOCALE
from lib.infra.logging_utils import redact_diagnostic_text
from server.agent_runtime.authorization import DELEGATE_TASK_RISK as DELEGATE_TASK_RISK
from server.agent_runtime.authorization import DELEGATE_TASK_TOOL_NAME as DELEGATE_TASK_TOOL_NAME
from server.agent_runtime.authorization import SessionPermissions
from server.agent_runtime.event_log import (
    ENTRY_SUBTYPE_SUBAGENT_OUTCOME,
    ENTRY_TYPE_ASSISTANT,
    ENTRY_TYPE_SYSTEM,
    EventLogStore,
)
from server.agent_runtime.session_models import content_text
from server.agent_runtime.wakeup_delivery import WakeupDeliveryCoordinator
from server.services.runtime import CallerContext, ProjectScope, ToolOutcome, ToolProblem

logger = logging.getLogger(__name__)

DEFAULT_WAIT_TIMEOUT_SECONDS = 60.0
MAX_WAIT_TIMEOUT_SECONDS = 300.0
_PARTIAL_SUMMARY_CHARS = 2000

DelegatedRole = Literal["general"]
DelegatedMode = Literal["async", "wait"]


class DelegateTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    role: DelegatedRole = "general"
    task: str = Field(min_length=1, max_length=20000)
    mode: DelegatedMode = "async"
    title: str | None = Field(default=None, min_length=1, max_length=200)
    timeout_seconds: float | None = Field(default=None, gt=0, le=MAX_WAIT_TIMEOUT_SECONDS)

    @model_validator(mode="after")
    def _validate_mode_options(self) -> DelegateTaskRequest:
        if self.mode == "async" and self.timeout_seconds is not None:
            raise ValueError("mode='async' 不接受 timeout_seconds 参数")
        return self


class DelegateTaskAccepted(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    delegated_session_id: str
    role: DelegatedRole
    mode: Literal["async"] = "async"
    status: Literal["running"] = "running"
    delivery_id: str
    title: str | None = None


class DelegateTaskCompleted(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    delegated_session_id: str
    role: DelegatedRole
    mode: Literal["wait"] = "wait"
    status: Literal["completed", "failed"]
    summary: str
    error: str | None = None
    title: str | None = None


type DelegateTaskResult = DelegateTaskAccepted | DelegateTaskCompleted


@dataclass(frozen=True, slots=True)
class DelegatedExecutionOutcome:
    """Result returned by a :class:`DelegatedSessionRunner`."""

    status: Literal["completed", "failed"]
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


def _runner_failure_outcome(exc: Exception) -> DelegatedExecutionOutcome:
    """执行器异常会进入日志、工具响应、事件日志与投递表：只保留脱敏后的单行摘要，不带堆栈。"""
    detail = redact_diagnostic_text(f"{type(exc).__name__}: {exc}")
    return DelegatedExecutionOutcome(status="failed", summary=detail, error=detail)


class DelegatedSessionRunner(Protocol):
    """Engine-agnostic executor for a single delegated child session."""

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
        self._tasks: set[asyncio.Task[Any]] = set()

    def set_runner(self, runner: DelegatedSessionRunner | None) -> None:
        self._runner = runner

    def set_wakeup_coordinator(self, coordinator: WakeupDeliveryCoordinator | None) -> None:
        self._wakeup_coordinator = coordinator

    async def drain(self) -> None:
        while self._tasks:
            pending = list(self._tasks)
            await asyncio.gather(*pending, return_exceptions=True)

    async def stop(self) -> None:
        pending = list(self._tasks)
        for task in pending:
            if not task.done():
                task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._tasks.clear()

    async def delegate(
        self,
        request: DelegateTaskRequest,
        *,
        scope: ProjectScope,
        caller: CallerContext,
        parent_permissions: SessionPermissions | None = None,
        locale: str = DEFAULT_LOCALE,
        engine_kind: str = "unknown",
    ) -> ToolOutcome[DelegateTaskResult]:
        if caller.parent_session_id is not None or caller.role != "main":
            return ToolOutcome(
                problem=ToolProblem(
                    "nested_delegation_forbidden",
                    "子会话禁止再次调用 delegate_task（仅支持单层托管编排）",
                    action="complete_current_task",
                )
            )
        if not caller.session_id:
            return ToolOutcome(
                problem=ToolProblem(
                    "session_context_required",
                    "delegate_task 仅可在会话级回环 MCP 上下文中调用",
                )
            )
        runner = self._runner
        if runner is None:
            return ToolOutcome(
                problem=ToolProblem(
                    "delegated_runner_unavailable",
                    "当前运行时未注册子会话执行器，暂无法委派子任务",
                )
            )

        parent_session_id = caller.session_id
        parent_tool_call_id = caller.tool_call_id or f"delegate-{uuid.uuid4().hex[:12]}"
        delegated_session_id = f"sub-{uuid.uuid4().hex}"
        permissions = SessionPermissions(
            ready=False,
            mode=parent_permissions.mode if parent_permissions else "approval-required",
            prompt=parent_permissions.prompt if parent_permissions else None,
            parent_tool_use_id=parent_tool_call_id,
            parent=parent_permissions,
        )
        issued = self._token_registry.issue(
            permissions=permissions,
            session_id=delegated_session_id,
            project_name=scope.project_name,
            data_root=scope.data_root,
            user_id=caller.user_id,
            role=request.role,
            locale=locale,
            parent_session_id=parent_session_id,
            parent_tool_call_id=parent_tool_call_id,
            engine_kind=engine_kind,
        )

        partial_summary = ""

        async def _emit_sub_event(entry: dict[str, Any]) -> None:
            nonlocal partial_summary
            if request.mode == "wait" and entry.get("type") == ENTRY_TYPE_ASSISTANT:
                message = entry.get("message") or entry
                text = content_text(message.get("content") or []).strip()
                if text:
                    partial_summary = f"{partial_summary}\n{text}".lstrip()[-_PARTIAL_SUMMARY_CHARS:]
            tagged = {**entry, "parent_tool_use_id": parent_tool_call_id, "delegated_session_id": delegated_session_id}
            await self._record_subtimeline_entry(parent_session_id, tagged)

        spec = DelegatedSessionSpec(
            delegated_session_id=delegated_session_id,
            parent_session_id=parent_session_id,
            parent_tool_call_id=parent_tool_call_id,
            project_name=scope.project_name,
            data_root=scope.data_root,
            user_id=caller.user_id,
            role=request.role,
            task=request.task,
            title=request.title,
            mcp_url=self._mcp_url_provider(),
            mcp_bearer_token=issued.token,
            emit_event=_emit_sub_event,
            locale=locale,
            permissions=permissions,
        )

        if request.mode == "wait":
            timeout = request.timeout_seconds or DEFAULT_WAIT_TIMEOUT_SECONDS
            try:
                async with asyncio.timeout(timeout):
                    outcome = await runner.run_delegated_session(spec)
            except TimeoutError:
                await self._record_outcome_entry(
                    parent_session_id=parent_session_id,
                    parent_tool_call_id=parent_tool_call_id,
                    spec=spec,
                    status="timeout",
                    summary=partial_summary,
                    timeout_seconds=timeout,
                )
                return ToolOutcome(
                    problem=ToolProblem(
                        "delegated_task_timeout",
                        f"托管子任务等待超过 {timeout:g} 秒仍未完成；长任务请改用 mode='async'",
                        action="use_async_mode",
                        params={
                            "delegated_session_id": delegated_session_id,
                            "timeout_seconds": timeout,
                            "partial_summary": partial_summary,
                        },
                    )
                )
            except Exception as exc:
                outcome = _runner_failure_outcome(exc)
                logger.error(
                    "同步委派子任务执行失败 delegated_session_id=%s error=%s", delegated_session_id, outcome.error
                )
            finally:
                self._token_registry.revoke(issued.token)
                self._token_registry.revoke_session(delegated_session_id)

            await self._record_outcome_entry(
                parent_session_id=parent_session_id,
                parent_tool_call_id=parent_tool_call_id,
                spec=spec,
                status=outcome.status,
                summary=outcome.summary,
            )
            return ToolOutcome(
                value=DelegateTaskCompleted(
                    delegated_session_id=delegated_session_id,
                    role=request.role,
                    status=outcome.status,
                    summary=outcome.summary,
                    error=outcome.error,
                    title=request.title,
                )
            )

        try:
            async with self._session_factory() as db:
                delivery = await WakeupDeliveryRepository(db).create(
                    origin_session_id=parent_session_id,
                    project_name=scope.project_name,
                    operation=f"{DELEGATE_TASK_TOOL_NAME}:{request.role}",
                    source_kind="delegated_task",
                    tool_call_id=parent_tool_call_id,
                    delegated_session_id=delegated_session_id,
                    user_id=caller.user_id,
                )
        except Exception:
            self._token_registry.revoke(issued.token)
            self._token_registry.revoke_session(delegated_session_id)
            raise

        bg_task = asyncio.create_task(
            self._run_async_child(runner, spec, delivery.delivery_id, issued.token),
            name=f"delegate-{delegated_session_id}",
        )
        self._tasks.add(bg_task)
        bg_task.add_done_callback(self._tasks.discard)

        return ToolOutcome(
            value=DelegateTaskAccepted(
                delegated_session_id=delegated_session_id,
                role=request.role,
                delivery_id=delivery.delivery_id,
                title=request.title,
            )
        )

    async def _run_async_child(
        self,
        runner: DelegatedSessionRunner,
        spec: DelegatedSessionSpec,
        delivery_id: str,
        token: str,
    ) -> None:
        try:
            outcome = await runner.run_delegated_session(spec)
        except asyncio.CancelledError:
            self._token_registry.revoke(token)
            self._token_registry.revoke_session(spec.delegated_session_id)
            raise
        except Exception as exc:
            outcome = _runner_failure_outcome(exc)
            logger.error(
                "异步委派子任务执行失败 delegated_session_id=%s error=%s", spec.delegated_session_id, outcome.error
            )
        finally:
            self._token_registry.revoke(token)
            self._token_registry.revoke_session(spec.delegated_session_id)

        await self._record_outcome_entry(
            parent_session_id=spec.parent_session_id,
            parent_tool_call_id=spec.parent_tool_call_id,
            spec=spec,
            status=outcome.status,
            summary=outcome.summary,
        )
        terminal_payload: dict[str, Any] = {
            "kind": "delegated_task",
            "operation": f"{DELEGATE_TASK_TOOL_NAME}:{spec.role}",
            "delegated_session_id": spec.delegated_session_id,
            "role": spec.role,
            "ok": outcome.status == "completed",
            "status": outcome.status,
            "summary": outcome.summary,
            "error": outcome.error,
            "title": spec.title,
        }
        # Keep recovery in the tracked child so stop() can cancel it during a prolonged outage.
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

    async def _record_outcome_entry(
        self,
        *,
        parent_session_id: str,
        parent_tool_call_id: str | None,
        spec: DelegatedSessionSpec,
        status: Literal["completed", "failed", "timeout"],
        summary: str,
        timeout_seconds: float | None = None,
    ) -> None:
        entry: dict[str, Any] = {
            "type": ENTRY_TYPE_SYSTEM,
            "subtype": ENTRY_SUBTYPE_SUBAGENT_OUTCOME,
            "tool_use_id": parent_tool_call_id,
            "delegated_session_id": spec.delegated_session_id,
            "role": spec.role,
            "task_status": status,
            "summary": summary,
            "description": spec.title or spec.role,
            "uuid": f"subagent-outcome-{parent_tool_call_id or spec.delegated_session_id}",
            "timestamp": dt_to_iso(utc_now()),
        }
        if timeout_seconds is not None:
            entry["timeout_seconds"] = timeout_seconds
        await self._record_subtimeline_entry(parent_session_id, entry)


def delegate_task_summary(result: DelegateTaskResult) -> str:
    if isinstance(result, DelegateTaskAccepted):
        return (
            f"已启动 {result.role} 子会话 {result.delegated_session_id}（async），"
            f"完成后将经 wakeup_delivery({result.delivery_id}) 自动唤醒主会话。"
        )
    prefix = "已完成" if result.status == "completed" else "失败"
    return f"{result.role} 子会话 {result.delegated_session_id} {prefix}：{result.summary}"


__all__ = [
    "DEFAULT_WAIT_TIMEOUT_SECONDS",
    "DELEGATE_TASK_RISK",
    "DELEGATE_TASK_TOOL_NAME",
    "MAX_WAIT_TIMEOUT_SECONDS",
    "DelegateTaskAccepted",
    "DelegateTaskCompleted",
    "DelegateTaskRequest",
    "DelegateTaskResult",
    "DelegatedExecutionOutcome",
    "DelegatedMode",
    "DelegatedRole",
    "DelegatedSessionRunner",
    "DelegatedSessionSpec",
    "DelegatedTaskOrchestrator",
    "SessionTokenIssuer",
    "delegate_task_summary",
]
