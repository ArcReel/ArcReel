"""Keep skill and endpoint submissions independently of local endpoint lifetime."""

import sqlalchemy as sa

from alembic import op
from lib.db.migration_helpers import preserve_sqlite_indexes

revision: str = "ce20ef9a01d7"
down_revision: str = "ab51fd34a922"
branch_labels = depends_on = None


def _replace(*, upgrade: bool) -> None:
    temporary = "new_market_submission" if upgrade else "legacy_market_submission"
    columns = []
    if upgrade:
        columns.extend(
            [
                sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
                sa.Column("entry_type", sa.String, nullable=False, server_default="endpoint"),
                sa.Column("title", sa.String, nullable=False, server_default=""),
                sa.Column("scope", sa.String),
                sa.Column("project_name", sa.String),
                sa.UniqueConstraint("entry_type", "token", name="uq_market_submission_entry_type_token"),
            ]
        )
    with preserve_sqlite_indexes("market_submission"):
        op.create_table(
            temporary,
            *columns,
            sa.Column(
                "custom_endpoint_id",
                sa.Integer,
                sa.ForeignKey("custom_endpoint.id", ondelete="SET NULL" if upgrade else "CASCADE"),
                nullable=upgrade,
                primary_key=not upgrade,
                unique=upgrade,
                autoincrement=False,
            ),
            sa.Column("slug", sa.String, nullable=False),
            sa.Column("type", sa.String, nullable=False),
            sa.Column("token", sa.String, nullable=False),
            sa.Column("status", sa.String, nullable=False),
            sa.Column("pr_url", sa.Text, nullable=False),
            sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        )
        fields = "custom_endpoint_id, slug, type, token, status, pr_url, submitted_at"
        if upgrade:
            op.execute(
                f"INSERT INTO {temporary} ({fields}, title) "
                f"SELECT {fields}, COALESCE((SELECT display_name FROM custom_endpoint WHERE id = custom_endpoint_id), slug) "
                "FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY token ORDER BY submitted_at DESC, "
                "custom_endpoint_id DESC) AS position FROM market_submission) AS ranked WHERE position = 1"
            )
        else:
            # The previous schema can represent only submissions with a live endpoint.
            op.execute(
                f"INSERT INTO {temporary} ({fields}) SELECT {fields} FROM market_submission "
                "WHERE entry_type = 'endpoint' AND custom_endpoint_id IS NOT NULL"
            )
        op.drop_table("market_submission")
        op.rename_table(temporary, "market_submission")


def upgrade() -> None:
    _replace(upgrade=True)


def downgrade() -> None:
    _replace(upgrade=False)
