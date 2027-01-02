import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest

from lib.artifacts.version_manager import (
    InstalledVersionCommit,
    StagedVersionCommit,
    VersionManager,
)
from lib.material.storage import VersionSnapshotCorruptedError
from lib.project.project_activity import ACTIVITY_FILENAME, recorded_project_activity


def _stage_paid_video(project: Path, name: str) -> tuple[VersionManager, Path, Path, int]:
    vm = VersionManager(project)
    current = project / "videos" / "scene_E1S01.mp4"
    current.parent.mkdir()
    current.write_bytes(b"selected-video")
    selected = vm.add_version("videos", "E1S01", "selected", source_file=current)
    staged = current.with_name(f".scene_E1S01.{name}.mp4")
    staged.write_bytes(f"{name}-paid-video".encode())
    return vm, current, staged, selected


class TestVersionManager:
    @pytest.mark.parametrize(
        ("transaction", "message"),
        [
            ("activation", "version activation failed and durable rollback was incomplete"),
            ("rejection", "version rejection failed and durable rollback was incomplete"),
            ("restore", "version restore failed and durable rollback was incomplete"),
        ],
    )
    def test_failed_media_rollback_preserves_the_recovery_backup(
        self,
        tmp_path,
        monkeypatch,
        transaction,
        message,
    ):
        project = tmp_path / "demo"
        vm = VersionManager(project)
        current = project / "audio" / "segment_E1S01.wav"
        current.parent.mkdir(parents=True)
        current.write_bytes(b"old-current")
        old_version = vm.add_version("audio", "E1S01", "old", source_file=current)
        operation_failure = RuntimeError("registration failed")
        rollback_failure = OSError("media rollback failed")
        original_replace = os.replace

        def _fail_media_rollback(source, destination):
            if Path(source).suffix == ".rollback" and Path(destination) == current:
                raise rollback_failure
            return original_replace(source, destination)

        def _fail_registration(*_args):
            raise operation_failure

        if transaction == "activation":
            staged = current.with_name(".segment_E1S01.new.wav")
            staged.write_bytes(b"new-current")

            def _run_transaction():
                vm.commit_staged_version(
                    "audio",
                    "E1S01",
                    "new",
                    staged_file=staged,
                    current_file=current,
                    on_commit=_fail_registration,
                )

        elif transaction == "rejection":
            current.write_bytes(b"new-current")
            rejected_version = vm.add_version("audio", "E1S01", "new", source_file=current)

            def _run_transaction():
                vm.reject_current_version(
                    "audio",
                    "E1S01",
                    rejected_version=rejected_version,
                    current_file=current,
                    on_reject=_fail_registration,
                )

        else:
            current.write_bytes(b"new-current")
            vm.add_version("audio", "E1S01", "new", source_file=current)

            def _run_transaction():
                vm.restore_version(
                    "audio",
                    "E1S01",
                    old_version,
                    current,
                    on_restore=_fail_registration,
                )

        monkeypatch.setattr("lib.artifacts.version_manager.os.replace", _fail_media_rollback)

        with pytest.raises(RuntimeError, match=message) as caught:
            _run_transaction()

        backups = list(current.parent.glob(".*.rollback"))
        assert len(backups) == 1
        expected_backup = b"old-current" if transaction == "activation" else b"new-current"
        assert backups[0].read_bytes() == expected_backup
        assert caught.value.__cause__ is rollback_failure
        assert rollback_failure.__cause__ is operation_failure

    def test_reject_current_version_keeps_paid_result_in_history_and_restores_previous_media(self, tmp_path):
        project = tmp_path / "demo"
        vm = VersionManager(project)
        current = project / "videos" / "scene_E1S01.mp4"
        current.parent.mkdir(parents=True)
        current.write_bytes(b"old-video")
        old_version = vm.add_version("videos", "E1S01", "old", source_file=current)
        current.write_bytes(b"short-paid-video")
        rejected_version = vm.add_version("videos", "E1S01", "new", source_file=current)

        assert vm.reject_current_version(
            "videos",
            "E1S01",
            rejected_version=rejected_version,
            current_file=current,
        )

        assert current.read_bytes() == b"old-video"
        history = vm.get_versions("videos", "E1S01")
        assert history["current_version"] == old_version
        assert len(history["versions"]) == 2
        assert history["versions"][-1]["is_current"] is False

    def test_unselected_first_paid_version_counts_as_history(self, tmp_path):
        vm = VersionManager(tmp_path)
        current = tmp_path / "videos" / "scene_E1S01.mp4"
        current.parent.mkdir()
        staged = current.with_name(".scene_E1S01.late.mp4")
        staged.write_bytes(b"late-paid-video")
        assert not vm.get_versions("videos", "E1S01")["versions"]

        vm.commit_staged_paid_version(
            "videos", "E1S01", "late", staged_file=staged, current_file=current, select_current=False
        )

        assert vm.get_current_version("videos", "E1S01") == 0
        assert vm.get_versions("videos", "E1S01")["versions"]

    def test_legacy_remote_rows_only_include_object_storage(self, tmp_path):
        vm = VersionManager(tmp_path)
        records = [{"version": 1}, {"version": 2, "storage": {}}, {"version": 3, "storage": "invalid"}]
        vm.versions_file.parent.mkdir()
        vm.versions_file.write_text(
            json.dumps({"videos": {"E1S01": {"current_version": 1, "versions": records}}}), encoding="utf-8"
        )

        with vm.locked_rows(remote_only=True) as rows:
            assert list(rows) == [("videos", "E1S01", 1, records[1])]
        with vm.locked_rows() as rows:
            assert [record for *_, record in rows] == records

    def test_commit_paid_version_can_append_history_without_exposing_it_as_current(self, tmp_path):
        vm, current, staged, selected_version = _stage_paid_video(tmp_path, "late")

        outcome = vm.commit_staged_paid_version(
            resource_type="videos",
            resource_id="E1S01",
            prompt="late",
            staged_file=staged,
            current_file=current,
            select_current=False,
            artifact_video_basis={"kind": "artifact-components/video"},
        )

        assert outcome.selected is False
        assert outcome.version == selected_version + 1
        assert current.read_bytes() == b"selected-video"
        assert not staged.exists()
        history = vm.get_versions("videos", "E1S01")
        assert history["current_version"] == selected_version
        assert len(history["versions"]) == 2
        assert history["versions"][-1]["is_current"] is False
        assert (vm.project_path / history["versions"][-1]["file"]).read_bytes() == b"late-paid-video"

    def test_paid_version_history_rollback_preserves_operation_and_cleanup_failures(self, tmp_path, monkeypatch):
        project = tmp_path / "demo"
        vm = VersionManager(project)
        current = project / "videos" / "scene_E1S01.mp4"
        staged = current.with_name(".scene_E1S01.new.mp4")
        staged.parent.mkdir(parents=True)
        staged.write_bytes(b"new-paid-video")
        operation_failure = RuntimeError("versions persistence failed")
        cleanup_failure = OSError("staged cleanup failed")
        original_unlink = Path.unlink
        original_replace = os.replace

        def _fail_versions_replace(src, dst):
            if Path(dst) == vm.versions_file:
                raise operation_failure
            return original_replace(src, dst)

        def _fail_staged_cleanup(path: Path, *, missing_ok: bool = False):
            if path == staged:
                raise cleanup_failure
            return original_unlink(path, missing_ok=missing_ok)

        monkeypatch.setattr(os, "replace", _fail_versions_replace)
        monkeypatch.setattr(Path, "unlink", _fail_staged_cleanup)

        with pytest.raises(RuntimeError, match="history commit failed and rollback was incomplete") as exc_info:
            vm.commit_staged_paid_version(
                resource_type="videos",
                resource_id="E1S01",
                prompt="new",
                staged_file=staged,
                current_file=current,
                select_current=True,
            )

        assert exc_info.value.__cause__ is cleanup_failure
        assert cleanup_failure.__cause__ is operation_failure

    def test_paid_version_selection_failure_keeps_history_and_old_current(self, tmp_path):
        vm, current, staged, selected_version = _stage_paid_video(tmp_path, "new")

        def _registration_failure() -> None:
            raise RuntimeError("manifest registration failed")

        with pytest.raises(RuntimeError, match="manifest registration failed"):
            vm.commit_staged_paid_version(
                resource_type="videos",
                resource_id="E1S01",
                prompt="new",
                staged_file=staged,
                current_file=current,
                select_current=True,
                on_select=_registration_failure,
            )

        assert current.read_bytes() == b"selected-video"
        history = vm.get_versions("videos", "E1S01")
        assert history["current_version"] == selected_version
        assert len(history["versions"]) == 2
        assert history["versions"][-1]["is_current"] is False
        assert (vm.project_path / history["versions"][-1]["file"]).read_bytes() == b"new-paid-video"

    def test_paid_version_backup_copy_failure_keeps_the_selected_media_intact(self, tmp_path, monkeypatch):
        vm, current, staged, _ = _stage_paid_video(tmp_path, "new")
        real_copy2 = shutil.copy2

        def _fail_partial_backup(source, destination, *args, **kwargs):
            destination = Path(destination)
            if destination.suffix == ".rollback":
                destination.write_bytes(b"partial-backup")
                raise OSError("backup copy failed")
            return real_copy2(source, destination, *args, **kwargs)

        monkeypatch.setattr(shutil, "copy2", _fail_partial_backup)

        with pytest.raises(OSError, match="backup copy failed"):
            vm.commit_staged_paid_version(
                resource_type="videos",
                resource_id="E1S01",
                prompt="new",
                staged_file=staged,
                current_file=current,
                select_current=True,
            )

        assert current.read_bytes() == b"selected-video"
        assert not list(current.parent.glob(".*.rollback"))

    def test_paid_version_selection_decision_runs_after_history_is_durable_under_the_version_lock(self, tmp_path):
        vm, current, staged, selected_version = _stage_paid_video(tmp_path, "late")
        observed: list[tuple[int, int, bytes]] = []

        def _still_current() -> bool:
            history = vm.get_versions("videos", "E1S01")
            observed.append((history["current_version"], len(history["versions"]), current.read_bytes()))
            return False

        outcome = vm.commit_staged_paid_version(
            resource_type="videos",
            resource_id="E1S01",
            prompt="late",
            staged_file=staged,
            current_file=current,
            select_current=_still_current,
        )

        assert outcome.selected is False
        assert observed == [(selected_version, 2, b"selected-video")]
        assert current.read_bytes() == b"selected-video"

    def test_paid_version_selection_token_rejects_a_late_result_without_running_the_basis_callback(self, tmp_path):
        project = tmp_path / "demo"
        vm = VersionManager(project)
        current = project / "videos" / "scene_E1S01.mp4"
        current.parent.mkdir(parents=True)
        current.write_bytes(b"first")
        submitted_parent = vm.add_version("videos", "E1S01", "first", source_file=current)
        current.write_bytes(b"user-restored")
        user_selection = vm.add_version("videos", "E1S01", "user", source_file=current)
        staged = current.with_name(".scene_E1S01.late.mp4")
        staged.write_bytes(b"late-paid")

        outcome = vm.commit_staged_paid_version(
            resource_type="videos",
            resource_id="E1S01",
            prompt="late",
            staged_file=staged,
            current_file=current,
            select_current=lambda: pytest.fail("a changed selection token must short-circuit basis comparison"),
            expected_current_version=submitted_parent,
        )

        assert outcome.selected is False
        assert current.read_bytes() == b"user-restored"
        history = vm.get_versions("videos", "E1S01")
        assert history["current_version"] == user_selection
        assert (project / history["versions"][-1]["file"]).read_bytes() == b"late-paid"


