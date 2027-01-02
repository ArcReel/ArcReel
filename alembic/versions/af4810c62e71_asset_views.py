"""Store the optional reference views of each library look."""

import sqlalchemy as sa

from alembic import op

revision: str = "af4810c62e71"
down_revision: str = "d9426af70e35"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "asset_views",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("asset_id", sa.String(), sa.ForeignKey("assets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("derivative_name", sa.String(), nullable=False),
        sa.Column("slot", sa.String(), nullable=False),
        sa.Column("image_path", sa.Text(), nullable=False),
        sa.Column("image_digest", sa.String()),
        sa.Column("image_content_id", sa.String()),
        sa.Column("image_storage", sa.JSON()),
        sa.UniqueConstraint("asset_id", "derivative_name", "slot", name="uq_asset_view_look_slot"),
    )


def downgrade() -> None:
    op.drop_table("asset_views")
