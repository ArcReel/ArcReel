"""Tests for shared profile catalog reuse and cooperative cancellation in sync_all_agent_profiles."""

import json
import threading
from pathlib import Path

import pytest

import lib.agent.profile_manifest as manifest_mod
import lib.project.agent_profile_sync as sync_mod
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.infra.data_root_layout import DataRootLayout
from lib.project import deleted_projects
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


def _seed_global_skill(layout: DataRootLayout) -> None:
    global_skill = layout.global_skills_dir / "custom-global"
    global_skill.mkdir(parents=True)
    (global_skill / "SKILL.md").write_text(
        "---\nname: custom-global\ndescription: Global test skill\n---\nBody\n",
        encoding="utf-8",
    )


def test_sync_all_agent_profiles_reuses_prepared_catalog_once_per_content_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_root = tmp_path / "data"
    layout = DataRootLayout(data_root)
    layout.projects_dir.mkdir(parents=True)

    _seed_global_skill(layout)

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


def test_sync_skips_project_deleted_before_directory_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pm = ProjectManager(tmp_path)
    project = _seed_project(pm.projects_dir, "demo", "narration")
    move_lock = deleted_projects.project_directory_move_lock

    def delete_before_lock(layout: DataRootLayout):
        monkeypatch.setattr(deleted_projects, "project_directory_move_lock", move_lock)
        deleted_projects.move_in(layout, project, "demo#deleted-20261001T000000Z")
        return move_lock(layout)

    monkeypatch.setattr(deleted_projects, "project_directory_move_lock", delete_before_lock)
    stats = pm.sync_all_agent_profiles()

    assert not project.exists()
    assert stats["skipped"] == 1
    assert stats["failed_projects"] == 0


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

    pm.sync_agent_profile = _stop_after_two
    stats = pm.sync_all_agent_profiles(stop_event=stop_event)

    assert stats["aborted"] is False
    assert synced == ["proj-00", "proj-01"]
    assert (project_dirs[0] / ".arcreel_profile_manifest.json").is_file()
    assert (project_dirs[1] / ".arcreel_profile_manifest.json").is_file()
    assert not (project_dirs[2] / ".arcreel_profile_manifest.json").exists()


