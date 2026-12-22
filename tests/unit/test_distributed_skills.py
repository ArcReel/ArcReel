import json
import posixpath
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import unquote

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = REPO_ROOT / "skills"
EMBEDDED_SKILLS_ROOT = REPO_ROOT / "agent_runtime_profile" / ".agents" / "skills"

_MARKDOWN_LINK_RE = re.compile(r"\[[^\]\n]*\]\(\s*(?:<([^>\n]+)>|([^\s)\n]+))")
_URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_EMBEDDED_CLAUDE_PATH_RE = re.compile(r"(?<![\w/])\.claude/[A-Za-z0-9_./-]+\.md")


def _skill_dirs(root: Path) -> dict[str, Path]:
    return {path.name: path for path in sorted(root.iterdir()) if (path / "SKILL.md").is_file()}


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


def test_release_replaces_the_public_skill_catalog(tmp_path: Path) -> None:
    source = tmp_path / "source"
    for root in (SKILLS_ROOT, EMBEDDED_SKILLS_ROOT):
        shutil.copytree(root, source / root.relative_to(REPO_ROOT))
    mirror = tmp_path / "distribution"
    for name in ("video-workflow", "manage-project", "old-skill"):
        legacy = mirror / "skills" / name
        legacy.mkdir(parents=True)
        (legacy / "SKILL.md").write_text("obsolete")

    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/sync-public-skills.yml").read_text())
    step = next(step for step in workflow["jobs"]["sync"]["steps"] if step.get("name") == "Mirror skills")
    subprocess.run(["bash", "-ec", step["run"]], cwd=tmp_path, check=True)

    for path in ("README.md", "LICENSE", ".claude-plugin/plugin.json"):
        assert (mirror / path).read_bytes() == (SKILLS_ROOT / path).read_bytes()
    manifest = json.loads((mirror / ".claude-plugin/plugin.json").read_text())
    skills = _skill_dirs(EMBEDDED_SKILLS_ROOT) | _skill_dirs(SKILLS_ROOT)
    assert sorted(manifest["skills"]) == sorted(f"./skills/{name}" for name in skills)
    assert {path.name for path in (mirror / "skills").iterdir()} == skills.keys()
    readme = (mirror / "README.md").read_text()
    for name, root in skills.items():
        assert f"`{name}`" in readme
        assert (mirror / "skills" / name / "SKILL.md").read_bytes() == (root / "SKILL.md").read_bytes()
