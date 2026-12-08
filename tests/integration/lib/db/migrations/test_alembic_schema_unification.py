"""End-to-end SQLite & PostgreSQL migration tests for 1.0.0 schema unification (a9b4e7c2d615)."""

import asyncio
import json
import os
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import make_url, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from lib.db.base import as_utc
from lib.db.models import (
    AgentMemorySearchDoc,
    ApiCall,
    Asset,
    CustomProvider,
    CustomProviderModel,
    ExternalImageLease,
    MarketSource,
    ProviderCredential,
)
from lib.db.repositories.session_repo import SessionRepository
from lib.db.repositories.task_repo import TaskRepository
from lib.db.repositories.usage_repo import UsageRepository
from lib.db.repositories.wakeup_delivery_repo import WakeupDeliveryRepository
from lib.script.reference_video.execution_checkpoint import VideoResumeState, classify_video_resume_state
from tests.integration.lib.db.migrations.schema_parity import assert_strict_orm_parity

pytestmark = pytest.mark.uses_db

_PROJECT_ROOT = Path(__file__).resolve().parents[5]
_PRE_UNIFICATION_REV = "f6a4c2d9e523"
_UNIFICATION_REV = "a9b4e7c2d615"


@dataclass(frozen=True)
class _IsolatedDb:
    url: str
    engine: AsyncEngine
    postgres: bool


@pytest.fixture
async def isolated_db(tmp_path: Path):
    """Per-test empty SQLite file DB, or fresh temporary PostgreSQL database when DATABASE_URL is PG."""
    configured = os.environ.get("DATABASE_URL", "").strip()
    admin: AsyncEngine | None = None
    db_name = f"schema_unify_{uuid.uuid4().hex[:12]}"
    if configured.startswith("postgresql+asyncpg://"):
        admin = create_async_engine(configured, isolation_level="AUTOCOMMIT", poolclass=NullPool)
        async with admin.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        url = make_url(configured).set(database=db_name).render_as_string(hide_password=False)
    else:
        url = f"sqlite+aiosqlite:///{tmp_path / 'schema_unify.db'}"

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        yield _IsolatedDb(url=url, engine=engine, postgres=admin is not None)
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.connect() as conn:
                await conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
            await admin.dispose()