@pytest.mark.parametrize(
    "operation",
    [
        "add",
        "staged",
        "installed",
        "batch",
        "paid",
        "reject",
        "reject_batch",
        "failed_reject_batch",
        "restore",
        "metadata",
        "rename",
        "failed_restore",
    ],
)
def test_version_changes_advance_activity_only_after_commit(tmp_path, operation):
    vm = VersionManager(tmp_path)
    current = tmp_path / "characters" / "Alice.png"
    current.parent.mkdir()
    current.write_bytes(b"old")
    vm.add_version("characters", "Alice", "old", source_file=current)
    current.write_bytes(b"new")
    vm.add_version("characters", "Alice", "new", source_file=current)
    (tmp_path / ACTIVITY_FILENAME).write_text("2026-03-01T08:00:00+00:00", encoding="utf-8")
    before = recorded_project_activity(tmp_path)

    def fail_restore(_record):
        raise RuntimeError("registration failed")

    if operation == "add":
        vm.add_version("characters", "Alice", "third", source_file=current)
    elif operation in {"staged", "batch", "paid"}:
        staged = tmp_path / ".candidate.png"
        staged.write_bytes(b"third")
        if operation == "staged":
            vm.commit_staged_version("characters", "Alice", "third", staged_file=staged, current_file=current)
        elif operation == "batch":
            vm.commit_staged_versions((StagedVersionCommit("characters", "Alice", "third", staged, current, {}),))
        else:
            vm.commit_staged_paid_version(
                "characters", "Alice", "third", staged_file=staged, current_file=current, select_current=False
            )
    elif operation == "installed":
        vm.commit_installed_versions((InstalledVersionCommit("characters", "Alice", "third", current, {}),))
    elif operation == "reject":
        assert vm.reject_current_version("characters", "Alice", rejected_version=2, current_file=current)
    elif operation in {"reject_batch", "failed_reject_batch"}:

        def fail_reject(_identities):
            raise RuntimeError("registration failed")

        if operation == "failed_reject_batch":
            with pytest.raises(RuntimeError, match="registration failed"):
                vm.reject_current_versions({("characters", "Alice"): (2, current)}, on_reject=fail_reject)
        else:
            assert vm.reject_current_versions({("characters", "Alice"): (2, current)})
    elif operation == "restore":
        vm.restore_version("characters", "Alice", 1, current)
    elif operation == "metadata":
        assert vm.update_version_metadata("characters", "Alice", 1, prompt="corrected")
    elif operation == "rename":
        vm.rename_resource("characters", "Alice", "Bob")
    else:
        with pytest.raises(RuntimeError, match="registration failed"):
            vm.restore_version("characters", "Alice", 1, current, on_restore=fail_restore)

    after = recorded_project_activity(tmp_path)
    assert before is not None
    assert after is not None
    if operation in {"failed_restore", "failed_reject_batch"}:
        assert after == before
    else:
        assert after > before


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _record(vm: VersionManager, resource_type: str, resource_id: str, version: int) -> dict:
    return next(v for v in vm.get_versions(resource_type, resource_id)["versions"] if v["version"] == version)


