"""迁移 runner：v0.40.0 (v22) 底线拒绝、幂等、错误隔离与过期备份清理。"""

import json
import os
import time
import zipfile
from pathlib import Path

import pytest

from lib.artifacts.sqlite_history import SQLiteHistory
from lib.i18n import _ as translate_key
from lib.infra.api_errors import ConflictError
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import (
    MIGRATION_FAILURE_CODE,
    MIGRATION_FAILURE_FILENAME,
    UnsupportedProjectSchemaError,
    load_migration_verdict,
)
from lib.project.project_migration_guard import assert_project_migration_ok
from lib.project.project_migrations.runner import (
    CURRENT_SCHEMA_VERSION,
    cleanup_stale_backups,
    migrate_project_dir,
    migrate_project_with_verdict,
    run_project_migrations,
)
from lib.project.project_schema import MIN_SUPPORTED_APP_VERSION, MIN_SUPPORTED_PROJECT_SCHEMA_VERSION
from server.services.project.project_archive import (
    ARCHIVE_MANIFEST_NAME,
    ProjectArchiveService,
    ProjectArchiveValidationError,
)


@pytest.fixture
def tmp_projects(tmp_path: Path) -> Path:
    root = tmp_path / "projects"
    root.mkdir()
    return root


def _write_project(root: Path, name: str, data: dict) -> Path:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "project.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    if data.get("schema_version") == CURRENT_SCHEMA_VERSION:
        SQLiteHistory(d).create({})
    return d


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def test_skip_already_current(tmp_projects: Path):
    _write_project(tmp_projects, "p1", {"schema_version": CURRENT_SCHEMA_VERSION, "name": "p1"})
    summary = run_project_migrations(tmp_projects)
    assert summary.migrated == []
    assert summary.skipped == ["p1"]
    assert summary.failed == []


@pytest.mark.parametrize("raw_schema", [None, 0, 1, 20, 21])
def test_pre_v22_project_dir_rejected_before_writing_any_file(tmp_projects: Path, raw_schema: int | None):
    """低于 v22（含缺失 schema_version）的项目目录在写入任何文件前直接拒绝，指引先升 v0.40.0。"""
    payload: dict[str, object] = {"name": "legacy", "title": "Legacy Show", "episodes": []}
    if raw_schema is not None:
        payload["schema_version"] = raw_schema
    project_dir = _write_project(tmp_projects, "legacy", payload)
    (project_dir / "versions").mkdir()
    (project_dir / "versions" / "versions.json").write_text('{"videos": {}}', encoding="utf-8")
    before = _snapshot_tree(project_dir)
    expected_version = 0 if raw_schema is None else raw_schema

    with pytest.raises(UnsupportedProjectSchemaError) as excinfo:
        migrate_project_dir(project_dir)
    assert excinfo.value.schema_version == expected_version
    assert excinfo.value.min_supported_version == MIN_SUPPORTED_PROJECT_SCHEMA_VERSION
    assert excinfo.value.file == "project.json"
    assert MIN_SUPPORTED_APP_VERSION in str(excinfo.value)
    assert f"v{MIN_SUPPORTED_PROJECT_SCHEMA_VERSION}" in str(excinfo.value)
    assert _snapshot_tree(project_dir) == before

    verdict = migrate_project_with_verdict(project_dir)
    assert verdict is not None
    assert verdict.schema_version == expected_version
    assert MIN_SUPPORTED_APP_VERSION in verdict.reason
    assert not (project_dir / MIGRATION_FAILURE_FILENAME).exists()
    assert _snapshot_tree(project_dir) == before

    _write_project(tmp_projects, "current", {"schema_version": CURRENT_SCHEMA_VERSION, "name": "current"})
    summary = run_project_migrations(tmp_projects)
    assert summary.failed == ["legacy"]
    assert summary.skipped == ["current"]
    assert summary.migrated == []
    assert _snapshot_tree(project_dir) == before

    loaded_verdict = load_migration_verdict(project_dir)
    assert loaded_verdict is not None
    assert MIN_SUPPORTED_APP_VERSION in loaded_verdict.reason
    pm = ProjectManager(tmp_projects.parent)
    with pytest.raises(ConflictError) as conflict:
        assert_project_migration_ok("legacy", pm=pm)
    assert conflict.value.key == MIGRATION_FAILURE_CODE
    assert MIN_SUPPORTED_APP_VERSION in str(conflict.value.params["reason"])


