import os
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event

import pytest

from lib.artifacts.formal_write import formal_write_transaction, project_metadata_lock
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.artifacts.version_manager import VersionManager
from lib.infra.project_write_journal import track_write
from lib.project import project_trash
from lib.project.project_manager import ProjectManager


class TestSqliteHistory:
    @pytest.mark.parametrize(
        ("kind", "key"), [("character_derivatives", "Hero/Armor"), ("characters", "Café"), ("characters", "Cafe\u0301")]
    )
    def test_version_allocation_before(self, tmp_path, kind, key):
        pm = ProjectManager(tmp_path)
        pm.create_project("demo")
        path = pm.get_project_path("demo")
        manager = VersionManager(path)
        manager.enable_sqlite_history()
        assert manager.get_versions(kind, key) == {"versions": [], "current_version": 0}
        current = path / "current.png"
        current.write_bytes(b"image")
        assert manager.add_version(kind, key, "one", current) == 1
        assert manager.add_version(kind, key, "two", current) == 2
        manager.restore_version(kind, key, 1, current)
        second = manager.get_versions(kind, key)["versions"][1]
        assert key in second["file"]
        manager.delete_history_version(second["file"])
        assert manager.add_version(kind, key, "replacement", current) == 2

    def test_legacy_missing_selection(self, tmp_path):
        manager = VersionManager(tmp_path)
        manager.enable_sqlite_history({"characters": {"Hero": {"versions": []}}})
        assert manager.get_versions("characters", "Hero") == {"versions": [], "current_version": 0}

    def test_append_with_legacy_missing_pointer(self, tmp_path):
        manager = VersionManager(tmp_path)
        history = {
            "characters": {"Hero": {"versions": [{"version": 7, "file": "versions/characters/Hero_v7_old.png"}]}}
        }
        manager.enable_sqlite_history(history)
        current = tmp_path / "current.png"
        current.write_bytes(b"image")
        assert manager.add_version("characters", "Hero", "", current) == 8
        assert manager.get_current_version("characters", "Hero") == 8

    def test_unicode_resource_ids_remain_distinct(self, tmp_path):
        manager = VersionManager(tmp_path)
        manager.enable_sqlite_history()
        current = tmp_path / "current.png"
        current.write_bytes(b"image")
        for name in ("Café", "Cafe\u0301"):
            assert manager.add_version("characters", name, "", current) == 1
        assert manager.add_version("characters", "Café", "", current) == 2
        assert manager.get_current_version("characters", "Cafe\u0301") == 1
        assert not manager.versions_file.exists()


@pytest.fixture
def disable_build_close_checkpoint(monkeypatch):
    connect = sqlite3.connect

    def open_database(database, *args, **kwargs):
        db = connect(database, *args, **kwargs)
        if Path(database).name.startswith(".history-build-"):
            db.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
        return db

    monkeypatch.setattr(sqlite3, "connect", open_database)


