"""项目入口工具的声明：列出、创建项目，上传与编辑源文。"""

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolRisk, UnscopedToolDeclaration
from server.services.project.entry import (
    CreateProjectToolRequest,
    EditSourceTextRequest,
    GetEpisodeSourceRequest,
    UploadSourceRequest,
    create_project,
    edit_source_text,
    get_episode_source,
    list_projects,
    upload_source,
)
from server.services.runtime import NoArguments

LIST_PROJECTS = UnscopedToolDeclaration(
    name="list_projects",
    risk=ToolRisk.READ_ONLY,
    description="列出当前项目根下可寻址的 ArcReel 项目（name、标题、内容模式与生成模式）。只读，无副作用。",
    request_model=NoArguments,
    domain_key="projects",
    handler=list_projects,
    session_policy="deny",
)

CREATE_PROJECT = UnscopedToolDeclaration(
    name="create_project",
    risk=ToolRisk.EDIT,
    description=(
        "新建 ArcReel 项目并写入 project.json，返回规范化 name 供后续工具寻址。"
        "同名存在时返回 project_exists；广告项目（content_mode=ad）不接受 default_duration 与宫格分镜。"
    ),
    request_model=CreateProjectToolRequest,
    domain_key="project",
    handler=create_project,
)

UPLOAD_SOURCE = ToolDeclaration(
    name="upload_source",
    risk=ToolRisk.GENERATE,
    description="追加整本原文（whole_source）或新建一集（episode）。首次导入时调用文本模型生成故事设定。修改现有集请用 edit_source_text。",
    request_model=UploadSourceRequest,
    migration=BLOCKED,
    domain_key="source",
    handler=upload_source,
)

EDIT_SOURCE_TEXT = ToolDeclaration(
    name="edit_source_text",
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=lambda req: ToolRisk.DESTRUCTIVE if req.text is not None else ToolRisk.EDIT,
    description="按 get_episode_source 返回的 revision 改本集原文。text 整段改写或 replacements 顺序替换，也可只改 source_kind。冲突请先重读。",
    request_model=EditSourceTextRequest,
    migration=BLOCKED,
    domain_key="source_change",
    handler=edit_source_text,
)

GET_EPISODE_SOURCE = ToolDeclaration(
    name="get_episode_source",
    risk=ToolRisk.READ_ONLY,
    description="读取本集原文、类型和本次编辑所需的 revision。没有原文的集也须先读。",
    request_model=GetEpisodeSourceRequest,
    migration=BLOCKED,
    domain_key="source",
    handler=get_episode_source,
)

PROJECT_ENTRY_TOOLS = (GET_EPISODE_SOURCE, LIST_PROJECTS, CREATE_PROJECT, UPLOAD_SOURCE, EDIT_SOURCE_TEXT)

__all__ = [
    "CREATE_PROJECT",
    "EDIT_SOURCE_TEXT",
    "LIST_PROJECTS",
    "PROJECT_ENTRY_TOOLS",
    "UPLOAD_SOURCE",
]
