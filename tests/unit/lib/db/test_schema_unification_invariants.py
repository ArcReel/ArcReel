"""Hypothesis invariant tests for a9b4e7c2d615 checkpoint migration, write-guard, and downgrade."""

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from hypothesis import example, given
from hypothesis import strategies as st
from sqlalchemy import text

from lib.db.models.task import Task
from lib.script.reference_video.execution_checkpoint import VideoResumeState, classify_video_resume_state
from tests.integration.server.services.tasks.video_recovery_support import storyboard_checkpoint_json

pytestmark = pytest.mark.invariant

_PROJECT_ROOT = Path(__file__).resolve().parents[4]
_MIGRATION_PATH = _PROJECT_ROOT / "alembic" / "versions" / "a9b4e7c2d615_unify_1_0_schema_types_json_and_timestamps.py"


def _load_unification_module() -> Any:
    spec = importlib.util.spec_from_file_location("a9b4e7c2d615_unify_1_0_schema_types", _MIGRATION_PATH)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MIGRATION = _load_unification_module()
_TASKS_SPEC = next(spec for spec in _MIGRATION._TABLE_SPECS if spec.name == "tasks")
_CHECKPOINT_COL = next(col for col in _TASKS_SPEC.columns if col.name == "execution_checkpoint_json")

_VALID_CP_DICT = storyboard_checkpoint_json("inv-task", provider_id="ark", endpoint_guard=None)
_VALID_CP_TEXT = json.dumps(_VALID_CP_DICT)
_DOUBLE_ENCODED_CP_TEXT = json.dumps(_VALID_CP_TEXT)
_TRIPLE_ENCODED_CP_TEXT = json.dumps(_DOUBLE_ENCODED_CP_TEXT)

_CHECKPOINT_STRATEGY = st.one_of(
    st.none(),
    st.sampled_from(
        [
            _VALID_CP_TEXT,
            _DOUBLE_ENCODED_CP_TEXT,
            _TRIPLE_ENCODED_CP_TEXT,
            "",
            " ",
            "   ",
            "\t",
            "\n",
            "\r\n\t ",
            "{broken",
            "[1, 2",
            "NaN",
            "Infinity",
            "-Infinity",
            '{"a": NaN}',
            "[Infinity]",
            "null",
            "{}",
            "[]",
            "123",
            "true",
            '"plain-string"',
            '{"kind": "unknown"}',
            '{"__legacy_malformed_text__": "keep", "extra": 1}',
            '{"__legacy_malformed_text__": 123}',
        ]
    ),
    st.text(min_size=0, max_size=60),
)


def _is_valid_strict_json(raw: str) -> tuple[bool, object]:
    try:
        return True, json.loads(raw, parse_constant=_MIGRATION._reject_non_finite)
    except ValueError:
        return False, None


def _base_task_row(checkpoint_value: object) -> dict[str, Any]:
    return {
        "task_id": "inv-task",
        "task_type": "video",
        "project_name": "demo",
        "resource_id": "E1S01",
        "script_file": "scripts/episode_1.json",
        "provider_job_id": "job-inv",
        "execution_checkpoint_json": checkpoint_value,
    }


@given(raw_checkpoint=_CHECKPOINT_STRATEGY)
@example(raw_checkpoint=None)
@example(raw_checkpoint=_VALID_CP_TEXT)
@example(raw_checkpoint=_DOUBLE_ENCODED_CP_TEXT)
@example(raw_checkpoint="")
@example(raw_checkpoint="   ")
@example(raw_checkpoint="\t")
@example(raw_checkpoint="{broken")
@example(raw_checkpoint="NaN")
@example(raw_checkpoint='{"x": Infinity}')
@example(raw_checkpoint="null")
def test_checkpoint_upgrade_write_guard_and_downgrade_invariants(raw_checkpoint: str | None) -> None:
    """For arbitrary legacy checkpoint text:
    1. Never promotes a pre-upgrade unrecoverable checkpoint to READY.
    2. Never reopens the once-only IS NULL write guard for any non-NULL input.
    3. Downgrade restores every non-NULL malformed text byte-for-byte.
    """
    if raw_checkpoint is None:
        is_strict_json = False
        pre_state = VideoResumeState.IDENTITY_UNRECOVERABLE
    else:
        is_strict_json, pre_decoded = _is_valid_strict_json(raw_checkpoint)
        if is_strict_json:
            pre_state, _ = classify_video_resume_state(_base_task_row(pre_decoded))
        else:
            pre_state = VideoResumeState.IDENTITY_UNRECOVERABLE

    engine = sa.create_engine("sqlite:///:memory:")
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE tasks ("
                    "task_id VARCHAR PRIMARY KEY, "
                    "task_type VARCHAR NOT NULL, "
                    "status VARCHAR NOT NULL, "
                    "provider_job_id VARCHAR, "
                    "execution_checkpoint_json TEXT)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO tasks (task_id, task_type, status, provider_job_id, execution_checkpoint_json) "
                    "VALUES ('inv-task', 'video', 'running', NULL, :cp)"
                ),
                {"cp": raw_checkpoint},
            )
            _MIGRATION._sanitize_sqlite_json_column(conn, "tasks", _CHECKPOINT_COL)

            # Invariant 1: Post-upgrade JSON load via SQLAlchemy sa.JSON() never promotes unrecoverable -> READY.
            decoded_after_upgrade = conn.execute(
                sa.select(Task.execution_checkpoint_json).where(Task.task_id == "inv-task")
            ).scalar_one()
            post_state, _ = classify_video_resume_state(_base_task_row(decoded_after_upgrade))
            if pre_state is not VideoResumeState.READY:
                assert post_state is VideoResumeState.IDENTITY_UNRECOVERABLE
            else:
                assert post_state is VideoResumeState.READY

            # Invariant 3 (checked before write-guard mutation): Downgrade restores malformed text byte-for-byte.
            conn.execute(
                text(
                    "INSERT INTO tasks (task_id, task_type, status, provider_job_id, execution_checkpoint_json) "
                    "SELECT 'inv-downgrade', task_type, status, provider_job_id, execution_checkpoint_json "
                    "FROM tasks WHERE task_id = 'inv-task'"
                )
            )

            # Invariant 2: Once-only IS NULL write guard stays closed for every non-NULL input and open for NULL.
            guard_result = conn.execute(
                sa.update(Task)
                .where(
                    Task.task_id == "inv-task",
                    Task.task_type.in_(("video", "reference_video")),
                    Task.status == "running",
                    Task.execution_checkpoint_json.is_(None),
                    Task.provider_job_id.is_(None),
                )
                .values(execution_checkpoint_json={"attempt": "second"})
            )
            expected_writes = 1 if raw_checkpoint is None else 0
            assert guard_result.rowcount == expected_writes

            _MIGRATION._unwrap_sqlite_legacy_malformed_json_column(conn, "tasks", _CHECKPOINT_COL)
            restored = conn.execute(
                text("SELECT execution_checkpoint_json FROM tasks WHERE task_id = 'inv-downgrade'")
            ).scalar_one()
            if raw_checkpoint is None:
                assert restored is None
            elif not is_strict_json:
                assert restored == raw_checkpoint
    finally:
        engine.dispose()
