"""High-value tests for cross-engine .agents/skills + AGENTS.md projection, legacy cleanup, and archive export."""

import errno
import json
import os
import zipfile
from pathlib import Path

import pytest

from lib.agent import profile_manifest
from lib.agent.profile_manifest import (
    CLAUDE_BRIDGE_CONTENT,
    EXPECTED_PROFILE_ID,
    MANIFEST_FILENAME,
    SkillProjectionAdapter,
    sync_profile_to_project,
)
from lib.infra.content_digest import sha256_file
from lib.project.project_manager import ProjectManager
from server.services.project.project_archive import ProjectArchiveService
from tests.fakes import use_private_tempdir


def _make_profile(root: Path, *, skill_body: str = "skill v1", agents_body: str = "agents v1") -> Path:
    profile = root / "profile"
    (profile / ".agents" / "skills" / "video-workflow").mkdir(parents=True, exist_ok=True)
    (profile / ".agents" / "skills" / "video-workflow" / "SKILL.md").write_text(skill_body, encoding="utf-8")
    (profile / ".agents" / "skills" / "edit-video").mkdir(parents=True, exist_ok=True)
    (profile / ".agents" / "skills" / "edit-video" / "SKILL.md").write_text("edit v1", encoding="utf-8")
    for mode in ("drama", "narration", "ad"):
        (profile / f"AGENTS.{mode}.md").write_text(f"{agents_body} ({mode})\n", encoding="utf-8")
    return profile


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

    use_private_tempdir(monkeypatch, tmp_path)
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


def test_legacy_cleanup_retries_after_disk_full(tmp_path, monkeypatch):
    profile = _make_profile(tmp_path)
    project = tmp_path / "project"
    skill = ".claude/skills/video-workflow/SKILL.md"
    (project / skill).parent.mkdir(parents=True)
    entries = {}
    for rel in ("CLAUDE.md", skill):
        (project / rel).write_text("v1", encoding="utf-8")
        entries[rel] = {"source": "profile", "sha256": sha256_file(project / rel)}
    (project / MANIFEST_FILENAME).write_text(
        json.dumps({"schema_version": 1, "profile_id": EXPECTED_PROFILE_ID, "entries": entries})
    )
    mkdir = Path.mkdir

    def full(path, *args, **kwargs):
        if path.is_relative_to(project / ".agents"):
            raise OSError(errno.ENOSPC, "disk full")
        return mkdir(path, *args, **kwargs)

    save = profile_manifest.save_manifest

    def full_v2(directory, manifest, original_bytes=None):
        if manifest.schema_version == 2:
            raise OSError(errno.ENOSPC, "disk full")
        return save(directory, manifest, original_bytes)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "mkdir", full)
        patch.setattr(profile_manifest, "save_manifest", full_v2)
        with pytest.raises(OSError, match="disk full"):
            sync_profile_to_project(profile, project, "drama")
    sync_profile_to_project(profile, project, "drama")
    assert (project / "AGENTS.md").read_text() == "agents v1 (drama)\n"
    assert (project / skill).read_text() == "skill v1"


@pytest.mark.parametrize("prior", ["copy", "relocated-junction"])
def test_partial_skill_copy_retries_after_disk_full(tmp_path, prior):
    from dataclasses import replace

    profile = _make_profile(tmp_path)
    project = tmp_path / "original"

    def unavailable(*args):
        raise OSError("junction unavailable")

    def junction(source, target):
        target.symlink_to(source.resolve(), target_is_directory=True)

    adapter = SkillProjectionAdapter(
        is_windows=lambda: True,
        create_windows_junction=junction if prior == "relocated-junction" else unavailable,
        is_windows_junction=Path.is_symlink,
        remove_windows_junction=Path.unlink,
    )
    sync_profile_to_project(profile, project, "drama", projection_adapter=adapter)
    project = project.rename(tmp_path / "restored")
    _make_profile(tmp_path, skill_body="upgraded")

    def partial_copy(source, target):
        target.mkdir()
        (target / "SKILL.md").write_text("partial")
        raise OSError(errno.ENOSPC, "disk full")

    fallback = replace(adapter, create_windows_junction=unavailable)
    with pytest.raises(OSError, match="disk full"):
        sync_profile_to_project(profile, project, "drama", projection_adapter=replace(fallback, copy_tree=partial_copy))

    sync_profile_to_project(profile, project, "drama", projection_adapter=fallback)
    projected = project / ".claude/skills"
    assert sorted(p.name for p in projected.iterdir()) == ["edit-video", "video-workflow"]
    assert (projected / "edit-video/SKILL.md").read_text() == "edit v1"
    assert (projected / "video-workflow/SKILL.md").read_text() == "upgraded"


def test_restored_project_migrates_while_projection_lock_is_held(tmp_path, monkeypatch):
    import portalocker

    from lib.project import deleted_projects
    from lib.project.project_migration_failure import MIGRATION_FAILURE_FILENAME
    from lib.project.project_migrations import CURRENT_SCHEMA_VERSION

    manager = ProjectManager(tmp_path / "data")
    manager.create_project("demo", content_mode="drama")
    manager.create_project_metadata("demo", "Demo", "", "drama")
    original = manager.get_project_path("demo")
    (original / "source" / "book.txt").write_bytes("旧书".encode("utf-16"))
    (original / MIGRATION_FAILURE_FILENAME).write_text("{}")
    entry = "demo#deleted-20261001T000000Z"
    deleted_projects.move_in(manager.layout, original, entry)
    restored = deleted_projects.move_out(manager.layout, entry)
    assert json.loads((restored / "project.json").read_text())["schema_version"] == CURRENT_SCHEMA_VERSION
    monkeypatch.setattr(profile_manifest, "LOCK_TIMEOUT_SECONDS", 0)
    monkeypatch.setattr(profile_manifest, "DEFAULT_PROJECTION_ADAPTER", SkillProjectionAdapter(is_windows=lambda: True))

    with portalocker.Lock(restored / profile_manifest.LOCK_FILENAME, timeout=0):
        deleted_projects.migrate_restored(restored)

    assert (restored / "source/book.txt").read_text(encoding="utf-8") == "旧书"
    assert not (restored / MIGRATION_FAILURE_FILENAME).exists()
