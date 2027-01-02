"""Hypothesis invariant tests exercising real Alembic a9b4e7c2d615 upgrade, TaskRepository guard, and downgrade."""

import asyncio
import json
import shutil
import sqlite3
import tempfile
from pathlib import Path

import pytest
from alembic.config import Config
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from lib.db.repositories.task_repo import TaskRepository
from lib.script.reference_video.execution_checkpoint import VideoResumeState, classify_video_resume_state
from tests.integration.server.services.tasks.video_recovery_support import storyboard_checkpoint_json
from tests.invariant_profiles import is_nightly_profile

pytestmark = [pytest.mark.invariant, pytest.mark.uses_db, pytest.mark.sqlite_only]

_PROJECT_ROOT = Path(__file__).resolve().parents[5]
_PRE_UNIFICATION_REV = "f6a4c2d9e523"

_VALID_CP_DICT = storyboard_checkpoint_json("inv-valid", provider_id="ark", endpoint_guard=None)
_VALID_CP_TEXT = json.dumps(_VALID_CP_DICT)
_DOUBLE_ENCODED_CP_TEXT = json.dumps(_VALID_CP_TEXT)

_EDGE_CASES: list[str | None] = [
    None,
    _VALID_CP_TEXT,
    _DOUBLE_ENCODED_CP_TEXT,
    "",
    " ",
    "   ",
    "\t",
    "{broken",
    "损坏\x00尾部",
    "NaN",
    '{"x": Infinity}',
    "null",
    "9223372036854775809",
    "1e999",
    '{"__legacy_malformed_text__": "foo"}',
    '{"__legacy_malformed_text__": "keep", "more": 1e200000}',
    '{"note": "\\u0000"}',
    '{"__legacy_malformed_text__": "\\u0000"}',
    '{"__legacy_malformed_text__": 123}',
    '{"x": true}',
]

_CHECKPOINT_STRATEGY = st.one_of(
    st.none(),
    st.sampled_from(_EDGE_CASES),
    st.text(min_size=0, max_size=40),
)


def _alembic_cfg(url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(_PROJECT_ROOT / "alembic"))
    cfg.attributes["database_url"] = url
    return cfg


