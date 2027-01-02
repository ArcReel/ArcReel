"""宫格分镜工具（grid_generation / split_grids）的 handler 行为：经声明入口调用，断言 ``ToolOutcome``。"""

import asyncio
from typing import Any

from lib.generation.generation_queue_client import BatchTaskResult, TaskWaitTimeoutError, WorkerOfflineError
from tests.integration.server.agent_tool_support import (
    ToolHarness,
    read_generation_result,
    run_declared_tool,
)


def _fake_grid_waiter(enqueue, wait=None):
    """与 ``batch_enqueue_and_wait`` 同序：先逐个入队，入队阶段结束调用 ``on_enqueued``，再逐个等待。"""

    async def _waiter(*, project_name, specs, on_enqueued=None, **_kwargs):
        successes: list[BatchTaskResult] = []
        failures: list[BatchTaskResult] = []
        queued: list[tuple[Any, dict[str, Any]]] = []
        for spec in specs:
            try:
                task = await enqueue(
                    project_name=project_name,
                    task_type=spec.task_type,
                    media_type=spec.media_type,
                    resource_id=spec.resource_id,
                    payload=spec.payload,
                    script_file=spec.script_file,
                    source=spec.source,
                )
            except Exception as exc:
                failures.append(
                    BatchTaskResult(resource_id=spec.resource_id, task_id="", status="failed", error=str(exc))
                )
                continue
            queued.append((spec, task))
        if on_enqueued is not None:
            on_enqueued()
        for spec, queued_task in queued:
            assert wait is not None
            try:
                task = await wait(queued_task["task_id"])
            except Exception as exc:
                failures.append(
                    BatchTaskResult(
                        resource_id=spec.resource_id,
                        task_id=queued_task["task_id"],
                        status="interrupted"
                        if isinstance(exc, (TaskWaitTimeoutError, WorkerOfflineError))
                        else "failed",
                        error=str(exc),
                    )
                )
                continue
            result = BatchTaskResult(
                resource_id=spec.resource_id,
                task_id=queued_task["task_id"],
                status=str(task.get("status")),
                result=task.get("result") or {},
                error=task.get("error_message"),
                task=task,
            )
            (successes if result.status == "succeeded" else failures).append(result)
        return successes, failures

    return _waiter


async def test_grid_generation_wait_timeout_is_reported_as_interrupted_not_failed(fake_ctx: ToolHarness) -> None:
    """宫格工具经共享 batch waiter 等待时，同样不能把等待被
    打断（任务可能仍在跑）报成终态失败——那会诱导调用方重试、造成重复付费提交。"""
    from lib.generation.generation_queue_client import TaskWaitTimeoutError

    fake_ctx.pm.project_payload["generation_mode"] = "storyboard"
    fake_ctx.pm.script_payload["segments"] = [{"segment_id": f"E1S0{i}", "image_prompt": "p"} for i in range(1, 5)]

    async def fake_enqueue(
        *, project_name, task_type, media_type, resource_id, payload, script_file, source, **_kwargs
    ):
        return {"task_id": "t1"}

    async def fake_wait(_task_id: str, **_kwargs: Any) -> dict[str, Any]:
        raise TaskWaitTimeoutError("wait timed out before a terminal state")

    batch_waiter = _fake_grid_waiter(fake_enqueue, fake_wait)

    out = await run_declared_tool(
        "submit_generation",
        fake_ctx,
        {"target": "storyboards", "episode_id": 1, "storyboard_method": "grid"},
        batch_waiter=batch_waiter,
    )

    result = read_generation_result(out)
    assert result.succeeded == []
    assert result.failed == ["E1S01", "E1S02", "E1S03", "E1S04"]
    item = result.items[0]
    assert item.task_state.value == "interrupted"
    assert item.problem is not None
    assert item.problem.code == "generation_task_interrupted"
    assert item.problem.action == "wait_for_task"


