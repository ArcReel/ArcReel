"""资产图与分镜图的审核检查点：skill 与评审细则里的机器契约须与代码真相源一致。"""

from __future__ import annotations

from pathlib import Path

import pytest

from server.media_tools.image_review import InspectImagesResult, inspect_images_projection
from server.session_mcp import REVIEW_ROLE_TOOL_IDS

REPO = Path(__file__).resolve().parents[2]
PROFILE = REPO / "agent_runtime_profile"
IMAGE_REVIEW_REFERENCE = PROFILE / ".agents/skills/generate-assets/references/image-review.md"
CHECKPOINT = "审核检查点：审图"


def _section(text: str, heading: str) -> str:
    """取一个 ``##`` 节的正文，到下一个 ``##`` 为止。"""

    start = text.index(f"## {heading}\n")
    end = text.find("\n## ", start + 1)
    return text[start : end if end != -1 else len(text)]


def test_review_role_allows_inspect_images_and_rubric_pages_through_results() -> None:
    """inspect_images 属于只读 review 角色工具，细则须要求按 next_offset 续拉。"""
    assert "inspect_images" in REVIEW_ROLE_TOOL_IDS
    projection = inspect_images_projection(
        InspectImagesResult(resource_type="character", images=(), total=2, offset=0, limit=1)
    )
    reference = IMAGE_REVIEW_REFERENCE.read_text(encoding="utf-8")
    for key in ("has_more", "next_offset"):
        assert key in projection["inspect_images"]["pagination"], key
        assert f"`pagination.{key}`" in reference, key


@pytest.mark.parametrize("skill", ["generate-assets", "generate-storyboard"])
def test_generation_checkpoint_dispatches_review_role_and_leaves_regeneration_to_the_user(skill: str) -> None:
    text = (PROFILE / ".agents/skills" / skill / "SKILL.md").read_text(encoding="utf-8")
    checkpoint = _section(text, CHECKPOINT)
    workflow = _section(text, "工作流程")

    assert 'delegate_task(role="review")' in checkpoint
    assert f"「{CHECKPOINT}」" in workflow
    for part in ("AskUserQuestion", "用户确认前"):
        assert part in checkpoint, part


def test_workflow_image_stages_route_to_the_generation_checkpoint() -> None:
    """编排流程里资产图与分镜图生成完，也走同一个审核检查点。"""

    text = (PROFILE / ".agents/skills/video-workflow/SKILL.md").read_text(encoding="utf-8")
    for stage in (
        "4. `generate_asset_sheets`：本集资产图",
        "5. `generate_storyboards` / `generate_grid`：分镜图与多宫格",
    ):
        section = _section(text, stage)
        assert 'delegate_task(role="review")' in section, stage
        assert f"「{CHECKPOINT}」" in section, stage
