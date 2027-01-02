"""媒体生成与全项目资产图状态工具的声明。"""

from server.agent_toolset.declaration import BLOCKED, READ_CHECK, ToolDeclaration, ToolRisk
from server.services.assets.asset_sheets import (
    AssetSheetStatusRequest,
    KeepAssetSheetRequest,
    asset_sheet_status_summary,
    get_asset_sheet_status,
    keep_sheet,
)
from server.services.media.batch_submission import (
    generation_error_code,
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

GET_ASSET_SHEET_STATUS = ToolDeclaration(
    name="get_asset_sheet_status",
    risk=ToolRisk.READ_ONLY,
    description=(
        "查询全项目资产图状态（角色/场景/道具/商品及衍生：current / stale / missing / blocked、generating 与缺描述统计），"
        "角色与造型行含 views 各角度状态。支持按 type / episode_id / only_pending 筛选。用 derivatives_only=true 列出全部或指定 asset_name 的角色造型或场景变体（角色也可用 character_name）。"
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
    description="沿用旧图。先用 get_asset_sheet_status 核对当前描述与图片，传回同一行的 unit_id 和 keep_token。认可当前全部生成依据，不生成或换图。",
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
    description="按 target（asset_sheets/asset_views/storyboards/videos/reference_videos/video_upgrades/narration_audio/image_edits/free_image/free_video）估算费用与阻断，勿与 action 同传。asset_views 传角色 unit_ids（character/名称[/造型]）和可选 slots（closeup、side、back）。分镜/视频传 episode_id，支持样片的模型可传 draft=true 预估样片，转高清正片传 target=video_upgrades（可选 unit_ids、source_versions、resolution），自由生成只传 prompt。不提交任务；返回 submit_arguments 可直接传 submit_generation，跨档时长另传 confirmed_request_durations。",
    request_model=GenerationRequest,
    domain_key="generation_estimate",
    handler=estimate_generation,
    projection=generation_structured,
)

SUBMIT_GENERATION = ToolDeclaration(
    risk=ToolRisk.GENERATE,
    migration=BLOCKED,
    domain_key="generation_result",
    long_task=True,
    summary=generation_summary,
    projection=generation_structured,
    is_error=generation_is_error,
    error_code=generation_error_code,
    name="submit_generation",
    description="提交付费生成。可直接传入 estimate_generation 返回的 submit_arguments 中的字段。支持样片的视频模型可先传 draft=true 生成低成本样片，审片通过后再以 target=video_upgrades 将指定或当前样片版本一键转为高清正片（独立计费）。free_image/free_video 进入当前项目素材库。asset_views 按角色或造型补齐指定角度。按目标返回任务和提交回执。force 只用于点名重做。批量出图用 storyboard_method=grid 生成联合图，经审阅后用 split_grids 切分。",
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

__all__ = ["GET_ASSET_SHEET_STATUS", "MANAGE_END_FRAME", "MEDIA_GENERATION_TOOLS"]
