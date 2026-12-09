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


def test_load_rolls_back_normalized_when_raw_backup_fails(tmp_path: Path, monkeypatch):
    """raw 备份失败时 normalized .txt 被回滚，不留孤儿文件（原子性契约）。"""
    project_source = tmp_path / "source"
    project_source.mkdir()
    src = tmp_path / "old.txt"
    src.write_bytes(("第一章\n" * 30).encode("gbk"))

    import lib.script.source_loader.loader as loader_mod

    def _boom(*_a, **_k):
        raise OSError("simulated disk full")

    monkeypatch.setattr(loader_mod.shutil, "copyfile", _boom)

    with pytest.raises(OSError, match=r"simulated disk full"):
        SourceLoader.load(src, project_source, original_filename="old.txt")

    assert not (project_source / "old.txt").exists()
    assert not (project_source / "raw" / "old.txt").exists()
