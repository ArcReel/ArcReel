"""Pre-flight guard blocking unsupported pre-v0.40.0 or pre-Alembic database upgrades."""

import shutil
import sqlite3
import tempfile
from collections.abc import Collection
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import Connection, text
from sqlalchemy import inspect as sa_inspect

from lib.db.base import Base
from lib.db.models import register_models

if TYPE_CHECKING:
    from alembic.config import Config

MIN_SUPPORTED_BASELINE_RELEASE = "v0.40.0"
MIN_SUPPORTED_BASELINE_REVISION = "e9a1c3f4d812"

_LEGACY_APP_TABLES: frozenset[str] = frozenset(
    {
        "agent_anthropic_credentials",
        "agent_session_entries",
        "agent_session_summaries",
        "task_events",
    }
)


class UnsupportedDatabaseUpgradeError(RuntimeError):
    """Raised when a database is too old or unversioned to upgrade directly to 1.0.0."""


def known_app_tables() -> frozenset[str]:
    """Return every current or historical ArcReel application table name."""
    register_models()
    return frozenset(Base.metadata.tables) | _LEGACY_APP_TABLES


def load_known_revisions(config: Config) -> frozenset[str]:
    """Read all revision IDs from the Alembic script directory (synchronous filesystem I/O)."""
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(config)
    return frozenset(rev.revision for rev in script.walk_revisions())


def validate_migration_source_state(
    tables: Collection[str],
    recorded_versions: Collection[str | None],
    known_revisions: Collection[str],
) -> None:
    """Validate observed table names and raw ``alembic_version`` rows against the supported baseline.

    A truly empty database (no known ArcReel application tables and no ``alembic_version``
    rows — even if an empty ``alembic_version`` table or unrelated tables exist) is allowed
    to initialize cleanly. When ``alembic_version`` has any rows, it must contain **exactly
    one** row whose exact, unstripped revision string exists in ``known_revisions``.
    """
    raw_versions = list(recorded_versions)
    known_set = frozenset(known_revisions)

    if raw_versions:
        if len(raw_versions) != 1:
            formatted = ", ".join(repr(v) for v in raw_versions)
            raise UnsupportedDatabaseUpgradeError(
                f"Malformed alembic_version table with {len(raw_versions)} rows ({formatted}); "
                f"expected exactly one supported revision. Direct migration to ArcReel 1.0.0 requires "
                f"a database cleanly at {MIN_SUPPORTED_BASELINE_RELEASE} "
                f"({MIN_SUPPORTED_BASELINE_REVISION}) or newer."
            )
        version = raw_versions[0]
        if not isinstance(version, str) or not version or version != version.strip():
            raise UnsupportedDatabaseUpgradeError(
                f"Malformed database Alembic revision in alembic_version: {version!r}. "
                f"Direct migration to ArcReel 1.0.0 requires a database cleanly at "
                f"{MIN_SUPPORTED_BASELINE_RELEASE} ({MIN_SUPPORTED_BASELINE_REVISION}) or newer."
            )
        if version not in known_set:
            raise UnsupportedDatabaseUpgradeError(
                f"Unsupported database Alembic revision(s): {version}. "
                f"Direct migration to ArcReel 1.0.0 requires a database already at "
                f"{MIN_SUPPORTED_BASELINE_RELEASE} ({MIN_SUPPORTED_BASELINE_REVISION}) or newer. "
                f"Please upgrade your instance to {MIN_SUPPORTED_BASELINE_RELEASE} first, "
                "verify it starts cleanly, and then upgrade to 1.0.0."
            )
        return

    existing_app_tables = sorted(set(tables) & known_app_tables())
    if existing_app_tables:
        preview = ", ".join(existing_app_tables[:5])
        suffix = f" (and {len(existing_app_tables) - 5} more)" if len(existing_app_tables) > 5 else ""
        raise UnsupportedDatabaseUpgradeError(
            f"Detected existing ArcReel database tables without a recorded Alembic revision: "
            f"{preview}{suffix}. Auto-stamping pre-Alembic databases is no longer supported. "
            f"Please upgrade this database to {MIN_SUPPORTED_BASELINE_RELEASE} "
            f"({MIN_SUPPORTED_BASELINE_REVISION}) first before upgrading to 1.0.0."
        )


def ensure_supported_migration_source(connection: Connection, known_revisions: Collection[str]) -> None:
    """Refuse pre-Alembic, malformed, or pre-v0.40.0 databases before any table write or stamp."""
    tables = set(sa_inspect(connection).get_table_names())
    recorded_versions: list[str | None] = []
    if "alembic_version" in tables:
        recorded_versions = list(connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all())
    validate_migration_source_state(tables, recorded_versions, known_revisions)


def _read_sqlite_schema_state(conn: sqlite3.Connection) -> tuple[set[str], list[str | None]]:
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    recorded_versions: list[str | None] = []
    if "alembic_version" in tables:
        recorded_versions = [row[0] for row in conn.execute("SELECT version_num FROM alembic_version")]
    return tables, recorded_versions


def ensure_supported_sqlite_file_readonly(
    db_path: Path,
    known_revisions: Collection[str],
    *,
    wal_path: Path | None = None,
) -> None:
    """Strictly read-only SQLite pre-flight check before any WAL hook or legacy filename adoption.

    Never writes or creates ``-wal``/``-shm`` sidecar files in the source directory:
    - When no ``-wal`` or hot ``-journal`` exists, inspects directly via ``mode=ro&immutable=1``.
    - When a ``-wal`` (including an already-moved ``arcreel.db-wal`` from an interrupted legacy
      rename) or ``-journal`` exists, copies the DB and active sidecar into a private temporary
      directory so WAL/journal recovery runs strictly outside the real data directory.
    """
    if not db_path.exists():
        return
    default_wal = db_path.with_name(db_path.name + "-wal")
    active_wal = (
        wal_path if wal_path is not None and wal_path.exists() else (default_wal if default_wal.exists() else None)
    )
    default_journal = db_path.with_name(db_path.name + "-journal")
    active_journal = default_journal if default_journal.exists() else None

    if active_wal is None and active_journal is None:
        uri = f"{db_path.resolve().as_uri()}?mode=ro&immutable=1"
        conn = sqlite3.connect(uri, uri=True)
        try:
            tables, recorded_versions = _read_sqlite_schema_state(conn)
        finally:
            conn.close()
    else:
        with tempfile.TemporaryDirectory(prefix="arcreel-db-preflight-") as tmp_dir:
            probe_db = Path(tmp_dir) / "probe.db"
            shutil.copyfile(db_path, probe_db)
            if active_wal is not None:
                shutil.copyfile(active_wal, Path(tmp_dir) / "probe.db-wal")
            if active_journal is not None:
                shutil.copyfile(active_journal, Path(tmp_dir) / "probe.db-journal")
            conn = sqlite3.connect(probe_db)
            try:
                tables, recorded_versions = _read_sqlite_schema_state(conn)
            finally:
                conn.close()
    validate_migration_source_state(tables, recorded_versions, known_revisions)


__all__ = [
    "MIN_SUPPORTED_BASELINE_RELEASE",
    "MIN_SUPPORTED_BASELINE_REVISION",
    "UnsupportedDatabaseUpgradeError",
    "ensure_supported_migration_source",
    "ensure_supported_sqlite_file_readonly",
    "known_app_tables",
    "load_known_revisions",
    "validate_migration_source_state",
]
