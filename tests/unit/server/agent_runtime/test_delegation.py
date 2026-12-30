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
