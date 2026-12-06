"""媒体生成与全项目资产图状态工具的声明。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, overload

from pydantic import BaseModel

from server.agent_toolset.declaration import BLOCKED, READ_CHECK, ScopedHandler, ToolDeclaration
from server.media_tools.assets import (
    AssetSheetStatusRequest,
    GenerateAssetsRequest,
    asset_sheet_status_summary,
    generate_assets,
    get_asset_sheet_status,
)
from server.media_tools.context import (
    GenerationToolValue,
    generation_is_error,
    generation_structured,
    generation_summary,
)
from server.media_tools.image_edits import EditImagesRequest, edit_images
from server.media_tools.narration_audio import GenerateNarrationAudioRequest, generate_narration_audio
from server.media_tools.storyboards import (
    GenerateStoryboardsRequest,
    ManageEndFrameRequest,
    generate_storyboards,
    manage_end_frame,
    manage_end_frame_summary,
)
from server.media_tools.videos import GenerateVideosRequest, generate_videos


@overload
def generation_tool[RequestT: BaseModel](
    *,
    name: str,
    description: str,
    request_model: type[RequestT],
    handler: ScopedHandler[RequestT, GenerationToolValue],
) -> ToolDeclaration[RequestT, GenerationToolValue]: ...


@overload
def generation_tool[RequestT: BaseModel, ResultT](
    *,
    name: str,
    description: str,
    request_model: type[RequestT],
    handler: ScopedHandler[RequestT, ResultT],
    summary: Callable[[ResultT], str | None],
    projection: Callable[[ResultT], dict[str, Any]],
    is_error: Callable[[ResultT], bool],
) -> ToolDeclaration[RequestT, ResultT]: ...


def generation_tool(
    *,
    name: str,
    description: str,
    request_model: type[BaseModel],
    handler: ScopedHandler[Any, Any],
    summary: Callable[[Any], str | None] = generation_summary,
    projection: Callable[[Any], dict[str, Any]] = generation_structured,
    is_error: Callable[[Any], bool] = generation_is_error,
) -> ToolDeclaration[Any, Any]:
    """生成类长任务的声明：入口阻断迁移失败的项目，结果缺省按生成结果钩子投影。"""
    return ToolDeclaration(
        name=name,
        description=description,
        request_model=request_model,
        migration=BLOCKED,
        domain_key="generation_result",
        handler=handler,
        long_task=True,
        summary=summary,
        projection=projection,
        is_error=is_error,
    )


GET_ASSET_SHEET_STATUS = ToolDeclaration(
    name="get_asset_sheet_status",
    description=(
        "查询全项目资产图状态（角色/场景/道具/商品及衍生：current / stale / missing / blocked、generating 与缺描述统计），"
        "语义区别于 get_workflow_plan 仅报告目标集引用资产。支持按 type / episode_id / only_pending 筛选。只读；升级失败时返回 project_migration_failed。"
    ),
    request_model=AssetSheetStatusRequest,
    migration=READ_CHECK,
    domain_key="asset_sheet_status",
    handler=get_asset_sheet_status,
    read_only=True,
    summary=asset_sheet_status_summary,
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

GENERATE_VIDEOS = generation_tool(
    name="generate_videos",
    description=(
        "为分镜图生视频或参考生视频批量生成视频（付费；默认复用已有可用成片）。"
        "preview=true 只预检并返回报价 video_quote（含逐 unit outcome、estimated_cost、unpriced_count 与 confirmed_request_durations）；"
        "需跨档时长确认或有阻断项时零任务入队，确认后带上原样 confirmed_request_durations 正式提交。"
    ),
    request_model=GenerateVideosRequest,
    handler=generate_videos,
)

MANAGE_END_FRAME = ToolDeclaration(
    name="manage_end_frame",
    description=(
        "为分镜选择或移除尾帧：action=select 将项目内已有图片快照复制为尾帧（不建立源图引用，参考生视频项目不支持）；"
        "action=remove 清除尾帧并将快照移入回收站。"
    ),
    request_model=ManageEndFrameRequest,
    migration=BLOCKED,
    domain_key="end_frame",
    handler=manage_end_frame,
    summary=manage_end_frame_summary,
)

MEDIA_GENERATION_TOOLS = (
    GET_ASSET_SHEET_STATUS,
    GENERATE_ASSETS,
    GENERATE_STORYBOARDS,
    MANAGE_END_FRAME,
    EDIT_IMAGES,
    GENERATE_NARRATION_AUDIO,
    GENERATE_VIDEOS,
)

__all__ = ["GET_ASSET_SHEET_STATUS", "MANAGE_END_FRAME", "MEDIA_GENERATION_TOOLS", "generation_tool"]
