from pathlib import Path

import pytest

from lib.infra.path_safety import PathTraversalError
from lib.script.source_loader import SourceLoader


def test_load_on_conflict_replace_rejects_symlinked_target(tmp_path: Path):
    project_source = tmp_path / "source"
    project_source.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("不可改写", encoding="utf-8")
    (project_source / "novel.txt").symlink_to(outside)
    src = tmp_path / "novel.txt"
    src.write_text("新内容", encoding="utf-8")

    with pytest.raises(PathTraversalError):
        SourceLoader.load(src, project_source, original_filename="novel.txt", on_conflict="replace")

    assert outside.read_text(encoding="utf-8") == "不可改写"


@pytest.mark.parametrize("failure", ["normalized", "raw"])
def test_load_rolls_back_partial_writes(tmp_path: Path, monkeypatch, failure: str):
    project_source = tmp_path / "source"
    project_source.mkdir()
    src = tmp_path / "old.txt"
    src.write_bytes(("第一章\n" * 30).encode("gbk"))

    import lib.script.source_loader.loader as loader_mod

    def fail_write(dst, *_a, **_k):
        Path(dst).write_bytes(b"partial")
        raise OSError("simulated disk full")

    if failure == "raw":
        monkeypatch.setattr(loader_mod.shutil, "copyfile", lambda src, dst: fail_write(dst))
    else:
        monkeypatch.setattr(Path, "write_text", fail_write)

    with pytest.raises(OSError, match=r"simulated disk full"):
        SourceLoader.load(src, project_source, original_filename="old.txt")

    assert not (project_source / "old.txt").exists()
    assert not (project_source / "raw" / "old.txt").exists()
    assert not any(p.is_file() for p in project_source.rglob("*"))


def test_rename_checks_the_case_of_the_actual_backup_extension(tmp_path: Path, monkeypatch):
    source = tmp_path / "source"
    raw = source / "raw"
    raw.mkdir(parents=True)
    (source / "book.txt").write_bytes(b"old")
    existing = raw / "book_1.md"
    existing.write_bytes(b"old backup")
    upload = tmp_path / "book.MD"
    upload.write_bytes("新正文".encode("utf-16"))

    # 在大小写不敏感的文件系统上也模拟区分大小写的查找。
    exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda p: p.name != "book_1.MD" and exists(p))
    result = SourceLoader.load(upload, source, on_conflict="rename")

    assert existing.read_bytes() == b"old backup"
    assert result.raw_path == raw / "book_2.md"
    assert result.raw_path.read_bytes() == upload.read_bytes()
