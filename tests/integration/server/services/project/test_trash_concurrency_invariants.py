"""Real-SQLite stateful invariants for project & object trash concurrency, write-guards, and atomic restore.

Drives real ``ProjectManager``, ``deleted_projects``, ``retiring_project``,
``restore_retired_project``, ``project_trash``, ``move_file_to_trash``,
``delete_project_asset`` (``idle_asset_write``), ``TaskProjectClaim``,
``GenerationQueue`` / ``TaskRepository``, and ``ArtifactManifest`` against a
real SQLite database and real project directories with zero fake business logic.
"""

import asyncio
import contextvars
import io
import json
from contextlib import AbstractContextManager, ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
import time_machine
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    initialize,
    invariant,
    precondition,
    rule,
    run_state_machine_as_test,
)
from PIL import Image

from lib.artifacts.artifact_manifest import ArtifactBasis, ArtifactKey, ArtifactManifest, ProjectArtifactManifestAdapter
from lib.db.repositories.task_repo import TaskRepository
from lib.generation.generation_queue import GenerationQueue
from lib.infra.api_errors import ConflictError, NotFoundError
from lib.infra.app_data_dir import app_data_dir
from lib.project import deleted_projects, project_trash
from lib.project.asset_types import asset_name_comparison_key
from lib.project.file_view import move_file_to_trash
from lib.project.project_manager import ProjectManager
from lib.project.task_project_claim import (
    ProjectDeletedDuringTaskError,
    TaskProjectClaim,
    claim_task_project,
    ensure_task_project_claim,
)
from server.services.project.asset_identity import delete_project_asset
from server.services.project.project_retirement import restore_retired_project, retiring_project
from tests.fakes import bind_session_factory
from tests.invariant_profiles import is_nightly_profile, state_machine_settings

pytestmark = pytest.mark.invariant

PROJECT_SLOTS = ("proj-a", "proj-b")
CHAR_SLOTS = ("林夕", "陈默")
FILE_SLOTS = ("storyboards/extra_a.png", "storyboards/extra_b.png")


class _SimulatedTransactionFailure(RuntimeError):
    """Injected inside a delete/restore transaction to verify atomic rollback."""


def _png_bytes(seed: int) -> bytes:
    buf = io.BytesIO()
    color = ((seed * 37) % 256, (seed * 73) % 256, (seed * 131) % 256)
    Image.new("RGB", (8, 8), color=color).save(buf, format="PNG")
    return buf.getvalue()


@dataclass
class TrackedCharacter:
    name: str
    description: str
    sheet_bytes: bytes
    active_task_id: str | None = None


@dataclass
class TrashedCharacter:
    record_id: str
    original_name: str
    description: str
    sheet_bytes: bytes


@dataclass
class TrashedFile:
    record_id: str
    original_rel: str
    content: bytes


@dataclass
class ActiveTaskHandle:
    task_id: str
    char_name: str
    context: contextvars.Context
    cm: AbstractContextManager[TaskProjectClaim]
    claim: TaskProjectClaim


@dataclass
class TrackedProject:
    name: str
    title: str
    characters: dict[str, TrackedCharacter] = field(default_factory=dict)
    files: dict[str, bytes] = field(default_factory=dict)
    trashed_characters: dict[str, TrashedCharacter] = field(default_factory=dict)
    trashed_files: dict[str, TrashedFile] = field(default_factory=dict)
    task_ids: set[str] = field(default_factory=set)
    active_tasks: dict[str, ActiveTaskHandle] = field(default_factory=dict)


