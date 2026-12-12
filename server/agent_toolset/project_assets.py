"""项目资产与角色衍生管理工具的声明：删除资产/衍生、列举与重命名角色衍生。"""

from server.agent_toolset.declaration import BLOCKED, READ_CHECK, ToolDeclaration, ToolRisk
from server.services.assets.project_assets import (
    DeleteAssetRequest,
    ListCharacterDerivativesRequest,
    RenameCharacterDerivativeRequest,
    delete_asset,
    delete_asset_summary,
    list_character_derivatives,
    rename_character_derivative,
    rename_character_derivative_summary,
)

DELETE_ASSET = ToolDeclaration(
    name="delete_asset",
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=lambda req: ToolRisk.READ_ONLY if req.dry_run else ToolRisk.DESTRUCTIVE,
    description=(
        "删除项目资产（character/scene/prop/product）或指定角色衍生（asset_type=character + derivative_name），"
        "遵循项目回收站约束将条目与媒体/版本历史移入回收站（绝不彻底删除）。"
        "支持 dry_run=true 先预览引用影响；仅在用户明确要求时执行删除。"
    ),
    request_model=DeleteAssetRequest,
    migration=BLOCKED,
    domain_key="asset_deletion",
    handler=delete_asset,
    summary=delete_asset_summary,
)

LIST_CHARACTER_DERIVATIVES = ToolDeclaration(
    name="list_character_derivatives",
    risk=ToolRisk.READ_ONLY,
    description=(
        "列出指定角色（或全部拥有衍生的角色）的角色衍生条目、描述、衍生图路径与过期状态（artifact_status / stale）。"
        "只读；升级失败时返回 project_migration_failed。"
    ),
    request_model=ListCharacterDerivativesRequest,
    migration=READ_CHECK,
    domain_key="character_derivatives",
    handler=list_character_derivatives,
)

RENAME_CHARACTER_DERIVATIVE = ToolDeclaration(
    name="rename_character_derivative",
    risk=ToolRisk.EDIT,
    description=(
        "级联重命名角色衍生：同步更新角色衍生表、全部剧本/草稿中的「角色名/旧衍生名」引用、"
        "衍生资产图路径、版本历史与产物清单。目标名在同角色下冲突或文件/历史冲突时整体拒绝。"
    ),
    request_model=RenameCharacterDerivativeRequest,
    migration=BLOCKED,
    domain_key="character_derivative_rename",
    handler=rename_character_derivative,
    summary=rename_character_derivative_summary,
)

PROJECT_ASSET_TOOLS = (
    DELETE_ASSET,
    LIST_CHARACTER_DERIVATIVES,
    RENAME_CHARACTER_DERIVATIVE,
)

__all__ = [
    "DELETE_ASSET",
    "LIST_CHARACTER_DERIVATIVES",
    "PROJECT_ASSET_TOOLS",
    "RENAME_CHARACTER_DERIVATIVE",
]
