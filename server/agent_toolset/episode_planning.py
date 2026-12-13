"""分集规划与集生命周期工具的声明：分集规划、集增删调序/空白脚本。"""

from typing import Any

from lib.generation.generation_batch import GenerationBatchReadModel
from server.agent_toolset.declaration import BLOCKED, TEXT_OUTPUT_TRUNCATED_NOTE, ToolDeclaration, ToolRisk
from server.agent_toolset.envelope import json_value
from server.services.episodes.planning import (
    ManageEpisodeRequest,
    PlanEpisodesRequest,
    PlanEpisodesResult,
    manage_episode,
    plan_episodes,
)
from server.services.episodes.writing import RedoScriptRequest, WriteScriptRequest, write_script

WRITE_SCRIPT = ToolDeclaration(
    name="write_script",
    risk=ToolRisk.GENERATE,
    description="直连文本模型按本集原文逐镜写入正式脚本和视觉提示词。已有稿只补缺，中断后用同一工具续写。返回批次，可查询进度。",
    request_model=WriteScriptRequest,
    migration=BLOCKED,
    domain_key="generation_batch",
    handler=write_script,
    long_task=True,
)

REDO_SCRIPT = ToolDeclaration(
    name="redo_script",
    risk=ToolRisk.DESTRUCTIVE,
    description="重做整集脚本，调用付费文本模型，首镜写成时替换已有镜头。base_revision 取自 get_episode_script。只想续写时使用 write_script。",
    request_model=RedoScriptRequest,
    migration=BLOCKED,
    domain_key="generation_batch",
    handler=write_script,
    long_task=True,
)


def _plan_structured(value: PlanEpisodesResult | GenerationBatchReadModel) -> dict[str, Any]:
    """批次句柄投到 ``generation_batch``，规划完成的分集摘要投到 ``episode_plan``。"""
    if isinstance(value, GenerationBatchReadModel):
        return {"generation_batch": json_value(value)}
    return {"episode_plan": json_value(value)}


PLAN_EPISODES = ToolDeclaration(
    name="plan_episodes",
    risk=ToolRisk.GENERATE,
    description=(
        "按整本源文文件清单读取下一 50000 字符窗口，调用文本模型切分完整剧情弧的分集并保存独立的本集原文。"
        "instructions 不持久化，多批规划每批均须带上，只处理上次切分位置后的余段。" + TEXT_OUTPUT_TRUNCATED_NOTE
    ),
    request_model=PlanEpisodesRequest,
    migration=BLOCKED,
    domain_key="episode_plan",
    handler=plan_episodes,
    long_task=True,
    projection=_plan_structured,
)

MANAGE_EPISODE = ToolDeclaration(
    name="manage_episode",
    risk=ToolRisk.DESTRUCTIVE,
    request_risk=lambda req: ToolRisk.DESTRUCTIVE if req.action == "delete" else ToolRisk.EDIT,
    description=(
        "管理集生命周期：action=create 新建集（可带 title / hook / source_text / after）、"
        "action=delete 删除集（先不带 revision 预览影响清单，用户确认后带 impact.revision 重调；移入回收站，在途任务时拒绝）、"
        "action=move 调整播出顺序（after=null 移到最前）、"
        "action=start_blank_script 为无正式脚本的集建空白正式脚本。"
    ),
    request_model=ManageEpisodeRequest,
    migration=BLOCKED,
    domain_key="episode",
    handler=manage_episode,
)

EPISODE_PLANNING_TOOLS = (PLAN_EPISODES, MANAGE_EPISODE, WRITE_SCRIPT, REDO_SCRIPT)

__all__ = ["EPISODE_PLANNING_TOOLS", "MANAGE_EPISODE", "PLAN_EPISODES"]
