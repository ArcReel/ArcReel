"""High-value Seam 3: Dual-startpoint lossless Alembic upgrade (v0.40.0 f9c4e2a1b803 & recent 1.0 main e5f3b9a8c412)."""

import asyncio
import logging
import os
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

import pytest
import sqlalchemy as sa
from alembic.config import Config
from hypothesis import example, given
from hypothesis import strategies as st
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine
from sqlalchemy.pool import NullPool

from alembic import command
from tests.integration.lib.db.migrations.snapshot_cache import make_alembic_config
from tests.invariant_profiles import io_property_settings

_POSTGRES = os.environ.get("DATABASE_URL", "").startswith("postgresql")


@asynccontextmanager
async def _postgres_database_at(revision: str):
    admin = create_async_engine(os.environ["DATABASE_URL"], isolation_level="AUTOCOMMIT", poolclass=NullPool)
    name = f"unified_agent_{uuid.uuid4().hex}"
    async with admin.connect() as conn:
        await conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
    url = admin.url.set(database=name)
    cfg = make_alembic_config()
    cfg.attributes["database_url"] = url
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        await asyncio.to_thread(command.upgrade, cfg, revision)
        yield cfg, engine
    finally:
        await engine.dispose()
        async with admin.connect() as conn:
            await conn.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        await admin.dispose()


@asynccontextmanager
async def _database_at(revision: str, alembic_at: Callable[[str], tuple[Config, Path]]):
    if _POSTGRES:
        async with _postgres_database_at(revision) as database:
            yield database
        return
    cfg, path = await asyncio.to_thread(alembic_at, revision)
    engine = create_async_engine(sa.make_url(f"sqlite+aiosqlite:///{path}"), poolclass=NullPool)
    try:
        yield cfg, engine
    finally:
        await engine.dispose()


