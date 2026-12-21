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
        description="先检索再保存一条长期创作约定。偏好改变时传入同范围的 ID 更新原条目。仅明确跨项目时用 global。",
        risk=ToolRisk.EDIT,
        migration=BLOCKED,
        request_model=agent_memory.SaveMemoryRequest,
        domain_key="memory",
        handler=agent_memory.save,
    ),
    ToolDeclaration(
        name="memory_forget",
        description="用 memory_search 核对后，按 ID 归档一条重复、过时或用户要求忘记的记忆，可在设置中恢复。",
        risk=ToolRisk.EDIT,
        migration=BLOCKED,
        request_model=agent_memory.ForgetMemoryRequest,
        domain_key="memory",
        handler=agent_memory.forget,
    ),
)
MEMORY_TOOL_NAMES = frozenset(d.name for d in AGENT_MEMORY_TOOLS)
