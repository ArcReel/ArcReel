"""End-to-end SQLite & PostgreSQL migration tests for 1.0.0 schema unification (a9b4e7c2d615)."""

import asyncio
import json
import os
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import make_url, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from lib.db.models import (
    AgentMemorySearchDoc,
    ApiCall,
)
from lib.db.repositories.task_repo import TaskRepository
from lib.script.reference_video.execution_checkpoint import VideoResumeState, classify_video_resume_state
from tests.integration.lib.db.migrations.schema_parity import assert_strict_orm_parity
from tests.integration.server.services.tasks.video_recovery_support import storyboard_checkpoint_json

pytestmark = pytest.mark.uses_db

_PROJECT_ROOT = Path(__file__).resolve().parents[5]
_PRE_UNIFICATION_REV = "f6a4c2d9e523"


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

    # Set the isolated database default session timezone to non-UTC before running the upgrade CLI so
    # an accidental removal of AT TIME ZONE 'UTC' would interpret 08:30 as Asia/Shanghai and fail.
    db_name = make_url(isolated_db.url).database
    assert db_name
    async with isolated_db.engine.begin() as conn:
        await conn.execute(text(f"ALTER DATABASE \"{db_name}\" SET timezone = 'Asia/Shanghai'"))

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

    # Negative mutation proof on PostgreSQL: dropping 'running' from idx_tasks_dedupe_active WHERE must fail parity.
    async with isolated_db.engine.begin() as conn:
        await conn.execute(text("DROP INDEX idx_tasks_dedupe_active"))
        await conn.execute(
            text(
                "CREATE UNIQUE INDEX idx_tasks_dedupe_active ON tasks "
                "(project_name, user_id, task_type, resource_id, COALESCE(script_file, ''), COALESCE(resource_type, ''), COALESCE(candidate_index, 0)) "
                "WHERE status IN ('queued')"
            )
        )
    async with isolated_db.engine.connect() as conn:
        with pytest.raises(AssertionError, match="WHERE predicate drift"):
            await conn.run_sync(assert_strict_orm_parity)


