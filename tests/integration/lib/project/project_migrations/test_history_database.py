import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from lib.artifacts.sqlite_history import SQLiteHistory
from lib.project import history_activation
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import MIGRATION_FAILURE_FILENAME, UnsupportedProjectSchemaError
from lib.project.project_migration_report import (
    MigrationAdjustment,
    load_migration_report,
    visible_migration_report,
)
from lib.project.project_migrations.runner import migrate_project_dir, run_project_migrations
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from server.services.project.project_archive import ProjectArchiveService, ProjectArchiveValidationError


@pytest.mark.parametrize(
    ("history", "reason"),
    [
        (None, None),
        ("[", None),
        ("[]", None),
        ('{"videos":{"a":{"versions":[],"current_version":"invalid"}}}', "invalid current version: videos/a"),
        ('{"videos":{"a":{"versions":[{"file":"versions/videos/a.mp4"}]}}}', "invalid version number: videos/a"),
    ],
)
def test_current_archive_requires_valid_exchange_history(tmp_path, history, reason):
    archive = tmp_path / "broken.zip"
    with ZipFile(archive, "w") as output:
        output.writestr(
            "demo/project.json",
            json.dumps({"schema_version": CURRENT_PROJECT_SCHEMA_VERSION, "content_mode": "drama"}),
        )
        if history is not None:
            output.writestr("demo/versions/versions.json", history)
    projects = ProjectManager(tmp_path / "target")
    with pytest.raises(ProjectArchiveValidationError) as failure:
        ProjectArchiveService(projects).import_project_archive(archive)
    assert failure.value.status_code == 400
    [error] = failure.value.errors
    if reason is None:
        assert error.key == "arch_version_history_malformed"
        assert error.params == {"location": "versions/versions.json"}
    else:
        assert error.key == "arch_project_migration_failed"
        assert error.params == {"reason": reason}
    assert projects.list_projects() == []


def test_sqlite_archive_rejects_malformed_unknown_bucket(tmp_path):
    source = ProjectManager(tmp_path / "source")
    source.create_project("demo")
    project = source.create_project_metadata("demo") | {"schema_version": CURRENT_PROJECT_SCHEMA_VERSION}
    archive = tmp_path / "broken.zip"
    with ZipFile(archive, "w") as output:
        output.writestr("demo/project.json", json.dumps(project))
        output.writestr("demo/versions/versions.json", '{"unknown":7}')
    projects = ProjectManager(tmp_path / "target")
    with pytest.raises(ProjectArchiveValidationError) as failure:
        ProjectArchiveService(projects).import_project_archive(archive)
    assert failure.value.status_code == 400
    assert [error.key for error in failure.value.errors] == ["arch_version_history_malformed"]
    assert projects.list_projects() == []


def test_current_native_project_prefers_its_database_and_retires_conflicting_exchange(tmp_path, monkeypatch):
    (tmp_path / "project.json").write_text(json.dumps({"schema_version": CURRENT_PROJECT_SCHEMA_VERSION}))
    store = SQLiteHistory(tmp_path)
    store.path.parent.mkdir()
    source = store.path.with_name("versions.json")
    source.write_text('{"videos":{}}')
    assert migrate_project_dir(tmp_path)
    assert store.snapshot() == {"videos": {}}
    source.write_text('{"audio":{}}')

    def report_unavailable(*args, **kwargs):
        raise OSError("report unavailable")

    with monkeypatch.context() as fault:
        fault.setattr(history_activation, "extend_migration_report", report_unavailable)
        with pytest.raises(OSError, match="report unavailable"):
            migrate_project_dir(tmp_path)
    assert json.loads(source.read_bytes()) == {"audio": {}}

    assert migrate_project_dir(tmp_path)
    assert not source.exists()
    assert store.snapshot() == {"videos": {}}
    report = load_migration_report(tmp_path)
    assert report is not None
    assert report.adjusted[-1].backup
    assert json.loads((tmp_path / report.adjusted[-1].backup).read_bytes()) == {"audio": {}}


@pytest.mark.parametrize("history", ['{"videos":{}}', '{"future_bucket":{"a":{"versions":[]}}}'])
def test_future_schema_project_is_not_mutated_by_startup_or_archive_import(tmp_path: Path, history: str) -> None:
    future_version = CURRENT_PROJECT_SCHEMA_VERSION + 1
    projects_dir = tmp_path / "projects"
    project_dir = projects_dir / "future"
    (project_dir / "versions").mkdir(parents=True)
    (project_dir / "project.json").write_text(json.dumps({"schema_version": future_version}))
    exchange = project_dir / "versions" / "versions.json"
    exchange.write_text(history)

    with pytest.raises(UnsupportedProjectSchemaError) as excinfo:
        migrate_project_dir(project_dir)
    assert excinfo.value.schema_version == future_version
    summary = run_project_migrations(projects_dir)
    assert summary.skipped == []
    assert summary.migrated == []
    assert summary.failed == ["future"]
    assert not (project_dir / MIGRATION_FAILURE_FILENAME).exists()
    assert exchange.read_text() == history
    assert not SQLiteHistory(project_dir).path.exists()

    archive = tmp_path / "future.zip"
    with ZipFile(archive, "w") as output:
        output.writestr("future/project.json", json.dumps({"schema_version": future_version, "content_mode": "drama"}))
        output.writestr("future/versions/versions.json", history)
    projects = ProjectManager(tmp_path / "target")
    with pytest.raises(ProjectArchiveValidationError) as rejected:
        ProjectArchiveService(projects).import_project_archive(archive)
    assert rejected.value.status_code == 400
    assert projects.list_projects() == []


def test_v22_project_finalizes_pending_v20_history_checkpoint(tmp_path: Path) -> None:
    """Already-v22 project carrying .history-v20.pending.json from v0.40.0 finalizes into visible_migration_report."""
    projects_dir = tmp_path / "projects"
    project_dir = projects_dir / "demo"
    project_dir.mkdir(parents=True)
    (project_dir / "project.json").write_text(
        json.dumps({"schema_version": 22, "name": "demo"}),
        encoding="utf-8",
    )
    SQLiteHistory(project_dir).create({})
    carried_adjustment = MigrationAdjustment(
        code="history_conflict_preserved",
        file="versions/history.sqlite3",
        backup="versions/history.sqlite3.kept.v20-100000000/history.sqlite3",
    )
    pending = project_dir / ".history-v20.pending.json"
    pending.write_text(
        json.dumps({"project": {"name": "demo"}, "adjusted": [carried_adjustment.model_dump()]}),
        encoding="utf-8",
    )
    conflict = project_dir / ".history-conflict-v20.pending.json"
    conflict.write_text(json.dumps("history.sqlite3.kept.v20-100000000"), encoding="utf-8")

    summary = run_project_migrations(projects_dir)
    assert summary.failed == []
    assert not pending.exists()
    assert not conflict.exists()

    report = visible_migration_report(project_dir)
    assert report is not None
    assert report.complete is True
    assert carried_adjustment in report.adjusted
