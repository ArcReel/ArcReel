"""Contract coverage for the video-workflow Agent Profile.

档案是 prompt，但这里只断言**能对照代码真相源的覆盖**：受控动作与问题码枚举、产物状态枚举、
准入结论、旁白交付常量、已注册的 `mcp__arcreel__*` 工具名，以及按创作类型物化出的文件映射。
措辞不在断言范围内——服务端扩一个枚举而档案没跟上会红，改一句措辞不会。越界行为由服务端契约
与 ``AgentAccessPolicy`` 在工具边界上拒绝，不靠在测试里抄一遍 prompt 原文。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from lib.agent.profile_manifest import VALID_CONTENT_MODES, resolve_profile_files_for_mode
from lib.generation.batch_admission import DURATION_CONFIRMATION_CODE, BatchAdmissionDecision
from lib.generation.generation_result import (
    _TASK_FAILURE_ACTIONS,
    GenerationItemState,
    GenerationProblemCode,
)
from lib.workflow.workflow_rules import WORKFLOW_RULES
from lib.workflow.workflow_state import WorkflowActionType, WorkflowTarget
from server.agent_runtime.agent_access_policy import AgentAccessPolicy
from server.agent_toolset.toolset import ARCREEL_MCP_TOOL_IDS

REPO = Path(__file__).resolve().parents[4]
PROFILE = REPO / "agent_runtime_profile"
SKILL_DIR = PROFILE / ".claude" / "skills" / "video-workflow"
REFERENCES = PROFILE / ".claude" / "references"
WORKFLOW_PLAN_REFERENCE = REFERENCES / "workflow-plan.md"
GENERATION_RESULTS_REFERENCE = REFERENCES / "generation-results.md"
VIDEO_SKILL = PROFILE / ".claude" / "skills" / "generate-video" / "SKILL.md"
DISTRIBUTED_VIDEO_WORKFLOW = REPO / "skills" / "video-workflow" / "SKILL.md"

WORKFLOW_VARIANTS = ("SKILL.narration.md", "SKILL.drama.md", "SKILL.ad.md")
EPISODIC_VARIANTS = ("SKILL.narration.md", "SKILL.drama.md")

CONTROLLED_ACTIONS = tuple(action.value for action in WorkflowActionType)

RETIRED_NARRATED_VIDEO_CODES = (
    "tts_duration_endpoint_fixed",
    "video_shorter_than_tts",
    "video_duration_unavailable",
    "video_request_cost_unavailable",
    "tts_conflicts_with_active_narrated_video",
    "tts_missing",
    "tts_generating",
    "tts_stale",
    "tts_state_unavailable",
    "tts_duration_unavailable",
    "tts_not_configured",
)


def _skill(filename: str) -> str:
    return (SKILL_DIR / filename).read_text(encoding="utf-8")


def _reference(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize("filename", WORKFLOW_VARIANTS)
def test_variants_route_through_the_registered_plan_tool(filename: str) -> None:
    content = _skill(filename)

    assert "get_workflow_plan" in ARCREEL_MCP_TOOL_IDS
    assert "mcp__arcreel__get_workflow_plan" in content
    assert "mcp__arcreel__get_workflow_status" not in content


RETIRED_ORCHESTRATION_SUBAGENTS = (
    "normalize-drama-script",
    "split-narration-segments",
    "split-reference-video-units",
    "create-episode-script",
    "generate-assets",
)


def test_retired_orchestration_subagents_and_preprocessor_are_absent_from_profile() -> None:
    """5 个编排型专用子智能体已彻底撤除，仅保留只读视觉评审壳；档案与规则不得残留旧名或 preprocessor。"""

    agent_files = sorted(path.stem for path in (PROFILE / ".claude" / "agents").glob("*.md"))
    assert set(agent_files) == set(AgentAccessPolicy.READ_ONLY_SUBAGENT_TOOLS)
    for retired in RETIRED_ORCHESTRATION_SUBAGENTS:
        assert not (PROFILE / ".claude" / "agents" / f"{retired}.md").exists()

    for rule in WORKFLOW_RULES.values():
        assert not hasattr(rule, "preprocessor")

    content = "\n".join(
        path.read_text(encoding="utf-8") for path in PROFILE.rglob("*") if path.suffix in {".json", ".md", ".py"}
    )
    for forbidden in (
        "normalize-drama-script",
        "split-narration-segments",
        "split-reference-video-units",
        "create-episode-script",
        "preprocessor",
        "dispatch `generate-assets`",
        "generate-assets 子智能体",
        ".claude/agents/generate-assets.md",
    ):
        assert forbidden not in content, f"档案仍残留已撤除子智能体或 preprocessor 引用: {forbidden}"


def test_plan_reference_covers_every_controlled_action() -> None:
    content = _reference(WORKFLOW_PLAN_REFERENCE)

    for action in CONTROLLED_ACTIONS:
        assert f"`{action}`" in content, f"受控动作表缺 {action}"


def test_plan_reference_names_only_registered_mcp_tools() -> None:
    content = _reference(WORKFLOW_PLAN_REFERENCE)

    assert "mcp__arcreel__get_workflow_plan" in content
    for tool_id in ("plan_episodes", "reset_episode_planning", "patch_episode_script"):
        assert tool_id in ARCREEL_MCP_TOOL_IDS
        assert f"mcp__arcreel__{tool_id}" in content


def test_plan_reference_documents_every_target_field() -> None:
    content = _reference(WORKFLOW_PLAN_REFERENCE)

    for field in WorkflowTarget.model_fields:
        assert f"`{field}`" in content


def test_profile_no_longer_routes_a_per_request_delivery_choice() -> None:
    content = "\n".join(path.read_text(encoding="utf-8") for path in PROFILE.rglob("*.md"))

    assert "choose_narration_delivery" not in content
    assert "WorkflowPlanRequest" not in content
    assert '"narration_delivery":' not in _reference(WORKFLOW_PLAN_REFERENCE)


def test_edit_step_names_the_registered_timeline_tool() -> None:
    content = _reference(WORKFLOW_PLAN_REFERENCE)

    assert "manage_timeline" in ARCREEL_MCP_TOOL_IDS
    assert "mcp__arcreel__manage_timeline" in content


def _forbids_force(line: str) -> bool:
    """这一行点名 force 的分句都带否定词，且至少有一处。"""
    force_clauses = [clause for clause in re.split(r"[，,；;。！？!?]", line) if "force" in clause]
    return bool(force_clauses) and all(
        any(negation in clause for negation in ("不", "勿", "禁止", "别")) for clause in force_clauses
    )


def test_generate_video_waits_on_the_durable_batch_without_forcing_completed_targets() -> None:
    content = _reference(VIDEO_SKILL)

    assert "get_generation_batch" in content
    assert "poll_after_seconds" in content
    assert any("在途" in line and _forbids_force(line) for line in content.splitlines()), (
        "generate-video skill 未写明已有在途任务时不自动 force 重做"
    )


def test_preexisting_tasks_use_bounded_plan_polling() -> None:
    content = _reference(DISTRIBUTED_VIDEO_WORKFLOW)

    assert "wait_for_task" in content
    assert "max_poll_attempts" in content
    assert "get_workflow_plan" in content


def test_profile_names_no_retired_narrated_video_code() -> None:
    for code in RETIRED_NARRATED_VIDEO_CODES:
        assert code not in _TASK_FAILURE_ACTIONS
    content = "\n".join(
        path.read_text(encoding="utf-8") for path in PROFILE.rglob("*") if path.suffix in {".json", ".md", ".py"}
    )

    for code in RETIRED_NARRATED_VIDEO_CODES:
        assert code not in content, f"档案仍提到已删除的问题码 {code}"


def test_plan_reference_covers_every_admission_decision() -> None:
    content = _reference(WORKFLOW_PLAN_REFERENCE)

    for decision in BatchAdmissionDecision:
        assert decision.value in content
    assert GenerationProblemCode.BATCH_ADMISSION_WITHHELD.value in content


@pytest.mark.parametrize("filename", WORKFLOW_VARIANTS)
def test_variants_name_the_admitted_decision(filename: str) -> None:
    assert BatchAdmissionDecision.ADMITTED.value in _skill(filename)


def test_video_skill_names_the_duration_confirmation_code() -> None:
    assert DURATION_CONFIRMATION_CODE in VIDEO_SKILL.read_text(encoding="utf-8")


def test_generation_results_reference_covers_every_item_state() -> None:
    content = _reference(GENERATION_RESULTS_REFERENCE)

    for state in GenerationItemState:
        assert state.value in content


@pytest.mark.parametrize("filename", WORKFLOW_VARIANTS)
def test_variants_name_the_per_id_outcome_states(filename: str) -> None:
    content = _skill(filename)

    for state in (GenerationItemState.SUCCEEDED, GenerationItemState.FAILED, GenerationItemState.BLOCKED):
        assert state.value in content


@pytest.mark.parametrize("filename", EPISODIC_VARIANTS)
def test_episodic_variants_name_the_registered_recovery_tools(filename: str) -> None:
    content = _skill(filename)

    for tool_id in (
        "generate_videos",
        "reset_episode_planning",
        "complete_script_plan_rebuild",
        "get_episode_script",
        "patch_episode_script",
    ):
        assert tool_id in ARCREEL_MCP_TOOL_IDS
        assert f"mcp__arcreel__{tool_id}" in content


def test_ad_variant_names_the_registered_video_tools() -> None:
    content = _skill("SKILL.ad.md")

    for tool_id in ("generate_videos",):
        assert tool_id in ARCREEL_MCP_TOOL_IDS
        assert f"mcp__arcreel__{tool_id}" in content


@pytest.mark.parametrize("filename", WORKFLOW_VARIANTS)
def test_workflow_variants_force_explicit_video_targets(filename: str) -> None:
    content = _skill(filename)
    selected = content.index('"scope": "selected", "ids": requested_ids')

    assert '"force": true' in content[selected : selected + 180]


def test_profile_has_no_retired_video_tools_or_batch_resume_guidance() -> None:
    content = "\n".join(
        path.read_text(encoding="utf-8") for path in PROFILE.rglob("*") if path.suffix in {".json", ".md", ".py"}
    )

    for retired in (
        "generate_video_episode",
        "generate_video_scene",
        "generate_video_all",
        "generate_video_selected",
    ):
        assert retired not in content
    assert "--resume" not in content
    assert ".checkpoint_" not in content


@pytest.mark.parametrize("mode", sorted(VALID_CONTENT_MODES))
def test_every_content_mode_materializes_the_video_workflow_skill(mode: str) -> None:
    mapping = resolve_profile_files_for_mode(PROFILE, mode)

    assert mapping[".claude/skills/video-workflow/SKILL.md"] == f".claude/skills/video-workflow/SKILL.{mode}.md"
    assert mapping[".claude/references/workflow-plan.md"] == ".claude/references/workflow-plan.md"
    assert mapping["CLAUDE.md"] == f"CLAUDE.{mode}.md"
    assert not any(logical.startswith(".claude/skills/manga-workflow/") for logical in mapping)


@pytest.mark.parametrize("filename", WORKFLOW_VARIANTS)
def test_asset_sheet_step_generates_by_episode_id(filename: str) -> None:
    """「本集引用的资产」由服务端按集算：工作流只按 episode_id 调一次，不在提示词里拼名单。"""

    content = _skill(filename)
    calls = re.findall(r"mcp__arcreel__generate_assets\((\{[^}]*\})\)", content)

    assert calls, f"{filename} 没有 generate_assets 调用模板，断言失去意义"
    for call in calls:
        assert '"episode_id"' in call
        assert '"names"' not in call
    assert "missing_ids ∩" not in content