async def test_checkpoint_malformed_whitespace_double_encoded_guard_and_lossless_downgrade(
    isolated_db: _IsolatedDb,
) -> None:
    """Malformed, whitespace, NaN/Infinity, and double-encoded checkpoints stay unrecoverable, keep the once-only write guard closed, and downgrade losslessly."""
    await isolated_db.engine.dispose()
    await asyncio.to_thread(_run_alembic, isolated_db.url, "upgrade", _PRE_UNIFICATION_REV)

    now = datetime.now(UTC).replace(microsecond=0)
    valid_cp_dict = storyboard_checkpoint_json("cp-valid", provider_id="ark", endpoint_guard=None)
    valid_cp_text = json.dumps(valid_cp_dict)
    double_cp_dict = storyboard_checkpoint_json("cp-double", provider_id="ark", endpoint_guard=None)
    double_cp_inner = json.dumps(double_cp_dict)
    double_encoded_text = json.dumps(double_cp_inner)

    # Confirm pre-upgrade contract: single-decoded valid checkpoint is READY,
    # whereas single-decoded double-encoded checkpoint (str) is IDENTITY_UNRECOVERABLE.
    pre_valid_task = {
        "task_id": "cp-valid",
        "task_type": "video",
        "project_name": "demo",
        "resource_id": "E1S01",
        "script_file": "scripts/episode_1.json",
        "provider_job_id": "job-valid",
        "execution_checkpoint_json": json.loads(valid_cp_text),
    }
    assert classify_video_resume_state(pre_valid_task)[0] is VideoResumeState.READY
    pre_double_task = {
        "task_id": "cp-double",
        "task_type": "video",
        "project_name": "demo",
        "resource_id": "E1S01",
        "script_file": "scripts/episode_1.json",
        "provider_job_id": "job-double",
        "execution_checkpoint_json": json.loads(double_encoded_text),
    }
    assert classify_video_resume_state(pre_double_task)[0] is VideoResumeState.IDENTITY_UNRECOVERABLE

    malformed_samples: dict[str, str] = {
        "empty": "",
        "spaces": "   ",
        "tab": "\t",
        "broken": "{broken",
        "nan": "NaN",
        "infinity": '{"x": Infinity}',
    }

    rows: list[dict[str, object]] = [
        {
            "tid": "cp-null",
            "rid": "R-null",
            "rtype": None,
            "job": None,
            "cp": None,
            "now": now,
        },
        {
            "tid": "cp-valid",
            "rid": "E1S01",
            "rtype": None,
            "job": "job-valid",
            "cp": valid_cp_text,
            "now": now,
        },
        {
            "tid": "cp-double",
            "rid": "E1S01",
            "rtype": "videos",
            "job": "job-double",
            "cp": double_encoded_text,
            "now": now,
        },
        {
            "tid": "cp-double-guard",
            "rid": "R-double-guard",
            "rtype": None,
            "job": None,
            "cp": double_encoded_text,
            "now": now,
        },
        {
            "tid": "cp-extra-keys",
            "rid": "R-extra",
            "rtype": None,
            "job": "job-extra",
            "cp": '{"__legacy_malformed_text__": "keep", "extra": 1}',
            "now": now,
        },
        {
            "tid": "cp-extra-huge-num",
            "rid": "R-extra-huge",
            "rtype": None,
            "job": "job-extra-huge",
            "cp": '{"__legacy_malformed_text__": "keep", "more": 1e200000}',
            "now": now,
        },
        {
            "tid": "cp-nul-escape",
            "rid": "R-nul-escape",
            "rtype": None,
            "job": "job-nul-escape",
            "cp": '{"note": "\\u0000"}',
            "now": now,
        },
        {
            "tid": "cp-marker-nul-escape",
            "rid": "R-marker-nul-escape",
            "rtype": None,
            "job": "job-marker-nul-escape",
            "cp": '{"__legacy_malformed_text__": "\\u0000"}',
            "now": now,
        },
        {
            "tid": "cp-marker-collision",
            "rid": "R-marker-collision",
            "rtype": None,
            "job": "job-marker-collision",
            "cp": '{"__legacy_malformed_text__": "foo"}',
            "now": now,
        },
        {
            "tid": "cp-big-int",
            "rid": "R-big-int",
            "rtype": None,
            "job": "job-big-int",
            "cp": "9223372036854775809",
            "now": now,
        },
        {
            "tid": "cp-huge-exp",
            "rid": "R-huge-exp",
            "rtype": None,
            "job": "job-huge-exp",
            "cp": "1e999",
            "now": now,
        },
        {
            "tid": "cp-json-null-nojob",
            "rid": "R-json-null-nojob",
            "rtype": None,
            "job": None,
            "cp": "null",
            "now": now,
        },
        {
            "tid": "cp-non-str-val",
            "rid": "R-nonstr",
            "rtype": None,
            "job": "job-nonstr",
            "cp": '{"__legacy_malformed_text__": 123}',
            "now": now,
        },
    ]
    for label, raw_text in malformed_samples.items():
        rows.append(
            {
                "tid": f"cp-job-{label}",
                "rid": f"R-job-{label}",
                "rtype": None,
                "job": f"job-{label}",
                "cp": raw_text,
                "now": now,
            }
        )
        rows.append(
            {
                "tid": f"cp-guard-{label}",
                "rid": f"R-guard-{label}",
                "rtype": None,
                "job": None,
                "cp": raw_text,
                "now": now,
            }
        )

    async with isolated_db.engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tasks (task_id, project_name, task_type, media_type, resource_id, resource_type, script_file, "
                "status, provider_id, provider_job_id, execution_checkpoint_json, source, queued_at, updated_at, user_id) "
                "VALUES (:tid, 'demo', 'video', 'video', :rid, :rtype, 'scripts/episode_1.json', "
                "'running', 'ark', :job, :cp, 'webui', :now, :now, 'default')"
            ),
            rows,
        )
        await conn.execute(
            text(
                "INSERT INTO batches (batch_id, project_name, operation, requested_json, blocked_json, "
                "source, submission_state, created_at, user_id) "
                "VALUES ('batch-nan', 'demo', 'storyboard', :req, :blk, 'webui', 'submitted', :now, 'default')"
            ),
            {"req": '{"v": NaN}', "blk": "[Infinity]", "now": now},
        )
        await conn.execute(
            text(
                "INSERT INTO api_calls (project_name, call_type, model, status, started_at, created_at, updated_at, "
                "user_id, billing_mode, billing_snapshot_json) "
                "VALUES ('demo', 'text', 'm1', 'success', :now, :now, :now, 'default', 'metered', :snap)"
            ),
            {"snap": "Infinity", "now": now},
        )

    await isolated_db.engine.dispose()
    await asyncio.to_thread(_run_alembic, isolated_db.url, "upgrade", "head")

    async with isolated_db.engine.connect() as conn:
        await conn.run_sync(assert_strict_orm_parity)

    sessions = async_sessionmaker(isolated_db.engine, expire_on_commit=False)
    async with sessions() as session:
        task_repo = TaskRepository(session)

        valid_task = await task_repo.get("cp-valid")
        assert valid_task is not None
        valid_state, valid_cp = classify_video_resume_state(valid_task)
        assert valid_state is VideoResumeState.READY
        assert valid_cp is not None
        assert valid_cp.task_id == "cp-valid"

        double_task = await task_repo.get("cp-double")
        assert double_task is not None
        assert double_task["execution_checkpoint_json"] == {"__legacy_malformed_text__": double_encoded_text}
        double_state, double_cp = classify_video_resume_state(double_task)
        assert double_state is VideoResumeState.IDENTITY_UNRECOVERABLE
        assert double_cp is None

        with pytest.raises(ValueError, match="persistence guard rejected"):
            await task_repo.persist_execution_checkpoint("cp-double-guard", {"attempt": "second"}, "ark")

        # Non-NULL JSON literal "null" without provider_job_id must still report CHECKPOINT_WITHOUT_JOB
        # and keep the once-only write guard closed.
        json_null_task = await task_repo.get("cp-json-null-nojob")
        assert json_null_task is not None
        assert json_null_task["execution_checkpoint_json"] == {"__legacy_malformed_text__": "null"}
        json_null_state, _ = classify_video_resume_state(json_null_task)
        assert json_null_state is VideoResumeState.CHECKPOINT_WITHOUT_JOB
        with pytest.raises(ValueError, match="persistence guard rejected"):
            await task_repo.persist_execution_checkpoint("cp-json-null-nojob", {"attempt": "second"}, "ark")

        for label, raw_text in malformed_samples.items():
            job_task = await task_repo.get(f"cp-job-{label}")
            assert job_task is not None
            assert job_task["execution_checkpoint_json"] == {"__legacy_malformed_text__": raw_text}
            state, parsed = classify_video_resume_state(job_task)
            assert state is VideoResumeState.IDENTITY_UNRECOVERABLE, f"Sample {label!r} must be unrecoverable"
            assert parsed is None

            guard_task = await task_repo.get(f"cp-guard-{label}")
            assert guard_task is not None
            assert guard_task["execution_checkpoint_json"] == {"__legacy_malformed_text__": raw_text}
            with pytest.raises(ValueError, match="persistence guard rejected"):
                await task_repo.persist_execution_checkpoint(f"cp-guard-{label}", {"attempt": "second"}, "ark")

        # SQL NULL must stay NULL so a fresh running task without checkpoint can still persist once.
        null_task = await task_repo.get("cp-null")
        assert null_task is not None
        assert null_task["execution_checkpoint_json"] is None
        await task_repo.persist_execution_checkpoint("cp-null", {"kind": "fresh"}, "ark")
        refreshed_null = await task_repo.get("cp-null")
        assert refreshed_null is not None
        assert refreshed_null["execution_checkpoint_json"] == {"kind": "fresh"}

        nan_batch = await task_repo.get_batch(project_name="demo", batch_id="batch-nan")
        assert nan_batch is not None
        assert nan_batch["requested"] == {}
        assert nan_batch["blocked"] == []

        api_call = (await session.execute(select(ApiCall))).scalar_one()
        assert api_call.billing_snapshot_json is None

    # Downgrade back to f6a4c2d9e523 and verify exact byte-for-byte text restoration.
    await isolated_db.engine.dispose()
    await asyncio.to_thread(_run_alembic, isolated_db.url, "downgrade", _PRE_UNIFICATION_REV)

    async with isolated_db.engine.connect() as conn:
        for label, raw_text in malformed_samples.items():
            restored = (
                await conn.execute(
                    text("SELECT execution_checkpoint_json FROM tasks WHERE task_id = :tid"),
                    {"tid": f"cp-job-{label}"},
                )
            ).scalar_one()
            assert restored == raw_text, f"Downgrade altered malformed sample {label!r}: {restored!r} != {raw_text!r}"

        restored_valid = (
            await conn.execute(text("SELECT execution_checkpoint_json FROM tasks WHERE task_id = 'cp-valid'"))
        ).scalar_one()
        assert json.loads(restored_valid) == valid_cp_dict

        restored_double = (
            await conn.execute(text("SELECT execution_checkpoint_json FROM tasks WHERE task_id = 'cp-double'"))
        ).scalar_one()
        assert restored_double == double_encoded_text

        restored_extra = (
            await conn.execute(text("SELECT execution_checkpoint_json FROM tasks WHERE task_id = 'cp-extra-keys'"))
        ).scalar_one()
        assert json.loads(restored_extra) == {"__legacy_malformed_text__": "keep", "extra": 1}

        restored_extra_huge = (
            await conn.execute(text("SELECT execution_checkpoint_json FROM tasks WHERE task_id = 'cp-extra-huge-num'"))
        ).scalar_one()
        assert restored_extra_huge == '{"__legacy_malformed_text__": "keep", "more": 1e200000}'

        restored_nul_escape = (
            await conn.execute(text("SELECT execution_checkpoint_json FROM tasks WHERE task_id = 'cp-nul-escape'"))
        ).scalar_one()
        assert restored_nul_escape == '{"note": "\\u0000"}'

        restored_marker_nul_escape = (
            await conn.execute(
                text("SELECT execution_checkpoint_json FROM tasks WHERE task_id = 'cp-marker-nul-escape'")
            )
        ).scalar_one()
        assert restored_marker_nul_escape == '{"__legacy_malformed_text__": "\\u0000"}'

        restored_marker_collision = (
            await conn.execute(
                text("SELECT execution_checkpoint_json FROM tasks WHERE task_id = 'cp-marker-collision'")
            )
        ).scalar_one()
        assert restored_marker_collision == '{"__legacy_malformed_text__": "foo"}'

        restored_big_int = (
            await conn.execute(text("SELECT execution_checkpoint_json FROM tasks WHERE task_id = 'cp-big-int'"))
        ).scalar_one()
        assert restored_big_int == "9223372036854775809"

        restored_huge_exp = (
            await conn.execute(text("SELECT execution_checkpoint_json FROM tasks WHERE task_id = 'cp-huge-exp'"))
        ).scalar_one()
        assert restored_huge_exp == "1e999"

        restored_json_null = (
            await conn.execute(text("SELECT execution_checkpoint_json FROM tasks WHERE task_id = 'cp-json-null-nojob'"))
        ).scalar_one()
        assert restored_json_null == "null"

        restored_nonstr = (
            await conn.execute(text("SELECT execution_checkpoint_json FROM tasks WHERE task_id = 'cp-non-str-val'"))
        ).scalar_one()
        assert json.loads(restored_nonstr) == {"__legacy_malformed_text__": 123}


