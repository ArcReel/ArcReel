"""Track post-save evaluation and group selection independently of generation."""

import sqlalchemy as sa

from alembic import op

revision = "d9426af70e35"
down_revision = "b8e4c1d9f207"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for key in ("eval_state", "eval_reason", "pick_state"):
        op.add_column("tasks", sa.Column(key, sa.String(), nullable=True))
    op.add_column("tasks", sa.Column("eval_changed_at", sa.DateTime(timezone=True), nullable=True))
    active = sa.text("eval_state IN ('queued','preparing','sending') OR pick_state IN ('waiting','picking')")
    op.create_index(
        "idx_tasks_post_generation",
        "tasks",
        ["eval_state", "pick_state", "eval_changed_at"],
        sqlite_where=active,
        postgresql_where=active,
    )


def downgrade() -> None:
    op.drop_index("idx_tasks_post_generation", table_name="tasks")
    for key in ("eval_changed_at", "pick_state", "eval_reason", "eval_state"):
        op.drop_column("tasks", key)
