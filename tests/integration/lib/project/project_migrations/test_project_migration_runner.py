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
from lib.project import project_trash
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import (
    MIGRATION_FAILURE_CODE,
    MIGRATION_FAILURE_FILENAME,
    UnsupportedProjectSchemaError,
    load_migration_verdict,
    record_migration_failure,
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
from lib.workflow.workflow_state import WorkflowStateService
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


def test_corrupted_schema_version_rejected_readonly_not_abort(tmp_projects: Path):
    """schema_version 不可解析的项目只读拒绝：不改盘、不写失败记录、不中断其他项目迁移。"""
    broken_dir = _write_project(tmp_projects, "broken", {"schema_version": "corrupted"})
    before = _snapshot_tree(broken_dir)
    ok_dir = tmp_projects / "ok"
    (ok_dir / "versions").mkdir(parents=True)
    (ok_dir / "project.json").write_text(
        json.dumps({"schema_version": CURRENT_SCHEMA_VERSION, "name": "ok"}),
        encoding="utf-8",
    )
    (ok_dir / "versions" / "versions.json").write_text("{}", encoding="utf-8")

    summary = run_project_migrations(tmp_projects)

    assert summary.failed == ["broken"]
    assert summary.migrated == ["ok"]
    assert _snapshot_tree(broken_dir) == before
    assert not (broken_dir / MIGRATION_FAILURE_FILENAME).exists()
    assert SQLiteHistory(ok_dir).is_enabled()


@pytest.mark.parametrize(
    ("name", "bad_schema"),
    [
        ("future-v23", CURRENT_SCHEMA_VERSION + 1),
        ("numeric-string", str(CURRENT_SCHEMA_VERSION)),
        ("empty", ""),
        ("bool-true", True),
        ("bool-false", False),
    ],
)
def test_future_and_corrupt_schema_version_rejected_across_scanner_guard_summary_and_retry(
    tmp_projects: Path, name: str, bad_schema: object
):
    """未来版本（v23）与非整数/损坏 schema_version 在扫描、只读摘要、写守卫与重试中均只读拒绝且不写 .migration_failure.json。"""
    project_dir = _write_project(
        tmp_projects,
        name,
        {"schema_version": bad_schema, "name": name, "title": "Bad Schema", "episodes": []},
    )
    before = _snapshot_tree(project_dir)

    summary = run_project_migrations(tmp_projects)
    assert summary.failed == [name]
    assert summary.skipped == []
    assert summary.migrated == []
    assert not (project_dir / MIGRATION_FAILURE_FILENAME).exists()
    assert _snapshot_tree(project_dir) == before

    verdict = load_migration_verdict(project_dir)
    assert verdict is not None
    assert verdict.reason
    pm = ProjectManager(tmp_projects.parent)
    project_summary = WorkflowStateService(pm).get_project_summary(name, currency="registered")
    assert project_summary.needs_repair is True
    assert project_summary.repair_reason == verdict.reason

    with pytest.raises(ConflictError) as conflict:
        assert_project_migration_ok(name, pm=pm)
    assert conflict.value.key == MIGRATION_FAILURE_CODE

    retry_verdict = migrate_project_with_verdict(project_dir)
    assert retry_verdict is not None
    assert retry_verdict.reason == verdict.reason
    assert not (project_dir / MIGRATION_FAILURE_FILENAME).exists()
    assert _snapshot_tree(project_dir) == before


def test_schema_incompatibility_takes_precedence_over_stale_migration_failure(tmp_projects: Path):
    """陈旧的 .migration_failure.json 不得掩盖 < v22 项目的 v0.40.0 升级指引。"""
    project_dir = _write_project(tmp_projects, "legacy", {"schema_version": 21, "name": "legacy", "episodes": []})
    record_migration_failure(project_dir, RuntimeError("old v21 transient failure"), schema_version=21)

    verdict = load_migration_verdict(project_dir)
    assert verdict is not None
    assert verdict.schema_version == 21
    assert MIN_SUPPORTED_APP_VERSION in verdict.reason
    assert "old v21 transient failure" not in verdict.reason


@pytest.mark.parametrize("bad_schema", [21, CURRENT_SCHEMA_VERSION + 1, str(CURRENT_SCHEMA_VERSION)])
def test_project_manager_writes_refuse_incompatible_schema_without_touching_disk(
    tmp_projects: Path, bad_schema: object
):
    """ProjectManager 写入口在取锁和写盘前拒绝 < v22 / > v22 / 损坏 schema_version，不留任何锁文件或目录改动。"""
    project_dir = _write_project(
        tmp_projects,
        "blocked",
        {"schema_version": bad_schema, "name": "blocked", "title": "Blocked", "episodes": []},
    )
    before = _snapshot_tree(project_dir)
    pm = ProjectManager(tmp_projects.parent)

    with pytest.raises(UnsupportedProjectSchemaError):
        pm.save_project("blocked", {"schema_version": CURRENT_SCHEMA_VERSION, "title": "Mutated"})
    with pytest.raises(UnsupportedProjectSchemaError):
        pm.update_project("blocked", lambda project: project.update(title="Mutated"))
    with pytest.raises(UnsupportedProjectSchemaError):
        pm.save_script("blocked", {"episode": 1, "scenes": []}, "episode_1.json")
    with pytest.raises(UnsupportedProjectSchemaError), pm.locked_script("blocked", "episode_1.json"):
        pass

    assert _snapshot_tree(project_dir) == before
    assert not (project_dir / ".project.json.lock").exists()
    assert not (project_dir / "scripts").exists()


def test_structural_trash_restore_preserves_v21_snapshot_and_raises(tmp_projects: Path):
    """回收站记录内嵌 v21 结构快照时直接抛出 UnsupportedProjectSchemaError，不降级、不消费记录。"""
    project_dir = _write_project(
        tmp_projects,
        "demo",
        {"schema_version": CURRENT_SCHEMA_VERSION, "name": "demo", "characters": {}, "episodes": []},
    )
    asset_file = project_dir / "assets" / "characters" / "hero.png"
    asset_file.parent.mkdir(parents=True)
    asset_file.write_bytes(b"png-bytes")
    record = project_trash.record_deletion(
        project_dir,
        {"kind": "asset", "asset_type": "character", "name": "Hero"},
        ["assets/characters/hero.png"],
        snapshot=True,
        before={
            "project.json": json.dumps(
                {
                    "schema_version": 21,
                    "name": "demo",
                    "characters": {"Hero": {"name": "Hero", "character_sheet": "assets/characters/hero.png"}},
                    "episodes": [],
                }
            ).encode("utf-8"),
        },
        histories={},
    )
    trash_before = _snapshot_tree(project_trash.trash_dir(project_dir))
    project_json_before = (project_dir / "project.json").read_bytes()

    with pytest.raises(UnsupportedProjectSchemaError) as excinfo:
        project_trash.restore(project_dir, record.id)

    assert excinfo.value.schema_version == 21
    assert MIN_SUPPORTED_APP_VERSION in str(excinfo.value)
    assert [r.id for r in project_trash.list_records(project_dir)] == [record.id]
    assert not asset_file.exists()
    assert _snapshot_tree(project_trash.trash_dir(project_dir)) == trash_before
    assert (project_dir / "project.json").read_bytes() == project_json_before


@pytest.mark.parametrize(
    ("case_name", "entries", "expected_error_key"),
    [
        (
            "non-object-json",
            [("demo/project.json", "[]"), ("demo/versions/versions.json", "{}")],
            "arch_zip_unparsable_member",
        ),
        (
            "directory-entry",
            [("demo/project.json/", b""), ("demo/versions/versions.json", "{}")],
            "arch_zip_unparsable_member",
        ),
        (
            "nested-under-project-json-dir",
            [("demo/project.json/nested.txt", "x"), ("demo/versions/versions.json", "{}")],
            "arch_zip_unparsable_member",
        ),
        (
            "duplicate-project-json",
            [
                ("demo/project.json", json.dumps({"schema_version": CURRENT_SCHEMA_VERSION, "title": "First"})),
                ("demo/project.json", json.dumps({"schema_version": 21, "title": "Second"})),
                ("demo/versions/versions.json", "{}"),
            ],
            "arch_multiple_project_json",
        ),
    ],
)
def test_zip_preflight_rejects_malformed_or_duplicate_project_json_before_extraction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case_name: str,
    entries: list[tuple[str, str | bytes]],
    expected_error_key: str,
):
    """ZIP 预检拒绝非对象 project.json、目录型 project.json/ 与重复 project.json，返回 400 且绝不解包。"""
    archive_path = tmp_path / f"{case_name}.zip"
    with zipfile.ZipFile(archive_path, "w") as zf:
        for arcname, payload in entries:
            zf.writestr(arcname, payload)

    import shutil

    pm = ProjectManager(tmp_path / "data")
    service = ProjectArchiveService(pm)

    def _forbid_extract(*_args, **_kwargs):
        raise AssertionError("extraction must not run when preflight fails")

    monkeypatch.setattr(shutil, "copyfileobj", _forbid_extract)

    with pytest.raises(ProjectArchiveValidationError) as excinfo:
        service.import_project_archive(archive_path)

    assert excinfo.value.status_code == 400
    assert [err.key for err in excinfo.value.errors] == [expected_error_key]
    assert pm.list_projects() == []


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
