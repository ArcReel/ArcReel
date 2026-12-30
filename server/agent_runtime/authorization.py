"""One approval owner for an embedded engine, its loopback token and delegated sessions."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, cast
from uuid import uuid4

from lib.agent.permissions import (
    DEFAULT_PERMISSION_MODE,
    PERMISSION_MODES,
    SESSION_ALLOWABLE_CATEGORIES,
    ApprovalCategory,
    PermissionMode,
)
from server.agent_runtime.driver import ApprovalRequest, ApprovalResolution, EngineCapabilities
from server.agent_runtime.message_serialization import utc_now_iso
from server.agent_toolset.declaration import ToolRisk
from server.agent_toolset.toolset import tool_risk
from server.services.media.generation import generation_request_for_tool

DELEGATE_TASK_TOOL_NAME = "delegate_task"
DELEGATE_TASK_RISK = ToolRisk.READ_ONLY
ORCHESTRATION_RISKS = {
    DELEGATE_TASK_TOOL_NAME: DELEGATE_TASK_RISK,
    "orchestrator_capabilities": ToolRisk.READ_ONLY,
    "task_status": ToolRisk.READ_ONLY,
    "task_cancel": ToolRisk.EDIT,
}


def _risk(name: str, arguments: dict[str, Any]) -> ToolRisk | None:
    return ORCHESTRATION_RISKS.get(name) or tool_risk(name, arguments)


@dataclass
class SessionPermissions:
    mode: PermissionMode = DEFAULT_PERMISSION_MODE
    prompt: Callable[[ApprovalRequest], Awaitable[ApprovalResolution]] | None = None
    native_auto: bool = False
    fallback_reason: str | None = None
    parent: SessionPermissions | None = None
    parent_tool_use_id: str | None = None
    children: set[str] = field(default_factory=set)
    _child_prompts: set[asyncio.Future[ApprovalResolution]] = field(default_factory=set, init=False)
    closed: bool = False
    ready: bool = True
    active_input_command: str | None = None
    approvals_denied: int = 0

    def activate(self, requested: PermissionMode, caps: EngineCapabilities) -> None:
        self.mode = caps.resolve_permission_mode(requested)
        self.ready = True
        self.fallback_reason = caps.fallback_reason(requested, self.mode)
        self.native_auto = self.mode == "auto" and caps.native_auto

    def close(self, session_id: str) -> None:
        self.closed = True
        if self.parent:
            self.parent.children.discard(session_id)
            for task in self._child_prompts:
                task.cancel()

    @property
    def unavailable(self) -> bool:
        return self.closed or bool(self.parent and self.parent.closed)

    async def _ask(self, request: ApprovalRequest) -> ApprovalResolution:
        if self.prompt is None or self.unavailable:
            return ApprovalResolution(decision="deny")
        if request.category == "generate" and request.estimate_request is None:
            name = request.tool_name.removeprefix("mcp__arcreel__").removeprefix("mcp_arcreel_")
            estimate = generation_request_for_tool(name, request.tool_input)
            if estimate is not None:
                request = request.model_copy(
                    update={
                        "estimate_request": estimate.submission_arguments()
                        | {"scope": estimate.scope, "action": estimate.action, "force": estimate.force}
                    }
                )
        if self.parent:
            request = request.model_copy(
                update={"delegated_session_id": request.session_id, "parent_tool_use_id": self.parent_tool_use_id}
            )
            # A loopback request may outlive the child process (timeout or crash).
            task = asyncio.ensure_future(self.prompt(request))
            self._child_prompts.add(task)
            try:
                resolution = await task
            finally:
                self._child_prompts.discard(task)
        else:
            resolution = await self.prompt(request)
        if self.unavailable or (
            resolution.decision == "allow_session" and request.category not in SESSION_ALLOWABLE_CATEGORIES
        ):
            return ApprovalResolution(decision="deny")
        if resolution.decision == "deny":
            self.approvals_denied += 1
        return resolution

    async def engine_approval(self, request: ApprovalRequest) -> ApprovalResolution:
        # Engine callbacks are optional, can omit arguments and may precede tools/call.
        # Static modes decide only at the loopback boundary, from the actual request.
        if self.unavailable:
            return ApprovalResolution(decision="deny")
        for prefix in ("mcp__arcreel__", "mcp_arcreel_"):
            if request.tool_name.startswith(prefix):
                risk = _risk(request.tool_name[len(prefix) :], request.tool_input)
                if risk is not None:
                    if not self.native_auto:
                        return ApprovalResolution(decision="allow_once")
                    request = request.model_copy(update={"category": risk.value})
                break
        return await self._ask(request)

    async def authorize(
        self, session_id: str, tool_call_id: str, name: str, arguments: dict[str, Any], risk: ToolRisk
    ) -> str | None:
        """Return a denial before constructing services, writing, or calling any upstream."""
        if self.unavailable or (not self.ready and risk is not ToolRisk.READ_ONLY):
            return "Session or tool unavailable"
        mode = self.mode
        if self.parent and PERMISSION_MODES.index(self.parent.mode) < PERMISSION_MODES.index(mode):
            mode = self.parent.mode
        if (self.native_auto and mode == "auto") or mode == "full-access" or risk is ToolRisk.READ_ONLY:
            return None
        if mode == "auto" and risk is not ToolRisk.DESTRUCTIVE:
            return None
        if mode == "auto-accept-edits" and risk is ToolRisk.EDIT:
            return None
        answer = await self._ask(
            ApprovalRequest(
                loopback=True,
                approval_id=f"apr-{uuid4().hex[:12]}",
                session_id=session_id,
                tool_use_id=tool_call_id,
                category=cast(ApprovalCategory, risk.value),
                tool_name=f"mcp__arcreel__{name}",
                tool_input=arguments,
                created_at=utc_now_iso(),
            )
        )
        if answer.decision in ("allow_once", "allow_session"):
            return None
        return answer.feedback or "User denied the requested action."
