"""项目入口工具的声明：列出、创建项目，上传与编辑源文。"""

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolRisk, UnscopedToolDeclaration
from server.services.project.entry import (
    CreateProjectToolRequest,
    EditSourceTextRequest,
    UploadSourceRequest,
    create_project,
    edit_source_text,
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
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=lambda req: ToolRisk.DESTRUCTIVE if req.on_conflict == "replace" else ToolRisk.EDIT,
    description=(
        "将文本源文规范化为 UTF-8 写入 source/ 并登记：role=whole_source 登记整本源文（.txt/.md），"
        "role=episode 新建自带原文的集。替换整本源文若波及已切出集，先返回 confirmation_required 与 impact/revision，用户确认后带同一 revision 重调。"
    ),
    request_model=UploadSourceRequest,
    migration=BLOCKED,
    domain_key="source",
    handler=upload_source,
)

EDIT_SOURCE_TEXT = ToolDeclaration(
    name="edit_source_text",
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=lambda req: ToolRisk.DESTRUCTIVE if req.text is not None else ToolRisk.EDIT,
    description=(
        "按片段替换或整段改写已登记源文（filename 改整本源文，episode_id 改自带/无原文集；切出集须改对应整本源文件）。"
        "改整本源文若波及切出集，先返回 confirmation_required 与 impact/revision，用户确认后带同一 revision 重调。"
    ),
    request_model=EditSourceTextRequest,
    migration=BLOCKED,
    domain_key="source_change",
    handler=edit_source_text,
)

PROJECT_ENTRY_TOOLS = (LIST_PROJECTS, CREATE_PROJECT, UPLOAD_SOURCE, EDIT_SOURCE_TEXT)

__all__ = [
    "CREATE_PROJECT",
    "EDIT_SOURCE_TEXT",
    "LIST_PROJECTS",
    "PROJECT_ENTRY_TOOLS",
    "UPLOAD_SOURCE",
]
