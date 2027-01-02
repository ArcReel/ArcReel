"""Unit tests for single-pass os.scandir backup discovery and stale backup cleanup."""

from pathlib import Path

from lib.project.project_migrations.backups import (
    parse_versioned_backup_name,
    versioned_backup_candidates,
)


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
