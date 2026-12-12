"""项目内容读取工具的声明。"""

from server.agent_toolset.declaration import READ_CHECK, Exempt, ToolDeclaration, ToolRisk
from server.services.project.content_read import (
    EpisodeScriptRequest,
    ListProjectFilesRequest,
    ProjectFileRequest,
    get_episode_script,
    get_pending_items,
    get_project_content,
    list_project_files,
    read_project_file,
)
from server.services.runtime import NoArguments

_READ_ONLY_FILE = Exempt("只读：按路径直取项目文件，不经产物清单，也不签发写入凭据；迁移失败时仍须可读，供诊断与修复。")

GET_PROJECT_CONTENT = ToolDeclaration(
    name="get_project_content",
    risk=ToolRisk.READ_ONLY,
    description="读取 project.json 完整内容与 canonical revision（episodes[] 顺序即播出顺序，episode 为集 ID）。只读。",
    request_model=NoArguments,
    migration=_READ_ONLY_FILE,
    domain_key="project_content",
    handler=get_project_content,
)

LIST_PROJECT_FILES = ToolDeclaration(
    name="list_project_files",
    risk=ToolRisk.READ_ONLY,
    description="列出项目业务文本文件（project.json、source/、scripts/）的路径、字节数、etag 与列表 revision；scope=source 时仅列源文。只读。",
    request_model=ListProjectFilesRequest,
    migration=_READ_ONLY_FILE,
    domain_key="project_files",
    handler=list_project_files,
)

READ_PROJECT_FILE = ToolDeclaration(
    name="read_project_file",
    risk=ToolRisk.READ_ONLY,
    description="读取 list_project_files 范围内的项目业务文本文件（含 source/ 源文、project.json 等）及其 revision 与 etag。只读；编辑剧本请用对应专用读工具获取签发 revision。",
    request_model=ProjectFileRequest,
    migration=_READ_ONLY_FILE,
    domain_key="project_file",
    handler=read_project_file,
)

GET_EPISODE_SCRIPT = ToolDeclaration(
    name="get_episode_script",
    risk=ToolRisk.READ_ONLY,
    description="读取正式脚本与整数修订号，history=true 附历史列表，revision 可指定历史版本。改稿向 patch_episode_script 提交实际读到的 base_revision。只读；升级失败时不签发 revision 并返回 project_migration_failed。",
    request_model=EpisodeScriptRequest,
    migration=READ_CHECK,
    domain_key="episode_script",
    handler=get_episode_script,
)

GET_PENDING_ITEMS = ToolDeclaration(
    name="get_pending_items",
    risk=ToolRisk.READ_ONLY,
    description="按脚本、资产、分镜、剪辑顺序读取当前项目待处理清单。reason 为原因，action 为建议，按 target 定位。建议不阻止保存。",
    request_model=NoArguments,
    migration=READ_CHECK,
    domain_key="pending_items",
    handler=get_pending_items,
)

CONTENT_READ_TOOLS = (
    GET_PENDING_ITEMS,
    GET_PROJECT_CONTENT,
    LIST_PROJECT_FILES,
    READ_PROJECT_FILE,
    GET_EPISODE_SCRIPT,
)

__all__ = [
    "CONTENT_READ_TOOLS",
    "GET_EPISODE_SCRIPT",
    "GET_PENDING_ITEMS",
    "GET_PROJECT_CONTENT",
    "LIST_PROJECT_FILES",
    "READ_PROJECT_FILE",
]
