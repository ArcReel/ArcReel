"""修复通道工具的声明：项目数据升级失败时仍可用的受控写入，以及重跑升级链。"""

from server.agent_toolset.declaration import Exempt, ToolDeclaration, ToolRisk
from server.services.assets.project_assets import (
    MergeAssetRequest,
    RenameAssetRequest,
    merge_asset,
    rename_asset,
)
from server.services.episodes.planning import (
    EPISODE_META_FIELDS,
    PatchEpisodeMetaRequest,
    patch_episode_meta,
)
from server.services.project.repair import (
    PROJECT_OVERVIEW_FIELDS,
    PatchProjectRequest,
    UpsertProjectAssetsRequest,
    patch_project,
    retry_project_migration,
    upsert_project_assets,
)
from server.services.runtime import NoArguments

_REPAIR_WRITE = Exempt(
    "修复通道：项目数据升级失败时，只能经受控的元数据写入修好被点名的集 / 文件再重试升级；"
    "写入经结构校验，不触及剧本正文。"
)

PATCH_PROJECT = ToolDeclaration(
    name="patch_project",
    risk=ToolRisk.EDIT,
    description=(
        "修改项目设置 settings 或故事设定 overview，二选一。settings 可继承字段传 null 恢复全局，"
        f"target_duration 与 narration_delivery 不可为 null。overview 可写 {list(PROJECT_OVERVIEW_FIELDS)}。"
        "升级失败时仍可用。"
    ),
    request_model=PatchProjectRequest,
    migration=_REPAIR_WRITE,
    domain_key="project_patch",
    handler=patch_project,
)

UPSERT_PROJECT_ASSETS = ToolDeclaration(
    name="upsert_project_assets",
    risk=ToolRisk.EDIT,
    description="按名称登记或更新角色（含 derivatives/voice_style）、场景（含 derivatives）、道具或商品（含 selling_points）。entries 传 {名称: 字段对象} 映射；改名用 rename_asset。",
    request_model=UpsertProjectAssetsRequest,
    migration=_REPAIR_WRITE,
    domain_key="project_assets",
    handler=upsert_project_assets,
)

PATCH_EPISODE_META = ToolDeclaration(
    name="patch_episode_meta",
    risk=ToolRisk.EDIT,
    description=(
        f"修改单集剧本顶层元数据（白名单 {list(EPISODE_META_FIELDS)}），修改 title 自动同步至 project.json。"
        "改分镜字段请用 patch_episode_script；升级失败时仍可用。"
    ),
    request_model=PatchEpisodeMetaRequest,
    migration=_REPAIR_WRITE,
    domain_key="episode_meta_patch",
    handler=patch_episode_meta,
)

RENAME_ASSET = ToolDeclaration(
    name="rename_asset",
    risk=ToolRisk.EDIT,
    description=(
        "级联重命名资产：同步更新资产表、全部剧本/规划引用（含 speaker 与 @[名称]）及关联文件与版本历史。"
        "传 table 改基础资产名，升级失败时仍可用。传 table 和 owner_name 改角色造型名或场景视角名（角色也可单传 character_name），升级失败时阻断。名称或文件冲突时整体拒绝。"
    ),
    request_model=RenameAssetRequest,
    migration=_REPAIR_WRITE,
    domain_key="asset_rename",
    handler=rename_asset,
)

MERGE_ASSET = ToolDeclaration(
    name="merge_asset",
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=lambda req: ToolRisk.READ_ONLY if req.dry_run else ToolRisk.DESTRUCTIVE,
    description=(
        "将同表资产 source 合并到 target（或 characters、scenes 下 as_derivative=true 转为衍生），级联改写全部引用并将 source 媒体移入回收站。"
        "dry_run=true 可预览影响；升级失败时仍可用。"
    ),
    request_model=MergeAssetRequest,
    migration=_REPAIR_WRITE,
    domain_key="asset_merge",
    handler=merge_asset,
)

RETRY_PROJECT_MIGRATION = ToolDeclaration(
    name="retry_project_migration",
    session_policy="migration_failure",
    risk=ToolRisk.EDIT,
    description=(
        "重跑项目数据升级链（幂等）。修复失败明细中可经修复通道修改的问题后调用；"
        "成功返回升级完成回执，失败返回带结构化 details 的 project_migration_failed。"
    ),
    request_model=NoArguments,
    migration=Exempt("修复入口本身：重跑升级链正是解除迁移阻断的途径。"),
    domain_key="migration_retry",
    handler=retry_project_migration,
)

REPAIR_CHANNEL_TOOLS = (
    PATCH_PROJECT,
    UPSERT_PROJECT_ASSETS,
    PATCH_EPISODE_META,
    RENAME_ASSET,
    MERGE_ASSET,
    RETRY_PROJECT_MIGRATION,
)

__all__ = [
    "MERGE_ASSET",
    "PATCH_EPISODE_META",
    "PATCH_PROJECT",
    "RENAME_ASSET",
    "REPAIR_CHANNEL_TOOLS",
    "RETRY_PROJECT_MIGRATION",
    "UPSERT_PROJECT_ASSETS",
]
