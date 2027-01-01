from pathlib import Path

from lib.script.source_loader.migration import migrate_project_source_encoding_once


def test_failed_file_does_not_block_other_files_during_one_time_migration(tmp_path: Path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    first = source / "a.txt"
    second = source / "b.txt"
    original = "旧正文".encode("utf-16")
    first.write_bytes(original)
    second.write_bytes(original)
    read_bytes = Path.read_bytes

    def read(path):
        if path == first:
            raise PermissionError
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read)
    result = migrate_project_source_encoding_once(tmp_path)

    assert result == {"migrated": ["b.txt"], "skipped": [], "failed": ["a.txt"]}
    assert second.read_text(encoding="utf-8") == "旧正文"
    assert (source / "raw" / second.name).read_bytes() == original
    assert "FAILED: a.txt" in (tmp_path / ".arcreel" / "migration_errors.log").read_text(encoding="utf-8")
