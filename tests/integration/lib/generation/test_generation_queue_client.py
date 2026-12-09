"""Real-SQLite integration tests for generation_queue_client enqueue/wait/batch workflows."""

import asyncio
from unittest.mock import patch

import pytest

from lib.generation import generation_queue_client as mod
from lib.generation.generation_batch import GenerationBatchRequestSnapshot
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_queue_client import (
    BatchTaskResult,
    TaskCancelledError,
    TaskSpec,
    TaskWaitTimeoutError,
    WorkerOfflineError,
    batch_enqueue_and_wait,
    batch_enqueue_only,
    enqueue_and_wait,
    enqueue_task_only,
    submit_generation_batch,
    wait_for_task,
)
from lib.generation.generation_result import GenerationSelectionMode
from tests.fakes import bind_session_factory


async def test_enqueue_task_only_and_wait_for_task_lifecycle(generation_queue):
    with pytest.raises(WorkerOfflineError):
        await enqueue_task_only(
            project_name="demo",
            task_type="storyboard",
            media_type="image",
            resource_id="S00",
            payload={"prompt": "p"},
            script_file="episode_01.json",
        )

    await generation_queue.acquire_or_renew_worker_lease(name="default", owner_id="worker-a", ttl_seconds=30)
    enqueued = await enqueue_task_only(
        project_name="demo",
        task_type="storyboard",
        media_type="image",
        resource_id="S01",
        payload={"prompt": "p"},
        script_file="episode_01.json",
        dependency_group="episode_01.json:group:1",
        dependency_index=0,
    )
    row = await generation_queue.get_task(enqueued["task_id"])
    assert row is not None
    assert (row["status"], row["dependency_group"], row["dependency_index"]) == ("queued", "episode_01.json:group:1", 0)

    # Timeout while queued
    with pytest.raises(TaskWaitTimeoutError):
        await wait_for_task(
            enqueued["task_id"], poll_interval=0.02, timeout_seconds=0.1, worker_offline_grace_seconds=10.0
        )

    # Cancelled task returns cancelled immediately
    await generation_queue.cancel_task(enqueued["task_id"])
    cancelled = await wait_for_task(
        enqueued["task_id"], poll_interval=0.02, timeout_seconds=5.0, worker_offline_grace_seconds=10.0
    )
    assert cancelled["status"] == "cancelled"

    # Worker offline raises WorkerOfflineError when lease expires/absent
    offline_task = await generation_queue.enqueue_task(
        project_name="demo",
        task_type="storyboard",
        media_type="image",
        resource_id="S02",
        payload={"prompt": "p"},
        script_file="episode_01.json",
        source="skill",
    )
    await generation_queue.release_worker_lease(name="default", owner_id="worker-a")
    with pytest.raises(WorkerOfflineError):
        await wait_for_task(
            offline_task["task_id"], poll_interval=0.02, timeout_seconds=5.0, worker_offline_grace_seconds=0.1
        )


