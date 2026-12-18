"""Scope, candidate slots and idempotent material requests."""

import sqlalchemy as sa

from alembic import op
from lib.db.migration_helpers import preserve_sqlite_indexes

revision = "ab51fd34a922"
down_revision = "f627eacd412b"
branch_labels = depends_on = None


def _active(candidates: bool) -> None:
    columns = [
        "project_name",
        "user_id",
        "task_type",
        "resource_id",
        sa.text("COALESCE(script_file, '')"),
        sa.text("COALESCE(resource_type, '')"),
    ]
    where = "status IN ('queued', 'running')"
    if candidates:
        columns.append(sa.text("COALESCE(candidate_index, 0)"))
        where += " AND scope_kind = 'project' AND task_type NOT IN ('free_image', 'free_video')"
    op.create_index(
        "idx_tasks_dedupe_active",
        "tasks",
        columns,
        unique=True,
        sqlite_where=sa.text(where),
        postgresql_where=sa.text(where),
    )


def _membership(up: bool) -> None:
    # A grid task can represent several units. Compact these without losing the old report ids.
    db = op.get_bind()
    table = sa.Table("batch_tasks", sa.MetaData(), autoload_with=db)
    pk = sa.inspect(db).get_pk_constraint("batch_tasks")["name"] or "pk_batch_tasks"
    if up:
        op.add_column("batch_tasks", sa.Column("additional_unit_ids", sa.JSON()))
        extra = sa.column("additional_unit_ids", sa.JSON())
        groups = db.execute(
            sa.select(table.c.batch_id, table.c.task_id)
            .group_by(table.c.batch_id, table.c.task_id)
            .having(sa.func.count() > 1)
        ).all()
        for batch, task in groups:
            match = sa.and_(table.c.batch_id == batch, table.c.task_id == task)
            units = db.scalars(sa.select(table.c.unit_id).where(match).order_by(table.c.unit_id)).all()
            db.execute(table.delete().where(match, table.c.unit_id != units[0]))
            db.execute(
                sa.text(
                    "UPDATE batch_tasks SET additional_unit_ids=:ids WHERE batch_id=:batch AND task_id=:task"
                ).bindparams(sa.bindparam("ids", type_=extra.type)),
                {"ids": list(units[1:]), "batch": batch, "task": task},
            )
    else:
        expanded = [
            {"batch_id": row.batch_id, "task_id": row.task_id, "unit_id": u, "deduped": row.deduped}
            for row in db.execute(sa.select(table))
            if row.candidate_index == 0
            for u in row.additional_unit_ids or []
        ]
        # Older readers only support one representative per unit.
        db.execute(table.delete().where(table.c.candidate_index > 0))
    with (
        preserve_sqlite_indexes("batch_tasks"),
        op.batch_alter_table("batch_tasks", naming_convention={"pk": "pk_%(table_name)s"}) as b,
    ):
        b.drop_constraint(pk, type_="primary")
        b.drop_constraint("uq_batch_tasks_batch_unit", type_="unique")
        if up:
            b.add_column(sa.Column("candidate_index", sa.Integer(), nullable=False, server_default="0"))
        else:
            b.drop_column("candidate_index")
            b.drop_column("additional_unit_ids")
        b.create_primary_key(pk, ["batch_id", "task_id"] + ([] if up else ["unit_id"]))
        b.create_unique_constraint(
            "uq_batch_tasks_batch_unit", ["batch_id", "unit_id"] + (["candidate_index"] if up else [])
        )
    if not up and expanded:
        db.execute(sa.Table("batch_tasks", sa.MetaData(), autoload_with=db).insert(), expanded)


def upgrade() -> None:
    op.drop_index("idx_tasks_dedupe_active", table_name="tasks")
    for name in ("tasks", "batches", "api_calls"):
        with preserve_sqlite_indexes(name), op.batch_alter_table(name) as b:
            b.alter_column("project_name", existing_type=sa.String(), nullable=True)
            b.add_column(sa.Column("scope_kind", sa.String(), nullable=False, server_default="project"))
            if name != "api_calls":
                b.add_column(sa.Column("client_request_id", sa.String()))
            if name == "tasks":
                b.add_column(sa.Column("candidate_group_id", sa.String()))
                b.add_column(sa.Column("candidate_index", sa.Integer()))
    op.execute("UPDATE api_calls SET scope_kind='endpoint_trial', project_name=NULL WHERE project_name=''")
    _membership(True)
    _active(True)
    op.create_index("ix_tasks_candidate_group_id", "tasks", ["candidate_group_id"])
    op.create_index("idx_tasks_scope_user_updated", "tasks", ["scope_kind", "user_id", "updated_at"])
    where = sa.text("client_request_id IS NOT NULL")
    op.create_index(
        "uq_batches_client_request",
        "batches",
        ["user_id", "scope_kind", sa.text("COALESCE(project_name, '')"), "client_request_id"],
        unique=True,
        sqlite_where=where,
        postgresql_where=where,
    )


def downgrade() -> None:
    _membership(False)
    op.execute("UPDATE tasks SET status='cancelled' WHERE status IN ('pending', 'running') AND candidate_index > 0")
    for idx in ("idx_tasks_dedupe_active", "ix_tasks_candidate_group_id", "idx_tasks_scope_user_updated"):
        op.drop_index(idx, table_name="tasks")
    op.drop_index("uq_batches_client_request", table_name="batches")
    for name in ("api_calls", "batches", "tasks"):
        op.execute(f"UPDATE {name} SET project_name='' WHERE project_name IS NULL")
        with preserve_sqlite_indexes(name), op.batch_alter_table(name) as b:
            b.alter_column("project_name", existing_type=sa.String(), nullable=False)
            b.drop_column("scope_kind")
            if name != "api_calls":
                b.drop_column("client_request_id")
            if name == "tasks":
                b.drop_column("candidate_group_id")
                b.drop_column("candidate_index")
    _active(False)
