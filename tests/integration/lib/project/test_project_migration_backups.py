"""Project migration backup deduplication unit contract."""

import json
from pathlib import Path

import pytest

from lib.artifacts.sqlite_history import SQLiteHistory
from lib.project.project_migrations.runner import CURRENT_SCHEMA_VERSION, migrate_project_dir


def test_failed_retry_does_not_duplicate_an_identical_project_backup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """同一起点版本、内容相同的 project.json 只留一份备份；内容变了才新增。"""
    project_dir = tmp_path / "projects" / "p1"
    project_dir.mkdir(parents=True)
    initial = json.dumps({"schema_version": CURRENT_SCHEMA_VERSION, "name": "p1"}, ensure_ascii=False)
    (project_dir / "project.json").write_text(initial, encoding="utf-8")
    SQLiteHistory(project_dir).create({})

    monkeypatch.setattr("lib.project.project_migrations.runner.CURRENT_SCHEMA_VERSION", CURRENT_SCHEMA_VERSION + 1)

    def bad(_d: Path) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("lib.project.project_migrations.runner.MIGRATORS", {CURRENT_SCHEMA_VERSION: bad})
    for _ in range(3):
        with pytest.raises(RuntimeError):
            migrate_project_dir(project_dir)
    assert len(list(project_dir.glob(f"project.json.bak.v{CURRENT_SCHEMA_VERSION}-*"))) == 1

    updated = json.dumps({"schema_version": CURRENT_SCHEMA_VERSION, "name": "p1", "title": "改过"})
    (project_dir / "project.json").write_text(updated, encoding="utf-8")
    with pytest.raises(RuntimeError):
        migrate_project_dir(project_dir)
    backups = sorted(project_dir.glob(f"project.json.bak.v{CURRENT_SCHEMA_VERSION}-*"))
    assert len(backups) == 2
    assert {b.read_bytes() for b in backups} == {initial.encode(), updated.encode()}
