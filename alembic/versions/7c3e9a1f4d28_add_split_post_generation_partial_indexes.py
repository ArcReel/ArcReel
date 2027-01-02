"""Add split partial indexes for post-generation evaluation and candidate-pick claims.

Revision ID: 7c3e9a1f4d28
Revises: af4810c62e71
Create Date: 2027-01-03 00:50:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "7c3e9a1f4d28"
down_revision: str | Sequence[str] | None = "af4810c62e71"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    eval_queued = sa.text("eval_state = 'queued'")
    pick_waiting = sa.text("pick_state = 'waiting'")
    pick_picking = sa.text("pick_state = 'picking'")
    op.create_index(
        "idx_tasks_eval_queued",
        "tasks",
        ["queued_at", "task_id"],
        sqlite_where=eval_queued,
        postgresql_where=eval_queued,
    )
    op.create_index(
        "idx_tasks_pick_waiting",
        "tasks",
        ["queued_at", "task_id"],
        sqlite_where=pick_waiting,
        postgresql_where=pick_waiting,
    )
    op.create_index(
        "idx_tasks_pick_picking",
        "tasks",
        ["queued_at"],
        sqlite_where=pick_picking,
        postgresql_where=pick_picking,
    )


def downgrade() -> None:
    op.drop_index("idx_tasks_pick_picking", table_name="tasks")
    op.drop_index("idx_tasks_pick_waiting", table_name="tasks")
    op.drop_index("idx_tasks_eval_queued", table_name="tasks")