@pytest.mark.parametrize("raw_schema", [None, 0, 20, 21])
@pytest.mark.parametrize("with_manifest", [False, True], ids=["bare-zip", "export-envelope"])
def test_pre_v22_zip_archive_rejected_before_writing_any_file(
    tmp_path: Path, raw_schema: int | None, with_manifest: bool
):
    """离线保存的 < v22 ZIP 归档在解压/写入任何项目文件前被拒绝，并返回全语种 v0.40.0 升级指引。"""
    project_payload: dict[str, object] = {
        "title": "Offline Legacy",
        "content_mode": "narration",
        "episodes": [],
    }
    if raw_schema is not None:
        project_payload["schema_version"] = raw_schema
    archive_path = tmp_path / "offline-legacy.zip"
    with zipfile.ZipFile(archive_path, "w") as zf:
        if with_manifest:
            zf.writestr(f"legacy/{ARCHIVE_MANIFEST_NAME}", json.dumps({"format_version": 2, "project_name": "legacy"}))
        zf.writestr("legacy/project.json", json.dumps(project_payload))
        zf.writestr("legacy/versions/versions.json", "{}")

    data_root = tmp_path / "data"
    pm = ProjectManager(data_root)
    with pytest.raises(ProjectArchiveValidationError) as excinfo:
        ProjectArchiveService(pm).import_project_archive(archive_path)

    assert excinfo.value.status_code == 400
    assert [err.key for err in excinfo.value.errors] == ["arch_project_schema_too_old"]
    expected_version = 0 if raw_schema is None else raw_schema
    assert excinfo.value.errors[0].params == {
        "version": expected_version,
        "min_version": MIN_SUPPORTED_PROJECT_SCHEMA_VERSION,
        "min_app_version": MIN_SUPPORTED_APP_VERSION,
    }
    for locale in ("zh", "en", "ru", "vi"):
        rendered = excinfo.value.errors[0].render(
            lambda key, *, _locale=locale, **kw: translate_key(key, locale=_locale, **kw)
        )
        assert MIN_SUPPORTED_APP_VERSION in rendered
        assert f"v{expected_version}" in rendered
        assert f"v{MIN_SUPPORTED_PROJECT_SCHEMA_VERSION}" in rendered
    assert pm.list_projects() == []
    assert not pm.projects_dir.exists() or list(pm.projects_dir.iterdir()) == []


def test_skip_non_project_dirs(tmp_projects: Path):
    (tmp_projects / "global_assets").mkdir()
    (tmp_projects / "global_assets" / "keep.txt").write_text("x", encoding="utf-8")
    _write_project(tmp_projects, "p1", {"schema_version": CURRENT_SCHEMA_VERSION, "name": "p1"})
    summary = run_project_migrations(tmp_projects)
    assert "global_assets" not in summary.skipped
    assert "global_assets" not in summary.migrated


def test_corrupted_schema_version_skipped_not_abort(tmp_projects: Path):
    """schema_version 不可解析的项目按损坏跳过：不盖戳、不中断其他项目迁移。"""
    _write_project(tmp_projects, "broken", {"schema_version": "corrupted"})
    ok_dir = tmp_projects / "ok"
    (ok_dir / "versions").mkdir(parents=True)
    (ok_dir / "project.json").write_text(
        json.dumps({"schema_version": CURRENT_SCHEMA_VERSION, "name": "ok"}),
        encoding="utf-8",
    )
    (ok_dir / "versions" / "versions.json").write_text("{}", encoding="utf-8")

    summary = run_project_migrations(tmp_projects)

    assert "broken" not in summary.migrated + summary.failed + summary.skipped
    assert summary.migrated == ["ok"]
    data = json.loads((tmp_projects / "broken" / "project.json").read_text(encoding="utf-8"))
    assert data["schema_version"] == "corrupted"
    assert SQLiteHistory(ok_dir).is_enabled()


def test_numeric_string_schema_version_is_not_classified_as_current(tmp_projects: Path):
    """数字字符串也是损坏的持久化版本，不能被误判为已完成迁移。"""
    _write_project(tmp_projects, "numeric-string", {"schema_version": str(CURRENT_SCHEMA_VERSION)})

    summary = run_project_migrations(tmp_projects)

    assert "numeric-string" not in summary.migrated + summary.failed + summary.skipped


def test_falsy_or_bool_schema_version_skipped_not_v0(tmp_projects: Path):
    """空串 / bool 等不可解析版本号按损坏跳过，不误当 v0。"""
    for name, bad in [("empty", ""), ("bool-true", True), ("bool-false", False)]:
        _write_project(tmp_projects, name, {"schema_version": bad})

    summary = run_project_migrations(tmp_projects)

    for name in ("empty", "bool-true", "bool-false"):
        assert name not in summary.migrated + summary.failed + summary.skipped


def test_error_isolated_not_abort(tmp_projects: Path):
    """单个 v22 项目历史激活失败（缺数据库与交换文件）只阻断自己，不中断同批其他项目。"""
    broken = tmp_projects / "broken"
    broken.mkdir()
    (broken / "project.json").write_text(json.dumps({"schema_version": CURRENT_SCHEMA_VERSION}), encoding="utf-8")
    _write_project(tmp_projects, "ok", {"schema_version": CURRENT_SCHEMA_VERSION, "name": "ok"})

    summary = run_project_migrations(tmp_projects)
    assert summary.failed == ["broken"]
    assert summary.skipped == ["ok"]


