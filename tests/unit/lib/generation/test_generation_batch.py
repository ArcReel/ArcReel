"""``build_generation_batch_read_model``：持久化批次到共享结果契约的终态换算。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from lib.artifacts.artifact_manifest import ArtifactComparison, ArtifactKey, ArtifactStatus
from lib.generation.generation_batch import (
    EpisodePlanningTerminalPayload,
    FinalCutTerminalPayload,
    GenerationBatchBlockedItem,
    GenerationBatchRequestedItem,
    GenerationBatchRequestSnapshot,
    JianyingDraftTerminalPayload,
    MediaBatchTerminalPayload,
    ScriptAuthoringTerminalPayload,
    build_generation_batch_admission,
    build_generation_batch_read_model,
)
from lib.generation.generation_result import (
    GenerationAction,
    GenerationCandidate,
    GenerationItemState,
    GenerationProblemCode,
    GenerationResultBuilder,
    GenerationSelectionMode,
    GenerationTargetState,
    GenerationWarning,
)
from lib.generation.task_failure import encode_failure


def _batch(*unit_ids: str) -> dict[str, Any]:
    return {
        "batch_id": "batch-1",
        "project_name": "demo",
        "operation": "generate_storyboards",
        "created_at": "2026-01-01T00:00:00Z",
        "requested": GenerationBatchRequestSnapshot(
            selection=GenerationSelectionMode.EXPLICIT,
            requested=[GenerationBatchRequestedItem(unit_id=unit_id) for unit_id in unit_ids],
        ).model_dump(mode="json"),
        "blocked": [],
    }


def _succeeded(unit_id: str, result: dict[str, Any]) -> dict[str, Any]:
    return {
        "unit_id": unit_id,
        "task_id": f"task-{unit_id}",
        "task_type": "storyboard",
        "status": "succeeded",
        "deduped": False,
        "result": result,
    }


def _replacement_batch() -> dict[str, Any]:
    batch = _batch("E1S01")
    batch["requested"] = GenerationBatchRequestSnapshot(
        selection=GenerationSelectionMode.EXPLICIT,
        requested=[
            GenerationBatchRequestedItem(
                unit_id="E1S01",
                artifact_key=ArtifactKey.episode_grid(1, "grid-1").encode(),
                artifact_path="grids/grid-1.png",
                prior_artifact_key=ArtifactKey.episode_storyboard(1, "E1S01").encode(),
                prior_artifact_path="storyboards/E1S01-old.png",
                prior_artifact_status=ArtifactStatus.STALE,
            )
        ],
    ).model_dump(mode="json")
    return batch


def test_admission_persists_the_prior_artifact_separately_from_the_candidate() -> None:
    storyboard_key = ArtifactKey.episode_storyboard(1, "E1S01")
    snapshot, _blocked = build_generation_batch_admission(
        preflight=GenerationResultBuilder("generate_grid", GenerationSelectionMode.EXPLICIT).build(),
        pending_ids=["E1S01"],
        states={
            "E1S01": GenerationTargetState(
                candidate=GenerationCandidate(
                    unit_id="E1S01",
                    artifact_key=ArtifactKey.episode_grid(1, "grid-1"),
                    artifact_path="grids/grid-1.png",
                ),
                prior_artifact_key=storyboard_key,
                prior_artifact_path="storyboards/E1S01-old.png",
                prior_artifact_status=ArtifactStatus.STALE,
            )
        },
    )

    requested = snapshot.requested[0]
    assert requested.artifact_key == ArtifactKey.episode_grid(1, "grid-1").encode()
    assert requested.artifact_path == "grids/grid-1.png"
    assert requested.prior_artifact_key == storyboard_key.encode()
    assert requested.prior_artifact_path == "storyboards/E1S01-old.png"
    assert requested.prior_artifact_status is ArtifactStatus.STALE


@pytest.mark.parametrize("task_status", ["failed", "cancelled", None])
def test_failed_or_unstarted_replacement_reports_the_prior_artifact(task_status: str | None) -> None:
    tasks = (
        []
        if task_status is None
        else [
            {
                "unit_id": "E1S01",
                "task_id": "task-E1S01",
                "task_type": "grid",
                "status": task_status,
                "deduped": False,
                "error_message": "provider failed",
            }
        ]
    )

    read = build_generation_batch_read_model(_replacement_batch(), tasks, queue_depth={})

    assert read.generation_result is not None
    item = read.generation_result.items[0]
    assert item.artifact_key == ArtifactKey.episode_storyboard(1, "E1S01").encode()
    assert item.artifact_path == "storyboards/E1S01-old.png"
    assert item.artifact_status is ArtifactStatus.STALE


def test_failed_replacement_reobserves_the_prior_artifact_with_a_resolver() -> None:
    storyboard_key = ArtifactKey.episode_storyboard(1, "E1S01")

    class _Resolver:
        def compare(self, key: ArtifactKey, *, artifact_path: str) -> ArtifactComparison:
            assert key == storyboard_key
            assert artifact_path == "storyboards/E1S01-old.png"
            return ArtifactComparison(status=ArtifactStatus.CURRENT, artifact_path=artifact_path)

    read = build_generation_batch_read_model(
        _replacement_batch(),
        [
            {
                "unit_id": "E1S01",
                "task_id": "task-E1S01",
                "task_type": "grid",
                "status": "failed",
                "deduped": False,
                "error_message": "provider failed",
            }
        ],
        queue_depth={},
        resolver=_Resolver(),
    )

    assert read.generation_result is not None
    assert read.generation_result.items[0].artifact_status is ArtifactStatus.CURRENT


def test_successful_replacement_keeps_reporting_the_generated_candidate() -> None:
    grid_key = ArtifactKey.episode_grid(1, "grid-1")

    class _Resolver:
        def compare(self, key: ArtifactKey, *, artifact_path: str) -> ArtifactComparison:
            assert key == grid_key
            assert artifact_path == "grids/grid-1.png"
            return ArtifactComparison(status=ArtifactStatus.CURRENT, artifact_path=artifact_path)

    read = build_generation_batch_read_model(
        _replacement_batch(),
        [_succeeded("E1S01", {"file_path": "grids/grid-1.png"})],
        queue_depth={},
        resolver=_Resolver(),
    )

    assert read.generation_result is not None
    item = read.generation_result.items[0]
    assert item.artifact_key == grid_key.encode()
    assert item.artifact_path == "grids/grid-1.png"
    assert item.artifact_status is ArtifactStatus.CURRENT


def test_deleted_target_reports_the_trash_instead_of_the_requested_artifact() -> None:
    read = build_generation_batch_read_model(
        _replacement_batch(),
        [_succeeded("E1S01", {"file_path": None, "target_deleted": True, "trash_record_id": "trash-1"})],
        queue_depth={},
    )

    assert read.generation_result is not None
    assert read.generation_result.succeeded == []
    assert read.generation_result.failed == ["E1S01"]
    [item] = read.generation_result.items
    assert item.task_state == "succeeded"
    assert item.artifact_path is None
    assert item.artifact_key is None
    assert item.artifact_status is ArtifactStatus.MISSING
    assert item.problem is not None
    assert item.problem.code == GenerationProblemCode.TARGET_DELETED
    assert item.problem.action is GenerationAction.NONE
    assert item.problem.params == {"trash_record_id": "trash-1"}


def test_terminal_result_carries_the_worker_warnings_of_succeeded_items() -> None:
    """MCP 调用方从持久化批次读到的终态结果与内嵌等待路径一样带 worker warnings。"""

    clamp = {"key": "ref_too_many_images", "params": {"count": 8, "model": "viduq2", "max_count": 7}}
    read = build_generation_batch_read_model(
        _batch("E1S01", "E1S02"),
        [
            _succeeded("E1S01", {"file_path": "storyboards/scene_E1S01.png", "warnings": [clamp]}),
            _succeeded("E1S02", {"file_path": "storyboards/scene_E1S02.png"}),
        ],
        queue_depth={},
    )

    assert read.done is True
    assert read.generation_result is not None
    items = {item.unit_id: item for item in read.generation_result.items}
    assert items["E1S01"].state is GenerationItemState.SUCCEEDED
    assert items["E1S01"].warnings == [GenerationWarning(key="ref_too_many_images", params=clamp["params"])]
    assert items["E1S02"].warnings == []


def test_terminal_result_keeps_the_worker_warnings_of_a_post_processing_failure() -> None:
    """任务成功、后处理失败的条目同样带 worker warnings：裁剪提示不随失败一起消失。"""

    clamp = {"key": "ref_too_many_images", "params": {"count": 8, "model": "viduq2", "max_count": 7}}
    read = build_generation_batch_read_model(
        _batch("E1S01"),
        [
            _succeeded(
                "E1S01",
                {
                    "warnings": [clamp],
                    "unit_results": {
                        "E1S01": {
                            "problem": {
                                "code": "generation_post_processing_failed",
                                "detail": "联合图已生成，但切分落格失败（不要重新生成）",
                                "action": "none",
                            }
                        }
                    },
                },
            )
        ],
        queue_depth={},
    )

    assert read.generation_result is not None
    item = read.generation_result.items[0]
    assert item.state is GenerationItemState.FAILED
    assert item.warnings == [GenerationWarning(key="ref_too_many_images", params=clamp["params"])]


def test_a_member_held_back_by_a_failed_in_batch_dependency_reports_that_dependency() -> None:
    """同批前置成员失败时，后继成员从未执行：报「依赖未成功」并点名前置成员，而不是泛化的级联失败。"""

    batch = _batch("character/张三", "character/张三/黑衣")
    batch["requested"] = GenerationBatchRequestSnapshot(
        selection=GenerationSelectionMode.MISSING_ONLY,
        requested=[
            GenerationBatchRequestedItem(unit_id="character/张三"),
            GenerationBatchRequestedItem(unit_id="character/张三/黑衣", depends_on="character/张三"),
        ],
    ).model_dump(mode="json")
    owner_failure = "[provider_rejected] " + json.dumps({"detail": "bad prompt"})
    read = build_generation_batch_read_model(
        batch,
        [
            {
                "unit_id": "character/张三",
                "task_id": "task-owner",
                "task_type": "character",
                "status": "failed",
                "deduped": False,
                "error_message": owner_failure,
            },
            {
                "unit_id": "character/张三/黑衣",
                "task_id": "task-derivative",
                "task_type": "character_derivative",
                "status": "failed",
                "deduped": False,
                "error_message": encode_failure(
                    "cascade_blocked_dependency", dependency_task_id="task-owner", reason=owner_failure
                ),
            },
        ],
        queue_depth={},
    )

    assert read.generation_result is not None
    items = {item.unit_id: item for item in read.generation_result.items}
    assert items["character/张三"].problem is not None
    assert items["character/张三"].problem.code == "provider_rejected"
    held = items["character/张三/黑衣"].problem
    assert held is not None
    assert held.code == GenerationProblemCode.DEPENDENCY_FAILED
    assert held.action is GenerationAction.GENERATE_DEPENDENCY
    assert held.params == {"dependency": "character/张三"}


def test_a_dependency_must_name_a_member_of_the_same_batch() -> None:
    with pytest.raises(ValueError, match="depends on a unit outside this batch"):
        GenerationBatchRequestSnapshot(
            selection=GenerationSelectionMode.MISSING_ONLY,
            requested=[GenerationBatchRequestedItem(unit_id="character/张三/黑衣", depends_on="character/张三")],
        )


def test_submitting_batch_never_resolves_done_even_when_empty_or_partially_settled() -> None:
    empty_batch = {**_batch(), "submission_state": "submitting"}
    empty_read = build_generation_batch_read_model(empty_batch, [], queue_depth={})
    assert empty_read.submission_state == "submitting"
    assert empty_read.done is False
    assert empty_read.poll_after_seconds is not None
    assert empty_read.generation_result is None
    assert empty_read.terminal_payload is None

    partial_batch = {**_batch("E1S01", "E1S02"), "submission_state": "submitting"}
    partial_read = build_generation_batch_read_model(
        partial_batch,
        [_succeeded("E1S01", {"file_path": "storyboards/E1S01.png"})],
        queue_depth={},
    )
    assert partial_read.done is False
    assert [(m.unit_id, m.status) for m in partial_read.members] == [("E1S01", "succeeded"), ("E1S02", "queued")]

    blocked_item = GenerationBatchBlockedItem(
        item={
            "unit_id": "E1S01",
            "state": GenerationItemState.BLOCKED,
            "problem": {"code": "admission_blocked", "detail": "missing prompt", "action": "fix_input"},
        },
        admission={},
    ).model_dump(mode="json")
    all_blocked_submitting = {**_batch("E1S01"), "blocked": [blocked_item], "submission_state": "submitting"}
    assert build_generation_batch_read_model(all_blocked_submitting, [], queue_depth={}).done is False

    all_blocked_submitted = {**all_blocked_submitting, "submission_state": "submitted"}
    settled = build_generation_batch_read_model(all_blocked_submitted, [], queue_depth={})
    assert settled.done is True
    assert isinstance(settled.terminal_payload, MediaBatchTerminalPayload)
    assert settled.terminal_payload.ok is False
    assert settled.terminal_payload.generation_result.blocked == ["E1S01"]


def test_typed_terminal_payload_preserves_script_partial_episode_cursor_and_final_cut_url() -> None:
    script_batch = {**_batch("episode-1"), "operation": "generate_episode_script", "submission_state": "submitted"}
    script_read = build_generation_batch_read_model(
        script_batch,
        [
            {
                "unit_id": "episode-1",
                "task_id": "task-script",
                "task_type": "text_episode_script",
                "status": "succeeded",
                "deduped": False,
                "result": {
                    "message": "部分单元编写完成",
                    "outcome": "partial",
                    "written_ids": ["E1U1"],
                    "failed_units": [{"unit_id": "E1U2", "reason": "timeout"}],
                    "warnings": [{"key": "partial_authoring"}],
                },
            }
        ],
        queue_depth={},
    )
    assert script_read.done is True
    assert isinstance(script_read.terminal_payload, ScriptAuthoringTerminalPayload)
    assert script_read.terminal_payload.status == "partial"
    assert script_read.terminal_payload.outcome == "partial"
    assert script_read.terminal_payload.ok is False
    assert script_read.terminal_payload.written_ids == ["E1U1"]
    assert script_read.terminal_payload.failed_units == [{"unit_id": "E1U2", "reason": "timeout"}]
    assert script_read.terminal_payload.message == "部分单元编写完成"

    plan_batch = {**_batch("episode-plan"), "operation": "plan_episodes", "submission_state": "submitted"}
    plan_read = build_generation_batch_read_model(
        plan_batch,
        [
            {
                "unit_id": "episode-plan",
                "task_id": "task-plan",
                "task_type": "text_episode_plan",
                "status": "succeeded",
                "deduped": False,
                "result": {
                    "message": "已规划 2 集",
                    "episodes": [{"episode": 1, "title": "开场"}, {"episode": 2, "title": "冲突"}],
                    "cursor": {"file": "source/novel.txt", "char_offset": 50000},
                    "source_exhausted": True,
                    "total_planned": 2,
                    "ledger_stats": {"covered_chars": 50000},
                },
            }
        ],
        queue_depth={},
    )
    assert plan_read.done is True
    assert isinstance(plan_read.terminal_payload, EpisodePlanningTerminalPayload)
    assert plan_read.terminal_payload.ok is True
    assert plan_read.terminal_payload.cursor == {"file": "source/novel.txt", "char_offset": 50000}
    assert plan_read.terminal_payload.source_exhausted is True
    assert plan_read.terminal_payload.total_planned == 2

    replan_read = build_generation_batch_read_model(
        plan_batch,
        [
            {
                "unit_id": "episode-plan",
                "task_id": "task-replan",
                "task_type": "text_episode_plan",
                "status": "succeeded",
                "deduped": False,
                "result": {"message": "新的分集方案追加了 2 集，共 5 集。", "planned": 2, "total": 5, "complete": True},
            }
        ],
        queue_depth={},
    )
    assert isinstance(replan_read.terminal_payload, EpisodePlanningTerminalPayload)
    assert replan_read.terminal_payload.total_planned == 5
    assert replan_read.terminal_payload.source_exhausted is True

    fc_batch = {
        **_batch("tl-1.without_narration.burned_subtitles"),
        "operation": "render_final_cut",
        "project_name": "my demo",
    }
    fc_read = build_generation_batch_read_model(
        fc_batch,
        [
            {
                "unit_id": "tl-1.without_narration.burned_subtitles",
                "task_id": "task-fc",
                "task_type": "render_final_cut",
                "status": "succeeded",
                "deduped": False,
                "result": {
                    "file_path": "renders/ep1/final_cut.mp4",
                    "final_cut": {
                        "timeline_id": "tl-1",
                        "revision": 3,
                        "version": 2,
                        "artifact_path": "renders/ep1/final_cut.mp4",
                    },
                },
            }
        ],
        queue_depth={},
    )
    assert fc_read.done is True
    assert isinstance(fc_read.terminal_payload, FinalCutTerminalPayload)
    assert fc_read.terminal_payload.ok is True
    assert fc_read.terminal_payload.download_url == "/api/v1/files/my%20demo/renders/ep1/final_cut.mp4?v=2"

    draft_batch = {**_batch("tl-1.jianying_draft.without_narration"), "operation": "export_jianying_draft"}
    draft_read = build_generation_batch_read_model(
        draft_batch,
        [
            {
                "unit_id": "tl-1.jianying_draft.without_narration",
                "task_id": "task-draft",
                "task_type": "render_jianying_draft",
                "status": "succeeded",
                "deduped": False,
                "result": {"jianying_draft": {"timeline_id": "tl-1", "version": 1, "duration": 12.5}},
            }
        ],
        queue_depth={},
    )
    assert draft_read.done is True
    assert isinstance(draft_read.terminal_payload, JianyingDraftTerminalPayload)
    assert draft_read.terminal_payload.ok is True
    assert draft_read.terminal_payload.jianying_draft == {"timeline_id": "tl-1", "version": 1, "duration": 12.5}
