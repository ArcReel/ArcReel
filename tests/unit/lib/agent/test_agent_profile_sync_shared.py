"""Unit tests for shared profile catalog reuse and cooperative cancellation in sync_all_agent_profiles."""

import json
import threading
from pathlib import Path

import pytest

import lib.agent.profile_manifest as manifest_mod
import lib.project.agent_profile_sync as sync_mod
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.infra.data_root_layout import DataRootLayout
from lib.project.project_manager import ProjectManager
from lib.project.project_migrations.runner import CURRENT_SCHEMA_VERSION


def _seed_project(projects_dir: Path, name: str, content_mode: str) -> Path:
    pdir = projects_dir / name
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "project.json").write_text(
        json.dumps(
            {
                "name": name,
                "schema_version": CURRENT_SCHEMA_VERSION,
                "content_mode": content_mode,
                "episodes": [],
            }
        ),
        encoding="utf-8",
    )
    SQLiteHistory(pdir).create({})
    return pdir


def test_sync_all_agent_profiles_reuses_prepared_catalog_once_per_content_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_root = tmp_path / "data"
    layout = DataRootLayout(data_root)
    layout.projects_dir.mkdir(parents=True)

    # Seed a global skill too so global skill loading is exercised via the shared cache
    global_skill = layout.global_skills_dir / "custom-global"
    global_skill.mkdir(parents=True)
    (global_skill / "SKILL.md").write_text(
        "---\nname: custom-global\ndescription: Global test skill\n---\nBody\n",
        encoding="utf-8",
    )

    project_dirs = []
    for idx in range(10):
        mode = "narration" if idx % 2 == 0 else "drama"
        project_dirs.append(_seed_project(layout.projects_dir, f"proj-{idx:02d}", mode))

    prepare_calls: list[str] = []
    real_prepare = manifest_mod.prepare_profile_for_mode

    def _counting_prepare(profile_dir: Path, content_mode, global_skills_dir: Path):
        prepare_calls.append(content_mode)
        return real_prepare(profile_dir, content_mode, global_skills_dir)

    shared_load_calls = 0
    real_load_shared = manifest_mod.load_shared_skill_sources

    def _counting_load_shared(*args, **kwargs):
        nonlocal shared_load_calls
        shared_load_calls += 1
        return real_load_shared(*args, **kwargs)

    monkeypatch.setattr(sync_mod, "prepare_profile_for_mode", _counting_prepare)
    monkeypatch.setattr(manifest_mod, "load_shared_skill_sources", _counting_load_shared)

    pm = ProjectManager(data_root)
    stats = pm.sync_all_agent_profiles()

    assert stats["aborted"] is False
    assert stats["failed_projects"] == 0
    assert sorted(prepare_calls) == ["drama", "narration"]
    assert shared_load_calls == 2

    for pdir in project_dirs:
        assert (pdir / "AGENTS.md").is_file()
        assert (pdir / "CLAUDE.md").is_file()
        assert (pdir / ".agents" / "skills" / "custom-global" / "SKILL.md").is_file()
        assert (pdir / ".arcreel_profile_manifest.json").is_file()


def test_sync_all_agent_profiles_honors_stop_event_between_projects(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    layout = DataRootLayout(data_root)
    layout.projects_dir.mkdir(parents=True)
    project_dirs = [_seed_project(layout.projects_dir, f"proj-{idx:02d}", "narration") for idx in range(6)]

    stop_event = threading.Event()
    pm = ProjectManager(data_root)
    synced: list[str] = []
    real_sync = pm.sync_agent_profile

    def _stop_after_two(project_dir: Path, **kwargs):
        result = real_sync(project_dir, **kwargs)
        synced.append(project_dir.name)
        if len(synced) == 2:
            stop_event.set()
        return result

    pm.sync_agent_profile = _stop_after_two  # type: ignore[method-assign]
    stats = pm.sync_all_agent_profiles(stop_event=stop_event)

    assert stats["aborted"] is False
    assert synced == ["proj-00", "proj-01"]
    assert (project_dirs[0] / ".arcreel_profile_manifest.json").is_file()
    assert (project_dirs[1] / ".arcreel_profile_manifest.json").is_file()
    assert not (project_dirs[2] / ".arcreel_profile_manifest.json").exists()