async def test_batch_enqueue_and_wait_resolves_dependencies_callbacks_and_cancellation(
    file_db_factory, tmp_path, monkeypatch
):
    import json

    from lib.project.project_manager import ProjectManager

    bind_session_factory(monkeypatch, file_db_factory)
    pm = ProjectManager(tmp_path)
    pm.create_project("demo", publish=False)
    pm.create_project_metadata("demo")
    project_file = pm.get_project_path("demo") / "project.json"
    project_data = json.loads(project_file.read_text(encoding="utf-8"))
    project_data["characters"] = {"SharedName": {"description": "hero"}}
    project_data["props"] = {"SharedName": {"description": "relic"}}
    project_file.write_text(json.dumps(project_data, ensure_ascii=False), encoding="utf-8")

    queue = GenerationQueue(session_factory=file_db_factory, project_manager=pm)
    await queue.acquire_or_renew_worker_lease(name="default", owner_id="worker-a", ttl_seconds=30)
    real_wait = mod.wait_for_task

    async def _fast_wait(task_id: str, **kwargs):
        kwargs.setdefault("poll_interval", 0.02)
        kwargs.setdefault("timeout_seconds", 5.0)
        return await real_wait(task_id, **kwargs)

    monkeypatch.setattr(mod, "wait_for_task", _fast_wait)
    steps: list[str] = []
    success_ids: list[str] = []
    failure_ids: list[str] = []
    settler_tasks: list[asyncio.Task[None]] = []

    async def _settle_queued() -> None:
        settled = 0
        deadline = asyncio.get_running_loop().time() + 5.0
        while settled < 5 and asyncio.get_running_loop().time() < deadline:
            claimed = await queue.claim_next_task(media_type="image")
            if claimed is None:
                await asyncio.sleep(0.01)
                continue
            settled += 1
            if claimed["resource_id"] == "S03" or (
                claimed["task_type"] == "prop" and claimed["resource_id"] == "SharedName"
            ):
                await queue.mark_task_failed(claimed["task_id"], "API error")
            else:
                await queue.mark_task_succeeded(
                    claimed["task_id"],
                    {"file_path": f"{claimed['task_type']}_{claimed['resource_id']}.png"},
                )
        assert settled == 5, f"expected 5 queued tasks to settle, got {settled}"

    def _on_enqueued() -> None:
        steps.append("enqueued")
        settler_tasks.append(asyncio.create_task(_settle_queued()))

    specs = [
        TaskSpec(task_type="storyboard", media_type="image", resource_id="S01"),
        TaskSpec(
            task_type="storyboard",
            media_type="image",
            resource_id="S02",
            dependency_resource_id="S01",
            dependency_group="ep1:group:1",
            dependency_index=1,
        ),
        TaskSpec(task_type="storyboard", media_type="image", resource_id="S03"),
        TaskSpec(task_type="character", media_type="image", resource_id="SharedName", unit_id="character:SharedName"),
        TaskSpec(task_type="prop", media_type="image", resource_id="SharedName", unit_id="prop:SharedName"),
    ]
    successes, failures = await batch_enqueue_and_wait(
        project_name="demo",
        specs=specs,
        queue=queue,
        on_enqueued=_on_enqueued,
        on_success=lambda r: success_ids.append(r.resource_id),
        on_failure=lambda r: failure_ids.append(r.resource_id),
    )
    assert len(settler_tasks) == 1
    await settler_tasks[0]

    assert steps == ["enqueued"]
    assert [r.resource_id for r in successes] == ["S01", "S02", "character:SharedName"]
    assert [(r.resource_id, r.status) for r in failures] == [("S03", "failed"), ("prop:SharedName", "failed")], failures
    assert success_ids == ["S01", "S02", "character:SharedName"]
    assert failure_ids == ["S03", "prop:SharedName"]
    char_res = next(r for r in successes if r.resource_id == "character:SharedName")
    prop_res = next(r for r in failures if r.resource_id == "prop:SharedName")
    assert char_res.task_id != prop_res.task_id
    assert char_res.result == {"file_path": "character_SharedName.png"}

    all_tasks = {(t["task_type"], t["resource_id"]): t for t in (await queue.list_tasks(project_name="demo"))["items"]}
    assert all_tasks[("storyboard", "S02")]["dependency_task_id"] == all_tasks[("storyboard", "S01")]["task_id"]

    # enqueue_and_wait raises TaskCancelledError when task is cancelled
    async def _cancel_soon():
        for _ in range(50):
            tasks = (await queue.list_tasks(project_name="demo"))["items"]
            s4 = [t for t in tasks if t["resource_id"] == "S04"]
            if s4:
                await queue.cancel_task(s4[0]["task_id"])
                return
            await asyncio.sleep(0.01)

    canceller = asyncio.create_task(_cancel_soon())
    with pytest.raises(TaskCancelledError):
        await enqueue_and_wait(
            project_name="demo",
            task_type="storyboard",
            media_type="image",
            resource_id="S04",
            payload={"prompt": "p"},
            script_file="episode_01.json",
            wait_timeout_seconds=5.0,
        )
    await canceller


