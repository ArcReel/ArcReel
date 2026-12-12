"""待补全工具的声明：把制作计划要求的完成事实原子记入项目，让计划继续收敛。"""

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolRisk
from server.services.episodes.script_plan_tools import CompleteScriptPlanRebuildRequest, complete_script_plan_rebuild

COMPLETE_SCRIPT_PLAN_REBUILD = ToolDeclaration(
    name="complete_script_plan_rebuild",
    risk=ToolRisk.EDIT,
    description=(
        "stale 分集重建 script_plan 完成后调用，原子记录重建完成事实以收敛制作计划。"
        "仅在 get_workflow_plan 的 next_action.args 带 expected_stale_script_plan_revision 时原样传入；基线冲突时请先刷新制作计划。"
    ),
    request_model=CompleteScriptPlanRebuildRequest,
    migration=BLOCKED,
    domain_key="script_plan_rebuild",
    handler=complete_script_plan_rebuild,
)

WORKFLOW_COMPLETION_TOOLS = (COMPLETE_SCRIPT_PLAN_REBUILD,)

__all__ = ["COMPLETE_SCRIPT_PLAN_REBUILD", "WORKFLOW_COMPLETION_TOOLS"]
