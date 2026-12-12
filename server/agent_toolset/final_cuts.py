"""成片工具的声明：把剪辑时间线渲染成成片。"""

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolRisk
from server.services.presentation.final_cuts import (
    RenderFinalCutRequest,
    final_cut_projection,
    final_cut_summary,
    render_final_cut,
)

RENDER_FINAL_CUT = ToolDeclaration(
    name="render_final_cut",
    risk=ToolRisk.EDIT,
    description=(
        "使用本机随包 ffmpeg 将剪辑时间线渲染为成片并登记下载链接（不付费；仅在创作者要求出片时调用）。"
        "按 narration 与 burn_subtitles 区分版本并存；存在适用 blocking 级 issue 时提交前拒绝并列出 issues。"
    ),
    request_model=RenderFinalCutRequest,
    migration=BLOCKED,
    domain_key="final_cut",
    handler=render_final_cut,
    long_task=True,
    summary=final_cut_summary,
    projection=final_cut_projection,
)

FINAL_CUT_TOOLS = (RENDER_FINAL_CUT,)

__all__ = ["FINAL_CUT_TOOLS", "RENDER_FINAL_CUT"]
