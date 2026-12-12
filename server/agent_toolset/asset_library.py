"""供应商素材库工具的声明：查询关联/素材库、上传、导入选择与解除关联。"""

from server.agent_toolset.declaration import BLOCKED, Exempt, ToolDeclaration, ToolRisk
from server.services.assets.provider_assets import (
    ProviderAssetLinkRequest,
    QueryProviderAssetsRequest,
    SelectProviderLibraryAssetRequest,
    UploadToProviderAssetLibraryRequest,
    query_provider_assets,
    recheck_provider_asset_link,
    release_provider_asset_link,
    select_provider_library_asset,
    select_summary,
    upload_summary,
    upload_to_provider_asset_library,
)

QUERY_PROVIDER_ASSETS = ToolDeclaration(
    name="query_provider_assets",
    risk=ToolRisk.READ_ONLY,
    description=(
        "查询供应商素材库信息：view=links 查询指定图片当前版本的入库关联、可用账号与外部 URL 供给状态；"
        "view=library 按账号分页浏览供应商素材库已有素材（不含签名下载 URL）。只读。"
    ),
    request_model=QueryProviderAssetsRequest,
    migration=Exempt("只读版本记录、数据库关联或供应商素材列表。"),
    domain_key="provider_assets",
    handler=query_provider_assets,
)

RECHECK_PROVIDER_ASSET_LINK = ToolDeclaration(
    name="recheck_provider_asset_link",
    risk=ToolRisk.EDIT,
    description="安排后台立即复查一条入库关联，已结束的任务保持原状。",
    request_model=ProviderAssetLinkRequest,
    migration=Exempt("只更新数据库中的复查时间，不写项目文件。"),
    domain_key="provider_asset_link",
    handler=recheck_provider_asset_link,
)

UPLOAD_TO_PROVIDER_ASSET_LIBRARY = ToolDeclaration(
    name="upload_to_provider_asset_library",
    risk=ToolRisk.EDIT,
    description=(
        "将指定图片当前版本提交上传至供应商素材库（后台异步入库，立即返回 pending 任务，后续用 query_provider_assets(view=links) 查状态）。"
        "图片会发送到指定账号的第三方素材库。解除关联不会删除远端图片。"
    ),
    request_model=UploadToProviderAssetLibraryRequest,
    migration=BLOCKED,
    domain_key="provider_asset_link",
    handler=upload_to_provider_asset_library,
    summary=upload_summary,
)

SELECT_PROVIDER_LIBRARY_ASSET = ToolDeclaration(
    name="select_provider_library_asset",
    risk=ToolRisk.EDIT,
    description=(
        "将供应商素材库中已选定的 active 图片下载保存为本地资产/衍生图的新 current 版本并建立可用关联（旧版保留）。"
    ),
    request_model=SelectProviderLibraryAssetRequest,
    migration=BLOCKED,
    domain_key="provider_asset_selection",
    handler=select_provider_library_asset,
    summary=select_summary,
)

RELEASE_PROVIDER_ASSET_LINK = ToolDeclaration(
    name="release_provider_asset_link",
    risk=ToolRisk.EDIT,
    description="解除一条供应商素材库关联（不删本地图片也不删供应商远端素材）。",
    request_model=ProviderAssetLinkRequest,
    migration=Exempt("只改数据库里的关联记录，不写项目文件；迁移失败时仍须能解除失效关联。"),
    domain_key="provider_asset_link",
    handler=release_provider_asset_link,
)

ASSET_LIBRARY_TOOLS = (
    QUERY_PROVIDER_ASSETS,
    RECHECK_PROVIDER_ASSET_LINK,
    UPLOAD_TO_PROVIDER_ASSET_LIBRARY,
    SELECT_PROVIDER_LIBRARY_ASSET,
    RELEASE_PROVIDER_ASSET_LINK,
)

__all__ = [
    "ASSET_LIBRARY_TOOLS",
    "QUERY_PROVIDER_ASSETS",
    "RECHECK_PROVIDER_ASSET_LINK",
    "RELEASE_PROVIDER_ASSET_LINK",
    "SELECT_PROVIDER_LIBRARY_ASSET",
    "UPLOAD_TO_PROVIDER_ASSET_LIBRARY",
]
