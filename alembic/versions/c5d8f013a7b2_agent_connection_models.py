"""Store optional model choices independently of the direct connection default."""

import sqlalchemy as sa

from alembic import op

revision: str = "c5d8f013a7b2"
down_revision: str = "b44a905102ad"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_connections", sa.Column("models", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_connections", "models")
