"""分集规划工具的声明：规划下一源文窗口的分集，以及把账本退回未规划状态。"""

from __future__ import annotations

from typing import Any

from lib.generation.generation_batch import GenerationBatchReadModel
from server.agent_toolset.declaration import BLOCKED, TEXT_OUTPUT_TRUNCATED_NOTE, ToolDeclaration
from server.agent_toolset.envelope import json_value
from server.tool_runtime import (
    PlanEpisodesRequest,
    PlanEpisodesResult,
    ResetEpisodePlanningRequest,
    plan_episodes,
    reset_episode_planning,
)


def _plan_structured(value: PlanEpisodesResult | GenerationBatchReadModel) -> dict[str, Any]:
    """批次句柄投到 ``generation_batch``，规划完成的账本摘要投到 ``episode_plan``。"""
    if isinstance(value, GenerationBatchReadModel):
        return {"generation_batch": json_value(value)}
    return {"episode_plan": json_value(value)}


PLAN_EPISODES = ToolDeclaration(
    name="plan_episodes",
    description=(
        "按整本源文文件清单读取下一 50000 字符窗口，调用文本模型切分完整剧情弧的分集并派生 source/episode_{id}.txt。"
        "instructions 不持久化，多批规划每批均须带上；源文指纹变化或存在未处理候选方案时拒绝（前者改用 reset_episode_planning 重置）。"
        + TEXT_OUTPUT_TRUNCATED_NOTE
    ),
    request_model=PlanEpisodesRequest,
    migration=BLOCKED,
    domain_key="episode_plan",
    handler=plan_episodes,
    long_task=True,
    projection=_plan_structured,
)

RESET_EPISODE_PLANNING = ToolDeclaration(
    name="reset_episode_planning",
    description=(
        "重置切自整本源文的分集账本（不调用文本模型；自带/无原文集保留）：省略 episode_id 为全量重置（零前置校验），"
        "给出 episode_id 为从该集起部分重置。波及已有产物的已消费集时先返回 confirmation_required，用户确认后带 confirm_consumed=true 重调。"
    ),
    request_model=ResetEpisodePlanningRequest,
    migration=BLOCKED,
    domain_key="episode_reset",
    handler=reset_episode_planning,
)

EPISODE_PLANNING_TOOLS = (PLAN_EPISODES, RESET_EPISODE_PLANNING)

__all__ = ["EPISODE_PLANNING_TOOLS", "PLAN_EPISODES", "RESET_EPISODE_PLANNING"]
