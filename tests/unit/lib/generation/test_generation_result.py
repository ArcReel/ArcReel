"""生成批次的失败汇总与操作提示。"""

import pytest

from lib.generation.generation_queue_client import BatchTaskResult
from lib.generation.generation_result import (
    GenerationAction,
    GenerationResultBuilder,
    GenerationSelectionMode,
    problem_from_task_failure,
    record_batch_outcomes,
    render_generation_result,
)
from lib.generation.task_failure import encode_failure


def test_single_pass_failures_keep_dependency_and_batch_status():
    builder = GenerationResultBuilder("generate_videos", GenerationSelectionMode.EXPLICIT)
    failures = (BatchTaskResult(unit_id, "", "failed") for unit_id in ("child", "parent"))
    record_batch_outcomes(builder, successes=(), failures=failures, dependencies={"child": "parent"})
    result = builder.build()
    assert not result.ok
    assert result.failed == ["child", "parent"]
    child, parent = result.items
    assert child.problem
    assert child.problem.action == GenerationAction.GENERATE_DEPENDENCY
    assert parent.problem
    assert parent.problem.action == GenerationAction.RETRY


@pytest.mark.parametrize("code", ["video_draft_unsupported", "video_draft_resolution_unsupported"])
def test_invalid_video_draft_requires_input_change(code):
    problem = problem_from_task_failure(encode_failure(code))
    assert problem.action == GenerationAction.FIX_INPUT


@pytest.mark.parametrize("code", ["provider_rejected", "artifact_download_failed"])
def test_submission_alone_does_not_promise_recovery(code):
    builder = GenerationResultBuilder("generate_videos", GenerationSelectionMode.EXPLICIT)
    failure = BatchTaskResult(
        "unit",
        "task",
        "failed",
        error=encode_failure(code),
        task={"provider_id": "ark", "provider_job_id": "job"},
    )
    record_batch_outcomes(builder, successes=(), failures=[failure])
    summary = render_generation_result(builder.build())
    assert "供应商已提交" in summary
    assert "可恢复" not in summary
    assert ("重试下载" in summary) == (code == "artifact_download_failed")
