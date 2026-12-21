"""媒体生成与全项目资产图状态工具的声明。"""

from pydantic import BaseModel

from server.agent_toolset.declaration import BLOCKED, READ_CHECK, ScopedHandler, ToolDeclaration, ToolRisk
from server.services.assets.asset_sheets import (
    AssetSheetStatusRequest,
    KeepAssetSheetRequest,
    asset_sheet_status_summary,
    get_asset_sheet_status,
    keep_sheet,
)
from server.services.media.batch_submission import (
    GenerationToolValue,
    generation_is_error,
    generation_structured,
    generation_summary,
)
from server.services.media.generation import GenerationRequest, estimate_generation, submit_generation
from server.services.media.storyboards import (
    ManageEndFrameRequest,
    manage_end_frame,
    manage_end_frame_summary,
)


def generation_tool[RequestT: BaseModel](
    *,
    name: str,
    description: str,
    request_model: type[RequestT],
    handler: ScopedHandler[RequestT, GenerationToolValue],
) -> ToolDeclaration[RequestT, GenerationToolValue]:
    """生成类长任务的声明：入口阻断迁移失败的项目，结果缺省按生成结果钩子投影。"""
    return ToolDeclaration(
        name=name,
        risk=ToolRisk.GENERATE,
        description=description,
        request_model=request_model,
        migration=BLOCKED,
        domain_key="generation_result",
        handler=handler,
        long_task=True,
        summary=generation_summary,
        projection=generation_structured,
        is_error=generation_is_error,
    )


GET_ASSET_SHEET_STATUS = ToolDeclaration(
    name="get_asset_sheet_status",
    risk=ToolRisk.READ_ONLY,
    description=(
        "查询全项目资产图状态（角色/场景/道具/商品及衍生：current / stale / missing / blocked、generating 与缺描述统计），"
        "支持按 type / episode_id / only_pending 筛选。用 derivatives_only=true 列出全部或指定 character_name 的造型。只读；升级失败时返回 project_migration_failed。"
    ),
    request_model=AssetSheetStatusRequest,
    migration=READ_CHECK,
    domain_key="asset_sheet_status",
    handler=get_asset_sheet_status,
    summary=asset_sheet_status_summary,
)

KEEP_ASSET_SHEET = ToolDeclaration(
    name="keep_asset_sheet",
    risk=ToolRisk.EDIT,
    description="沿用旧图。先用 get_asset_sheet_status 核对当前描述与图片，传回同一行的 unit_id 和 keep_token。只认可描述，不生成或换图。",
    request_model=KeepAssetSheetRequest,
    migration=BLOCKED,
    domain_key="kept_asset_sheet",
    handler=keep_sheet,
)

MANAGE_END_FRAME = ToolDeclaration(
    name="manage_end_frame",
    risk=ToolRisk.DESTRUCTIVE,
    description=(
        "为分镜选择或移除尾帧：action=select 将项目内已有图片快照复制为尾帧（替换已有尾帧，不建立源图引用，参考生视频项目不支持）；"
        "action=remove 清除尾帧并将快照移入回收站。"
    ),
    request_model=ManageEndFrameRequest,
    migration=BLOCKED,
    domain_key="end_frame",
    handler=manage_end_frame,
    summary=manage_end_frame_summary,
)

ESTIMATE_GENERATION = ToolDeclaration(
    name="estimate_generation",
    risk=ToolRisk.READ_ONLY,
    migration=BLOCKED,
    description="按 target 估算正式目标、编辑、配音或项目自由生成。分镜图和视频按镜头列出新生成或重做、跳过原因和本次调用分组，按币种合计费用，另列未知数量。不会提交任务。返回的 submit_arguments 可直接用作 submit_generation 参数，跨档时长另传 confirmed_request_durations。",
    request_model=GenerationRequest,
    domain_key="generation_estimate",
    handler=estimate_generation,
    projection=generation_structured,
)

SUBMIT_GENERATION = generation_tool(
    name="submit_generation",
    description="提交付费生成。可直接传入 estimate_generation 返回的 submit_arguments 中的字段。free_image/free_video 进入当前项目素材库。按目标返回任务和提交回执。force 只用于点名重做。批量出图用 storyboard_method=grid 生成联合图，经审阅后用 split_grids 切分。",
    request_model=GenerationRequest,
    handler=submit_generation,
)

MEDIA_GENERATION_TOOLS = (
    ESTIMATE_GENERATION,
    SUBMIT_GENERATION,
    GET_ASSET_SHEET_STATUS,
    KEEP_ASSET_SHEET,
    MANAGE_END_FRAME,
)

__all__ = ["GET_ASSET_SHEET_STATUS", "MANAGE_END_FRAME", "MEDIA_GENERATION_TOOLS", "generation_tool"]
