"""看素材工具的声明：为视频单元出联系表，以图片内容块交给 Agent 看。"""

from __future__ import annotations

from lib.video_review.contact_sheet import MAX_FRAMES_PER_SHEET
from server.agent_toolset.declaration import BLOCKED, ToolDeclaration
from server.media_tools.video_review import (
    MAX_FRAMES_PER_CALL,
    MAX_FRAMES_PER_UNIT,
    InspectVideoUnitsRequest,
    inspect_video_units,
    inspect_video_units_images,
    inspect_video_units_projection,
    inspect_video_units_summary,
)

INSPECT_VIDEO_UNITS = ToolDeclaration(
    name="inspect_video_units",
    description=(
        f"为视频单元抽帧生成联系表（单次帧预算 {MAX_FRAMES_PER_CALL}、单单元上限 {MAX_FRAMES_PER_UNIT}、单表 ≤{MAX_FRAMES_PER_SHEET} 帧），"
        "附带本地 ffmpeg 计算的 BLACK / FREEZE / CUT 信号与 available_versions，时间戳与 get_timeline 入出点同轴。只读，不收费。"
    ),
    request_model=InspectVideoUnitsRequest,
    migration=BLOCKED,
    domain_key="inspect_video_units",
    handler=inspect_video_units,
    summary=inspect_video_units_summary,
    projection=inspect_video_units_projection,
    images=inspect_video_units_images,
)

VIDEO_REVIEW_TOOLS = (INSPECT_VIDEO_UNITS,)

__all__ = ["INSPECT_VIDEO_UNITS", "VIDEO_REVIEW_TOOLS"]