async def test_wiki_links_json_server_default_preserved_across_upgrade_and_downgrade(
    isolated_db: _IsolatedDb,
) -> None:
    """Omitting wiki_links_json on raw INSERT uses DB server_default '[]' on both SQLite and PostgreSQL."""
    await isolated_db.engine.dispose()
    await asyncio.to_thread(_run_alembic, isolated_db.url, "upgrade", "head")

    now = datetime.now(UTC).replace(microsecond=0)
    async with isolated_db.engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO agent_memory_search_docs (scope_kind, scope_key, filename, mtime_ns, size_bytes, "
                "content_sha256, title, description, body_text, search_blob, updated_at) "
                "VALUES ('project', 'demo', 'after-upgrade.md', 1, 5, 'sha1', 'T1', '', 'body', 'blob', :now)"
            ),
            {"now": now},
        )

    sessions = async_sessionmaker(isolated_db.engine, expire_on_commit=False)
    async with sessions() as session:
        doc = (
            await session.execute(
                select(AgentMemorySearchDoc).where(AgentMemorySearchDoc.filename == "after-upgrade.md")
            )
        ).scalar_one()
        assert doc.wiki_links_json == []

    await isolated_db.engine.dispose()
    await asyncio.to_thread(_run_alembic, isolated_db.url, "downgrade", _PRE_UNIFICATION_REV)

    async with isolated_db.engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO agent_memory_search_docs (scope_kind, scope_key, filename, mtime_ns, size_bytes, "
                "content_sha256, title, description, body_text, search_blob, updated_at) "
                "VALUES ('project', 'demo', 'after-downgrade.md', 2, 5, 'sha2', 'T2', '', 'body', 'blob', :now)"
            ),
            {"now": now},
        )
        raw_default = (
            await conn.execute(
                text("SELECT wiki_links_json FROM agent_memory_search_docs WHERE filename = 'after-downgrade.md'")
            )
        ).scalar_one()
        assert raw_default == "[]"

    await isolated_db.engine.dispose()
    await asyncio.to_thread(_run_alembic, isolated_db.url, "upgrade", "head")

    async with isolated_db.engine.connect() as conn:
        await conn.run_sync(assert_strict_orm_parity)

    async with sessions() as session:
        docs = {
            row.filename: row.wiki_links_json
            for row in (await session.execute(select(AgentMemorySearchDoc))).scalars().all()
        }
        assert docs == {"after-upgrade.md": [], "after-downgrade.md": []}


