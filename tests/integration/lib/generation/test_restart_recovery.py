import asyncio
from typing import Any

import pytest

from lib.db.models.api_call import ApiCall
from lib.generation.generation_worker import GenerationWorker
from tests.integration.lib.generation.worker_support import (
    FakeWorkerQueue,
    capacity_table,
    db_queue,
    seed_running_task,
    storyboard_resume_task,
    stub_executors,
    task_status,
)


def _worker_storyboard_checkpoint(task_id: str, *, provider_id: str = "ark") -> dict[str, Any]:
    return dict(storyboard_resume_task(task_id, provider_id=provider_id)["execution_checkpoint_json"])


def _storyboard_orphan(task_id: str, *, provider_id: str = "ark", job_id: str = "job-1") -> dict[str, Any]:
    return {**storyboard_resume_task(task_id, provider_id=provider_id, job_id=job_id), "status": "running"}


async def test_expired_resume_preserves_http_status_without_job_details(bound_db_factory, staged_project, monkeypatch):
    from collections import deque

    import httpx2

    from arcreel_market_core.video_backend_contract import ResumeExpiredError
    from lib.telemetry.client import telemetry

    monkeypatch.setattr(telemetry, "_enabled", True)
    monkeypatch.setattr(telemetry, "_queue", deque())
    task = _storyboard_orphan("orphan", job_id="private_job")
    await seed_running_task(bound_db_factory, "orphan", provider_job_id=task["provider_job_id"])

    async def resume(_task, *, job_id):
        request = httpx2.Request("GET", "https://example.test/private_job")
        cause = httpx2.HTTPStatusError(
            "private_reason", request=request, response=httpx2.Response(404, request=request)
        )
        raise ResumeExpiredError(job_id=job_id, provider="ark") from cause

    worker = GenerationWorker(queue=db_queue(bound_db_factory), executor=stub_executors.execute, resume_executor=resume)
    await worker._resume.run(task)

    [props] = [e["properties"] for e in telemetry._queue if e["event"] == "task_finished"]
    assert (props["failure_code"], props["failure_stage"], props["http_status"]) == (
        "resume_expired_detail",
        "poll",
        404,
    )
    assert "private_" not in str(telemetry._queue)


