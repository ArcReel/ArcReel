"""媒体生成与全项目资产图状态工具的声明。"""

from pydantic import BaseModel

from server.agent_toolset.declaration import BLOCKED, READ_CHECK, ScopedHandler, ToolDeclaration, ToolRisk
from server.services.assets.asset_sheets import (
    AssetSheetStatusRequest,
    GenerateAssetsRequest,
    KeepAssetSheetRequest,
    asset_sheet_status_summary,
    generate_assets,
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
from server.services.media.image_edits import EditImagesRequest, edit_images
from server.services.media.narration_audio import GenerateNarrationAudioRequest, generate_narration_audio
from server.services.media.storyboards import (
    GenerateStoryboardsRequest,
    ManageEndFrameRequest,
    generate_storyboards,
    manage_end_frame,
    manage_end_frame_summary,
)
from server.services.media.videos import GenerateVideosRequest, preview_video_generation, submit_video_generation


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
        "支持按 type / episode_id / only_pending 筛选。只读；升级失败时返回 project_migration_failed。"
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

GENERATE_ASSETS = generation_tool(
    name="generate_assets",
    description=(
        "批量生成角色/场景/道具/商品及衍生资产图（付费）。只补缺图时复用旧图；缺描述的资产逐个记 blocked。"
        "终态返回逐 ID（如 character/张三）的 generation_result。"
    ),
    request_model=GenerateAssetsRequest,
    handler=generate_assets,
)

GENERATE_STORYBOARDS = generation_tool(
    name="generate_storyboards",
    description=(
        "为剧本批量生成分镜图（付费）。只补缺图时复用旧图；缺主体资产图、未登记引用或缺 image_prompt 的分镜记 blocked。"
        "终态返回逐分镜 ID 的 generation_result。"
    ),
    request_model=GenerateStoryboardsRequest,
    handler=generate_storyboards,
)

EDIT_IMAGES = generation_tool(
    name="edit_images",
    description=(
        "对已有资产图或分镜图按指令局部编辑（付费，固定走 i2i，保留底图不改原 image_prompt；重画构图请用重新生成）。"
        "供应商不支持 i2i 时逐项记 blocked，不建任务。"
    ),
    request_model=EditImagesRequest,
    handler=edit_images,
)

GENERATE_NARRATION_AUDIO = generation_tool(
    name="generate_narration_audio",
    description=(
        "为 narrator 拥有发声内容的单元生成旁白配音（TTS，付费）。不依赖分镜图或视频；只补缺配音时复用旧配音，"
        "无旁白文本或未通过发声准入的单元记 blocked。"
    ),
    request_model=GenerateNarrationAudioRequest,
    handler=generate_narration_audio,
)

PREVIEW_VIDEO_GENERATION = ToolDeclaration(
    name="preview_video_generation",
    risk=ToolRisk.READ_ONLY,
    description=(
        "预检视频生成，不入队。返回 video_quote 报价单，含逐镜去向、预计费用、未知价格数与 confirmed_request_durations。"
        "提交同一批镜头用 submit_video_generation。"
    ),
    request_model=GenerateVideosRequest,
    migration=BLOCKED,
    domain_key="video_quote",
    handler=preview_video_generation,
    summary=generation_summary,
    projection=generation_structured,
    is_error=generation_is_error,
)

SUBMIT_VIDEO_GENERATION = generation_tool(
    name="submit_video_generation",
    description=(
        "提交分镜图生视频或参考生视频批次，默认复用已有可用成片。仅查询报价用 preview_video_generation。"
        "受阻的镜头单独报告。跨档时长确认后带上 confirmed_request_durations 提交对应镜头。"
    ),
    request_model=GenerateVideosRequest,
    handler=submit_video_generation,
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
    description="只读估算单项、批量或时间线缺失视频。分镜图和视频按镜头列出新生成或重做、跳过原因和本次调用分组，按币种合计费用，另列未知数量。不会提交任务。",
    request_model=GenerationRequest,
    domain_key="generation_estimate",
    handler=estimate_generation,
    projection=generation_structured,
)

SUBMIT_GENERATION = generation_tool(
    name="submit_generation",
    description="按当前输入提交设定图、分镜图、视频或时间线补片。按目标返回任务和提交回执。force 只用于点名重做。批量出图用 storyboard_method=grid 生成联合图，经审阅后用 split_grids 切分。",
    request_model=GenerationRequest,
    handler=submit_generation,
)

MEDIA_GENERATION_TOOLS = (
    ESTIMATE_GENERATION,
    SUBMIT_GENERATION,
    GET_ASSET_SHEET_STATUS,
    KEEP_ASSET_SHEET,
    GENERATE_ASSETS,
    GENERATE_STORYBOARDS,
    MANAGE_END_FRAME,
    EDIT_IMAGES,
    GENERATE_NARRATION_AUDIO,
    PREVIEW_VIDEO_GENERATION,
    SUBMIT_VIDEO_GENERATION,
)

__all__ = ["GET_ASSET_SHEET_STATUS", "MANAGE_END_FRAME", "MEDIA_GENERATION_TOOLS", "generation_tool"]
