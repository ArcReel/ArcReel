"""宫格分镜工具的声明：查询明细列表、生成与单张重绘宫格联合图，经用户同意后切分落格。"""

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolRisk
from server.agent_toolset.media_generation import generation_tool
from server.services.grid.grid_operations import (
    GenerateGridRequest,
    ListGridsRequest,
    RegenerateGridRequest,
    SplitGridsRequest,
    generate_grid,
    grid_is_error,
    grid_structured,
    grid_summary,
    list_grids,
    list_grids_summary,
    regenerate_grid,
    split_grids,
)

LIST_GRIDS = ToolDeclaration(
    name="list_grids",
    risk=ToolRisk.READ_ONLY,
    description=(
        "只读查询项目宫格联合图明细列表（含 grid_id、episode、scene_ids、布局、状态、联合图路径与 split_at）；"
        "支持按 episode / script / grid_id 筛选。"
    ),
    request_model=ListGridsRequest,
    migration=BLOCKED,
    domain_key="grids",
    handler=list_grids,
    summary=list_grids_summary,
)

GENERATE_GRID = ToolDeclaration(
    name="generate_grid",
    risk=ToolRisk.GENERATE,
    request_risk=lambda req: ToolRisk.READ_ONLY if req.list_only else ToolRisk.GENERATE,
    migration=BLOCKED,
    domain_key="generation_result",
    long_task=True,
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

REGENERATE_GRID = generation_tool(
    name="regenerate_grid",
    description=(
        "重绘单张已存在的宫格联合图（付费；不直接落格分镜图）。"
        "在途生成时拒绝；完成后须经用户在宫格面板确认，再调 split_grids 切分落格。"
    ),
    request_model=RegenerateGridRequest,
    handler=regenerate_grid,
)

SPLIT_GRIDS = ToolDeclaration(
    name="split_grids",
    risk=ToolRisk.EDIT,
    description=(
        "将已就绪的宫格联合图切分落格为对应分镜图（旧分镜图保留在版本历史）。"
        "仅在用户审阅联合图并明确同意切分后调用；grid_id 取自 generate_grid 或 list_grids 结果。"
    ),
    request_model=SplitGridsRequest,
    migration=BLOCKED,
    domain_key="split_grids",
    handler=split_grids,
)

GRID_STORYBOARD_TOOLS = (LIST_GRIDS, GENERATE_GRID, REGENERATE_GRID, SPLIT_GRIDS)

__all__ = [
    "GENERATE_GRID",
    "GRID_STORYBOARD_TOOLS",
    "LIST_GRIDS",
    "REGENERATE_GRID",
    "SPLIT_GRIDS",
]