class TestRestartRecovery:
    """重启自愈：孤儿分流（ADR 0011）与后台续跑派发。"""

    @pytest.mark.asyncio
    async def test_handle_orphan_discard_paths_zero_rows_leave_task_untouched(self, bound_db_factory, staged_project):
        """丢弃路径的 mark_failed 命中 0 行（扫描后行已离开 running）：任务保持原状，不被改判为 cancelled。"""
        from lib.backends.providers import PROVIDER_GROK
        from lib.generation.generation_queue import GenerationQueue

        stale_snapshot = [
            {
                "task_id": "img-raced",
                "status": "running",
                "provider_id": "gemini-aistudio",
                "provider_job_id": None,
                "media_type": "image",
                "task_type": "storyboard",
                "payload": {},
                "project_name": "demo",
            },
            _storyboard_orphan("grok-raced", provider_id=PROVIDER_GROK, job_id="job"),
        ]

        class _StaleScanQueue(GenerationQueue):
            async def list_orphan_tasks_on_start(self):
                return stale_snapshot

        await seed_running_task(
            bound_db_factory, "img-raced", task_type="storyboard", media_type="image", status="queued", started_at=None
        )
        await seed_running_task(bound_db_factory, "grok-raced", status="queued", started_at=None)

        worker = GenerationWorker(
            queue=_StaleScanQueue(session_factory=bound_db_factory),
            executor=stub_executors.execute,
            resume_executor=stub_executors.execute_resume,
        )
        await worker._recovery.handle_orphans()

        assert await task_status(bound_db_factory, "img-raced") == "queued"
        assert await task_status(bound_db_factory, "grok-raced") == "queued"

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("bound_db_factory")
    async def test_handle_orphan_dispatcher_respects_pool_capacity(self, monkeypatch, staged_project):
        """后台 dispatcher 受 video 容量约束分批 promote 进 INFLIGHT，
        任一时刻 inflight 占用 ≤ cap（pending 不消耗 sem，不计入此上限）。"""
        queue = FakeWorkerQueue()
        queue._orphans = [_storyboard_orphan(f"orphan-{i}", job_id=f"job-{i}") for i in range(4)]
        worker = GenerationWorker(
            queue=queue,
            capacity=capacity_table({"ark": {"image": 0, "video": 2}}),
            executor=stub_executors.execute,
            resume_executor=stub_executors.execute_resume,
        )

        started: asyncio.Queue[str] = asyncio.Queue()
        gates = {task["task_id"]: asyncio.Event() for task in queue._orphans}
        active = 0
        peak = 0

        async def gated(task, *, job_id):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            started.put_nowait(task["task_id"])
            await gates[task["task_id"]].wait()
            active -= 1
            return {"job_id": job_id}

        monkeypatch.setattr(stub_executors, "resume", gated)
        async with asyncio.timeout(5):
            await worker._recovery.handle_orphans()
            first = await started.get()
            await started.get()
            gates[first].set()
            await started.get()
            for gate in gates.values():
                gate.set()
            await worker._recovery.wait_dispatchers()
        assert peak == 2
        assert len(queue.succeeded) == 4

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("bound_db_factory")
    async def test_handle_orphan_dispatcher_exits_on_stop_event(self, monkeypatch, staged_project):
        """`_stop_event` 触发时 dispatcher 干净退出，不再 dispatch 剩余 orphan。"""
        queue = FakeWorkerQueue()
        queue._orphans = [_storyboard_orphan(f"orphan-{i}", job_id=f"job-{i}") for i in range(3)]
        worker = GenerationWorker(
            queue=queue,
            capacity=capacity_table({"ark": {"image": 0, "video": 1}}),
            executor=stub_executors.execute,
            resume_executor=stub_executors.execute_resume,
        )

        dispatched_count = 0
        first_dispatched = asyncio.Event()
        block_gate = asyncio.Event()

        async def _maybe_block(_task, *, job_id):
            nonlocal dispatched_count
            dispatched_count += 1
            first_dispatched.set()
            await block_gate.wait()
            return {"job_id": job_id}

        monkeypatch.setattr(stub_executors, "resume", _maybe_block)

        await worker._recovery.handle_orphans()
        await asyncio.wait_for(first_dispatched.wait(), timeout=1.0)
        assert dispatched_count == 1
        worker._stop_event.set()
        block_gate.set()
        async with asyncio.timeout(5):
            await worker._recovery.wait_dispatchers()
        assert dispatched_count == 1, f"stop_event 后不应再 dispatch，实际 dispatched={dispatched_count}"


async def test_shutdown_during_orphan_recheck_leaves_task_for_restart(staged_project):
    rechecking = asyncio.Event()
    release_recheck = asyncio.Event()
    resumed = []

    class Queue(FakeWorkerQueue):
        async def get_task(self, task_id):
            rechecking.set()
            await release_recheck.wait()
            return await super().get_task(task_id)

    async def resume(task, *, job_id):
        resumed.append(job_id)
        return {"job_id": job_id}

    queue = Queue()
    orphan = _storyboard_orphan("orphan")
    worker = GenerationWorker(queue=queue, executor=stub_executors.execute, resume_executor=resume)
    async with asyncio.timeout(3):
        dispatch = asyncio.create_task(worker._recovery.dispatch_resumable({"ark": [orphan]}))
        try:
            await rechecking.wait()
            worker.stop_admission()
        finally:
            release_recheck.set()
            await dispatch
    assert resumed == []
    assert (await queue.get_task(orphan["task_id"]))["status"] == "running"


async def test_committed_video_success_write_rechecks_project_identity(concurrent_session_factory):
    from lib.artifacts.version_manager import VersionManager
    from lib.db.repositories.project_records import retire_project_records
    from lib.generation.generation_queue import GenerationQueue
    from lib.project.project_manager import get_project_manager

    worker_db = concurrent_session_factory
    manager = get_project_manager()
    project = manager.create_project("demo")
    source = project / "source.mp4"
    source.write_bytes(b"committed video")
    VersionManager(project).add_version("videos", "E1S01", "prompt", source, task_id="orphan")
    await seed_running_task(worker_db, "orphan")
    resumed = []

    class Queue(GenerationQueue):
        async def mark_task_succeeded(self, task_id, result, **kwargs):
            async with worker_db() as session:
                await retire_project_records(session, "demo")
                await session.commit()
            return await super().mark_task_succeeded(task_id, result, **kwargs)

    async def resume(task, *, job_id):
        resumed.append(job_id)
        return {}

    queue = Queue(session_factory=worker_db)
    worker = GenerationWorker(queue=queue, executor=stub_executors.execute, resume_executor=resume)
    await worker._recovery.handle_orphans()
    await worker._recovery.wait_dispatchers()
    row = await queue.get_task("orphan")
    assert (row["status"], row["error_message"]) == ("failed", "[project_deleted_during_task]")
    assert resumed == []


