"""Multi-engine agent connections, dual-plane billing, and safe 1.0.0-rc legacy migration.

Revision ID: a8d3f2c9e104
Revises: f9c4e2a1b803
Create Date: 2026-12-07 05:30:00.000000

1. Creates ``agent_connections`` and migrates all ``agent_anthropic_credentials`` rows verbatim
   (preserving primary keys so historical ``agent-<id>`` usage tags remain intact), then drops
   ``agent_anthropic_credentials`` and migrates ``agent_default_credential_id`` setting.
2. Adds multi-engine session columns (``engine_kind``, ``connection_id``, ``engine_thread_id``,
   ``account_ref``, ``permission_mode``, ``archived_readonly``, ``migration_status``,
   ``handoff_metadata_json``) and marks legacy SDK sessions as ``archived_readonly=True``.
3. Backfills and verifies ``agent_session_event_log`` for every legacy session (DB transcript
   mirror and local JSONL files, subagent timelines, titles) before dropping
   ``agent_session_entries`` and ``agent_session_summaries``; retains source rows and marks
   ``migration_status='backfill_failed_needs_review'`` if any session fails verification.
4. Adds dual-plane billing columns (``billing_mode``, ``api_equivalent_cost``) on ``api_calls``.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa

from alembic import op
from lib.agent.legacy_transcript_backfill import backfill_legacy_sessions_sync

revision: str = "a8d3f2c9e104"
down_revision: str | Sequence[str] | None = "f9c4e2a1b803"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _projects_dir_from_env() -> Path | None:
    raw = os.environ.get("ARCREEL_DATA_DIR", "").strip()
    if not raw:
        return None
    return Path(raw) / "projects"


def _highest_credential_reference(bind: sa.Connection, *, has_credential_id: bool, has_settings: bool) -> int:
    if bind.dialect.name == "postgresql":
        agent_label = "provider ~ '^agent-[0-9]+$'"
        numeric_value = "value ~ '^[0-9]+$'"
    else:
        agent_label = "provider GLOB 'agent-[0-9]*' AND substr(provider, 7) NOT GLOB '*[^0-9]*'"
        numeric_value = "value != '' AND value NOT GLOB '*[^0-9]*'"

    queries = [f"SELECT max(CAST(substr(provider, 7) AS BIGINT)) FROM api_calls WHERE {agent_label}"]
    if has_credential_id:
        queries.append("SELECT max(credential_id) FROM agent_sessions")
    if has_settings:
        queries.append(
            "SELECT max(CAST(value AS BIGINT)) FROM system_setting "
            f"WHERE key = 'agent_default_credential_id' AND {numeric_value}"
        )
    return max(bind.execute(sa.text(query)).scalar_one() or 0 for query in queries)


def _carry_id_sequence(bind: sa.Connection, source: str | None, target: str, referenced_id: int = 0) -> None:
    copied_id = bind.execute(sa.text(f"SELECT max(id) FROM {target}")).scalar_one() or 0
    highest = max(copied_id, referenced_id)
    if bind.dialect.name == "sqlite":
        issued = bind.execute(
            sa.text("SELECT seq FROM sqlite_sequence WHERE name = :source"), {"source": source}
        ).scalar_one_or_none()
        highest = max(highest, issued or 0)
        if highest > 0:
            params = {"target": target, "highest": highest}
            bind.execute(sa.text("UPDATE sqlite_sequence SET seq = max(seq, :highest) WHERE name = :target"), params)
            bind.execute(
                sa.text(
                    "INSERT INTO sqlite_sequence(name, seq) SELECT :target, :highest "
                    "WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name = :target)"
                ),
                params,
            )
    elif bind.dialect.name == "postgresql":
        sequence_for = sa.text("SELECT pg_get_serial_sequence(:table_name, 'id')")
        if source:
            source_seq = bind.execute(sequence_for, {"table_name": source}).scalar_one()
            if source_seq:
                issued = bind.execute(
                    sa.text(f"SELECT last_value FROM {source_seq} WHERE is_called")
                ).scalar_one_or_none()
                highest = max(highest, issued or 0)
        if highest > 0:
            target_seq = bind.execute(sequence_for, {"table_name": target}).scalar_one()
            bind.execute(
                sa.text(
                    "SELECT setval(pg_get_serial_sequence(:target, 'id'), greatest(last_value, :highest), true) "
                    f"FROM {target_seq}"
                ),
                {"target": target, "highest": highest},
            )


def _rename_default_setting(bind: sa.Connection, source: str, target: str) -> None:
    params = {"source": source, "target": target}
    bind.execute(
        sa.text(
            "UPDATE system_setting SET key = :target WHERE key = :source "
            "AND NOT EXISTS (SELECT 1 FROM system_setting WHERE key = :target)"
        ),
        params,
    )
    bind.execute(sa.text("DELETE FROM system_setting WHERE key = :source"), {"source": source})


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    op.create_table(
        "agent_connections",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False, server_default="default"),
        sa.Column("engine_kind", sa.String(length=64), nullable=False, server_default="claude_code"),
        sa.Column("auth_mode", sa.String(length=32), nullable=False, server_default="api_key"),
        sa.Column("protocol", sa.String(length=64), nullable=True),
        sa.Column("billing_mode", sa.String(length=32), nullable=False, server_default="metered"),
        sa.Column("engine_override", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("preset_id", sa.String(length=64), nullable=False, server_default="__custom__"),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=True),
        sa.Column("api_key", sa.Text(), nullable=True),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column("haiku_model", sa.String(length=128), nullable=True),
        sa.Column("sonnet_model", sa.String(length=128), nullable=True),
        sa.Column("opus_model", sa.String(length=128), nullable=True),
        sa.Column("subagent_model", sa.String(length=128), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("multiplier", sa.Float(), nullable=False, server_default=sa.text("1")),
        sa.Column("tier_bindings", sa.JSON(), nullable=True),
        sa.Column("cli_path", sa.Text(), nullable=True),
        sa.Column("state_dir", sa.Text(), nullable=True),
        sa.Column("account_ref", sa.String(length=256), nullable=True),
        sa.Column("account_label", sa.String(length=256), nullable=True),
        sa.Column("plan_tier", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("agent_connections", schema=None) as batch_op:
        batch_op.create_index("ix_agent_connection_user", ["user_id"], unique=False)
        batch_op.create_index(
            "uq_agent_connection_one_active_per_user",
            ["user_id"],
            unique=True,
            sqlite_where=sa.text("is_active = 1"),
            postgresql_where=sa.text("is_active"),
        )

    has_credentials = "agent_anthropic_credentials" in existing_tables
    if has_credentials:
        bind.execute(
            sa.text(
                "INSERT INTO agent_connections "
                "(id, user_id, protocol, preset_id, display_name, base_url, api_key, model, haiku_model, "
                "sonnet_model, opus_model, subagent_model, is_active, multiplier, tier_bindings, created_at, updated_at) "
                "SELECT id, user_id, 'anthropic', preset_id, display_name, base_url, api_key, model, haiku_model, "
                "sonnet_model, opus_model, subagent_model, is_active, multiplier, tier_bindings, created_at, updated_at "
                "FROM agent_anthropic_credentials"
            )
        )

    session_cols = {c["name"] for c in inspector.get_columns("agent_sessions")}
    has_settings = "system_setting" in existing_tables
    referenced_id = _highest_credential_reference(
        bind, has_credential_id="credential_id" in session_cols, has_settings=has_settings
    )
    _carry_id_sequence(
        bind, "agent_anthropic_credentials" if has_credentials else None, "agent_connections", referenced_id
    )
    if has_settings:
        _rename_default_setting(bind, "agent_default_credential_id", "agent_default_connection_id")

    with op.batch_alter_table("agent_sessions", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("engine_kind", sa.String(length=64), nullable=False, server_default="claude_code")
        )
        batch_op.add_column(sa.Column("connection_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("engine_thread_id", sa.String(length=256), nullable=True))
        batch_op.add_column(sa.Column("account_ref", sa.String(length=256), nullable=True))
        batch_op.add_column(
            sa.Column("permission_mode", sa.String(length=32), nullable=False, server_default="full-access")
        )
        batch_op.add_column(sa.Column("archived_readonly", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch_op.add_column(sa.Column("migration_status", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("handoff_metadata_json", sa.Text(), nullable=True))

    if "credential_id" in session_cols:
        bind.execute(
            sa.text(
                "UPDATE agent_sessions "
                "SET connection_id = credential_id, "
                "engine_kind = 'legacy_sdk', "
                "engine_thread_id = sdk_session_id, "
                "archived_readonly = :archived"
            ),
            {"archived": True},
        )
    else:
        bind.execute(
            sa.text(
                "UPDATE agent_sessions "
                "SET engine_kind = 'legacy_sdk', "
                "engine_thread_id = sdk_session_id, "
                "archived_readonly = :archived"
            ),
            {"archived": True},
        )

    report = backfill_legacy_sessions_sync(bind, projects_dir=_projects_dir_from_env())

    if report.all_succeeded:
        if "agent_session_summaries" in existing_tables:
            op.drop_table("agent_session_summaries")
        if "agent_session_entries" in existing_tables:
            op.drop_table("agent_session_entries")
    else:
        succeeded_ids = [
            *report.migrated_sessions,
            *report.already_populated_sessions,
            *report.empty_source_sessions,
        ]
        for sid in succeeded_ids:
            if "agent_session_entries" in existing_tables:
                bind.execute(sa.text("DELETE FROM agent_session_entries WHERE session_id = :sid"), {"sid": sid})
            if "agent_session_summaries" in existing_tables:
                bind.execute(sa.text("DELETE FROM agent_session_summaries WHERE session_id = :sid"), {"sid": sid})

    if "credential_id" in session_cols:
        with op.batch_alter_table("agent_sessions", schema=None) as batch_op:
            batch_op.drop_column("credential_id")

    if has_credentials:
        op.drop_table("agent_anthropic_credentials")

    with op.batch_alter_table("api_calls", schema=None) as batch_op:
        batch_op.add_column(sa.Column("billing_mode", sa.String(length=32), nullable=False, server_default="metered"))
        batch_op.add_column(sa.Column("api_equivalent_cost", sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("api_calls", schema=None) as batch_op:
        batch_op.drop_column("api_equivalent_cost")
        batch_op.drop_column("billing_mode")

    op.create_table(
        "agent_anthropic_credentials",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("preset_id", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=False),
        sa.Column("api_key", sa.Text(), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column("haiku_model", sa.String(length=128), nullable=True),
        sa.Column("sonnet_model", sa.String(length=128), nullable=True),
        sa.Column("opus_model", sa.String(length=128), nullable=True),
        sa.Column("subagent_model", sa.String(length=128), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("multiplier", sa.Float(), nullable=False, server_default=sa.text("1")),
        sa.Column("tier_bindings", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )
    with op.batch_alter_table("agent_anthropic_credentials", schema=None) as batch_op:
        batch_op.create_index("ix_agent_credential_user", ["user_id"], unique=False)
        batch_op.create_index(
            "uq_agent_credential_one_active_per_user",
            ["user_id"],
            unique=True,
            sqlite_where=sa.text("is_active = 1"),
            postgresql_where=sa.text("is_active"),
        )

    bind = op.get_bind()
    existing_tables = set(sa.inspect(bind).get_table_names())
    tiers = "CAST(tier_bindings AS json)" if bind.dialect.name == "postgresql" else "tier_bindings"
    bind.execute(
        sa.text(
            "INSERT INTO agent_anthropic_credentials "
            "(id, user_id, preset_id, display_name, base_url, api_key, model, haiku_model, sonnet_model, "
            "opus_model, subagent_model, is_active, multiplier, tier_bindings, created_at, updated_at) "
            "SELECT id, user_id, preset_id, display_name, coalesce(base_url, ''), coalesce(api_key, ''), "
            f"model, haiku_model, sonnet_model, opus_model, subagent_model, is_active, multiplier, {tiers}, "
            "created_at, updated_at FROM agent_connections "
            "WHERE auth_mode = 'api_key' AND (protocol = 'anthropic' OR protocol IS NULL)"
        )
    )
    _carry_id_sequence(bind, "agent_connections", "agent_anthropic_credentials")
    if "system_setting" in existing_tables:
        _rename_default_setting(bind, "agent_default_connection_id", "agent_default_credential_id")

    if "agent_session_entries" not in existing_tables:
        op.create_table(
            "agent_session_entries",
            sa.Column("project_key", sa.String(), nullable=False),
            sa.Column("session_id", sa.String(), nullable=False),
            sa.Column("subpath", sa.String(), server_default="", nullable=False),
            sa.Column("seq", sa.BigInteger(), nullable=False),
            sa.Column("uuid", sa.String(), nullable=True),
            sa.Column("entry_type", sa.String(), nullable=False),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("mtime_ms", sa.BigInteger(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("user_id", sa.String(), server_default="default", nullable=False),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("project_key", "session_id", "subpath", "seq"),
        )
        with op.batch_alter_table("agent_session_entries", schema=None) as batch_op:
            batch_op.create_index("idx_agent_entries_listing", ["project_key", "session_id", "mtime_ms"], unique=False)
            batch_op.create_index(batch_op.f("ix_agent_session_entries_user_id"), ["user_id"], unique=False)
            batch_op.create_index(
                "uq_agent_entries_uuid",
                ["project_key", "session_id", "subpath", "uuid"],
                unique=True,
                postgresql_where=sa.text("uuid IS NOT NULL"),
                sqlite_where=sa.text("uuid IS NOT NULL"),
            )

    if "agent_session_summaries" not in existing_tables:
        op.create_table(
            "agent_session_summaries",
            sa.Column("project_key", sa.String(), nullable=False),
            sa.Column("session_id", sa.String(), nullable=False),
            sa.Column("mtime_ms", sa.BigInteger(), nullable=False),
            sa.Column("data", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("user_id", sa.String(), server_default="default", nullable=False),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("project_key", "session_id"),
        )
        with op.batch_alter_table("agent_session_summaries", schema=None) as batch_op:
            batch_op.create_index(batch_op.f("ix_agent_session_summaries_user_id"), ["user_id"], unique=False)

    with op.batch_alter_table("agent_sessions", schema=None) as batch_op:
        batch_op.add_column(sa.Column("credential_id", sa.Integer(), nullable=True))
    op.execute(sa.text("UPDATE agent_sessions SET credential_id = connection_id"))
    with op.batch_alter_table("agent_sessions", schema=None) as batch_op:
        batch_op.drop_column("handoff_metadata_json")
        batch_op.drop_column("migration_status")
        batch_op.drop_column("archived_readonly")
        batch_op.drop_column("permission_mode")
        batch_op.drop_column("account_ref")
        batch_op.drop_column("engine_thread_id")
        batch_op.drop_column("connection_id")
        batch_op.drop_column("engine_kind")

    op.drop_table("agent_connections")
