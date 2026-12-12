"""Keep pending conversation inputs in the instance database."""

import sqlalchemy as sa

from alembic import op

revision = "b44a905102ad"
down_revision = "a9b4e7c2d615"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("batches", sa.Column("origin_input_command", sa.String()))
    op.create_table(
        "agent_session_inputs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "session_id",
            sa.String(),
            sa.ForeignKey("agent_sessions.sdk_session_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("client_key", sa.String(), nullable=False),
        sa.Column("entry", sa.JSON(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("command_id", sa.String()),
        sa.UniqueConstraint("session_id", "client_key", name="uq_session_input_key"),
    )


def downgrade() -> None:
    op.drop_table("agent_session_inputs")
    op.drop_column("batches", "origin_input_command")
