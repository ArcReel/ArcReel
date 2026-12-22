"""供应商素材库工具的声明：查询关联/素材库、上传、导入选择与解除关联。"""

from server.agent_toolset.declaration import BLOCKED, Exempt, ToolDeclaration, ToolRisk
from server.services.assets.provider_assets import (
    ProviderAssetLinkRequest,
    QueryProviderAssetsRequest,
    SelectProviderLibraryAssetRequest,
    UploadToProviderAssetLibraryRequest,
    query_provider_assets,
    select_provider_library_asset,
    select_summary,
    update_provider_asset_link,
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

UPDATE_PROVIDER_ASSET_LINK = ToolDeclaration(
    name="update_provider_asset_link",
    risk=ToolRisk.EDIT,
    description="按 link_id 复查入库状态或解除关联，不删除两侧图片。",
    request_model=ProviderAssetLinkRequest,
    migration=Exempt("只更新数据库中的关联或复查时间，不写项目文件。"),
    domain_key="provider_asset_link",
    handler=update_provider_asset_link,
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

ASSET_LIBRARY_TOOLS = (
    QUERY_PROVIDER_ASSETS,
    UPDATE_PROVIDER_ASSET_LINK,
    UPLOAD_TO_PROVIDER_ASSET_LIBRARY,
    SELECT_PROVIDER_LIBRARY_ASSET,
)

__all__ = [
    "ASSET_LIBRARY_TOOLS",
    "QUERY_PROVIDER_ASSETS",
    "SELECT_PROVIDER_LIBRARY_ASSET",
    "UPDATE_PROVIDER_ASSET_LINK",
    "UPLOAD_TO_PROVIDER_ASSET_LIBRARY",
]
