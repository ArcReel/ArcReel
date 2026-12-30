"""统一资源版本查看与恢复工具的声明（取代仅限视频的 select_video_version）。"""

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolRisk
from server.services.currency.resource_versions import (
    ListResourceVersionsRequest,
    RestoreResourceVersionRequest,
    list_resource_versions,
    list_resource_versions_summary,
    restore_resource_version,
    restore_resource_version_summary,
)

LIST_RESOURCE_VERSIONS = ToolDeclaration(
    name="list_resource_versions",
    risk=ToolRisk.READ_ONLY,
    description=(
        "列出版本化资源的全部历史版本与当前 current 版本号（含提示词、来源与可恢复状态）。"
        "返回已保存的百分制辅助评分 evaluation.score、评估状态 evaluation_state 和自动优选状态 selection_state。任一为 pending 时稍后再查。"
        "支持 video、character / scene / prop / product、character_derivative / scene_derivative、storyboard、grid 与 narration_audio。只读，不收费。"
    ),
    request_model=ListResourceVersionsRequest,
    migration=BLOCKED,
    domain_key="resource_versions",
    handler=list_resource_versions,
    summary=list_resource_versions_summary,
)

RESTORE_RESOURCE_VERSION = ToolDeclaration(
    name="restore_resource_version",
    risk=ToolRisk.DESTRUCTIVE,
    description=(
        "将版本化资源的 current 切换到指定历史版本号（与 Web 版本还原同一服务，同步维护产物清单与派生状态，"
        "不收费、不重生成；video / narration_audio 缺少完整还原依据的生成版本返回 request_invalid，"
        "其余非 typed 图片版本缺可解析依据时撤销 claim 并完成切回；有在途冲突时返回对应错误码）。"
        "支持 video（含支持切回手动上传的视频版本）、character / scene / prop / product、character_derivative / scene_derivative、storyboard、grid 与 narration_audio。"
    ),
    request_model=RestoreResourceVersionRequest,
    migration=BLOCKED,
    domain_key="resource_version_restore",
    handler=restore_resource_version,
    summary=restore_resource_version_summary,
)

RESOURCE_VERSION_TOOLS = (LIST_RESOURCE_VERSIONS, RESTORE_RESOURCE_VERSION)

__all__ = ["LIST_RESOURCE_VERSIONS", "RESOURCE_VERSION_TOOLS", "RESTORE_RESOURCE_VERSION"]
