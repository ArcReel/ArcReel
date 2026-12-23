"""High-value Seam 3: Dual-startpoint lossless Alembic upgrade (v0.40.0 f9c4e2a1b803 & recent 1.0 main e5f3b9a8c412)."""

import asyncio
import logging
import os
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from alembic import command
from tests.integration.lib.db.migrations.snapshot_cache import make_alembic_config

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


async def test_direct_model_choices_migration_preserves_default(alembic_at, migration_revisions):
    revision, parent = migration_revisions("*_agent_connection_models.py")
    async with _database_at(parent, alembic_at) as (cfg, engine):
        async with engine.begin() as conn:
            await conn.execute(
                sa.text(
                    "INSERT INTO agent_connections (user_id, display_name, model, is_active, created_at, updated_at) "
                    "VALUES ('default', 'OAuth', 'sonnet', true, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                )
            )
        await asyncio.to_thread(command.upgrade, cfg, revision)
        async with engine.begin() as conn:
            row = (await conn.execute(sa.text("SELECT model, models FROM agent_connections"))).one()
            assert tuple(row) == ("sonnet", None)
            await conn.execute(
                sa.text("UPDATE agent_connections SET models = :choices").bindparams(
                    sa.bindparam("choices", ["sonnet", "opus"], type_=sa.JSON())
                )
            )
        await asyncio.to_thread(command.downgrade, cfg, parent)
        async with engine.begin() as conn:
            assert await conn.scalar(sa.text("SELECT model FROM agent_connections")) == "sonnet"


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
            assert "agent_default_source_kind" not in settings
            assert (
                conn.scalar(sa.text("SELECT provider_id FROM agents WHERE is_default")) == f"custom-{arcreel_cp['id']}"
            )

            new_id = conn.execute(
                sa.text(
                    "INSERT INTO agents (user_id, engine_kind, source_kind, billing_mode, display_name, is_default, created_at, updated_at) "
                    "VALUES ('default', 'claude_code', 'oauth', 'subscription', 'New OAuth', false, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) RETURNING id"
                ),
            ).scalar_one()
            assert int(new_id) > 5

        async with engine.begin() as ac:
            await ac.run_sync(verify)


# Every application timestamp column at e5f3b9a8c412, read back from a fresh PostgreSQL database.
# Ambiguous in America/New_York, so an implicit cast through the session time zone loses the instant.
# Not marked invariant: the Nightly suite has no PostgreSQL and rejects skipped registrations.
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
        assert conn.scalar(sa.text("SELECT provider_id FROM agents WHERE is_default")) == f"custom-{cp_id}"
        assert conn.scalar(sa.text("SELECT value FROM system_setting WHERE key='agent_default_model'")) == "relay-b"
    engine.dispose()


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
        assert conn.scalar(sa.text("SELECT provider_id FROM agents WHERE is_default")) == "anthropic"
    engine.dispose()


async def test_agent_identity_and_pinned_sessions_round_trip(alembic_at, migration_revisions):
    import json

    revision, parent = migration_revisions("*_unified_agents.py")
    async with _database_at(parent, alembic_at) as (cfg, engine):
        async with engine.begin() as conn:
            await conn.execute(
                sa.text(
                    "INSERT INTO agent_connections(id,user_id,display_name,is_active,created_at,updated_at) VALUES (17,'default','Login',true,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
                )
            )
            await conn.execute(
                sa.text(
                    "INSERT INTO provider_credential(id,provider,name,api_key,is_active,created_at,updated_at) VALUES (45,'anthropic','API','fixture',true,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
                )
            )
            await conn.execute(
                sa.text(
                    "INSERT INTO agent_sessions(id,user_id,sdk_session_id,project_name,source_kind,connection_id,provider_id,credential_id,state_namespace,created_at,updated_at) VALUES ('a','default','a','demo','direct',17,NULL,NULL,NULL,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP),('b','default','b','demo','provider',NULL,'anthropic',42,'cred-b42',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
                )
            )
            await conn.execute(
                sa.text(
                    "INSERT INTO api_calls(user_id,project_name,call_type,model,status,started_at,provider,created_at,updated_at) VALUES ('default','demo','text','test','success',CURRENT_TIMESTAMP,'agent-93',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
                )
            )
            data = json.loads(await asyncio.to_thread((Path("tests/fixtures/catalog.json")).read_bytes))
            data["dataset_version"] = "2099-01-01T00:00:00Z"
            models = data["builtin_providers"]["anthropic"]["models"]
            models.append({**models[0], "api_model_name": "synced-only"})
            await conn.execute(
                sa.text(
                    "INSERT INTO catalog_official_sync(id,catalog,created_at,updated_at) "
                    "VALUES (1,:catalog,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
                ),
                {"catalog": json.dumps(data).encode()},
            )
            favorites = ["direct:17", "provider:anthropic:foo:bar"]
            await conn.execute(
                sa.text("INSERT INTO system_setting(key,value,updated_at) VALUES (:key,:val,CURRENT_TIMESTAMP)"),
                [
                    {"key": k, "val": v}
                    for k, v in {
                        "agent_default_source_kind": "provider",
                        "agent_default_provider_id": "anthropic",
                        "agent_default_model": "synced-only",
                        "agent_default_connection_id": "17",
                        "agent_default_permission_mode": "auto",
                        "agent_model_favorites": json.dumps({"favorites": favorites}),
                    }.items()
                ],
            )
        await asyncio.to_thread(command.upgrade, cfg, revision)
        query = sa.text("SELECT value FROM system_setting WHERE key='agent_model_favorites'")
        async with engine.begin() as conn:
            aid = await conn.scalar(sa.text("SELECT id FROM agents WHERE is_default AND provider_id='anthropic'"))
            assert aid > 93
            assert await conn.scalar(sa.text("SELECT model FROM agents WHERE is_default")) == "synced-only"
            assert (
                await conn.execute(
                    sa.text("SELECT agent_id,credential_id,state_namespace FROM agent_sessions ORDER BY id")
                )
            ).all() == [(17, None, None), (aid, 42, "cred-b42")]
            assert json.loads(await conn.scalar(query))["favorites"] == ["agent:17", f"agent:{aid}:foo:bar"]
            assert (
                await conn.scalar(sa.text("SELECT value FROM system_setting WHERE key='agent_default_permission_mode'"))
                == "auto"
            )
        await asyncio.to_thread(command.downgrade, cfg, parent)
        async with engine.begin() as conn:
            assert json.loads(await conn.scalar(query))["favorites"] == favorites
            assert (await conn.execute(sa.text("SELECT connection_id FROM agent_sessions ORDER BY id"))).all() == [
                (17,),
                (None,),
            ]
            assert (
                await conn.scalar(sa.text("SELECT value FROM system_setting WHERE key='agent_default_provider_id'"))
                == "anthropic"
            )
            assert (
                await conn.scalar(
                    sa.text(
                        "INSERT INTO agent_connections(user_id,display_name,created_at,updated_at) VALUES ('default','New',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP) RETURNING id"
                    )
                )
                > aid
            )


async def test_disabled_favorite_keeps_agent_without_becoming_default(alembic_at, migration_revisions):
    import json

    revision, parent = migration_revisions("*_unified_agents.py")
    async with _database_at(parent, alembic_at) as (cfg, engine):
        async with engine.begin() as conn:
            await conn.execute(
                sa.text(
                    "INSERT INTO custom_provider(id,display_name,discovery_format,base_url,api_key,created_at,updated_at) "
                    "VALUES(9,'Relay','openai','https://example.invalid','fixture',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
                )
            )
            await conn.execute(
                sa.text(
                    "INSERT INTO custom_provider_model(provider_id,model_id,display_name,endpoint,is_enabled,is_default,created_at,updated_at) "
                    "VALUES(9,'paused','Paused','openai-chat',false,false,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
                )
            )
            await conn.execute(
                sa.text(
                    "INSERT INTO system_setting(key,value,updated_at) VALUES ('agent_model_favorites',:value,CURRENT_TIMESTAMP)"
                ),
                {"value": json.dumps({"favorites": ["provider:custom-9:paused"]})},
            )
        await asyncio.to_thread(command.upgrade, cfg, revision)
        async with engine.begin() as conn:
            aid = await conn.scalar(sa.text("SELECT id FROM agents WHERE provider_id='custom-9' AND NOT is_default"))
            assert aid is not None
            saved = await conn.scalar(sa.text("SELECT value FROM system_setting WHERE key='agent_model_favorites'"))
            assert json.loads(saved)["favorites"] == [f"agent:{aid}:paused"]


async def test_formal_holders_upgrade_and_downgrade(alembic_at, migration_revisions):
    revision, parent = migration_revisions("*_materials.py")
    expected = {
        "demo": ("project", "demo"),
        "demo#deleted-20261002T034309Z": ("deleted_project", "demo#deleted-20261002T034309Z"),
        "asset-library:demo": ("asset_library", "demo"),
        "task:demo": ("task", "demo"),
        "ingest:1": ("task", "ingest:1"),
        "trial_run:demo": ("task", "trial_run:demo"),
    }
    async with _database_at(parent, alembic_at) as (cfg, engine):
        async with engine.begin() as conn:
            await conn.execute(
                sa.text(
                    "INSERT INTO object_storage_formal_object_ref(object_id,project_name,state,created_at,updated_at) VALUES(1,:name,'active',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
                ),
                [{"name": key} for key in expected],
            )
        await asyncio.to_thread(command.upgrade, cfg, revision)
        async with engine.begin() as conn:
            rows = await conn.execute(
                sa.text("SELECT holder_kind,holder_id FROM object_storage_formal_object_ref ORDER BY id")
            )
            assert list(rows) == list(expected.values())
            assert await conn.scalar(sa.text("SELECT count(*) FROM global_materials")) == 0
        await asyncio.to_thread(command.downgrade, cfg, parent)
        async with engine.begin() as conn:
            assert list(
                await conn.scalars(sa.text("SELECT project_name FROM object_storage_formal_object_ref ORDER BY id"))
            ) == list(expected)
            assert not await conn.run_sync(lambda sync: sa.inspect(sync).has_table("global_materials"))


async def test_agent_session_defaults_round_trip(alembic_at, migration_revisions):
    revision, parent = migration_revisions("*_decouple_agent_session_defaults.py")
    preferences = sa.text(
        "SELECT key, value FROM system_setting WHERE key IN ('agent_default_model', 'agent_default_reasoning_effort')"
    )
    async with _database_at(parent, alembic_at) as (cfg, engine):
        async with engine.begin() as conn:
            await conn.execute(
                sa.text(
                    "INSERT INTO agents(user_id,display_name,is_default,model,reasoning_effort,created_at,updated_at) "
                    "VALUES ('default','Other',false,'unused','low',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP),"
                    "('default','Login',true,' custom ','high',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP),"
                    "('another','Login',true,'private','max',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
                )
            )
            await conn.execute(
                sa.text(
                    "INSERT INTO system_setting(key,value,updated_at) VALUES ('agent_default_model','stale',CURRENT_TIMESTAMP)"
                )
            )
        await asyncio.to_thread(command.upgrade, cfg, revision)
        async with engine.begin() as conn:
            columns = await conn.run_sync(lambda sync: sa.inspect(sync).get_columns("agents"))
            assert {"model", "reasoning_effort"}.isdisjoint(c["name"] for c in columns)
            assert dict((await conn.execute(preferences)).all()) == {
                "agent_default_model": "custom",
                "agent_default_reasoning_effort": "high",
            }
            await conn.execute(sa.text("UPDATE system_setting SET value='new' WHERE key='agent_default_model'"))
        await asyncio.to_thread(command.downgrade, cfg, parent)
        async with engine.begin() as conn:
            assert not (await conn.execute(preferences)).all()
            rows = await conn.execute(sa.text("SELECT model, reasoning_effort FROM agents ORDER BY id"))
            assert rows.all() == [(None, None), ("new", "high"), (None, None)]
