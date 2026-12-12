"""剪辑时间线工具的声明：查询（列表/详情/修订/BGM）、生命周期管理（新建/改名/回滚/删除）与批量编辑。"""

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolRisk
from server.services.presentation.edit_timelines import (
    CreateTimelineRequest,
    EditTimelineRequest,
    GetTimelineRequest,
    RenameTimelineRequest,
    RestoreTimelineRevisionRequest,
    TimelineRequest,
    create_timeline,
    delete_timeline,
    edit_timeline,
    get_timeline,
    rename_timeline,
    restore_timeline_revision,
    timeline_query_projection,
    timeline_query_summary,
    timeline_readout_summary,
    timeline_renamed_summary,
    timeline_write_summary,
)

GET_TIMELINE = ToolDeclaration(
    name="get_timeline",
    risk=ToolRisk.READ_ONLY,
    description=(
        "只读查询剪辑时间线信息：view=list 列出时间线（可按 episode 筛选）、view=detail 读取最新修订完整 clips / bgm / issues 与 revision、"
        "view=revisions 查看修订历史、view=bgm 列出项目已上传 BGM。"
    ),
    request_model=GetTimelineRequest,
    migration=BLOCKED,
    domain_key="edit_timeline",
    handler=get_timeline,
    summary=timeline_query_summary,
    projection=timeline_query_projection,
)

CREATE_TIMELINE = ToolDeclaration(
    name="create_timeline",
    risk=ToolRisk.EDIT,
    description="按脚本（from=script）新建剪辑时间线，或复制既有时间线（from=timeline）。",
    request_model=CreateTimelineRequest,
    migration=BLOCKED,
    domain_key="edit_timeline",
    handler=create_timeline,
    summary=timeline_readout_summary,
)

RENAME_TIMELINE = ToolDeclaration(
    name="rename_timeline",
    risk=ToolRisk.EDIT,
    description="修改剪辑时间线的显示名，不产生新修订。",
    request_model=RenameTimelineRequest,
    migration=BLOCKED,
    domain_key="edit_timeline_summary",
    handler=rename_timeline,
    summary=timeline_renamed_summary,
)

RESTORE_TIMELINE_REVISION = ToolDeclaration(
    name="restore_timeline_revision",
    risk=ToolRisk.DESTRUCTIVE,
    description="用历史修订内容替换当前剪辑，追加一条新修订。",
    request_model=RestoreTimelineRevisionRequest,
    migration=BLOCKED,
    domain_key="timeline_edit",
    handler=restore_timeline_revision,
    summary=timeline_write_summary,
)

DELETE_TIMELINE = ToolDeclaration(
    name="delete_timeline",
    risk=ToolRisk.DESTRUCTIVE,
    description="将时间线及其渲染产物移入项目回收站。有在途渲染任务时拒绝删除。",
    request_model=TimelineRequest,
    migration=BLOCKED,
    domain_key="edit_timeline_delete",
    handler=delete_timeline,
    summary=lambda result: f"剪辑时间线 {result.timeline_id} 及其渲染产物已移入项目回收站",
)

EDIT_TIMELINE = ToolDeclaration(
    name="edit_timeline",
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=lambda req: ToolRisk.highest(
        ToolRisk.DESTRUCTIVE if item.op in {"delete", "delete_bgm"} else ToolRisk.EDIT for item in req.operations
    ),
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

EDIT_TIMELINE_TOOLS = (
    GET_TIMELINE,
    CREATE_TIMELINE,
    RENAME_TIMELINE,
    RESTORE_TIMELINE_REVISION,
    DELETE_TIMELINE,
    EDIT_TIMELINE,
)

__all__ = [
    "CREATE_TIMELINE",
    "DELETE_TIMELINE",
    "EDIT_TIMELINE",
    "EDIT_TIMELINE_TOOLS",
    "GET_TIMELINE",
    "RENAME_TIMELINE",
    "RESTORE_TIMELINE_REVISION",
]
