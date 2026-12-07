from pathlib import Path

import pytest

from lib.agent.profile_manifest import DEFAULT_PROJECTION_ADAPTER
from lib.artifacts.version_manager import VersionManager
from lib.infra.api_errors import ConflictError
from lib.project import project_trash
from lib.project.project_manager import ProjectManager

SKILL = Path(".claude/skills/edit-video")
CANONICAL = Path(".agents/skills/edit-video")
CUSTOM = {SKILL / "SKILL.md": b"custom skill", SKILL / "refs/guide.md": b"guide", Path(".claude/zzz/note"): b"note"}


def remove_projection(path):
    if DEFAULT_PROJECTION_ADAPTER.is_windows_junction(path):
        DEFAULT_PROJECTION_ADAPTER.remove_windows_junction(path)
    else:
        path.unlink()


@pytest.fixture
def reset_profile(tmp_path, monkeypatch):
    profile = tmp_path / "profile"
    (profile / CANONICAL).mkdir(parents=True)
    (profile / CANONICAL / "SKILL.md").write_bytes(b"built-in")
    monkeypatch.setenv("ARCREEL_PROFILE_DIR", str(profile))
    manager = ProjectManager(tmp_path / "data")
    root = manager.create_project("demo")
    VersionManager(root).enable_sqlite_history()
    remove_projection(root / SKILL)
    for rel, content in CUSTOM.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    assert manager.force_resync_profile(root)["errors"] == 0
    assert (root / SKILL).resolve() == (root / CANONICAL).resolve()
    [record] = project_trash.list_records(root)
    assert set(record.files) == {rel.as_posix() for rel in CUSTOM}
    return manager, root, record


def test_reset_profile_restores_legacy_skill_and_preserves_it_on_sync(reset_profile):
    manager, root, record = reset_profile
    result = project_trash.restore(root, record.id)

    assert {item.original: item.path for item in result.restored} == {rel.as_posix(): rel.as_posix() for rel in CUSTOM}
    assert project_trash.list_records(root) == []
    assert (root / SKILL).resolve() == root.resolve() / SKILL
    assert {rel: (root / rel).read_bytes() for rel in CUSTOM} == CUSTOM
    assert manager.sync_agent_profile(root)["errors"] == 0
    assert (root / SKILL).resolve() == root.resolve() / SKILL
    assert {rel: (root / rel).read_bytes() for rel in CUSTOM} == CUSTOM
    assert (root / CANONICAL / "SKILL.md").read_bytes() == b"built-in"


@pytest.mark.parametrize("destination", ["outside", "other-skill", "linked-claude", "linked-canonical"])
def test_profile_restore_rejects_unmanaged_links(reset_profile, tmp_path, destination):
    _, root, record = reset_profile
    link = root / SKILL
    if destination == "linked-claude":
        link = root / ".claude"
        target = link.rename(tmp_path / "saved-claude")
    elif destination == "linked-canonical":
        link = root / CANONICAL
        target = link.rename(tmp_path / "saved-canonical")
    else:
        remove_projection(link)
        target = tmp_path / "outside" if destination == "outside" else root / ".agents/skills/other"
        target.mkdir()
    link.symlink_to(target, target_is_directory=True)

    with pytest.raises(ConflictError, match="trash_restore_target_blocked"):
        project_trash.restore(root, record.id)
    assert link.is_symlink()
    assert link.readlink() == target
    assert project_trash.require_record(root, record.id) == record


def test_profile_restore_reinstates_projection_and_can_retry_after_landing_failure(reset_profile):
    _, root, record = reset_profile
    blocker = root / ".claude/zzz"
    blocker.write_bytes(b"occupied")

    with pytest.raises(FileExistsError):
        project_trash.restore(root, record.id)
    assert (root / SKILL).resolve() == (root / CANONICAL).resolve()
    assert (root / CANONICAL / "SKILL.md").read_bytes() == b"built-in"
    assert not (root / CANONICAL / "refs").exists()
    assert project_trash.require_record(root, record.id) == record
    blocker.unlink()
    project_trash.restore(root, record.id)
    assert {rel: (root / rel).read_bytes() for rel in CUSTOM} == CUSTOM
