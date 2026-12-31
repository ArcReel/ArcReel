"""Unit tests for single-pass os.scandir backup discovery and stale backup cleanup."""

import json
import os
import threading
import time
from pathlib import Path

from lib.artifacts.sqlite_history import SQLiteHistory
from lib.project.project_migrations.backups import (
    parse_versioned_backup_name,
    versioned_backup_candidates,
)
from lib.project.project_migrations.runner import CURRENT_SCHEMA_VERSION, cleanup_stale_backups


def _seed_project(
    projects_dir: Path,
    name: str,
    *,
    schema_version: int = CURRENT_SCHEMA_VERSION,
    episodes: list[dict] | None = None,
    extra: dict | None = None,
) -> Path:
    pdir = projects_dir / name
    pdir.mkdir(parents=True, exist_ok=True)
    payload: dict[str, object] = {
        "name": name,
        "schema_version": schema_version,
        "episodes": episodes if episodes is not None else [],
    }
    if extra:
        payload.update(extra)
    (pdir / "project.json").write_text(json.dumps(payload), encoding="utf-8")
    if schema_version == CURRENT_SCHEMA_VERSION:
        SQLiteHistory(pdir).create({})
    return pdir


def _touch_age(path: Path, age_days: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text("data", encoding="utf-8")
    ts = time.time() - age_days * 86400
    os.utime(path, (ts, ts))
    return path


def test_parse_and_versioned_backup_candidates_exact_matching(tmp_path: Path) -> None:
    assert parse_versioned_backup_name("project.json.bak.v22-1700000000") == ("project.json", "22")
    assert parse_versioned_backup_name("project.json.kept.v22-1700000000") is None
    assert parse_versioned_backup_name("project.json.bak.v22-notdigits") is None
    assert parse_versioned_backup_name("project.json.bak.v22-") is None
    assert parse_versioned_backup_name("plain.json") is None

    src = tmp_path / "project.json"
    src.write_text("{}", encoding="utf-8")
    v1 = (tmp_path / "project.json.bak.v1-100").resolve()
    v22 = (tmp_path / "project.json.bak.v22-200").resolve()
    v23 = (tmp_path / "project.json.bak.v23-300").resolve()
    kept = (tmp_path / "project.json.kept.v22-200").resolve()
    bad_ts = (tmp_path / "project.json.bak.v22-abc").resolve()
    other = (tmp_path / "other.json.bak.v22-200").resolve()
    for path in (v1, v22, v23, kept, bad_ts, other):
        path.write_text("x", encoding="utf-8")

    found = [p.resolve() for p in versioned_backup_candidates(src, (22, 1))]
    assert found == [v22, v1]
    assert versioned_backup_candidates(tmp_path / "missing-dir" / "project.json", (1, 22)) == []


def test_cleanup_stale_backups_covers_all_migration_sources_and_preserves_fresh_and_symlinks(
    tmp_path: Path,
) -> None:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir()
    pdir = _seed_project(
        projects_dir,
        "alpha",
        episodes=[{"episode": 1, "script_file": "scripts/episode_1.json"}],
    )

    # Stale backups that MUST be deleted
    stale_files = [
        _touch_age(pdir / "project.json.bak.v22-1000", 10),
        _touch_age(pdir / "project.json.bak.v23-1001", 10),
        _touch_age(pdir / ".arcreel_artifacts.json.bak.v9-1002", 10),
        _touch_age(pdir / "versions" / "versions.json.bak.v21-1003", 10),
        _touch_age(pdir / "scripts" / "episode_1.json.bak.v22-1004", 10),
        _touch_age(pdir / "drafts" / "episode_1" / "step1_segments.json.bak.v9-1005", 10),
        _touch_age(pdir / "drafts" / "episode_1" / "script_plan_segments.json.bak.v22-1006", 10),
        # Timeline backup with live source AND timeline backup whose source was deleted
        _touch_age(pdir / "edit_timelines" / "episode_1" / "tl-live.json.bak.v22-1007", 10),
        _touch_age(pdir / "edit_timelines" / "episode_1" / "tl-orphan.json.bak.v22-1008", 10),
        _touch_age(pdir / "source" / "snapshots" / "note.txt.bak.v22-1009", 10),
        _touch_age(pdir / "subtitles" / "episode_1" / "sub.use_tts.json.bak.v20-1010", 10),
        _touch_age(pdir / "presentations" / "episode_1" / "pres.use_tts.json.bak.v20-1011", 10),
    ]
    # Live source files required for timeline / use_tts matching
    (pdir / "edit_timelines" / "episode_1" / "tl-live.json").write_text("{}", encoding="utf-8")
    (pdir / "subtitles" / "episode_1" / "sub.use_tts.json").write_text("{}", encoding="utf-8")
    (pdir / "presentations" / "episode_1" / "pres.use_tts.json").write_text("{}", encoding="utf-8")

    # Stale clues backup directory MUST be deleted
    stale_clues = pdir / "clues.bak.v0-1012"
    stale_clues.mkdir()
    (stale_clues / "item.txt").write_text("old", encoding="utf-8")
    _touch_age(stale_clues, 10)

    # Fresh backups, kept copies, untracked files, wrong versions, and symlinks MUST survive
    preserved = [
        _touch_age(pdir / "project.json.bak.v22-2000", 1),
        _touch_age(pdir / "project.json.kept.v22-2001", 30),
        _touch_age(pdir / "untracked.json.bak.v22-2002", 30),
        _touch_age(pdir / "project.json.bak.v99-2003", 30),
        _touch_age(pdir / "source" / "snapshots" / "note.txt.bak.v21-2004", 30),
        _touch_age(pdir / "subtitles" / "episode_1" / "missing.use_tts.json.bak.v20-2005", 30),
    ]
    fresh_clues = pdir / "clues.bak.v0-2006"
    fresh_clues.mkdir()
    _touch_age(fresh_clues, 1)

    # Symlink backup file MUST NOT be unlinked or followed
    external_target = tmp_path / "outside-secret.txt"
    external_target.write_text("keep-me", encoding="utf-8")
    symlink_bak = pdir / "project.json.bak.v22-3000"
    _touch_age(external_target, 10)
    symlink_bak.symlink_to(external_target)
    if os.utime in os.supports_follow_symlinks:
        os.utime(symlink_bak, (0, 0), follow_symlinks=False)

    # Legacy-storyboard v23 project MUST keep v23 backups while still cleaning < v23
    legacy_sb = _seed_project(
        projects_dir,
        "legacy-sb",
        episodes=[{"episode": 1, "script_file": "scripts/episode_1.json"}],
        extra={"generation_mode": "storyboard", "storyboard_basis_version": 2},
    )
    sb_v23 = _touch_age(legacy_sb / "project.json.bak.v23-4000", 10)
    sb_v22 = _touch_age(legacy_sb / "project.json.bak.v22-4001", 10)

    cleanup_stale_backups(projects_dir, max_age_days=7)

    assert [p for p in stale_files if p.exists()] == []
    assert not stale_clues.exists()
    assert [p for p in preserved if not p.exists()] == []
    assert fresh_clues.is_dir()
    assert symlink_bak.is_symlink()
    assert external_target.read_text(encoding="utf-8") == "keep-me"
    assert sb_v23.exists()
    assert not sb_v22.exists()


def test_cleanup_stale_backups_handles_over_100_projects_and_cooperative_stop(tmp_path: Path) -> None:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir()
    stale_paths: list[Path] = []
    fresh_paths: list[Path] = []
    for idx in range(110):
        episodes = [{"episode": ep, "script_file": f"scripts/episode_{ep}.json"} for ep in range(1, 6)]
        pdir = _seed_project(projects_dir, f"p-{idx:03d}", episodes=episodes)
        stale_paths.append(_touch_age(pdir / "drafts" / "episode_1" / "step1_segments.json.bak.v9-100", 9))
        fresh_paths.append(_touch_age(pdir / "drafts" / "episode_1" / "step1_segments.json.bak.v9-200", 1))

    # Cooperative stop before any work leaves files intact
    already_stopped = threading.Event()
    already_stopped.set()
    cleanup_stale_backups(projects_dir, max_age_days=7, stop_event=already_stopped)
    assert all(p.exists() for p in stale_paths)

    # Full run deletes every stale backup across all 110 projects and keeps fresh ones
    cleanup_stale_backups(projects_dir, max_age_days=7)
    assert not any(p.exists() for p in stale_paths)
    assert all(p.exists() for p in fresh_paths)
