"""Durable database behavior for generation batches."""

import asyncio

import pytest
from sqlalchemy import event, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lib.db.base import DEFAULT_USER_ID
from lib.db.models.task import BatchTask, GenerationBatch, Task
from lib.db.models.user import User
from lib.generation.generation_batch import GenerationBatchBlockedItem
from lib.generation.generation_queue import (
    GenerationBatchNotFound,
    GenerationQueue,
    cleanup_fresh_generation_batch,
)
from lib.generation.generation_result import (
    GenerationAction,
    GenerationItemResult,
    GenerationItemState,
    GenerationProblem,
)
from lib.project.focus import WindowSource
from lib.project.project_change_hints import change_origin
from tests.integration.lib.generation.batch_support import explicit_snapshot


@pytest.fixture
async def batch_queue(session_factory):
    return GenerationQueue(session_factory=session_factory)


def _blocked(unit_id: str) -> GenerationBatchBlockedItem:
    return GenerationBatchBlockedItem(
        item=GenerationItemResult(
            unit_id=unit_id,
            state=GenerationItemState.BLOCKED,
            problem=GenerationProblem(
                code="admission_blocked", detail="input unavailable", action=GenerationAction.FIX_INPUT
            ),
        ),
        admission={"unit_id": unit_id, "admitted": False, "projection": {"duration_seconds": 6}},
    )


async def _storyboard_batch(queue: GenerationQueue, *, block_second: bool = False) -> str:
    return await queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=explicit_snapshot("E1S01", "E1S02") if block_second else explicit_snapshot("E1S01"),
        blocked=[_blocked("E1S02")] if block_second else [],
        source="mcp",
    )


async def _cleanup_cancelled_batch(batch_queue: GenerationQueue, batch_id: str) -> None:
    await cleanup_fresh_generation_batch(
        batch_queue,
        project_name="demo",
        batch_id=batch_id,
        user_id=DEFAULT_USER_ID,
        failure=asyncio.CancelledError(),
    )


async def _enqueue(queue: GenerationQueue, batch_id: str, unit_id: str) -> dict:
    return await queue.enqueue_task(
        project_name="demo",
        task_type="storyboard",
        media_type="image",
        resource_id=unit_id,
        script_file="episode_01.json",
        batch_id=batch_id,
        batch_unit_id=unit_id,
    )


async def test_commit_skip_preserves_preflight_skips_and_other_submissions(batch_queue: GenerationQueue) -> None:
    from lib.generation.generation_queue_client import TargetNoLongerMissing, TaskSpec, submit_generation_batch
    from lib.generation.generation_result import GenerationSkippedItem

    def filled(_unit_id: str):
        raise TargetNoLongerMissing

    reused = GenerationSkippedItem(unit_id="E1S03", artifact_path="videos/E1S03.mp4")
    snapshot = explicit_snapshot("E1S01", "E1S02").model_copy(update={"skipped": [reused]})
    specs = [
        TaskSpec.from_request(
            task_type="video", media_type="video", resource_id=key, script_file="episode_1.json", prompt="推近"
        )
        for key in ("E1S01", "E1S02")
    ]
    specs[0].unit_id = "E1S01"
    specs[0].resource_id = "different"
    specs[0].commit_guard = filled
    batch, _, _ = await submit_generation_batch(
        project_name="demo",
        operation="generate_videos",
        requested=snapshot,
        blocked=[],
        specs=specs,
        source="webui",
        queue=batch_queue,
    )
    reread = await batch_queue.get_generation_batch(project_name="demo", batch_id=batch.batch_id)
    assert [(m.unit_id, m.receipt) for m in reread.members] == [("E1S02", "submitted")]
    prior, resolved = reread.model_dump()["skipped"]
    assert prior == reused.model_dump()
    assert (resolved["unit_id"], resolved["reason"]) == ("E1S01", "no_longer_missing")


