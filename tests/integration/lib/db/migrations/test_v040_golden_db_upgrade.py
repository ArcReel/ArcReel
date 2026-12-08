"""验证真实 v0.40.0 (199a2831a) SQLite 黄金快照经 1.0.0 后 6 步 Alembic 迁移无损升级。"""

import asyncio
import hashlib
import json
import shutil
import sqlite3
from pathlib import Path

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from alembic import command
from lib.db import bind_runtime_database, init_db
from tests.integration.lib.db.migrations.snapshot_cache import make_alembic_config

pytestmark = [pytest.mark.released_archive, pytest.mark.uses_db]

_V040_DB = Path(__file__).resolve().parents[4] / "fixtures/released_archives/v0.40.0/arcreel.db"
_V040_DB_SHA256 = "15f5b51a5601f915b9219124e323b825d1df3e50bb6989b8bd9d71d9d676cb43"
_V040_ALEMBIC_HEAD = "e9a1c3f4d812"


def _copy_golden_db(target: Path) -> Path:
    assert hashlib.sha256(_V040_DB.read_bytes()).hexdigest() == _V040_DB_SHA256
    shutil.copy2(_V040_DB, target)
    return target


def _query_all(db_path: Path, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _table_names(db_path: Path) -> set[str]:
    rows = _query_all(db_path, "SELECT name FROM sqlite_master WHERE type = 'table'")
    return {str(row["name"]) for row in rows}


def _index_names(db_path: Path, table: str) -> set[str]:
    rows = _query_all(db_path, "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = ?", (table,))
    return {str(row["name"]) for row in rows}


def _column_names(db_path: Path, table: str) -> set[str]:
    rows = _query_all(db_path, f"PRAGMA table_info({table})")
    return {str(row["name"]) for row in rows}


def _assert_pre_upgrade_v040_state(db_path: Path) -> None:
    versions = [str(row["version_num"]) for row in _query_all(db_path, "SELECT version_num FROM alembic_version")]
    assert versions == [_V040_ALEMBIC_HEAD]
    tables = _table_names(db_path)
    assert {"agent_anthropic_credentials", "agent_session_entries", "agent_session_summaries"} <= tables
    assert {"agent_connections", "agent_wakeup_deliveries", "mcp_servers", "agent_memory_search_docs"}.isdisjoint(
        tables
    )


def _assert_post_upgrade_contracts(db_path: Path, expected_head: str) -> None:
    versions = [str(row["version_num"]) for row in _query_all(db_path, "SELECT version_num FROM alembic_version")]
    assert versions == [expected_head]

    tables = _table_names(db_path)
    assert {"agent_connections", "agent_wakeup_deliveries", "mcp_servers", "agent_memory_search_docs"} <= tables
    assert {"agent_anthropic_credentials", "agent_session_entries", "agent_session_summaries"}.isdisjoint(tables)

    batch_rows = _query_all(
        db_path,
        "SELECT batch_id, project_name, operation, submission_state, origin_session_id, origin_tool_call_id "
        "FROM batches",
    )
    assert [
        (r["batch_id"], r["submission_state"], r["origin_session_id"], r["origin_tool_call_id"]) for r in batch_rows
    ] == [("batch-v040-001", "submitted", None, None)]
    task_rows = _query_all(db_path, "SELECT task_id, batch_id, status, provider_id FROM tasks")
    assert [(r["task_id"], r["batch_id"], r["status"], r["provider_id"]) for r in task_rows] == [
        ("task-v040-001", "batch-v040-001", "completed", "ark-agent-plan")
    ]
    assert "ix_batches_origin_session_id" in _index_names(db_path, "batches")

    conn_rows = _query_all(
        db_path,
        "SELECT id, engine_kind, auth_mode, protocol, billing_mode, preset_id, display_name, is_active, "
        "multiplier, tier_bindings, cli_args FROM agent_connections ORDER BY id",
    )
    assert len(conn_rows) == 2
    assert (
        conn_rows[0]["id"],
        conn_rows[0]["engine_kind"],
        conn_rows[0]["auth_mode"],
        conn_rows[0]["protocol"],
        conn_rows[0]["billing_mode"],
        conn_rows[0]["preset_id"],
        conn_rows[0]["display_name"],
        bool(conn_rows[0]["is_active"]),
        conn_rows[0]["multiplier"],
        json.loads(conn_rows[0]["tier_bindings"]),
        conn_rows[0]["cli_args"],
    ) == (
        1,
        "claude_code",
        "api_key",
        "anthropic",
        "metered",
        "anthropic",
        "Fixture Primary Claude",
        True,
        1.0,
        {"sonnet": "claude-sonnet-4-6"},
        None,
    )
    assert (
        conn_rows[1]["id"],
        conn_rows[1]["preset_id"],
        conn_rows[1]["display_name"],
        bool(conn_rows[1]["is_active"]),
        conn_rows[1]["multiplier"],
        conn_rows[1]["cli_args"],
    ) == (2, "ark-coding-plan", "Fixture Ark Coding Plan", False, 0.5, None)

    setting_rows = _query_all(db_path, "SELECT key, value FROM system_setting")
    settings = {str(r["key"]): str(r["value"]) for r in setting_rows}
    assert settings.get("agent_default_connection_id") == "1"
    assert "agent_default_credential_id" not in settings

    assert "credential_id" not in _column_names(db_path, "agent_sessions")
    session_rows = _query_all(
        db_path,
        "SELECT id, sdk_session_id, engine_kind, connection_id, engine_thread_id, title, "
        "archived_readonly, migration_status FROM agent_sessions ORDER BY id",
    )
    assert [
        (
            r["id"],
            r["engine_kind"],
            r["connection_id"],
            r["engine_thread_id"],
            bool(r["archived_readonly"]),
            r["migration_status"],
        )
        for r in session_rows
    ] == [
        ("sess-v040-backfill", "legacy_sdk", 1, "sdk-v040-backfill", True, "migrated_readonly"),
        ("sess-v040-logged", "legacy_sdk", 2, "sdk-v040-logged", True, "migrated_readonly"),
    ]
    assert session_rows[0]["title"] == "Plan episode 1 harbor opening scene."
    assert session_rows[1]["title"] == "Existing Logged Session"

    backfilled_events = _query_all(
        db_path,
        "SELECT seq, entry_type, payload FROM agent_session_event_log WHERE session_id = ? ORDER BY seq",
        ("sdk-v040-backfill",),
    )
    assert [int(r["seq"]) for r in backfilled_events] == list(range(len(backfilled_events)))
    parsed_backfilled = [json.loads(r["payload"]) for r in backfilled_events]
    assert any(event.get("parent_tool_use_id") == "toolu_sub_01" for event in parsed_backfilled)
    assert any(
        event.get("type") == "assistant"
        and any("harbor opening plan is complete" in str(b.get("text", "")) for b in event.get("content", []))
        for event in parsed_backfilled
    )

    logged_events = _query_all(
        db_path,
        "SELECT seq, entry_type FROM agent_session_event_log WHERE session_id = ? ORDER BY seq",
        ("sdk-v040-logged",),
    )
    assert [(int(r["seq"]), str(r["entry_type"])) for r in logged_events] == [(0, "user"), (1, "assistant")]

    api_call_rows = _query_all(
        db_path,
        "SELECT provider, call_type, billing_mode, api_equivalent_cost FROM api_calls ORDER BY id",
    )
    assert [(r["provider"], r["call_type"], r["billing_mode"], r["api_equivalent_cost"]) for r in api_call_rows] == [
        ("agent-1", "agent_turn", "metered", None),
        ("agent-5", "agent_turn", "metered", None),
        ("ark-agent-plan", "storyboard_image", "metered", None),
        ("gemini", "storyboard_image", "metered", None),
    ]

    assert "ix_mcp_server_user_scope" in _index_names(db_path, "mcp_servers")
    assert "ix_agent_memory_search_docs_scope" in _index_names(db_path, "agent_memory_search_docs")

    provider_rows = _query_all(
        db_path,
        "SELECT id, provider, name, billing_mode, is_active FROM provider_credential ORDER BY id",
    )
    assert [(r["id"], r["provider"], r["billing_mode"], bool(r["is_active"])) for r in provider_rows] == [
        (1, "ark-agent-plan", "subscription", True),
        (2, "gemini", "metered", True),
        (3, "volcengine", "metered", True),
    ]
    assert {"ix_provider_credential_provider", "uq_provider_credential_one_active"} <= _index_names(
        db_path, "provider_credential"
    )

    custom_rows = _query_all(db_path, "SELECT id, display_name, billing_mode FROM custom_provider ORDER BY id")
    assert [(r["id"], r["display_name"], r["billing_mode"]) for r in custom_rows] == [
        (1, "Fixture OpenAI Relay", "metered")
    ]

    conn = sqlite3.connect(db_path)
    try:
        seq_map = dict(conn.execute("SELECT name, seq FROM sqlite_sequence").fetchall())
        assert seq_map["agent_connections"] >= 5
        assert seq_map["provider_credential"] >= 7

        cursor = conn.execute(
            "INSERT INTO agent_connections (user_id, display_name, created_at, updated_at) "
            "VALUES ('default', 'Post Upgrade Probe', '2026-12-08T00:00:00+00:00', '2026-12-08T00:00:00+00:00')"
        )
        assert cursor.lastrowid is not None
        assert cursor.lastrowid >= 6

        cursor = conn.execute(
            "INSERT INTO provider_credential (provider, name, is_active, created_at, updated_at) "
            "VALUES ('openai', 'Post Upgrade Probe', 0, '2026-12-08T00:00:00+00:00', '2026-12-08T00:00:00+00:00')"
        )
        assert cursor.lastrowid is not None
        assert cursor.lastrowid >= 8
        conn.rollback()
    finally:
        conn.close()


@pytest.mark.parametrize("entry_point", ["alembic_upgrade", "init_db"])
async def test_v040_golden_db_upgrades_to_current_head(tmp_path: Path, entry_point: str) -> None:
    db_path = _copy_golden_db(tmp_path / "arcreel.db")
    _assert_pre_upgrade_v040_state(db_path)

    url = f"sqlite+aiosqlite:///{db_path}"
    cfg = make_alembic_config()
    cfg.attributes["database_url"] = url
    expected_head = ScriptDirectory.from_config(cfg).get_current_head()
    assert expected_head is not None

    if entry_point == "alembic_upgrade":
        await asyncio.to_thread(command.upgrade, cfg, "head")
        await asyncio.to_thread(command.upgrade, cfg, "head")
    else:
        engine = create_async_engine(url, poolclass=NullPool)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            with bind_runtime_database(engine=engine, session_factory=sessions):
                await init_db()
                await init_db()
        finally:
            await engine.dispose()

    _assert_post_upgrade_contracts(db_path, expected_head)
