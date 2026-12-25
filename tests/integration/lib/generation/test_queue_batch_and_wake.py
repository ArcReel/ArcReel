"""Integration tests for event-driven worker wake, batch enqueue/cancel, and bulk orphan recovery."""

import asyncio
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import event

from lib.db.base import DEFAULT_USER_ID
from lib.db.models.task import Task
from lib.generation.generation_batch import (
    GenerationBatchRequestedItem,
    GenerationBatchRequestSnapshot,
)
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_queue_client import (
    TaskSpec,
    _enqueue_sequentially,
    submit_generation_batch,
)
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


def _setup_storyboard_project(pm: ProjectManager, name: str, num_shots: int = 20) -> Path:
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
    unsub = queue.add_enqueue_listener(lambda: _inc())

    def _inc() -> None:
        nonlocal wake_notifications
        wake_notifications += 1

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
        # Cancel free task before starting worker so worker starts idle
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
    # Use a long poll_interval so any stall on poll_interval would clearly exceed our assertions.
    worker.poll_interval = 2.0
    monkeypatch.setattr(worker, "reload_limits", lambda: asyncio.sleep(0))

    await worker.start()
    try:
        for _ in range(50):
            if worker._owns_lease:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.08)  # park worker in _wait_for_wake(2.0)

        # 1. Idle enqueue wakes worker immediately (well below 2.0s poll_interval)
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
        wake_to_start = started_at[res["task_id"]] - t_after_enqueue
        assert wake_to_start < 0.5

        await asyncio.sleep(0.08)

        # 2. Wave throughput: 15 x 40ms @ concurrency=5 should finish well under 1.0s (no 2.0s wave stall)
        wave_ids = [f"E1S{i:03d}" for i in range(2, 17)]
        specs = [
            TaskSpec.from_request(
                task_type="storyboard",
                media_type="image",
                resource_id=sid,
                prompt=f"wave {sid}",
                script_file="episode_1.json",
                extra_payload={"_sleep": 0.04},
            )
            for sid in wave_ids
        ]
        target_done = finished_count + 15
        done_event.clear()
        t_wave0 = time.perf_counter()
        await submit_generation_batch(
            project_name="demo",
            operation="generate_storyboards",
            requested=_snapshot(*wave_ids),
            blocked=[],
            specs=specs,
            source="webui",
            queue=queue,
        )
        await asyncio.wait_for(done_event.wait(), timeout=1.5)
        wave_elapsed = time.perf_counter() - t_wave0
        assert wave_elapsed < 1.5

        # 3. Cross-process polling fallback still picks up tasks inserted without local wake listener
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


