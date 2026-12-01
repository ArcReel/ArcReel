"""修复通道工具的声明：项目数据升级失败时仍可用的受控写入，以及重跑升级链。"""

from __future__ import annotations

from server.agent_toolset.declaration import Exempt, ToolDeclaration
from server.tool_runtime import (
    EPISODE_META_FIELDS,
    PROJECT_OVERVIEW_FIELDS,
    MergeAssetRequest,
    NoArguments,
    PatchEpisodeMetaRequest,
    PatchProjectRequest,
    RenameAssetRequest,
    merge_asset,
    patch_episode_meta,
    patch_project,
    rename_asset,
    retry_project_migration,
)

_REPAIR_WRITE = Exempt(
    "修复通道：项目数据升级失败时，只能经受控的元数据写入修好被点名的集 / 文件再重试升级；"
    "写入经结构校验，不触及剧本正文。"
)

PATCH_PROJECT = ToolDeclaration(
    name="patch_project",
    description=(
        "修改 project.json（三选一）：(1) 资产 upsert（table + entries）；"
        "(2) settings 创作与模型配置（title / style / style_template_id / clear_style_image / aspect_ratio / "
        "default_duration / target_duration / episode_target_duration / episode_target_units / grid_storyboard / "
        "video_generate_audio / speech_rate_units_per_second / source_language / brief / 配音与音色 / "
        "各媒体 *_backend、*_provider_*、text_reasoning_effort_* 与 model_settings，与 Web 共享校验；null 恢复全局）；"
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
