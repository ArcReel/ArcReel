from pathlib import Path

import pytest

from lib.infra.path_safety import PathTraversalError
from lib.script.source_loader import SourceLoader
from lib.script.source_loader.errors import (
    ConflictError,
    FileSizeExceededError,
    UnsupportedFormatError,
)


def test_load_txt_utf8_no_raw_backup(tmp_path: Path):
    project_source = tmp_path / "source"
    project_source.mkdir()
    src = tmp_path / "novel.txt"
    src.write_bytes("纯 UTF-8 内容".encode())

    result = SourceLoader.load(src, project_source, original_filename="novel.txt")
    assert result.normalized_path == project_source / "novel.txt"
    assert result.normalized_path.read_text(encoding="utf-8") == "纯 UTF-8 内容"
    assert result.raw_path is None
    assert result.used_encoding == "utf-8"
    assert result.original_filename == "novel.txt"


def test_load_gbk_txt_writes_raw_backup(tmp_path: Path):
    project_source = tmp_path / "source"
    project_source.mkdir()
    src = tmp_path / "old_novel.txt"
    src.write_bytes(("第一章\n" * 30).encode("gbk"))

    result = SourceLoader.load(src, project_source, original_filename="old_novel.txt")
    assert result.normalized_path.read_text(encoding="utf-8").startswith("第一章")
    assert result.raw_path == project_source / "raw" / "old_novel.txt"
    assert result.raw_path.read_bytes().startswith(b"\xb5\xda")
    assert result.used_encoding
    assert result.used_encoding.lower() != "utf-8"


def test_load_docx_writes_raw_backup(tmp_path: Path, docx_factory):
    project_source = tmp_path / "source"
    project_source.mkdir()
    src = docx_factory(["docx 内容"])

    result = SourceLoader.load(src, project_source, original_filename=src.name)
    assert result.normalized_path == project_source / src.with_suffix(".txt").name
    assert "docx 内容" in result.normalized_path.read_text(encoding="utf-8")
    assert result.raw_path == project_source / "raw" / src.name
    assert result.raw_path.exists()


def test_load_unsupported_format_raises(tmp_path: Path):
    project_source = tmp_path / "source"
    project_source.mkdir()
    src = tmp_path / "x.doc"
    src.write_bytes(b"binary")
    with pytest.raises(UnsupportedFormatError) as exc_info:
        SourceLoader.load(src, project_source, original_filename="x.doc")
    assert exc_info.value.ext == ".doc"


def test_load_size_limit_raises(tmp_path: Path):
    from lib.i18n import _
    from server.routers.projects._source_uploads import source_loader_http_error

    project_source = tmp_path / "source"
    project_source.mkdir()
    src = tmp_path / "big.txt"
    payload_size = 150_000
    limit_bytes = 50_000
    src.write_bytes(b"a" * payload_size)
    with pytest.raises(FileSizeExceededError) as exc_info:
        SourceLoader.load(src, project_source, original_filename="big.txt", max_bytes=limit_bytes)

    exc = exc_info.value
    assert exc.filename == "big.txt"
    assert exc.size_bytes == payload_size
    assert exc.limit_bytes == limit_bytes

    http_err = source_loader_http_error(exc, lambda key, **kw: _(key, locale="en", **kw))
    assert http_err.status_code == 413
    assert "big.txt" in str(http_err.detail)
    assert "0.1" in str(http_err.detail)


def test_detect_conflict_finds_existing_normalized(tmp_path: Path):
    project_source = tmp_path / "source"
    project_source.mkdir()
    (project_source / "novel.txt").write_text("已存在", encoding="utf-8")

    has_conflict, suggested = SourceLoader.detect_conflict("novel.epub", project_source)
    assert has_conflict is True
    assert suggested == "novel_1"


def test_detect_conflict_finds_existing_raw(tmp_path: Path):
    project_source = tmp_path / "source"
    (project_source / "raw").mkdir(parents=True)
    (project_source / "raw" / "novel.epub").write_bytes(b"raw")

    has_conflict, suggested = SourceLoader.detect_conflict("novel.epub", project_source)
    assert has_conflict is True
    assert suggested == "novel_1"


def test_detect_conflict_no_conflict(tmp_path: Path):
    project_source = tmp_path / "source"
    project_source.mkdir()
    has_conflict, suggested = SourceLoader.detect_conflict("novel.epub", project_source)
    assert has_conflict is False
    assert suggested == "novel"


def test_load_on_conflict_fail_raises(tmp_path: Path):
    project_source = tmp_path / "source"
    project_source.mkdir()
    (project_source / "novel.txt").write_text("已存在", encoding="utf-8")

    src = tmp_path / "novel.txt"
    src.write_bytes("新内容".encode())
    with pytest.raises(ConflictError) as exc_info:
        SourceLoader.load(src, project_source, original_filename="novel.txt", on_conflict="fail")
    assert exc_info.value.suggested_name == "novel_1"


def test_load_on_conflict_replace_overwrites(tmp_path: Path):
    project_source = tmp_path / "source"
    project_source.mkdir()
    (project_source / "novel.txt").write_text("旧内容", encoding="utf-8")

    src = tmp_path / "novel.txt"
    src.write_bytes("新内容".encode())
    result = SourceLoader.load(src, project_source, original_filename="novel.txt", on_conflict="replace")
    assert result.normalized_path.read_text(encoding="utf-8") == "新内容"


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


def test_load_on_conflict_rename_uses_suggested(tmp_path: Path):
    project_source = tmp_path / "source"
    project_source.mkdir()
    (project_source / "novel.txt").write_text("已存在", encoding="utf-8")

    src = tmp_path / "novel.txt"
    src.write_bytes("新内容".encode())
    result = SourceLoader.load(src, project_source, original_filename="novel.txt", on_conflict="rename")
    assert result.normalized_path == project_source / "novel_1.txt"
    assert result.original_filename == "novel_1.txt"


def test_load_chapter_count_propagates_from_epub(tmp_path: Path, epub_factory):
    project_source = tmp_path / "source"
    project_source.mkdir()
    src = epub_factory([("第一章", "正文1"), ("第二章", "正文2")])
    result = SourceLoader.load(src, project_source, original_filename=src.name)
    assert result.chapter_count == 2


def test_detect_conflict_skips_occupied_indices(tmp_path: Path):
    """stem_1 已占用时 suggested_stem 递增到 stem_2。"""
    src = tmp_path / "source"
    src.mkdir()
    (src / "novel.txt").write_text("", encoding="utf-8")
    (src / "novel_1.txt").write_text("", encoding="utf-8")
    has_conflict, suggested = SourceLoader.detect_conflict("novel.epub", src)
    assert has_conflict is True
    assert suggested == "novel_2"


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
