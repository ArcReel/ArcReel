"""项目内容读取工具的声明。"""

from server.agent_toolset.declaration import READ_CHECK, Exempt, ToolDeclaration, ToolRisk
from server.services.project.content_read import (
    EpisodeScriptRequest,
    ListProjectFilesRequest,
    ProjectContextRequest,
    ProjectFileRequest,
    get_episode_script,
    get_project_context,
    list_project_files,
    read_project_file,
)

_READ_ONLY_FILE = Exempt("只读：按路径直取项目文件，不经产物清单，也不签发写入凭据；迁移失败时仍须可读，供诊断与修复。")

GET_PROJECT_CONTEXT = ToolDeclaration(
    name="get_project_context",
    risk=ToolRisk.READ_ONLY,
    description=(
        "读取当前项目概览、按播出顺序排列的分集、资产摘要和待处理清单。"
        "清单按脚本、资产、分镜、剪辑排序，reason 说明原因，action 给出建议，target 定位对象。"
        "用 section 选取部分内容，detail=full 可读完整 project.json。升级失败返回 project_migration_failed。"
    ),
    request_model=ProjectContextRequest,
    migration=READ_CHECK,
    domain_key="project_context",
    handler=get_project_context,
)

LIST_PROJECT_FILES = ToolDeclaration(
    name="list_project_files",
    risk=ToolRisk.READ_ONLY,
    description="列出项目业务文本文件（project.json、source/、scripts/）的路径、字节数、etag 与列表 content_digest；scope=source 时仅列源文。只读。",
    request_model=ListProjectFilesRequest,
    session_policy="deny",
    migration=_READ_ONLY_FILE,
    domain_key="project_files",
    handler=list_project_files,
)

READ_PROJECT_FILE = ToolDeclaration(
    name="read_project_file",
    risk=ToolRisk.READ_ONLY,
    description="读取 list_project_files 范围内的项目业务文本文件（含 source/ 源文、project.json 等）及其内容摘要 content_digest 与原始字节 etag。只读；编辑剧本请用对应专用读工具获取签发 revision。",
    request_model=ProjectFileRequest,
    session_policy="deny",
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

CONTENT_READ_TOOLS = (
    GET_PROJECT_CONTEXT,
    LIST_PROJECT_FILES,
    READ_PROJECT_FILE,
    GET_EPISODE_SCRIPT,
)

__all__ = [
    "CONTENT_READ_TOOLS",
    "GET_EPISODE_SCRIPT",
    "GET_PROJECT_CONTEXT",
    "LIST_PROJECT_FILES",
    "READ_PROJECT_FILE",
]
