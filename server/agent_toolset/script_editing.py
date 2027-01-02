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
            *(
                f"⚠️ {w.get('unit_id')}: {translate(str(w['code']))}"
                for w in result.warnings
                if "key" not in w and "code" in w
            ),
        ]
        return "\n".join(lines)
    if not result.problems:
        return "patch_episode_script 失败"
    problem = result.problems[0]
    locations = ", ".join(
        ".".join(str(part) for part in location.path) for location in problem.locations if location.path
    )
    return (
        f"patch_episode_script 失败: code={problem.code}, operation_index={problem.operation_index}, "
        f"reason={problem.reason}, unit_id={problem.unit_id}, location={locations or None}, action={problem.action}, revision={result.revision}"
    )


def _script_patch_error_code(result: ScriptPatchResult) -> str | None:
    if result.success:
        return None
    return result.problems[0].code if result.problems else "tool_error"


def _patch_risk(request: PatchEpisodeScriptRequest) -> ToolRisk:
    return ToolRisk.highest(
        ToolRisk.DESTRUCTIVE if item.op in {"replace", "remove", "undo", "restore"} else ToolRisk.EDIT
        for item in request.operations
    )


PATCH_EPISODE_SCRIPT = ToolDeclaration(
    name="patch_episode_script",
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=_patch_risk,
    description=(
        "以 get_episode_script 返回的整数 revision 作为 base_revision。首次 append 可在无稿时建稿。支持 append / update / insert / move / remove / split；update 可用 fields 整字段改写或用 replacements 按 old_text -> new_text 精确局部替换字符串字段。整集覆盖 replace、undo、restore 须单独提交。"
        '分镜图连戏时，shot_reference 填 "previous" 固定引用上一镜、{"episode":1,"shot_id":"E1S01"} 指定同项目镜头，或 null 清除。'
        "任一校验失败整批零写入并返回 problems（含 code、operation_index、location 与 action）；"
        "reference_views 以角色名或角色名/造型名为键，每项按顺序选 1–2 个 front、closeup、side、back，传 null 清空。改了提示词或参考视图的条目列在 regeneration_required_ids，remove 条目进回收站。"
    ),
    request_model=PatchEpisodeScriptRequest,
    migration=BLOCKED,
    domain_key="script_patch",
    handler=patch_episode_script,
    summary=_script_patch_summary,
    is_error=lambda result: not result.success,
    error_code=_script_patch_error_code,
)


SCRIPT_EDITING_TOOLS = (PATCH_EPISODE_SCRIPT,)

__all__ = ["PATCH_EPISODE_SCRIPT", "SCRIPT_EDITING_TOOLS"]
