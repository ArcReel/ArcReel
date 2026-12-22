"""集生命周期工具：集增删调序/空白脚本。"""

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolRisk
from server.services.episodes.planning import ManageEpisodeRequest, manage_episode

MANAGE_EPISODE = ToolDeclaration(
    name="manage_episode",
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=lambda req: ToolRisk.DESTRUCTIVE if req.action == "delete" else ToolRisk.EDIT,
    description=(
        "管理集生命周期：action=create 新建集（可带 title / hook / source_text / after）、"
        "action=delete 删除集（先不带 revision 预览影响清单，用户确认后带 impact.revision 重调；移入回收站，在途任务时拒绝）、"
        "action=move 调整播出顺序（after=null 移到最前）、"
        "action=start_blank_script 为无正式脚本的集建空白正式脚本。"
    ),
    request_model=ManageEpisodeRequest,
    migration=BLOCKED,
    domain_key="episode",
    handler=manage_episode,
)

EPISODE_PLANNING_TOOLS = (MANAGE_EPISODE,)