async def test_batch_enqueue_and_wait_reports_timeout_as_interrupted_and_skips_failed_dep(
    generation_queue, monkeypatch
):
    await generation_queue.acquire_or_renew_worker_lease(name="default", owner_id="worker-a", ttl_seconds=30)
    real_wait = mod.wait_for_task

    async def _short_timeout_wait(task_id: str, **kwargs):
        kwargs["poll_interval"] = 0.02
        kwargs["timeout_seconds"] = 0.08
        kwargs["worker_offline_grace_seconds"] = 10.0
        return await real_wait(task_id, **kwargs)

    monkeypatch.setattr(mod, "wait_for_task", _short_timeout_wait)

    # Timeout reports status='interrupted' (not 'failed') so callers don't double-submit
    successes, failures = await batch_enqueue_and_wait(
        project_name="demo",
        specs=[TaskSpec(task_type="storyboard", media_type="image", resource_id="S99")],
        queue=generation_queue,
    )
    assert successes == []
    assert len(failures) == 1
    assert isinstance(failures[0], BatchTaskResult)
    assert failures[0].status == "interrupted", failures[0]

    # Enqueue failure captures failing spec + skips dependent follower without aborting siblings
    real_enqueue = mod.enqueue_task_only
    calls = 0

    async def _flaky_enqueue(**kwargs):
        nonlocal calls
        calls += 1
        if kwargs["resource_id"] == "F1":
            raise RuntimeError("queue backend unavailable")
        return await real_enqueue(**kwargs)

    with patch.object(mod, "enqueue_task_only", side_effect=_flaky_enqueue):
        enqueued, eq_failures = await batch_enqueue_only(
            project_name="demo",
            specs=[
                TaskSpec(task_type="reference_video", media_type="video", resource_id="OK1"),
                TaskSpec(task_type="reference_video", media_type="video", resource_id="F1"),
                TaskSpec(task_type="reference_video", media_type="video", resource_id="AFTER"),
            ],
        )

    assert calls == 2
    assert [e.resource_id for e in enqueued] == ["OK1"]
    assert [f.resource_id for f in eq_failures] == ["F1", "AFTER"]
    assert all(f.enqueue_interrupted for f in eq_failures)
    # Created task stays queued (not cancelled)
    ok_row = await generation_queue.get_task(enqueued[0].task_id)
    assert ok_row is not None
    assert ok_row["status"] == "queued"


async def test_batch_enqueue_only_preserves_created_tasks_on_caller_cancellation(generation_queue, monkeypatch):
    await generation_queue.acquire_or_renew_worker_lease(name="default", owner_id="worker-a", ttl_seconds=30)
    real_enqueue = mod.enqueue_task_only
    created_ids: list[str] = []

    async def _cancel_on_second(**kwargs):
        if kwargs["resource_id"] == "S02":
            raise asyncio.CancelledError
        res = await real_enqueue(**kwargs)
        created_ids.append(res["task_id"])
        return res

    monkeypatch.setattr(mod, "enqueue_task_only", _cancel_on_second)
    with pytest.raises(asyncio.CancelledError):
        await batch_enqueue_only(
            project_name="demo",
            specs=[
                TaskSpec.from_request(task_type="video", media_type="video", resource_id="S01", prompt="跑"),
                TaskSpec.from_request(task_type="video", media_type="video", resource_id="S02", prompt="跑"),
            ],
        )
    assert len(created_ids) == 1
    row = await generation_queue.get_task(created_ids[0])
    assert row is not None
    assert row["status"] == "queued"


async def test_submit_generation_batch_checks_migration_before_creating_batch(generation_queue, monkeypatch):
    await generation_queue.acquire_or_renew_worker_lease(name="default", owner_id="worker-a", ttl_seconds=30)
    # Seed a migration marker or verify project migration rejection prevents batch creation
    # Trigger real migration-blocked path by pointing project to an unsupported schema version
    # (or verify via queue.create_generation_batch not called when assert_project_migration_ok fails)
    import tempfile
    from pathlib import Path

    from lib.infra.api_errors import ConflictError
    from lib.project.project_manager import ProjectManager
    from tests.fakes import use_project_manager

    with tempfile.TemporaryDirectory() as tmp:
        pm = ProjectManager(Path(tmp))
        pm.create_project("legacy")
        (pm.get_project_path("legacy") / "project.json").write_text('{"schema_version": 9999}', encoding="utf-8")
        use_project_manager(monkeypatch, pm)

        with pytest.raises(ConflictError):
            await submit_generation_batch(
                project_name="legacy",
                operation="generate_assets",
                requested=GenerationBatchRequestSnapshot(selection=GenerationSelectionMode.MISSING_ONLY, requested=[]),
                blocked=[],
                specs=[],
                source="mcp",
                queue=generation_queue,
            )
    from sqlalchemy import select

    from lib.db.models.task import GenerationBatch

    assert (await generation_queue.list_tasks(project_name="legacy"))["items"] == []
    async with generation_queue._session_factory() as session:
        batches = (
            (await session.execute(select(GenerationBatch).where(GenerationBatch.project_name == "legacy")))
            .scalars()
            .all()
        )
    assert batches == []
