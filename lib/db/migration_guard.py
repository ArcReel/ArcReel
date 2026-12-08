"""Pre-flight guard blocking unsupported pre-v0.40.0 or pre-Alembic database upgrades."""

from collections.abc import Collection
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


def ensure_supported_migration_source(connection: Connection, known_revisions: Collection[str]) -> None:
    """Refuse pre-Alembic or pre-v0.40.0 databases before any table write or stamp.

    A truly empty database (no known application tables and no recorded Alembic
    revisions) is allowed to initialize cleanly. A database whose ``alembic_version``
    rows all exist in ``known_revisions`` is allowed to proceed.
    """
    tables = set(sa_inspect(connection).get_table_names())
    recorded_versions: list[str] = []
    if "alembic_version" in tables:
        recorded_versions = [
            str(version).strip()
            for version in connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
            if version is not None and str(version).strip()
        ]

    if recorded_versions:
        unknown = sorted(set(recorded_versions) - set(known_revisions))
        if unknown:
            unknown_list = ", ".join(unknown)
            raise UnsupportedDatabaseUpgradeError(
                f"Unsupported database Alembic revision(s): {unknown_list}. "
                f"Direct migration to ArcReel 1.0.0 requires a database already at "
                f"{MIN_SUPPORTED_BASELINE_RELEASE} ({MIN_SUPPORTED_BASELINE_REVISION}) or newer. "
                f"Please upgrade your instance to {MIN_SUPPORTED_BASELINE_RELEASE} first, "
                "verify it starts cleanly, and then upgrade to 1.0.0."
            )
        return

    existing_app_tables = sorted(tables & known_app_tables())
    if existing_app_tables:
        preview = ", ".join(existing_app_tables[:5])
        suffix = f" (and {len(existing_app_tables) - 5} more)" if len(existing_app_tables) > 5 else ""
        raise UnsupportedDatabaseUpgradeError(
            f"Detected existing ArcReel database tables without a recorded Alembic revision: "
            f"{preview}{suffix}. Auto-stamping pre-Alembic databases is no longer supported. "
            f"Please upgrade this database to {MIN_SUPPORTED_BASELINE_RELEASE} "
            f"({MIN_SUPPORTED_BASELINE_REVISION}) first before upgrading to 1.0.0."
        )


__all__ = [
    "MIN_SUPPORTED_BASELINE_RELEASE",
    "MIN_SUPPORTED_BASELINE_REVISION",
    "UnsupportedDatabaseUpgradeError",
    "ensure_supported_migration_source",
    "known_app_tables",
    "load_known_revisions",
]
