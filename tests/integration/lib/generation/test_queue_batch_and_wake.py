"""Integration tests for event-driven worker wake, bulk batch cancel, and bulk orphan recovery."""

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import event, update

from lib.db.base import DEFAULT_USER_ID
from lib.db.models.task import Task
from lib.db.models.user import User
from lib.generation.generation_batch import (
    GenerationBatchRequestedItem,
    GenerationBatchRequestSnapshot,
)
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_result import GenerationSelectionMode
from lib.generation.generation_worker import CapacityTable, GenerationWorker
from lib.generation.spec import GenerationSpec
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from tests.fakes import bind_session_factory, use_project_manager
from tests.integration.lib.generation.worker_support import (
    seed_running_task,
    storyboard_resume_task,
    stub_executors,
    task_status,
)


def _setup_storyboard_project(pm: ProjectManager, name: str, num_shots: int = 25) -> Path:
    pdir = pm.create_project(name)
    project = pm.load_project(name)
    project.update(
        {
            "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
            "generation_mode": "storyboard",
            "content_mode": "narration",
            "default_image_backend": "gemini-aistudio/gemini-3-pro-image-preview",
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "scripts/episode_1.json"}],
        }
    )
    (pdir / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    segments = [
        {
            "segment_id": f"E1S{i:03d}",
            "narration_text": f"Narration {i}",
            "image_prompt": f"Shot {i} prompt",
            "video_prompt": f"Video {i} prompt",
            "characters_in_scene": [],
            "scenes": [],
            "props": [],
            "generated_assets": {
                "storyboard_image": None,
                "video_clip": None,
                "video_uri": None,
                "status": "pending",
            },
        }
        for i in range(1, num_shots + 1)
    ]
    scripts_dir = pdir / "scripts"
    scripts_dir.mkdir(exist_ok=True)
    (scripts_dir / "episode_1.json").write_text(
        json.dumps(
            {"episode": 1, "title": "Ep1", "content_mode": "narration", "segments": segments}, ensure_ascii=False
        ),
        encoding="utf-8",
    )
    return pdir


def _snapshot(*unit_ids: str) -> GenerationBatchRequestSnapshot:
    return GenerationBatchRequestSnapshot(
        selection=GenerationSelectionMode.EXPLICIT,
        requested=[GenerationBatchRequestedItem(unit_id=uid) for uid in unit_ids],
    )


async def test_worker_wakes_immediately_on_enqueue_completion_and_keeps_polling_fallback(
    tmp_path: Path, concurrent_session_factory, monkeypatch
) -> None:
    pm = ProjectManager(tmp_path / "projects")
    _setup_storyboard_project(pm, "demo", num_shots=25)
    use_project_manager(monkeypatch, pm)
    bind_session_factory(monkeypatch, concurrent_session_factory)
    queue = GenerationQueue(session_factory=concurrent_session_factory, project_manager=pm)

    wake_notifications = 0

    def _inc() -> None:
        nonlocal wake_notifications
        wake_notifications += 1

    unsub = queue.add_enqueue_listener(_inc)
    try:
        # submit_free triggers enqueue notification post-commit
        free_spec = GenerationSpec(
            scope_kind="project",
            project_name="demo",
            task_type="free_image",
            media_type="image",
            model="gemini-aistudio/gemini-3-pro-image-preview",
            prompt="hello",
            count=1,
        )
        free_receipt = await queue.submit_free(free_spec, DEFAULT_USER_ID)
        assert not free_receipt["deduped"]
        assert wake_notifications == 1
        await queue.cancel_task(free_receipt["task_id"])
    finally:
        unsub()

    started_at: dict[str, float] = {}
    finished_count = 0
    target_done = 0
    done_event = asyncio.Event()

    async def fast_exec(task: dict[str, Any], *, claimed_provider_id: str | None) -> dict[str, Any]:
        nonlocal finished_count
        started_at[task["task_id"]] = time.perf_counter()
        delay = float((task.get("payload") or {}).get("_sleep", 0.01))
        await asyncio.sleep(delay)
        finished_count += 1
        if finished_count >= target_done:
            done_event.set()
        return {"ok": True}

    cap = CapacityTable(
        _limits={"gemini-aistudio": {"image": 5, "video": 3, "audio": 5}},
        _defaults={"image": 5, "video": 3, "audio": 5},
    )
    worker = GenerationWorker(
        queue=queue,
        capacity=cap,
        executor=fast_exec,
        resume_executor=stub_executors.execute_resume,
        settle_interrupted_calls=lambda **_kw: asyncio.sleep(0, result=0),
    )
    worker.poll_interval = 2.0
    monkeypatch.setattr(worker, "reload_limits", lambda: asyncio.sleep(0))

    await worker.start()
    try:
        for _ in range(50):
            if worker._owns_lease:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.08)

        # 1. Idle enqueue wakes worker immediately (far below 2.0s poll_interval)
        target_done = finished_count + 1
        done_event.clear()
        res = await queue.enqueue_task(
            project_name="demo",
            task_type="storyboard",
            media_type="image",
            resource_id="E1S001",
            script_file="episode_1.json",
            payload={"prompt": "wake test", "_sleep": 0.01},
            provider_id="gemini-aistudio",
        )
        t_after_enqueue = time.perf_counter()
        await asyncio.wait_for(done_event.wait(), timeout=1.0)
        assert (started_at[res["task_id"]] - t_after_enqueue) < 0.5

        await asyncio.sleep(0.08)

        # 2. Wave throughput: 15 x 40ms @ concurrency=5 finishes without 2.0s wave stalls
        now = datetime.now(UTC)
        async with concurrent_session_factory() as s:
            s.add_all(
                Task(
                    task_id=f"wave-task-{i:02d}",
                    project_name="demo",
                    task_type="storyboard",
                    media_type="image",
                    resource_id=f"E1S{i + 2:03d}",
                    script_file="episode_1.json",
                    payload_json={"prompt": f"wave {i}", "_sleep": 0.04},
                    status="queued",
                    provider_id="gemini-aistudio",
                    queued_at=now,
                    updated_at=now,
                    user_id=DEFAULT_USER_ID,
                )
                for i in range(15)
            )
            await s.commit()
        target_done = finished_count + 15
        done_event.clear()
        t_wave0 = time.perf_counter()
        worker.wake()
        await asyncio.wait_for(done_event.wait(), timeout=1.5)
        assert (time.perf_counter() - t_wave0) < 1.5

        # 3. Cross-process polling fallback picks up tasks inserted without local wake listener
        worker.poll_interval = 0.1
        worker.wake()
        await asyncio.sleep(0.05)
        target_done = finished_count + 1
        done_event.clear()
        now = datetime.now(UTC)
        async with concurrent_session_factory() as s:
            s.add(
                Task(
                    task_id="cross-proc-task",
                    project_name="demo",
                    task_type="storyboard",
                    media_type="image",
                    resource_id="E1S020",
                    script_file="episode_1.json",
                    payload_json={"prompt": "remote", "_sleep": 0.01},
                    status="queued",
                    provider_id="gemini-aistudio",
                    queued_at=now,
                    updated_at=now,
                    user_id=DEFAULT_USER_ID,
                )
            )
            await s.commit()
        await asyncio.wait_for(done_event.wait(), timeout=2.0)
        assert "cross-proc-task" in started_at
    finally:
        await worker.stop()