def test_sync_all_agent_profiles_invalidates_shared_cache_when_skill_manager_disables_or_removes_global_skill(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test: SkillManager.change mutating global skills mid-batch must never be reverted by stale cache."""
    from lib.agent.skill_manager import SkillManager

    data_root = tmp_path / "data"
    layout = DataRootLayout(data_root)
    layout.projects_dir.mkdir(parents=True)

    _seed_global_skill(layout)

    project_dirs = [_seed_project(layout.projects_dir, f"proj-{idx:02d}", "narration") for idx in range(4)]
    pm = ProjectManager(data_root)

    # Intercept inspect_project_schema right before proj-01 acquires skill_management_lock:
    # at that moment proj-00 has populated prepared_by_mode with custom-global enabled.
    toggled = False
    real_inspect = sync_mod.inspect_project_schema

    def _toggle_mid_batch(project_dir: Path, *args, **kwargs):
        nonlocal toggled
        if project_dir.name == "proj-01" and not toggled:
            toggled = True
            SkillManager(pm).change("toggle", "global", ["custom-global"], enabled=False)
        return real_inspect(project_dir, *args, **kwargs)

    monkeypatch.setattr(sync_mod, "inspect_project_schema", _toggle_mid_batch)

    stats = pm.sync_all_agent_profiles()
    assert stats["aborted"] is False
    assert toggled is True

    # Global skill must remain disabled and absent from EVERY project (never resurrected on proj-01..03).
    for pdir in project_dirs:
        assert not (pdir / ".agents" / "skills" / "custom-global").exists(), f"resurrected in {pdir.name}"
        manifest = json.loads((pdir / ".arcreel_profile_manifest.json").read_text(encoding="utf-8"))
        assert "custom-global" not in manifest.get("skills", {})

    # Also test true concurrent SkillManager.change("remove", ...) racing with sync_all_agent_profiles in two threads
    SkillManager(pm).change("toggle", "global", ["custom-global"], enabled=True)
    monkeypatch.setattr(sync_mod, "inspect_project_schema", real_inspect)

    entered_first_project = threading.Event()
    allow_continue = threading.Event()
    real_sync_one = pm.sync_agent_profile

    def _pause_on_first(project_dir: Path, **kwargs):
        res = real_sync_one(project_dir, **kwargs)
        if project_dir.name == "proj-00":
            entered_first_project.set()
            allow_continue.wait(timeout=5.0)
        return res

    monkeypatch.setattr(pm, "sync_agent_profile", _pause_on_first)
    errors: list[BaseException] = []

    def _run_batch() -> None:
        try:
            pm.sync_all_agent_profiles()
        except BaseException as exc:  # pragma: no cover - diagnostic capture
            errors.append(exc)

    batch_thread = threading.Thread(target=_run_batch)
    batch_thread.start()
    assert entered_first_project.wait(timeout=5.0)

    def _remove_global() -> None:
        try:
            SkillManager(pm).change("remove", "global", ["custom-global"], confirm_overwrite=True)
        except BaseException as exc:  # pragma: no cover - diagnostic capture
            errors.append(exc)

    remove_thread = threading.Thread(target=_remove_global)
    remove_thread.start()
    allow_continue.set()
    batch_thread.join(timeout=10.0)
    remove_thread.join(timeout=10.0)
    assert not batch_thread.is_alive()
    assert not remove_thread.is_alive()
    assert errors == []

    for pdir in project_dirs:
        assert not (pdir / ".agents" / "skills" / "custom-global").exists(), f"resurrected after remove in {pdir.name}"


def test_sync_all_agent_profiles_if_needed_caches_warm_restarts_and_invalidates_on_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_root = tmp_path / "data"
    layout = DataRootLayout(data_root)
    layout.projects_dir.mkdir(parents=True)
    _seed_project(layout.projects_dir, "proj-00", "narration")
    _seed_project(layout.projects_dir, "proj-01", "drama")

    pm = ProjectManager(data_root)
    real_sync_all = pm.sync_all_agent_profiles
    full_sync_calls = 0

    def _counting_sync_all(*, stop_event: threading.Event | None = None):
        nonlocal full_sync_calls
        full_sync_calls += 1
        return real_sync_all(stop_event=stop_event)

    monkeypatch.setattr(pm, "sync_all_agent_profiles", _counting_sync_all)

    # 1. Cold start runs full sync and writes stamp.
    first = pm.sync_all_agent_profiles_if_needed()
    assert full_sync_calls == 1
    assert not first.get("stamp_hit")

    # 2. Unchanged warm restart hits stamp without scanning projects.
    second = pm.sync_all_agent_profiles_if_needed()
    assert full_sync_calls == 1
    assert second.get("stamp_hit") is True

    # 3. Adding a project invalidates the stamp and triggers full sync.
    _seed_project(layout.projects_dir, "proj-02", "narration")
    third = pm.sync_all_agent_profiles_if_needed()
    assert full_sync_calls == 2
    assert not third.get("stamp_hit")
    assert (layout.projects_dir / "proj-02" / ".arcreel_profile_manifest.json").is_file()

    # 4. Adding a global skill invalidates the stamp and propagates to all projects.
    _seed_global_skill(layout)
    fourth = pm.sync_all_agent_profiles_if_needed()
    assert full_sync_calls == 3
    assert not fourth.get("stamp_hit")
    assert (layout.projects_dir / "proj-00" / ".agents" / "skills" / "custom-global" / "SKILL.md").is_file()

    # 5. App version bump invalidates the stamp.
    monkeypatch.setattr(sync_mod, "app_version", lambda: "9.9.9-test")
    fifth = pm.sync_all_agent_profiles_if_needed()
    assert full_sync_calls == 4
    assert not fifth.get("stamp_hit")

    # 6. Cancelled sync does not persist a stamp, so the next restart still runs full sync.
    _seed_project(layout.projects_dir, "proj-03", "narration")
    stop_event = threading.Event()
    stop_event.set()
    pm.sync_all_agent_profiles_if_needed(stop_event=stop_event)
    assert full_sync_calls == 5
    sixth = pm.sync_all_agent_profiles_if_needed()
    assert full_sync_calls == 6
    assert not sixth.get("stamp_hit")
    assert (layout.projects_dir / "proj-03" / ".arcreel_profile_manifest.json").is_file()