def _enable_grid(fake_ctx: ToolHarness, *, groups: int = 1, per_group: int = 4) -> list[str]:
    """开启宫格装配并铺 ``groups`` 个分组的分镜，返回分镜 ID。"""
    fake_ctx.pm.project_payload["generation_mode"] = "storyboard"
    if groups > 1:
        fake_ctx.pm.project_payload["scenes"] = {"室外": {"description": "街道", "scene_sheet": "scenes/street.png"}}
        from lib.artifacts.artifact_manifest import ArtifactKey
        from tests.integration.server.services.tasks.generation_tasks_support import register_stale_visual_claim

        path = fake_ctx.project_path / "scenes/street.png"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"street")
        register_stale_visual_claim(
            fake_ctx.project_path, ArtifactKey.asset_sheet("scene", "室外"), "scenes/street.png"
        )
    segments: list[dict[str, Any]] = [
        {
            "segment_id": f"E1S{g * per_group + i + 1:02d}",
            "image_prompt": "p",
            "scenes": ["室外"] if g else [],
        }
        for g in range(groups)
        for i in range(per_group)
    ]
    fake_ctx.pm.script_payload["segments"] = segments
    return [segment["segment_id"] for segment in segments]


def _saved_grid(fake_ctx: ToolHarness, scene_ids: list[str], *, status: str) -> Any:
    from lib.script.grid.grid_manager import GridManager
    from lib.script.grid.models import GridGeneration

    grid = GridGeneration.create(
        episode=1,
        script_file="episode_1.json",
        scene_ids=scene_ids,
        rows=2,
        cols=2,
        grid_size="grid_4",
        provider="",
        model="",
        video_aspect_ratio="9:16",
    )
    grid.status = status
    gm = GridManager(fake_ctx.project_path)
    if status == "completed":
        grid.grid_image_path = f"grids/{grid.id}.png"
        gm.image_path(grid.id).write_bytes(b"png")
    gm.save(grid)
    return grid


async def test_cross_scene_grid_awaits_split_once_but_skips_every_shot(fake_ctx: ToolHarness) -> None:
    from lib.artifacts.artifact_manifest import ArtifactKey
    from tests.integration.server.services.tasks.generation_tasks_support import register_stale_visual_claim

    ids = _enable_grid(fake_ctx, groups=2, per_group=2)
    grid = _saved_grid(fake_ctx, ids, status="completed")
    register_stale_visual_claim(fake_ctx.project_path, ArtifactKey.episode_grid(1, grid.id), grid.grid_image_path)

    out = await run_declared_tool(
        "submit_generation",
        fake_ctx,
        {"target": "storyboards", "episode_id": 1, "storyboard_method": "grid"},
    )

    assert [item.unit_id for item in read_generation_result(out).skipped] == ids
    assert out.value["grid_ids_awaiting_split"] == [grid.id]


def _queue_backed_enqueue(fake_ctx: ToolHarness, enqueued: list[str]):
    """入队落到测试队列（worker 不认领 image lane，任务一直 queued），规划时能探测到在途任务。"""

    async def enqueue(**kwargs: Any) -> dict[str, Any]:
        enqueued.append(kwargs["resource_id"])
        return await fake_ctx.queue.enqueue_task(**kwargs, user_id=fake_ctx.caller.user_id)

    return enqueue


async def test_concurrent_submissions_share_one_grid_instead_of_paying_twice(fake_ctx: ToolHarness) -> None:
    """两次提交同时替换同一条已无人处理的记录：后者等前者入队后再规划，沿用它的宫格。"""
    from lib.script.grid.grid_manager import GridManager

    scene_ids = _enable_grid(fake_ctx)
    abandoned = _saved_grid(fake_ctx, scene_ids, status="pending")
    enqueued: list[str] = []

    async def fake_wait(_task_id: str, **_kwargs: Any) -> dict[str, Any]:
        return {"status": "succeeded"}

    batch_waiter = _fake_grid_waiter(_queue_backed_enqueue(fake_ctx, enqueued), fake_wait)
    outs = await asyncio.gather(
        run_declared_tool(
            "submit_generation",
            fake_ctx,
            {"target": "storyboards", "episode_id": 1, "storyboard_method": "grid"},
            batch_waiter=batch_waiter,
        ),
        run_declared_tool(
            "submit_generation",
            fake_ctx,
            {"target": "storyboards", "episode_id": 1, "storyboard_method": "grid"},
            batch_waiter=batch_waiter,
        ),
    )

    (grid,) = GridManager(fake_ctx.project_path).list_all()
    assert grid.id != abandoned.id
    assert enqueued == [grid.id, grid.id]
    assert [read_generation_result(out).succeeded for out in outs] == [scene_ids, scene_ids]
    assert sum("沿用已在生成中的任务（未重复提交）" in out.value["summary"] for out in outs) == 1