async def test_cancel_generation_batch_bulk_cascades_dependents_and_emits_single_event_batch(
    session_factory, monkeypatch
) -> None:
    import lib.generation.generation_queue as gq_mod

    queue = GenerationQueue(session_factory=session_factory)
    ids = [f"E1S{i:02d}" for i in range(1, 13)]
    batch_id = await queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=_snapshot(*ids),
        blocked=[],
        source="webui",
    )
    enqueued_ids: list[str] = []
    for sid in ids:
        res = await queue.enqueue_task(
            project_name="demo",
            task_type="storyboard",
            media_type="image",
            resource_id=sid,
            script_file="episode_1.json",
            batch_id=batch_id,
            batch_unit_id=sid,
        )
        enqueued_ids.append(res["task_id"])

    t_run = await queue.claim_next_task("image")
    t_done = await queue.claim_next_task("image")
    assert t_run is not None
    assert t_done is not None
    await queue.mark_task_succeeded(t_done["task_id"], {})

    queued_parent_id = enqueued_ids[2]
    child = await queue.enqueue_task(
        project_name="demo",
        task_type="video",
        media_type="video",
        resource_id="DEP_CHILD",
        dependency_task_id=queued_parent_id,
    )
    grandchild = await queue.enqueue_task(
        project_name="demo",
        task_type="tts",
        media_type="audio",
        resource_id="DEP_GRANDCHILD",
        dependency_task_id=child["task_id"],
    )
    await queue.mark_generation_batch_submitted(project_name="demo", batch_id=batch_id)

    emitted_batches: list[list[dict[str, Any]]] = []
    orig_emit = gq_mod.emit_task_terminal_events

    def record_emit(events):
        ev_list = list(events)
        if ev_list:
            emitted_batches.append(ev_list)
        return orig_emit(ev_list)

    monkeypatch.setattr(gq_mod, "emit_task_terminal_events", record_emit)

    commits = 0
    sync_engine = session_factory.kw["bind"].sync_engine

    def _bump(_conn) -> None:
        nonlocal commits
        commits += 1

    event.listen(sync_engine, "commit", _bump)
    try:
        result = await queue.cancel_generation_batch(project_name="demo", batch_id=batch_id)
    finally:
        event.remove(sync_engine, "commit", _bump)

    assert len(result.cancelled) == 10
    assert result.skipped_running == [t_run["task_id"]]
    assert result.skipped_terminal == [t_done["task_id"]]
    assert commits == 1
    assert len(emitted_batches) == 1
    assert len(emitted_batches[0]) == 12

    child_row = await queue.get_task(child["task_id"])
    grandchild_row = await queue.get_task(grandchild["task_id"])
    assert child_row is not None
    assert child_row["status"] == "cancelled"
    assert child_row["cancelled_by"] == "cascade"
    assert grandchild_row is not None
    assert grandchild_row["status"] == "cancelled"
    assert grandchild_row["cancelled_by"] == "cascade"


