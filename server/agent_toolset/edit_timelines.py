"""剪辑时间线工具的声明：查询（列表/详情/修订/BGM）、生命周期管理（新建/改名/回滚）与批量编辑。"""

from __future__ import annotations

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration
from server.media_tools.edit_timelines import (
    EditTimelineRequest,
    GetTimelineRequest,
    ManageTimelineRequest,
    edit_timeline,
    get_timeline,
    manage_timeline,
    timeline_manage_projection,
    timeline_manage_summary,
    timeline_query_projection,
    timeline_query_summary,
    timeline_write_summary,
)

GET_TIMELINE = ToolDeclaration(
    name="get_timeline",
    description=(
        "只读查询剪辑时间线信息：view=list 列出时间线（可按 episode 筛选）、view=detail 读取最新修订完整 clips / bgm / issues 与 revision、"
        "view=revisions 查看修订历史、view=bgm 列出项目已上传 BGM。"
    ),
    request_model=GetTimelineRequest,
    migration=BLOCKED,
    domain_key="edit_timeline",
    handler=get_timeline,
    read_only=True,
    summary=timeline_query_summary,
    projection=timeline_query_projection,
)

MANAGE_TIMELINE = ToolDeclaration(
    name="manage_timeline",
    description=(
        "管理剪辑时间线生命周期：action=create 按脚本（from=script）或复制既有时间线（from=timeline）新建、"
        "action=rename 改显示名（不产生新修订）、action=restore_revision 以历史修订内容追加新修订回滚、"
        "action=delete 删除时间线及其渲染产物并移入回收站（存在在途渲染任务时拒绝）。"
    ),
    request_model=ManageTimelineRequest,
    migration=BLOCKED,
    domain_key="edit_timeline",
    handler=manage_timeline,
    summary=timeline_manage_summary,
    projection=timeline_manage_projection,
)

EDIT_TIMELINE = ToolDeclaration(
    name="edit_timeline",
    description=(
        "按 base_revision 原子执行一批片段/BGM 操作（insert/delete/move/set_trim/set_volume/set_hold/set_reason/set_transition/place_narration 及 *_bgm），"
        "提交为新修订。任一操作非法整批不落盘并返回 operation_invalid（带 operation_index 与 allowed）；冲突时返回 revision_conflict，请用 get_timeline(view=detail) 重读。"
    ),
    request_model=EditTimelineRequest,
    migration=BLOCKED,
    domain_key="timeline_edit",
    handler=edit_timeline,
    summary=timeline_write_summary,
)

EDIT_TIMELINE_TOOLS = (GET_TIMELINE, MANAGE_TIMELINE, EDIT_TIMELINE)

__all__ = [
    "EDIT_TIMELINE",
    "EDIT_TIMELINE_TOOLS",
    "GET_TIMELINE",
    "MANAGE_TIMELINE",
]
