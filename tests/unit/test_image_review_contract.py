"""资产图与分镜图的审核检查点：skill 与审图子智能体里写死的机器契约须与代码真相源一致。

子智能体名由访问策略按名约束，skill 按这个名字派发；任一处改了而 .md 没跟上，主 Agent 派不出审图子智能体，
或子智能体失去只读约束。
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from server.media_tools.image_review import InspectImagesResult, inspect_images_projection
from server.session_mcp import REVIEW_ROLE_TOOL_IDS

REPO = Path(__file__).resolve().parents[2]
PROFILE = REPO / "agent_runtime_profile"
REVIEWER = PROFILE / ".claude/agents/review-images.md"
IMAGE_REVIEW_REFERENCE = PROFILE / ".claude/skills/generate-assets/references/image-review.md"
CHECKPOINT = "审核检查点：审图"


def _section(text: str, heading: str) -> str:
    """取一个 ``##`` 节的正文，到下一个 ``##`` 为止。"""

    start = text.index(f"## {heading}\n")
    end = text.find("\n## ", start + 1)
    return text[start : end if end != -1 else len(text)]


def _frontmatter(path: Path) -> dict[str, object]:
    _, frontmatter, _ = path.read_text(encoding="utf-8").split("---", 2)
    return yaml.safe_load(frontmatter)


def _reviewer_name() -> str:
    return str(_frontmatter(REVIEWER)["name"])


def test_review_images_definition_grants_only_read_and_review_role_tools() -> None:
    """frontmatter 仅声明只读内置工具与 review 角色 MCP 工具；不越界暴露写入工具。"""

    meta = _frontmatter(REVIEWER)
    tools = {tool.strip() for tool in str(meta["tools"]).split(",")}
    mcp_tools = {t.removeprefix("mcp__arcreel__") for t in tools if t.startswith("mcp__arcreel__")}
    builtin_tools = {t for t in tools if not t.startswith("mcp__arcreel__")}

    assert meta["name"] == "review-images"
    assert builtin_tools == {"Read", "Glob", "Grep"}
    assert mcp_tools == {"inspect_images"}
    assert mcp_tools <= REVIEW_ROLE_TOOL_IDS


def test_reviewer_pages_through_every_requested_image() -> None:
    """inspect_images 默认只返回首页；细则须让审图子智能体按 next_offset 续拉，否则只审到首页。"""
    assert ".claude/skills/generate-assets/references/image-review.md" in REVIEWER.read_text(encoding="utf-8")
    projection = inspect_images_projection(
        InspectImagesResult(resource_type="character", images=(), total=2, offset=0, limit=1)
    )
    reference = IMAGE_REVIEW_REFERENCE.read_text(encoding="utf-8")
    for key in ("has_more", "next_offset"):
        assert key in projection["inspect_images"]["pagination"], key
        assert f"`pagination.{key}`" in reference, key


@pytest.mark.parametrize("skill", ["generate-assets", "generate-storyboard"])
def test_generation_checkpoint_dispatches_the_reviewer_and_leaves_regeneration_to_the_user(skill: str) -> None:
    text = (PROFILE / ".claude/skills" / skill / "SKILL.md").read_text(encoding="utf-8")
    checkpoint = _section(text, CHECKPOINT)
    workflow = _section(text, "工作流程")

    assert f"`{_reviewer_name()}`" in checkpoint
    assert f"「{CHECKPOINT}」" in workflow
    for part in ("AskUserQuestion", "用户确认前"):
        assert part in checkpoint, part


def test_workflow_image_stages_route_to_the_generation_checkpoint() -> None:
    """编排流程里资产图与分镜图生成完，也走同一个审核检查点，而不是只把生成摘要交给用户。"""

    text = (PROFILE / ".claude/skills/video-workflow/SKILL.md").read_text(encoding="utf-8")
    for stage in (
        "4. `generate_asset_sheets`：本集资产图",
        "5. `generate_storyboards` / `generate_grid`：分镜图与多宫格",
    ):
        section = _section(text, stage)
        assert f"`{_reviewer_name()}`" in section, stage
        assert f"「{CHECKPOINT}」" in section, stage