async def test_accepted_retry_survives_disconnect_and_shutdown_with_another_dispatcher(
    concurrent_session_factory, staged_project, monkeypatch
):
    from lib.db.models.user import User
    from lib.db.repositories.usage_repo import SettlementInput, UsageRepository
    from lib.generation.generation_queue import GenerationQueue
    from lib.generation.generation_worker import WorkerStoppingError
    from lib.generation.task_failure import encode_failure
    from tests.fakes import bind_session_factory

    worker_db = concurrent_session_factory
    bind_session_factory(monkeypatch, worker_db)
    committed = asyncio.Event()
    handoff_joined = asyncio.Event()
    return_from_commit = asyncio.Event()
    entered = {tid: asyncio.Event() for tid in ("old", "retry")}
    finish = {tid: asyncio.Event() for tid in entered}
    executions = []

    class Queue(GenerationQueue):
        async def retry_artifact_download(self, task_id):
            row = await super().retry_artifact_download(task_id)
            handoff = asyncio.current_task()
            assert handoff is not None
            add_done_callback = handoff.add_done_callback

            def observe_join(callback, **kwargs):
                add_done_callback(callback, **kwargs)
                handoff_joined.set()

            monkeypatch.setattr(handoff, "add_done_callback", observe_join)
            committed.set()
            await return_from_commit.wait()
            return row

    async def resume(task, *, job_id):
        tid = task["task_id"]
        executions.append(tid)
        entered[tid].set()
        await finish[tid].wait()
        return {"job_id": job_id}

    async with worker_db() as session:
        session.add_all(User(id=tid, username=tid) for tid in entered)
        await session.commit()
    for tid in entered:
        await seed_running_task(
            worker_db,
            tid,
            provider_id="ark",
            provider_job_id=tid,
            user_id=tid,
            script_file="scripts/episode_1.json",
            execution_checkpoint_json=_worker_storyboard_checkpoint(tid),
        )
    queue = Queue(session_factory=worker_db)
    await queue.mark_task_failed("retry", encode_failure("artifact_download_failed", detail="test"))
    async with worker_db() as session:
        usage = UsageRepository(session)
        call_id = await usage.start_call(
            project_name="demo", call_type="video", model="m", provider="ark", task_id="retry"
        )
        await usage.finish_call(
            call_id, status="failed", settlement=SettlementInput(cost_amount=0), error_message="download failed"
        )
        await session.commit()

    async def assert_retry_unchanged() -> None:
        assert await task_status(worker_db, "retry") == "failed"
        async with worker_db() as session:
            call = await session.get(ApiCall, call_id)
            assert call is not None
            assert (call.status, call.error_message) == ("failed", "download failed")

    stopped = GenerationWorker(queue=queue, executor=stub_executors.execute, resume_executor=resume)
    stopped.stop_admission()
    with pytest.raises(WorkerStoppingError):
        await stopped.retry_artifact_download("retry")
    await assert_retry_unchanged()

    pre_stop_entered = asyncio.Event()
    pre_stop_release = asyncio.Event()
    orig_read_timeout = GenerationWorker.__module__

    async def slow_timeout() -> int:
        pre_stop_entered.set()
        await pre_stop_release.wait()
        return 300

    with monkeypatch.context() as mp:
        mp.setattr(f"{orig_read_timeout}.read_video_poll_timeout_seconds", slow_timeout)
        stopping_mid_await = GenerationWorker(queue=queue, executor=stub_executors.execute, resume_executor=resume)
        mid_req = asyncio.create_task(stopping_mid_await.retry_artifact_download("retry"))
        await asyncio.wait_for(pre_stop_entered.wait(), timeout=3)
        stopping_mid_await.stop_admission()
        pre_stop_release.set()
        with pytest.raises(WorkerStoppingError):
            await asyncio.wait_for(mid_req, timeout=3)
        await asyncio.wait_for(stopping_mid_await.stop(), timeout=3)
    await assert_retry_unchanged()
    worker = GenerationWorker(
        queue=queue,
        capacity=capacity_table({"ark": {"video": 0}}),
        executor=stub_executors.execute,
        resume_executor=resume,
    )
    async with asyncio.timeout(5):
        await worker._recovery.handle_orphans()
        await entered["old"].wait()
        request = asyncio.create_task(worker.retry_artifact_download("retry"))
        await committed.wait()
        await worker._recovery.handle_orphans()
        worker.stop_admission()
        stopping = asyncio.create_task(worker.stop())
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        finish["old"].set()
        try:
            await handoff_joined.wait()
            assert not stopping.done()
        finally:
            return_from_commit.set()
        await entered["retry"].wait()
        assert not stopping.done()
        finish["retry"].set()
        await stopping
    assert executions == ["old", "retry"]
    assert await task_status(worker_db, "retry") == "succeeded"
    assert await task_status(worker_db, "old") == "succeeded"