async def test_a_submission_does_not_hold_back_others_while_its_grid_generates(fake_ctx: ToolHarness) -> None:
    """入队完成即离开提交临界区：前一张联合图还在生成，同一项目的下一次提交照常规划、沿用它。"""
    scene_ids = _enable_grid(fake_ctx)
    enqueued: list[str] = []
    first_enqueued = asyncio.Event()
    second_done = asyncio.Event()

    async def fake_wait(_task_id: str, **_kwargs: Any) -> dict[str, Any]:
        if not first_enqueued.is_set():
            first_enqueued.set()
            await asyncio.wait_for(second_done.wait(), timeout=5)
        return {"status": "succeeded"}

    batch_waiter = _fake_grid_waiter(_queue_backed_enqueue(fake_ctx, enqueued), fake_wait)
    first = asyncio.create_task(
        run_declared_tool(
            "submit_generation",
            fake_ctx,
            {"target": "storyboards", "episode_id": 1, "storyboard_method": "grid"},
            batch_waiter=batch_waiter,
        )
    )
    await asyncio.wait_for(first_enqueued.wait(), timeout=5)
    second = await asyncio.wait_for(
        run_declared_tool(
            "submit_generation",
            fake_ctx,
            {"target": "storyboards", "episode_id": 1, "storyboard_method": "grid"},
            batch_waiter=batch_waiter,
        ),
        timeout=5,
    )
    second_done.set()

    assert read_generation_result(second).succeeded == scene_ids
    assert "沿用已在生成中的任务（未重复提交）" in second.value["summary"]
    assert read_generation_result(await first).succeeded == scene_ids
    assert len(set(enqueued)) == 1


async def test_grid_planner_rejects_same_group_resolution_mismatch_and_isolates_group_cache(
    fake_ctx: ToolHarness, monkeypatch
) -> None:
    """同组混用分辨率必须拒绝而不是静默拆分；跨分组缓存按 (model, resolution) 隔离大图门控。"""
    import pytest

    from lib.script.shot_models import GridImageModelMismatch
    from server.services.grid import grid_submission

    _enable_grid(fake_ctx, groups=1, per_group=2)
    fake_ctx.pm.script_payload["segments"][0]["image_resolution"] = "2K"
    fake_ctx.pm.script_payload["segments"][1]["image_resolution"] = "4K"

    async def fake_gate(effective: dict[str, Any], **_kwargs: Any) -> bool:
        return effective.get("_target_image_resolution") == "4K"

    async def no_active(_grid_ids: list[str]) -> set[str]:
        return set()

    monkeypatch.setattr(grid_submission, "resolve_large_grid_allowed", fake_gate)

    async def plan_submission(scene_ids: list[str] | None = None):
        async with grid_submission.grid_submission_section("demo") as section:
            return await grid_submission.plan_grid_submission(
                project=fake_ctx.pm.project_payload,
                project_path=fake_ctx.project_path,
                script=fake_ctx.pm.script_payload,
                script_file="episode_1.json",
                episode=1,
                scene_ids=scene_ids,
                missing_only=False,
                section=section,
                active_grid_tasks=no_active,
                large_grid_gate=fake_gate,
            )

    with pytest.raises(GridImageModelMismatch) as exc_info:
        await plan_submission(["E1S01", "E1S02"])
    assert exc_info.value.key == "grid_image_config_mismatch"

    _enable_grid(fake_ctx, groups=1, per_group=10)
    for idx, seg in enumerate(fake_ctx.pm.script_payload["segments"]):
        seg["image_resolution"] = "2K" if idx < 9 else "4K"

    with pytest.raises(GridImageModelMismatch) as exc_9_plus_1:
        await plan_submission()
    assert exc_9_plus_1.value.key == "grid_image_config_mismatch"

    _enable_grid(fake_ctx, groups=2, per_group=10)
    for idx, seg in enumerate(fake_ctx.pm.script_payload["segments"]):
        seg["image_resolution"] = "4K" if idx < 10 else "2K"

    plan = await plan_submission()
    chunk_sizes_by_group: dict[int, list[int]] = {}
    for chunk in plan.chunks:
        chunk_sizes_by_group.setdefault(chunk.group_index, []).append(len(chunk.scene_ids))
    assert chunk_sizes_by_group[0] == [10]
    assert max(chunk_sizes_by_group[1]) <= 9
    assert sum(chunk_sizes_by_group[1]) == 10