async def test_sqlite_json_migration_batches_over_500_rows(isolated_db: _IsolatedDb) -> None:
    """SQLite JSON sanitization and downgrade unwrapping process multiple keyset batches (> 500 rows)."""
    if isolated_db.postgres:
        pytest.skip("SQLite keyset batching test")

    await isolated_db.engine.dispose()
    await asyncio.to_thread(_run_alembic, isolated_db.url, "upgrade", _PRE_UNIFICATION_REV)

    now = datetime.now(UTC).replace(microsecond=0)
    total_rows = 550
    batch_rows = [
        {
            "tid": f"batch-task-{idx:04d}",
            "rid": f"E1S{idx:04d}",
            "payload": "{bad-payload" if idx in (0, 499, 500, 549) else f'{{"idx": {idx}}}',
            "cp": f"{{broken-{idx}" if idx in (0, 499, 500, 549) else None,
            "now": now,
        }
        for idx in range(total_rows)
    ]
    async with isolated_db.engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tasks (task_id, project_name, task_type, media_type, resource_id, "
                "payload_json, status, execution_checkpoint_json, source, queued_at, updated_at, user_id) "
                "VALUES (:tid, 'demo', 'video', 'video', :rid, :payload, 'failed', :cp, 'webui', :now, :now, 'default')"
            ),
            batch_rows,
        )

    await isolated_db.engine.dispose()
    await asyncio.to_thread(_run_alembic, isolated_db.url, "upgrade", "head")

    sessions = async_sessionmaker(isolated_db.engine, expire_on_commit=False)
    async with sessions() as session:
        task_repo = TaskRepository(session)
        for idx in (0, 499, 500, 549):
            row = await task_repo.get(f"batch-task-{idx:04d}")
            assert row is not None
            assert row["payload"] == {}
            assert row["execution_checkpoint_json"] == {"__legacy_malformed_text__": f"{{broken-{idx}"}
        ok_row = await task_repo.get("batch-task-0510")
        assert ok_row is not None
        assert ok_row["payload"] == {"idx": 510}
        assert ok_row["execution_checkpoint_json"] is None

    await isolated_db.engine.dispose()
    await asyncio.to_thread(_run_alembic, isolated_db.url, "downgrade", _PRE_UNIFICATION_REV)

    async with isolated_db.engine.connect() as conn:
        for idx in (0, 499, 500, 549):
            raw_cp = (
                await conn.execute(
                    text("SELECT execution_checkpoint_json FROM tasks WHERE task_id = :tid"),
                    {"tid": f"batch-task-{idx:04d}"},
                )
            ).scalar_one()
            assert raw_cp == f"{{broken-{idx}"