async def test_handle_orphans_bulk_fails_non_resumable_cascades_and_preserves_resumable(
    concurrent_session_factory, tmp_path, monkeypatch
) -> None:
    import lib.generation.generation_queue as gq_mod

    worker_db = concurrent_session_factory
    bind_session_factory(monkeypatch, worker_db)
    queue = GenerationQueue(session_factory=worker_db)

    for i in range(8):
        await seed_running_task(
            worker_db,
            f"orphan-img-{i}",
            task_type="storyboard",
            media_type="image",
            resource_id=f"IMG{i}",
            provider_id="gemini-aistudio",
        )

    dep = await queue.enqueue_task(
        project_name="demo",
        task_type="video",
        media_type="video",
        resource_id="DEP_VID",
        dependency_task_id="orphan-img-0",
    )

    # A corrupt material index must not discard pending failures or block later video resumes.
    pm = ProjectManager(tmp_path)
    use_project_manager(monkeypatch, pm)
    index = pm.create_project("demo") / "materials" / "index.json"
    index.parent.mkdir(exist_ok=True)
    index.write_text("{", encoding="utf-8")
    await seed_running_task(worker_db, "corrupt", task_type="free_image", media_type="image", resource_id="free")

    async with worker_db() as s:
        s.add_all(User(id=f"resume-u{i}", username=f"resume-u{i}") for i in range(2))
        await s.commit()
    for i in range(2):
        tid = f"orphan-vid-{i}"
        spec = storyboard_resume_task(tid, provider_id="ark", job_id=f"job-{i}")
        await seed_running_task(
            worker_db,
            tid,
            task_type="video",
            media_type="video",
            resource_id="E1S01",
            script_file="scripts/episode_1.json",
            user_id=f"resume-u{i}",
            provider_id="ark",
            provider_job_id=f"job-{i}",
            execution_checkpoint_json=spec["execution_checkpoint_json"],
        )

    resumed_ids: list[str] = []

    async def fake_resume(task: dict[str, Any], *, job_id: str) -> dict[str, Any]:
        resumed_ids.append(task["task_id"])
        return {"job_id": job_id}

    emitted_fail_batches: list[list[dict[str, Any]]] = []
    orig_emit = gq_mod.emit_task_terminal_events

    def record_emit(events):
        ev_list = list(events)
        failed_only = [e for e in ev_list if e.get("status") == "failed"]
        if failed_only:
            emitted_fail_batches.append(failed_only)
        return orig_emit(ev_list)

    monkeypatch.setattr(gq_mod, "emit_task_terminal_events", record_emit)

    worker = GenerationWorker(
        queue=queue,
        capacity=CapacityTable(_limits={"ark": {"image": 5, "video": 2}}, _defaults={"image": 5, "video": 2}),
        executor=stub_executors.execute,
        resume_executor=fake_resume,
    )
    await worker._recovery.handle_orphans()
    await worker._recovery.wait_dispatchers()

    assert len(emitted_fail_batches) == 1
    assert len(emitted_fail_batches[0]) == 9
    for i in range(8):
        assert await task_status(worker_db, f"orphan-img-{i}") == "failed"
    assert await task_status(worker_db, dep["task_id"]) == "failed"

    assert sorted(resumed_ids) == ["orphan-vid-0", "orphan-vid-1"]
    assert await task_status(worker_db, "orphan-vid-0") == "succeeded"
    assert await task_status(worker_db, "orphan-vid-1") == "succeeded"