async def _submit_auto_grid(fake_ctx: ToolHarness, monkeypatch, casts: list[str]):
    from lib.artifacts.artifact_manifest import ArtifactKey
    from server.services.grid import grid_submission
    from tests.integration.server.services.tasks.generation_tasks_support import register_stale_visual_claim

    _enable_grid(fake_ctx, per_group=len(casts))
    for kind, names in (("scene", ["客厅"]), ("character", ["甲", "乙", "丙", "丁"])):
        folder = f"{kind}s"
        (fake_ctx.project_path / folder).mkdir(exist_ok=True)
        for name in names:
            path = f"{folder}/{name}.png"
            fake_ctx.pm.project_payload[folder][name] = {"description": name, f"{kind}_sheet": path}
            (fake_ctx.project_path / path).write_bytes(b"sheet")
            register_stale_visual_claim(fake_ctx.project_path, ArtifactKey.asset_sheet(kind, name), path)
    for shot, cast in zip(fake_ctx.pm.script_payload["segments"], casts, strict=True):
        shot.update(scenes=["客厅"], characters_in_segment=list(cast))

    async def image_limit(*_args):
        return 4, "local"

    monkeypatch.setattr(grid_submission, "reference_image_limit", image_limit)
    queued: list[list[str]] = []

    async def enqueue(*, payload, resource_id, **_kwargs):
        queued.append(payload["scene_ids"])
        return {"task_id": resource_id}

    async def wait(_task_id):
        return {"status": "succeeded"}

    out = await run_declared_tool(
        "submit_generation",
        fake_ctx,
        {"target": "storyboards", "episode_id": 1, "storyboard_method": "grid"},
        batch_waiter=_fake_grid_waiter(enqueue, wait),
    )
    return queued, read_generation_result(out)


async def test_auto_grid_splits_at_unique_reference_limit(fake_ctx: ToolHarness, monkeypatch) -> None:
    queued, result = await _submit_auto_grid(fake_ctx, monkeypatch, ["甲", "甲乙", "丙", "丁"])
    assert queued == [["E1S01", "E1S02", "E1S03"], ["E1S04"]]
    assert result.succeeded == ["E1S01", "E1S02", "E1S03", "E1S04"]


async def test_auto_grid_blocks_only_the_oversized_shot(fake_ctx: ToolHarness, monkeypatch) -> None:
    queued, result = await _submit_auto_grid(fake_ctx, monkeypatch, ["甲", "甲乙丙丁", "乙", "丙"])
    assert queued == [["E1S01"], ["E1S03", "E1S04"]]
    assert result.succeeded == ["E1S01", "E1S03", "E1S04"]
    assert result.blocked == ["E1S02"]
    problem = next(item.problem for item in result.items if item.unit_id == "E1S02")
    assert problem is not None
    assert problem.code == "image_reference_images_exceeded"
    assert (problem.params["count"], problem.params["limit"]) == (5, 4)


async def test_grid_capabilities_split_only_the_group_using_references(fake_ctx: ToolHarness, monkeypatch):
    from server.services.project import orientation

    ids = _enable_grid(fake_ctx, groups=2, per_group=10)

    async def resolution_gate(project, *, bucket="t2i"):
        return bucket == "t2i"

    monkeypatch.setattr(orientation, "resolve_large_grid_allowed", resolution_gate)
    result = await run_declared_tool(
        "get_model_capabilities", fake_ctx, {"media_type": "grid", "episode": 1, "script": "episode_1.json"}
    )
    assert result.problem is None
    chunks = result.value["grid"]["reference_inputs"]
    assert [chunk["scene_ids"] for chunk in chunks] == [ids[:10], ids[10:19], ids[19:]]
    assert [chunk["count"] for chunk in chunks] == [0, 1, 1]


async def test_list_grids_distinguishes_corrupt_record_from_invalid_id(fake_ctx: ToolHarness) -> None:
    grid = _saved_grid(fake_ctx, _enable_grid(fake_ctx), status="failed")
    record = fake_ctx.project_path / "grids" / f"{grid.id}.json"
    await asyncio.to_thread(record.write_text, "{", encoding="utf-8")

    invalid = await run_declared_tool("list_grids", fake_ctx, {"grid_id": "bad"})
    corrupt = await run_declared_tool("list_grids", fake_ctx, {"grid_id": grid.id})
    assert invalid.problem is not None
    assert invalid.problem.code == "grid_not_found"
    assert corrupt.problem is not None
    assert corrupt.problem.code == "internal_error"