def _two_audio_versions(tmp_path):
    vm = VersionManager(tmp_path)
    current = tmp_path / "audio" / "segment_E1S01.wav"
    current.parent.mkdir()
    current.write_bytes(b"audio-v1")
    v1 = vm.add_version("audio", "E1S01", "v1", source_file=current)
    current.write_bytes(b"audio-v2")
    v2 = vm.add_version("audio", "E1S01", "v2", source_file=current)
    return vm, current, v1, v2


def test_restoring_a_tampered_snapshot_fails_and_keeps_the_formal_file(tmp_path):
    vm, current, v1, v2 = _two_audio_versions(tmp_path)
    (tmp_path / _record(vm, "audio", "E1S01", v1)["file"]).write_bytes(b"tampered")

    with pytest.raises(VersionSnapshotCorruptedError) as caught:
        vm.restore_version("audio", "E1S01", v1, current)

    assert caught.value.key == "version_snapshot_corrupted"
    assert caught.value.params == {"resource_type": "audio", "resource_id": "E1S01", "version": v1}
    assert current.read_bytes() == b"audio-v2"
    assert vm.get_current_version("audio", "E1S01") == v2


def test_restore_replace_failure_leaves_the_complete_prior_formal_file(tmp_path, monkeypatch):
    vm, current, v1, v2 = _two_audio_versions(tmp_path)
    original_replace = os.replace

    def _fail_install(source, destination):
        if Path(destination) == current and Path(source).suffix != ".rollback":
            raise OSError("power lost")
        return original_replace(source, destination)

    monkeypatch.setattr("lib.artifacts.version_manager.os.replace", _fail_install)

    with pytest.raises(OSError, match="power lost"):
        vm.restore_version("audio", "E1S01", v1, current)

    assert current.read_bytes() == b"audio-v2"
    assert vm.get_current_version("audio", "E1S01") == v2
    assert sorted(p.name for p in current.parent.iterdir()) == [current.name]