async def test_retry_of_failure_waits_for_old_resume_to_settle(staged_project, bound_db_factory, monkeypatch):
    failed = asyncio.Event()
    settling = asyncio.Event()
    release_settlement = asyncio.Event()
    retry_waiting = asyncio.Event()
    reopened = asyncio.Event()
    task = _storyboard_orphan("finishing")
    runs = []

    class Queue(FakeWorkerQueue):
        status = "running"

        async def get_task(self, task_id):
            if self.status == "failed":
                retry_waiting.set()
            return {"status": self.status}

        async def mark_task_failed(self, task_id, error):
            self.status = "failed"
            failed.set()
            return 1

        async def retry_artifact_download(self, task_id):
            reopened.set()
            self.status = "running"
            return task.copy()

    async def resume(task, *, job_id):
        runs.append(job_id)
        if len(runs) == 1:
            raise OSError("download failed")
        return {"job_id": job_id}

    queue = Queue()
    queue._orphans = [task]
    worker = GenerationWorker(queue=queue, executor=stub_executors.execute, resume_executor=resume)

    async def settle_old_call(*_args, **_kwargs):
        settling.set()
        await release_settlement.wait()

    monkeypatch.setattr(worker._resume, "settle_unresumable_call", settle_old_call)
    async with asyncio.timeout(5):
        await worker._recovery.handle_orphans()
        await failed.wait()
        request = asyncio.create_task(worker.retry_artifact_download("finishing"))
        try:
            await settling.wait()
            await retry_waiting.wait()
            assert not reopened.is_set()
        finally:
            release_settlement.set()
            await request
            await worker.stop()
    assert runs == ["job-1", "job-1"]
    assert queue.succeeded == [("finishing", {"job_id": "job-1"})]


async def test_rejected_retry_does_not_leave_orphan_without_an_executor(staged_project, bound_db_factory):
    eligibility = asyncio.Event()
    release_eligibility = asyncio.Event()
    scanned = asyncio.Event()
    task = _storyboard_orphan("orphan")

    class Queue(FakeWorkerQueue):
        async def list_orphan_tasks_on_start(self):
            scanned.set()
            return await super().list_orphan_tasks_on_start()

        async def retry_artifact_download(self, task_id):
            eligibility.set()
            await release_eligibility.wait()
            raise ValueError("task is already running")

    queue = Queue()
    queue._orphans = [task]

    async def resume(task, *, job_id):
        return {"job_id": job_id}

    worker = GenerationWorker(queue=queue, executor=stub_executors.execute, resume_executor=resume)
    async with asyncio.timeout(5):
        request = asyncio.create_task(worker.retry_artifact_download("orphan"))
        await eligibility.wait()
        worker.wake()
        cycle = asyncio.create_task(worker._run_cycle())
        try:
            await scanned.wait()
        finally:
            release_eligibility.set()
            with pytest.raises(ValueError, match="already running"):
                await request
            await cycle
        worker.wake()
        await worker._run_cycle()
        await worker._recovery.wait_dispatchers()
    assert [task_id for task_id, _ in queue.succeeded] == ["orphan"]


