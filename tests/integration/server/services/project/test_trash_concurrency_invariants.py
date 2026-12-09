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
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractAsyncContextManager, AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
import time_machine
from fastapi import HTTPException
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
from lib.artifacts.formal_write import project_metadata_lock
from lib.db.repositories.task_repo import TaskRepository
from lib.generation.generation_queue import GenerationQueue
from lib.infra.api_errors import ConflictError, NotFoundError
from lib.infra.app_data_dir import app_data_dir
from lib.project import deleted_projects, project_trash, trash_restore
from lib.project.asset_types import asset_name_comparison_key
from lib.project.file_view import move_file_to_trash
from lib.project.project_manager import get_project_manager, reset_project_manager_for_tests
from lib.project.task_project_claim import (
    ProjectDeletedDuringTaskError,
    TaskProjectClaim,
    claim_task_project,
    ensure_task_project_claim,
)
from server.routers.projects.projects import (
    delete_project as delete_project_route,
)
from server.routers.projects.projects import (
    restore_deleted_project as restore_deleted_project_route,
)
from server.services.project.asset_identity import delete_project_asset
from tests.fakes import bind_session_factory
from tests.invariant_profiles import is_nightly_profile, state_machine_settings

pytestmark = pytest.mark.invariant

PROJECT_SLOTS = ("proj-a", "proj-b")
CHAR_SLOTS = ("林夕", "陈默")
FILE_SLOTS = ("storyboards/extra_a.png", "storyboards/extra_b.png")


class _SimulatedTransactionFailure(RuntimeError):
    """Injected at the SQLAlchemy session.commit boundary to verify production rollback compensation."""


class _FaultableAsyncSession:
    """Thin AsyncSession wrapper that can inject a real DB commit failure without altering production logic."""

    def __init__(self, inner: Any, factory: _FaultableSessionFactory) -> None:
        self._inner = inner
        self._factory = factory

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def commit(self) -> None:
        if self._factory.fail_next_commit:
            self._factory.fail_next_commit = False
            raise _SimulatedTransactionFailure("simulated SQLite commit failure")
        await self._inner.commit()


class _FaultableSessionContext(AbstractAsyncContextManager[_FaultableAsyncSession]):
    def __init__(self, inner_cm: Any, factory: _FaultableSessionFactory) -> None:
        self._inner_cm = inner_cm
        self._factory = factory

    async def __aenter__(self) -> _FaultableAsyncSession:
        session = await self._inner_cm.__aenter__()
        return _FaultableAsyncSession(session, self._factory)

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        return await self._inner_cm.__aexit__(exc_type, exc, tb)


