"""SQLite 上 tasks 表重建型 downgrade 的索引存活回归。

SQLAlchemy 反射不出 ``idx_tasks_dedupe_active`` 这种表达式型 partial unique 索引，凡是走
batch 重建表的 downgrade 都可能把它静默丢掉——丢了等于去重闸失效，同一资源可并发起两个活动
任务。从 head 逐级降到 base 全链走查，任何迁移引入同类缺陷都会在这里变红。
"""

from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.script import ScriptDirectory

from alembic import command

DEDUPE_INDEX = "idx_tasks_dedupe_active"
INTENTIONAL_TASKS_INDEX_DROPS: dict[str, frozenset[str]] = {}
INITIAL_SCHEMA_REVISION = "e9a1c3f4d812"


def _tasks_indexes(db_path: Path) -> set[str] | None:
    """tasks 表上的索引名；表不存在时返回 None。"""
    engine = sa.create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        exists = conn.execute(sa.text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'tasks'")).first()
        rows = conn.execute(sa.text("PRAGMA index_list('tasks')")).fetchall() if exists else []
    engine.dispose()
    return {r[1] for r in rows} if exists else None


def test_full_chain_downgrade_only_drops_intentional_indexes(alembic_at):
    """head 逐级降到 base，每步只丢该迁移显式删除的 tasks 索引。

    去重索引一路存活到删表的 v0.40.0 基线迁移为止。
    """
    cfg, db_path = alembic_at("head")
    script = ScriptDirectory.from_config(cfg)

    before = _tasks_indexes(db_path)
    assert before is not None
    assert DEDUPE_INDEX in before

    for revision in (s.revision for s in script.walk_revisions("base", "heads")):
        down_revision = script.get_revision(revision).down_revision or "base"
        command.downgrade(cfg, str(down_revision))
        after = _tasks_indexes(db_path)
        if after is None:
            assert revision == INITIAL_SCHEMA_REVISION
            assert DEDUPE_INDEX in before
            return

        assert before - after == INTENTIONAL_TASKS_INDEX_DROPS.get(revision, frozenset()), (
            f"{revision} 降级丢失了未登记的 tasks 索引"
        )
        before = after

    pytest.fail(f"降到 base 也没走到 {INITIAL_SCHEMA_REVISION} 的删表步骤")
