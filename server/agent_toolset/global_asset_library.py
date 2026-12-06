"""本地全局资产库复用工具的声明（严格限定本地跨项目复用，绝不触发供应商素材库上传，ADR 0114）。"""

from __future__ import annotations

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, UnscopedToolDeclaration
from server.media_tools.global_asset_library import (
    ApplyGlobalAssetsRequest,
    ListGlobalAssetsRequest,
    SaveAssetToGlobalLibraryRequest,
    apply_global_assets,
    apply_global_assets_summary,
    list_global_assets,
    save_asset_to_global_library,
    save_asset_to_global_library_summary,
)

LIST_GLOBAL_ASSETS = UnscopedToolDeclaration(
    name="list_global_assets",
    description=(
        "浏览本地全局资产库（character / scene / prop / product 及衍生），支持按类型与关键词分页检索。"
        "仅限本地跨项目复用，不涉及供应商素材库。只读。"
    ),
    request_model=ListGlobalAssetsRequest,
    domain_key="global_assets",
    handler=list_global_assets,
    read_only=True,
    session_policy="allow",
)

APPLY_GLOBAL_ASSETS = ToolDeclaration(
    name="apply_global_assets",
    description=(
        "将本地全局资产库中的指定资产（含图片、衍生图与角色参考音频）应用到当前项目，支持 skip / overwrite / rename 冲突策略。"
        "仅限本地跨项目复用，不触发任何供应商素材库上传（ADR 0114）。"
    ),
    request_model=ApplyGlobalAssetsRequest,
    migration=BLOCKED,
    domain_key="global_asset_apply",
    handler=apply_global_assets,
    summary=apply_global_assets_summary,
)

SAVE_ASSET_TO_GLOBAL_LIBRARY = ToolDeclaration(
    name="save_asset_to_global_library",
    description=(
        "将当前项目的指定资产（含当前资产图、衍生与角色参考音频）保存到本地全局资产库供跨项目复用。"
        "严格仅存本地全局库，绝不上传或提交至任何供应商素材库（供应商入库须经用户明确要求调用 upload_to_provider_asset_library，ADR 0114）。"
    ),
    request_model=SaveAssetToGlobalLibraryRequest,
    migration=BLOCKED,
    domain_key="global_asset_save",
    handler=save_asset_to_global_library,
    summary=save_asset_to_global_library_summary,
)

GLOBAL_ASSET_LIBRARY_TOOLS = (
    LIST_GLOBAL_ASSETS,
    APPLY_GLOBAL_ASSETS,
    SAVE_ASSET_TO_GLOBAL_LIBRARY,
)

__all__ = [
    "APPLY_GLOBAL_ASSETS",
    "GLOBAL_ASSET_LIBRARY_TOOLS",
    "LIST_GLOBAL_ASSETS",
    "SAVE_ASSET_TO_GLOBAL_LIBRARY",
]