def test_a_legacy_image_version_becomes_a_stable_content_version_once_referenced(tmp_path):
    vm = VersionManager(tmp_path)
    current = tmp_path / "characters" / "Alice.png"
    current.parent.mkdir()
    current.write_bytes(b"sheet-v1")
    v1 = vm.add_version("characters", "Alice", "v1", source_file=current)
    current.write_bytes(b"sheet-v2")
    vm.add_version("characters", "Alice", "v2", source_file=current)
    data = json.loads(vm.versions_file.read_text(encoding="utf-8"))
    for record in data["characters"]["Alice"]["versions"]:
        del record["content_version_id"], record["content_digest"]
    vm.versions_file.write_text(json.dumps(data), encoding="utf-8")

    vm.restore_version("characters", "Alice", v1, current)
    assert "content_version_id" not in _record(vm, "characters", "Alice", v1)

    content_version = vm.ensure_content_version("characters", "Alice", v1)
    unchanged = vm.versions_file.read_bytes()
    again = vm.ensure_content_version("characters", "Alice", v1)

    assert content_version.digest == _digest(b"sheet-v1")
    assert content_version.locator.path == _record(vm, "characters", "Alice", v1)["file"]
    assert again == content_version
    assert vm.versions_file.read_bytes() == unchanged
    assert _record(vm, "characters", "Alice", v1)["content_version_id"] == content_version.id


