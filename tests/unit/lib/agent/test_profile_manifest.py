import json
from pathlib import Path

import pytest

from lib.agent.profile_manifest import (
    LOCK_FILENAME,
    MANIFEST_FILENAME,
    ContentMode,
    _normalize_profile_rel_path,
    sync_profile_to_project,
)


@pytest.mark.parametrize(
    "evil",
    [
        "../escape",
        ".agents/../../etc/passwd",
        "/etc/passwd",
        MANIFEST_FILENAME,
        LOCK_FILENAME,
        "",
    ],
)
def test_normalize_rel_path_rejects_traversal_and_self(evil: str) -> None:
    with pytest.raises(ValueError, match="profile sync"):
        _normalize_profile_rel_path(evil)


@pytest.mark.parametrize("bad", [None, 42, [], {}])
def test_normalize_rel_path_rejects_non_string(bad) -> None:
    """非 str 输入直接拒，避免下游撞 TypeError。"""
    with pytest.raises(ValueError, match="profile sync"):
        _normalize_profile_rel_path(bad)


def _make_profile(tmp_path: Path) -> Path:
    """构造典型 profile：通用文件 + narration/drama/ad 变体配对。"""
    profile = tmp_path / "profile"
    (profile / ".agents" / "skills" / "video-workflow").mkdir(parents=True)
    (profile / ".agents" / "agents").mkdir(parents=True)
    (profile / ".agents" / "agents" / "review-images.md").write_text("common")
    (profile / "AGENTS.narration.md").write_text("narration top")
    (profile / "AGENTS.drama.md").write_text("drama top")
    (profile / "AGENTS.ad.md").write_text("ad top")
    (profile / ".agents" / "skills" / "video-workflow" / "SKILL.narration.md").write_text("nar skill")
    (profile / ".agents" / "skills" / "video-workflow" / "SKILL.drama.md").write_text("dra skill")
    (profile / ".agents" / "skills" / "video-workflow" / "SKILL.ad.md").write_text("ad skill")
    return profile


def _fresh_project(tmp_path: Path, name: str = "proj") -> Path:
    d = tmp_path / name
    d.mkdir(parents=True)
    return d


@pytest.mark.parametrize("mode", ["drama", "narration", "ad"])
@pytest.mark.parametrize("state", ["builtin", "edited", "deleted"])
def test_unified_agents_upgrades_only_unmodified_variants(tmp_path: Path, mode: ContentMode, state: str) -> None:
    legacy = _make_profile(tmp_path)
    project = _fresh_project(tmp_path)
    sync_profile_to_project(legacy, project, mode)
    agents = project / "AGENTS.md"
    assert agents.read_text() == f"{mode} top"
    if state == "edited":
        agents.write_text("custom rules")
    elif state == "deleted":
        agents.unlink()
        sync_profile_to_project(legacy, project, mode)

    current = Path(__file__).resolve().parents[4] / "agent_runtime_profile"
    sync_profile_to_project(current, project, mode)
    if state == "deleted":
        assert not agents.exists()
    elif state == "edited":
        assert agents.read_text() == "custom rules"
    else:
        assert agents.read_bytes() == (current / "AGENTS.md").read_bytes()


def test_profile_status_reports_nested_directory_symlink(tmp_path: Path) -> None:
    from lib.agent.profile_manifest import get_profile_status

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")
    sync_profile_to_project(profile, project, content_mode="narration")
    outside = tmp_path / "outside"
    outside.mkdir()
    custom = project / ".agents" / "skills" / "custom"
    custom.symlink_to(outside, target_is_directory=True)

    assert get_profile_status(profile, project, content_mode="narration") == {
        "customized": True,
        "customized_files": [".agents/skills/custom"],
    }


def test_profile_status_rejects_symlinked_profile_tree(tmp_path: Path) -> None:
    from lib.agent.profile_manifest import get_profile_status

    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path / "proj_root")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("secret", encoding="utf-8")
    (project / ".agents").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="profile tree is a symlink"):
        get_profile_status(profile, project, content_mode="narration")


def _setup_pm_with_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple:
    """构造 ProjectManager + 指向 _make_profile 生成的 profile 目录。"""
    from lib.project import agent_profile_sync
    from lib.project import project_manager as pm_module

    profile = _make_profile(tmp_path)
    monkeypatch.setattr(agent_profile_sync, "agent_profile_dir", lambda: profile)
    pm = pm_module.ProjectManager(data_root=str(tmp_path / "projects"))
    return pm, profile


from lib.project.project_migration_failure import UnsupportedProjectSchemaError


def test_sync_and_force_resync_profile_refuse_incompatible_schema_without_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pm, _ = _setup_pm_with_profile(tmp_path, monkeypatch)
    legacy_dir = pm.projects_dir / "legacy-v21"
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "project.json").write_text(json.dumps({"schema_version": 21, "content_mode": "narration"}))

    with pytest.raises(UnsupportedProjectSchemaError):
        pm.sync_agent_profile(legacy_dir)
    with pytest.raises(UnsupportedProjectSchemaError):
        pm.force_resync_profile(legacy_dir)

    assert sorted(p.name for p in legacy_dir.iterdir()) == ["project.json"]


def test_create_windows_junction_decodes_non_utf8_bytes_without_crashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from lib.agent import profile_manifest

    seen_kwargs: dict[str, object] = {}

    def fake_run(args, **kwargs):
        seen_kwargs.update(kwargs)
        # Simulate Chinese Windows CP936 (GBK) bytes under Python -X utf8.
        return subprocess.CompletedProcess(args, returncode=1, stdout=b"", stderr=b"\xd6\xd0\xce\xc4\xb4\xed\xce\xf3")

    monkeypatch.setenv("COMSPEC", "cmd.exe")
    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(OSError, match=r".+"):
        profile_manifest._create_windows_junction(tmp_path / "src", tmp_path / "dst")
    assert seen_kwargs.get("capture_output") is True
    assert "text" not in seen_kwargs
    assert seen_kwargs.get("creationflags") == getattr(subprocess, "CREATE_NO_WINDOW", 0)


@pytest.mark.parametrize("damage", ["encoding", "projection_mode"])
def test_sync_rebuilds_damaged_manifest(tmp_path: Path, damage: str) -> None:
    profile = _make_profile(tmp_path)
    project = _fresh_project(tmp_path)
    sync_profile_to_project(profile, project, "drama")
    path = project / MANIFEST_FILENAME
    if damage == "encoding":
        path.write_bytes(b"\xff")
    else:
        data = json.loads(path.read_bytes())
        data["projections"] = {"CLAUDE.md": {"mode": []}}
        path.write_text(json.dumps(data), encoding="utf-8")

    sync_profile_to_project(profile, project, "drama")
    assert "AGENTS.md" in json.loads(path.read_bytes())["entries"]
