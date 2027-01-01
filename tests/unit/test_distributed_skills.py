import posixpath
import re
from pathlib import Path
from urllib.parse import unquote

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