def test_published_main_file_contains_complete_history(tmp_path, disable_build_close_checkpoint):
    history = SQLiteHistory(tmp_path / "source")
    records = {
        "videos": {"clip": {"current_version": 2, "versions": [{"version": 1}, {"version": 2, "prompt": "next"}]}},
        "audio": {},
    }
    history.create(records)

    copied = SQLiteHistory(tmp_path / "copy")
    copied.path.parent.mkdir(parents=True)
    copied.path.write_bytes(history.path.read_bytes())
    with closing(sqlite3.connect(copied.path)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        tables = {name for (name,) in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        assert {
            "history_bucket",
            "history_state",
            "resource",
            "version_record",
            "media_locator",
            "staged_file",
            "undo_file",
            "undo_resource",
            "undo_version",
            "undo_media_locator",
        } <= tables
    assert len(copied.revision()) == 16
    assert copied.snapshot() == records
    assert list(history.path.parent.iterdir()) == [history.path]


def test_create_project_can_journal_first_save(tmp_path, disable_build_close_checkpoint):
    projects = ProjectManager(tmp_path)
    with projects.creating_project("demo", publish=False):
        projects.create_project_metadata("demo", title="First save")

    assert projects.load_project("demo")["title"] == "First save"


def test_compensation_after_another_writer_selected(tmp_path):
    manager = VersionManager(tmp_path)
    manager.enable_sqlite_history()
    current = tmp_path / "current.mp4"
    selected = Event()
    replacement = Event()

    def commit(prompt):
        staged = tmp_path / f"{prompt}.mp4"
        staged.write_bytes(prompt.encode())
        return (
            VersionManager(tmp_path)
            .commit_staged_paid_version(
                "videos", "E1S01", prompt, staged_file=staged, current_file=current, select_current=True
            )
            .version
        )

    def later_failure():
        version = commit("first")
        selected.set()
        assert replacement.wait(10)
        return manager.reject_current_version("videos", "E1S01", rejected_version=version, current_file=current)

    with ThreadPoolExecutor() as pool:
        compensation = pool.submit(later_failure)
        try:
            assert selected.wait(10)
            second = commit("second")
        finally:
            replacement.set()
        assert not compensation.result()
    assert manager.get_current_version("videos", "E1S01") == second
    assert current.read_bytes() == b"second"


def test_append_never_opens_legacy_history(tmp_path):
    manager = VersionManager(tmp_path)
    manager.enable_sqlite_history()
    manager.versions_file.write_text("retired legacy history", encoding="utf-8")
    target = manager.versions_file.resolve()
    opened: list[Path] = []
    active = [True]

    def audit(event: str, args: tuple[object, ...]) -> None:
        if not active[0] or event != "open" or not args:
            return
        candidate = args[0]
        if isinstance(candidate, (str, os.PathLike)) and Path(candidate).resolve(strict=False) == target:
            opened.append(Path(candidate))

    sys.addaudithook(audit)
    try:
        assert manager.add_version("characters", "Alice", "one") == 1
    finally:
        active[0] = False
    assert opened == []
    assert manager.versions_file.read_text(encoding="utf-8") == "retired legacy history"


def test_sqlite_reads_succeed_without_project_metadata_lock(tmp_path):
    projects = ProjectManager(tmp_path)
    projects.create_project("demo")
    project = projects.get_project_path("demo")
    manager = VersionManager(project)
    manager.enable_sqlite_history()
    source = project / "sheet.png"
    source.write_bytes(b"alice-v1")
    assert manager.add_version("characters", "Alice", "v1", source) == 1

    entered = Event()
    release = Event()

    def hold_metadata_lock() -> None:
        with project_metadata_lock(project):
            track_write(source)
            entered.set()
            assert release.wait(10)

    with ThreadPoolExecutor(max_workers=1) as pool:
        holder = pool.submit(hold_metadata_lock)
        try:
            assert entered.wait(10)
            reader = VersionManager(projects.get_project_path("demo"))
            assert reader.get_versions("characters", "Alice")["current_version"] == 1
            current = reader.get_current_record("characters", "Alice")
            assert current is not None
            assert current["prompt"] == "v1"
            assert list(reader.sqlite.resource_keys("characters")) == [("characters", "Alice")]
            assert isinstance(reader.sqlite.revision(), bytes)
        finally:
            release.set()
        holder.result(timeout=10)


def test_nested_formal_write_transaction_rolls_back_sqlite_mutations(tmp_path):
    manager = VersionManager(tmp_path)
    manager.enable_sqlite_history()
    source = tmp_path / "sheet.png"
    source.write_bytes(b"alice-v1")
    assert manager.add_version("characters", "Alice", "v1", source) == 1

    def detach_and_fail() -> None:
        with formal_write_transaction(manager.versions_file):
            manager.detach_resources([("characters", "Alice")])
            assert manager.get_versions("characters", "Alice")["versions"] == []
            raise RuntimeError("boom")

    with project_metadata_lock(tmp_path):
        with pytest.raises(RuntimeError, match="boom"):
            detach_and_fail()

        restored = manager.get_versions("characters", "Alice")
        assert restored["current_version"] == 1
        assert [row["prompt"] for row in restored["versions"]] == ["v1"]


def test_nested_version_commit_and_history_transaction_roll_back_sqlite_when_caught(tmp_path):
    manager = VersionManager(tmp_path)
    manager.enable_sqlite_history()
    current = tmp_path / "characters" / "Alice.png"
    current.parent.mkdir(parents=True)
    current.write_bytes(b"v1")
    assert manager.add_version("characters", "Alice", "v1", current) == 1

    staged = tmp_path / "staged.png"
    staged.write_bytes(b"v2")

    with project_metadata_lock(tmp_path):
        with pytest.raises(RuntimeError, match="commit failed"):
            manager.commit_staged_version(
                "characters",
                "Alice",
                "v2",
                staged_file=staged,
                current_file=current,
                on_commit=lambda: (_ for _ in ()).throw(RuntimeError("commit failed")),
            )

        after_commit_fail = manager.get_versions("characters", "Alice")
        assert after_commit_fail["current_version"] == 1
        assert [row["prompt"] for row in after_commit_fail["versions"]] == ["v1"]
        assert current.read_bytes() == b"v1"

        extra = tmp_path / "extra.png"
        extra.write_bytes(b"restored-history")
        created: list[str] = []

        def add_and_fail() -> None:
            with manager.history_transaction():
                rel = manager.add_history_version("characters", "Alice", extra, current_file=current, prompt="old")
                created.append(rel)
                assert (tmp_path / rel).is_file()
                raise RuntimeError("history failed")

        with pytest.raises(RuntimeError, match="history failed"):
            add_and_fail()

        assert not (tmp_path / created[0]).exists()
        after_history_fail = manager.get_versions("characters", "Alice")
        assert after_history_fail["current_version"] == 1
        assert [row["prompt"] for row in after_history_fail["versions"]] == ["v1"]


def test_keep_for_download_rollback_restores_snapshot_and_removed_files(tmp_path):
    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    root = pm.get_project_path("demo")
    VersionManager(root).enable_sqlite_history()
    (root / "scripts").mkdir(exist_ok=True)
    (root / "scripts/episode_1.json").write_text('{"episode":1}', encoding="utf-8")
    media = root / "characters/Alice.png"
    media.parent.mkdir(exist_ok=True)
    media.write_bytes(b"sheet")

    with project_metadata_lock(root):
        record = project_trash.record_deletion(
            root,
            {"kind": "asset", "name": "Alice"},
            ["scripts/episode_1.json", "characters/Alice.png"],
            snapshot=True,
        )

    record_dir = project_trash.trash_dir(root) / record.id
    snapshot = record_dir / project_trash.SNAPSHOT_DIRNAME
    archived_media = record_dir / project_trash.FILES_DIRNAME / "characters/Alice.png"

    def keep_and_abort() -> None:
        with project_metadata_lock(root):
            project_trash.keep_for_download(root, record.id, ["scripts/episode_1.json"])
            kept = project_trash.require_record(root, record.id)
            assert kept.files == ("scripts/episode_1.json",)
            assert kept.download_only is True
            assert kept.has_snapshot is False
            assert not snapshot.exists()
            assert not archived_media.exists()
            raise RuntimeError("abort")

    with pytest.raises(RuntimeError, match="abort"):
        keep_and_abort()

    restored = project_trash.require_record(root, record.id)
    assert restored.has_snapshot is True
    assert restored.download_only is False
    assert set(restored.files) == {"scripts/episode_1.json", "characters/Alice.png"}
    assert (snapshot / "project.json").is_file()
    assert archived_media.read_bytes() == b"sheet"


def test_manual_choice_invalidates_all_unfinished_candidates(tmp_path):
    from lib.db.base import utc_now
    from lib.generation.generation_queue import claimed_media_task

    manager = VersionManager(tmp_path)
    manager.enable_sqlite_history()
    current = tmp_path / "current.mp4"

    def commit(group, index, when):
        staged = tmp_path / "staged.mp4"
        staged.write_text(f"{group}-{index}", encoding="utf8")
        with claimed_media_task.set(
            {
                "candidate_group_id": group,
                "candidate_index": index,
                "batch_id": "b",
                "queued_at": when,
                "payload": {"generation_options": {"reference_inputs": [{"kind": "material", "material_id": "mat_1"}]}},
            }
        ):
            return manager.commit_staged_paid_version(
                "videos", "E1S01", "test", staged_file=staged, current_file=current, select_current=True
            )

    assert commit("first", 1, utc_now().isoformat()).selected
    assert manager.get_versions("videos", "E1S01")["versions"][0]["reference_inputs"] == [
        {"kind": "material", "material_id": "mat_1"}
    ]
    start = utc_now().isoformat()
    assert commit("second", 3, start).selected
    manager.restore_version("videos", "E1S01", 1, current)
    assert not commit("second", 0, start).selected
    assert not commit("third", 0, start).selected
    assert current.read_bytes() == b"first-1"
    assert manager.get_current_version("videos", "E1S01") == 1
    assert commit("fourth", 2, utc_now().isoformat()).selected


@pytest.mark.parametrize("filename", [".arcreel_artifacts.json", ".artifact_manifest.lock"])
def test_media_locator_cannot_replace_manifest_metadata(tmp_path, filename):
    with pytest.raises(ValueError, match="reserved path"):
        SQLiteHistory(tmp_path).validate_unversioned_media_path(filename)


def test_failed_journal_lock_does_not_clean_up_another_writer(tmp_path):
    from lib.infra.project_write_journal import ProjectJournal, project_operation, track_write

    VersionManager(tmp_path).enable_sqlite_history()
    owner = ProjectJournal(tmp_path)

    def competing_write():
        with project_operation(tmp_path):
            owner.begin()
            track_write(tmp_path / "project.json")

    try:
        with pytest.raises(FileExistsError):
            competing_write()
        assert owner.stage.is_dir()
    finally:
        owner.settle(False)


def test_restore_next_to_remote_only_file_recreates_directory(tmp_path):
    from lib.material.storage import ObjectLocator
    from lib.project.project_trash import land_files

    VersionManager(tmp_path).enable_sqlite_history()
    history = SQLiteHistory(tmp_path)
    path = "characters/refs/Alice.png"
    stored = tmp_path / "deleted.png"
    stored.write_bytes(b"old")
    with project_metadata_lock(tmp_path):
        history.put_media_locator(path, digest="a" * 64, extension=".png", stored=ObjectLocator(1, "bucket", "new"))
        [restored] = land_files(tmp_path, [(stored, path)], {}, then=lambda: None)
    assert restored.path == "characters/refs/Alice (1).png"
    assert (tmp_path / restored.path).read_bytes() == b"old"
    assert history.get_media_locator(path) is not None


@pytest.mark.parametrize(("remote_conflict", "keep_sibling"), [(False, False), (True, False), (True, True)])
def test_failed_restore_removes_only_new_empty_directories(tmp_path, remote_conflict, keep_sibling):
    from lib.material.storage import ObjectLocator
    from lib.project.project_trash import land_files

    VersionManager(tmp_path).enable_sqlite_history()
    existing = tmp_path / "characters"
    existing.mkdir(exist_ok=True)
    stored = tmp_path / "deleted.png"
    stored.write_bytes(b"old")
    path = "characters/refs/portraits/Alice.png"
    sibling = existing / "refs/keep.png"

    def fail_commit():
        if keep_sibling:
            sibling.write_bytes(b"keep")
        raise RuntimeError("commit failed")

    with project_metadata_lock(tmp_path):
        if remote_conflict:
            SQLiteHistory(tmp_path).put_media_locator(
                path, digest="a" * 64, extension=".png", stored=ObjectLocator(1, "bucket", "new")
            )
        with pytest.raises(RuntimeError, match="commit failed"):
            land_files(tmp_path, [(stored, path)], {}, then=fail_commit)
    assert stored.read_bytes() == b"old"
    assert existing.is_dir()
    if keep_sibling:
        assert sibling.read_bytes() == b"keep"
        assert not (existing / "refs/portraits").exists()
    else:
        assert not (existing / "refs").exists()


@pytest.mark.parametrize("start_versioned", [True, False])
def test_end_frame_ownership_transfer_rolls_back(tmp_path, start_versioned):
    history = SQLiteHistory(tmp_path)
    history.create({})
    key = ("end_frames", "E01S01")
    path = "end_frames/scene_E01S01.png"
    record = {"version": 1, "file": "versions/end_frames/E01S01_v1.png"}
    if start_versioned:
        history.append_selected(key, record)
    else:
        history.put_media_locator(path, digest="a" * 64, extension=".png")
    before = history.current_record(key), history.get_media_locator(path)

    def transfer_and_abort():

        if start_versioned:
            batch = history.resources([key])
            del batch[key[0]][key[1]]
            history.save(batch)
            history.put_media_locator(path, digest="b" * 64, extension=".png")
        else:
            history.delete_media_locator(path)
            history.append_selected(key, record)
        raise RuntimeError("abort")

    with pytest.raises(RuntimeError, match="abort"), history.rollback_scope():
        transfer_and_abort()
    assert (history.current_record(key), history.get_media_locator(path)) == before