def test_cleanup_old_backups(tmp_projects: Path):
    p = _write_project(
        tmp_projects,
        "p1",
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json"}],
        },
    )
    old = p / "project.json.bak.v0-100000000"
    new = p / "project.json.bak.v0-9999999999"
    old.write_text("old", encoding="utf-8")
    new.write_text("new", encoding="utf-8")
    old_script = p / "scripts" / "episode_1.json.bak.v7-100000000"
    new_manifest = p / ".arcreel_artifacts.json.bak.v7-9999999999"
    old_script.parent.mkdir()
    old_script.write_text("old-script", encoding="utf-8")
    new_manifest.write_text("new-manifest", encoding="utf-8")
    user_source = p / "source" / "novel.bak.v7-final.txt"
    user_source.parent.mkdir()
    user_source.write_text("user-owned", encoding="utf-8")

    old_clues_dir = p / "clues.bak.v0-100000000"
    new_clues_dir = p / "clues.bak.v0-9999999999"
    old_clues_dir.mkdir()
    (old_clues_dir / "a.png").write_bytes(b"x")
    new_clues_dir.mkdir()

    eight_days_ago = time.time() - 8 * 86400
    os.utime(old, (eight_days_ago, eight_days_ago))
    os.utime(old_script, (eight_days_ago, eight_days_ago))
    os.utime(user_source, (eight_days_ago, eight_days_ago))
    os.utime(old_clues_dir, (eight_days_ago, eight_days_ago))

    cleanup_stale_backups(tmp_projects, max_age_days=7)
    assert not old.exists()
    assert new.exists()
    assert not old_script.exists()
    assert new_manifest.exists()
    assert user_source.read_text(encoding="utf-8") == "user-owned"
    assert not old_clues_dir.exists()
    assert new_clues_dir.exists()


def test_cleanup_retains_recovery_backups_until_schema_promotion_succeeds(tmp_projects: Path) -> None:
    project_dir = _write_project(
        tmp_projects,
        "p1",
        {
            "schema_version": 21,
            "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json"}],
        },
    )
    backups = [
        project_dir / "project.json.bak.v21-100000000",
        project_dir / "scripts" / "episode_1.json.bak.v21-100000000",
        project_dir / ".arcreel_artifacts.json.bak.v21-100000000",
    ]
    expired = time.time() - 8 * 86400
    for backup in backups:
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_text("recovery", encoding="utf-8")
        os.utime(backup, (expired, expired))

    cleanup_stale_backups(tmp_projects, max_age_days=7)

    assert all(backup.exists() for backup in backups)


def test_cleanup_reclaims_every_backup_the_draft_rename_leaves_behind(tmp_projects: Path) -> None:
    project_dir = _write_project(
        tmp_projects,
        "p1",
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json"}],
        },
    )
    drafts_dir = project_dir / "drafts" / "episode_1"
    drafts_dir.mkdir(parents=True)
    backups = [
        drafts_dir / "step1_normalized_script.json.bak.v9-100000000",
        drafts_dir / "step1_segments.invalid.json.bak.v9-100000000",
        drafts_dir / "step1_reference_units.md.bak.v9-100000000",
        drafts_dir / "script_plan_segments.json.bak.v7-100000000",
        project_dir / ".arcreel_artifacts.json.bak.v9-100000000",
    ]
    expired = time.time() - 8 * 86400
    for backup in backups:
        backup.write_text("stale", encoding="utf-8")
        os.utime(backup, (expired, expired))

    cleanup_stale_backups(tmp_projects, max_age_days=7)

    assert [backup for backup in backups if backup.exists()] == []


def test_failed_retry_does_not_duplicate_an_identical_project_backup(tmp_projects: Path, monkeypatch):
    """同一起点版本、内容相同的 project.json 只留一份备份；内容变了才新增。"""
    p = _write_project(tmp_projects, "p1", {"schema_version": CURRENT_SCHEMA_VERSION, "name": "p1"})
    monkeypatch.setattr("lib.project.project_migrations.runner.CURRENT_SCHEMA_VERSION", CURRENT_SCHEMA_VERSION + 1)

    def bad(_d):
        raise RuntimeError("boom")

    monkeypatch.setattr("lib.project.project_migrations.runner.MIGRATORS", {CURRENT_SCHEMA_VERSION: bad})
    for _ in range(3):
        with pytest.raises(RuntimeError):
            migrate_project_dir(p)
    assert len(list(p.glob(f"project.json.bak.v{CURRENT_SCHEMA_VERSION}-*"))) == 1

    (p / "project.json").write_text(
        json.dumps({"schema_version": CURRENT_SCHEMA_VERSION, "name": "p1", "title": "改过"}),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError):
        migrate_project_dir(p)
    backups = sorted(p.glob(f"project.json.bak.v{CURRENT_SCHEMA_VERSION}-*"))
    assert len(backups) == 2
    assert {b.read_bytes() for b in backups} == {
        json.dumps({"schema_version": CURRENT_SCHEMA_VERSION, "name": "p1"}, ensure_ascii=False).encode(),
        json.dumps({"schema_version": CURRENT_SCHEMA_VERSION, "name": "p1", "title": "改过"}).encode(),
    }
