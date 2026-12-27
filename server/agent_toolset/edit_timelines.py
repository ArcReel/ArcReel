"""剪辑时间线工具的声明：查询（列表/详情/修订/项目素材）、生命周期管理（新建/改名/回滚/删除）与批量编辑。"""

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
from server.services.presentation.timeline_export import (
    ExportTimelineRequest,
    export_projection,
    export_summary,
    export_timeline,
)

EXPORT_TIMELINE = ToolDeclaration(
    name="export_timeline",
    risk=ToolRisk.EDIT,
    description=(
        "本机导出剪辑时间线，不产生生成费用。format=final_cut 渲染成片并登记下载链接，"
        "format=jianying_draft 导出剪映草稿。空时间线或存在适用的 blocking 问题时拒绝提交。"
    ),
    request_model=ExportTimelineRequest,
    migration=BLOCKED,
    domain_key="timeline_export",
    handler=export_timeline,
    long_task=True,
    summary=export_summary,
    projection=export_projection,
)

GET_TIMELINE = ToolDeclaration(
    name="get_timeline",
    risk=ToolRisk.READ_ONLY,
    description=(
        "只读查询剪辑时间线信息：view=list 列出时间线（可按 episode 筛选）、view=detail 读取指定或最新修订完整 clips（subtitles[] 只列当前可见字幕的 index / source / text，裁切后 index 沿用镜头内从 0 起的原序号）/ subtitle_overrides（含失效改字）/ audio_clips / issues 与 revision、"
        "view=revisions 查看修订历史、view=materials 列出项目素材。"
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
    description="传 episode 按本集脚本新建剪辑时间线，或传 timeline 和可选 revision 复制为同集独立时间线。",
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
    description="基于实际读取的最新修订恢复历史内容，追加新修订。冲突时重读当前剪辑并核对恢复目标。",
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
        ToolRisk.DESTRUCTIVE if item.op in {"delete", "delete_audio"} else ToolRisk.EDIT for item in req.operations
    ),
    description=(
        "按 base_revision 原子执行一批片段/多轨音频/字幕操作（insert/split/delete/move/set_trim/set_volume/set_hold/set_transition/place_narration、insert 支持 material_id、rebind_material、add_audio/update_audio/delete_audio 与 set_subtitle），"
        "提交为新修订。split 按源素材秒数 source_at 分割 clip，后段继承字幕改字，普通 insert 不继承。"
        "对镜头视频执行 split 或 set_trim 时，传 expected_video_version 校验版本。"
        "采用 recommended_out_sec 时，set_trim 必须传评估对应的 expected_video_version 和 use_recommended_out=true，"
        "保留 trim.source_in，仅收紧 trim.source_out。遇到 video_version_conflict 或 recommendation_conflict（409），"
        "重读 get_timeline 和 list_resource_versions，重新核对建议。"
        "撤销失效改字时按 subtitle_overrides 的 clip、index、source 提交 set_subtitle，text 传 null。"
        "任一操作非法整批不落盘并返回 operation_invalid（带 operation_index 与 allowed）；只接受最新基线，revision_conflict 时用 get_timeline(view=detail) 重读，再重新规划整批操作。"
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
    EXPORT_TIMELINE,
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
    "EXPORT_TIMELINE",
    "GET_TIMELINE",
    "RENAME_TIMELINE",
    "RESTORE_TIMELINE_REVISION",
]