class TrashConcurrencyMachine(RuleBasedStateMachine):
    """Stateful verifier for project/object soft-delete, concurrent writes, write-guards, and atomic restore."""

    def __init__(self, open_database, directory: Path | None = None) -> None:
        super().__init__()
        self.stack = ExitStack()
        try:
            self.root = Path(self.stack.enter_context(TemporaryDirectory(dir=directory)))
            self.runner = self.stack.enter_context(asyncio.Runner())
            self.run = self.runner.run

            database = open_database(self.root / "trash_concurrency.sqlite3")
            self.factory = self.run(database.__aenter__())
            self.stack.callback(lambda: self.run(database.__aexit__(None, None, None)))

            self.clock = self.stack.enter_context(time_machine.travel(datetime(2026, 7, 1, tzinfo=UTC), tick=False))
            self.patch = self.stack.enter_context(pytest.MonkeyPatch.context())
            self.patch.setenv("ARCREEL_DATA_DIR", str(self.root))
            app_data_dir.cache_clear()
            self.stack.callback(app_data_dir.cache_clear)
            bind_session_factory(self.patch, self.factory)

            self.pm = ProjectManager(self.root)
            self.queue = GenerationQueue(session_factory=self.factory)

            self.projects: dict[str, TrackedProject] = {}
            self.deleted_projects: dict[str, TrackedProject] = {}
            self.serial = 0
        except BaseException:
            self.stack.close()
            raise

    def teardown(self) -> None:
        try:
            for project in (*self.projects.values(), *self.deleted_projects.values()):
                for handle in list(project.active_tasks.values()):
                    self._close_claim_handle(handle)
                project.active_tasks.clear()
        finally:
            self.stack.close()

    @staticmethod
    def _close_claim_handle(handle: ActiveTaskHandle) -> None:
        handle.context.run(handle.cm.__exit__, None, None, None)

    def _next_serial(self) -> int:
        self.serial += 1
        self.clock.shift(timedelta(seconds=1))
        return self.serial

    def _project_names(self) -> list[str]:
        return sorted(self.projects)

    def _deleted_ids(self) -> list[str]:
        return sorted(self.deleted_projects)

    def _projects_with_characters(self) -> list[str]:
        return [name for name in sorted(self.projects) if self.projects[name].characters]

    def _projects_with_trashed_characters(self) -> list[str]:
        return [name for name in sorted(self.projects) if self.projects[name].trashed_characters]

    def _projects_with_trashed_files(self) -> list[str]:
        return [name for name in sorted(self.projects) if self.projects[name].trashed_files]

    def _projects_with_active_tasks(self) -> list[str]:
        return [name for name in sorted(self.projects) if self.projects[name].active_tasks]

    def _write_character_with_sheet(self, project_name: str, char_name: str) -> TrackedCharacter:
        seq = self._next_serial()
        description = f"角色描述-{seq}"
        sheet_bytes = _png_bytes(seq)
        project_dir = self.pm.get_project_path(project_name)
        rel_sheet = f"characters/{char_name}.png"
        sheet_path = project_dir / rel_sheet
        sheet_path.parent.mkdir(parents=True, exist_ok=True)
        sheet_path.write_bytes(sheet_bytes)

        project = self.projects[project_name]
        if char_name not in project.characters:
            assert self.pm.add_character(project_name, char_name, description) is True

        def _update(data: dict) -> None:
            entry = data.setdefault("characters", {}).setdefault(char_name, {})
            entry["description"] = description
            entry["character_sheet"] = rel_sheet

        self.pm.update_project(project_name, _update)
        manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project_dir))
        manifest.register(
            ArtifactKey.asset_sheet("character", asset_name_comparison_key(char_name)),
            artifact_path=rel_sheet,
            basis=ArtifactBasis.build("test/character-sheet", kind_version=1, inputs={"seq": seq}),
        )
        tracked = TrackedCharacter(name=char_name, description=description, sheet_bytes=sheet_bytes)
        project.characters[char_name] = tracked
        return tracked

    @initialize()
    def seed_initial_project(self) -> None:
        self.create_project(0)
        self.upsert_character(0, 0)

    @precondition(lambda self: any(slot not in self.projects for slot in PROJECT_SLOTS))
    @rule(slot_idx=st.integers(0, len(PROJECT_SLOTS) - 1))
    def create_project(self, slot_idx: int) -> None:
        available = [slot for slot in PROJECT_SLOTS if slot not in self.projects]
        name = available[slot_idx % len(available)]
        seq = self._next_serial()
        title = f"项目-{name}-{seq}"
        self.pm.create_project(name)
        self.pm.update_project(name, lambda data: data.__setitem__("title", title))
        self.projects[name] = TrackedProject(name=name, title=title)

    @precondition(lambda self: bool(self.projects))
    @rule(proj_idx=st.integers(0, 10), char_idx=st.integers(0, len(CHAR_SLOTS) - 1))
    def upsert_character(self, proj_idx: int, char_idx: int) -> None:
        project_name = self._project_names()[proj_idx % len(self.projects)]
        char_name = CHAR_SLOTS[char_idx]
        existing = self.projects[project_name].characters.get(char_name)
        if existing is not None and existing.active_task_id is not None:
            return
        self._write_character_with_sheet(project_name, char_name)

    @precondition(lambda self: bool(self._projects_with_characters()))
    @rule(proj_idx=st.integers(0, 10), char_idx=st.integers(0, 10))
    def start_active_task_and_assert_delete_blocked(self, proj_idx: int, char_idx: int) -> None:
        """Start an active generation task on a character and verify idle_asset_write rejects deletion."""
        names = self._projects_with_characters()
        project_name = names[proj_idx % len(names)]
        project = self.projects[project_name]
        idle_chars = [c for c in sorted(project.characters) if project.characters[c].active_task_id is None]
        if not idle_chars:
            return
        char_name = idle_chars[char_idx % len(idle_chars)]
        self._next_serial()

        async def _enqueue_and_claim() -> str:
            async with self.factory() as session:
                enqueued = await TaskRepository(session).enqueue(
                    project_name=project_name,
                    media_type="image",
                    task_type="character",
                    resource_id=char_name,
                )
            claimed = await self.queue.claim_next_task("image")
            assert claimed is not None
            assert str(claimed["task_id"]) == str(enqueued["task_id"])
            return str(enqueued["task_id"])

        task_id = self.run(_enqueue_and_claim())
        ctx = contextvars.copy_context()
        cm = claim_task_project(task_id, project_name)
        claim = ctx.run(cm.__enter__)
        project.characters[char_name].active_task_id = task_id
        project.task_ids.add(task_id)
        project.active_tasks[task_id] = ActiveTaskHandle(
            task_id=task_id, char_name=char_name, context=ctx, cm=cm, claim=claim
        )

        # Write-guard: deleting a character with an active generation task MUST fail with 409 asset_resource_busy.
        with pytest.raises(ConflictError) as exc_info:
            self.run(
                delete_project_asset(
                    self.pm,
                    project_name,
                    "characters",
                    char_name,
                    session_factory=self.factory,
                )
            )
        assert exc_info.value.key == "asset_resource_busy"

    @precondition(lambda self: bool(self._projects_with_active_tasks()))
    @rule(proj_idx=st.integers(0, 10))
    def finish_active_task(self, proj_idx: int) -> None:
        names = self._projects_with_active_tasks()
        project_name = names[proj_idx % len(names)]
        project = self.projects[project_name]
        task_id = sorted(project.active_tasks)[0]
        handle = project.active_tasks.pop(task_id)
        try:
            handle.context.run(ensure_task_project_claim, project_name)
            affected = self.run(
                self.queue.mark_task_succeeded(task_id, {"ok": True}, expected_project_name=project_name)
            )
            assert affected == 1
        finally:
            self._close_claim_handle(handle)
        if handle.char_name in project.characters:
            project.characters[handle.char_name].active_task_id = None

    @precondition(lambda self: bool(self._projects_with_characters()))
    @rule(proj_idx=st.integers(0, 10), char_idx=st.integers(0, 10))
    def soft_delete_character(self, proj_idx: int, char_idx: int) -> None:
        """Delete an idle character into project trash and track its structural trash record."""
        names = self._projects_with_characters()
        project_name = names[proj_idx % len(names)]
        project = self.projects[project_name]
        char_name = sorted(project.characters)[char_idx % len(project.characters)]
        tracked = project.characters[char_name]
        if tracked.active_task_id is not None:
            with pytest.raises(ConflictError) as exc_info:
                self.run(
                    delete_project_asset(
                        self.pm,
                        project_name,
                        "characters",
                        char_name,
                        session_factory=self.factory,
                    )
                )
            assert exc_info.value.key == "asset_resource_busy"
            return

        project_dir = self.pm.get_project_path(project_name)
        before_ids = {rec.id for rec in project_trash.list_records(project_dir)}
        self._next_serial()
        self.run(
            delete_project_asset(
                self.pm,
                project_name,
                "characters",
                char_name,
                session_factory=self.factory,
            )
        )
        after_records = project_trash.list_records(project_dir)
        new_records = [rec for rec in after_records if rec.id not in before_ids]
        assert len(new_records) == 1
        record = new_records[0]
        del project.characters[char_name]
        project.trashed_characters[record.id] = TrashedCharacter(
            record_id=record.id,
            original_name=char_name,
            description=tracked.description,
            sheet_bytes=tracked.sheet_bytes,
        )

    @precondition(lambda self: bool(self._projects_with_trashed_characters()))
    @rule(proj_idx=st.integers(0, 10), rec_idx=st.integers(0, 10))
    def concurrent_write_to_trashed_character_name(self, proj_idx: int, rec_idx: int) -> None:
        """Write a brand-new character using the exact name of a trashed character before restore."""
        names = self._projects_with_trashed_characters()
        project_name = names[proj_idx % len(names)]
        project = self.projects[project_name]
        record_id = sorted(project.trashed_characters)[rec_idx % len(project.trashed_characters)]
        trashed = project.trashed_characters[record_id]
        existing = project.characters.get(trashed.original_name)
        if existing is not None and existing.active_task_id is not None:
            return
        self._write_character_with_sheet(project_name, trashed.original_name)

    @precondition(lambda self: bool(self._projects_with_trashed_characters()))
    @rule(proj_idx=st.integers(0, 10), rec_idx=st.integers(0, 10))
    def restore_character_from_trash(self, proj_idx: int, rec_idx: int) -> None:
        """Atomically restore a trashed character; colliding names must add a suffixed copy without overwriting."""
        names = self._projects_with_trashed_characters()
        project_name = names[proj_idx % len(names)]
        project = self.projects[project_name]
        record_id = sorted(project.trashed_characters)[rec_idx % len(project.trashed_characters)]
        trashed = project.trashed_characters[record_id]
        project_dir = self.pm.get_project_path(project_name)
        collided = trashed.original_name in project.characters
        existing_before = project.characters.get(trashed.original_name)

        result = project_trash.restore(project_dir, record_id)
        assert result.degraded is False
        restored_name = str(result.object["name"])
        if collided:
            assert restored_name != trashed.original_name
            assert existing_before is not None
            # Concurrent writer's character MUST remain untouched.
            assert project.characters[trashed.original_name] == existing_before
        else:
            assert restored_name == trashed.original_name

        del project.trashed_characters[record_id]
        project.characters[restored_name] = TrackedCharacter(
            name=restored_name,
            description=trashed.description,
            sheet_bytes=trashed.sheet_bytes,
        )

        # Duplicate / racing second restore MUST fail with trash_record_not_found.
        with pytest.raises(NotFoundError) as exc_info:
            project_trash.restore(project_dir, record_id)
        assert exc_info.value.key == "trash_record_not_found"

    @precondition(lambda self: bool(self.projects))
    @rule(proj_idx=st.integers(0, 10), file_idx=st.integers(0, len(FILE_SLOTS) - 1))
    def write_and_trash_unreferenced_file(self, proj_idx: int, file_idx: int) -> None:
        """Create an unreferenced project file and move it to project trash."""
        project_name = self._project_names()[proj_idx % len(self.projects)]
        project = self.projects[project_name]
        rel = FILE_SLOTS[file_idx]
        if rel in project.files:
            return
        seq = self._next_serial()
        content = _png_bytes(seq + 100)
        project_dir = self.pm.get_project_path(project_name)
        target = project_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

        record = move_file_to_trash(project_dir, rel)
        assert not target.exists()
        project.trashed_files[record.id] = TrashedFile(record_id=record.id, original_rel=rel, content=content)

    @precondition(lambda self: bool(self._projects_with_trashed_files()))
    @rule(proj_idx=st.integers(0, 10), rec_idx=st.integers(0, 10), concurrent_write=st.booleans())
    def restore_trashed_file_with_optional_concurrent_write(
        self, proj_idx: int, rec_idx: int, concurrent_write: bool
    ) -> None:
        """Optionally write fresh bytes to a trashed file path, then restore and prove neither payload is lost."""
        names = self._projects_with_trashed_files()
        project_name = names[proj_idx % len(names)]
        project = self.projects[project_name]
        record_id = sorted(project.trashed_files)[rec_idx % len(project.trashed_files)]
        trashed = project.trashed_files[record_id]
        project_dir = self.pm.get_project_path(project_name)

        if concurrent_write and trashed.original_rel not in project.files:
            seq = self._next_serial()
            new_bytes = _png_bytes(seq + 500)
            target = project_dir / trashed.original_rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(new_bytes)
            project.files[trashed.original_rel] = new_bytes

        had_occupant = trashed.original_rel in project.files
        occupant_bytes = project.files.get(trashed.original_rel)

        result = project_trash.restore(project_dir, record_id)
        assert len(result.restored) == 1
        restored_item = result.restored[0]
        del project.trashed_files[record_id]

        if had_occupant:
            assert occupant_bytes is not None
            assert (project_dir / trashed.original_rel).read_bytes() == occupant_bytes
            assert restored_item.path != trashed.original_rel
        else:
            assert restored_item.path == trashed.original_rel
        assert (project_dir / restored_item.path).read_bytes() == trashed.content
        project.files[restored_item.path] = trashed.content

        with pytest.raises(NotFoundError) as exc_info:
            project_trash.restore(project_dir, record_id)
        assert exc_info.value.key == "trash_record_not_found"

    @precondition(lambda self: bool(self.projects))
    @rule(proj_idx=st.integers(0, 10), inject_commit_failure=st.booleans())
    def soft_delete_project(self, proj_idx: int, inject_commit_failure: bool) -> None:
        """Soft-delete a whole project into deleted_projects (or roll back atomically on transaction failure)."""
        project_name = self._project_names()[proj_idx % len(self.projects)]
        project = self.projects[project_name]
        project_dir = self.pm.get_project_path(project_name)
        layout = self.pm.layout
        self._next_serial()

        async def _delete() -> str:
            tombstone: str | None = None
            try:
                async with retiring_project(self.factory, project_dir) as tombstone:
                    deleted_projects.move_in(layout, project_dir, tombstone)
                    if inject_commit_failure:
                        raise _SimulatedTransactionFailure("simulated failure before commit")
            except _SimulatedTransactionFailure:
                if tombstone is not None:
                    deleted_projects.move_back(layout, project_dir, tombstone)
                raise
            assert tombstone is not None
            return tombstone

        if inject_commit_failure:
            with pytest.raises(_SimulatedTransactionFailure):
                self.run(_delete())
            # Rollback invariant: project stays live, active task claims are restored, DB rows intact.
            assert project_dir.is_dir()
            for handle in project.active_tasks.values():
                assert handle.claim.revoked is False
                handle.context.run(ensure_task_project_claim, project_name)
            return

        tombstone = self.run(_delete())

        # Write-guard invariant: every in-flight task claim MUST be revoked and DB write MUST affect 0 rows.
        for handle in list(project.active_tasks.values()):
            assert handle.claim.revoked is True
            with pytest.raises(ProjectDeletedDuringTaskError):
                handle.context.run(ensure_task_project_claim, project_name)
            affected = self.run(
                self.queue.mark_task_succeeded(handle.task_id, {"late_write": True}, expected_project_name=project_name)
            )
            assert affected == 0
            # Settle the retired task as the real worker does on ProjectDeletedDuringTaskError so queue slots release.
            settled = self.run(self.queue.mark_task_failed(handle.task_id, "project_deleted_during_task"))
            assert settled == 1
            self._close_claim_handle(handle)
        project.active_tasks.clear()
        for char in project.characters.values():
            char.active_task_id = None

        del self.projects[project_name]
        self.deleted_projects[tombstone] = project

    @precondition(lambda self: bool(self.deleted_projects))
    @rule(del_idx=st.integers(0, 10), inject_db_failure=st.booleans())
    def restore_deleted_project(self, del_idx: int, inject_db_failure: bool) -> None:
        """Atomically restore a deleted project (with non-overwriting suffix on collision or full rollback on DB failure)."""
        tombstone = self._deleted_ids()[del_idx % len(self.deleted_projects)]
        tracked = self.deleted_projects[tombstone]
        layout = self.pm.layout
        self._next_serial()

        async def _restore() -> Path:
            restored_dir = deleted_projects.move_out(layout, tombstone)
            try:
                if inject_db_failure:
                    raise _SimulatedTransactionFailure("simulated DB failure during restore")
                await restore_retired_project(self.factory, tombstone, restored_dir)
            except BaseException:
                deleted_projects.move_in(layout, restored_dir, tombstone)
                raise
            deleted_projects.migrate_restored(restored_dir)
            return restored_dir

        if inject_db_failure:
            with pytest.raises(_SimulatedTransactionFailure):
                self.run(_restore())
            assert (layout.deleted_projects_dir / tombstone).is_dir()
            return

        had_collision = tracked.name in self.projects
        restored_dir = self.run(_restore())
        restored_name = restored_dir.name
        if had_collision:
            assert restored_name != tracked.name
            assert restored_name.startswith(f"{tracked.name}-")
        else:
            assert restored_name == tracked.name

        # Duplicate restore MUST fail cleanly.
        with pytest.raises(NotFoundError) as exc_info:
            deleted_projects.move_out(layout, tombstone)
        assert exc_info.value.key == "deleted_project_not_found"

        del self.deleted_projects[tombstone]
        tracked.name = restored_name
        self.projects[restored_name] = tracked

    @precondition(lambda self: bool(self.deleted_projects))
    @rule(del_idx=st.integers(0, 10))
    def purge_deleted_project(self, del_idx: int) -> None:
        """Permanently purge a deleted project and assert duplicate purge/restore fails."""
        tombstone = self._deleted_ids()[del_idx % len(self.deleted_projects)]
        layout = self.pm.layout
        deleted_projects.purge(layout, tombstone)
        del self.deleted_projects[tombstone]

        with pytest.raises(NotFoundError) as exc_info:
            deleted_projects.purge(layout, tombstone)
        assert exc_info.value.key == "deleted_project_not_found"

    @invariant()
    def no_data_loss_or_manifest_corruption(self) -> None:
        layout = self.pm.layout

        # 1. Live project directories, project.json, sheets, files, manifests, and internal trash records.
        disk_live = (
            sorted(p.name for p in layout.projects_dir.iterdir() if p.is_dir()) if layout.projects_dir.is_dir() else []
        )
        assert disk_live == sorted(self.projects.keys())

        for name, tracked in self.projects.items():
            project_dir = self.pm.get_project_path(name)
            data = json.loads((project_dir / "project.json").read_text(encoding="utf-8"))
            assert data["title"] == tracked.title
            characters = data.get("characters") or {}
            assert set(characters.keys()) == set(tracked.characters.keys())

            manifest_adapter = ProjectArtifactManifestAdapter(project_dir)

            for char_name, expected_char in tracked.characters.items():
                entry = characters[char_name]
                assert entry["description"] == expected_char.description
                sheet_rel = entry["character_sheet"]
                assert (project_dir / sheet_rel).read_bytes() == expected_char.sheet_bytes
                key = ArtifactKey.asset_sheet("character", asset_name_comparison_key(char_name))
                manifest_entry = manifest_adapter.get_entry(key)
                assert manifest_entry is not None
                assert manifest_entry.artifact_path == sheet_rel

            for rel, expected_bytes in tracked.files.items():
                assert (project_dir / rel).read_bytes() == expected_bytes

            trash_records = project_trash.list_records(project_dir)
            expected_trash_ids = set(tracked.trashed_characters.keys()) | set(tracked.trashed_files.keys())
            assert {rec.id for rec in trash_records} == expected_trash_ids

        # 2. Deleted projects in deleted_projects/ retain intact snapshots and internal trash.
        deleted_entries = deleted_projects.list_entries(layout)
        assert {entry.id for entry in deleted_entries} == set(self.deleted_projects.keys())
        for tombstone, tracked in self.deleted_projects.items():
            tomb_dir = layout.deleted_projects_dir / tombstone
            data = json.loads((tomb_dir / "project.json").read_text(encoding="utf-8"))
            assert data["title"] == tracked.title
            assert set((data.get("characters") or {}).keys()) == set(tracked.characters.keys())
            for char_name, expected_char in tracked.characters.items():
                sheet_rel = data["characters"][char_name]["character_sheet"]
                assert (tomb_dir / sheet_rel).read_bytes() == expected_char.sheet_bytes
            expected_trash_ids = set(tracked.trashed_characters.keys()) | set(tracked.trashed_files.keys())
            assert {rec.id for rec in project_trash.list_records(tomb_dir)} == expected_trash_ids

        # 3. SQLite Task rows match current project ownership (live name or tombstone).
        expected_task_owner: dict[str, str] = {}
        for name, tracked in self.projects.items():
            for tid in tracked.task_ids:
                expected_task_owner[tid] = name
        for tombstone, tracked in self.deleted_projects.items():
            for tid in tracked.task_ids:
                expected_task_owner[tid] = tombstone

        async def _load_tasks() -> list[dict]:
            async with self.factory() as session:
                page = await TaskRepository(session).list_tasks(page_size=max(len(expected_task_owner) + 10, 20))
                return page["items"]

        rows = self.run(_load_tasks())
        by_id = {str(row["task_id"]): str(row["project_name"]) for row in rows}
        for tid, owner in expected_task_owner.items():
            assert by_id[tid] == owner


