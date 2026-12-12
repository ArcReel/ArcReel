"""剪映草稿工具的声明：把剪辑时间线导出成剪映草稿。"""

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolRisk
from server.services.presentation.jianying_drafts import (
    ExportJianyingDraftRequest,
    export_jianying_draft,
    jianying_draft_projection,
    jianying_draft_summary,
)

EXPORT_JIANYING_DRAFT = ToolDeclaration(
    name="export_jianying_draft",
    risk=ToolRisk.EDIT,
    description=(
        "将剪辑时间线导出为剪映草稿并登记产物（本机生成不付费；仅在创作者要求导出时调用）。"
        "存在适用 blocking 级 issue、空时间线或非 TTS 项目请求 with_narration 时提交前拒绝。"
    ),
    request_model=ExportJianyingDraftRequest,
    migration=BLOCKED,
    domain_key="jianying_draft",
    handler=export_jianying_draft,
    long_task=True,
    summary=jianying_draft_summary,
    projection=jianying_draft_projection,
)

JIANYING_DRAFT_TOOLS = (EXPORT_JIANYING_DRAFT,)

__all__ = ["EXPORT_JIANYING_DRAFT", "JIANYING_DRAFT_TOOLS"]
