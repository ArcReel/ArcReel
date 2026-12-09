"""Persistent record of a failed project schema migration.

A project whose migration chain (including artifact backfill) did not finish is
a blocking project-level problem: its production status, its production plan and
every generation entry report the same failure until it is repaired and retried.
The record lives beside ``project.json`` so the verdict survives restarts and is
readable by any consumer without a database round trip — the startup runner is
the only writer, plus the agent-facing retry tool.

Absence of the record does not mean "not blocked": a project short of the
current schema has no backfilled artifact claims to read either way, so
:func:`load_migration_verdict` reports it blocked on the schema discriminator
alone. Only an actual failed attempt writes a record, and that record wins
because it names the exact inputs to repair.
"""

import json
import logging
import os
import tempfile
import time
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from lib.artifacts.artifact_manifest import ArtifactManifestError
from lib.project.project_path_text import project_path_spellings, relativize_project_paths
from lib.project.project_schema import (
    CURRENT_PROJECT_SCHEMA_VERSION,
    MIN_SUPPORTED_PROJECT_SCHEMA_VERSION,
    future_project_schema_message,
    inspect_project_schema,
    invalid_project_schema_message,
    unsupported_project_schema_message,
)

logger = logging.getLogger(__name__)

MIGRATION_FAILURE_FILENAME = ".migration_failure.json"

MIGRATION_FAILURE_CODE = "project_migration_failed"
"""Stable code shared by the workflow blocker, the plan problem and the REST refusal."""

RETRY_MIGRATION_ACTION = "retry_project_migration"
"""``next_action.type`` and the name of the MCP tool that reruns the chain."""


class ProjectMigrationError(ArtifactManifestError, ValueError):
    """Migration preflight rejected a project at a location it can name.

    Inherits both ancestries on purpose: every existing handler around the
    activation and archive-import paths already catches ``ArtifactManifestError``
    (a ``RuntimeError``) or ``ValueError``, so attaching location facts to a
    rejection never changes which handler sees it.
    """

    def __init__(self, violation: str, *, episode: int | None = None, file: str | None = None) -> None:
        super().__init__(violation)
        self.violation = violation
        self.episode = episode
        self.file = file


class UnsupportedProjectSchemaError(ProjectMigrationError):
    """Project schema is incompatible with this release (older than v22, newer than current, or invalid)."""

    def __init__(
        self,
        schema_version: int,
        *,
        reason: str | None = None,
        project_name: str | None = None,
    ) -> None:
        self.schema_version = schema_version
        self.min_supported_version = MIN_SUPPORTED_PROJECT_SCHEMA_VERSION
        self.max_supported_version = CURRENT_PROJECT_SCHEMA_VERSION
        self.project_name = project_name
        if reason is not None:
            message = reason
        elif 0 <= schema_version < MIN_SUPPORTED_PROJECT_SCHEMA_VERSION:
            message = unsupported_project_schema_message(schema_version)
        elif schema_version > CURRENT_PROJECT_SCHEMA_VERSION:
            message = future_project_schema_message(schema_version)
        else:
            message = invalid_project_schema_message(f"unsupported schema_version {schema_version!r}")
        super().__init__(message, file="project.json")


class MigrationFailureDetail(BaseModel):
    """One named violation: which episode, which file, what was wrong."""

    model_config = ConfigDict(extra="forbid")

    episode: int | None = None
    file: str | None = None
    violation: str