class _FaultableSessionFactory:
    """Real session_factory wrapper allowing deterministic commit failure injection into production routers."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.fail_next_commit = False

    def __call__(self, *args: Any, **kwargs: Any) -> _FaultableSessionContext:
        return _FaultableSessionContext(self._inner(*args, **kwargs), self)


def _identity_translator(key: str, **_kwargs: Any) -> str:
    return key


def _png_bytes(seed: int) -> bytes:
    buf = io.BytesIO()
    color = ((seed * 37) % 256, (seed * 73) % 256, (seed * 131) % 256)
    Image.new("RGB", (8, 8), color=color).save(buf, format="PNG")
    return buf.getvalue()


def _read_trashed_file_bytes(project_dir: Path, record_id: str, rel: str) -> bytes:
    handle, _stat = project_trash.open_record_file(project_dir, record_id, rel)
    with handle:
        return handle.read()


@dataclass
class TrackedCharacter:
    name: str
    description: str
    sheet_rel: str
    sheet_bytes: bytes
    basis_digest: str
    active_task_id: str | None = None


@dataclass
class TrashedCharacter:
    record_id: str
    original_name: str
    description: str
    sheet_rel: str
    sheet_bytes: bytes
    basis_digest: str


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
            raw_factory = self.run(database.__aenter__())
            self.stack.callback(lambda: self.run(database.__aexit__(None, None, None)))
            self.factory = _FaultableSessionFactory(raw_factory)

            self.clock = self.stack.enter_context(time_machine.travel(datetime(2026, 7, 1, tzinfo=UTC), tick=False))
            self.patch = self.stack.enter_context(pytest.MonkeyPatch.context())
            self.patch.setenv("ARCREEL_DATA_DIR", str(self.root))
            app_data_dir.cache_clear()
            self.stack.callback(app_data_dir.cache_clear)
            reset_project_manager_for_tests()
            self.stack.callback(reset_project_manager_for_tests)
            bind_session_factory(self.patch, self.factory)

            self.pm = get_project_manager()
            self.queue = GenerationQueue(session_factory=self.factory)

            self.projects: dict[str, TrackedProject] = {}
            self.deleted_projects: dict[str, TrackedProject] = {}
            self.revoked_claims: dict[str, list[ActiveTaskHandle]] = {}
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
            for handles in self.revoked_claims.values():
                for handle in handles:
                    self._close_claim_handle(handle)
            self.revoked_claims.clear()
        finally:
            self.stack.close()

    def _verify_and_settle_revoked_claims_against_recreated(self, project_name: str) -> None:
        """Exercise real production writes under revoked claims once *project_name* exists again."""
        revoked = self.revoked_claims.get(project_name)
        if not revoked:
            return
        project_json = self.pm.get_project_path(project_name) / "project.json"
        before_bytes = project_json.read_bytes()
        while revoked:
            handle = revoked[0]
            try:
                assert handle.claim.revoked is True
                with pytest.raises(ProjectDeletedDuringTaskError):
                    handle.context.run(
                        self.pm.update_project,
                        project_name,
                        lambda data: data.__setitem__("title", "STALE-OVERWRITE-MUST-NOT-LAND"),
                    )
                assert project_json.read_bytes() == before_bytes
                settled = self.run(self.queue.mark_task_failed(handle.task_id, "project_deleted_during_task"))
                assert settled == 1
            finally:
                self._close_claim_handle(handle)
                revoked.pop(0)
        self.revoked_claims.pop(project_name, None)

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
        basis = ArtifactBasis.build("test/character-sheet", kind_version=1, inputs={"seq": seq})
        manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project_dir))
        manifest.register(
            ArtifactKey.asset_sheet("character", asset_name_comparison_key(char_name)),
            artifact_path=rel_sheet,
            basis=basis,
        )
        tracked = TrackedCharacter(
            name=char_name,
            description=description,
            sheet_rel=rel_sheet,
            sheet_bytes=sheet_bytes,
            basis_digest=basis.digest,
        )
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
        self._verify_and_settle_revoked_claims_against_recreated(name)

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
        # Use deterministic launch order (dict insertion order), independent of random task UUIDs.
        task_id = next(iter(project.active_tasks))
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
            sheet_rel=tracked.sheet_rel,
            sheet_bytes=tracked.sheet_bytes,
            basis_digest=tracked.basis_digest,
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
        assert restored_name not in project.characters, (
            f"restore overwrote existing character {restored_name!r} (pre-existing={sorted(project.characters)})"
        )
        if collided:
            assert restored_name != trashed.original_name
            assert existing_before is not None
        else:
            assert restored_name == trashed.original_name

        # Verify every pre-existing occupant on disk remains completely intact (no overwritten suffix or original).
        disk_chars = json.loads((project_dir / "project.json").read_text(encoding="utf-8")).get("characters") or {}
        for prior_name, prior_char in project.characters.items():
            assert prior_name in disk_chars
            assert disk_chars[prior_name]["description"] == prior_char.description
            assert (project_dir / disk_chars[prior_name]["character_sheet"]).read_bytes() == prior_char.sheet_bytes

        del project.trashed_characters[record_id]
        restored_sheet_rel = str(disk_chars[restored_name]["character_sheet"])
        project.characters[restored_name] = TrackedCharacter(
            name=restored_name,
            description=trashed.description,
            sheet_rel=restored_sheet_rel,
            sheet_bytes=trashed.sheet_bytes,
            basis_digest=trashed.basis_digest,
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
        assert restored_item.path not in project.files, (
            f"restore overwrote existing file {restored_item.path!r} (pre-existing={sorted(project.files)})"
        )
        del project.trashed_files[record_id]

        if had_occupant:
            assert occupant_bytes is not None
            assert (project_dir / trashed.original_rel).read_bytes() == occupant_bytes
            assert restored_item.path != trashed.original_rel
        else:
            assert restored_item.path == trashed.original_rel
        for prior_rel, prior_bytes in project.files.items():
            assert (project_dir / prior_rel).read_bytes() == prior_bytes
        assert (project_dir / restored_item.path).read_bytes() == trashed.content
        project.files[restored_item.path] = trashed.content

        with pytest.raises(NotFoundError) as exc_info:
            project_trash.restore(project_dir, record_id)
        assert exc_info.value.key == "trash_record_not_found"

    @precondition(lambda self: bool(self.projects))
    @rule(proj_idx=st.integers(0, 10), inject_commit_failure=st.booleans())
    def soft_delete_project(self, proj_idx: int, inject_commit_failure: bool) -> None:
        """Drive production delete_project router and verify real compensation on DB commit failure."""
        project_name = self._project_names()[proj_idx % len(self.projects)]
        project = self.projects[project_name]
        project_dir = self.pm.get_project_path(project_name)
        layout = self.pm.layout
        before_deleted = {entry.id for entry in deleted_projects.list_entries(layout)}
        self._next_serial()

        if inject_commit_failure:
            self.factory.fail_next_commit = True
            try:
                with pytest.raises(HTTPException) as exc_info:
                    self.run(delete_project_route(project_name, _identity_translator))
                assert exc_info.value.status_code == 500
            finally:
                assert self.factory.fail_next_commit is False, "delete_project must have hit session.commit()"
            # Production rollback invariant: directory restored to live root, no lingering tombstone,
            # active task claims restored, DB task ownership unchanged.
            assert project_dir.is_dir()
            assert {entry.id for entry in deleted_projects.list_entries(layout)} == before_deleted
            for handle in project.active_tasks.values():
                assert handle.claim.revoked is False
                handle.context.run(ensure_task_project_claim, project_name)
            return

        response = self.run(delete_project_route(project_name, _identity_translator))
        assert response["success"] is True
        after_deleted = {entry.id for entry in deleted_projects.list_entries(layout)}
        created = after_deleted - before_deleted
        assert len(created) == 1
        tombstone = next(iter(created))

        # Write-guard invariant: every in-flight task claim MUST be revoked and DB write MUST affect 0 rows.
        # Keep revoked claims open until a same-name project is recreated (or teardown) so we verify real
        # production write entry points reject writes under the revoked claim against a fresh same-name project.
        for handle in list(project.active_tasks.values()):
            assert handle.claim.revoked is True
            with pytest.raises(ProjectDeletedDuringTaskError):
                handle.context.run(ensure_task_project_claim, project_name)
            affected = self.run(
                self.queue.mark_task_succeeded(handle.task_id, {"late_write": True}, expected_project_name=project_name)
            )
            assert affected == 0
            self.revoked_claims.setdefault(project_name, []).append(handle)
        project.active_tasks.clear()
        for char in project.characters.values():
            char.active_task_id = None

        del self.projects[project_name]
        self.deleted_projects[tombstone] = project

    @precondition(lambda self: bool(self.deleted_projects))
    @rule(del_idx=st.integers(0, 10), inject_db_failure=st.booleans())
    def restore_deleted_project(self, del_idx: int, inject_db_failure: bool) -> None:
        """Drive production restore_deleted_project router and verify collision rename or DB rollback compensation."""
        tombstone = self._deleted_ids()[del_idx % len(self.deleted_projects)]
        tracked = self.deleted_projects[tombstone]
        layout = self.pm.layout
        self._next_serial()

        if inject_db_failure:
            self.factory.fail_next_commit = True
            try:
                with pytest.raises(_SimulatedTransactionFailure):
                    self.run(restore_deleted_project_route(tombstone))
            finally:
                assert self.factory.fail_next_commit is False, "restore_deleted_project must have hit session.commit()"
            # Production compensation must move the directory back to deleted_projects/<tombstone>.
            assert (layout.deleted_projects_dir / tombstone).is_dir()
            disk_live = (
                sorted(p.name for p in layout.projects_dir.iterdir() if p.is_dir())
                if layout.projects_dir.is_dir()
                else []
            )
            assert disk_live == sorted(self.projects.keys())
            return

        had_collision = tracked.name in self.projects
        response = self.run(restore_deleted_project_route(tombstone))
        restored_name = str(response["name"])
        assert restored_name not in self.projects, (
            f"restore overwrote existing live project {restored_name!r} (pre-existing={sorted(self.projects)})"
        )
        if had_collision:
            assert restored_name != tracked.name
            assert restored_name.startswith(f"{tracked.name}-")
        else:
            assert restored_name == tracked.name

        # Duplicate restore MUST fail cleanly.
        with pytest.raises(NotFoundError) as exc_info:
            self.run(restore_deleted_project_route(tombstone))
        assert exc_info.value.key == "deleted_project_not_found"

        del self.deleted_projects[tombstone]
        tracked.name = restored_name
        self.projects[restored_name] = tracked
        self._verify_and_settle_revoked_claims_against_recreated(restored_name)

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
                assert manifest_entry.basis_digest == expected_char.basis_digest

            for rel, expected_bytes in tracked.files.items():
                assert (project_dir / rel).read_bytes() == expected_bytes

            trash_records = project_trash.list_records(project_dir)
            expected_trash_ids = set(tracked.trashed_characters.keys()) | set(tracked.trashed_files.keys())
            assert {rec.id for rec in trash_records} == expected_trash_ids
            for trashed_char in tracked.trashed_characters.values():
                assert (
                    _read_trashed_file_bytes(project_dir, trashed_char.record_id, trashed_char.sheet_rel)
                    == trashed_char.sheet_bytes
                )
            for trashed_file in tracked.trashed_files.values():
                assert (
                    _read_trashed_file_bytes(project_dir, trashed_file.record_id, trashed_file.original_rel)
                    == trashed_file.content
                )

        # 2. Deleted projects in deleted_projects/ retain intact snapshots, extra files, and internal trash payloads.
        deleted_entries = deleted_projects.list_entries(layout)
        assert {entry.id for entry in deleted_entries} == set(self.deleted_projects.keys())
        for tombstone, tracked in self.deleted_projects.items():
            tomb_dir = layout.deleted_projects_dir / tombstone
            data = json.loads((tomb_dir / "project.json").read_text(encoding="utf-8"))
            assert data["title"] == tracked.title
            characters = data.get("characters") or {}
            assert set(characters.keys()) == set(tracked.characters.keys())
            tomb_manifest_adapter = ProjectArtifactManifestAdapter(tomb_dir)
            for char_name, expected_char in tracked.characters.items():
                entry = characters[char_name]
                assert entry["description"] == expected_char.description
                sheet_rel = entry["character_sheet"]
                assert (tomb_dir / sheet_rel).read_bytes() == expected_char.sheet_bytes
                key = ArtifactKey.asset_sheet("character", asset_name_comparison_key(char_name))
                manifest_entry = tomb_manifest_adapter.get_entry(key)
                assert manifest_entry is not None
                assert manifest_entry.artifact_path == sheet_rel
                assert manifest_entry.basis_digest == expected_char.basis_digest
            for rel, expected_bytes in tracked.files.items():
                assert (tomb_dir / rel).read_bytes() == expected_bytes
            expected_trash_ids = set(tracked.trashed_characters.keys()) | set(tracked.trashed_files.keys())
            assert {rec.id for rec in project_trash.list_records(tomb_dir)} == expected_trash_ids
            for trashed_char in tracked.trashed_characters.values():
                assert (
                    _read_trashed_file_bytes(tomb_dir, trashed_char.record_id, trashed_char.sheet_rel)
                    == trashed_char.sheet_bytes
                )
            for trashed_file in tracked.trashed_files.values():
                assert (
                    _read_trashed_file_bytes(tomb_dir, trashed_file.record_id, trashed_file.original_rel)
                    == trashed_file.content
                )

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
    # Recreate proj-a while original is in deleted_projects (exercises revoked-claim write-guard on real update_project),
    # then fail restore once, verify task ownership still points at tombstone before retry, and succeed on retry.
    m.create_project(0)
    m.restore_deleted_project(0, inject_db_failure=True)
    m.no_data_loss_or_manifest_corruption()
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


def test_overlapping_duplicate_trash_restore_consumes_once(
    trash_machine: TrashConcurrencyMachine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two threads racing on project_trash.restore after both read the record consume it exactly once."""
    m = trash_machine
    m.create_project(0)
    m.upsert_character(0, 0)
    m.soft_delete_character(0, 0)
    m.write_and_trash_unreferenced_file(0, 0)

    project = m.projects["proj-a"]
    project_dir = m.pm.get_project_path("proj-a")
    (char_record_id,) = project.trashed_characters.keys()
    (file_record_id,) = project.trashed_files.keys()

    for record_id, lock_module in (
        (char_record_id, trash_restore),
        (file_record_id, project_trash),
    ):
        barrier = threading.Barrier(2)
        real_lock = lock_module.project_metadata_lock
        synced = threading.local()
        arrivals = 0
        arrivals_lock = threading.Lock()

        @contextmanager
        def _sync_after_record_read(
            target_dir: Path,
            *args: Any,
            _real: Any = real_lock,
            _barrier: threading.Barrier = barrier,
            _synced: threading.local = synced,
            _lock: threading.Lock = arrivals_lock,
            **kwargs: Any,
        ):
            nonlocal arrivals
            if target_dir == project_dir and not getattr(_synced, "done", False):
                _synced.done = True
                with _lock:
                    arrivals += 1
                _barrier.wait(timeout=5.0)
            with _real(target_dir, *args, **kwargs):
                yield

        with monkeypatch.context() as patch:
            patch.setattr(lock_module, "project_metadata_lock", _sync_after_record_read)

            def _attempt(rid: str = record_id) -> Any:
                try:
                    return ("ok", project_trash.restore(project_dir, rid))
                except NotFoundError as exc:
                    return ("not_found", exc.key)

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(_attempt)
                f2 = pool.submit(_attempt)
                results = [f1.result(timeout=15.0), f2.result(timeout=15.0)]

        assert arrivals == 2, f"expected both threads to pass require_record before locking, got {arrivals}"
        ok_results = [res for kind, res in results if kind == "ok"]
        not_found_keys = [res for kind, res in results if kind == "not_found"]
        assert len(ok_results) == 1, f"expected 1 winner, got {results!r}"
        assert not_found_keys == ["trash_record_not_found"]

    trashed_char = project.trashed_characters.pop(char_record_id)
    restored_chars = json.loads((project_dir / "project.json").read_text(encoding="utf-8")).get("characters") or {}
    project.characters[trashed_char.original_name] = TrackedCharacter(
        name=trashed_char.original_name,
        description=trashed_char.description,
        sheet_rel=str(restored_chars[trashed_char.original_name]["character_sheet"]),
        sheet_bytes=trashed_char.sheet_bytes,
        basis_digest=trashed_char.basis_digest,
    )
    trashed_file = project.trashed_files.pop(file_record_id)
    project.files[trashed_file.original_rel] = trashed_file.content
    m.no_data_loss_or_manifest_corruption()


