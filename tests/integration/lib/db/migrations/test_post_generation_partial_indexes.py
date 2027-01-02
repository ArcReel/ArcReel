"""Migration, strict ORM parity, and EXPLAIN QUERY PLAN tests for split post-generation partial indexes."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event
from sqlalchemy import inspect as sa_inspect

from alembic import command
from lib.db.base import DEFAULT_USER_ID
from lib.db.models.task import Task
from server.services.media_evaluation.coordinator import PostGenerationCoordinator
from tests.integration.lib.db.migrations.migration_support import check_alembic_cli, isolated_database
from tests.integration.lib.db.migrations.schema_parity import assert_strict_orm_parity
from tests.integration.lib.db.migrations.snapshot_cache import MigrationSnapshotCache, make_alembic_config

_EXPRESSION_INDEX = "(idx_tasks_dedupe_active|uq_batches_client_request)"
pytestmark = [
    pytest.mark.uses_db,
    pytest.mark.filterwarnings(
        f"ignore:Skipped unsupported reflection of expression-based index {_EXPRESSION_INDEX}$:sqlalchemy.exc.SAWarning"
    ),
    pytest.mark.filterwarnings(
        f"ignore:autogenerate skipping metadata-specified expression-based index '{_EXPRESSION_INDEX}'"
        r"; dialect 'sqlite' under SQLAlchemy .*:UserWarning:alembic\.ddl\.impl$"
    ),
]

_PARENT_REV = "af4810c62e71"
_TARGET_REV = "7c3e9a1f4d28"
_NEW_INDEXES = {"idx_tasks_eval_queued", "idx_tasks_pick_waiting", "idx_tasks_pick_picking"}


async def _migrate(url: str, engine, direction: str, revision: str) -> None:
    await engine.dispose()
    if engine.dialect.name == "postgresql":
        await asyncio.to_thread(check_alembic_cli, url, direction, revision)
        return
    cfg = make_alembic_config()
    cfg.attributes["database_url"] = url
    fn = command.upgrade if direction == "upgrade" else command.downgrade
    await asyncio.to_thread(fn, cfg, revision)


async def test_split_post_generation_partial_indexes_upgrade_downgrade_and_parity(
    tmp_path: Path,
    migration_snapshot_cache: MigrationSnapshotCache,
) -> None:
    """Upgrade creates the three split partial indexes with strict ORM parity; downgrade removes them cleanly."""
    async with isolated_database(tmp_path / "postgen_idx.db", prefix="postgen_idx_", drop_if_exists=True) as (
        url,
        engine,
    ):
        is_pg = engine.dialect.name == "postgresql"
        if is_pg:
            await _migrate(url, engine, "upgrade", _PARENT_REV)
        else:
            db_path = engine.url.database
            assert db_path is not None
            await asyncio.to_thread(migration_snapshot_cache.copy_to, _PARENT_REV, Path(db_path))

        async with engine.connect() as conn:
            before_indexes = {idx["name"] for idx in await conn.run_sync(lambda c: sa_inspect(c).get_indexes("tasks"))}
            assert not (_NEW_INDEXES & before_indexes)
            assert "idx_tasks_post_generation" in before_indexes

        await _migrate(url, engine, "upgrade", _TARGET_REV)

        async with engine.connect() as conn:
            after_indexes = {idx["name"] for idx in await conn.run_sync(lambda c: sa_inspect(c).get_indexes("tasks"))}
            assert _NEW_INDEXES.issubset(after_indexes)
            assert "idx_tasks_post_generation" in after_indexes
            await conn.run_sync(assert_strict_orm_parity)

        await _migrate(url, engine, "downgrade", _PARENT_REV)

        async with engine.connect() as conn:
            downgraded_indexes = {
                idx["name"] for idx in await conn.run_sync(lambda c: sa_inspect(c).get_indexes("tasks"))
            }
            assert not (_NEW_INDEXES & downgraded_indexes)
            assert "idx_tasks_post_generation" in downgraded_indexes

        await _migrate(url, engine, "upgrade", "head")

        async with engine.connect() as conn:
            await conn.run_sync(assert_strict_orm_parity)


@pytest.mark.sqlite_only
async def test_post_generation_queries_use_split_partial_indexes_without_temp_btree(
    file_db_factory,
) -> None:
    """Actual PostGenerationCoordinator queries use covering/partial indexes with zero table scans or temp B-trees."""
    now = datetime(2027, 1, 2, 12, 0, 0, tzinfo=UTC)
    async with file_db_factory() as session:
        # Seed terminal noise rows plus active eval/pick rows
        rows: list[Task] = [
            Task(
                task_id=f"done-{idx:03d}",
                project_name="demo",
                task_type="storyboard",
                media_type="image",
                resource_id=f"E1S{idx:03d}",
                status="succeeded",
                eval_state="recorded",
                pick_state="unchanged",
                queued_at=now - timedelta(minutes=idx + 10),
                updated_at=now - timedelta(minutes=idx + 10),
                user_id=DEFAULT_USER_ID,
            )
            for idx in range(50)
        ]
        rows.extend(
            [
                Task(
                    task_id="eval-second",
                    project_name="demo",
                    task_type="storyboard",
                    media_type="image",
                    resource_id="E1S901",
                    status="succeeded",
                    eval_state="queued",
                    eval_changed_at=now - timedelta(seconds=5),
                    queued_at=now - timedelta(seconds=5),
                    updated_at=now - timedelta(seconds=5),
                    user_id=DEFAULT_USER_ID,
                ),
                Task(
                    task_id="eval-first",
                    project_name="demo",
                    task_type="storyboard",
                    media_type="image",
                    resource_id="E1S902",
                    status="succeeded",
                    eval_state="queued",
                    eval_changed_at=now - timedelta(seconds=20),
                    queued_at=now - timedelta(seconds=20),
                    updated_at=now - timedelta(seconds=20),
                    user_id=DEFAULT_USER_ID,
                ),
                Task(
                    task_id="pick-blocked-0",
                    project_name="demo",
                    candidate_group_id="grp-blocked",
                    candidate_index=0,
                    task_type="storyboard",
                    media_type="image",
                    resource_id="E1S903",
                    status="succeeded",
                    eval_state="recorded",
                    pick_state="waiting",
                    queued_at=now - timedelta(seconds=30),
                    updated_at=now - timedelta(seconds=30),
                    user_id=DEFAULT_USER_ID,
                ),
                Task(
                    task_id="pick-blocked-1",
                    project_name="demo",
                    candidate_group_id="grp-blocked",
                    candidate_index=1,
                    task_type="storyboard",
                    media_type="image",
                    resource_id="E1S903",
                    status="running",
                    queued_at=now - timedelta(seconds=30),
                    updated_at=now - timedelta(seconds=30),
                    user_id=DEFAULT_USER_ID,
                ),
                Task(
                    task_id="pick-ready-0",
                    project_name="demo",
                    candidate_group_id="grp-ready",
                    candidate_index=0,
                    task_type="storyboard",
                    media_type="image",
                    resource_id="E1S904",
                    status="succeeded",
                    eval_state="recorded",
                    pick_state="waiting",
                    queued_at=now - timedelta(seconds=10),
                    updated_at=now - timedelta(seconds=10),
                    user_id=DEFAULT_USER_ID,
                ),
                Task(
                    task_id="pick-stale",
                    project_name="demo",
                    candidate_group_id="grp-stale",
                    candidate_index=0,
                    task_type="storyboard",
                    media_type="image",
                    resource_id="E1S905",
                    status="succeeded",
                    eval_state="recorded",
                    pick_state="picking",
                    queued_at=now - timedelta(seconds=60),
                    updated_at=now - timedelta(seconds=60),
                    user_id=DEFAULT_USER_ID,
                ),
            ]
        )
        session.add_all(rows)
        await session.commit()

    captured: list[tuple[str, object]] = []
    sync_engine = file_db_factory.kw["bind"].sync_engine

    def _capture(conn, cursor, statement, parameters, context, executemany):
        del conn, cursor, context, executemany
        captured.append((statement, parameters))

    coordinator = PostGenerationCoordinator(AsyncMock(), file_db_factory)
    event.listen(sync_engine, "before_cursor_execute", _capture)
    try:
        claimed_eval = await coordinator._claim(pick=False)
        claimed_pick = await coordinator._claim(pick=True)
        await coordinator.start()
        await coordinator.stop()
    finally:
        event.remove(sync_engine, "before_cursor_execute", _capture)

    assert claimed_eval is not None
    assert claimed_eval.task_id == "eval-first"
    assert claimed_eval.eval_state == "preparing"

    assert claimed_pick is not None
    assert claimed_pick.task_id == "pick-ready-0"
    assert claimed_pick.pick_state == "picking"

    def _find_sql(predicate) -> tuple[str, object]:
        for stmt, params in captured:
            if predicate(stmt):
                return stmt, params
        raise AssertionError(f"Expected SQL statement not found in captured queries: {[s for s, _ in captured]}")

    eval_sql, eval_params = _find_sql(
        lambda s: s.startswith("SELECT tasks.task_id") and "eval_state = 'queued'" in s and "ORDER BY" in s
    )
    pick_sql, pick_params = _find_sql(
        lambda s: s.startswith("SELECT tasks.task_id") and "pick_state = 'waiting'" in s and "ORDER BY" in s
    )
    picking_sql, picking_params = _find_sql(
        lambda s: s.startswith("UPDATE tasks SET pick_state=") and "pick_state = 'picking'" in s
    )
    stale_eval_sql, stale_eval_params = _find_sql(
        lambda s: "eval_state IN ('queued', 'preparing', 'sending')" in s and "eval_changed_at <" in s
    )

    async def _explain(sql: str, params: object) -> list[str]:
        async with file_db_factory() as session:
            conn = await session.connection()

            def _run(sync_conn) -> list[str]:
                raw_cursor = sync_conn.connection.cursor()
                try:
                    raw_cursor.execute(f"EXPLAIN QUERY PLAN {sql}", params)
                    return [str(row[3]) for row in raw_cursor.fetchall()]
                finally:
                    raw_cursor.close()

            return await conn.run_sync(_run)

    eval_plan = await _explain(eval_sql, eval_params)
    pick_plan = await _explain(pick_sql, pick_params)
    picking_plan = await _explain(picking_sql, picking_params)
    stale_plan = await _explain(stale_eval_sql, stale_eval_params)

    assert any("COVERING INDEX idx_tasks_eval_queued" in line for line in eval_plan), eval_plan
    assert all("TEMP B-TREE" not in line for line in eval_plan), eval_plan

    assert any("INDEX idx_tasks_pick_waiting" in line for line in pick_plan), pick_plan
    assert all("TEMP B-TREE" not in line for line in pick_plan), pick_plan

    assert any("INDEX idx_tasks_pick_picking" in line for line in picking_plan), picking_plan
    assert any("INDEX idx_tasks_post_generation" in line for line in stale_plan), stale_plan
