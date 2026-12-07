"""edit-video 的审阅—交付—验收链路：skill 与审片子智能体里写死的机器契约须与代码真相源一致。

这些写法是 Agent 照抄的契约：链接格式由前端解析、子智能体名由访问策略按名约束、工具参数由请求模型校验，
任一处改了而 .md 没跟上，Agent 生成的链接点不开、子智能体失去只读约束，或提交被参数校验拒绝。
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from server.media_tools.narration_audio import GenerateNarrationAudioRequest
from server.media_tools.videos import GenerateVideosRequest
from server.session_mcp import REVIEW_ROLE_TOOL_IDS

REPO = Path(__file__).resolve().parents[2]
SKILL = REPO / "agent_runtime_profile/.claude/skills/edit-video/SKILL.md"
REVIEWER = REPO / "agent_runtime_profile/.claude/agents/review-footage.md"
FOOTAGE_REVIEW_REFERENCE = REPO / "agent_runtime_profile/.claude/skills/edit-video/references/footage-review.md"
APP_LINK = REPO / "frontend/src/utils/app-link.ts"

_LINK_TEMPLATE = re.compile(r"`(/app/projects/\{项目名\}/episodes/[^`]+)`")
_CHECKLIST_CATEGORY = re.compile(r"^\s*- \*\*([^*]+)\*\*", re.MULTILINE)


def _section(text: str, heading: str) -> str:
    """取一个 ``##`` 节的正文，到下一个 ``##`` 为止。"""

    start = text.index(f"## {heading}\n")
    end = text.find("\n## ", start + 1)
    return text[start : end if end != -1 else len(text)]


def _frontmatter(path: Path) -> dict[str, object]:
    _, frontmatter, _ = path.read_text(encoding="utf-8").split("---", 2)
    return yaml.safe_load(frontmatter)


def test_review_footage_definition_grants_only_read_and_review_role_tools() -> None:
    """frontmatter 仅声明只读内置工具与 review 角色 MCP 工具；不越界暴露写入工具。"""

    meta = _frontmatter(REVIEWER)
    tools = {tool.strip() for tool in str(meta["tools"]).split(",")}
    mcp_tools = {t.removeprefix("mcp__arcreel__") for t in tools if t.startswith("mcp__arcreel__")}
    builtin_tools = {t for t in tools if not t.startswith("mcp__arcreel__")}

    assert meta["name"] == "review-footage"
    assert builtin_tools == {"Read", "Glob", "Grep"}
    assert mcp_tools == {"inspect_video_units"}
    assert mcp_tools <= REVIEW_ROLE_TOOL_IDS
    assert ".claude/skills/edit-video/references/footage-review.md" in REVIEWER.read_text(encoding="utf-8")
    assert FOOTAGE_REVIEW_REFERENCE.is_file()


def test_edit_video_dispatches_the_reviewer_by_its_defined_name() -> None:
    skill = SKILL.read_text(encoding="utf-8")
    name = str(_frontmatter(REVIEWER)["name"])

    assert f"`{name}`" in _section(skill, "首轮全量审阅")
    assert f"`{name}`" in _section(skill, "执行勾选项")


def test_jump_links_in_the_delivery_use_the_formats_the_app_parses() -> None:
    """交付里的两种「跳到这里看」链接逐字取自前端解析器文件头的格式说明。"""

    delivery = _section(SKILL.read_text(encoding="utf-8"), "一轮结束的交付")
    app_formats = set(_LINK_TEMPLATE.findall(APP_LINK.read_text(encoding="utf-8")))
    skill_formats = set(_LINK_TEMPLATE.findall(delivery))

    assert len(app_formats) == 2
    assert skill_formats == app_formats


def test_checklist_is_asked_through_a_registered_multi_select_question() -> None:
    """勾选清单经 AskUserQuestion 多选一次问完：工具名与参数契约须与技能描述一致。"""

    delivery = _section(SKILL.read_text(encoding="utf-8"), "一轮结束的交付")

    assert "AskUserQuestion" in delivery
    assert "`multiSelect: true`" in delivery


def test_every_checklist_category_has_an_execution_rule() -> None:
    """清单里的每类待决定事项都要在「执行勾选项」里有对应的执行办法，反之亦然：
    执行一节还要点名重新生成视频与重配旁白的工具。"""

    skill = SKILL.read_text(encoding="utf-8")
    offered = set(_CHECKLIST_CATEGORY.findall(_section(skill, "一轮结束的交付")))
    execution = _section(skill, "执行勾选项")
    executed = set(_CHECKLIST_CATEGORY.findall(execution))

    assert offered, "交付一节没有勾选清单类目，断言失去意义"
    assert offered == executed
    for tool in ("generate_videos", "generate_narration_audio"):
        assert re.search(rf"`(?:mcp__arcreel__)?{tool}`", execution), tool


def test_paid_regeneration_option_quotes_the_previewed_cost() -> None:
    """重新生成是付费动作，选项须带预检报价让创作者勾选前知道花多少。
    这是费用防线，只断言该类目行同时点名预检工具与「费用」，不锁整句。"""

    delivery = _section(SKILL.read_text(encoding="utf-8"), "一轮结束的交付")
    paid = [line for line in delivery.splitlines() if _CHECKLIST_CATEGORY.match(line) and "generate_videos" in line]

    assert len(paid) == 1
    assert "`preview: true`" in paid[0]
    assert "费用" in paid[0]


def test_preview_and_submission_name_real_generate_videos_parameters() -> None:
    """预检与正式提交照抄的参数名都是请求模型的字段：写错一个，提交就被参数校验拒绝。"""

    skill = SKILL.read_text(encoding="utf-8")
    fields = set(GenerateVideosRequest.model_fields)
    preview = _section(skill, "一轮结束的交付")
    submit = _section(skill, "执行勾选项")

    assert {"preview", "target", "force"} <= fields
    assert "`preview: true`" in preview
    assert "`force: true`" in submit
    assert "confirmed_request_durations" in fields
    assert "`confirmed_request_durations`" in submit
    assert "segment_ids" in GenerateNarrationAudioRequest.model_fields
    assert "`segment_ids`" in submit