async def test_retry_reopens_call_only_after_interrupted_call_settlement(staged_project, bound_db_factory, monkeypatch):
    settling = asyncio.Event()
    release_settlement = asyncio.Event()
    retry_ready = asyncio.Event()
    reopened = asyncio.Event()
    task = _storyboard_orphan("retry")

    class Queue(FakeWorkerQueue):
        async def retry_artifact_download(self, task_id):
            reopened.set()
            return task.copy()

    async def settle(**_kwargs):
        settling.set()
        await release_settlement.wait()
        return 0

    async def read_timeout():
        retry_ready.set()
        return 300

    async def resume(task, *, job_id):
        return {"job_id": job_id}

    monkeypatch.setattr("lib.generation.generation_worker.read_video_poll_timeout_seconds", read_timeout)
    queue = Queue()
    worker = GenerationWorker(
        queue=queue,
        executor=stub_executors.execute,
        resume_executor=resume,
        settle_interrupted_calls=settle,
    )
    async with asyncio.timeout(5):
        worker.wake()
        cycle = asyncio.create_task(worker._run_cycle())
        await settling.wait()
        request = asyncio.create_task(worker.retry_artifact_download("retry"))
        try:
            await retry_ready.wait()
            assert not reopened.is_set()
        finally:
            release_settlement.set()
            await cycle
            await request
            await worker.stop()
    assert [task_id for task_id, _ in queue.succeeded] == ["retry"]


async def test_failed_recheck_waits_for_next_scan(staged_project, bound_db_factory):
    rechecked = asyncio.Event()
    completed = asyncio.Event()
    polls = []
    scans = 0

    class Queue(FakeWorkerQueue):
        async def list_orphan_tasks_on_start(self):
            nonlocal scans
            scans += 1
            return [_storyboard_orphan("transient")]

        async def get_task(self, task_id):
            if scans == 1 and rechecked.is_set():
                raise TimeoutError("database unavailable")
            rechecked.set()
            return await super().get_task(task_id)

    async def resume(task, *, job_id):
        polls.append(scans)
        completed.set()
        return {"job_id": job_id}

    worker = GenerationWorker(queue=Queue(), executor=stub_executors.execute, resume_executor=resume)
    worker.poll_interval = 0.01
    await worker.start()
    try:
        await asyncio.wait_for(completed.wait(), timeout=5)
    finally:
        await worker.stop()
    assert len(polls) == 1
    assert polls[0] > 1


@pytest.mark.parametrize("task_type", ["video", "storyboard"])
async def test_unresumable_task_settles_pending_call(bound_db_factory, staged_project, task_type):
    from lib.db.repositories.usage_repo import UsageRepository

    task = _storyboard_orphan("broken")
    task.update(
        task_type=task_type,
        execution_checkpoint_json=None,
        provider_job_id=None if task_type == "storyboard" else "job",
    )
    await seed_running_task(bound_db_factory, "broken", task_type=task_type, provider_job_id=task["provider_job_id"])
    async with bound_db_factory() as session:
        call_id = await UsageRepository(session).start_call(
            project_name="demo", call_type="video", model="m", provider="ark", task_id="broken"
        )
        await session.commit()
    worker = GenerationWorker(
        queue=db_queue(bound_db_factory), executor=stub_executors.execute, resume_executor=stub_executors.execute_resume
    )
    await worker._resume.run(task)
    assert await task_status(bound_db_factory, "broken") == "failed"
    async with bound_db_factory() as session:
        call = await session.get(ApiCall, call_id)
        assert call is not None
        assert call.status == "failed"


@pytest.mark.usefixtures("bound_db_factory", "staged_project")
async def test_separate_download_retries_share_provider_capacity():
    class Queue(FakeWorkerQueue):
        async def retry_artifact_download(self, task_id):
            return _storyboard_orphan(task_id, job_id=task_id)

    entered = asyncio.Queue()
    finish = asyncio.Event()

    async def resume(task, *, job_id):
        entered.put_nowait(job_id)
        await finish.wait()
        return {"job_id": job_id}

    queue = Queue()
    worker = GenerationWorker(
        queue=queue,
        capacity=capacity_table({"ark": {"video": 1}}),
        executor=stub_executors.execute,
        resume_executor=resume,
    )
    async with asyncio.timeout(5):
        try:
            await worker.retry_artifact_download("first")
            assert await entered.get() == "first"
            await worker.retry_artifact_download("second")
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(entered.get(), timeout=0.2)
        finally:
            finish.set()
            await worker.stop()
    assert [tid for tid, _ in queue.succeeded] == ["first", "second"]