async def test_deduped_task_keeps_original_owner_and_belongs_to_both_batches(
    batch_queue: GenerationQueue,
) -> None:
    first_batch = await _storyboard_batch(batch_queue, block_second=True)
    first = await _enqueue(batch_queue, first_batch, "E1S01")
    await batch_queue.mark_generation_batch_submitted(project_name="demo", batch_id=first_batch)

    second_batch = await _storyboard_batch(batch_queue)
    second = await _enqueue(batch_queue, second_batch, "E1S01")
    await batch_queue.mark_generation_batch_submitted(project_name="demo", batch_id=second_batch)

    assert second == {**first, "deduped": True, "existing_task_id": first["task_id"]}
    task = await batch_queue.get_task(first["task_id"])
    assert task is not None
    assert task["batch_id"] == first_batch
    first_read = await batch_queue.get_generation_batch(project_name="demo", batch_id=first_batch)
    second_read = await batch_queue.get_generation_batch(project_name="demo", batch_id=second_batch)
    assert [(member.unit_id, member.deduped) for member in first_read.members] == [
        ("E1S01", False),
        ("E1S02", False),
    ]
    assert first_read.members[1].admission["projection"] == {"duration_seconds": 6}
    assert [(member.unit_id, member.deduped) for member in second_read.members] == [("E1S01", True)]
    with pytest.raises(GenerationBatchNotFound):
        await batch_queue.get_generation_batch(project_name="other", batch_id=first_batch)

    running = await batch_queue.claim_next_task("image")
    assert running is not None
    await batch_queue.mark_task_succeeded(first["task_id"], {"file_path": "storyboards/E1S01.png"})
    terminal = await batch_queue.get_generation_batch(project_name="demo", batch_id=first_batch)
    assert terminal.done is True
    assert terminal.generation_result is not None
    assert terminal.generation_result.requested == ["E1S01", "E1S02"]
    assert terminal.generation_result.succeeded == ["E1S01"]
    assert terminal.generation_result.blocked == ["E1S02"]


async def test_reused_grid_keeps_the_window_that_started_the_task(batch_queue: GenerationQueue) -> None:
    batches = []
    for window in ("first", "second"):
        batch_id = await batch_queue.create_generation_batch(
            project_name="demo",
            operation="generate_grid",
            requested=explicit_snapshot("E1S01"),
            blocked=[],
            source="webui",
        )
        with change_origin(WindowSource(window_id=window)):
            task = await batch_queue.enqueue_task(
                project_name="demo",
                task_type="grid",
                media_type="image",
                resource_id="grid-1",
                batch_id=batch_id,
                batch_unit_id="E1S01",
                payload={"scene_ids": ["E1S01"]},
            )
        await batch_queue.mark_generation_batch_submitted(project_name="demo", batch_id=batch_id)
        batches.append(batch_id)
    assert task["deduped"]
    await batch_queue.claim_next_task("image")
    await batch_queue.mark_task_succeeded(task["task_id"], {"file_path": "grids/grid-1.png"})
    for batch_id in batches:
        batch = await batch_queue.get_generation_batch(project_name="demo", batch_id=batch_id)
        assert batch.members[0].task is not None
        assert batch.members[0].task["origin_window_id"] == "first"


async def test_terminal_lookup_includes_batch_reusing_the_running_task(concurrent_session_factory) -> None:
    queue = GenerationQueue(session_factory=concurrent_session_factory)
    first, second = [await _storyboard_batch(queue) for _ in range(2)]
    task_id = (await _enqueue(queue, first, "E1S01"))["task_id"]
    await queue.mark_generation_batch_submitted(project_name="demo", batch_id=first)
    await queue.claim_next_task("image")

    async def finish_and_lookup() -> list[str]:
        assert await queue.mark_task_succeeded(task_id, {}) == 1
        return await queue.list_batch_ids_for_tasks([task_id])

    class PauseBeforeMembership(AsyncSession):
        async def flush(self, objects=None):
            if any(isinstance(row, BatchTask) and row.deduped for row in self.new):
                # 已确定复用，但成员尚未写入。让另一个连接尝试提交终态并立即查批。
                selected.set()
                await release.wait()
            await super().flush(objects)

    selected, release = asyncio.Event(), asyncio.Event()
    writer = GenerationQueue(
        session_factory=async_sessionmaker(concurrent_session_factory.kw["bind"], class_=PauseBeforeMembership)
    )
    async with asyncio.TaskGroup() as group:
        reuse = group.create_task(_enqueue(writer, second, "E1S01"))
        await asyncio.wait_for(selected.wait(), timeout=5)
        engine = concurrent_session_factory.kw["bind"].sync_engine
        updating = asyncio.Event()

        def observe_terminal_update(_conn, _cursor, statement, _parameters, _context, _executemany):
            if statement.lstrip().upper().startswith("UPDATE TASKS SET"):
                updating.set()

        event.listen(engine, "before_cursor_execute", observe_terminal_update)
        try:
            lookup = group.create_task(finish_and_lookup())
            await asyncio.wait_for(updating.wait(), timeout=5)
            done, _ = await asyncio.wait({lookup}, timeout=0.25)
            assert not done, "成员写入提交前，终态更新应被阻塞"
        finally:
            event.remove(engine, "before_cursor_execute", observe_terminal_update)
            release.set()
    assert reuse.result()["task_id"] == task_id
    assert set(lookup.result()) == {first, second}


