"""项目入口工具的声明：列出、创建项目，上传与编辑源文。"""

from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolRisk, UnscopedToolDeclaration
from server.services.project.entry import (
    CreateProjectToolRequest,
    CutEpisodesRequest,
    EditSourceTextRequest,
    GetEpisodeSourceRequest,
    ReadSourceWindowRequest,
    UploadSourceRequest,
    create_project,
    cut_source_episodes,
    edit_source_text,
    get_episode_source,
    list_projects,
    read_whole_source_window,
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
    risk=ToolRisk.EDIT,
    description="追加整本原文（whole_source）或新建一集（episode）。仅保存原文，不调用模型。整本用 read_source_window 读取后用 cut_episodes 切分。修改现有集请用 edit_source_text。",
    request_model=UploadSourceRequest,
    migration=BLOCKED,
    domain_key="source",
    handler=upload_source,
)

READ_SOURCE_WINDOW = ToolDeclaration(
    name="read_source_window",
    risk=ToolRisk.READ_ONLY,
    description="读取首个待切整本原文文件的窗口。offset、total_length 和 remaining_ranges 按文件内 Unicode 码点计。next_cursor 为空表示到达文件末尾，读取不推进切分进度。",
    request_model=ReadSourceWindowRequest,
    migration=BLOCKED,
    domain_key="source_window",
    handler=read_whole_source_window,
)

CUT_EPISODES = ToolDeclaration(
    name="cut_episodes",
    risk=ToolRisk.EDIT,
    description="用 read_source_window 的 revision 和文件内绝对终点一次切出多集独立原文。任一集无效则整批回滚。成功后重读窗口。无需模型。",
    request_model=CutEpisodesRequest,
    migration=BLOCKED,
    domain_key="source_cut",
    handler=cut_source_episodes,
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

PROJECT_ENTRY_TOOLS = (
    GET_EPISODE_SOURCE,
    LIST_PROJECTS,
    CREATE_PROJECT,
    UPLOAD_SOURCE,
    READ_SOURCE_WINDOW,
    CUT_EPISODES,
    EDIT_SOURCE_TEXT,
)

__all__ = [
    "CREATE_PROJECT",
    "CUT_EPISODES",
    "EDIT_SOURCE_TEXT",
    "LIST_PROJECTS",
    "PROJECT_ENTRY_TOOLS",
    "READ_SOURCE_WINDOW",
    "UPLOAD_SOURCE",
]
