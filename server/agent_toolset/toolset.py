"""已声明的 Agent 工具，以及由声明派生的工具名集合与迁移阻断集合。"""

from server.agent_toolset.agent_memory import AGENT_MEMORY_TOOLS
from server.agent_toolset.asset_library import ASSET_LIBRARY_TOOLS
from server.agent_toolset.content_read import CONTENT_READ_TOOLS
from server.agent_toolset.declaration import AgentToolDeclaration, Blocked, ToolDeclaration, UnscopedToolDeclaration
from server.agent_toolset.director import DIRECTOR_TOOLS
from server.agent_toolset.edit_timelines import EDIT_TIMELINE_TOOLS
from server.agent_toolset.episode_planning import EPISODE_PLANNING_TOOLS
from server.agent_toolset.final_cuts import FINAL_CUT_TOOLS
from server.agent_toolset.generation_batches import GENERATION_BATCH_TOOLS
from server.agent_toolset.global_asset_library import GLOBAL_ASSET_LIBRARY_TOOLS
from server.agent_toolset.grid_storyboards import GRID_STORYBOARD_TOOLS
from server.agent_toolset.image_review import IMAGE_REVIEW_TOOLS
from server.agent_toolset.jianying_drafts import JIANYING_DRAFT_TOOLS
from server.agent_toolset.media_generation import MEDIA_GENERATION_TOOLS
from server.agent_toolset.orientation import ORIENTATION_TOOLS
from server.agent_toolset.project_assets import PROJECT_ASSET_TOOLS
from server.agent_toolset.project_entry import PROJECT_ENTRY_TOOLS
from server.agent_toolset.project_trash import PROJECT_TRASH_TOOLS
from server.agent_toolset.repair_channel import REPAIR_CHANNEL_TOOLS
from server.agent_toolset.resource_versions import RESOURCE_VERSION_TOOLS
from server.agent_toolset.script_authoring import SCRIPT_AUTHORING_TOOLS
from server.agent_toolset.script_editing import SCRIPT_EDITING_TOOLS
from server.agent_toolset.video_review import VIDEO_REVIEW_TOOLS
from server.agent_toolset.voice_samples import VOICE_SAMPLE_TOOLS
from server.agent_toolset.workflow_completion import WORKFLOW_COMPLETION_TOOLS

AGENT_TOOLSET: tuple[AgentToolDeclaration, ...] = (
    *PROJECT_ENTRY_TOOLS,
    *ORIENTATION_TOOLS,
    *GENERATION_BATCH_TOOLS,
    *CONTENT_READ_TOOLS,
    *MEDIA_GENERATION_TOOLS,
    *VOICE_SAMPLE_TOOLS,
    *GRID_STORYBOARD_TOOLS,
    *DIRECTOR_TOOLS,
    *IMAGE_REVIEW_TOOLS,
    *PROJECT_ASSET_TOOLS,
    *GLOBAL_ASSET_LIBRARY_TOOLS,
    *ASSET_LIBRARY_TOOLS,
    *RESOURCE_VERSION_TOOLS,
    *VIDEO_REVIEW_TOOLS,
    *EDIT_TIMELINE_TOOLS,
    *FINAL_CUT_TOOLS,
    *JIANYING_DRAFT_TOOLS,
    *SCRIPT_AUTHORING_TOOLS,
    *REPAIR_CHANNEL_TOOLS,
    *SCRIPT_EDITING_TOOLS,
    *EPISODE_PLANNING_TOOLS,
    *WORKFLOW_COMPLETION_TOOLS,
    *PROJECT_TRASH_TOOLS,
    *AGENT_MEMORY_TOOLS,
)

ARCREEL_MCP_TOOL_IDS: tuple[str, ...] = tuple(declaration.name for declaration in AGENT_TOOLSET)

MIGRATION_BLOCKED_TOOL_IDS: frozenset[str] = frozenset(
    declaration.name
    for declaration in AGENT_TOOLSET
    if isinstance(declaration, ToolDeclaration) and isinstance(declaration.migration, Blocked)
)


def is_session_allowed(declaration: AgentToolDeclaration) -> bool:
    """会话级 MCP 是否挂载该工具：项目作用域工具一律挂载，无作用域工具按 ``session_policy`` 准入。"""
    return not isinstance(declaration, UnscopedToolDeclaration) or declaration.session_policy == "allow"


def is_review_allowed(declaration: AgentToolDeclaration) -> bool:
    """``role="review"`` 子会话是否挂载该工具：仅会话可用的只读工具。"""
    return declaration.read_only and is_session_allowed(declaration)


READ_ONLY_TOOL_IDS: frozenset[str] = frozenset(
    declaration.name for declaration in AGENT_TOOLSET if declaration.read_only
)

SESSION_ALLOWED_TOOL_IDS: frozenset[str] = frozenset(
    declaration.name for declaration in AGENT_TOOLSET if is_session_allowed(declaration)
)

SESSION_DENIED_UNSCOPED_TOOL_IDS: frozenset[str] = frozenset(
    declaration.name for declaration in AGENT_TOOLSET if not is_session_allowed(declaration)
)

REVIEW_ROLE_TOOL_IDS: frozenset[str] = frozenset(
    declaration.name for declaration in AGENT_TOOLSET if is_review_allowed(declaration)
)

if len(set(ARCREEL_MCP_TOOL_IDS)) != len(ARCREEL_MCP_TOOL_IDS):
    raise RuntimeError("Agent 工具集中存在重名声明")

if any(isinstance(d, ToolDeclaration) and d.long_task and d.read_only for d in AGENT_TOOLSET):
    raise RuntimeError("生成类长任务禁止声明为只读工具")

__all__ = [
    "AGENT_TOOLSET",
    "ARCREEL_MCP_TOOL_IDS",
    "MIGRATION_BLOCKED_TOOL_IDS",
    "READ_ONLY_TOOL_IDS",
    "REVIEW_ROLE_TOOL_IDS",
    "SESSION_ALLOWED_TOOL_IDS",
    "SESSION_DENIED_UNSCOPED_TOOL_IDS",
    "is_review_allowed",
    "is_session_allowed",
]
