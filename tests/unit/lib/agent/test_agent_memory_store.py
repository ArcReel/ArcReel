import errno
from pathlib import Path
from time import perf_counter

import pytest

from lib.agent import agent_memory_store
from lib.agent.agent_memory_store import (
    INDEX_FILENAME,
    AgentMemoryStore,
    is_valid_memory_filename,
)
from lib.agent.memory_facts import FactStore
from lib.project import project_trash


def _seed(store: AgentMemoryStore, filename: str, content: bytes) -> None:
    store.directory.mkdir(parents=True, exist_ok=True)
    (store.directory / filename).write_bytes(content)


class TestFilenameRule:
    @pytest.mark.parametrize(
        "filename",
        ["a.md", "MEMORY.md", "note-1.md", "note_1.md", "0.md", "a.b.md", "n" * 97 + ".md"],
    )
    def test_accepts_top_level_markdown_names(self, filename):
        assert is_valid_memory_filename(filename)

    @pytest.mark.parametrize(
        "filename",
        [
            "",
            "notes.txt",
            "notes",
            ".hidden.md",
            "-lead.md",
            "sub/notes.md",
            "..\\notes.md",
            "../notes.md",
            "note*s.md",
            "n" * 98 + ".md",
        ],
    )
    def test_rejects_everything_else(self, filename):
        assert not is_valid_memory_filename(filename)


class TestProjectMemoryTrash:
    """项目记忆的删除与清空进项目回收站；恢复时原名被占用则换成仍可见的新名。"""

    def test_long_memory_name_remains_readable_after_conflict_restore(self, tmp_path):
        project_store = AgentMemoryStore.for_project(tmp_path)
        name = "a" * 97 + ".md"
        _seed(project_store, name, b"old")
        FactStore(project_store.directory, tmp_path).clear()
        _seed(project_store, name, b"new")
        [record] = project_trash.list_records(tmp_path)

        [restored] = project_trash.restore(tmp_path, record.id).restored

        restored_name = Path(restored.path).name
        assert restored_name != name
        assert project_store.read(restored_name) == b"old"
        assert {entry["name"] for entry in project_store.overview()["files"]} == {name, restored_name}

    def test_clear_keeps_memory_written_after_the_deletion_snapshot(self, tmp_path, monkeypatch):
        project_store = AgentMemoryStore.for_project(tmp_path)
        _seed(project_store, "old.md", b"old")
        record_deletion = project_trash.record_deletion

        def record_and_write(*args, **kwargs):
            record = record_deletion(*args, **kwargs)
            _seed(project_store, "new.md", b"new")
            return record

        monkeypatch.setattr(project_trash, "record_deletion", record_and_write)
        FactStore(project_store.directory, tmp_path).clear()

        assert project_store.read("new.md") == b"new"
        [record] = project_trash.list_records(tmp_path)
        assert record.files == (".arcreel/memory/old.md",)

    def test_deleted_memory_restores_under_a_new_visible_name(self, tmp_path):
        project_store = AgentMemoryStore.for_project(tmp_path)
        _seed(project_store, "notes.md", b"old")
        project_trash.record_deletion(
            tmp_path, {"kind": "memory", "path": ".arcreel/memory/notes.md"}, [".arcreel/memory/notes.md"]
        )
        _seed(project_store, "notes.md", b"new")

        [record] = project_trash.list_records(tmp_path)
        assert record.object == {"kind": "memory", "path": ".arcreel/memory/notes.md"}
        project_trash.restore(tmp_path, record.id)

        assert project_store.read("notes.md") == b"new"
        assert project_store.read("notes (1).md") == b"old"
        assert [entry["name"] for entry in project_store.overview()["files"]] == ["notes (1).md", "notes.md"]

    def test_clear_becomes_one_record_that_restores_every_file(self, tmp_path):
        project_store = AgentMemoryStore.for_project(tmp_path)
        _seed(project_store, INDEX_FILENAME, b"- [a](a.md)")
        _seed(project_store, "a.md", b"a")
        FactStore(project_store.directory, tmp_path).clear()

        [record] = project_trash.list_records(tmp_path)
        assert record.files == (".arcreel/memory/a.md", ".arcreel/memory/index.md")
        assert project_store.overview()["files"] == []
        project_trash.restore(tmp_path, record.id)

        assert project_store.read("a.md") == b"a"
        assert project_store.read(INDEX_FILENAME) == b"- [a](a.md)"


def test_wiki_links_ignore_stray_brackets_and_scan_long_queries_in_linear_time() -> None:
    assert agent_memory_store.extract_wiki_links("[[[[Page]] [[other.md#sec|alias]]") == ["Page", "other"]
    hostile = '[["#' * 10_000
    started = perf_counter()
    assert agent_memory_store.extract_wiki_links(hostile + "[[Page]]") == ["Page"]
    assert perf_counter() - started < 1


def test_user_memory_clear_reports_undeletable_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = AgentMemoryStore(tmp_path / "memory")
    _seed(store, "old.md", b"old")

    def deny_unlink(*args, **kwargs):
        raise PermissionError(errno.EACCES, "page in use")

    monkeypatch.setattr("os.unlink", deny_unlink)
    with pytest.raises(PermissionError, match="page in use"):
        FactStore(store.directory).clear()
    assert store.read("old.md") == b"old"


def test_overview_tolerates_invalid_yaml_date(tmp_path: Path) -> None:
    store = AgentMemoryStore(tmp_path / "memory")
    _seed(store, "old.md", b"---\ntype: user\ndate: 2026-02-30\n---\n[[topic]]")
    [entry] = store.overview()["files"]
    assert entry["frontmatter"] is None
    assert entry["links"] == ["topic"]
