"""Tests for lib.agent.agent_memory_store."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from time import perf_counter

import pytest

from lib.agent import agent_memory_store
from lib.agent.agent_memory_store import (
    INDEX_FILENAME,
    MAX_FILE_BYTES,
    WIKI_LOG_FILENAME,
    AgentMemoryStore,
    is_valid_memory_filename,
    parse_memory_frontmatter,
)
from lib.infra.api_errors import BadRequestError, NotFoundError
from lib.project import project_trash
from lib.project.project_activity import ACTIVITY_FILENAME, recorded_project_activity


@pytest.fixture
def store(tmp_path):
    return AgentMemoryStore(tmp_path / "memory")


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


class TestFrontmatter:
    def test_parses_name_description_and_type(self):
        raw = b"---\nname: Tone\ndescription: Prefers short lines\ntype: user\n---\nbody\n"
        assert parse_memory_frontmatter(raw) == {
            "name": "Tone",
            "description": "Prefers short lines",
            "type": "user",
        }

    def test_missing_optional_fields_become_none(self):
        assert parse_memory_frontmatter(b"---\ntype: reference\n---\n") == {
            "name": None,
            "description": None,
            "type": "reference",
        }

    @pytest.mark.parametrize(
        "raw",
        [
            b"plain body without frontmatter\n",
            b"---\nname: [unclosed\n---\n",
            b"---\n- just\n- a list\n---\n",
            b"---\nname: Tone\n",
            b"---\ntype: unknown\n---\n",
            b"---\ntype: 3\n---\n",
            b"---\ntype: user\n---\n\xff\xfe",
        ],
    )
    def test_unusable_metadata_yields_no_tag(self, raw):
        assert parse_memory_frontmatter(raw) is None


class TestOverview:
    def test_missing_directory_reads_as_empty(self, store):
        assert store.overview() == {
            "path": str(store.directory),
            "index": {
                "exists": False,
                "filename": INDEX_FILENAME,
                "line_count": 0,
                "byte_size": 0,
                "over_limit": False,
            },
            "log": {
                "exists": False,
                "filename": WIKI_LOG_FILENAME,
                "line_count": 0,
                "byte_size": 0,
                "modified_at": None,
            },
            "files": [],
        }

    def test_lists_only_top_level_markdown_files(self, store):
        store.directory.mkdir(parents=True)
        (store.directory / "notes.md").write_text("body", encoding="utf-8")
        (store.directory / "notes.txt").write_text("body", encoding="utf-8")
        (store.directory / ".hidden.md").write_text("body", encoding="utf-8")
        (store.directory / "nested").mkdir()
        (store.directory / "nested" / "deep.md").write_text("body", encoding="utf-8")

        assert [entry["name"] for entry in store.overview()["files"]] == ["notes.md"]

    def test_index_is_reported_separately_from_files(self, store):
        store.write(INDEX_FILENAME, b"- notes.md\n")
        store.write("notes.md", b"body")

        overview = store.overview()
        assert [entry["name"] for entry in overview["files"]] == ["notes.md"]
        assert overview["index"] == {
            "exists": True,
            "filename": INDEX_FILENAME,
            "line_count": 1,
            "byte_size": len(b"- notes.md"),
            "over_limit": False,
        }

    def test_index_stats_measure_the_stripped_body(self, store):
        """统计口径同装配时的截断：首尾空行不占加载额度。"""
        store.write(INDEX_FILENAME, b"\n- notes.md\n- tone.md\n\n\n")

        index = store.overview()["index"]

        assert (index["line_count"], index["byte_size"]) == (2, len(b"- notes.md\n- tone.md"))

    def test_index_stats_are_zero_when_the_index_is_not_utf8(self, store):
        """索引不是 UTF-8：装配读不进它，统计也不报磁盘上的规模。"""
        store.write(INDEX_FILENAME, "- 说明\n".encode("gbk"))

        assert store.overview()["index"] == {
            "exists": True,
            "filename": INDEX_FILENAME,
            "line_count": 0,
            "byte_size": 0,
            "over_limit": False,
        }

    @pytest.mark.parametrize(
        ("content", "over_limit"),
        [
            (b"line\n" * 200, False),
            (b"line\n" * 200 + b"\n\n", False),
            (b"line\n" * 201, True),
            (b"x" * 25_001, True),
        ],
    )
    def test_index_over_limit_flag(self, store, content, over_limit):
        store.write(INDEX_FILENAME, content)
        assert store.overview()["index"]["over_limit"] is over_limit

    def test_entry_vanishing_after_enumeration_is_skipped(self, store, monkeypatch):
        """枚举之后条目被删除（另一个标签页的删除或清空）：跳过它，其余照常列出。"""
        store.write("gone.md", b"body")
        store.write("notes.md", b"body")
        real_stat = Path.stat

        def stat(self, *args, **kwargs):
            if self.name == "gone.md":
                raise FileNotFoundError(self)
            return real_stat(self, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", stat)

        assert [entry["name"] for entry in store.overview()["files"]] == ["notes.md"]

    def test_entry_carries_size_mtime_and_frontmatter(self, store):
        store.write("tone.md", b"---\nname: Tone\ndescription: Short lines\ntype: feedback\n---\nbody\n")

        entry = store.overview()["files"][0]
        assert entry["size"] == len(b"---\nname: Tone\ndescription: Short lines\ntype: feedback\n---\nbody\n")
        assert entry["modified_at"].endswith("+00:00")
        assert entry["frontmatter"] == {"name": "Tone", "description": "Short lines", "type": "feedback"}

    def test_unparsable_frontmatter_leaves_entry_untagged(self, store):
        store.write("tone.md", b"no frontmatter here\n")
        assert store.overview()["files"][0]["frontmatter"] is None

    def test_symlink_escaping_the_directory_is_not_listed(self, store, tmp_path):
        outside = tmp_path / "outside.md"
        outside.write_text("secret", encoding="utf-8")
        store.directory.mkdir(parents=True)
        (store.directory / "leak.md").symlink_to(outside)

        assert store.overview()["files"] == []


class TestReadWriteDelete:
    def test_write_creates_directory_and_upserts(self, store):
        store.write("notes.md", b"first")
        store.write("notes.md", b"second")

        assert store.read("notes.md") == b"second"
        assert [entry["name"] for entry in store.overview()["files"]] == ["notes.md"]

    def test_write_keeps_no_temp_files_behind(self, store):
        store.write("notes.md", b"body")
        assert [path.name for path in store.directory.iterdir()] == ["notes.md"]

    def test_write_accepts_exactly_the_size_limit(self, store):
        store.write("notes.md", b"x" * MAX_FILE_BYTES)
        assert len(store.read("notes.md")) == MAX_FILE_BYTES

    def test_write_rejects_oversized_body(self, store):
        with pytest.raises(BadRequestError) as excinfo:
            store.write("notes.md", b"x" * (MAX_FILE_BYTES + 1))

        assert excinfo.value.key == "memory_file_too_large"
        assert excinfo.value.params == {"filename": "notes.md", "limit_kib": 256}
        assert not (store.directory / "notes.md").exists()

    def test_read_missing_file_reports_not_found(self, store):
        store.write("notes.md", b"body")
        with pytest.raises(NotFoundError) as excinfo:
            store.read("absent.md")

        assert excinfo.value.key == "memory_file_not_found"
        assert excinfo.value.params == {"filename": "absent.md"}

    def test_read_rejects_directory_shaped_entry(self, store):
        (store.directory / "notes.md").mkdir(parents=True)
        with pytest.raises(NotFoundError):
            store.read("notes.md")

    def test_write_rejects_directory_shaped_entry(self, store):
        (store.directory / "notes.md").mkdir(parents=True)
        with pytest.raises(BadRequestError) as excinfo:
            store.write("notes.md", b"body")

        assert excinfo.value.key == "memory_invalid_filename"

    def test_delete_removes_the_file(self, store):
        store.write("notes.md", b"body")
        store.delete("notes.md")

        assert store.overview()["files"] == []

    def test_delete_allows_the_reserved_index(self, store):
        store.write(INDEX_FILENAME, b"- notes.md\n")
        store.delete(INDEX_FILENAME)

        assert store.overview()["index"]["exists"] is False

    def test_delete_missing_file_reports_not_found(self, store):
        store.directory.mkdir(parents=True)
        with pytest.raises(NotFoundError):
            store.delete("absent.md")

    @pytest.mark.parametrize("filename", ["../escape.md", "notes.txt", ".hidden.md", "sub/notes.md"])
    def test_every_entry_point_rejects_illegal_names(self, store, filename):
        for call in (
            lambda: store.read(filename),
            lambda: store.write(filename, b"body"),
            lambda: store.delete(filename),
        ):
            with pytest.raises(BadRequestError) as excinfo:
                call()
            assert excinfo.value.key == "memory_invalid_filename"

    def test_illegal_name_write_does_not_create_the_directory(self, store):
        with pytest.raises(BadRequestError):
            store.write("../escape.md", b"body")

        assert not store.directory.exists()


class TestClear:
    def test_clear_empties_the_directory_without_an_index(self, store):
        store.write("notes.md", b"body")
        store.write(INDEX_FILENAME, b"- notes.md\n")
        (store.directory / "nested").mkdir()
        (store.directory / "nested" / "deep.md").write_text("body", encoding="utf-8")

        store.clear()

        assert store.directory.is_dir()
        assert list(store.directory.iterdir()) == []
        assert store.overview()["index"]["exists"] is False

    def test_clear_creates_a_missing_directory(self, store):
        store.clear()
        assert store.directory.is_dir()


class TestProjectActivity:
    """项目记忆的增删与清空推进项目的最近活动时间；删掉最新的记忆文件后不回退。"""

    STALE = datetime(2026, 3, 1, 8, 0, tzinfo=UTC)

    @pytest.fixture
    def project_store(self, tmp_path):
        project_store = AgentMemoryStore.for_project(tmp_path)
        project_store.write("notes.md", b"body")
        (tmp_path / ACTIVITY_FILENAME).write_text(self.STALE.isoformat(), encoding="utf-8")
        return project_store

    @pytest.mark.parametrize(
        "action",
        [
            lambda store: store.write("other.md", b"body"),
            lambda store: store.delete("notes.md"),
            lambda store: store.clear(),
        ],
        ids=["write", "delete", "clear"],
    )
    def test_project_memory_changes_move_activity_forward(self, tmp_path, project_store, action):
        action(project_store)

        recorded = recorded_project_activity(tmp_path)
        assert recorded is not None
        assert recorded > self.STALE

    def test_rejected_delete_records_nothing(self, tmp_path, project_store):
        with pytest.raises(NotFoundError):
            project_store.delete("missing.md")

        assert recorded_project_activity(tmp_path) == self.STALE

    def test_user_memory_has_no_project_to_record(self, tmp_path, store):
        store.write("notes.md", b"body")
        store.delete("notes.md")
        store.clear()

        assert not (tmp_path / ACTIVITY_FILENAME).exists()
        assert not (store.directory / ACTIVITY_FILENAME).exists()


class TestProjectMemoryTrash:
    """项目记忆的删除与清空进项目回收站；恢复时原名被占用则换成仍可见的新名。"""

    def test_long_memory_name_remains_readable_after_conflict_restore(self, tmp_path):
        project_store = AgentMemoryStore.for_project(tmp_path)
        name = "a" * 97 + ".md"
        project_store.write(name, b"old")
        project_store.delete(name)
        project_store.write(name, b"new")
        [record] = project_trash.list_records(tmp_path)

        [restored] = project_trash.restore(tmp_path, record.id).restored

        restored_name = Path(restored.path).name
        assert restored_name != name
        assert project_store.read(restored_name) == b"old"
        assert {entry["name"] for entry in project_store.overview()["files"]} == {name, restored_name}

    def test_clear_keeps_memory_written_after_the_deletion_snapshot(self, tmp_path, monkeypatch):
        project_store = AgentMemoryStore.for_project(tmp_path)
        project_store.write("old.md", b"old")
        record_deletion = project_trash.record_deletion

        def record_and_write(*args, **kwargs):
            record = record_deletion(*args, **kwargs)
            project_store.write("new.md", b"new")
            return record

        monkeypatch.setattr(project_trash, "record_deletion", record_and_write)
        project_store.clear()

        assert project_store.read("new.md") == b"new"
        [record] = project_trash.list_records(tmp_path)
        assert record.files == (".arcreel/memory/old.md",)

    def test_deleted_memory_restores_under_a_new_visible_name(self, tmp_path):
        project_store = AgentMemoryStore.for_project(tmp_path)
        project_store.write("notes.md", b"old")
        project_store.delete("notes.md")
        project_store.write("notes.md", b"new")

        [record] = project_trash.list_records(tmp_path)
        assert record.object == {"kind": "memory", "path": ".arcreel/memory/notes.md"}
        project_trash.restore(tmp_path, record.id)

        assert project_store.read("notes.md") == b"new"
        assert project_store.read("notes (1).md") == b"old"
        assert [entry["name"] for entry in project_store.overview()["files"]] == ["notes (1).md", "notes.md"]

    def test_clear_becomes_one_record_that_restores_every_file(self, tmp_path):
        project_store = AgentMemoryStore.for_project(tmp_path)
        project_store.write(INDEX_FILENAME, b"- [a](a.md)")
        project_store.write("a.md", b"a")
        project_store.clear()

        [record] = project_trash.list_records(tmp_path)
        assert record.files == (".arcreel/memory/a.md", ".arcreel/memory/index.md")
        assert project_store.overview()["files"] == []
        project_trash.restore(tmp_path, record.id)

        assert project_store.read("a.md") == b"a"
        assert project_store.read(INDEX_FILENAME) == b"- [a](a.md)"


@pytest.mark.parametrize("project", [False, True])
def test_concurrent_appends_preserve_both_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, project: bool
) -> None:
    store = AgentMemoryStore.for_project(tmp_path) if project else AgentMemoryStore(tmp_path / "memory")
    store.write("log.md", b"base")
    first_writing, second_started, second_written = Event(), Event(), Event()
    write = agent_memory_store.atomic_write_bytes

    def pause_first(path: Path, content: bytes) -> None:
        if content.endswith(b"first"):
            first_writing.set()
            assert second_started.wait(5)
            second_written.wait(0.2)
        write(path, content)
        if content.endswith(b"second"):
            second_written.set()

    def append_second():
        second_started.set()
        store.append("log.md", b"second")

    monkeypatch.setattr(agent_memory_store, "atomic_write_bytes", pause_first)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(store.append, "log.md", b"first")
        assert first_writing.wait(5)
        second = pool.submit(append_second)
        first.result()
        second.result()
    assert store.read("log.md").splitlines() == [b"base", b"first", b"second"]


def test_wiki_links_ignore_stray_brackets_and_scan_long_queries_in_linear_time() -> None:
    assert agent_memory_store.extract_wiki_links("[[[[Page]] [[other.md#sec|alias]]") == ["Page", "other"]
    hostile = '[["#' * 10_000
    started = perf_counter()
    assert agent_memory_store.expand_wiki_link_targets(hostile + "[[Page]]") == hostile + "Page"
    assert perf_counter() - started < 1


def test_memory_title_reads_one_heading_line_and_scans_blank_bodies_in_linear_time() -> None:
    assert agent_memory_store.extract_memory_title("note.md", "#\n# Real title \r\nbody", None) == "Real title"
    started = perf_counter()
    assert agent_memory_store.extract_memory_title("note.md", "\n" * 50_000, None) == "note"
    assert perf_counter() - started < 1
