"""Activate logical ``versions/versions.json`` exchange history into project SQLite history.

Runtime entry points (startup migration scan, archive import, and trash restore)
consume this module to ensure current-schema projects (v22+) have an active
``versions/history.sqlite3`` database and no conflicting leftover exchange file.
"""

import json
from pathlib import Path

from lib.artifacts.formal_write import project_metadata_lock
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.infra.project_write_journal import has_sqlite_history
from lib.project.project_migration_report import MigrationAdjustment, extend_migration_report
from lib.project.project_migrations.backups import ensure_versioned_backup, set_aside_as_kept_copy
from lib.project.project_schema import SQLITE_HISTORY_SCHEMA_VERSION

_CONFLICT_MARKER = ".history-conflict-v20.pending.json"
_HISTORY_MARKER = ".history-v20.pending.json"


def _assert_no_history_symlinks(*paths: Path) -> None:
    if any(path.is_symlink() for path in paths):
        raise ValueError("unexpected version history symlink")


def current_history_needs_activation(project_dir: Path) -> bool:
    """Return whether a current-schema project still needs SQLite history activation."""
    return not has_sqlite_history(project_dir) or (project_dir / "versions/versions.json").exists()


def activate_current_history(project_dir: Path, *, record: list[MigrationAdjustment] | None = None) -> bool:
    """Build or reconcile ``versions/history.sqlite3`` from logical ``versions/versions.json``.

    Returns ``True`` when disk state changed (database created, duplicate exchange
    retired, or conflicting exchange set aside as a kept copy) and ``False`` when
    the project already had an active database with no exchange file.
    """
    history = SQLiteHistory(project_dir)
    source = history.path.with_name("versions.json")
    with project_metadata_lock(project_dir, journal=False):
        _assert_no_history_symlinks(history.path.parent, history.path, source)
        if not source.exists():
            if not history.is_enabled():
                raise ValueError("missing v21 version history: versions/history.sqlite3")
            return False
        ensure_versioned_backup(source, SQLITE_HISTORY_SCHEMA_VERSION)
        if not history.is_enabled():
            history.create(history.read_exchange(source))
        else:
            try:
                duplicate = history.read_exchange(source) == history.snapshot()
            except ValueError:
                duplicate = False
            if not duplicate:
                kept = set_aside_as_kept_copy(source, SQLITE_HISTORY_SCHEMA_VERSION)
                adjustment = MigrationAdjustment(
                    code="history_conflict_preserved",
                    file=source.relative_to(project_dir).as_posix(),
                    backup=kept.relative_to(project_dir).as_posix(),
                )
                if record is not None:
                    if adjustment not in record:
                        record.append(adjustment)
                    return True
                try:
                    extend_migration_report(project_dir, adjusted=[adjustment])
                except Exception:
                    kept.replace(source)
                    raise
                return True
        source.unlink()  # hard-delete: infra -- versioned backup preserves the exchange history
        return True


def finish_history_upgrade(project_dir: Path) -> None:
    """Finalize any ``.history-v20.pending.json`` checkpoint carried over from ``v0.40.0``."""
    pending = project_dir / _HISTORY_MARKER
    if not pending.exists():
        return
    with project_metadata_lock(project_dir, journal=False):
        if not pending.exists():
            return
        if pending.is_symlink():
            raise ValueError("unexpected history marker symlink")
        checkpoint = json.loads(pending.read_bytes())
        extend_migration_report(
            project_dir, adjusted=[MigrationAdjustment.model_validate(raw) for raw in checkpoint["adjusted"]]
        )
        conflict = project_dir / _CONFLICT_MARKER
        conflict.unlink(missing_ok=True)  # hard-delete: infra -- completed conflict recovery marker
        pending.unlink()  # hard-delete: infra -- completed migration marker


__all__ = [
    "activate_current_history",
    "current_history_needs_activation",
    "finish_history_upgrade",
]