async def test_fresh_batch_cleanup_waits_for_a_committing_membership(concurrent_session_factory) -> None:
    queue = GenerationQueue(session_factory=concurrent_session_factory)
    historical_batch = await queue.create_generation_batch(
        project_name="demo",
        operation="historical",
        requested=explicit_snapshot("E1S01"),
        blocked=[],
        source="mcp",
    )
    historical_task = await _enqueue(queue, historical_batch, "E1S01")
    fresh_batch = await _storyboard_batch(queue)
    engine = concurrent_session_factory.kw["bind"]
    cleanup_started = asyncio.Event()

    def observe_cleanup_query(_conn, _cursor, statement, _parameters, _context, _executemany) -> None:
        normalized = statement.lstrip().upper()
        if "FROM BATCHES" in normalized and (normalized.startswith("DELETE") or "FOR UPDATE" in normalized):
            cleanup_started.set()

    async with concurrent_session_factory() as membership_session:
        membership_session.add(
            BatchTask(
                batch_id=fresh_batch,
                task_id=historical_task["task_id"],
                unit_id="E1S01",
                deduped=True,
            )
        )
        await membership_session.flush()
        event.listen(engine.sync_engine, "before_cursor_execute", observe_cleanup_query)
        cleanup = asyncio.create_task(queue.delete_fresh_generation_batch(project_name="demo", batch_id=fresh_batch))
        try:
            async with asyncio.timeout(5):
                await cleanup_started.wait()
            await membership_session.commit()
            assert await cleanup == 0
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", observe_cleanup_query)
            if not cleanup.done():
                cleanup.cancel()

    submitted = await queue.get_generation_batch(project_name="demo", batch_id=fresh_batch)
    assert [(member.task_id, member.deduped) for member in submitted.members] == [(historical_task["task_id"], True)]


async def test_cancelled_batch_create_cleans_a_commit_before_return(concurrent_session_factory) -> None:
    batch_committed = asyncio.Event()

    class CancelAfterBatchCommitSession(AsyncSession):
        async def commit(self) -> None:
            pauses_after_commit = any(isinstance(row, GenerationBatch) for row in self.new)
            await super().commit()
            if pauses_after_commit:
                batch_committed.set()
                await asyncio.Event().wait()

    queue = GenerationQueue(
        session_factory=async_sessionmaker(
            concurrent_session_factory.kw["bind"],
            class_=CancelAfterBatchCommitSession,
            expire_on_commit=False,
        )
    )
    creating = asyncio.create_task(_storyboard_batch(queue))
    await batch_committed.wait()
    creating.cancel()

    with pytest.raises(asyncio.CancelledError):
        await creating
    async with concurrent_session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(GenerationBatch)) == 0


async def test_one_paid_task_can_project_to_every_requested_unit(
    batch_queue: GenerationQueue,
) -> None:
    batch_id = await batch_queue.create_generation_batch(
        project_name="demo",
        operation="generate_grid",
        requested=explicit_snapshot("E1S01", "E1S02"),
        blocked=[],
        source="mcp",
    )
    task = await batch_queue.enqueue_task(
        project_name="demo",
        task_type="storyboard",
        media_type="image",
        resource_id="grid-1",
        script_file="episode_01.json",
        batch_id=batch_id,
        batch_unit_ids=("E1S01", "E1S02"),
    )
    await batch_queue.mark_generation_batch_submitted(project_name="demo", batch_id=batch_id)

    submitted = await batch_queue.get_generation_batch(project_name="demo", batch_id=batch_id)

    assert [(member.unit_id, member.task_id) for member in submitted.members] == [
        ("E1S01", task["task_id"]),
        ("E1S02", task["task_id"]),
    ]

    claimed = await batch_queue.claim_next_task("image")
    assert claimed is not None
    await batch_queue.mark_task_succeeded(
        task["task_id"],
        {
            "unit_results": {
                "E1S01": {"file_path": "storyboards/E1S01.png"},
                "E1S02": {
                    "problem": {
                        "code": "generation_post_processing_failed",
                        "detail": "cell was not written",
                        "action": "fix_input",
                        "params": {},
                    }
                },
            }
        },
    )
    terminal = await batch_queue.get_generation_batch(project_name="demo", batch_id=batch_id)
    assert terminal.generation_result is not None
    assert terminal.generation_result.succeeded == ["E1S01"]
    assert terminal.generation_result.failed == ["E1S02"]
    assert terminal.generation_result.items[1].task_state.value == "succeeded"


