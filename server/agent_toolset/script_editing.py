"""正式剧本与未确认脚本规划编辑工具的声明。"""

from pydantic import ValidationError

from lib.i18n import _ as translate
from lib.script.script_plan_patch import EDITABLE_PLAN_FIELDS, PatchScriptPlanRequest, ScriptPlanPatchResult
from lib.script.storyboard_mentions import render_storyboard_mention_warnings
from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolRisk, invalid_request_problem
from server.services.episodes.script_editing import (
    PatchEpisodeScriptRequest,
    ScriptPatchResult,
    patch_episode_script,
)
from server.services.episodes.script_plan_tools import patch_script_plan
from server.services.runtime import ToolProblem


def _script_patch_summary(result: ScriptPatchResult) -> str:
    if result.success:
        lines = [
            f"✅ patch_episode_script 已原子提交；revision={result.revision}；"
            f"affected_ids={', '.join(result.affected_ids) or '无'}",
            *(f"⚠️ {line}" for line in render_storyboard_mention_warnings(result.warnings, translate)),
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
        f"unit_id={problem.unit_id}, location={locations or None}, next_action={problem.next_action}"
    )


def _patch_risk(request: PatchEpisodeScriptRequest | PatchScriptPlanRequest) -> ToolRisk:
    return ToolRisk.highest(
        ToolRisk.DESTRUCTIVE if item.op == "remove" else ToolRisk.EDIT for item in request.operations
    )


PATCH_EPISODE_SCRIPT = ToolDeclaration(
    name="patch_episode_script",
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=_patch_risk,
    description=(
        "按 base_revision（取自 get_episode_script）原子执行正式剧本操作（update / insert / move / remove / split；update 嵌套字段用点号路径）。"
        "任一校验失败整批零写入并返回 problems（含 code、operation_index、location 与 next_action）；"
        "改了提示词的条目列在 regeneration_required_ids，remove 条目进回收站。"
    ),
    request_model=PatchEpisodeScriptRequest,
    migration=BLOCKED,
    domain_key="script_patch",
    handler=patch_episode_script,
    summary=_script_patch_summary,
    is_error=lambda result: not result.success,
)


def _plan_patch_summary(result: ScriptPlanPatchResult) -> str:
    if not result.success:
        problem = result.problems[0]
        location = ", ".join(".".join(map(str, item.path)) for item in problem.locations)
        return (
            f"patch_script_plan 失败。code={problem.code}, revision={result.revision}, "
            f"operation_index={problem.operation_index}, location={location or None}, "
            f"next_action={problem.next_action}。{problem.reason}"
        )
    return (
        f"patch_script_plan 已原子提交。revision={result.revision}，"
        f"affected_ids={', '.join(result.affected_ids) or '无'}，"
        f"确认阻断项 {len(result.blocking_issues)} 条，软违约 {len(result.soft_violations)} 条。"
    )


def _plan_patch_request_error(exc: ValidationError) -> ToolProblem:
    problem = invalid_request_problem(exc)
    for error in exc.errors():
        location = error["loc"]
        if len(location) > 1 and location[0] == "operations" and isinstance(location[1], int):
            return ToolProblem(
                problem.code,
                problem.detail,
                action="fix_operation",
                params={
                    **(problem.params or {}),
                    "operation_index": location[1],
                    "location": list(location),
                    "next_action": "fix_operation",
                },
            )
    return problem


PATCH_SCRIPT_PLAN = ToolDeclaration(
    name="patch_script_plan",
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=_patch_risk,
    description=(
        "按 base_revision（取自 get_script_plan_content）原子修改未确认 script_plan（update / insert / remove / move / split / set_title / set_new_assets）。"
        "可改字段："
        + "；".join(f"{kind}：{' / '.join(sorted(fields))}" for kind, fields in EDITABLE_PLAN_FIELDS.items())
        + "。失败零写入并返回 problems；成功同时刷新 blocking_issues 与 soft_violations。"
    ),
    request_model=PatchScriptPlanRequest,
    migration=BLOCKED,
    domain_key="script_plan_patch",
    handler=patch_script_plan,
    request_error=_plan_patch_request_error,
    summary=_plan_patch_summary,
    is_error=lambda result: not result.success,
)


SCRIPT_EDITING_TOOLS = (PATCH_EPISODE_SCRIPT, PATCH_SCRIPT_PLAN)

__all__ = ["PATCH_EPISODE_SCRIPT", "PATCH_SCRIPT_PLAN", "SCRIPT_EDITING_TOOLS"]
