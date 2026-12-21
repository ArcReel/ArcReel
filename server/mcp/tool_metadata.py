"""内嵌与外部 MCP 共享的风险注解和完整工具说明。"""

from typing import Literal

from mcp.types import ToolAnnotations

from server.agent_toolset.declaration import (
    MIGRATION_REFUSAL_NOTE,
    AgentToolDeclaration,
    Blocked,
    ToolDeclaration,
    ToolRisk,
)

_RISK_LABELS = {
    ToolRisk.READ_ONLY: "只读",
    ToolRisk.EDIT: "编辑",
    ToolRisk.GENERATE: "付费生成",
    ToolRisk.DESTRUCTIVE: "删除覆盖",
}

_LONG_TASK_NOTE = {
    "session": "批次到达终态后自动唤醒当前会话，无需轮询。",
    "remote": "按 poll_after_seconds 间隔调用 get_generation_status(batch_id)，直到 done=true 再读取终态结果。",
}


def tool_annotations(risk: ToolRisk) -> ToolAnnotations:
    return ToolAnnotations(
        read_only_hint=risk is ToolRisk.READ_ONLY,
        destructive_hint=risk is ToolRisk.DESTRUCTIVE,
    )


def risk_description(risk: ToolRisk, description: str) -> str:
    return f"【{_RISK_LABELS[risk]}】{description}"


def tool_description(declaration: AgentToolDeclaration, *, host: Literal["session", "remote"]) -> str:
    description = risk_description(declaration.risk, declaration.description)
    if declaration.request_risk is not None:
        description = "最高风险" + description
    if isinstance(declaration, ToolDeclaration):
        if isinstance(declaration.migration, Blocked):
            description += MIGRATION_REFUSAL_NOTE
        if declaration.long_task:
            description += "\n\n提交后立即返回批次句柄 generation_batch。" + _LONG_TASK_NOTE[host]
            description += "可用 cancel_generation 取消排队任务。"
    return description