class MigrationFailureRecord(BaseModel):
    """The persisted verdict for one project's last migration attempt."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int
    """The version the project was stuck on when the attempt failed."""
    failed_at: str
    """When the attempt failed; empty when the verdict rests on no attempt at all."""
    reason: str
    """The failure message as raised, with the project directory written as project-relative paths.

    Surfaced to the user, the embedded agent and remote MCP hosts alike, so it
    must not carry the server's filesystem layout.
    """
    details: list[MigrationFailureDetail] = Field(default_factory=list)


def migration_failure_path(project_dir: Path) -> Path:
    return project_dir / MIGRATION_FAILURE_FILENAME


def _project_relative(record: MigrationFailureRecord, project_dir: Path) -> MigrationFailureRecord:
    """Name every location in the verdict relative to the project directory.

    Exception texts (an ``OSError`` above all) quote absolute paths; the verdict
    travels to remote hosts inside successful results, where no adapter rewrites
    it. Only the record's own message fields are touched: the project-relative
    path still lets every reader find the offending file.
    """

    spellings = project_path_spellings(project_dir)
    return record.model_copy(
        update={
            "reason": relativize_project_paths(record.reason, spellings),
            "details": [
                detail.model_copy(
                    update={
                        "file": relativize_project_paths(detail.file, spellings) if detail.file is not None else None,
                        "violation": relativize_project_paths(detail.violation, spellings),
                    }
                )
                for detail in record.details
            ],
        }
    )


def incompatible_schema_record(schema_version: int, reason: str) -> MigrationFailureRecord:
    """Read-only verdict for an incompatible schema (< v22, > current, or corrupt)."""

    return MigrationFailureRecord(
        schema_version=schema_version,
        failed_at="",
        reason=reason,
        details=[MigrationFailureDetail(file="project.json", violation=reason)],
    )


def assert_project_dir_schema_compatible(
    project_dir: Path,
    *,
    allow_missing: bool = False,
    project_name: str | None = None,
    current_version: int | None = None,
) -> None:
    """Refuse operations on project directories whose persisted schema is incompatible."""

    status = inspect_project_schema(project_dir, current_version=current_version)
    if status.state == "supported" or (allow_missing and status.state == "missing"):
        return
    if status.io_error is not None:
        raise status.io_error
    if status.state == "missing":
        raise UnsupportedProjectSchemaError(
            -1,
            reason=invalid_project_schema_message("project.json is missing"),
            project_name=project_name or project_dir.name,
        )
    raise UnsupportedProjectSchemaError(
        status.version if status.version is not None else -1,
        reason=status.reason,
        project_name=project_name or project_dir.name,
    )


def pending_migration_record(schema_version: int) -> MigrationFailureRecord:
    """The verdict for a project whose schema has not reached the current version."""

    if schema_version < MIN_SUPPORTED_PROJECT_SCHEMA_VERSION:
        reason = unsupported_project_schema_message(schema_version)
    else:
        reason = (
            f"project schema v{schema_version} has not been upgraded to "
            f"v{CURRENT_PROJECT_SCHEMA_VERSION}; produced artifacts cannot be read until it is"
        )
    return incompatible_schema_record(schema_version, reason)


def load_migration_verdict(project_dir: Path, *, project: dict | None = None) -> MigrationFailureRecord | None:
    """Return the blocking verdict for a project — schema incompatibility, recorded failure, or pending.

    Schema incompatibility (< v22, > current, or invalid/corrupt ``schema_version``)
    always takes precedence over any stale ``.migration_failure.json`` so upgrade
    guidance is never shadowed by an earlier failure record.
    """

    status = inspect_project_schema(project_dir, project=project)
    if status.state in {"too_old", "too_new", "invalid"}:
        return incompatible_schema_record(
            status.version if status.version is not None else -1,
            status.reason or "",
        )
    recorded = load_migration_failure(project_dir)
    if recorded is not None:
        return recorded
    if status.state == "supported" and status.version is not None and status.version < CURRENT_PROJECT_SCHEMA_VERSION:
        return pending_migration_record(status.version)
    return None


def migration_failure_details(exc: BaseException) -> list[MigrationFailureDetail]:
    """Project one exception onto the structured detail list.

    Only :class:`ProjectMigrationError` carries machine-readable location facts;
    anything else degrades to a single detail holding the raw message, which is
    still enough for the agent to read but not to navigate.
    """

    if isinstance(exc, ProjectMigrationError):
        return [MigrationFailureDetail(episode=exc.episode, file=exc.file, violation=exc.violation)]
    return [MigrationFailureDetail(violation=str(exc))]


def record_migration_failure(
    project_dir: Path,
    exc: BaseException,
    *,
    schema_version: int,
) -> MigrationFailureRecord:
    """Persist the verdict for a failed attempt, replacing any earlier one.

    Raises when the record cannot be written: the returned record would otherwise
    claim the project is blocked while no guard can see it on disk.
    """

    record = _project_relative(
        MigrationFailureRecord(
            schema_version=schema_version,
            failed_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
            reason=str(exc),
            details=migration_failure_details(exc),
        ),
        project_dir,
    )
    _write_atomically(migration_failure_path(project_dir), record)
    return record


def clear_migration_failure(project_dir: Path) -> None:
    """Drop the verdict once the chain completes — the project is no longer blocked.

    Raises when the file survives: the verdict on disk is what every guard reads,
    so swallowing the error would report "unblocked" while the project stays shut.
    """

    path = migration_failure_path(project_dir)
    try:
        path.unlink(missing_ok=True)  # hard-delete: infra -- 迁移失败判定记录
    except OSError as exc:
        logger.error("无法清除迁移失败记录，该项目仍被阻断：%s（%s）", path, exc)
        raise


def load_migration_failure(project_dir: Path) -> MigrationFailureRecord | None:
    """Read the verdict, or ``None`` when the project is not blocked.

    A record that cannot be parsed still means "this project failed to migrate":
    it degrades to a minimal record rather than silently unblocking generation.
    Records written before verdicts were project-relative are rewritten on read.
    """

    path = migration_failure_path(project_dir)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.warning("无法读取迁移失败记录：%s（%s）", path, exc)
        return _project_relative(_unreadable_record(str(exc)), project_dir)
    try:
        record = MigrationFailureRecord.model_validate_json(raw)
    except ValueError as exc:
        logger.warning("迁移失败记录损坏：%s（%s）", path, exc)
        record = _unreadable_record(str(exc))
    return _project_relative(record, project_dir)


def _unreadable_record(detail: str) -> MigrationFailureRecord:
    reason = f"migration failure record is unreadable: {detail}"
    return MigrationFailureRecord(
        schema_version=-1,
        failed_at="",
        reason=reason,
        details=[MigrationFailureDetail(file=MIGRATION_FAILURE_FILENAME, violation=reason)],
    )


def _write_atomically(path: Path, record: MigrationFailureRecord) -> None:
    payload = json.dumps(record.model_dump(mode="json"), ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp_name, path)
    except OSError as exc:
        logger.error("无法写入迁移失败记录，该项目不会被阻断：%s（%s）", path, exc)
        Path(tmp_name).unlink(missing_ok=True)  # hard-delete: temp -- 原子写的临时文件
        raise


__all__ = [
    "MIGRATION_FAILURE_CODE",
    "MIGRATION_FAILURE_FILENAME",
    "RETRY_MIGRATION_ACTION",
    "MigrationFailureDetail",
    "MigrationFailureRecord",
    "ProjectMigrationError",
    "UnsupportedProjectSchemaError",
    "assert_project_dir_schema_compatible",
    "clear_migration_failure",
    "incompatible_schema_record",
    "load_migration_failure",
    "load_migration_verdict",
    "migration_failure_details",
    "migration_failure_path",
    "pending_migration_record",
    "record_migration_failure",
]