def _run_alembic(database_url: str, *args: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = database_url
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
        cwd=_PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (
        f"alembic {' '.join(args)} failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )


async def test_upgrade_from_f6a4c2d9e523_converts_json_lease_and_unbounded_strings_losslessly(
    isolated_db: _IsolatedDb,
) -> None:
    """Upgrading from f6a4c2d9e523 preserves valid data, sanitizes edge-case JSON, converts worker_lease, and lifts VARCHAR(N) caps."""
    await isolated_db.engine.dispose()
    await asyncio.to_thread(_run_alembic, isolated_db.url, "upgrade", _PRE_UNIFICATION_REV)

    now = datetime.now(UTC).replace(microsecond=0)
    expired_dt = now - timedelta(minutes=10)
    active_dt = now + timedelta(minutes=10)

    async with isolated_db.engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO worker_lease (name, owner_id, lease_until, updated_at) "
                "VALUES (:name, :owner, :until, :now)"
            ),
            [
                {"name": "expired-lane", "owner": "old-worker", "until": expired_dt.timestamp(), "now": now},
                {"name": "active-lane", "owner": "live-worker", "until": active_dt.timestamp(), "now": now},
            ],
        )
        await conn.execute(
            text(
                "INSERT INTO batches (batch_id, project_name, operation, requested_json, blocked_json, "
                "source, submission_state, created_at, user_id) "
                "VALUES (:bid, :proj, :op, :req, :blk, 'webui', 'submitted', :now, 'default')"
            ),
            [
                {
                    "bid": "batch-valid",
                    "proj": "demo",
                    "op": "storyboard",
                    "req": '{"requested": [{"unit_id": "E1S01"}]}',
                    "blk": '[{"item": {"unit_id": "E1S02"}}]',
                    "now": now,
                },
                {
                    "bid": "batch-dirty",
                    "proj": "demo",
                    "op": "storyboard",
                    "req": "   ",
                    "blk": "{not-valid-json",
                    "now": now,
                },
            ],
        )
        await conn.execute(
            text(
                "INSERT INTO tasks (task_id, batch_id, project_name, task_type, media_type, resource_id, "
                "payload_json, status, result_json, execution_checkpoint_json, source, queued_at, updated_at, user_id) "
                "VALUES (:tid, :bid, 'demo', :ttype, :mtype, :rid, :payload, :status, :result, :cp, 'webui', :now, :now, 'default')"
            ),
            [
                {
                    "tid": "task-valid",
                    "bid": "batch-valid",
                    "ttype": "video",
                    "mtype": "video",
                    "rid": "E1S01",
                    "payload": '{"episode": 2, "prompt": "sunset"}',
                    "status": "succeeded",
                    "result": '{"output_path": "videos/scene_E1S01.mp4"}',
                    "cp": '{"kind": "storyboard_video_submission", "schema_version": 6}',
                    "now": now,
                },
                {
                    "tid": "task-edge",
                    "bid": None,
                    "ttype": "video",
                    "mtype": "video",
                    "rid": "E1S02",
                    "payload": "{broken-payload",
                    "status": "running",
                    "result": "   ",
                    "cp": "{broken-checkpoint",
                    "now": now,
                },
            ],
        )
        await conn.execute(text("UPDATE tasks SET provider_job_id = 'job-edge' WHERE task_id = 'task-edge'"))
        await conn.execute(
            text(
                "INSERT INTO agent_sessions (id, sdk_session_id, project_name, title, status, user_id, "
                "handoff_metadata_json, context_usage_json, created_at, updated_at) "
                "VALUES (:id, :sid, 'demo', 't', 'idle', 'default', :handoff, :ctx, :now, :now)"
            ),
            [
                {
                    "id": "s-valid",
                    "sid": "sdk-valid",
                    "handoff": '{"from_engine": "legacy_sdk"}',
                    "ctx": '{"input_tokens": 1200, "output_tokens": 300}',
                    "now": now,
                },
                {
                    "id": "s-dirty",
                    "sid": "sdk-dirty",
                    "handoff": "",
                    "ctx": "not-json",
                    "now": now,
                },
            ],
        )
        await conn.execute(
            text(
                "INSERT INTO agent_wakeup_deliveries (delivery_id, origin_session_id, project_name, source_kind, "
                "operation, status, terminal_payload_json, dispatch_attempt_count, created_at, updated_at, user_id) "
                "VALUES (:did, 'sdk-valid', 'demo', 'delegated_task', 'sub', 'dispatched', :payload, 1, :now, :now, 'default')"
            ),
            [
                {"did": "deliv-valid", "payload": '{"summary": "done", "ok": true}', "now": now},
                {"did": "deliv-dirty", "payload": "corrupt{", "now": now},
            ],
        )
        await conn.execute(
            text(
                "INSERT INTO api_calls (project_name, call_type, model, status, started_at, created_at, updated_at, "
                "user_id, billing_mode, billing_snapshot_json) "
                "VALUES ('demo', 'text', 'm1', 'success', :now, :now, :now, 'default', 'metered', :snap)"
            ),
            [
                {"snap": '{"provider_multiplier": 1.25, "model_multiplier": 0.5}', "now": now},
                {"snap": "  ", "now": now},
            ],
        )
        await conn.execute(
            text(
                "INSERT INTO agent_memory_search_docs (scope_kind, scope_key, filename, mtime_ns, size_bytes, "
                "content_sha256, title, description, wiki_links_json, body_text, search_blob, updated_at) "
                "VALUES (:sk, :key, :fn, 1, 10, 'abc', 'Title', '', :links, 'body', 'blob', :now)"
            ),
            [
                {"sk": "project", "key": "demo", "fn": "valid.md", "links": '["a.md", "b.md"]', "now": now},
                {"sk": "project", "key": "demo", "fn": "dirty.md", "links": "broken[", "now": now},
            ],
        )

    await isolated_db.engine.dispose()
    await asyncio.to_thread(_run_alembic, isolated_db.url, "upgrade", "head")
    await asyncio.to_thread(_run_alembic, isolated_db.url, "upgrade", "head")

    async with isolated_db.engine.connect() as conn:
        await conn.run_sync(assert_strict_orm_parity)
        if not isolated_db.postgres:
            fk_issues = (await conn.execute(text("PRAGMA foreign_key_check"))).all()
            assert fk_issues == []
            has_dedupe = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM sqlite_master "
                        "WHERE type = 'index' AND tbl_name = 'tasks' AND name = 'idx_tasks_dedupe_active'"
                    )
                )
            ).scalar_one_or_none()
            assert has_dedupe == 1

    sessions = async_sessionmaker(isolated_db.engine, expire_on_commit=False)
    async with sessions() as session:
        task_repo = TaskRepository(session)

        assert await task_repo.is_worker_online(name="expired-lane") is False
        assert await task_repo.is_worker_online(name="active-lane") is True
        active_lease = await task_repo.get_worker_lease(name="active-lane")
        assert active_lease is not None
        assert active_lease["owner_id"] == "live-worker"
        assert active_lease["is_online"] is True
        assert as_utc(datetime.fromisoformat(active_lease["lease_until"])) == active_dt
        assert await task_repo.acquire_or_renew_lease(name="expired-lane", owner_id="new-worker", ttl=60) is True
        assert await task_repo.acquire_or_renew_lease(name="active-lane", owner_id="intruder", ttl=60) is False

        valid_task = await task_repo.get("task-valid")
        assert valid_task is not None
        assert valid_task["payload"] == {"episode": 2, "prompt": "sunset"}
        assert valid_task["result"] == {"output_path": "videos/scene_E1S01.mp4"}
        assert valid_task["execution_checkpoint_json"] == {
            "kind": "storyboard_video_submission",
            "schema_version": 6,
        }

        edge_task = await task_repo.get("task-edge")
        assert edge_task is not None
        assert edge_task["payload"] == {}
        assert edge_task["result"] == {}
        assert edge_task["execution_checkpoint_json"] == "{broken-checkpoint"
        resume_state, checkpoint = classify_video_resume_state(edge_task)
        assert resume_state is VideoResumeState.IDENTITY_UNRECOVERABLE
        assert checkpoint is None

        valid_batch = await task_repo.get_batch(project_name="demo", batch_id="batch-valid")
        assert valid_batch is not None
        assert valid_batch["requested"] == {"requested": [{"unit_id": "E1S01"}]}
        assert valid_batch["blocked"] == [{"item": {"unit_id": "E1S02"}}]

        dirty_batch = await task_repo.get_batch(project_name="demo", batch_id="batch-dirty")
        assert dirty_batch is not None
        assert dirty_batch["requested"] == {}
        assert dirty_batch["blocked"] == []

        session_repo = SessionRepository(session)
        s_valid = await session_repo.get("sdk-valid")
        assert s_valid is not None
        assert s_valid["handoff_metadata_json"] == {"from_engine": "legacy_sdk"}
        assert s_valid["context_usage_json"] == {"input_tokens": 1200, "output_tokens": 300}
        s_dirty = await session_repo.get("sdk-dirty")
        assert s_dirty is not None
        assert s_dirty["handoff_metadata_json"] is None
        assert s_dirty["context_usage_json"] is None

        wakeup_repo = WakeupDeliveryRepository(session)
        d_valid = await wakeup_repo.get("deliv-valid")
        assert d_valid is not None
        assert d_valid.terminal_payload == {"summary": "done", "ok": True}
        d_dirty = await wakeup_repo.get("deliv-dirty")
        assert d_dirty is not None
        assert d_dirty.terminal_payload is None

        calls = list((await session.execute(select(ApiCall).order_by(ApiCall.id))).scalars().all())
        assert [c.billing_snapshot_json for c in calls] == [
            {"provider_multiplier": 1.25, "model_multiplier": 0.5},
            None,
        ]

        docs = {
            doc.filename: doc.wiki_links_json
            for doc in (await session.execute(select(AgentMemorySearchDoc))).scalars().all()
        }
        assert docs == {"valid.md": ["a.md", "b.md"], "dirty.md": []}

        # Verify formerly short VARCHAR(N) columns now accept long values without PG StringDataRightTruncation.
        long_endpoint = "custom-endpoint-" + ("e" * 300)
        long_error = "provider error: " + ("x" * 1024)
        long_path = "/projects/" + ("nested/" * 120) + "image.png"
        long_url = "https://market.example.invalid/" + ("segment/" * 350) + "index.json"

        cp = CustomProvider(
            display_name="n" * 300,
            discovery_format="openai",
            base_url="https://api.example.invalid",
            api_key="k",
        )
        session.add(cp)
        await session.flush()
        session.add(
            CustomProviderModel(
                provider_id=cp.id,
                model_id="org/" + ("m" * 300),
                display_name="d" * 300,
                endpoint=long_endpoint,
            )
        )
        session.add(
            ExternalImageLease(
                lease_id="l" * 128,
                holder_kind="task",
                holder_id="h" * 256,
                holder_key="k" * 300,
                purpose="video",
                mode="public_relay",
                content_digest="a" * 64,
                file_ext="png",
                content_type="image/png; charset=utf-8; " + ("p" * 100),
                local_relpath=long_path,
                last_error=long_error,
            )
        )
        session.add(
            Asset(
                id="asset-" + ("u" * 80),
                type="character",
                name="c" * 300,
                image_path=long_path,
                source_project="p" * 300,
            )
        )
        session.add(
            MarketSource(
                kind="git",
                display_name="m" * 300,
                address=long_url,
                index_url=long_url,
                canonical_key=long_url,
                etag='W/"' + ("e" * 700) + '"',
                status="ok",
            )
        )
        session.add(
            ProviderCredential(
                provider="provider-" + ("z" * 100),
                name="cred-" + ("n" * 250),
            )
        )
        await session.commit()


