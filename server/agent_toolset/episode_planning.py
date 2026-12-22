"""集生命周期工具：集增删调序/空白脚本。"""

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolRisk
from server.services.episodes.planning import DeleteEpisodeRequest, ManageEpisodeRequest, delete_episode, manage_episode

MANAGE_EPISODE = ToolDeclaration(
    name="manage_episode",
    risk=ToolRisk.EDIT,
    description=(
        "管理集生命周期：action=create 新建集（可带 title / hook / source_text / after）、"
        "action=move 调整播出顺序（after=null 移到最前）、"
        "action=start_blank_script 为无正式脚本的集建空白正式脚本。"
    ),
    request_model=ManageEpisodeRequest,
    migration=BLOCKED,
    domain_key="episode",
    handler=manage_episode,
)

DELETE_EPISODE = ToolDeclaration(
    name="delete_episode",
    risk=ToolRisk.DESTRUCTIVE,
    description="删除指定集。省略 revision 预览影响，带 impact.revision 将本集移入回收站。在途任务会阻止删除。",
    request_model=DeleteEpisodeRequest,
    migration=BLOCKED,
    domain_key="episode",
    handler=delete_episode,
)

EPISODE_PLANNING_TOOLS = (MANAGE_EPISODE, DELETE_EPISODE)
