"""High-value tests for cross-engine .agents/skills + AGENTS.md projection, legacy cleanup, and archive export."""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path

import pytest

from lib.agent.profile_manifest import (
    CLAUDE_BRIDGE_CONTENT,
    EXPECTED_PROFILE_ID,
    MANIFEST_FILENAME,
    MANIFEST_SCHEMA_VERSION,
    SkillProjectionAdapter,
    get_profile_status,
    sync_profile_to_project,
)
from lib.infra.content_digest import sha256_file
from lib.project.project_manager import ProjectManager
from server.services.project.project_archive import ProjectArchiveService


def _make_profile(root: Path, *, skill_body: str = "skill v1", agents_body: str = "agents v1") -> Path:
    profile = root / "profile"
    (profile / ".agents" / "skills" / "video-workflow").mkdir(parents=True, exist_ok=True)
    (profile / ".agents" / "skills" / "video-workflow" / "SKILL.md").write_text(skill_body, encoding="utf-8")
    (profile / ".agents" / "skills" / "edit-video").mkdir(parents=True, exist_ok=True)
    (profile / ".agents" / "skills" / "edit-video" / "SKILL.md").write_text("edit v1", encoding="utf-8")
    for mode in ("drama", "narration", "ad"):
        (profile / f"AGENTS.{mode}.md").write_text(f"{agents_body} ({mode})\n", encoding="utf-8")
    return profile


def test_posix_projection_creates_relative_symlinks_and_claude_bridge(tmp_path: Path) -> None:
    profile = _make_profile(tmp_path)
    project = tmp_path / "proj"

    sync_profile_to_project(profile, project, "drama")

    assert (project / "AGENTS.md").read_text(encoding="utf-8") == "agents v1 (drama)\n"
    assert (project / ".agents" / "skills" / "video-workflow" / "SKILL.md").read_text(encoding="utf-8") == "skill v1"
    assert (project / "CLAUDE.md").read_text(encoding="utf-8") == CLAUDE_BRIDGE_CONTENT
    assert not (project / "CLAUDE.md").is_symlink()

    link = project / ".claude" / "skills" / "video-workflow"
    assert link.is_symlink()
    assert os.readlink(link) == os.path.join("..", "..", ".agents", "skills", "video-workflow")
    assert (link / "SKILL.md").read_text(encoding="utf-8") == "skill v1"
    assert get_profile_status(profile, project, "drama") == {"customized": False, "customized_files": []}


