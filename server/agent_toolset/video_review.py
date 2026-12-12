"""看素材工具的声明：为视频单元出联系表，以图片内容块交给 Agent 看。"""

from lib.video_review.contact_sheet import MAX_FRAMES_PER_SHEET
from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolImage, ToolRisk
from server.services.media.video_review import (
    DEFAULT_UNITS_PER_PAGE,
    MAX_FRAMES_PER_CALL,
    MAX_FRAMES_PER_UNIT,
    MAX_UNITS_PER_PAGE,
    InspectVideoUnitsRequest,
    InspectVideoUnitsResult,
    inspect_video_units,
    inspect_video_units_projection,
    inspect_video_units_summary,
    sheets_in_order,
)


def inspect_video_units_images(value: InspectVideoUnitsResult) -> list[ToolImage]:
    return [ToolImage(data=sheet.jpeg, mime_type="image/jpeg") for sheet in sheets_in_order(value)]


INSPECT_VIDEO_UNITS = ToolDeclaration(
    name="inspect_video_units",
    risk=ToolRisk.READ_ONLY,
    description=(
        f"为视频单元抽帧生成联系表（默认每页 {DEFAULT_UNITS_PER_PAGE} 个单元、单次上限 {MAX_UNITS_PER_PAGE} 个，支持 offset/limit 分页拉取；"
        f"单次帧预算 {MAX_FRAMES_PER_CALL}、单单元上限 {MAX_FRAMES_PER_UNIT}、单表 ≤{MAX_FRAMES_PER_SHEET} 帧），"
        "附带本地 ffmpeg 计算的 BLACK / FREEZE / CUT 信号、available_versions 与 pagination，时间戳与 get_timeline 入出点同轴。只读，不收费。"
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
