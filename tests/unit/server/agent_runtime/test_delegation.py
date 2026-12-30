import pytest

from server.agent_runtime.authorization import SessionPermissions
from server.agent_runtime.delegation import resolve_child_permission_mode
from server.agent_runtime.driver import ApprovalResolution, EngineCapabilities
from server.agent_toolset.declaration import ToolRisk
from server.services.runtime import ToolProblem


def test_inherit_selects_highest_safe_mode_even_when_driver_order_is_different():
    caps = EngineCapabilities(
        engine_kind="acp", supported_permission_modes=["full-access", "auto-accept-edits", "approval-required"]
    )
    assert resolve_child_permission_mode("auto", "inherit", caps) == "auto-accept-edits"
    assert resolve_child_permission_mode("auto", "approval-required", caps) == "approval-required"
    caps.enforces_approval_required = False
    denied = resolve_child_permission_mode("approval-required", "inherit", caps)
    assert isinstance(denied, ToolProblem)
    assert denied.code == "invalid_request"


def test_cross_engine_auto_steps_down_only_from_native_to_static():
    static_auto = EngineCapabilities(
        engine_kind="pi",
        supported_permission_modes=["approval-required", "auto-accept-edits", "auto", "full-access"],
        native_auto=False,
    )
    native_auto = EngineCapabilities(
        engine_kind="claude_code",
        supported_permission_modes=["approval-required", "auto-accept-edits", "auto", "full-access"],
        native_auto=True,
    )
    assert resolve_child_permission_mode("auto", "inherit", static_auto, parent_native_auto=True) == "auto-accept-edits"
    assert resolve_child_permission_mode("auto", "inherit", native_auto, parent_native_auto=False) == "auto"
    assert resolve_child_permission_mode("auto", "inherit", native_auto, parent_native_auto=True) == "auto"


@pytest.mark.parametrize("risk", [ToolRisk.GENERATE, ToolRisk.DESTRUCTIVE])
async def test_parent_tightening_applies_to_running_child(risk):
    prompts = []

    async def deny(request):
        prompts.append(request)
        return ApprovalResolution(decision="deny")

    parent = SessionPermissions(mode="full-access", prompt=deny)
    child = SessionPermissions(mode="full-access", parent=parent, prompt=deny)
    assert await child.authorize("child", "first", "tool", {}, risk) is None
    parent.mode = "auto-accept-edits"
    assert await child.authorize("child", "second", "tool", {}, risk)
    assert [p.category for p in prompts] == [risk.value]


async def test_suppress_delivery_retries_and_preserves_result_on_db_error(monkeypatch):
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock

    from server.agent_runtime import delegation as mod

    @asynccontextmanager
    async def dummy_session():
        yield object()

    attempts = 0

    class FailingRepo:
        def __init__(self, _db):
            pass

        async def mark_suppressed(self, *_args, **_kwargs):
            nonlocal attempts
            attempts += 1
            raise RuntimeError("sqlite busy")

    monkeypatch.setattr(mod, "WakeupDeliveryRepository", FailingRepo)
    monkeypatch.setattr(mod.asyncio, "sleep", AsyncMock())
    orchestrator = mod.DelegatedTaskOrchestrator(
        runner=AsyncMock(),
        token_registry=AsyncMock(),
        mcp_url_provider=lambda: "http://127.0.0.1:0/mcp",
        session_factory=dummy_session,
    )
    await orchestrator._suppress_delivery("del-1", reason="synchronous_result", terminal_payload={"ok": True})
    assert attempts == 3