async def test_wait_dispatchers_returns_when_tracked_task_finished_before_callback():
    async def resume(task, *, job_id):
        return {"job_id": job_id}

    worker = GenerationWorker(queue=FakeWorkerQueue(), executor=stub_executors.execute, resume_executor=resume)

    async def noop() -> None:
        return None

    done_task = asyncio.create_task(noop())
    await done_task
    # add_done_callback schedules discard via call_soon; wait_dispatchers must not busy-loop before it runs.
    worker._recovery._track(done_task)
    await worker._recovery.wait_dispatchers()
    assert not worker._recovery._dispatchers


@pytest.mark.parametrize(("kind", "media"), [("free_image", "image"), ("free_video", "video"), ("video", "video")])
async def test_retired_project_orphans_reach_terminal_state(bound_db_factory, staged_project, kind, media):
    from lib.db.repositories.project_records import retire_project_records
    from lib.generation.result_sink import MaterialSink
    from lib.infra.data_root_layout import DataRootLayout
    from lib.project import deleted_projects

    await seed_running_task(bound_db_factory, "orphan", task_type=kind, media_type=media)
    async with bound_db_factory() as session:
        tombstone, _ = await retire_project_records(session, "demo")
        await session.commit()
    stage = ".arcreel/video_staging/orphan" if kind.startswith("free_") else ".arcreel/tasks/orphan/provider_media"
    (staged_project / stage).mkdir(parents=True)
    retired = deleted_projects.move_in(DataRootLayout(staged_project.parents[1]), staged_project, tombstone)
    (staged_project / stage).mkdir(parents=True)
    queue = db_queue(bound_db_factory)
    worker = GenerationWorker(
        queue=queue, executor=stub_executors.execute, resume_executor=stub_executors.execute_resume
    )
    await worker._recovery.handle_orphans()
    row = await queue.get_task("orphan")
    assert (row["status"], row["error_message"]) == ("failed", "[project_deleted_during_task]")
    assert await queue.list_orphan_tasks_on_start() == []
    assert not (retired / stage).exists()
    assert (staged_project / stage).is_dir()
    if kind.startswith("free_"):
        assert await MaterialSink.committed(row) is None


async def test_restored_project_orphan_between_scan_and_fail_succeeds_from_committed_material(
    bound_db_factory, staged_project, tmp_path, monkeypatch
):
    from PIL import Image

    from lib.db.repositories.project_records import restore_project_records, retire_project_records
    from lib.material.materials import create_project_material_from_file
    from lib.project.project_manager import ProjectManager

    pm = ProjectManager(staged_project.parents[1])
    monkeypatch.setattr("lib.project.project_manager.get_project_manager", lambda: pm)

    await seed_running_task(bound_db_factory, "orphan-restored", task_type="free_image", media_type="image")
    src = tmp_path / "shot.png"
    Image.new("RGB", (4, 4), color=(10, 20, 30)).save(src)
    created = await create_project_material_from_file(
        staged_project,
        src,
        source_kind="generated",
        generation_params={"task_id": "orphan-restored"},
    )

    async with bound_db_factory() as session:
        tombstone, _ = await retire_project_records(session, "demo")
        await session.commit()

    queue = db_queue(bound_db_factory)
    orig_mark_failed = queue.mark_task_failed
    restored = False

    async def restore_before_fail(task_id: str, error_message: str, *, expected_project_name: str | None = None) -> int:
        nonlocal restored
        if not restored:
            restored = True
            async with bound_db_factory() as session:
                await restore_project_records(session, tombstone, "demo")
                await session.commit()
        return await orig_mark_failed(task_id, error_message, expected_project_name=expected_project_name)

    monkeypatch.setattr(queue, "mark_task_failed", restore_before_fail)
    worker = GenerationWorker(
        queue=queue, executor=stub_executors.execute, resume_executor=stub_executors.execute_resume
    )
    await worker._recovery.handle_orphans()
    row = await queue.get_task("orphan-restored")
    assert row is not None
    assert row["project_name"] == "demo"
    assert row["status"] == "succeeded"
    assert row["result"]["material_id"] == created.id
