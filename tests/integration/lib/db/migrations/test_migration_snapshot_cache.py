"""Alembic 迁移起点快照缓存的增量复用与副本隔离契约测试。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory

from alembic import command
from tests.integration.lib.db.migrations.snapshot_cache import MigrationSnapshotCache, make_alembic_config


def _version_num(db_path: Path) -> str:
    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            return str(conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one())
    finally:
        engine.dispose()


def _table_names(db_path: Path) -> set[str]:
    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        return set(sa.inspect(engine).get_table_names())
    finally:
        engine.dispose()


def _early_chain(count: int) -> list[str]:
    script = ScriptDirectory.from_config(make_alembic_config())
    revisions = list(reversed([entry.revision for entry in script.walk_revisions()]))
    assert len(revisions) >= count
    return revisions[:count]


def test_snapshot_cache_builds_incrementally_without_rerunning_prefix(tmp_path: Path) -> None:
    """按祖先链递增构建快照：不重跑已有前缀，不提前构建后续版本，且早期版本可直接命中缓存。"""
    chain = _early_chain(5)
    executed: list[str] = []

    def recording_upgrade(cfg: Config, revision: str) -> None:
        executed.append(revision)
        command.upgrade(cfg, revision)

    cache = MigrationSnapshotCache(tmp_path / "cache", upgrade_fn=recording_upgrade)

    copy_2 = cache.copy_to(chain[2], tmp_path / "at_2.db")
    assert executed == chain[:3]
    assert _version_num(copy_2) == chain[2]

    copy_4 = cache.copy_to(chain[4], tmp_path / "at_4.db")
    assert executed == chain[:5]
    assert _version_num(copy_4) == chain[4]

    copy_1 = cache.copy_to(chain[1], tmp_path / "at_1.db")
    assert executed == chain[:5]
    assert _version_num(copy_1) == chain[1]

    copy_4_again = cache.copy_to(chain[4], tmp_path / "at_4_again.db")
    assert executed == chain[:5]
    assert _version_num(copy_4_again) == chain[4]


def test_snapshot_cache_isolates_copies_from_each_other_and_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """不同副本的写操作与降级互不污染，也不污染底层只读快照。"""
    parent, target = _early_chain(2)
    cache = MigrationSnapshotCache(tmp_path / "cache")

    db_a = cache.copy_to(target, tmp_path / "copy_a.db")
    db_b = cache.copy_to(target, tmp_path / "copy_b.db")
    snapshot = cache.ensure_snapshot(target)

    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_a}")
    command.downgrade(make_alembic_config(), parent)
    engine = sa.create_engine(f"sqlite:///{db_a}")
    try:
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE _isolation_probe (id INTEGER PRIMARY KEY)"))
    finally:
        engine.dispose()

    db_c = cache.copy_to(target, tmp_path / "copy_c.db")
    assert _version_num(db_a) == parent
    assert "_isolation_probe" in _table_names(db_a)
    for untouched in (db_b, db_c, snapshot):
        assert _version_num(untouched) == target
        assert "_isolation_probe" not in _table_names(untouched)


def test_alembic_at_rejects_second_checkout_in_same_test(
    alembic_at: Callable[[str], tuple[Config, Path]],
) -> None:
    """同一用例禁止二次签出，防止进程级 DATABASE_URL 覆写导致旧 Config 误改新副本。"""
    parent, target = _early_chain(2)

    cfg, db_path = alembic_at(target)
    command.downgrade(cfg, parent)
    assert _version_num(db_path) == parent

    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        alembic_at(target)