def test_failed_metadata_save_removes_only_the_uncommitted_snapshot(tmp_path):
    vm, current, staged, selected = _stage_paid_video(tmp_path, "new")
    snapshots = vm.versions_dir / "videos"
    before = {p.name: p.read_bytes() for p in snapshots.iterdir()}
    with pytest.raises(TypeError):
        vm.add_version("videos", "E1S01", "bad metadata", staged, detail=object())
    assert {p.name: p.read_bytes() for p in snapshots.iterdir()} == before
    assert vm.get_current_version("videos", "E1S01") == selected
    assert current.read_bytes() == b"selected-video"


def test_paid_selection_sqlite_rollback_preserves_registration_failure(tmp_path):
    import sqlite3

    from lib.artifacts.formal_write import project_metadata_lock

    VersionManager(tmp_path).enable_sqlite_history()
    vm, current, staged, _ = _stage_paid_video(tmp_path, "new")
    failure = ValueError("registration failed")

    def reject_registration():
        with vm.sqlite.connection() as db:
            db.execute("""CREATE TRIGGER fail_rollback BEFORE UPDATE ON resource
                BEGIN SELECT RAISE(ABORT, 'rollback denied'); END""")
        raise failure

    with (
        project_metadata_lock(tmp_path),
        pytest.raises(RuntimeError, match=r"paid version selection.*rollback was incomplete") as caught,
    ):
        vm.commit_staged_paid_version(
            "videos",
            "E1S01",
            "new",
            staged_file=staged,
            current_file=current,
            select_current=True,
            on_select=reject_registration,
        )
    assert isinstance(caught.value.__cause__, sqlite3.IntegrityError)
    assert caught.value.__cause__.__cause__ is failure
    assert current.read_bytes() == b"selected-video"


def test_failed_paid_selection_keeps_history_revision_and_unselected_result(tmp_path):
    import sqlite3

    from lib.artifacts.formal_write import project_metadata_lock

    VersionManager(tmp_path).enable_sqlite_history()
    vm, current, staged, selected = _stage_paid_video(tmp_path, "new")
    paid_revision = None

    def select():
        nonlocal paid_revision
        with vm.sqlite.connection() as db:
            db.execute("""CREATE TRIGGER reject_selection BEFORE UPDATE ON resource
                BEGIN SELECT RAISE(ABORT, 'selection denied'); END""")
        paid_revision = vm.sqlite.revision()
        return True

    with project_metadata_lock(tmp_path), pytest.raises(sqlite3.IntegrityError, match="selection denied"):
        vm.commit_staged_paid_version(
            "videos", "E1S01", "new", staged_file=staged, current_file=current, select_current=select
        )
    assert vm.sqlite.revision() == paid_revision
    assert current.read_bytes() == b"selected-video"
    history = vm.get_versions("videos", "E1S01")
    assert history["current_version"] == selected
    assert (tmp_path / history["versions"][-1]["file"]).read_bytes() == b"new-paid-video"
