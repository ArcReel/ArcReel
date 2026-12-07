"""add cli_args column to agent_connections for literal local ACP argv

Revision ID: d4f2a8c7e301
Revises: c3e8f1a4b902
Create Date: 2026-12-07 20:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d4f2a8c7e301"
down_revision: str | Sequence[str] | None = "c3e8f1a4b902"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agent_connections", sa.Column("cli_args", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("agent_connections") as batch_op:
        batch_op.drop_column("cli_args")
