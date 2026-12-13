"""宫格分镜工具（generate_grid / split_grids）的 handler 行为：经声明入口调用，断言 ``ToolOutcome``。"""

import asyncio
from typing import Any

from lib.generation.generation_queue_client import BatchTaskResult, is_interrupted_wait_error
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
            try:
                task = await wait(queued_task["task_id"])
            except Exception as exc:
                failures.append(
                    BatchTaskResult(
                        resource_id=spec.resource_id,
                        task_id=queued_task["task_id"],
                        status="interrupted" if is_interrupted_wait_error(exc) else "failed",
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


async def test_generate_grid_wait_timeout_is_reported_as_interrupted_not_failed(fake_ctx: ToolHarness) -> None:
    """宫格工具经共享 batch waiter 等待时，同样不能把等待被
    打断（任务可能仍在跑）报成终态失败——那会诱导调用方重试、造成重复付费提交。"""
    from lib.generation.generation_queue_client import TaskWaitTimeoutError

    fake_ctx.pm.project_payload["generation_mode"] = "storyboard"
    fake_ctx.pm.script_payload["segments"] = [
        {"segment_id": f"E1S0{i}", "image_prompt": "p", "segment_break": False} for i in range(1, 5)
    ]

    async def fake_enqueue(
        *, project_name, task_type, media_type, resource_id, payload, script_file, source, **_kwargs
    ):
        return {"task_id": "t1"}

    async def fake_wait(_task_id: str, **_kwargs: Any) -> dict[str, Any]:
        raise TaskWaitTimeoutError("wait timed out before a terminal state")

    batch_waiter = _fake_grid_waiter(fake_enqueue, fake_wait)

    out = await run_declared_tool("generate_grid", fake_ctx, {"script": "episode_1.json"}, batch_waiter=batch_waiter)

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
    segments = [
        {
            "segment_id": f"E1S{g * per_group + i + 1:02d}",
            "image_prompt": "p",
            "segment_break": i == 0 and g > 0,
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


async def test_regenerate_grid_rejects_mixed_models_before_reset(fake_ctx: ToolHarness) -> None:
    from dataclasses import replace

    from lib.script.grid.grid_manager import GridManager

    fake_ctx.caller = replace(fake_ctx.caller, source="mcp", batch_waiter=None)
    grid = _saved_grid(fake_ctx, _enable_grid(fake_ctx), status="failed")
    fake_ctx.pm.script_payload["segments"][1]["image_model"] = "openai/gpt-image-2"

    out = await run_declared_tool("regenerate_grid", fake_ctx, {"grid_id": grid.id})

    assert out.problem is not None
    assert out.problem.code == "grid_image_model_mismatch"
    assert GridManager(fake_ctx.project_path).get(grid.id) == grid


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
        run_declared_tool("generate_grid", fake_ctx, {"script": "episode_1.json"}, batch_waiter=batch_waiter),
        run_declared_tool("generate_grid", fake_ctx, {"script": "episode_1.json"}, batch_waiter=batch_waiter),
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
        run_declared_tool("generate_grid", fake_ctx, {"script": "episode_1.json"}, batch_waiter=batch_waiter)
    )
    await asyncio.wait_for(first_enqueued.wait(), timeout=5)
    second = await asyncio.wait_for(
        run_declared_tool("generate_grid", fake_ctx, {"script": "episode_1.json"}, batch_waiter=batch_waiter),
        timeout=5,
    )
    second_done.set()

    assert read_generation_result(second).succeeded == scene_ids
    assert "沿用已在生成中的任务（未重复提交）" in second.value["summary"]
    assert read_generation_result(await first).succeeded == scene_ids
    assert len(set(enqueued)) == 1