def test_windows_junction_and_copy_fallback_projection(tmp_path: Path) -> None:
    profile = _make_profile(tmp_path)
    project = tmp_path / "proj-win"
    junction_calls: list[tuple[Path, Path]] = []

    def fake_junction(source: Path, target: Path) -> None:
        junction_calls.append((source, target))
        if target.name == "edit-video":
            raise OSError("NTFS junction unavailable")
        target.symlink_to(source.resolve(), target_is_directory=True)

    adapter = SkillProjectionAdapter(
        is_windows=lambda: True,
        create_windows_junction=fake_junction,
        remove_windows_junction=lambda target: target.unlink(),
        is_windows_junction=lambda p: p.is_symlink(),
    )

    sync_profile_to_project(profile, project, "drama", projection_adapter=adapter)

    assert {target.name for _, target in junction_calls} == {"video-workflow", "edit-video"}
    manifest = json.loads((project / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    assert manifest["projections"]["video-workflow"]["mode"] == "junction"
    assert manifest["projections"]["edit-video"]["mode"] == "copy"
    assert (project / ".claude" / "skills" / "edit-video" / "SKILL.md").read_text(encoding="utf-8") == "edit v1"
    assert (project / "CLAUDE.md").read_text(encoding="utf-8") == CLAUDE_BRIDGE_CONTENT

    (profile / ".agents" / "skills" / "edit-video" / "SKILL.md").write_text("edit v2", encoding="utf-8")
    sync_profile_to_project(profile, project, "drama", projection_adapter=adapter)
    assert (project / ".claude" / "skills" / "edit-video" / "SKILL.md").read_text(encoding="utf-8") == "edit v2"


def test_upgrade_updates_unmodified_preserves_custom_and_deletions(tmp_path: Path) -> None:
    profile = _make_profile(tmp_path, skill_body="skill v1", agents_body="agents v1")
    project = tmp_path / "proj"
    sync_profile_to_project(profile, project, "drama")

    (project / ".agents" / "skills" / "video-workflow" / "SKILL.md").write_text("user custom skill", encoding="utf-8")
    (project / ".agents" / "skills" / "edit-video" / "SKILL.md").unlink()
    (project / ".agents" / "skills" / "edit-video").rmdir()

    _make_profile(tmp_path, skill_body="skill v2", agents_body="agents v2")
    (profile / ".agents" / "skills" / "edit-video" / "SKILL.md").write_text("edit v2", encoding="utf-8")
    sync_profile_to_project(profile, project, "drama")

    assert (project / "AGENTS.md").read_text(encoding="utf-8") == "agents v2 (drama)\n"
    assert (project / ".agents" / "skills" / "video-workflow" / "SKILL.md").read_text(encoding="utf-8") == (
        "user custom skill"
    )
    assert not (project / ".agents" / "skills" / "edit-video").exists()
    assert not (project / ".claude" / "skills" / "edit-video").exists()


def test_legacy_v1_upgrade_cleans_unmodified_claude_files_and_preserves_customizations(tmp_path: Path) -> None:
    profile = _make_profile(tmp_path)
    project = tmp_path / "legacy-proj"

    unmodified_claude_md = project / "CLAUDE.md"
    unmodified_settings = project / ".claude" / "settings.json"
    unmodified_skill = project / ".claude" / "skills" / "video-workflow" / "SKILL.md"
    modified_skill = project / ".claude" / "skills" / "edit-video" / "SKILL.md"
    user_only_skill = project / ".claude" / "skills" / "my-own-skill" / "SKILL.md"

    for p, content in (
        (unmodified_claude_md, "old builtin claude md"),
        (unmodified_settings, "{}"),
        (unmodified_skill, "old builtin workflow"),
        (modified_skill, "user customized edit skill"),
        (user_only_skill, "user private skill"),
    ):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    v1_manifest = {
        "schema_version": 1,
        "profile_id": EXPECTED_PROFILE_ID,
        "content_mode": "drama",
        "entries": {
            "CLAUDE.md": {"source": "profile", "sha256": sha256_file(unmodified_claude_md), "size": 1},
            ".claude/settings.json": {"source": "profile", "sha256": sha256_file(unmodified_settings), "size": 1},
            ".claude/skills/video-workflow/SKILL.md": {
                "source": "profile",
                "sha256": sha256_file(unmodified_skill),
                "size": 1,
            },
            ".claude/skills/edit-video/SKILL.md": {
                "source": "profile",
                "sha256": "0" * 64,
                "size": 1,
            },
        },
    }
    (project / MANIFEST_FILENAME).write_text(json.dumps(v1_manifest), encoding="utf-8")

    stats = sync_profile_to_project(profile, project, "drama")

    assert stats["legacy_cleaned"] == 3
    assert not unmodified_settings.exists()
    assert (project / "CLAUDE.md").read_text(encoding="utf-8") == CLAUDE_BRIDGE_CONTENT
    assert (project / ".claude" / "skills" / "video-workflow").is_symlink()
    assert modified_skill.read_text(encoding="utf-8") == "user customized edit skill"
    assert not (project / ".claude" / "skills" / "edit-video").is_symlink()
    assert user_only_skill.read_text(encoding="utf-8") == "user private skill"
    manifest = json.loads((project / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    assert manifest["schema_version"] == MANIFEST_SCHEMA_VERSION


def test_project_archive_excludes_agent_profile_files_and_projection_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = _make_profile(tmp_path)
    monkeypatch.setenv("ARCREEL_PROFILE_DIR", str(profile))

    pm = ProjectManager(tmp_path / "data")
    pm.create_project("demo", content_mode="drama")
    pm.create_project_metadata("demo", "Demo", "", "drama")
    project_dir = pm.get_project_path("demo")
    assert (project_dir / "AGENTS.md").is_file()
    assert (project_dir / ".claude" / "skills" / "video-workflow").is_symlink()

    archive_service = ProjectArchiveService(pm)
    archive_path, _download_name = archive_service.export_project("demo")
    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            names = set(zf.namelist())
        assert not any(
            part in {".agents", "AGENTS.md", ".claude", "CLAUDE.md"} for name in names for part in Path(name).parts
        )
    finally:
        archive_path.unlink(missing_ok=True)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink projection")
def test_stale_projection_cleanup_ignores_entries_outside_claude_skills(tmp_path: Path) -> None:
    profile = _make_profile(tmp_path)
    project = tmp_path / "proj-escape"
    sync_profile_to_project(profile, project, "drama")

    outside_link = project / ".claude" / "user-link"
    outside_link.symlink_to(project / "AGENTS.md")
    manifest_path = project / MANIFEST_FILENAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["projections"]["../user-link"] = {"mode": "symlink"}
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    sync_profile_to_project(profile, project, "drama")

    assert outside_link.is_symlink()
    assert "../user-link" not in json.loads(manifest_path.read_text(encoding="utf-8")).get("projections", {})


def test_legacy_customized_skill_keeps_its_unmodified_reference_files(tmp_path: Path) -> None:
    profile = _make_profile(tmp_path)
    project = tmp_path / "project"
    skill = ".claude/skills/edit-video"
    old = project / skill
    (old / "references").mkdir(parents=True)
    (old / "SKILL.md").write_text("local instructions", encoding="utf-8")
    (old / "references" / "guide.md").write_text("old guide", encoding="utf-8")
    entries = {
        f"{skill}/SKILL.md": {"source": "profile", "sha256": "0" * 64},
        f"{skill}/references/guide.md": {"source": "profile", "sha256": sha256_file(old / "references" / "guide.md")},
    }
    (project / MANIFEST_FILENAME).write_text(
        json.dumps({"schema_version": 1, "profile_id": EXPECTED_PROFILE_ID, "entries": entries}), encoding="utf-8"
    )

    sync_profile_to_project(profile, project, "drama")

    assert (old / "SKILL.md").read_text(encoding="utf-8") == "local instructions"
    assert (old / "references" / "guide.md").read_text(encoding="utf-8") == "old guide"
    assert not old.is_symlink()


def test_legacy_missing_active_entries_become_tombstones(tmp_path: Path) -> None:
    profile = _make_profile(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    legacy_entries = {
        name: {"source": "profile", "sha256": "0" * 64} for name in ("CLAUDE.md", ".claude/skills/edit-video/SKILL.md")
    }
    (project / MANIFEST_FILENAME).write_text(
        json.dumps({"schema_version": 1, "profile_id": EXPECTED_PROFILE_ID, "entries": legacy_entries}),
        encoding="utf-8",
    )
    for _ in range(2):
        sync_profile_to_project(profile, project, "drama")
        entries = json.loads((project / MANIFEST_FILENAME).read_text(encoding="utf-8"))["entries"]
        for name in ("AGENTS.md", ".agents/skills/edit-video/SKILL.md"):
            assert entries[name]["source"] == "tombstone"
            assert not (project / name).exists()