def _is_plain_object_without_marker(raw: str) -> bool:
    try:
        parsed = json.loads(raw, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    except ValueError:
        return False
    if not isinstance(parsed, dict):
        return False
    return not (
        len(parsed) == 1
        and "__legacy_malformed_text__" in parsed
        and isinstance(parsed["__legacy_malformed_text__"], str)
    )


@pytest.fixture(scope="module")
def pre_unification_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build a real f6a4c2d9e523 SQLite database once so every Hypothesis example runs real Alembic upgrade/downgrade."""
    template = tmp_path_factory.mktemp("inv_f6a4") / "template.db"
    command.upgrade(_alembic_cfg(f"sqlite+aiosqlite:///{template}"), _PRE_UNIFICATION_REV)
    return template


async def _verify_post_upgrade_via_repo(db_path: Path, samples: list[str | None]) -> None:
    # 每个样本库有独占引擎。写保护每行都会提交或回滚，串行核对时复用同一连接。
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as session:
            repo = TaskRepository(session)
            for idx, raw_cp in enumerate(samples):
                job_id = f"inv-job-{idx}"
                guard_id = f"inv-guard-{idx}"
                job_row = await repo.get(job_id)
                assert job_row is not None
                post_state, _ = classify_video_resume_state(job_row)
                # Independent oracle: only the canonical valid storyboard checkpoint can be READY.
                if raw_cp == _VALID_CP_TEXT:
                    assert post_state is VideoResumeState.READY
                else:
                    assert post_state is VideoResumeState.IDENTITY_UNRECOVERABLE

                guard_row = await repo.get(guard_id)
                assert guard_row is not None
                guard_state, _ = classify_video_resume_state(guard_row)
                if raw_cp is None:
                    assert guard_state is VideoResumeState.NO_CHECKPOINT_NO_JOB
                    await repo.persist_execution_checkpoint(guard_id, {"kind": "fresh"}, "ark")
                else:
                    assert guard_state is VideoResumeState.CHECKPOINT_WITHOUT_JOB
                    with pytest.raises(ValueError, match="persistence guard rejected"):
                        await repo.persist_execution_checkpoint(guard_id, {"attempt": "second"}, "ark")
    finally:
        await engine.dispose()


# 常规生成批次每批使用不同的文本，避免整库都生成 NULL。固定样例保留单行、重复值和混排。
# 夜间仍生成 40 个有 1–32 项的混合批次。
@settings(
    max_examples=40 if is_nightly_profile() else 2,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    samples=st.lists(_CHECKPOINT_STRATEGY, min_size=1, max_size=32)
    if is_nightly_profile()
    else st.lists(st.text(min_size=1, max_size=40), min_size=56, max_size=64, unique=True)
)
@example(samples=[None])
@example(samples=[_VALID_CP_TEXT, "{broken", None])
@example(samples=[*_EDGE_CASES, None, "{broken"])
def test_checkpoint_upgrade_write_guard_and_downgrade_invariants(
    pre_unification_template: Path,
    samples: list[str | None],
) -> None:
    """Real Alembic a9b4e7c2d615 upgrade + TaskRepository write guard + real Alembic downgrade invariants:
    1. Never promotes any unrecoverable/double-encoded/malformed checkpoint to READY.
    2. Real TaskRepository.persist_execution_checkpoint stays closed for every non-NULL row (incl. whitespace/null)
       and open for NULL, while no-job classification distinguishes NULL vs non-NULL presence.
    3. Real Alembic downgrade restores every non-object, malformed, numeric, or marker-colliding text byte-for-byte.
    """
    with tempfile.TemporaryDirectory(prefix="arcreel-inv-4424-") as tmp_dir:
        db_path = Path(tmp_dir) / "case.db"
        shutil.copyfile(pre_unification_template, db_path)
        url = f"sqlite+aiosqlite:///{db_path}"

        # Seed rows directly at f6a4c2d9e523 before real Alembic upgrade
        now = "2026-01-01 00:00:00"
        conn = sqlite3.connect(db_path)
        try:
            for idx, raw_cp in enumerate(samples):
                cp_for_job = raw_cp
                job_tid = f"inv-job-{idx}"
                if raw_cp == _VALID_CP_TEXT:
                    cp_for_job = json.dumps(storyboard_checkpoint_json(job_tid, provider_id="ark", endpoint_guard=None))
                conn.execute(
                    "INSERT INTO tasks (task_id, project_name, task_type, media_type, resource_id, "
                    "script_file, status, provider_id, provider_job_id, execution_checkpoint_json, "
                    "source, queued_at, updated_at, user_id) "
                    "VALUES (?, 'demo', 'video', 'video', 'E1S01', 'scripts/episode_1.json', "
                    "'running', 'ark', ?, ?, 'webui', ?, ?, ?)",
                    (job_tid, f"pjob-{idx}", cp_for_job, now, now, f"u-job-{idx}"),
                )
                conn.execute(
                    "INSERT INTO tasks (task_id, project_name, task_type, media_type, resource_id, "
                    "script_file, status, provider_id, provider_job_id, execution_checkpoint_json, "
                    "source, queued_at, updated_at, user_id) "
                    "VALUES (?, 'demo', 'video', 'video', ?, 'scripts/episode_1.json', "
                    "'running', 'ark', NULL, ?, 'webui', ?, ?, 'default')",
                    (f"inv-guard-{idx}", f"R-guard-{idx}", raw_cp, now, now),
                )
                conn.execute(
                    "INSERT INTO tasks (task_id, project_name, task_type, media_type, resource_id, "
                    "script_file, status, provider_id, provider_job_id, execution_checkpoint_json, "
                    "source, queued_at, updated_at, user_id) "
                    "VALUES (?, 'demo', 'video', 'video', ?, 'scripts/episode_1.json', "
                    "'failed', 'ark', NULL, ?, 'webui', ?, ?, 'default')",
                    (f"inv-rt-{idx}", f"R-rt-{idx}", raw_cp, now, now),
                )
            conn.commit()
        finally:
            conn.close()

        command.upgrade(_alembic_cfg(url), "head")

        asyncio.run(_verify_post_upgrade_via_repo(db_path, samples))

        command.downgrade(_alembic_cfg(url), _PRE_UNIFICATION_REV)

        conn2 = sqlite3.connect(db_path)
        try:
            checkpoints = dict(conn2.execute("SELECT task_id, execution_checkpoint_json FROM tasks"))
            for idx, raw_cp in enumerate(samples):
                restored = checkpoints[f"inv-rt-{idx}"]
                guarded = checkpoints[f"inv-guard-{idx}"]
                if raw_cp is None:
                    assert restored is None
                    assert guarded is not None, f"inv-guard-{idx} checkpoint was not committed"
                    assert json.loads(guarded) == {"kind": "fresh"}
                    continue
                # 降级后从独立连接读回。拒写的任务应和同输入、未尝试写入的对照行一致。
                assert guarded == restored
                if not _is_plain_object_without_marker(raw_cp):
                    assert restored == raw_cp
                else:
                    assert json.dumps(json.loads(restored), sort_keys=True) == json.dumps(
                        json.loads(raw_cp), sort_keys=True
                    )
        finally:
            conn2.close()
