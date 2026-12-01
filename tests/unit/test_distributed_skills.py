from __future__ import annotations

import posixpath
import re
from pathlib import Path
from urllib.parse import unquote

import yaml

from lib.agent.profile_manifest import VALID_CONTENT_MODES

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = REPO_ROOT / "skills"
EMBEDDED_SKILLS_ROOT = REPO_ROOT / "agent_runtime_profile" / ".claude" / "skills"
SYNC_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "sync-public-skills.yml"

EXTERNAL_ONLY_SKILLS = ("setup-arcreel-skills",)
EXPECTED_SHARED_SKILLS = (
    "adapt-custom-endpoint",
    "edit-video",
    "generate-assets",
    "generate-grid",
    "generate-narration-audio",
    "generate-script",
    "generate-storyboard",
    "generate-video",
    "manage-project",
    "video-workflow",
)

_MARKDOWN_LINK_RE = re.compile(r"\[[^\]\n]*\]\(\s*(?:<([^>\n]+)>|([^\s)\n]+))")
_URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_EMBEDDED_CLAUDE_PATH_RE = re.compile(r"(?<![\w/])\.claude/[A-Za-z0-9_./-]+\.md")


def _frontmatter(skill_file: Path) -> dict[str, object]:
    _, frontmatter, _ = skill_file.read_text(encoding="utf-8").split("---", 2)
    return yaml.safe_load(frontmatter)


def _skill_dirs(root: Path) -> dict[str, Path]:
    return {path.name: path for path in sorted(root.iterdir()) if path.is_dir()}


def test_external_and_embedded_skill_trees_are_disjoint_single_source() -> None:
    external_dirs = _skill_dirs(SKILLS_ROOT)
    embedded_dirs = _skill_dirs(EMBEDDED_SKILLS_ROOT)

    assert tuple(sorted(external_dirs)) == EXTERNAL_ONLY_SKILLS
    assert tuple(sorted(embedded_dirs)) == EXPECTED_SHARED_SKILLS
    assert not (set(external_dirs) & set(embedded_dirs)), (
        "skills/ 与 agent_runtime_profile/.claude/skills/ 不得重复维护同名 skill"
    )


def test_every_distributed_skill_has_single_portable_skill_md_and_matching_name() -> None:
    merged = {**_skill_dirs(SKILLS_ROOT), **_skill_dirs(EMBEDDED_SKILLS_ROOT)}
    assert merged
    for name, skill_dir in sorted(merged.items()):
        skill_file = skill_dir / "SKILL.md"
        assert skill_file.is_file(), f"{name} 缺少统一 SKILL.md"
        for mode in VALID_CONTENT_MODES:
            assert not (skill_dir / f"SKILL.{mode}.md").exists(), f"{name} 不应保留 mode 副本 SKILL.{mode}.md"
        assert _frontmatter(skill_file)["name"] == name


def test_sync_workflow_mirrors_all_shared_runtime_skills_and_external_skills() -> None:
    workflow = SYNC_WORKFLOW.read_text(encoding="utf-8")

    assert '"agent_runtime_profile/.claude/skills/**"' in workflow
    assert "source/agent_runtime_profile/.claude/skills/" in workflow
    assert "source/skills/" in workflow


def test_custom_endpoint_and_review_rubrics_live_in_shared_runtime_skills() -> None:
    custom = EMBEDDED_SKILLS_ROOT / "adapt-custom-endpoint"
    assert (custom / "scripts" / "custom_endpoint.py").is_file()
    assert (custom / "references" / "definition-format.md").is_file()
    assert (EMBEDDED_SKILLS_ROOT / "generate-assets" / "references" / "image-review.md").is_file()
    assert (EMBEDDED_SKILLS_ROOT / "edit-video" / "references" / "footage-review.md").is_file()


def test_setup_skill_is_model_invocable_for_agent_onboarding() -> None:
    skill_dir = SKILLS_ROOT / "setup-arcreel-skills"

    assert "disable-model-invocation" not in _frontmatter(skill_dir / "SKILL.md")
    openai = yaml.safe_load((skill_dir / "agents" / "openai.yaml").read_text(encoding="utf-8"))
    assert openai.get("policy", {}).get("allow_implicit_invocation", True) is True


def test_mirrored_skills_have_portable_links_and_no_embedded_claude_paths() -> None:
    merged = {**_skill_dirs(SKILLS_ROOT), **_skill_dirs(EMBEDDED_SKILLS_ROOT)}
    virtual_files: set[str] = set()
    for name, skill_dir in merged.items():
        for path in skill_dir.rglob("*"):
            if path.is_file():
                virtual_files.add(f"{name}/{path.relative_to(skill_dir).as_posix()}")

    for name, skill_dir in sorted(merged.items()):
        for md_path in sorted(skill_dir.rglob("*.md")):
            text = md_path.read_text(encoding="utf-8")
            rel = f"{name}/{md_path.relative_to(skill_dir).as_posix()}"
            assert not _EMBEDDED_CLAUDE_PATH_RE.findall(text), f"{rel} 含内嵌专属 .claude/ 路径，镜像后在外部宿主不可达"
            for match in _MARKDOWN_LINK_RE.finditer(text):
                dest = match.group(1) or match.group(2)
                target_path = unquote(dest.split("#", 1)[0])
                if not target_path.lower().endswith(".md"):
                    continue
                if target_path.startswith(("/", "#")) or _URI_SCHEME_RE.match(target_path):
                    continue
                resolved = posixpath.normpath(posixpath.join(posixpath.dirname(rel), target_path))
                assert resolved in virtual_files, (
                    f"{rel} 的相对链接 {target_path!r} 在分发目录中不存在（解析为 {resolved!r}）"
                )
