"""High-value FakeEngineDriver test seam implementing ``AgentEngineDriver`` in-process."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from lib.agent.permissions import PermissionMode, resolve_effective_permission_mode
from server.agent_runtime.driver import (
    AccountLimitWindow,
    ApprovalRequest,
    ApprovalResolution,
    EngineAuthProbe,
    EngineCapabilities,
    EngineConnectionError,
    EngineInputNotSentError,
    EngineSessionSpec,
    InputReceipt,
    OAuthLoginStart,
)
from server.agent_runtime.message_serialization import utc_now_iso


@dataclass
class FakeTurnContext:
    """Context handed to a custom ``FakeEngineDriver`` turn handler."""

    handle: FakeEngineSessionHandle
    spec: EngineSessionSpec
    content: str | list[dict[str, Any]]
    message_uuid: str
    priority: Literal["now"] | None

    def emit(self, frame: dict[str, Any]) -> None:
        self.handle.push_event(frame)

    async def ask_question(self, payload: dict[str, Any]) -> dict[str, str]:
        if self.spec.on_question is None:
            raise RuntimeError("on_question callback not wired")
        return await self.spec.on_question(payload)

    async def request_approval(self, request: ApprovalRequest) -> ApprovalResolution:
        if self.spec.on_approval is None:
            raise RuntimeError("on_approval callback not wired")
        return await self.spec.on_approval(request)


TurnHandler = Callable[[FakeTurnContext], Awaitable[None]]


class FakeEngineSessionHandle:
    """Deterministic in-process ``EngineSessionHandle`` for top-level runtime/HTTP/SSE tests."""

    def __init__(self, *, driver: FakeEngineDriver, spec: EngineSessionSpec) -> None:
        self._driver = driver
        self.spec = spec
        self._effective_permission_mode: PermissionMode = resolve_effective_permission_mode(
            spec.permission_mode,
            engine_kind=driver.engine_kind,
            supported_modes=driver.capabilities.supported_permission_modes,
            enforces_approval_required=driver.capabilities.enforces_approval_required,
        )
        self._engine_thread_id: str | None = spec.resume_thread_id or f"fake-thread-{uuid.uuid4().hex[:8]}"
        self._account_ref: str | None = driver.current_account_ref
        self._events: asyncio.Queue[dict[str, Any] | BaseException | None] = asyncio.Queue()
        self._closed = False
        self.sent_messages: list[dict[str, Any]] = []
        self.interrupted = False
        self.active_model = spec.model
        self.active_permission_mode = self._effective_permission_mode
        self._waiting: dict[str, asyncio.Task[None] | None] = {}
        self._started: set[str] = set()
        self._cancelled: set[str] = set()
        self._turn_tasks: set[asyncio.Task[None]] = set()

    @property
    def engine_thread_id(self) -> str | None:
        return self._engine_thread_id

    @property
    def account_ref(self) -> str | None:
        return self._account_ref

    @property
    def capabilities(self) -> EngineCapabilities:
        return self._driver.capabilities

    def push_event(self, frame: dict[str, Any]) -> None:
        if not self._closed:
            self._events.put_nowait(frame)

    def end_event_stream(self) -> None:
        self._events.put_nowait(None)

    async def start(self) -> None:
        if self._driver.before_start is not None:
            await self._driver.before_start(self)
        if self._driver.fail_next_start is not None:
            exc = self._driver.fail_next_start
            self._driver.fail_next_start = None
            raise exc
        self._driver.opened_specs.append(self.spec)
        self._driver.handles.append(self)

    async def send_message(
        self,
        content: str | list[dict[str, Any]],
        *,
        message_uuid: str,
        priority: Literal["now"] | None = None,
    ) -> InputReceipt:
        if self._closed:
            raise EngineInputNotSentError("Fake engine is closed")
        if self._driver.fail_next_send is not None:
            exc = self._driver.fail_next_send
            self._driver.fail_next_send = None
            if isinstance(exc, Exception):
                raise EngineInputNotSentError(str(exc)) from exc
            raise exc
        self.sent_messages.append({"content": content, "message_uuid": message_uuid, "priority": priority})
        accepted = self._driver.accept_inputs
        receipt = InputReceipt(
            message_uuid=message_uuid,
            accepted_by_engine=accepted,
            queued=not accepted,
        )
        if not accepted:
            self._waiting[message_uuid] = None
            return receipt

        ctx = FakeTurnContext(
            handle=self,
            spec=self.spec,
            content=content,
            message_uuid=message_uuid,
            priority=priority,
        )
        handler = self._driver.turn_handler or self._default_turn_handler
        task = asyncio.create_task(self._run_turn(handler, ctx))
        self._waiting[message_uuid] = task
        self._turn_tasks.add(task)
        task.add_done_callback(self._turn_tasks.discard)
        return receipt

    async def _run_turn(self, handler: TurnHandler, ctx: FakeTurnContext) -> None:
        self._waiting.pop(ctx.message_uuid, None)
        self._started.add(ctx.message_uuid)
        try:
            await handler(ctx)
        except asyncio.CancelledError:
            self.push_event(
                {
                    "type": "result",
                    "subtype": "interrupted",
                    "session_status": "interrupted",
                    "is_error": False,
                    "session_id": self._engine_thread_id,
                    "timestamp": utc_now_iso(),
                }
            )
            self.push_event(
                {
                    "type": "system",
                    "subtype": "session_state_changed",
                    "state": "idle",
                }
            )
        except Exception as exc:
            self.push_event(
                {
                    "type": "result",
                    "subtype": "error_during_execution",
                    "is_error": True,
                    "result": str(exc),
                    "session_id": self._engine_thread_id,
                    "timestamp": utc_now_iso(),
                }
            )
            self.push_event(
                {
                    "type": "system",
                    "subtype": "session_state_changed",
                    "state": "idle",
                }
            )

    async def _default_turn_handler(self, ctx: FakeTurnContext) -> None:
        self.push_event({"type": "system", "subtype": "session_state_changed", "state": "running"})
        self.push_event(
            {
                "type": "command_lifecycle",
                "command_uuid": ctx.message_uuid,
                "state": "started",
            }
        )
        self.push_event(
            {
                "type": "user",
                "uuid": ctx.message_uuid,
                "content": ctx.content,
                "timestamp": utc_now_iso(),
            }
        )
        model_name = self.active_model or self._driver.default_model
        reply_text = self._driver.default_reply
        if isinstance(ctx.content, str) and not reply_text:
            reply_text = f"echo: {ctx.content}"
        msg_id = f"msg-{uuid.uuid4().hex[:8]}"
        self.push_event(
            {
                "type": "assistant",
                "message_id": msg_id,
                "model": model_name,
                "content": [{"type": "text", "text": reply_text}],
                "usage": {
                    "input_tokens": self._driver.default_input_tokens,
                    "output_tokens": self._driver.default_output_tokens,
                },
                "uuid": f"asst-{uuid.uuid4().hex[:8]}",
                "timestamp": utc_now_iso(),
            }
        )
        self.push_event(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": reply_text,
                "session_id": self._engine_thread_id,
                "model_usage": {
                    model_name: {
                        "inputTokens": self._driver.default_input_tokens,
                        "outputTokens": self._driver.default_output_tokens,
                        "contextWindow": 200_000,
                    }
                },
                "timestamp": utc_now_iso(),
            }
        )
        self.push_event({"type": "system", "subtype": "session_state_changed", "state": "idle"})

    async def cancel_queued_message(self, message_uuid: str) -> bool:
        if message_uuid not in self._waiting:
            return False
        if self._driver.before_cancel_queued is not None:
            await self._driver.before_cancel_queued(self, message_uuid)
        if message_uuid in self._started or message_uuid in self._cancelled:
            return False
        self._cancelled.add(message_uuid)
        task = self._waiting.pop(message_uuid, None)
        if task is not None:
            task.cancel()
        return True

    async def interrupt(self) -> None:
        self.interrupted = True
        for task in list(self._turn_tasks):
            if not task.done():
                task.cancel()

    async def set_model(self, model: str | None) -> None:
        if self._driver.fail_next_set_model is not None:
            exc = self._driver.fail_next_set_model
            self._driver.fail_next_set_model = None
            raise exc
        self.active_model = model

    async def set_permission_mode(self, mode: PermissionMode) -> None:
        effective = resolve_effective_permission_mode(
            mode,
            engine_kind=self._driver.engine_kind,
            supported_modes=self._driver.capabilities.supported_permission_modes,
            enforces_approval_required=self._driver.capabilities.enforces_approval_required,
        )
        self.active_permission_mode = effective

    async def get_context_usage(self) -> dict[str, Any] | None:
        if self._driver.context_usage is not None:
            return await self._driver.context_usage()
        return {
            "model": self.active_model or self._driver.default_model,
            "totalTokens": self._driver.default_input_tokens,
            "maxTokens": 200_000,
            "percentage": round(self._driver.default_input_tokens / 200_000 * 100.0, 2),
        }

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        while True:
            item = await self._events.get()
            if item is None:
                return
            if isinstance(item, BaseException):
                raise item
            yield item

    async def close(self, *, interrupt_first: bool = False) -> None:
        if self._closed:
            return
        self._closed = True
        if interrupt_first:
            await self.interrupt()
        for task in list(self._turn_tasks):
            if not task.done():
                task.cancel()
        if self._turn_tasks:
            await asyncio.gather(*self._turn_tasks, return_exceptions=True)
        self._turn_tasks.clear()
        self._waiting.clear()
        self.end_event_stream()


@dataclass
class FakeEngineDriver:
    """Controllable in-process ``AgentEngineDriver`` for high-value runtime/HTTP/SSE tests."""

    engine_kind: str = "claude_code"
    capabilities: EngineCapabilities = field(
        default_factory=lambda: EngineCapabilities(
            engine_kind="claude_code",
            supported_permission_modes=["approval-required", "auto-accept-edits", "auto", "full-access"],
            enforces_approval_required=True,
            supports_account_limits=True,
        )
    )
    current_account_ref: str | None = "claude.ai:org-test:acct1"
    current_account_label: str | None = "creator@example.com"
    current_plan_tier: str | None = "pro"
    logged_in: bool = True
    default_model: str = "claude-sonnet-4-6"
    default_reply: str = "Fake agent completed the request."
    default_input_tokens: int = 1000
    default_output_tokens: int = 250
    accept_inputs: bool = True
    turn_handler: TurnHandler | None = None
    context_usage: Callable[[], Awaitable[dict[str, Any] | None]] | None = None
    before_start: Callable[[FakeEngineSessionHandle], Awaitable[None]] | None = None
    before_cancel_queued: Callable[[FakeEngineSessionHandle, str], Awaitable[None]] | None = None
    fail_next_start: BaseException | None = None
    fail_next_send: BaseException | None = None
    fail_next_set_model: BaseException | None = None
    limits: list[AccountLimitWindow] = field(
        default_factory=lambda: [
            AccountLimitWindow(
                window_id="5h",
                label="5-hour window",
                utilization_percent=24.5,
                resets_at="2026-12-07T08:00:00Z",
                status="ok",
            )
        ]
    )
    opened_specs: list[EngineSessionSpec] = field(default_factory=list)
    handles: list[FakeEngineSessionHandle] = field(default_factory=list)

    async def open_session(self, spec: EngineSessionSpec) -> FakeEngineSessionHandle:
        return FakeEngineSessionHandle(driver=self, spec=spec)

    async def probe_auth(
        self,
        *,
        cli_path: str | None = None,
        state_dir: str | None = None,
    ) -> EngineAuthProbe:
        return EngineAuthProbe(
            engine_kind=self.engine_kind,
            cli_installed=True,
            cli_path=cli_path or "/fake/bin/claude",
            cli_version="2.1.337-fake",
            logged_in=self.logged_in,
            auth_method="claude.ai" if self.logged_in else None,
            account_ref=self.current_account_ref if self.logged_in else None,
            account_label=self.current_account_label if self.logged_in else None,
            plan_tier=self.current_plan_tier if self.logged_in else None,
            state_dir=state_dir,
            limits=list(self.limits),
        )

    async def start_oauth_login(
        self,
        *,
        mode: Literal["browser", "remote_callback"] = "browser",
        cli_path: str | None = None,
        state_dir: str | None = None,
    ) -> OAuthLoginStart:
        return OAuthLoginStart(
            login_id="fake-oauth-1",
            engine_kind=self.engine_kind,
            mode=mode,
            status="pending" if mode == "remote_callback" else "completed",
            authorize_url="https://claude.ai/oauth/authorize?client_id=fake",
            account_ref=self.current_account_ref,
            account_label=self.current_account_label,
            plan_tier=self.current_plan_tier,
        )

    async def poll_oauth_login(self, login_id: str) -> OAuthLoginStart:
        return OAuthLoginStart(
            login_id=login_id,
            engine_kind=self.engine_kind,
            mode="browser",
            status="completed",
            account_ref=self.current_account_ref,
            account_label=self.current_account_label,
            plan_tier=self.current_plan_tier,
        )

    async def complete_oauth_callback(
        self,
        login_id: str,
        *,
        callback_url: str | None = None,
        code: str | None = None,
    ) -> OAuthLoginStart:
        if not callback_url and not code:
            raise EngineConnectionError("callback_url or code required")
        return OAuthLoginStart(
            login_id=login_id,
            engine_kind=self.engine_kind,
            mode="remote_callback",
            status="completed",
            account_ref=self.current_account_ref,
            account_label=self.current_account_label,
            plan_tier=self.current_plan_tier,
        )

    async def get_account_limits(
        self,
        *,
        account_ref: str | None = None,
        cli_path: str | None = None,
        state_dir: str | None = None,
    ) -> list[AccountLimitWindow]:
        if account_ref and account_ref != self.current_account_ref:
            return []
        return [w.model_copy(update={"account_ref": self.current_account_ref}) for w in self.limits]


__all__ = ["FakeEngineDriver", "FakeEngineSessionHandle", "FakeTurnContext", "TurnHandler"]