async def test_sqlite_parity_guard_catches_injected_schema_regressions(tmp_path: Path) -> None:
    """Negative mutation proofs: schema_parity.py must fail on bounded VARCHAR, TEXT timestamp, or drifted dedupe index."""

    async def _make_upgraded_db(name: str) -> AsyncEngine:
        url = f"sqlite+aiosqlite:///{tmp_path / f'{name}.db'}"
        await asyncio.to_thread(_run_alembic, url, "upgrade", "head")
        return create_async_engine(url, poolclass=NullPool)

    # 1. Bounded VARCHAR(32) on assets.name must fail immediately.
    eng_varchar = await _make_upgraded_db("bounded_varchar")
    try:
        async with eng_varchar.begin() as conn:
            await conn.execute(text("DROP TABLE assets"))
            await conn.execute(
                text(
                    "CREATE TABLE assets ("
                    "id VARCHAR NOT NULL PRIMARY KEY, "
                    "type VARCHAR NOT NULL, "
                    "name VARCHAR(32) NOT NULL, "
                    "description TEXT NOT NULL, "
                    "voice_style TEXT NOT NULL, "
                    "image_path TEXT, "
                    "audio_path TEXT, "
                    "source_project VARCHAR, "
                    "image_digest VARCHAR, "
                    "image_content_id VARCHAR, "
                    "image_storage JSON, "
                    "created_at DATETIME NOT NULL, "
                    "updated_at DATETIME NOT NULL, "
                    "CONSTRAINT uq_asset_type_name UNIQUE (type, name))"
                )
            )
            await conn.execute(text("CREATE INDEX ix_asset_type ON assets (type)"))
            await conn.execute(text("CREATE INDEX ix_asset_name ON assets (name)"))
        async with eng_varchar.connect() as conn:
            with pytest.raises(AssertionError, match=r"assets\.name.*VARCHAR\(32\)"):
                await conn.run_sync(assert_strict_orm_parity)
    finally:
        await eng_varchar.dispose()

    # 2. TEXT where ORM expects DateTime (worker_lease.lease_until TEXT) must fail immediately.
    eng_text_ts = await _make_upgraded_db("text_timestamp")
    try:
        async with eng_text_ts.begin() as conn:
            await conn.execute(text("DROP TABLE worker_lease"))
            await conn.execute(
                text(
                    "CREATE TABLE worker_lease ("
                    "name VARCHAR NOT NULL PRIMARY KEY, "
                    "owner_id VARCHAR NOT NULL, "
                    "lease_until TEXT NOT NULL, "
                    "updated_at VARCHAR NOT NULL)"
                )
            )
        async with eng_text_ts.connect() as conn:
            with pytest.raises(AssertionError, match=r"worker_lease\.lease_until|Schema drift"):
                await conn.run_sync(assert_strict_orm_parity)
    finally:
        await eng_text_ts.dispose()

    # 3. Non-unique, wrong-predicate, or wrong-expression idx_tasks_dedupe_active must fail immediately.
    eng_idx = await _make_upgraded_db("bad_dedupe_index")
    try:
        # 3a. Same name, non-unique index
        async with eng_idx.begin() as conn:
            await conn.execute(text("DROP INDEX idx_tasks_dedupe_active"))
            await conn.execute(
                text(
                    "CREATE INDEX idx_tasks_dedupe_active ON tasks "
                    "(project_name, user_id, task_type, resource_id, COALESCE(script_file, ''), COALESCE(resource_type, ''), COALESCE(candidate_index, 0)) "
                    "WHERE status IN ('queued', 'running') AND scope_kind = 'project' AND task_type NOT IN ('free_image', 'free_video')"
                )
            )
        async with eng_idx.connect() as conn:
            with pytest.raises(AssertionError, match="UNIQUE"):
                await conn.run_sync(assert_strict_orm_parity)

        # 3b. Unique index with wrong WHERE predicate
        async with eng_idx.begin() as conn:
            await conn.execute(text("DROP INDEX idx_tasks_dedupe_active"))
            await conn.execute(
                text(
                    "CREATE UNIQUE INDEX idx_tasks_dedupe_active ON tasks "
                    "(project_name, user_id, task_type, resource_id, COALESCE(script_file, ''), COALESCE(resource_type, ''), COALESCE(candidate_index, 0)) "
                    "WHERE status IN ('queued')"
                )
            )
        async with eng_idx.connect() as conn:
            with pytest.raises(AssertionError, match="WHERE predicate drift"):
                await conn.run_sync(assert_strict_orm_parity)

        # 3c. Unique index with wrong expression list
        async with eng_idx.begin() as conn:
            await conn.execute(text("DROP INDEX idx_tasks_dedupe_active"))
            await conn.execute(
                text(
                    "CREATE UNIQUE INDEX idx_tasks_dedupe_active ON tasks "
                    "(project_name, user_id, task_type, resource_id, COALESCE(script_file, '')) "
                    "WHERE status IN ('queued', 'running') AND scope_kind = 'project' AND task_type NOT IN ('free_image', 'free_video')"
                )
            )
        async with eng_idx.connect() as conn:
            with pytest.raises(AssertionError, match="expressions drift"):
                await conn.run_sync(assert_strict_orm_parity)

        # 3d. Double quotes inside SQL string literal must NOT be stripped by normalization.
        async with eng_idx.begin() as conn:
            await conn.execute(text("DROP INDEX idx_tasks_dedupe_active"))
            await conn.execute(
                text(
                    "CREATE UNIQUE INDEX idx_tasks_dedupe_active ON tasks "
                    "(project_name, user_id, task_type, resource_id, COALESCE(script_file, ''), COALESCE(resource_type, ''), COALESCE(candidate_index, 0)) "
                    "WHERE status IN ('\"queued\"', 'running')"
                )
            )
        async with eng_idx.connect() as conn:
            with pytest.raises(AssertionError, match="WHERE predicate drift"):
                await conn.run_sync(assert_strict_orm_parity)

        # 3e. Drifting ONLY ORM index uniqueness (unique=False) must fail against the DB unique index.
        async with eng_idx.begin() as conn:
            await conn.execute(text("DROP INDEX idx_tasks_dedupe_active"))
            await conn.execute(
                text(
                    "CREATE UNIQUE INDEX idx_tasks_dedupe_active ON tasks "
                    "(project_name, user_id, task_type, resource_id, COALESCE(script_file, ''), COALESCE(resource_type, ''), COALESCE(candidate_index, 0)) "
                    "WHERE status IN ('queued', 'running') AND scope_kind = 'project' AND task_type NOT IN ('free_image', 'free_video')"
                )
            )
        from lib.db.base import Base

        orm_idx = next(idx for idx in Base.metadata.tables["tasks"].indexes if idx.name == "idx_tasks_dedupe_active")
        original_unique = orm_idx.unique
        orm_idx.unique = False
        try:
            async with eng_idx.connect() as conn:
                with pytest.raises(AssertionError, match="UNIQUE drift"):
                    await conn.run_sync(assert_strict_orm_parity)
        finally:
            orm_idx.unique = original_unique
    finally:
        await eng_idx.dispose()