def test_overlapping_duplicate_deleted_project_restore_consumes_once(
    trash_machine: TrashConcurrencyMachine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two concurrent whole-project restores racing after passing source-dir validation consume the tombstone once."""
    m = trash_machine
    m.create_project(0)
    m.upsert_character(0, 0)
    m.start_active_task_and_assert_delete_blocked(0, 0)
    m.soft_delete_project(0, inject_commit_failure=False)

    (tombstone,) = m.deleted_projects.keys()
    tracked = m.deleted_projects[tombstone]
    barrier = threading.Barrier(2)
    real_names_lock = deleted_projects.project_names_lock
    synced = threading.local()
    arrivals = 0
    arrivals_lock = threading.Lock()

    @contextmanager
    def _sync_after_tombstone_check(layout: Any, *args: Any, **kwargs: Any):
        nonlocal arrivals
        if not getattr(synced, "done", False):
            synced.done = True
            with arrivals_lock:
                arrivals += 1
            barrier.wait(timeout=5.0)
        with real_names_lock(layout, *args, **kwargs):
            yield

    monkeypatch.setattr(deleted_projects, "project_names_lock", _sync_after_tombstone_check)

    async def _attempt() -> tuple[str, str]:
        try:
            response = await restore_deleted_project_route(tombstone)
            return ("ok", str(response["name"]))
        except NotFoundError as exc:
            return ("not_found", exc.key)

    async def _race() -> list[tuple[str, str]]:
        return list(await asyncio.gather(_attempt(), _attempt()))

    results = m.run(_race())
    assert arrivals == 2, f"expected both restores to pass _require before rename lock, got {arrivals}"
    ok_names = [value for kind, value in results if kind == "ok"]
    not_found_keys = [value for kind, value in results if kind == "not_found"]
    assert ok_names == [tracked.name], f"expected 1 winner named {tracked.name!r}, got {results!r}"
    assert not_found_keys == ["deleted_project_not_found"]

    del m.deleted_projects[tombstone]
    tracked.name = ok_names[0]
    m.projects[tracked.name] = tracked
    m._verify_and_settle_revoked_claims_against_recreated(tracked.name)
    m.no_data_loss_or_manifest_corruption()


def test_overlapping_competing_writer_and_trash_restore_preserve_both_payloads(
    trash_machine: TrashConcurrencyMachine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A competing write overlapping project_trash.restore at project_metadata_lock loses neither payload."""
    m = trash_machine
    m.create_project(0)
    m.upsert_character(0, 0)
    m.soft_delete_character(0, 0)
    m.write_and_trash_unreferenced_file(0, 0)

    project = m.projects["proj-a"]
    project_dir = m.pm.get_project_path("proj-a")
    (char_record_id,) = project.trashed_characters.keys()
    trashed_char = project.trashed_characters[char_record_id]

    char_restore_staged = threading.Event()
    writer_acquired = threading.Event()
    restore_at_land_lock = threading.Event()
    real_structural_lock = trash_restore.project_metadata_lock
    char_lock_calls = 0

    @contextmanager
    def _coordinated_structural_lock(target_dir: Path, *args: Any, **kwargs: Any):
        nonlocal char_lock_calls
        if target_dir == project_dir:
            char_lock_calls += 1
            if char_lock_calls == 1:
                # Phase 1: snapshot staging lock; release before writer acquires the target lock.
                with real_structural_lock(target_dir, *args, **kwargs):
                    yield
                char_restore_staged.set()
                return
            if char_lock_calls == 2:
                # Phase 2: target-selection/landing lock; wait until writer holds lock, then signal before blocking on it.
                assert writer_acquired.wait(timeout=5.0), "competing writer did not acquire project_metadata_lock"
                restore_at_land_lock.set()
        with real_structural_lock(target_dir, *args, **kwargs):
            yield

    monkeypatch.setattr(trash_restore, "project_metadata_lock", _coordinated_structural_lock)

    def _competing_char_writer() -> TrackedCharacter:
        assert char_restore_staged.wait(timeout=5.0), "character restore did not finish snapshot staging phase"
        with project_metadata_lock(project_dir):
            writer_acquired.set()
            assert restore_at_land_lock.wait(timeout=5.0), "character restore did not reach landing lock"
            return m._write_character_with_sheet("proj-a", trashed_char.original_name)

    def _racing_char_restore() -> project_trash.RestoreResult:
        return project_trash.restore(project_dir, char_record_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_write = pool.submit(_competing_char_writer)
        f_restore = pool.submit(_racing_char_restore)
        competing_char = f_write.result(timeout=15.0)
        char_restore = f_restore.result(timeout=15.0)

    assert char_lock_calls == 2
    assert char_restore.degraded is False
    restored_char_name = str(char_restore.object["name"])
    assert restored_char_name != competing_char.name
    assert restored_char_name not in project.characters
    del project.trashed_characters[char_record_id]
    disk_chars = json.loads((project_dir / "project.json").read_text(encoding="utf-8")).get("characters") or {}
    project.characters[restored_char_name] = TrackedCharacter(
        name=restored_char_name,
        description=trashed_char.description,
        sheet_rel=str(disk_chars[restored_char_name]["character_sheet"]),
        sheet_bytes=trashed_char.sheet_bytes,
        basis_digest=trashed_char.basis_digest,
    )

    (file_record_id,) = project.trashed_files.keys()
    trashed_file = project.trashed_files[file_record_id]
    file_writer_acquired = threading.Event()
    file_restore_at_lock = threading.Event()
    competing_file_bytes = _png_bytes(999)
    real_file_lock = project_trash.project_metadata_lock
    file_lock_calls = 0

    @contextmanager
    def _coordinated_file_lock(target_dir: Path, *args: Any, **kwargs: Any):
        nonlocal file_lock_calls
        if target_dir == project_dir:
            file_lock_calls += 1
            if file_lock_calls == 1:
                assert file_writer_acquired.wait(timeout=5.0), (
                    "competing file writer did not acquire project_metadata_lock"
                )
                file_restore_at_lock.set()
        with real_file_lock(target_dir, *args, **kwargs):
            yield

    monkeypatch.setattr(project_trash, "project_metadata_lock", _coordinated_file_lock)

    def _competing_file_writer() -> None:
        with project_metadata_lock(project_dir):
            file_writer_acquired.set()
            assert file_restore_at_lock.wait(timeout=5.0), "file restore did not reach project_metadata_lock"
            target = project_dir / trashed_file.original_rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(competing_file_bytes)
            project.files[trashed_file.original_rel] = competing_file_bytes

    def _racing_file_restore() -> project_trash.RestoreResult:
        return project_trash.restore(project_dir, file_record_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_file_write = pool.submit(_competing_file_writer)
        f_file_restore = pool.submit(_racing_file_restore)
        f_file_write.result(timeout=15.0)
        file_restore = f_file_restore.result(timeout=15.0)

    assert file_lock_calls == 1
    assert len(file_restore.restored) == 1
    restored_file_path = file_restore.restored[0].path
    assert restored_file_path != trashed_file.original_rel
    assert restored_file_path not in project.files
    del project.trashed_files[file_record_id]
    project.files[restored_file_path] = trashed_file.content

    m.no_data_loss_or_manifest_corruption()
    assert len(project.characters) == 2
    assert len(project.files) == 2


def test_competing_suffix_restores_preserve_all_prior_occupants(trash_machine: TrashConcurrencyMachine) -> None:
    """Two trashed copies competing for the same suffix alongside a live occupant preserve all three payloads."""
    m = trash_machine
    m.create_project(0)
    project = m.projects["proj-a"]
    project_dir = m.pm.get_project_path("proj-a")

    # Seed, trash, re-seed, trash again, then re-seed a live occupant for the exact same character name.
    m.upsert_character(0, 0)
    m.soft_delete_character(0, 0)
    m.upsert_character(0, 0)
    m.soft_delete_character(0, 0)
    m.upsert_character(0, 0)
    char_records = sorted(project.trashed_characters.keys())
    assert len(char_records) == 2

    barrier = threading.Barrier(2)

    def _restore_char(rid: str) -> tuple[str, project_trash.RestoreResult]:
        barrier.wait(timeout=5.0)
        return rid, project_trash.restore(project_dir, rid)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_restore_char, rid) for rid in char_records]
        char_outcomes = [f.result(timeout=15.0) for f in futures]

    seen_char_names = set(project.characters.keys())
    disk_chars = json.loads((project_dir / "project.json").read_text(encoding="utf-8")).get("characters") or {}
    for rid, result in char_outcomes:
        assert result.degraded is False
        restored_name = str(result.object["name"])
        assert restored_name not in seen_char_names, f"duplicate restored character name {restored_name!r}"
        seen_char_names.add(restored_name)
        trashed = project.trashed_characters.pop(rid)
        project.characters[restored_name] = TrackedCharacter(
            name=restored_name,
            description=trashed.description,
            sheet_rel=str(disk_chars[restored_name]["character_sheet"]),
            sheet_bytes=trashed.sheet_bytes,
            basis_digest=trashed.basis_digest,
        )

    # Same competing-suffix check for two trashed files plus one live occupant at the original path.
    m.write_and_trash_unreferenced_file(0, 0)
    m.write_and_trash_unreferenced_file(0, 0)
    live_file_bytes = _png_bytes(777)
    live_path = project_dir / FILE_SLOTS[0]
    live_path.parent.mkdir(parents=True, exist_ok=True)
    live_path.write_bytes(live_file_bytes)
    project.files[FILE_SLOTS[0]] = live_file_bytes
    file_records = sorted(project.trashed_files.keys())
    assert len(file_records) == 2

    file_barrier = threading.Barrier(2)

    def _restore_file(rid: str) -> tuple[str, project_trash.RestoreResult]:
        file_barrier.wait(timeout=5.0)
        return rid, project_trash.restore(project_dir, rid)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_restore_file, rid) for rid in file_records]
        file_outcomes = [f.result(timeout=15.0) for f in futures]

    seen_file_paths = set(project.files.keys())
    for rid, result in file_outcomes:
        assert len(result.restored) == 1
        restored_path = result.restored[0].path
        assert restored_path not in seen_file_paths, f"duplicate restored file path {restored_path!r}"
        seen_file_paths.add(restored_path)
        trashed_file = project.trashed_files.pop(rid)
        project.files[restored_path] = trashed_file.content

    m.no_data_loss_or_manifest_corruption()
    assert len(project.characters) == 3
    assert len(project.files) == 3