async def test_batch_membership_rejects_another_project_or_unrequested_unit(
    batch_queue: GenerationQueue,
) -> None:
    batch_id = await _storyboard_batch(batch_queue, block_second=True)

    for project_name, unit_id in (("other", "E1S01"), ("demo", "E1S02"), ("demo", "E1S03")):
        with pytest.raises(ValueError, match="does not own unit"):
            await batch_queue.enqueue_task(
                project_name=project_name,
                task_type="storyboard",
                media_type="image",
                resource_id=unit_id,
                script_file="episode_01.json",
                batch_id=batch_id,
                batch_unit_id=unit_id,
            )

    assert (await batch_queue.list_tasks(project_name="other"))["items"] == []


async def test_batches_and_active_dedup_are_user_scoped(batch_queue: GenerationQueue, session_factory) -> None:
    async with session_factory() as session:
        session.add(User(id="other-user", username="other-user"))
        await session.commit()

    scoped_fresh_batch = await batch_queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=explicit_snapshot("fresh"),
        blocked=[],
        source="embedded",
        user_id="other-user",
    )
    assert (
        await batch_queue.delete_fresh_generation_batch(
            project_name="other",
            batch_id=scoped_fresh_batch,
            user_id="other-user",
        )
        == 0
    )
    assert await batch_queue.delete_fresh_generation_batch(project_name="demo", batch_id=scoped_fresh_batch) == 0
    assert (
        await batch_queue.delete_fresh_generation_batch(
            project_name="demo",
            batch_id=scoped_fresh_batch,
            user_id="other-user",
        )
        == 1
    )

    first_batch = await batch_queue.create_generation_batch(
        project_name="demo",
        operation="render_final_cut",
        requested=explicit_snapshot("episode-1"),
        blocked=[],
        source="embedded",
    )
    first = await batch_queue.enqueue_task(
        project_name="demo",
        task_type="render_final_cut",
        media_type="render",
        resource_id="episode-1",
        payload={"episode": 1, "instructions": None},
        batch_id=first_batch,
        batch_unit_id="episode-1",
    )
    other_batch = await batch_queue.create_generation_batch(
        project_name="demo",
        operation="render_final_cut",
        requested=explicit_snapshot("episode-1"),
        blocked=[],
        source="embedded",
        user_id="other-user",
    )
    other = await batch_queue.enqueue_task(
        project_name="demo",
        task_type="render_final_cut",
        media_type="render",
        resource_id="episode-1",
        payload={"episode": 1, "instructions": None},
        batch_id=other_batch,
        batch_unit_id="episode-1",
        user_id="other-user",
    )

    assert other["task_id"] != first["task_id"]
    assert await batch_queue.get_generation_batch(project_name="demo", batch_id=other_batch, user_id="other-user")
    with pytest.raises(GenerationBatchNotFound):
        await batch_queue.get_generation_batch(project_name="demo", batch_id=first_batch, user_id="other-user")
    with pytest.raises(GenerationBatchNotFound):
        await batch_queue.cancel_generation_batch(project_name="demo", batch_id=other_batch)


async def test_interrupted_submission_with_enqueued_members_settles_and_reaches_terminal(
    batch_queue: GenerationQueue,
) -> None:
    """提交中途被中断（如用户停止内嵌轮次）时，已入队成员的批次不再永久停在 submitting。"""
    batch_id = await batch_queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=explicit_snapshot("E1S01", "E1S02"),
        blocked=[],
        source="embedded",
    )
    task = await _enqueue(batch_queue, batch_id, "E1S01")

    await _cleanup_cancelled_batch(batch_queue, batch_id)

    settled = await batch_queue.get_generation_batch(project_name="demo", batch_id=batch_id)
    assert settled.submission_state == "submitted"
    assert settled.done is False
    assert await batch_queue.claim_next_task("image") is not None
    await batch_queue.mark_task_succeeded(task["task_id"], {"file_path": "storyboards/E1S01.png"})

    terminal = await batch_queue.get_generation_batch(project_name="demo", batch_id=batch_id)
    assert terminal.done is True
    assert [(member.unit_id, member.status) for member in terminal.members] == [
        ("E1S01", "succeeded"),
        ("E1S02", "failed"),
    ]


