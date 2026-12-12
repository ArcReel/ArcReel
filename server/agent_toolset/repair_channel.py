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
    patch_project,
    retry_project_migration,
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
        "修改 project.json（三选一）：(1) 资产 upsert（table + entries）；"
        "(2) settings 创作与模型配置（字段白名单见请求模型，与 Web 共享校验；可继承字段传 null 恢复全局，"
        "brief 传 null 清空，target_duration 与 narration_delivery 不可为 null）；"
        f"(3) overview 白名单 {list(PROJECT_OVERVIEW_FIELDS)}。"
        "资产改名请用 rename_asset；数据升级失败时仍可用。"
    ),
    request_model=PatchProjectRequest,
    migration=_REPAIR_WRITE,
    domain_key="project_patch",
    handler=patch_project,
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
        "同名冲突时整体拒绝；不影响全局资产库；升级失败时仍可用。"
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
        "将同表资产 source 合并到 target（或 characters 下 as_derivative=true 转为衍生），级联改写全部引用并将 source 媒体移入回收站。"
        "执行前须先 dry_run=true 确认影响并经用户同意；升级失败时仍可用。"
    ),
    request_model=MergeAssetRequest,
    migration=_REPAIR_WRITE,
    domain_key="asset_merge",
    handler=merge_asset,
)

RETRY_PROJECT_MIGRATION = ToolDeclaration(
    name="retry_project_migration",
    risk=ToolRisk.EDIT,
    description=(
        "重跑项目数据升级链（幂等）。修复失败明细中可经修复通道修改的问题后调用；"
        "成功返回最新 workflow_plan，失败返回带结构化 details 的 project_migration_failed。"
    ),
    request_model=NoArguments,
    migration=Exempt("修复入口本身：重跑升级链正是解除迁移阻断的途径。"),
    domain_key="migration_retry",
    handler=retry_project_migration,
)

REPAIR_CHANNEL_TOOLS = (PATCH_PROJECT, PATCH_EPISODE_META, RENAME_ASSET, MERGE_ASSET, RETRY_PROJECT_MIGRATION)

__all__ = [
    "MERGE_ASSET",
    "PATCH_EPISODE_META",
    "PATCH_PROJECT",
    "RENAME_ASSET",
    "REPAIR_CHANNEL_TOOLS",
    "RETRY_PROJECT_MIGRATION",
]