async def test_downgrade_and_reupgrade_roundtrip_preserves_rows(isolated_db: _IsolatedDb) -> None:
    """Downgrading a9b4e7c2d615 -> f6a4c2d9e523 -> head preserves worker_lease and JSON rows losslessly."""
    await isolated_db.engine.dispose()
    await asyncio.to_thread(_run_alembic, isolated_db.url, "upgrade", "head")

    sessions = async_sessionmaker(isolated_db.engine, expire_on_commit=False)
    async with sessions() as session:
        task_repo = TaskRepository(session)
        assert await task_repo.acquire_or_renew_lease(name="default", owner_id="w-1", ttl=120) is True
        lease_before = await task_repo.get_worker_lease(name="default")
        assert lease_before is not None
        lease_before_dt = as_utc(datetime.fromisoformat(lease_before["lease_until"]))

        created = await task_repo.enqueue(
            project_name="demo",
            task_type="video",
            media_type="video",
            resource_id="E1S01",
            payload={"prompt": "dawn", "seed": 42},
            script_file="scripts/episode_1.json",
        )
        await task_repo.claim_next("video")
        await task_repo.persist_execution_checkpoint(
            created["task_id"],
            {"kind": "storyboard_video_submission", "schema_version": 6, "unit_id": "E1S01"},
            "ark",
        )
        await task_repo.mark_succeeded(created["task_id"], {"output_path": "videos/E1S01.mp4"})

        session_repo = SessionRepository(session)
        await session_repo.create("demo", "sdk-rt")
        await session_repo.update_context_usage("sdk-rt", {"input_tokens": 500, "output_tokens": 120})

        usage_repo = UsageRepository(session)
        await usage_repo.start_call(project_name="demo", call_type="text", model="m1", provider="openai")

        wakeup_repo = WakeupDeliveryRepository(session)
        deliv = await wakeup_repo.create(
            origin_session_id="sdk-rt",
            project_name="demo",
            operation="sub",
            source_kind="delegated_task",
            delegated_session_id="sub-1",
        )
        await wakeup_repo.save_terminal_payload(deliv.delivery_id, {"done": True, "count": 3})

        session.add(
            AgentMemorySearchDoc(
                scope_kind="project",
                scope_key="demo",
                filename="notes.md",
                mtime_ns=10,
                size_bytes=20,
                content_sha256="deadbeef",
                title="Notes",
                description="",
                wiki_links_json=["ref.md"],
                body_text="hello",
                search_blob="hello",
                updated_at=datetime.now(UTC),
            )
        )
        await session.commit()

    await isolated_db.engine.dispose()
    await asyncio.to_thread(_run_alembic, isolated_db.url, "downgrade", _PRE_UNIFICATION_REV)

    async with isolated_db.engine.connect() as conn:
        raw_lease = (
            await conn.execute(text("SELECT lease_until FROM worker_lease WHERE name = 'default'"))
        ).scalar_one()
        assert isinstance(raw_lease, float | int)
        assert abs(float(raw_lease) - lease_before_dt.timestamp()) < 0.01

        raw_payload = (
            await conn.execute(text("SELECT payload_json FROM tasks WHERE task_id = :tid"), {"tid": created["task_id"]})
        ).scalar_one()
        assert isinstance(raw_payload, str)
        assert json.loads(raw_payload) == {"prompt": "dawn", "seed": 42}

    await isolated_db.engine.dispose()
    await asyncio.to_thread(_run_alembic, isolated_db.url, "upgrade", "head")

    async with isolated_db.engine.connect() as conn:
        await conn.run_sync(assert_strict_orm_parity)

    async with sessions() as session:
        task_repo = TaskRepository(session)
        lease_after = await task_repo.get_worker_lease(name="default")
        assert lease_after is not None
        lease_after_dt = as_utc(datetime.fromisoformat(lease_after["lease_until"]))
        assert abs((lease_after_dt - lease_before_dt).total_seconds()) < 0.01

        restored_task = await task_repo.get(created["task_id"])
        assert restored_task is not None
        assert restored_task["payload"] == {"prompt": "dawn", "seed": 42}
        assert restored_task["result"] == {"output_path": "videos/E1S01.mp4"}
        assert restored_task["execution_checkpoint_json"] == {
            "kind": "storyboard_video_submission",
            "schema_version": 6,
            "unit_id": "E1S01",
        }

        s_after = await SessionRepository(session).get("sdk-rt")
        assert s_after is not None
        assert s_after["context_usage_json"] == {"input_tokens": 500, "output_tokens": 120}

        d_after = await WakeupDeliveryRepository(session).get(deliv.delivery_id)
        assert d_after is not None
        assert d_after.terminal_payload == {"done": True, "count": 3}

        doc_after = (
            await session.execute(
                select(AgentMemorySearchDoc).where(
                    AgentMemorySearchDoc.scope_kind == "project",
                    AgentMemorySearchDoc.scope_key == "demo",
                    AgentMemorySearchDoc.filename == "notes.md",
                )
            )
        ).scalar_one()
        assert doc_after.wiki_links_json == ["ref.md"]