async def test_interrupted_submission_without_members_is_deleted(batch_queue: GenerationQueue) -> None:
    batch_id = await batch_queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=explicit_snapshot("E1S01"),
        blocked=[],
        source="embedded",
    )

    await _cleanup_cancelled_batch(batch_queue, batch_id)

    with pytest.raises(GenerationBatchNotFound):
        await batch_queue.get_generation_batch(project_name="demo", batch_id=batch_id)


async def test_batch_cancel_includes_member_requeued_after_snapshot(concurrent_session_factory, monkeypatch) -> None:
    queue = GenerationQueue(session_factory=concurrent_session_factory)
    batch_id = await queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=explicit_snapshot("shot"),
        blocked=[],
        source="mcp",
    )
    member = await _enqueue(queue, batch_id, "shot")
    await queue.mark_generation_batch_submitted(project_name="demo", batch_id=batch_id)
    await queue.claim_next_task("image")

    execute = AsyncSession.execute

    requeued = False

    async def requeue_after_snapshot(session, statement, *args, **kwargs):
        nonlocal requeued
        result = await execute(session, statement, *args, **kwargs)
        if not requeued and statement.is_select and BatchTask.__tablename__ in str(statement):
            requeued = True
            async with concurrent_session_factory() as other:
                await execute(
                    other,
                    update(Task)
                    .where(Task.task_id == member["task_id"], Task.status == "running")
                    .values(status="queued", started_at=None),
                )
                await other.commit()
        return result

    monkeypatch.setattr(AsyncSession, "execute", requeue_after_snapshot)
    result = await queue.cancel_generation_batch(project_name="demo", batch_id=batch_id)
    assert result.cancelled == [member["task_id"]]
    assert result.skipped_terminal == []
    row = await queue.get_task(member["task_id"])
    assert row is not None
    assert row["status"] == "cancelled"


async def test_batch_cancel_cancels_queued_members_and_leaves_running_members_to_finish(
    batch_queue: GenerationQueue,
) -> None:
    batch_id = await batch_queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=explicit_snapshot("running", "finished", "queued"),
        blocked=[],
        source="mcp",
    )
    running = await _enqueue(batch_queue, batch_id, "running")
    claimed = await batch_queue.claim_next_task("image")
    assert claimed is not None
    assert claimed["task_id"] == running["task_id"]
    finished = await _enqueue(batch_queue, batch_id, "finished")
    claimed = await batch_queue.claim_next_task("image")
    assert claimed is not None
    assert claimed["task_id"] == finished["task_id"]
    await batch_queue.mark_task_succeeded(finished["task_id"], {})
    queued = await _enqueue(batch_queue, batch_id, "queued")
    await batch_queue.mark_generation_batch_submitted(project_name="demo", batch_id=batch_id)

    active = await batch_queue.get_generation_batch(project_name="demo", batch_id=batch_id)
    assert active.done is False
    assert active.counts.model_dump() == {
        "queued": 1,
        "running": 1,
        "succeeded": 1,
        "failed": 0,
        "cancelled": 0,
        "blocked": 0,
        "total": 3,
    }
    assert active.poll_after_seconds is not None

    cancelled = await batch_queue.cancel_generation_batch(project_name="demo", batch_id=batch_id)
    assert cancelled.model_dump() == {
        "cancelled": [queued["task_id"]],
        "skipped_running": [running["task_id"]],
        "skipped_terminal": [finished["task_id"]],
    }
    running_row = await batch_queue.get_task(running["task_id"])
    assert running_row is not None
    assert running_row["status"] == "running"

    repeated = await batch_queue.cancel_generation_batch(project_name="demo", batch_id=batch_id)
    assert repeated.cancelled == []
    assert repeated.skipped_running == [running["task_id"]]
    assert set(repeated.skipped_terminal) == {finished["task_id"], queued["task_id"]}

    assert await batch_queue.mark_task_succeeded(running["task_id"], {"file_path": "storyboards/running.png"}) == 1
    terminal = await batch_queue.get_generation_batch(project_name="demo", batch_id=batch_id)
    assert terminal.done is True
    assert terminal.poll_after_seconds is None
    assert terminal.generation_result is not None
    assert terminal.generation_result.succeeded == ["running", "finished"]
    assert terminal.generation_result.failed == ["queued"]
    assert {item.task_state.value for item in terminal.generation_result.items} == {"succeeded", "cancelled"}
