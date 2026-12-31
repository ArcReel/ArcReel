"""Integration tests for init_db() warm-restart SQLite fast path and dynamic Alembic revision scanning."""

import asyncio
import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from lib.db import (
    bind_runtime_database,
    init_db,
    upgrade_source,
)
from lib.db.migration_guard import scan_alembic_revisions

pytestmark = [pytest.mark.uses_db, pytest.mark.sqlite_only]

_REPO_ROOT = Path(__file__).resolve().parents[5]
_V040_SQLITE_DB = _REPO_ROOT / "tests/fixtures/released_archives/v0.40.0/arcreel.db"


def test_scan_alembic_revisions_matches_script_directory_and_rejects_invalid_graphs(tmp_path: Path) -> None:
    alembic_dir = _REPO_ROOT / "alembic"
    cfg = Config()
    cfg.set_main_option("script_location", str(alembic_dir))
    script = ScriptDirectory.from_config(cfg)
    expected_revs = frozenset(rev.revision for rev in script.walk_revisions())
    [expected_head] = script.get_heads()

    graph = scan_alembic_revisions(alembic_dir / "versions")
    assert graph is not None
    assert graph.known_revisions == expected_revs
    assert graph.head == expected_head

    # Missing or empty dir returns None (safe fallback)
    assert scan_alembic_revisions(tmp_path / "does-not-exist") is None
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    assert scan_alembic_revisions(empty_dir) is None

    # Multiple heads returns None (safe fallback to Alembic)
    multi_head = tmp_path / "multi_head"
    multi_head.mkdir()
    (multi_head / "a.py").write_text('revision = "aaa"\ndown_revision = None\n', encoding="utf-8")
    (multi_head / "b.py").write_text('revision = "bbb"\ndown_revision = "aaa"\n', encoding="utf-8")
    (multi_head / "c.py").write_text('revision = "ccc"\ndown_revision = "aaa"\n', encoding="utf-8")
    assert scan_alembic_revisions(multi_head) is None

    # Merge revision resolves to single head
    (multi_head / "d.py").write_text('revision = "ddd"\ndown_revision = ("bbb", "ccc")\n', encoding="utf-8")
    merged = scan_alembic_revisions(multi_head)
    assert merged is not None
    assert merged.head == "ddd"
    assert merged.known_revisions == frozenset({"aaa", "bbb", "ccc", "ddd"})

    # Branch labels fall back to Alembic
    branch_dir = tmp_path / "branch"
    branch_dir.mkdir()
    (branch_dir / "a.py").write_text(
        'revision = "aaa"\ndown_revision = None\nbranch_labels = ("feature",)\n',
        encoding="utf-8",
    )
    assert scan_alembic_revisions(branch_dir) is None


async def _assert_no_alembic_import(url: str, *, rejected_revision: str = "") -> None:
    probe_script = """
import asyncio, sys
from lib.db import UnsupportedDatabaseUpgradeError, init_db, close_db

async def main():
    expected = sys.argv[1]
    assert "alembic" not in sys.modules
    try:
        await init_db()
    except UnsupportedDatabaseUpgradeError as exc:
        assert expected and expected in str(exc), str(exc)
    else:
        assert not expected, "unknown revision accepted"
    assert "alembic" not in sys.modules, "SQLite preflight must not import Alembic"
    await close_db()

asyncio.run(main())
"""
    res = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-c", probe_script, rejected_revision],
        cwd=_REPO_ROOT,
        env={**os.environ, "DATABASE_URL": url, "PYTHON_DOTENV_DISABLED": "1"},
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr


async def test_init_db_warm_restart_skips_alembic_import_while_behind_head_and_unknown_behave_identically(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "warm.db"
    url = f"sqlite+aiosqlite:///{db_path}"

    # 1. Fresh DB initializes via Alembic to head
    engine = create_async_engine(url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        with bind_runtime_database(engine=engine, session_factory=sessions):
            await init_db()
    finally:
        await engine.dispose()

    # 2. Warm restart in a clean subprocess MUST skip importing alembic
    await _assert_no_alembic_import(url)

    # 3. At-head DB missing pre_upgrade_db_revision falls back to Alembic once to record it
    conn = sqlite3.connect(db_path)
    try:
        conn.execute('DELETE FROM system_setting WHERE "key" = ?', (upgrade_source.SOURCE_SETTING_KEY,))
        conn.commit()
    finally:
        conn.close()

    engine2 = create_async_engine(url, poolclass=NullPool)
    try:
        with bind_runtime_database(engine=engine2):
            await init_db()
        async with engine2.connect() as conn2:
            raw = (
                await conn2.execute(
                    text('SELECT value FROM system_setting WHERE "key" = :k'),
                    {"k": upgrade_source.SOURCE_SETTING_KEY},
                )
            ).scalar_one()
            assert upgrade_source.parse(raw).known is True
    finally:
        await engine2.dispose()

    # 4. Behind-head DB (v0.40.0 golden DB) still invokes Alembic and upgrades cleanly to head
    behind_db = tmp_path / "behind.db"
    shutil.copyfile(_V040_SQLITE_DB, behind_db)
    behind_engine = create_async_engine(f"sqlite+aiosqlite:///{behind_db}", poolclass=NullPool)
    try:
        with bind_runtime_database(engine=behind_engine):
            await init_db()
        graph = scan_alembic_revisions(_REPO_ROOT / "alembic" / "versions")
        assert graph is not None
        async with behind_engine.connect() as conn3:
            ver = (await conn3.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
            assert ver == graph.head
    finally:
        await behind_engine.dispose()

    # 5. Unknown revision triggers UnsupportedDatabaseUpgradeError without importing alembic or mutating disk
    unknown_db = tmp_path / "unknown.db"
    raw_conn = sqlite3.connect(unknown_db)
    try:
        raw_conn.execute("PRAGMA journal_mode=DELETE")
        raw_conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
        raw_conn.execute("INSERT INTO alembic_version (version_num) VALUES ('deadbeef1234')")
        raw_conn.commit()
    finally:
        raw_conn.close()
    sha_before = hashlib.sha256(unknown_db.read_bytes()).hexdigest()

    await _assert_no_alembic_import(f"sqlite+aiosqlite:///{unknown_db}", rejected_revision="deadbeef1234")

    assert hashlib.sha256(unknown_db.read_bytes()).hexdigest() == sha_before
    assert not (tmp_path / "unknown.db-wal").exists()
