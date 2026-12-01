"""统一资源版本查看与恢复工具的声明（取代仅限视频的 select_video_version）。"""

from __future__ import annotations

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration
from server.media_tools.resource_versions import (
    ListResourceVersionsRequest,
    RestoreResourceVersionRequest,
    list_resource_versions,
    list_resource_versions_summary,
    restore_resource_version,
    restore_resource_version_summary,
)

LIST_RESOURCE_VERSIONS = ToolDeclaration(
    name="list_resource_versions",
    description=(
        "列出版本化资源的全部历史版本与当前 current 版本号（含提示词、来源与可恢复状态）。"
        "当前支持 resource_type=video（自动适配分镜视频与参考视频）。只读，不收费。"
    ),
    request_model=ListResourceVersionsRequest,
    migration=BLOCKED,
    domain_key="resource_versions",
    handler=list_resource_versions,
    summary=list_resource_versions_summary,
)

RESTORE_RESOURCE_VERSION = ToolDeclaration(
    name="restore_resource_version",
    description=(
        "将版本化资源的 current 切换到指定历史版本号（与 Web 版本还原同一服务，支持切回手动上传的视频版本，"
        "不收费、不重生成；缺少完整还原依据的生成版本返回 request_invalid）。"
        "当前支持 resource_type=video，切换前可用 list_resource_versions 查看可用版本。"
    ),
    request_model=RestoreResourceVersionRequest,
    migration=BLOCKED,
    domain_key="resource_version_restore",
    handler=restore_resource_version,
    summary=restore_resource_version_summary,
)

RESOURCE_VERSION_TOOLS = (LIST_RESOURCE_VERSIONS, RESTORE_RESOURCE_VERSION)

__all__ = ["LIST_RESOURCE_VERSIONS", "RESOURCE_VERSION_TOOLS", "RESTORE_RESOURCE_VERSION"]
