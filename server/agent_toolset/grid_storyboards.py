"""宫格分镜工具的声明：生成宫格联合图，经用户同意后切分落格。"""

from __future__ import annotations

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration
from server.agent_toolset.media_generation import generation_tool
from server.media_tools.grid import (
    GenerateGridRequest,
    SplitGridsRequest,
    generate_grid,
    grid_is_error,
    grid_structured,
    grid_summary,
    split_grids,
)

GENERATE_GRID = generation_tool(
    name="generate_grid",
    description=(
        "为已开启宫格分镜（grid_storyboard=true）的 storyboard 项目生成宫格联合图（付费；不直接落格分镜图）。"
        "list_only=true 只预览分组不入队；整批准入，任一分镜受阻则不建任务。"
        "完成后须经用户在宫格面板确认，再调 split_grids 切分落格。"
    ),
    request_model=GenerateGridRequest,
    handler=generate_grid,
    summary=grid_summary,
    projection=grid_structured,
    is_error=grid_is_error,
)

SPLIT_GRIDS = ToolDeclaration(
    name="split_grids",
    description=(
        "将已就绪的宫格联合图切分落格为对应分镜图（旧分镜图保留在版本历史）。"
        "仅在用户审阅联合图并明确同意切分后调用；grid_id 取自 generate_grid 结果。"
    ),
    request_model=SplitGridsRequest,
    migration=BLOCKED,
    domain_key="split_grids",
    handler=split_grids,
)

GRID_STORYBOARD_TOOLS = (GENERATE_GRID, SPLIT_GRIDS)

__all__ = ["GENERATE_GRID", "GRID_STORYBOARD_TOOLS", "SPLIT_GRIDS"]
