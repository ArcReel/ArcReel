"""High-value tests for cross-engine .agents/skills + AGENTS.md projection, legacy cleanup, and archive export."""

import json
import zipfile
from pathlib import Path

import pytest

from lib.agent import profile_manifest
from lib.agent.profile_manifest import (
    SkillProjectionAdapter,
)
from lib.project.project_manager import ProjectManager
from server.services.project.project_archive import ProjectArchiveService
from tests.fakes import use_private_tempdir
from tests.profile_support import make_profile as _make_profile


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
