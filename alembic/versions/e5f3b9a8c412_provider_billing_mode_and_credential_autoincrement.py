"""add billing_mode to provider_credential and custom_provider, enable autoincrement on provider_credential

Revision ID: e5f3b9a8c412
Revises: d4f2a8c7e301
Create Date: 2026-12-08 12:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e5f3b9a8c412"
down_revision: str | Sequence[str] | None = "d4f2a8c7e301"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _rebuild_provider_credential_sqlite(*, include_billing_mode: bool) -> None:
    """SQLite 只能在建表时声明 AUTOINCREMENT，故整表重建并保留两个索引。

    downgrade 时同样保持 sqlite_autoincrement=True，避免回滚后破坏不可复用 ID 保证。
    """
    with op.batch_alter_table(
        "provider_credential",
        recreate="always",
        table_kwargs={"sqlite_autoincrement": True},
    ) as batch_op:
        if include_billing_mode:
            batch_op.add_column(
                sa.Column("billing_mode", sa.String(length=32), nullable=False, server_default="metered")
            )
        else:
            batch_op.drop_column("billing_mode")

    bind = op.get_bind()
    existing_indexes = {idx["name"] for idx in sa.inspect(bind).get_indexes("provider_credential")}
    if "ix_provider_credential_provider" not in existing_indexes:
        op.create_index("ix_provider_credential_provider", "provider_credential", ["provider"], unique=False)
    if "uq_provider_credential_one_active" not in existing_indexes:
        op.create_index(
            "uq_provider_credential_one_active",
            "provider_credential",
            ["provider"],
            unique=True,
            sqlite_where=sa.text("is_active = 1"),
            postgresql_where=sa.text("is_active"),
        )


def upgrade() -> None:
    """Upgrade schema."""
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        _rebuild_provider_credential_sqlite(include_billing_mode=True)
    else:
        op.add_column(
            "provider_credential",
            sa.Column("billing_mode", sa.String(length=32), nullable=False, server_default="metered"),
        )

    bind.execute(
        sa.text("UPDATE provider_credential SET billing_mode = 'subscription' WHERE provider = 'ark-agent-plan'")
    )

    op.add_column(
        "custom_provider",
        sa.Column("billing_mode", sa.String(length=32), nullable=False, server_default="metered"),
    )


def downgrade() -> None:
    """Downgrade schema while keeping SQLite credential AUTOINCREMENT reservation."""
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("custom_provider", table_kwargs={"sqlite_autoincrement": True}) as batch_op:
            batch_op.drop_column("billing_mode")
        _rebuild_provider_credential_sqlite(include_billing_mode=False)
    else:
        op.drop_column("custom_provider", "billing_mode")
        op.drop_column("provider_credential", "billing_mode")