@pytest.mark.timeout(600 if is_nightly_profile() else 180)
def test_trash_concurrency_state_machine(example_database, tmp_path: Path) -> None:
    run_state_machine_as_test(
        lambda: TrashConcurrencyMachine(example_database, tmp_path),
        settings=state_machine_settings(),
    )
    assert list(tmp_path.iterdir()) == []


@pytest.fixture
def trash_machine(example_database, tmp_path: Path):
    machine = TrashConcurrencyMachine(example_database, tmp_path)
    try:
        yield machine
    finally:
        machine.teardown()


def test_replay_concurrent_write_and_atomic_character_restore(trash_machine: TrashConcurrencyMachine) -> None:
    """Deleting a character, writing a new one with the same name, and restoring preserves both without corruption."""
    m = trash_machine
    m.create_project(0)
    m.upsert_character(0, 0)
    m.soft_delete_character(0, 0)
    m.concurrent_write_to_trashed_character_name(0, 0)
    m.restore_character_from_trash(0, 0)
    m.no_data_loss_or_manifest_corruption()
    assert len(m.projects["proj-a"].characters) == 2


def test_replay_project_delete_revokes_inflight_writes_and_collision_restore_renames(
    trash_machine: TrashConcurrencyMachine,
) -> None:
    """Soft-deleting a project blocks in-flight task writes; recreating and restoring assigns a suffixed name."""
    m = trash_machine
    m.create_project(0)
    m.upsert_character(0, 0)
    m.start_active_task_and_assert_delete_blocked(0, 0)
    # First test transactional rollback on delete failure.
    m.soft_delete_project(0, inject_commit_failure=True)
    m.no_data_loss_or_manifest_corruption()
    # Now commit soft-delete (asserts in-flight claim revoked & late DB write blocked).
    m.soft_delete_project(0, inject_commit_failure=False)
    # Recreate proj-a while original is in deleted_projects, then fail restore once and succeed on retry.
    m.create_project(0)
    m.restore_deleted_project(0, inject_db_failure=True)
    m.restore_deleted_project(0, inject_db_failure=False)
    m.no_data_loss_or_manifest_corruption()
    assert set(m.projects.keys()) == {"proj-a", "proj-a-2"}


def test_replay_file_trash_concurrent_overwrite_and_restore(trash_machine: TrashConcurrencyMachine) -> None:
    """Concurrent write to a trashed file path followed by restore preserves both payloads."""
    m = trash_machine
    m.create_project(0)
    m.write_and_trash_unreferenced_file(0, 0)
    m.restore_trashed_file_with_optional_concurrent_write(0, 0, concurrent_write=True)
    m.no_data_loss_or_manifest_corruption()
    assert len(m.projects["proj-a"].files) == 2
