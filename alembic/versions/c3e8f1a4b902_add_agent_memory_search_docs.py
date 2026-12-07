"""add agent_memory_search_docs table for portable SQLite/PostgreSQL wiki memory search

Revision ID: c3e8f1a4b902
Revises: a8d3f2c9e104
Create Date: 2026-12-07 12:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c3e8f1a4b902"
down_revision: str | Sequence[str] | None = "a8d3f2c9e104"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "agent_memory_search_docs",
        sa.Column("scope_kind", sa.String(length=16), nullable=False),
        sa.Column("scope_key", sa.String(length=255), nullable=False),
        sa.Column("filename", sa.String(length=128), nullable=False),
        sa.Column("mtime_ns", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("content_sha256", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("title", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("memory_type", sa.String(length=32), nullable=True),
        sa.Column("wiki_links_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("body_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("search_blob", sa.Text(), nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("scope_kind", "scope_key", "filename"),
    )
    op.create_index(
        "ix_agent_memory_search_docs_scope",
        "agent_memory_search_docs",
        ["scope_kind", "scope_key"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_agent_memory_search_docs_scope", table_name="agent_memory_search_docs")
    op.drop_table("agent_memory_search_docs")
