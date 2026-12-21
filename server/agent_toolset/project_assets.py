"""项目资产与角色衍生管理工具的声明：删除资产/衍生。"""

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolRisk
from server.services.assets.project_assets import (
    DeleteAssetRequest,
    delete_asset,
    delete_asset_summary,
)

DELETE_ASSET = ToolDeclaration(
    name="delete_asset",
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=lambda req: ToolRisk.READ_ONLY if req.dry_run else ToolRisk.DESTRUCTIVE,
    description=(
        "删除项目资产（character/scene/prop/product）或指定角色衍生（asset_type=character + derivative_name），"
        "遵循项目回收站约束将条目与媒体/版本历史移入回收站（绝不彻底删除）。"
        "支持 dry_run=true 先预览引用影响。"
    ),
    request_model=DeleteAssetRequest,
    migration=BLOCKED,
    domain_key="asset_deletion",
    handler=delete_asset,
    summary=delete_asset_summary,
)

PROJECT_ASSET_TOOLS = (DELETE_ASSET,)

__all__ = ["DELETE_ASSET", "PROJECT_ASSET_TOOLS"]