async def test_generation_scopes_round_trip(isolated_db: _IsolatedDb):
    db = isolated_db

    async def migrate(direction, revision):
        await db.engine.dispose()
        await asyncio.to_thread(_run_alembic, db.url, direction, revision)

    await migrate("upgrade", "f627eacd412b")
    async with db.engine.begin() as conn:
        await conn.execute(
            text("""INSERT INTO api_calls(project_name,call_type,model,status,started_at,created_at,updated_at) VALUES
            ('','image','m','success',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP),
            ('demo','video','m','success',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""")
        )
        await conn.execute(
            text("""INSERT INTO batches(batch_id,project_name,operation,requested_json,blocked_json,source,created_at)
            VALUES('b','demo','grid','{}','[]','webui',CURRENT_TIMESTAMP)""")
        )
        await conn.execute(
            text("""INSERT INTO tasks(task_id,batch_id,project_name,task_type,media_type,resource_id,status,queued_at,updated_at)
            VALUES('t','b','demo','grid','image','g','queued',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""")
        )
        await conn.execute(
            text(
                "INSERT INTO batch_tasks(batch_id,task_id,unit_id,deduped) VALUES('b','t','a',false),('b','t','b',false)"
            )
        )
    await migrate("upgrade", "head")
    async with db.engine.begin() as conn:
        assert (await conn.execute(text("SELECT scope_kind,project_name FROM api_calls ORDER BY id"))).all() == [
            ("endpoint_trial", None),
            ("project", "demo"),
        ]
        assert (await conn.execute(text("SELECT scope_kind FROM tasks"))).scalar_one() == "project"
        assert (await conn.execute(text("SELECT scope_kind FROM batches"))).scalar_one() == "project"
        assert (await conn.execute(text("SELECT candidate_index FROM batch_tasks"))).scalar_one() == 0
        if not db.postgres:
            ddl = await conn.scalar(text("SELECT sql FROM sqlite_master WHERE name='idx_tasks_dedupe_active'"))
            assert "candidate_index" in ddl
            assert "free_image" in ddl
        await conn.execute(
            text("""INSERT INTO tasks(task_id,batch_id,project_name,task_type,media_type,resource_id,status,candidate_index,queued_at,updated_at)
            VALUES('t2','b','demo','grid','image','g','queued',1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""")
        )
        await conn.execute(
            text(
                "INSERT INTO batch_tasks(batch_id,task_id,unit_id,deduped,candidate_index) VALUES('b','t2','a',false,1)"
            )
        )
    await migrate("downgrade", "f627eacd412b")
    async with db.engine.begin() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM batch_tasks")) == 2
        assert (await conn.execute(text("SELECT task_id, status FROM tasks ORDER BY task_id"))).all() == [
            ("t", "queued"),
            ("t2", "cancelled"),
        ]
        assert await conn.scalar(text("SELECT count(*) FROM api_calls WHERE project_name=''")) == 1
        if not db.postgres:
            assert await conn.scalar(text("SELECT sql FROM sqlite_master WHERE name='idx_tasks_dedupe_active'"))