async def test_bulk_cancel_and_bulk_fail_preserve_strict_updated_at_monotonicity(session_factory) -> None:
    """Both cancel_batch_tasks and bulk_mark_failed strictly advance updated_at past prior timestamps."""
    queue = GenerationQueue(session_factory=session_factory)
    future_ts = datetime.now(UTC) + timedelta(seconds=5)

    bid = await queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=_snapshot("M1"),
        blocked=[],
        source="webui",
    )
    parent = await queue.enqueue_task(
        project_name="demo",
        task_type="storyboard",
        media_type="image",
        resource_id="M1",
        script_file="episode_1.json",
        batch_id=bid,
        batch_unit_id="M1",
    )
    dep = await queue.enqueue_task(
        project_name="demo",
        task_type="video",
        media_type="video",
        resource_id="M1_DEP",
        dependency_task_id=parent["task_id"],
    )
    await queue.mark_generation_batch_submitted(project_name="demo", batch_id=bid)
    async with session_factory() as s:
        await s.execute(
            update(Task).where(Task.task_id.in_([parent["task_id"], dep["task_id"]])).values(updated_at=future_ts)
        )
        await s.commit()

    await queue.cancel_generation_batch(project_name="demo", batch_id=bid)
    parent_after = await queue.get_task(parent["task_id"])
    dep_after = await queue.get_task(dep["task_id"])
    assert parent_after is not None
    assert dep_after is not None
    assert datetime.fromisoformat(parent_after["updated_at"]) > future_ts
    assert datetime.fromisoformat(dep_after["updated_at"]) > datetime.fromisoformat(parent_after["updated_at"])

    await seed_running_task(
        session_factory,
        "mono-orphan",
        task_type="storyboard",
        media_type="image",
        resource_id="MONO_R",
        updated_at=future_ts,
    )
    dep2 = await queue.enqueue_task(
        project_name="demo",
        task_type="video",
        media_type="video",
        resource_id="MONO_DEP",
        dependency_task_id="mono-orphan",
    )
    async with session_factory() as s:
        await s.execute(update(Task).where(Task.task_id == dep2["task_id"]).values(updated_at=future_ts))
        await s.commit()

    affected = await queue.bulk_mark_tasks_failed([("mono-orphan", "[restart_lost_image]")])
    assert affected == 1
    root_after = await queue.get_task("mono-orphan")
    dep2_after = await queue.get_task(dep2["task_id"])
    assert root_after is not None
    assert dep2_after is not None
    assert datetime.fromisoformat(root_after["updated_at"]) > future_ts
    assert datetime.fromisoformat(dep2_after["updated_at"]) > datetime.fromisoformat(root_after["updated_at"])