def _seed_v040_fixture(conn: sa.Connection) -> None:
    conn.execute(
        sa.text(
            "INSERT INTO provider_credential (id, provider, name, api_key, base_url, is_active, created_at, updated_at) "
            "VALUES (10, 'deepseek', 'Existing DS', 'sk-ds-dup', NULL, true, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        ),
    )
    conn.execute(
        sa.text(
            "INSERT INTO agent_anthropic_credentials "
            "(id, user_id, preset_id, display_name, base_url, api_key, model, is_active, multiplier, created_at, updated_at) VALUES "
            "(1, 'default', 'arcreel', 'ArcReel API', 'https://api.arc-reel.com', 'sk-arcreel', 'claude-sonnet-4-6', true, 0.5, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP), "
            "(2, 'default', 'deepseek', 'DeepSeek Agent', 'https://api.deepseek.com/anthropic', 'sk-ds-dup', 'deepseek-v4-pro', false, 1.0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP), "
            "(3, 'default', 'anthropic-official', 'Anthropic Official', 'https://api.anthropic.com', 'sk-ant-1', 'claude-opus-4-7', false, 1.0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP), "
            "(4, 'default', 'ark-agent-plan', 'Ark Agent Plan', 'https://ark.cn-beijing.volces.com/api/plan', 'sk-ark-plan', 'doubao-seed-evolving', false, 1.0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP), "
            "(5, 'other-user', 'deepseek', 'Other User DS', 'https://api.deepseek.com/anthropic', 'sk-other-secret', 'deepseek-v4-pro', false, 1.0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        ),
    )
    conn.execute(
        sa.text(
            "INSERT INTO agent_sessions (id, user_id, sdk_session_id, project_name, title, status, credential_id, model, created_at, updated_at) "
            "VALUES ('legacy-s1', 'default', 'sdk-legacy-1', 'demo', 'Legacy', 'idle', 1, 'claude-sonnet-4-6', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        ),
    )
    conn.execute(
        sa.text(
            "INSERT INTO api_calls (user_id, project_name, call_type, model, status, started_at, provider, purpose, session_id, created_at, updated_at) VALUES "
            "('default', 'demo', 'text', 'claude-sonnet-4-6', 'success', CURRENT_TIMESTAMP, 'agent-1', 'assistant_session', 'legacy-s1', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP), "
            "('default', 'demo', 'text', 'claude-sonnet-4-6', 'success', CURRENT_TIMESTAMP, 'anthropic', 'assistant_session', 'legacy-s1', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        ),
    )
    conn.execute(
        sa.text(
            "INSERT INTO system_setting (key, value, updated_at) VALUES "
            "('agent_default_credential_id', '1', CURRENT_TIMESTAMP), "
            "('anthropic_api_key', 'sk-old-legacy', CURRENT_TIMESTAMP)"
        ),
    )


async def test_upgrade_from_v040_f9c4e2a1b803_to_head(
    alembic_at: Callable[[str], tuple[Config, Path]], caplog: pytest.LogCaptureFixture
) -> None:
    async with _database_at("f9c4e2a1b803", alembic_at) as (cfg, engine):
        async with engine.begin() as ac:
            await ac.run_sync(_seed_v040_fixture)
        with caplog.at_level(logging.WARNING):
            await asyncio.to_thread(command.upgrade, cfg, "head")

        assert any("without cross-user merge" in rec.getMessage() for rec in caplog.records)

        def verify(conn: sa.Connection) -> None:
            all_keys = {r[0] for r in conn.execute(sa.text("SELECT api_key FROM provider_credential")).fetchall()} | {
                r[0] for r in conn.execute(sa.text("SELECT api_key FROM custom_provider")).fetchall()
            }
            assert "sk-other-secret" not in all_keys

            arcreel_cp = (
                conn.execute(
                    sa.text(
                        "SELECT id, display_name, base_url, api_key FROM custom_provider WHERE display_name = 'ArcReel API'"
                    )
                )
                .mappings()
                .one()
            )
            assert arcreel_cp["api_key"] == "sk-arcreel"
            cp_models = (
                conn.execute(
                    sa.text("SELECT model_id, endpoint FROM custom_provider_model WHERE provider_id = :pid"),
                    {"pid": arcreel_cp["id"]},
                )
                .mappings()
                .all()
            )
            assert [(m["model_id"], m["endpoint"]) for m in cp_models] == [("claude-sonnet-4-6", "anthropic-messages")]
            mult = conn.execute(
                sa.text("SELECT value FROM provider_config WHERE provider = :p AND key = 'price_multiplier'"),
                {"p": f"custom-{arcreel_cp['id']}"},
            ).scalar_one()
            assert float(mult) == pytest.approx(0.5)

            ds_rows = conn.execute(
                sa.text("SELECT id, is_active FROM provider_credential WHERE provider = 'deepseek'")
            ).fetchall()
            assert ds_rows == [(10, 1)]
            ant_cred = (
                conn.execute(
                    sa.text("SELECT api_key, billing_mode FROM provider_credential WHERE provider = 'anthropic'")
                )
                .mappings()
                .one()
            )
            assert ant_cred["api_key"] == "sk-ant-1"
            ark_cred = (
                conn.execute(
                    sa.text("SELECT api_key, billing_mode FROM provider_credential WHERE provider = 'ark-agent-plan'")
                )
                .mappings()
                .one()
            )
            assert ark_cred["api_key"] == "sk-ark-plan"
            assert ark_cred["billing_mode"] == "subscription"

            legacy_sess = (
                conn.execute(
                    sa.text("SELECT engine_kind, archived_readonly FROM agent_sessions WHERE id = 'legacy-s1'")
                )
                .mappings()
                .one()
            )
            assert legacy_sess["engine_kind"] == "legacy_sdk"
            assert bool(legacy_sess["archived_readonly"]) is True

            calls = (
                conn.execute(sa.text("SELECT provider, provider_display_name FROM api_calls ORDER BY id ASC"))
                .mappings()
                .all()
            )
            assert calls[0]["provider"] == "agent-1"
            assert calls[0]["provider_display_name"] == "ArcReel API"
            assert calls[1]["provider"] == "legacy-anthropic"

            settings = {
                str(row[0]): str(row[1])
                for row in conn.execute(sa.text("SELECT key, value FROM system_setting")).fetchall()
            }
            assert "anthropic_api_key" not in settings
            assert "agent_default_connection_id" not in settings
            assert settings["agent_default_source_kind"] == "provider"
            assert settings["agent_default_provider_id"] == f"custom-{arcreel_cp['id']}"

            new_id = conn.execute(
                sa.text(
                    "INSERT INTO agent_connections (user_id, engine_kind, auth_mode, billing_mode, display_name, is_active, created_at, updated_at) "
                    "VALUES ('default', 'claude_code', 'oauth', 'subscription', 'New OAuth', true, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) RETURNING id"
                ),
            ).scalar_one()
            assert int(new_id) > 5

        async with engine.begin() as ac:
            await ac.run_sync(verify)


@pytest.mark.uses_db
async def test_upgrade_from_recent_1_0_e5f3b9a8c412_to_head(
    alembic_at: Callable[[str], tuple[Config, Path]], caplog: pytest.LogCaptureFixture
) -> None:
    async with _database_at("e5f3b9a8c412", alembic_at) as (cfg, engine):

        def seed(conn: sa.Connection) -> None:
            conn.execute(
                sa.text(
                    "INSERT INTO agent_connections "
                    "(id, user_id, engine_kind, auth_mode, protocol, billing_mode, engine_override, preset_id, "
                    " display_name, base_url, api_key, model, is_active, multiplier, tier_bindings, cli_path, cli_args, created_at, updated_at) VALUES "
                    "(11, 'default', 'claude_code', 'api_key', 'anthropic', 'metered', false, 'anthropic-official', 'Agent API', NULL, 'sk-arc', NULL, true, 1.0, NULL, NULL, NULL, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP), "
                    "(12, 'default', 'codex', 'api_key', 'openai_responses', 'metered', false, '__custom__', 'Custom Resp', 'https://resp.example/v1', 'sk-resp', 'gpt-5.4', false, 1.5, '{\"model\": \"openai/gpt-5.4\"}', NULL, NULL, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP), "
                    "(13, 'default', 'claude_code', 'subscription', NULL, 'subscription', false, '__custom__', 'Claude OAuth', NULL, NULL, NULL, false, 1.0, NULL, NULL, NULL, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP), "
                    "(14, 'default', 'acp', 'subscription', NULL, 'subscription', false, 'antigravity', 'Antigravity', NULL, NULL, NULL, false, 1.0, NULL, NULL, NULL, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP), "
                    "(15, 'default', 'acp', 'subscription', NULL, 'metered', false, 'acp-custom', 'My Local ACP', NULL, NULL, NULL, false, 1.0, NULL, '/usr/local/bin/my-acp', '[\"--stdio\"]', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP), "
                    "(16, 'team-b', 'claude_code', 'api_key', 'anthropic', 'metered', false, 'anthropic-official', 'Team B Ant', 'https://api.anthropic.com', 'sk-team-b', 'claude-sonnet-4-6', false, 1.0, NULL, NULL, NULL, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
            )
            conn.execute(
                sa.text(
                    "INSERT INTO agent_sessions "
                    "(id, user_id, sdk_session_id, project_name, title, status, engine_kind, connection_id, model, archived_readonly, created_at, updated_at) VALUES "
                    "('native-claude', 'default', 'sdk-c1', 'demo', 'Native Claude', 'idle', 'claude_code', 11, NULL, false, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP), "
                    "('native-codex', 'default', 'sdk-x1', 'demo', 'Native Codex', 'idle', 'codex', 12, 'gpt-5.4', false, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP), "
                    "('legacy-ro', 'default', 'sdk-l1', 'demo', 'Legacy RO', 'idle', 'legacy_sdk', 11, NULL, true, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
            )
            conn.execute(
                sa.text(
                    "INSERT INTO api_calls (user_id, project_name, call_type, model, status, started_at, provider, purpose, session_id, created_at, updated_at) VALUES "
                    "('default', 'demo', 'text', 'gpt-5.4', 'success', CURRENT_TIMESTAMP, 'agent-12', 'assistant_session', 'native-codex', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP), "
                    "('default', 'demo', 'text', 'claude-sonnet-4-6', 'success', CURRENT_TIMESTAMP, 'anthropic', 'assistant_session', 'legacy-ro', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP), "
                    "('default', 'demo', 'text', 'legacy', 'success', CURRENT_TIMESTAMP, 'anthropic', NULL, NULL, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP), "
                    "('default', 'demo', 'text', 'pipeline', 'success', CURRENT_TIMESTAMP, 'anthropic', 'script_generation', NULL, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
            )
            conn.execute(
                sa.text(
                    "INSERT INTO system_setting (key, value, updated_at) VALUES ('agent_default_connection_id', '11', CURRENT_TIMESTAMP)"
                ),
            )

            conn.execute(
                sa.text(
                    "INSERT INTO system_setting (key, value, updated_at) VALUES "
                    "('anthropic_model', 'legacy-text', CURRENT_TIMESTAMP)"
                )
            )
            conn.execute(
                sa.text(
                    "INSERT INTO provider_credential "
                    "(provider, name, api_key, billing_mode, is_active, created_at, updated_at) VALUES "
                    "('anthropic', 'Pipeline', 'fixture-pipeline', 'metered', true, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                )
            )
            if conn.dialect.name == "postgresql":
                conn.execute(sa.text("SELECT setval(pg_get_serial_sequence('agent_connections', 'id'), 16)"))

        async with engine.begin() as ac:
            await ac.run_sync(seed)
        with caplog.at_level(logging.WARNING):
            await asyncio.to_thread(command.upgrade, cfg, "head")

        assert any("without cross-user merge" in rec.getMessage() for rec in caplog.records)

        def verify(conn: sa.Connection) -> None:
            remaining = (
                conn.execute(
                    sa.text("SELECT id, auth_mode, engine_kind, preset_id FROM agent_connections ORDER BY id ASC")
                )
                .mappings()
                .all()
            )
            assert [(r["id"], r["auth_mode"], r["engine_kind"]) for r in remaining] == [
                (13, "oauth", "claude_code"),
                (14, "oauth", "acp"),
                (15, "local_acp", "acp"),
            ]

            assert conn.scalar(sa.text("SELECT billing_mode FROM agent_connections WHERE id = 15")) == "metered"
            cols = {col["name"] for col in sa.inspect(conn).get_columns("agent_connections")}
            assert not ({"protocol", "api_key", "base_url", "tier_bindings", "haiku_model", "multiplier"} & cols)

            s_claude = (
                conn.execute(
                    sa.text(
                        "SELECT source_kind, provider_id, credential_type, wire_protocol, state_namespace, connection_id FROM agent_sessions WHERE id = 'native-claude'"
                    )
                )
                .mappings()
                .one()
            )
            assert s_claude["source_kind"] == "provider"
            assert s_claude["credential_type"] == "custom"
            assert s_claude["wire_protocol"] == "anthropic"
            assert (
                conn.scalar(sa.text("SELECT value FROM system_setting WHERE key = 'agent_default_provider_id'"))
                == s_claude["provider_id"]
            )
            assert (
                conn.scalar(
                    sa.text("SELECT model_id FROM custom_provider_model WHERE provider_id = :pid"),
                    {"pid": int(s_claude["provider_id"].split("-")[1])},
                )
                == "legacy-text"
            )
            assert s_claude["state_namespace"] == "11"
            assert s_claude["connection_id"] is None

            s_codex = (
                conn.execute(
                    sa.text(
                        "SELECT source_kind, provider_id, credential_type, wire_protocol, state_namespace, connection_id FROM agent_sessions WHERE id = 'native-codex'"
                    )
                )
                .mappings()
                .one()
            )
            assert s_codex["source_kind"] == "provider"
            assert s_codex["wire_protocol"] == "openai_responses"
            assert s_codex["state_namespace"] == "12"
            assert s_codex["connection_id"] is None

            s_legacy = (
                conn.execute(
                    sa.text("SELECT engine_kind, archived_readonly FROM agent_sessions WHERE id = 'legacy-ro'")
                )
                .mappings()
                .one()
            )
            assert s_legacy["engine_kind"] == "legacy_sdk"
            assert bool(s_legacy["archived_readonly"]) is True

            calls = (
                conn.execute(sa.text("SELECT provider, provider_display_name FROM api_calls ORDER BY id ASC"))
                .mappings()
                .all()
            )
            assert calls[0]["provider"] == "agent-12"
            assert calls[0]["provider_display_name"] == "Custom Resp"
            assert calls[1]["provider"] == "legacy-anthropic"

            assert [call["provider"] for call in calls[2:]] == ["legacy-anthropic", "anthropic"]
            new_id = conn.execute(
                sa.text(
                    "INSERT INTO agent_connections (user_id, engine_kind, auth_mode, billing_mode, display_name, is_active, created_at, updated_at) "
                    "VALUES ('default', 'codex', 'oauth', 'subscription', 'After Upgrade', true, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) RETURNING id"
                ),
            ).scalar_one()
            assert int(new_id) > 16
            conn.execute(
                sa.text(
                    "INSERT INTO agent_sessions (id, sdk_session_id, user_id, project_name, engine_kind, source_kind, "
                    "provider_id, credential_type, credential_id, wire_protocol, state_namespace, created_at, updated_at) "
                    "VALUES ('deleted', 'sdk-deleted', 'default', 'demo', 'claude_code', 'provider', 'anthropic', "
                    "'builtin', 999, 'anthropic', '100', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                )
            )

        async with engine.begin() as ac:
            await ac.run_sync(verify)
        await asyncio.to_thread(command.downgrade, cfg, "e5f3b9a8c412")
        async with engine.begin() as ac:
            restored = (
                await ac.execute(
                    sa.text(
                        "SELECT s.connection_id, c.api_key, c.model FROM agent_sessions s "
                        "JOIN agent_connections c ON c.id = s.connection_id "
                        "WHERE s.engine_kind != 'legacy_sdk' ORDER BY c.id"
                    )
                )
            ).all()
            assert restored == [(11, "sk-arc", "legacy-text"), (12, "sk-resp", "gpt-5.4")]
            assert await ac.scalar(sa.text("SELECT connection_id FROM agent_sessions WHERE id = 'deleted'")) == 100
            next_id = await ac.scalar(
                sa.text(
                    "INSERT INTO agent_connections (user_id, display_name, created_at, updated_at) "
                    "VALUES ('default', 'After rollback', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) RETURNING id"
                )
            )
            assert next_id > 100
            assert (
                await ac.scalar(sa.text("SELECT value FROM system_setting WHERE key = 'agent_default_connection_id'"))
                == "11"
            )

        await asyncio.to_thread(command.upgrade, cfg, "head")


# Every application timestamp column at e5f3b9a8c412, read back from a fresh PostgreSQL database.
_E5F3_UTC_COLUMN_COUNT = 89
# Ambiguous in America/New_York, so an implicit cast through the session time zone loses the instant.
_DST_FALLBACK_UTC_WALL_TIME = datetime(2020, 11, 1, 1, 30, 0, 123456)


async def _column_shapes(
    conn: AsyncConnection, columns: list[tuple[str, str]]
) -> list[tuple[str, str, str, str, bool]]:
    rows = await conn.exec_driver_sql(
        "SELECT table_name, column_name, data_type, is_nullable, column_default IS NOT NULL AS has_default "
        "FROM information_schema.columns WHERE table_schema = current_schema()"
    )
    shapes = {
        (row["table_name"], row["column_name"]): (
            row["table_name"],
            row["column_name"],
            row["data_type"],
            row["is_nullable"],
            row["has_default"],
        )
        for row in rows.mappings()
    }
    return [shapes[column] for column in columns]


class _LegacyUpgrade(NamedTuple):
    expected_shapes: list[tuple[str, str, str, str, bool]]
    upgraded_shapes: list[tuple[str, str, str, str, bool]]
    foreign_shapes: list[tuple[str, str, str, str, bool]]
    upgraded_values: list[datetime]
    foreign_values: list[datetime]
    price_multiplier: str


async def _upgrade_legacy_utc_timestamps(
    instant: datetime, zone: str, drifted_indexes: frozenset[int]
) -> _LegacyUpgrade:
    async with _postgres_database_at("e5f3b9a8c412") as (cfg, engine):
        async with engine.begin() as conn:
            candidates = [
                (row["table_name"], row["column_name"])
                for row in (
                    await conn.exec_driver_sql(
                        "SELECT table_name, column_name FROM information_schema.columns "
                        "WHERE table_schema = current_schema() AND data_type = 'timestamp with time zone' "
                        "ORDER BY table_name, column_name"
                    )
                ).mappings()
            ]
            assert len(candidates) == _E5F3_UTC_COLUMN_COUNT
            carriers = {("provider_config", "updated_at"), ("system_setting", "updated_at")}
            drifted = carriers | {candidates[index] for index in drifted_indexes}
            await conn.exec_driver_sql(
                "ALTER TABLE system_setting ALTER COLUMN updated_at SET DEFAULT CURRENT_TIMESTAMP"
            )
            expected_shapes = await _column_shapes(conn, candidates)
            for table, column in sorted(drifted):
                await conn.exec_driver_sql(
                    f'ALTER TABLE {table} ALTER COLUMN "{column}" TYPE timestamp USING "{column}" AT TIME ZONE \'UTC\''
                )
            # Alembic opens its own connection, so the database default decides how implicit casts read old values.
            await conn.exec_driver_sql(f"ALTER DATABASE \"{engine.url.database}\" SET timezone TO '{zone}'")
            await conn.exec_driver_sql("ALTER TABLE system_setting ADD COLUMN legacy_at timestamp")
            await conn.exec_driver_sql("CREATE TABLE unrelated (updated_at timestamp)")
            await conn.execute(
                sa.text(
                    "INSERT INTO system_setting (key, value, updated_at, legacy_at) "
                    "VALUES ('retained', 'setting', :instant, :instant)"
                ),
                {"instant": instant},
            )
            await conn.execute(
                sa.text(
                    "INSERT INTO provider_config (provider, key, value, is_secret, updated_at) "
                    "VALUES ('legacy', 'retained', 'config', false, :instant)"
                ),
                {"instant": instant},
            )
            await conn.execute(sa.text("INSERT INTO unrelated (updated_at) VALUES (:instant)"), {"instant": instant})
            await conn.exec_driver_sql(
                "INSERT INTO agent_connections (user_id, display_name, api_key, is_active, multiplier, created_at, updated_at) "
                "VALUES ('default', 'Legacy', 'fixture-token', true, 1.5, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )

        await asyncio.to_thread(command.upgrade, cfg, "head")
        async with engine.connect() as conn:
            observed = _LegacyUpgrade(
                expected_shapes=expected_shapes,
                upgraded_shapes=await _column_shapes(conn, candidates),
                foreign_shapes=await _column_shapes(
                    conn, [("system_setting", "legacy_at"), ("unrelated", "updated_at")]
                ),
                upgraded_values=[
                    (await conn.exec_driver_sql(f"SELECT updated_at FROM {table} WHERE key = 'retained'")).scalar_one()
                    for table in ("system_setting", "provider_config")
                ],
                foreign_values=[
                    (
                        await conn.exec_driver_sql("SELECT legacy_at FROM system_setting WHERE key = 'retained'")
                    ).scalar_one(),
                    (await conn.exec_driver_sql("SELECT updated_at FROM unrelated")).scalar_one(),
                ],
                price_multiplier=(
                    await conn.exec_driver_sql(
                        "SELECT p.value FROM provider_config p JOIN system_setting s ON p.provider = s.value "
                        "WHERE s.key = 'agent_default_provider_id' AND p.key = 'price_multiplier'"
                    )
                ).scalar_one(),
            )

        await asyncio.to_thread(command.downgrade, cfg, "e5f3b9a8c412")
        await asyncio.to_thread(command.upgrade, cfg, "head")
        return observed


# Not marked invariant: the Nightly suite has no PostgreSQL and rejects skipped registrations.
@pytest.mark.uses_db
@pytest.mark.skipif(not _POSTGRES, reason="PostgreSQL timestamp DDL")
@io_property_settings()
@given(
    instant=st.datetimes(min_value=datetime(1900, 1, 1), max_value=datetime(2199, 12, 31)),
    zone=st.sampled_from(("UTC", "America/New_York", "Asia/Shanghai", "Pacific/Chatham")),
    drifted_indexes=st.frozensets(st.integers(min_value=0, max_value=_E5F3_UTC_COLUMN_COUNT - 1)),
)
@example(instant=_DST_FALLBACK_UTC_WALL_TIME, zone="America/New_York", drifted_indexes=frozenset())
@example(
    instant=_DST_FALLBACK_UTC_WALL_TIME,
    zone="America/New_York",
    drifted_indexes=frozenset(range(_E5F3_UTC_COLUMN_COUNT)),
)
def test_upgrade_reads_legacy_postgres_timestamps_as_utc(
    instant: datetime, zone: str, drifted_indexes: frozenset[int]
) -> None:
    observed = asyncio.run(_upgrade_legacy_utc_timestamps(instant, zone, drifted_indexes))

    assert observed.upgraded_shapes == observed.expected_shapes
    assert observed.foreign_shapes == [
        ("system_setting", "legacy_at", "timestamp without time zone", "YES", False),
        ("unrelated", "updated_at", "timestamp without time zone", "YES", False),
    ]
    assert observed.upgraded_values == [instant.replace(tzinfo=UTC)] * 2
    assert observed.foreign_values == [instant] * 2
    assert observed.price_multiplier == "1.5"


def test_credential_migration_failure_hides_bound_parameters(alembic_at):
    cfg, path = alembic_at("e5f3b9a8c412")
    engine = sa.create_engine(f"sqlite:///{path}")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO agent_connections (user_id, display_name, api_key, is_active, created_at, updated_at) "
                "VALUES ('default', 'Fixture', 'fixture-key-redaction', true, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            sa.text(
                "CREATE TRIGGER refuse_credential BEFORE INSERT ON custom_provider BEGIN SELECT RAISE(ABORT, 'refused'); END"
            )
        )
    engine.dispose()
    with pytest.raises(sa.exc.IntegrityError, match="refused") as error:
        command.upgrade(cfg, "head")
    assert "fixture-key-redaction" not in str(error.value)
    assert "parameters hidden" in str(error.value)

    engine = sa.create_engine(f"sqlite:///{path}")
    with engine.begin() as conn:
        cols = {c["name"] for c in sa.inspect(conn).get_columns("agent_sessions")}
        assert "source_kind" not in cols
        conn.execute(sa.text("DROP TRIGGER refuse_credential"))
    engine.dispose()

    command.upgrade(cfg, "head")
    engine = sa.create_engine(f"sqlite:///{path}")
    with engine.begin() as conn:
        cols = {c["name"] for c in sa.inspect(conn).get_columns("agent_sessions")}
        assert "source_kind" in cols
        assert conn.execute(sa.text("SELECT display_name FROM custom_provider")).one() == ("Fixture",)
    engine.dispose()


def test_migration_preserves_saved_default_model_dangling_default_and_builtin_multiplier_conflict(alembic_at):
    cfg, path = alembic_at("e5f3b9a8c412")
    engine = sa.create_engine(f"sqlite:///{path}")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO provider_credential (provider, name, api_key, is_active, created_at, updated_at) "
                "VALUES ('anthropic', 'Unified Ant', 'sk-shared', true, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO provider_config (provider, key, value, is_secret, updated_at) "
                "VALUES ('anthropic', 'price_multiplier', '2.0', false, CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO agent_connections "
                "(id, user_id, auth_mode, preset_id, display_name, api_key, model, multiplier, is_active, created_at, updated_at) VALUES "
                "(10, 'default', 'api_key', 'anthropic-official', 'Legacy Ant 1x', 'sk-shared', 'relay-a', 1.0, true, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),"
                "(11, 'default', 'oauth', '__custom__', 'Inactive OAuth', '', NULL, 1.0, false, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO system_setting (key, value, updated_at) VALUES "
                "('agent_default_connection_id', '999', CURRENT_TIMESTAMP),"
                "('agent_default_model', 'relay-b', CURRENT_TIMESTAMP)"
            )
        )
    engine.dispose()

    command.upgrade(cfg, "head")
    engine = sa.create_engine(f"sqlite:///{path}")
    with engine.begin() as conn:
        assert (
            conn.scalar(
                sa.text("SELECT value FROM provider_config WHERE provider = 'anthropic' AND key = 'price_multiplier'")
            )
            == "2.0"
        )
        cp_id = conn.scalar(sa.text("SELECT id FROM custom_provider WHERE display_name = 'Legacy Ant 1x'"))
        assert cp_id is not None
        models = {
            row[0]
            for row in conn.execute(
                sa.text("SELECT model_id FROM custom_provider_model WHERE provider_id = :pid"),
                {"pid": cp_id},
            ).fetchall()
        }
        assert {"relay-a", "relay-b"}.issubset(models)
        assert (
            conn.scalar(
                sa.text("SELECT value FROM provider_config WHERE provider = :p AND key = 'price_multiplier'"),
                {"p": f"custom-{cp_id}"},
            )
            is None
        )
        assert (
            conn.scalar(sa.text("SELECT value FROM system_setting WHERE key = 'agent_default_provider_id'"))
            == f"custom-{cp_id}"
        )
        assert conn.scalar(sa.text("SELECT value FROM system_setting WHERE key = 'agent_default_model'")) == "relay-b"
    engine.dispose()


async def test_empty_upgrade_can_downgrade_to_base(alembic_at):
    async with _database_at("e5f3b9a8c412", alembic_at) as (cfg, engine):
        await asyncio.to_thread(command.upgrade, cfg, "head")
        await asyncio.to_thread(command.downgrade, cfg, "base")
        async with engine.connect() as conn:
            assert not await conn.run_sync(lambda sync_conn: sa.inspect(sync_conn).has_table("agent_sessions"))


def test_default_connection_claims_inactive_matching_credential_before_active_connection(alembic_at):
    cfg, path = alembic_at("e5f3b9a8c412")
    engine = sa.create_engine(f"sqlite:///{path}")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO provider_credential (provider, name, api_key, is_active, created_at, updated_at) "
                "VALUES ('anthropic', 'Saved', 'fixture-default', false, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO agent_connections (id, user_id, preset_id, display_name, api_key, is_active, created_at, updated_at) VALUES "
                "(1, 'default', 'anthropic-official', 'Active', 'fixture-active', true, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),"
                "(2, 'default', 'anthropic-official', 'Default', 'fixture-default', false, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO system_setting (key, value, updated_at) VALUES "
                "('agent_default_connection_id', '2', CURRENT_TIMESTAMP)"
            )
        )
    command.upgrade(cfg, "head")
    with engine.begin() as conn:
        assert conn.execute(sa.text("SELECT name, api_key, is_active FROM provider_credential")).one() == (
            "Saved",
            "fixture-default",
            True,
        )
        assert conn.execute(sa.text("SELECT display_name, api_key FROM custom_provider")).one() == (
            "Active",
            "fixture-active",
        )
        assert (
            conn.scalar(sa.text("SELECT value FROM system_setting WHERE key = 'agent_default_provider_id'"))
            == "anthropic"
        )
    engine.dispose()
