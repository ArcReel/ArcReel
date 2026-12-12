"""文本生成、内容确认与草稿工具的声明。"""

from typing import Any

from lib.generation.generation_batch import GenerationBatchReadModel
from server.agent_toolset.declaration import BLOCKED, TEXT_OUTPUT_TRUNCATED_NOTE, ToolDeclaration, ToolRisk
from server.agent_toolset.envelope import json_value
from server.services.episodes.script_authoring import (
    ConfirmScriptReviewRequest,
    GenerateEpisodeScriptRequest,
    GenerateScriptPlanRequest,
    confirm_script_review,
    generate_episode_script,
    generate_script_plan,
)

_TEXT_GENERATION = "text_generation"
_GENERATION_BATCH = "generation_batch"


def _text_generation_structured(value: Any) -> dict[str, Any]:
    """批次句柄放在 ``generation_batch`` 下，生成结果与 dry_run 的 prompt 放在 ``text_generation`` 下。"""
    if isinstance(value, GenerationBatchReadModel):
        return {_GENERATION_BATCH: json_value(value)}
    return {_TEXT_GENERATION: json_value(value)}


def _script_risk(request: GenerateEpisodeScriptRequest) -> ToolRisk:
    if request.dry_run:
        return ToolRisk.READ_ONLY
    return ToolRisk.DESTRUCTIVE if request.regenerate or request.rewrite else ToolRisk.GENERATE


GENERATE_EPISODE_SCRIPT = ToolDeclaration(
    name="generate_episode_script",
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=_script_risk,
    description=(
        "付费生成正式脚本待编写条目的视觉层提示词（广告项目尚无正式脚本时整份生成）；默认只补缺失侧，保留已有内容。"
        "rewrite=true 或广告 regenerate=true 覆盖已有内容前会先返回 *_overwrite_required 与 revision，用户确认后带 overwrite_revision 重调；"
        "dry_run=true 仅返回 prompt 不入队。" + TEXT_OUTPUT_TRUNCATED_NOTE
    ),
    request_model=GenerateEpisodeScriptRequest,
    migration=BLOCKED,
    domain_key=_TEXT_GENERATION,
    handler=generate_episode_script,
    long_task=True,
    projection=_text_generation_structured,
)

GENERATE_SCRIPT_PLAN = ToolDeclaration(
    name="generate_script_plan",
    risk=ToolRisk.GENERATE,
    request_risk=lambda req: ToolRisk.READ_ONLY if req.dry_run else ToolRisk.GENERATE,
    description=(
        "按创作类型生成结构化 script_plan（剧情分镜、旁白分镜或参考视频单元）及 new_assets 决定；广告项目无 script_plan。"
        "dry_run=true 仅返回 prompt 不入队。" + TEXT_OUTPUT_TRUNCATED_NOTE
    ),
    request_model=GenerateScriptPlanRequest,
    migration=BLOCKED,
    domain_key=_TEXT_GENERATION,
    handler=generate_script_plan,
    long_task=True,
    projection=_text_generation_structured,
)

CONFIRM_SCRIPT_REVIEW = ToolDeclaration(
    name="confirm_script_review",
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=lambda req: ToolRisk.DESTRUCTIVE if req.overwrite_revision else ToolRisk.EDIT,
    description=(
        "确认本集 script_plan 转为正式脚本并登记 new_assets（仅在用户明确认可进入视觉生成后调用）。"
        "已有正式脚本时先返回 script_overwrite_required 与 revision，用户确认后带 overwrite_revision 重调。"
    ),
    request_model=ConfirmScriptReviewRequest,
    migration=BLOCKED,
    domain_key=_TEXT_GENERATION,
    handler=confirm_script_review,
)

SCRIPT_AUTHORING_TOOLS = (
    GENERATE_EPISODE_SCRIPT,
    GENERATE_SCRIPT_PLAN,
    CONFIRM_SCRIPT_REVIEW,
)

__all__ = [
    "CONFIRM_SCRIPT_REVIEW",
    "GENERATE_EPISODE_SCRIPT",
    "GENERATE_SCRIPT_PLAN",
    "SCRIPT_AUTHORING_TOOLS",
]