async def test_submit_generation_batch_caches_reads_and_preserves_dedupe_conflict_and_stop_on_failure(
    tmp_path: Path, session_factory, monkeypatch
) -> None:
    pm = ProjectManager(tmp_path / "projects")
    _setup_storyboard_project(pm, "demo", num_shots=25)
    use_project_manager(monkeypatch, pm)
    bind_session_factory(monkeypatch, session_factory)
    queue = GenerationQueue(session_factory=session_factory, project_manager=pm)

    load_project_calls = 0
    load_script_calls = 0
    orig_lp = pm.load_project
    orig_ls = pm.load_script

    def counted_lp(*a, **kw):
        nonlocal load_project_calls
        load_project_calls += 1
        return orig_lp(*a, **kw)

    def counted_ls(*a, **kw):
        nonlocal load_script_calls
        load_script_calls += 1
        return orig_ls(*a, **kw)

    monkeypatch.setattr(pm, "load_project", counted_lp)
    monkeypatch.setattr(pm, "load_script", counted_ls)

    # Track SQL commits
    commits = 0
    sync_engine = session_factory.kw["bind"].sync_engine

    def on_commit(_conn) -> None:
        nonlocal commits
        commits += 1

    # 1. Fresh 20-shot submit: 1 load_project, 1 load_script, chunked commits (<< 20)
    ids = [f"E1S{i:03d}" for i in range(1, 21)]
    specs = [
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id=sid,
            prompt=f"Shot {sid}",
            script_file="episode_1.json",
            source="webui",
        )
        for sid in ids
    ]
    event.listen(sync_engine, "commit", on_commit)
    try:
        batch1, enq1, fail1 = await submit_generation_batch(
            project_name="demo",
            operation="generate_storyboards",
            requested=_snapshot(*ids),
            blocked=[],
            specs=specs,
            source="webui",
            queue=queue,
        )
    finally:
        event.remove(sync_engine, "commit", on_commit)

    assert len(enq1) == 20
    assert not fail1
    assert load_project_calls == 1
    assert load_script_calls == 1
    assert commits <= 5

    # 2. Identical re-submit collapses onto original batch with receipt="existing"
    batch2, enq2, fail2 = await submit_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=_snapshot(*ids),
        blocked=[],
        specs=specs,
        source="webui",
        queue=queue,
    )
    assert not fail2
    assert batch2.batch_id == batch1.batch_id
    assert all(item.deduped for item in enq2)
    assert all(m.receipt == "existing" for m in batch2.members)

    # 3. Mixed batch: one active conflict (different generation_options) + one fresh shot
    conflict_specs = [
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S001",
            prompt="Shot E1S001",
            script_file="episode_1.json",
            source="webui",
            extra_payload={"generation_options": {"seed": 999}},
        ),
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S021",
            prompt="Shot E1S021",
            script_file="episode_1.json",
            source="webui",
        ),
    ]
    batch3, enq3, fail3 = await submit_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=_snapshot("E1S001", "E1S021"),
        blocked=[],
        specs=conflict_specs,
        source="webui",
        queue=queue,
    )
    assert [e.resource_id for e in enq3] == ["E1S021"]
    assert len(fail3) == 1
    assert fail3[0].resource_id == "E1S001"
    assert fail3[0].enqueue_problem is not None
    assert fail3[0].enqueue_problem.code == "generation_active_task_conflict"
    assert batch3.batch_id != batch1.batch_id

    # 4. stop_on_failure=True vs False when a middle item fails validation against batch ownership
    bid = await queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=_snapshot("E1S022", "E1S024"),
        blocked=[],
        source="webui",
    )
    mixed_specs = [
        TaskSpec.from_request(
            task_type="storyboard", media_type="image", resource_id="E1S022", prompt="p", script_file="episode_1.json"
        ),
        TaskSpec.from_request(
            task_type="storyboard", media_type="image", resource_id="E1S023", prompt="p", script_file="episode_1.json"
        ),
        TaskSpec.from_request(
            task_type="storyboard", media_type="image", resource_id="E1S024", prompt="p", script_file="episode_1.json"
        ),
    ]
    enq_stop, fail_stop = await _enqueue_sequentially(
        project_name="demo",
        specs=mixed_specs,
        stop_on_failure=True,
        require_worker=False,
        batch_id=bid,
        queue=queue,
    )
    assert [e.resource_id for e in enq_stop] == ["E1S022"]
    assert [f.resource_id for f in fail_stop] == ["E1S023", "E1S024"]
    assert all(f.enqueue_interrupted for f in fail_stop)
    await queue.mark_generation_batch_submitted(project_name="demo", batch_id=bid)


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

    # Claim 2 tasks: leave 1 running and mark 1 succeeded
    t_run = await queue.claim_next_task("image")
    t_done = await queue.claim_next_task("image")
    assert t_run is not None
    assert t_done is not None
    await queue.mark_task_succeeded(t_done["task_id"], {})

    # Add a 2-level dependent chain off one of the queued batch tasks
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
    event.listen(sync_engine, "commit", lambda _c: _bump())

    def _bump() -> None:
        nonlocal commits
        commits += 1

    result = await queue.cancel_generation_batch(project_name="demo", batch_id=batch_id)
    assert len(result.cancelled) == 10
    assert result.skipped_running == [t_run["task_id"]]
    assert result.skipped_terminal == [t_done["task_id"]]
    assert commits == 1
    assert len(emitted_batches) == 1
    # 10 queued batch members + child + grandchild = 12 terminal events in ONE batch!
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
    concurrent_session_factory, staged_project, monkeypatch
) -> None:
    import lib.generation.generation_queue as gq_mod

    worker_db = concurrent_session_factory
    bind_session_factory(monkeypatch, worker_db)
    queue = GenerationQueue(session_factory=worker_db)

    # Seed 8 non-resumable image orphans
    for i in range(8):
        await seed_running_task(
            worker_db,
            f"orphan-img-{i}",
            task_type="storyboard",
            media_type="image",
            resource_id=f"IMG{i}",
            provider_id="gemini-aistudio",
        )

    # Seed a queued dependent on orphan-img-0
    dep = await queue.enqueue_task(
        project_name="demo",
        task_type="video",
        media_type="video",
        resource_id="DEP_VID",
        dependency_task_id="orphan-img-0",
    )

    # Seed 2 resumable ark video orphans (distinct user_ids matching storyboard_resume_task fixture)
    from lib.db.models.user import User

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

    # All 8 image orphans + 1 cascaded dependent failed in ONE batch emission!
    assert len(emitted_fail_batches) == 1
    assert len(emitted_fail_batches[0]) == 9
    for i in range(8):
        assert await task_status(worker_db, f"orphan-img-{i}") == "failed"
    assert await task_status(worker_db, dep["task_id"]) == "failed"

    # Both resumable video orphans were preserved and resumed to succeeded!
    assert sorted(resumed_ids) == ["orphan-vid-0", "orphan-vid-1"]
    assert await task_status(worker_db, "orphan-vid-0") == "succeeded"
    assert await task_status(worker_db, "orphan-vid-1") == "succeeded"


