"""供应商素材库工具的声明：查询关联/素材库、上传、导入选择与解除关联（ADR 0114）。"""

from __future__ import annotations

from server.agent_toolset.declaration import BLOCKED, Exempt, ToolDeclaration
from server.media_tools.provider_assets import (
    QueryProviderAssetsRequest,
    ReleaseProviderAssetLinkRequest,
    SelectProviderLibraryAssetRequest,
    UploadToProviderAssetLibraryRequest,
    query_provider_assets,
    release_provider_asset_link,
    select_provider_library_asset,
    select_summary,
    upload_summary,
    upload_to_provider_asset_library,
)

QUERY_PROVIDER_ASSETS = ToolDeclaration(
    name="query_provider_assets",
    description=(
        "查询供应商素材库信息：view=links 查询指定图片当前版本的入库关联、可用账号与外部 URL 供给状态（recheck=true 触发后台复查）；"
        "view=library 按账号分页浏览供应商素材库已有素材（不含签名下载 URL）。只读。"
    ),
    request_model=QueryProviderAssetsRequest,
    migration=Exempt("只读版本记录、数据库关联或供应商素材列表；recheck 仅刷新数据库下次查询时间，不写项目文件。"),
    domain_key="provider_assets",
    handler=query_provider_assets,
)

UPLOAD_TO_PROVIDER_ASSET_LIBRARY = ToolDeclaration(
    name="upload_to_provider_asset_library",
    description=(
        "将指定图片当前版本提交上传至供应商素材库（后台异步入库，立即返回 pending 任务，后续用 query_provider_assets(view=links) 查状态）。"
        "严禁自行上传：仅在用户明确要求上传时调用并传 user_requested=true（ADR 0114）。"
    ),
    request_model=UploadToProviderAssetLibraryRequest,
    migration=BLOCKED,
    domain_key="provider_asset_link",
    handler=upload_to_provider_asset_library,
    summary=upload_summary,
)

SELECT_PROVIDER_LIBRARY_ASSET = ToolDeclaration(
    name="select_provider_library_asset",
    description=(
        "将供应商素材库中已选定的 active 图片下载保存为本地资产/衍生图的新 current 版本并建立可用关联（旧版保留）。"
        "仅在用户明确选定素材时调用。"
    ),
    request_model=SelectProviderLibraryAssetRequest,
    migration=BLOCKED,
    domain_key="provider_asset_selection",
    handler=select_provider_library_asset,
    summary=select_summary,
)

RELEASE_PROVIDER_ASSET_LINK = ToolDeclaration(
    name="release_provider_asset_link",
    description="解除一条供应商素材库关联（不删本地图片也不删供应商远端素材，仅在用户同意后调用）。",
    request_model=ReleaseProviderAssetLinkRequest,
    migration=Exempt("只改数据库里的关联记录，不写项目文件；迁移失败时仍须能解除失效关联。"),
    domain_key="provider_asset_link",
    handler=release_provider_asset_link,
)

ASSET_LIBRARY_TOOLS = (
    QUERY_PROVIDER_ASSETS,
    UPLOAD_TO_PROVIDER_ASSET_LIBRARY,
    SELECT_PROVIDER_LIBRARY_ASSET,
    RELEASE_PROVIDER_ASSET_LINK,
)

__all__ = [
    "ASSET_LIBRARY_TOOLS",
    "QUERY_PROVIDER_ASSETS",
    "RELEASE_PROVIDER_ASSET_LINK",
    "SELECT_PROVIDER_LIBRARY_ASSET",
    "UPLOAD_TO_PROVIDER_ASSET_LIBRARY",
]
