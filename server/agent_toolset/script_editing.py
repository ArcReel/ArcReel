"""正式剧本编辑工具的声明。"""

from lib.i18n import _ as translate
from lib.script.storyboard_mentions import render_storyboard_mention_warnings
from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolRisk
from server.services.episodes.script_editing import (
    PatchEpisodeScriptRequest,
    ScriptPatchResult,
    patch_episode_script,
)


def _script_patch_summary(result: ScriptPatchResult) -> str:
    if result.success:
        lines = [
            f"✅ patch_episode_script 已原子提交；revision={result.revision}；"
            f"affected_ids={', '.join(result.affected_ids) or '无'}",
            *(
                f"⚠️ {line}"
                for line in render_storyboard_mention_warnings([w for w in result.warnings if "key" in w], translate)
            ),
        ]
        if result.regeneration_required_ids:
            lines.append(
                f"⚠️ 改了 prompt 的分镜（{', '.join(result.regeneration_required_ids)}）须紧接着重新生成对应图/视频。"
            )
        return "\n".join(lines)
    problem = result.problems[0]
    locations = ", ".join(
        ".".join(str(part) for part in location.path) for location in problem.locations if location.path
    )
    return (
        f"patch_episode_script 失败: code={problem.code}, operation_index={problem.operation_index}, "
        f"unit_id={problem.unit_id}, location={locations or None}, action={problem.action}, revision={result.revision}"
    )


def _patch_risk(request: PatchEpisodeScriptRequest) -> ToolRisk:
    return ToolRisk.highest(
        ToolRisk.DESTRUCTIVE if item.op in {"remove", "undo", "restore", "undo_generation"} else ToolRisk.EDIT
        for item in request.operations
    )


PATCH_EPISODE_SCRIPT = ToolDeclaration(
    name="patch_episode_script",
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=_patch_risk,
    description=(
        "按 base_revision（取自 get_episode_script）原子执行正式剧本操作（update / insert / move / remove / split；undo、restore、undo_generation 须单独提交；update 嵌套字段用点号路径）。"
        "任一校验失败整批零写入并返回 problems（含 code、operation_index、location 与 action）；"
        "改了提示词的条目列在 regeneration_required_ids，remove 条目进回收站。"
    ),
    request_model=PatchEpisodeScriptRequest,
    migration=BLOCKED,
    domain_key="script_patch",
    handler=patch_episode_script,
    summary=_script_patch_summary,
    is_error=lambda result: not result.success,
)


SCRIPT_EDITING_TOOLS = (PATCH_EPISODE_SCRIPT,)

__all__ = ["PATCH_EPISODE_SCRIPT", "SCRIPT_EDITING_TOOLS"]