async def test_admission_file_locks_releases_partial_locks_on_contention_no_deadlock() -> None:
    """Contention on a later key releases earlier keys before sleeping so single-shot callers never starve."""
    from lib.generation.generation_admission import admission_file_lock, admission_file_locks

    b_held = asyncio.Event()
    release_b = asyncio.Event()
    batch_entered = asyncio.Event()

    async def hold_b() -> None:
        async with admission_file_lock("proj", "B"):
            b_held.set()
            await release_b.wait()

    async def acquire_batch() -> None:
        async with admission_file_locks([("proj", "B"), ("proj", "A")]):
            batch_entered.set()

    holder = asyncio.create_task(hold_b())
    await asyncio.wait_for(b_held.wait(), timeout=2.0)

    batch_task = asyncio.create_task(acquire_batch())
    # Give batch_task time to attempt A then hit contention on B
    await asyncio.sleep(0.08)
    assert not batch_entered.is_set()

    # Because batch_task released A upon hitting contention on B, single-shot lock on A succeeds immediately!
    async with asyncio.timeout(0.5):
        async with admission_file_lock("proj", "A"):
            pass

    release_b.set()
    await asyncio.wait_for(asyncio.gather(holder, batch_task), timeout=2.0)
    assert batch_entered.is_set()


async def test_enqueue_batch_mixed_chunk_dedupe_conflict_integrity_race_and_stop_on_failure(
    tmp_path: Path, session_factory, monkeypatch
) -> None:
    """Mixed chunk (fresh + dedupe + conflict + stop_on_failure) and IntegrityError race fall back cleanly."""
    from sqlalchemy.exc import IntegrityError

    from lib.db.repositories.task_repo import TaskRepository

    pm = ProjectManager(tmp_path / "projects")
    _setup_storyboard_project(pm, "demo", num_shots=10)
    use_project_manager(monkeypatch, pm)
    bind_session_factory(monkeypatch, session_factory)
    queue = GenerationQueue(session_factory=session_factory, project_manager=pm)

    # Seed E1S002 (matching dedupe) and E1S003 (conflicting options)
    seed_bid = await queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=_snapshot("E1S002", "E1S003"),
        blocked=[],
        source="webui",
    )
    existing_dedupe = await queue.enqueue_task(
        project_name="demo",
        task_type="storyboard",
        media_type="image",
        resource_id="E1S002",
        script_file="episode_1.json",
        payload={"prompt": "Shot E1S002"},
        batch_id=seed_bid,
        batch_unit_id="E1S002",
    )
    await queue.enqueue_task(
        project_name="demo",
        task_type="storyboard",
        media_type="image",
        resource_id="E1S003",
        script_file="episode_1.json",
        payload={"prompt": "Shot E1S003"},
        batch_id=seed_bid,
        batch_unit_id="E1S003",
    )
    await queue.mark_generation_batch_submitted(project_name="demo", batch_id=seed_bid)

    # 1. Mixed 5-item chunk: E1S001 (fresh), E1S002 (dedupe), E1S003 (conflict), E1S004 (unowned -> stop), E1S005 (interrupted)
    mixed_bid = await queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=_snapshot("E1S001", "E1S002", "E1S003", "E1S005"),
        blocked=[],
        source="webui",
    )
    mixed_specs = [
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S001",
            prompt="Shot E1S001",
            script_file="episode_1.json",
        ),
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S002",
            prompt="Shot E1S002",
            script_file="episode_1.json",
        ),
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S003",
            prompt="Shot E1S003",
            script_file="episode_1.json",
            extra_payload={"generation_options": {"seed": 42}},
        ),
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S004",
            prompt="Shot E1S004",
            script_file="episode_1.json",
        ),
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id="E1S005",
            prompt="Shot E1S005",
            script_file="episode_1.json",
        ),
    ]
    enq, fails = await _enqueue_sequentially(
        project_name="demo",
        specs=mixed_specs,
        stop_on_failure=True,
        require_worker=False,
        batch_id=mixed_bid,
        queue=queue,
    )
    assert [(e.resource_id, e.deduped) for e in enq] == [("E1S001", False), ("E1S002", True)]
    assert enq[1].task_id == existing_dedupe["task_id"]
    assert [f.resource_id for f in fails] == ["E1S003", "E1S004", "E1S005"]
    assert fails[0].enqueue_problem is not None
    assert fails[0].enqueue_problem.code == "generation_active_task_conflict"
    assert not fails[0].enqueue_interrupted
    assert fails[1].enqueue_interrupted
    assert fails[2].enqueue_interrupted
    await queue.mark_generation_batch_submitted(project_name="demo", batch_id=mixed_bid)

    # 2. Simulated IntegrityError during chunked enqueue_batch_fresh falls back cleanly with zero lost items
    real_batch_fresh = TaskRepository.enqueue_batch_fresh
    called_once = False

    async def fail_once_integrity(self, **kwargs):
        nonlocal called_once
        if not called_once:
            called_once = True
            raise IntegrityError("INSERT", {}, Exception("simulated race"))
        return await real_batch_fresh(self, **kwargs)

    monkeypatch.setattr(TaskRepository, "enqueue_batch_fresh", fail_once_integrity)
    race_specs = [
        TaskSpec.from_request(
            task_type="storyboard",
            media_type="image",
            resource_id=sid,
            prompt=f"Shot {sid}",
            script_file="episode_1.json",
        )
        for sid in ("E1S006", "E1S007", "E1S008")
    ]
    race_batch, race_enq, race_fail = await submit_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=_snapshot("E1S006", "E1S007", "E1S008"),
        blocked=[],
        specs=race_specs,
        source="webui",
        queue=queue,
    )
    assert called_once
    assert not race_fail
    assert [e.resource_id for e in race_enq] == ["E1S006", "E1S007", "E1S008"]
    assert len(race_batch.members) == 3


async def test_bulk_cancel_and_bulk_fail_preserve_strict_updated_at_monotonicity(session_factory) -> None:
    """Both cancel_batch_tasks and bulk_mark_failed strictly advance updated_at even past future timestamps."""
    from datetime import timedelta

    from sqlalchemy import update

    queue = GenerationQueue(session_factory=session_factory)
    future_ts = datetime.now(UTC) + timedelta(seconds=5)

    # 1. cancel_generation_batch monotonicity (parent + cascaded dependent)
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

    # 2. bulk_mark_tasks_failed monotonicity (running root + cascaded dependent)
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
