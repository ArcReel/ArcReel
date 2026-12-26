"""宫格分镜工具的声明：查询明细列表、生成与单张重绘宫格联合图，切分落格。"""

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolRisk
from server.services.grid.grid_operations import (
    ListGridsRequest,
    SplitGridsRequest,
    list_grids,
    list_grids_summary,
    split_grids,
)

LIST_GRIDS = ToolDeclaration(
    name="list_grids",
    risk=ToolRisk.READ_ONLY,
    description=(
        "只读查询项目宫格联合图明细列表（含 grid_id、episode、scene_ids、布局、状态、联合图路径、split_at 与 split_scene_ids）；"
        "支持按 episode / script / grid_id 筛选。"
    ),
    request_model=ListGridsRequest,
    migration=BLOCKED,
    domain_key="grids",
    handler=list_grids,
    summary=list_grids_summary,
)

SPLIT_GRIDS = ToolDeclaration(
    name="split_grids",
    risk=ToolRisk.EDIT,
    description=(
        "将已就绪的宫格联合图切分落格为对应分镜图（旧分镜图保留在版本历史）。"
        "可用 scene_ids 指定要落格的镜头。部分切分后省略 scene_ids 只会切分剩余画格。"
        "grid_id 取自 submit_generation 或 list_grids 结果。"
    ),
    request_model=SplitGridsRequest,
    migration=BLOCKED,
    domain_key="split_grids",
    handler=split_grids,
)

GRID_STORYBOARD_TOOLS = (LIST_GRIDS, SPLIT_GRIDS)

__all__ = [
    "GRID_STORYBOARD_TOOLS",
    "LIST_GRIDS",
    "SPLIT_GRIDS",
]
