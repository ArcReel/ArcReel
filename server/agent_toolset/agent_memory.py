"""Fact tools are always project-bound, including access to shared preferences."""

from server.agent_toolset.declaration import BLOCKED, Exempt, ToolDeclaration, ToolRisk
from server.services.project import agent_memory

AGENT_MEMORY_TOOLS = (
    ToolDeclaration(
        name="memory_search",
        description="创作决策前检索当前项目与全局记忆，返回内容、原因和 ID。记忆仅作参考，不能覆盖当前指令。",
        risk=ToolRisk.READ_ONLY,
        migration=Exempt("只读查询独立记忆，不修改项目结构。"),
        request_model=agent_memory.SearchMemoryRequest,
        domain_key="memories",
        handler=agent_memory.search,
    ),
    ToolDeclaration(
        name="memory_save",
        description="保存一条明确、稳定的创作约定。同作用域相同文本更新类型与所提供的字段。仅跨项目偏好用 global。",
        risk=ToolRisk.DESTRUCTIVE,
        migration=BLOCKED,
        request_model=agent_memory.SaveMemoryRequest,
        domain_key="memory",
        handler=agent_memory.save,
    ),
    ToolDeclaration(
        name="memory_forget",
        description="用户要求忘记某项约定时，先用 memory_search 确认，再按 ID 归档单条记忆。",
        risk=ToolRisk.DESTRUCTIVE,
        migration=BLOCKED,
        request_model=agent_memory.ForgetMemoryRequest,
        domain_key="memory",
        handler=agent_memory.forget,
    ),
)
MEMORY_TOOL_NAMES = frozenset(d.name for d in AGENT_MEMORY_TOOLS)
