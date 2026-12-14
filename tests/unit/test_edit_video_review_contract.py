"""edit-video 的审阅—交付—验收链路：skill 与审片细则里写死的机器契约须与代码真相源一致。"""

import re
from pathlib import Path

from server.mcp.session_mcp import REVIEW_ROLE_TOOL_IDS
from server.services.media.narration_audio import GenerateNarrationAudioRequest
from server.services.media.videos import GenerateVideosRequest

REPO = Path(__file__).resolve().parents[2]
SKILL = REPO / "agent_runtime_profile/.agents/skills/edit-video/SKILL.md"
FOOTAGE_REVIEW_REFERENCE = REPO / "agent_runtime_profile/.agents/skills/edit-video/references/footage-review.md"
APP_LINK = REPO / "frontend/src/utils/app-link.test.ts"

_LINK_TEMPLATE = re.compile(r"`(/app/studio/\{项目名\}/episodes/[^`]+)`")
_CHECKLIST_CATEGORY = re.compile(r"^\s*- \*\*([^*]+)\*\*", re.MULTILINE)


def _section(text: str, heading: str) -> str:
    """取一个 ``##`` 节的正文，到下一个 ``##`` 为止。"""

    start = text.index(f"## {heading}\n")
    end = text.find("\n## ", start + 1)
    return text[start : end if end != -1 else len(text)]


def test_review_footage_uses_read_only_review_role_and_rubric_exists() -> None:
    assert "inspect_video_units" in REVIEW_ROLE_TOOL_IDS
    assert FOOTAGE_REVIEW_REFERENCE.is_file()


def test_edit_video_dispatches_review_role_for_footage_review() -> None:
    skill = SKILL.read_text(encoding="utf-8")

    assert 'delegate_task(role="review")' in _section(skill, "首轮全量审阅")
    assert 'delegate_task(role="review")' in _section(skill, "执行勾选项")


def test_jump_links_in_the_delivery_use_the_formats_the_app_parses() -> None:
    """将技能模板填成前端实际测试的两条审片链接。"""

    delivery = _section(SKILL.read_text(encoding="utf-8"), "一轮结束的交付")
    cases = APP_LINK.read_text(encoding="utf-8")
    templates = set(_LINK_TEMPLATE.findall(delivery))
    assert len(templates) == 2
    for template in templates:
        path = template.format_map({"项目名": "p", "集 ID": 1, "剪辑时间线ID": "tl1", "镜头ID": "E1S04", "秒": 2.25})
        assert f'"{path}"' in cases


def test_checklist_is_asked_through_a_registered_multi_select_question() -> None:
    """勾选清单经 AskUserQuestion 多选一次问完：工具名与参数契约须与技能描述一致。"""

    delivery = _section(SKILL.read_text(encoding="utf-8"), "一轮结束的交付")

    assert "AskUserQuestion" in delivery
    assert "`multiSelect: true`" in delivery


def test_every_checklist_category_has_an_execution_rule() -> None:
    skill = SKILL.read_text(encoding="utf-8")
    offered = set(_CHECKLIST_CATEGORY.findall(_section(skill, "一轮结束的交付")))
    execution = _section(skill, "执行勾选项")
    executed = set(_CHECKLIST_CATEGORY.findall(execution))

    assert offered, "交付一节没有勾选清单类目，断言失去意义"
    assert offered == executed
    for tool in ("submit_video_generation", "generate_narration_audio"):
        assert re.search(rf"`(?:mcp__arcreel__)?{tool}`", execution), tool


def test_regeneration_quotes_before_submitting_the_selected_targets() -> None:
    skill = SKILL.read_text(encoding="utf-8")
    delivery = _section(skill, "一轮结束的交付")
    submit = _section(skill, "执行勾选项")

    assert "mcp__arcreel__preview_video_generation" in delivery
    assert "mcp__arcreel__submit_video_generation" not in delivery
    assert "费用" in delivery
    assert {"target", "force", "confirmed_request_durations"} <= set(GenerateVideosRequest.model_fields)
    assert "`force: true`" in submit
    assert "`confirmed_request_durations`" in submit
    assert "segment_ids" in GenerateNarrationAudioRequest.model_fields
    assert "`segment_ids`" in submit
