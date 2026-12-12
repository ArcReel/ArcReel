"""双作用域 LLM Wiki 记忆工具的宿主无关声明（项目记忆 + 用户记忆）。"""

from server.agent_toolset.declaration import BLOCKED, Exempt, ToolDeclaration, ToolRisk, UnscopedToolDeclaration
from server.services.project.agent_memory import (
    DeleteMemoryRequest,
    ListMemoryRequest,
    ReadMemoryRequest,
    SearchMemoryRequest,
    WriteMemoryRequest,
    delete_project_memory,
    delete_user_memory,
    list_project_memory,
    list_user_memory,
    read_project_memory,
    read_user_memory,
    search_project_memory,
    search_user_memory,
    write_project_memory,
    write_user_memory,
)


def _write_risk(request: WriteMemoryRequest) -> ToolRisk:
    return ToolRisk.DESTRUCTIVE if request.mode == "replace" else ToolRisk.EDIT


LIST_PROJECT_MEMORY = ToolDeclaration(
    name="list_project_memory",
    risk=ToolRisk.READ_ONLY,
    description=(
        "列出当前项目的 LLM Wiki 记忆概览：主索引（index.md 优先，兼容 MEMORY.md）统计与摘要、"
        "log.md 变更日志状态以及全部主题页面的元数据与 [[wiki-links]] 互链。只读，零外部密钥依赖。"
    ),
    request_model=ListMemoryRequest,
    migration=Exempt("只读：项目记忆位于项目私有区，不读写结构数据或产物清单。"),
    domain_key="project_memory",
    handler=list_project_memory,
)

SEARCH_PROJECT_MEMORY = ToolDeclaration(
    name="search_project_memory",
    risk=ToolRisk.READ_ONLY,
    description=(
        "全文检索当前项目的 LLM Wiki 记忆（自动与磁盘 Markdown 同步，必要时传 rebuild=true 全量重建，"
        "返回命中文件名、行号、上下文片段与 [[wiki-links]]）。只读，零外部密钥依赖。"
    ),
    request_model=SearchMemoryRequest,
    migration=Exempt("只读：项目记忆检索仅同步可重建的派生检索索引。"),
    domain_key="project_memory_search",
    handler=search_project_memory,
)

READ_PROJECT_MEMORY = ToolDeclaration(
    name="read_project_memory",
    risk=ToolRisk.READ_ONLY,
    description="读取当前项目记忆 Wiki 中的单个 Markdown 页面（如 index.md、log.md、MEMORY.md 或主题页），返回正文、frontmatter 与 [[wiki-links]]。只读。",
    request_model=ReadMemoryRequest,
    migration=Exempt("只读：读取单个项目记忆 Markdown 页面。"),
    domain_key="project_memory_file",
    handler=read_project_memory,
)

WRITE_PROJECT_MEMORY = ToolDeclaration(
    name="write_project_memory",
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=_write_risk,
    description=(
        "创建、更新（mode='replace'）或追加（mode='append'，适用于 log.md）当前项目记忆 Wiki 的 Markdown 页面，"
        "并立即刷新检索索引。支持 YAML frontmatter 与 [[wiki-links]] 互链。"
    ),
    request_model=WriteMemoryRequest,
    migration=BLOCKED,
    domain_key="project_memory_file",
    handler=write_project_memory,
)

DELETE_PROJECT_MEMORY = ToolDeclaration(
    name="delete_project_memory",
    risk=ToolRisk.DESTRUCTIVE,
    description="删除当前项目记忆 Wiki 中的单个 Markdown 页面：文件移入项目回收站（30 天内可用 restore_trash_record 恢复）并立即更新检索索引。",
    request_model=DeleteMemoryRequest,
    migration=BLOCKED,
    domain_key="project_memory_file",
    handler=delete_project_memory,
)

LIST_USER_MEMORY = UnscopedToolDeclaration(
    name="list_user_memory",
    risk=ToolRisk.READ_ONLY,
    description=(
        "列出当前创作者跨项目共享的用户 LLM Wiki 记忆概览：主索引（index.md 优先，兼容 MEMORY.md）统计与摘要、"
        "log.md 变更日志状态以及全部主题页面的元数据与 [[wiki-links]] 互链。只读，零外部密钥依赖。"
    ),
    request_model=ListMemoryRequest,
    domain_key="user_memory",
    handler=list_user_memory,
    session_policy="allow",
)

SEARCH_USER_MEMORY = UnscopedToolDeclaration(
    name="search_user_memory",
    risk=ToolRisk.READ_ONLY,
    description=(
        "全文检索当前创作者跨项目共享的用户 LLM Wiki 记忆（自动与磁盘 Markdown 同步，必要时传 rebuild=true 全量重建，"
        "返回命中文件名、行号、上下文片段与 [[wiki-links]]）。只读，零外部密钥依赖。"
    ),
    request_model=SearchMemoryRequest,
    domain_key="user_memory_search",
    handler=search_user_memory,
    session_policy="allow",
)

READ_USER_MEMORY = UnscopedToolDeclaration(
    name="read_user_memory",
    risk=ToolRisk.READ_ONLY,
    description="读取当前创作者用户记忆 Wiki 中的单个 Markdown 页面（如 index.md、log.md、MEMORY.md 或主题页），返回正文、frontmatter 与 [[wiki-links]]。只读。",
    request_model=ReadMemoryRequest,
    domain_key="user_memory_file",
    handler=read_user_memory,
    session_policy="allow",
)

WRITE_USER_MEMORY = UnscopedToolDeclaration(
    name="write_user_memory",
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=_write_risk,
    description=(
        "创建、更新（mode='replace'）或追加（mode='append'，适用于 log.md）当前创作者跨项目共享的用户记忆 Wiki Markdown 页面，"
        "并立即刷新检索索引。支持 YAML frontmatter 与 [[wiki-links]] 互链。"
    ),
    request_model=WriteMemoryRequest,
    domain_key="user_memory_file",
    handler=write_user_memory,
    session_policy="allow",
)

DELETE_USER_MEMORY = UnscopedToolDeclaration(
    name="delete_user_memory",
    risk=ToolRisk.DESTRUCTIVE,
    description="删除当前创作者用户记忆 Wiki 中的单个 Markdown 页面并立即更新检索索引。",
    request_model=DeleteMemoryRequest,
    domain_key="user_memory_file",
    handler=delete_user_memory,
    session_policy="allow",
)

AGENT_MEMORY_TOOLS = (
    LIST_PROJECT_MEMORY,
    SEARCH_PROJECT_MEMORY,
    READ_PROJECT_MEMORY,
    WRITE_PROJECT_MEMORY,
    DELETE_PROJECT_MEMORY,
    LIST_USER_MEMORY,
    SEARCH_USER_MEMORY,
    READ_USER_MEMORY,
    WRITE_USER_MEMORY,
    DELETE_USER_MEMORY,
)

__all__ = [
    "AGENT_MEMORY_TOOLS",
    "DELETE_PROJECT_MEMORY",
    "DELETE_USER_MEMORY",
    "LIST_PROJECT_MEMORY",
    "LIST_USER_MEMORY",
    "READ_PROJECT_MEMORY",
    "READ_USER_MEMORY",
    "SEARCH_PROJECT_MEMORY",
    "SEARCH_USER_MEMORY",
    "WRITE_PROJECT_MEMORY",
    "WRITE_USER_MEMORY",
]
