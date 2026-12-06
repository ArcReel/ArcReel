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

import json
import os
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa

from alembic import op
from lib.agent.legacy_transcript_backfill import backfill_legacy_sessions_sync
from lib.db.base import utc_now

revision: str = "a8d3f2c9e104"
down_revision: str | Sequence[str] | None = "f9c4e2a1b803"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _projects_dir_from_env() -> Path | None:
    raw = os.environ.get("ARCREEL_DATA_DIR", "").strip()
    if not raw:
        return None
    return Path(raw) / "projects"


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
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

    if "agent_anthropic_credentials" in existing_tables:
        old_rows = bind.execute(
            sa.text(
                "SELECT id, user_id, preset_id, display_name, base_url, api_key, "
                "model, haiku_model, sonnet_model, opus_model, subagent_model, "
                "is_active, multiplier, tier_bindings, created_at, updated_at "
                "FROM agent_anthropic_credentials ORDER BY id"
            )
        ).fetchall()
        max_id = 0
        for r in old_rows:
            row_id = int(r[0])
            max_id = max(max_id, row_id)
            tier_bindings = r[13]
            if isinstance(tier_bindings, dict):
                tier_bindings = json.dumps(tier_bindings, ensure_ascii=False)

            insert_sql = (
                "INSERT INTO agent_connections "
                "(id, user_id, engine_kind, auth_mode, protocol, billing_mode, engine_override, "
                "preset_id, display_name, base_url, api_key, model, haiku_model, sonnet_model, "
                "opus_model, subagent_model, is_active, multiplier, tier_bindings, "
                "created_at, updated_at) "
                "VALUES (:id, :user_id, 'claude_code', 'api_key', 'anthropic', 'metered', :engine_override, "
                ":preset_id, :display_name, :base_url, :api_key, :model, :haiku_model, :sonnet_model, "
                ":opus_model, :subagent_model, :is_active, :multiplier, "
                + ("CAST(:tier_bindings AS json)" if dialect == "postgresql" else ":tier_bindings")
                + ", :created_at, :updated_at)"
            )
            bind.execute(
                sa.text(insert_sql),
                {
                    "id": row_id,
                    "user_id": r[1],
                    "engine_override": False,
                    "preset_id": r[2],
                    "display_name": r[3],
                    "base_url": r[4],
                    "api_key": r[5],
                    "model": r[6],
                    "haiku_model": r[7],
                    "sonnet_model": r[8],
                    "opus_model": r[9],
                    "subagent_model": r[10],
                    "is_active": bool(r[11]),
                    "multiplier": float(r[12]) if r[12] is not None else 1.0,
                    "tier_bindings": tier_bindings,
                    "created_at": r[14] or utc_now(),
                    "updated_at": r[15] or utc_now(),
                },
            )
        if max_id > 0:
            if dialect == "postgresql":
                bind.execute(
                    sa.text("SELECT setval(pg_get_serial_sequence('agent_connections', 'id'), :max_id, true)"),
                    {"max_id": max_id},
                )
            elif dialect == "sqlite":
                seq_exists = bind.execute(
                    sa.text("SELECT COUNT(*) FROM sqlite_sequence WHERE name = 'agent_connections'")
                ).scalar_one()
                if seq_exists:
                    bind.execute(
                        sa.text("UPDATE sqlite_sequence SET seq = :max_id WHERE name = 'agent_connections'"),
                        {"max_id": max_id},
                    )
                else:
                    bind.execute(
                        sa.text("INSERT INTO sqlite_sequence (name, seq) VALUES ('agent_connections', :max_id)"),
                        {"max_id": max_id},
                    )

    if "system_setting" in existing_tables:
        old_default = bind.execute(
            sa.text("SELECT value, updated_at FROM system_setting WHERE key = 'agent_default_credential_id'")
        ).fetchall()
        for val, updated_at in old_default:
            already = bind.execute(
                sa.text("SELECT COUNT(*) FROM system_setting WHERE key = 'agent_default_connection_id'"),
            ).scalar_one()
            if not already:
                bind.execute(
                    sa.text(
                        "INSERT INTO system_setting (key, value, updated_at) "
                        "VALUES ('agent_default_connection_id', :val, :updated_at)"
                    ),
                    {
                        "val": val,
                        "updated_at": updated_at or utc_now(),
                    },
                )
        bind.execute(sa.text("DELETE FROM system_setting WHERE key = 'agent_default_credential_id'"))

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

    session_cols = {c["name"] for c in sa.inspect(bind).get_columns("agent_sessions")}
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

    if "agent_anthropic_credentials" in existing_tables:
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