async def test_postgres_drifted_naive_timestamps_normalized_to_timestamptz(isolated_db: _IsolatedDb) -> None:
    """Historical PG databases with naive timestamp without time zone columns normalize cleanly to UTC timestamptz."""
    if not isolated_db.postgres:
        pytest.skip("PostgreSQL-only timestamp without time zone drift test")

    await isolated_db.engine.dispose()
    await asyncio.to_thread(_run_alembic, isolated_db.url, "upgrade", _PRE_UNIFICATION_REV)

    naive_wall_time = datetime(2026, 12, 1, 8, 30, 0)
    expected_utc = datetime(2026, 12, 1, 8, 30, 0, tzinfo=UTC)

    async with isolated_db.engine.begin() as conn:
        for table, column in (
            ("system_setting", "updated_at"),
            ("provider_config", "updated_at"),
            ("api_calls", "started_at"),
        ):
            await conn.execute(text(f'ALTER TABLE "{table}" ALTER COLUMN "{column}" TYPE TIMESTAMP WITHOUT TIME ZONE'))

        await conn.execute(
            text("INSERT INTO system_setting (\"key\", value, updated_at) VALUES ('drifted_setting', 'ok', :ts)"),
            {"ts": naive_wall_time},
        )
        await conn.execute(
            text(
                'INSERT INTO provider_config (provider, "key", value, is_secret, updated_at) '
                "VALUES ('openai', 'price_multiplier', '1.0', false, :ts)"
            ),
            {"ts": naive_wall_time},
        )
        await conn.execute(
            text(
                "INSERT INTO api_calls (project_name, call_type, model, status, started_at, created_at, updated_at, user_id) "
                "VALUES ('demo', 'text', 'm1', 'success', :naive_ts, :utc_ts, :utc_ts, 'default')"
            ),
            {"naive_ts": naive_wall_time, "utc_ts": expected_utc},
        )

    await isolated_db.engine.dispose()
    await asyncio.to_thread(_run_alembic, isolated_db.url, "upgrade", "head")

    async with isolated_db.engine.connect() as conn:
        remaining_naive = (
            await conn.execute(
                text(
                    "SELECT table_name, column_name FROM information_schema.columns "
                    "WHERE table_schema = current_schema() AND data_type = 'timestamp without time zone'"
                )
            )
        ).all()
        assert remaining_naive == [], f"Drifted naive PG timestamp columns remain: {remaining_naive}"

        sys_ts = (
            await conn.execute(text("SELECT updated_at FROM system_setting WHERE \"key\" = 'drifted_setting'"))
        ).scalar_one()
        cfg_ts = (
            await conn.execute(
                text(
                    "SELECT updated_at FROM provider_config WHERE provider = 'openai' AND \"key\" = 'price_multiplier'"
                )
            )
        ).scalar_one()
        call_ts = (
            await conn.execute(text("SELECT started_at FROM api_calls WHERE project_name = 'demo'"))
        ).scalar_one()
        assert sys_ts == expected_utc
        assert cfg_ts == expected_utc
        assert call_ts == expected_utc

        await conn.run_sync(assert_strict_orm_parity)

    # Verify asyncpg accepts aware UTC datetimes after normalization.
    now_utc = datetime.now(UTC)
    async with isolated_db.engine.begin() as conn:
        await conn.execute(
            text("UPDATE system_setting SET updated_at = :now WHERE \"key\" = 'drifted_setting'"),
            {"now": now_utc},
        )
        await conn.execute(
            text("UPDATE provider_config SET updated_at = :now WHERE provider = 'openai'"),
            {"now": now_utc},
        )
