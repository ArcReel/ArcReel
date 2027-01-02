from pathlib import Path


def make_profile(root: Path, *, skill_body: str = "skill v1", agents_body: str = "agents v1") -> Path:
    profile = root / "profile"
    (profile / ".agents" / "skills" / "video-workflow").mkdir(parents=True, exist_ok=True)
    (profile / ".agents" / "skills" / "video-workflow" / "SKILL.md").write_text(skill_body, encoding="utf-8")
    (profile / ".agents" / "skills" / "edit-video").mkdir(parents=True, exist_ok=True)
    (profile / ".agents" / "skills" / "edit-video" / "SKILL.md").write_text("edit v1", encoding="utf-8")
    for mode in ("drama", "narration", "ad"):
        (profile / f"AGENTS.{mode}.md").write_text(f"{agents_body} ({mode})\n", encoding="utf-8")
    return profile
