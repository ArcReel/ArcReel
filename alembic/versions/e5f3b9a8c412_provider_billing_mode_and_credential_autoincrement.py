"""add billing_mode to provider_credential and custom_provider, enable autoincrement on provider_credential

Revision ID: e5f3b9a8c412
Revises: d4f2a8c7e301
Create Date: 2026-12-08 12:30:00.000000
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Literal

import sqlalchemy as sa

from alembic import op

revision: str = "e5f3b9a8c412"
down_revision: str | Sequence[str] | None = "d4f2a8c7e301"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


@contextmanager
def _preserve_sqlite_sequence(table: Literal["provider_credential", "custom_provider"]) -> Iterator[None]:
    bind = op.get_bind()
    max_id = bind.scalar(sa.select(sa.func.max(sa.column("id"))).select_from(sa.table(table)))
    seq = 0
    if bind.scalar(sa.text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_sequence'")):
        seq = bind.scalar(sa.text("SELECT seq FROM sqlite_sequence WHERE name = :table"), {"table": table})
    binding_id = 0
    if table == "provider_credential" and bind.scalar(
        sa.text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'asset_library_binding'")
    ):
        binding_id = bind.scalar(
            sa.text("SELECT MAX(credential_id) FROM asset_library_binding WHERE credential_type = 'builtin'")
        )
    high_water = max(max_id or 0, seq or 0, binding_id or 0)
    yield
    if high_water:
        params = {"table": table, "hw": high_water}
        updated = bind.execute(sa.text("UPDATE sqlite_sequence SET seq = MAX(seq, :hw) WHERE name = :table"), params)
        if updated.rowcount == 0:
            bind.execute(sa.text("INSERT INTO sqlite_sequence (name, seq) VALUES (:table, :hw)"), params)


def _rebuild_provider_credential_sqlite(*, include_billing_mode: bool) -> None:
    """SQLite 只能在建表时声明 AUTOINCREMENT，故整表重建并保留两个索引。

    downgrade 时同样保持 sqlite_autoincrement=True，避免回滚后破坏不可复用 ID 保证。
    """
    with (
        _preserve_sqlite_sequence("provider_credential"),
        op.batch_alter_table(
            "provider_credential", recreate="always", table_kwargs={"sqlite_autoincrement": True}
        ) as batch_op,
    ):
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
        with (
            _preserve_sqlite_sequence("custom_provider"),
            op.batch_alter_table("custom_provider", table_kwargs={"sqlite_autoincrement": True}) as batch_op,
        ):
            batch_op.drop_column("billing_mode")
        _rebuild_provider_credential_sqlite(include_billing_mode=False)
    else:
        op.drop_column("custom_provider", "billing_mode")
        op.drop_column("provider_credential", "billing_mode")
