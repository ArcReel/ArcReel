"""Explicit formal object ownership and global materials."""

import sqlalchemy as sa

from alembic import op

revision: str = "f627eacd412b"
down_revision: str = "ae6a193f0842"
branch_labels = None
depends_on = None
REF = "object_storage_formal_object_ref"


def upgrade() -> None:
    op.add_column(REF, sa.Column("holder_kind", sa.String()))
    op.add_column(REF, sa.Column("holder_id", sa.String()))
    op.execute("""UPDATE object_storage_formal_object_ref SET
        holder_kind = CASE
        WHEN substr(project_name,1,14)='asset-library:' THEN 'asset_library'
        WHEN substr(project_name,1,5)='task:' OR substr(project_name,1,7)='ingest:' OR substr(project_name,1,10)='trial_run:' THEN 'task'
        WHEN substr(project_name,1,8)='deleted:' OR project_name LIKE '%#deleted-%' THEN 'deleted_project'
        ELSE 'project' END,
        holder_id = CASE
        WHEN substr(project_name,1,14)='asset-library:' THEN substr(project_name,15)
        WHEN substr(project_name,1,5)='task:' THEN substr(project_name,6)
        ELSE project_name END""")
    op.drop_index("ix_" + REF + "_version", table_name=REF)
    with op.batch_alter_table(REF, table_kwargs={"sqlite_autoincrement": True}) as batch:
        batch.alter_column("holder_kind", existing_type=sa.String(), nullable=False)
        batch.alter_column("holder_id", existing_type=sa.String(), nullable=False)
        batch.drop_column("project_name")
    op.create_index("ix_" + REF + "_holder_version", REF, ["holder_kind", "holder_id", "content_version_id"])
    op.create_table(
        "global_materials",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("media_type", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("favorite", sa.Boolean(), nullable=False),
        sa.Column("relative_path", sa.Text(), nullable=False),
        sa.Column("extension", sa.String(), nullable=False),
        sa.Column("content_version_id", sa.String(), nullable=False),
        sa.Column("content_digest", sa.String(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("storage", sa.JSON(), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("has_audio", sa.Boolean(), nullable=True),
        sa.Column("loudness_lufs", sa.Float(), nullable=True),
        sa.Column("source_kind", sa.String(), nullable=False),
        sa.Column("source_detail", sa.JSON(), nullable=True),
        sa.Column("prompt", sa.Text(), nullable=True),
        sa.Column("generation_params", sa.JSON(), nullable=True),
        sa.Column("created_by_user_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    for col in ("media_type", "favorite"):
        op.create_index(f"ix_global_materials_{col}_created_at", "global_materials", [col, "created_at"])
    op.create_index("ix_global_materials_source_kind", "global_materials", ["source_kind"])


def downgrade() -> None:
    op.drop_table("global_materials")
    op.add_column(REF, sa.Column("project_name", sa.String()))
    op.execute("""UPDATE object_storage_formal_object_ref SET project_name = CASE
        WHEN holder_kind='asset_library' THEN 'asset-library:' || holder_id
        WHEN holder_kind='global_material' THEN 'global-material:' || holder_id
        WHEN holder_kind='task' AND substr(holder_id,1,7) <> 'ingest:' AND substr(holder_id,1,10) <> 'trial_run:' THEN 'task:' || holder_id
        ELSE holder_id END""")
    op.drop_index("ix_" + REF + "_holder_version", table_name=REF)
    with op.batch_alter_table(REF, table_kwargs={"sqlite_autoincrement": True}) as batch:
        batch.alter_column("project_name", existing_type=sa.String(), nullable=False)
        batch.drop_column("holder_kind")
        batch.drop_column("holder_id")
    op.create_index("ix_" + REF + "_version", REF, ["project_name", "content_version_id"])
