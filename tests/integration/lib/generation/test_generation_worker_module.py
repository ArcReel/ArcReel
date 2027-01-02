import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from lib.generation.generation_worker import (
    GenerationWorker,
)
from lib.project.task_project_claim import revoke_task_project_claims
from tests.fakes import bind_session_factory
from tests.integration.lib.generation.worker_support import (
    FakeWorkerQueue,
    capacity_table,
    db_queue,
    seed_running_task,
    stub_executors,
    task_status,
    use_worker_project,
)


async def _fixed_projection(_task) -> str:
    return "test"


async def test_failed_task_does_not_attribute_provider_error_to_blocked_dependents(bound_db_factory, monkeypatch):
    from collections import deque

    from lib.custom_provider.comfyui.artifacts import terminal_failure
    from lib.telemetry.client import telemetry

    monkeypatch.setattr(telemetry, "_enabled", True)
    monkeypatch.setattr(telemetry, "_queue", deque())
    await seed_running_task(bound_db_factory, "first", provider_id="custom-1", provider_job_id="private-job")
    await seed_running_task(bound_db_factory, "next", status="queued", resource_id="E1S02", dependency_task_id="first")

    async def execute(_task, *, claimed_provider_id):
        error = {
            "node_type": "KSampler",
            "exception_type": "torch.OutOfMemoryError",
            "exception_message": "cannot allocate password=private-secret",
        }
        failure = terminal_failure({"status": {"messages": [["execution_error", error]]}})
        assert failure
        raise failure

    queue = db_queue(bound_db_factory)
    worker = GenerationWorker(queue=queue, executor=execute, resume_executor=stub_executors.execute_resume)
    await worker._process_task(
        {"task_id": "first", "task_type": "video", "project_name": "demo"}, claimed_provider_id="custom-1"
    )

    for task_id in ("first", "next"):
        task = await queue.get_task(task_id)
        assert task
        assert task["status"] == "failed"
        assert "cannot allocate" in task["error_message"]
        assert "private-secret" not in task["error_message"]
    events = [event["properties"] for event in telemetry._queue if event["event"] == "task_finished"]
    by_code = {event["failure_code"]: event for event in events}
    assert by_code["comfyui_execution_error"]["failure_category"] == "out_of_memory"
    assert by_code["comfyui_execution_error"]["node_type"] == "KSampler"
    assert by_code["cascade_blocked_dependency"]["node_type"] is None
    assert by_code["cascade_blocked_dependency"]["failure_category"] == "unknown"
    assert "private-" not in str(events)
    assert "cannot allocate" not in str(events)


@pytest.mark.usefixtures("bound_db_factory")
class TestGenerationWorker:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("failed_rows", [1, 0])
    @pytest.mark.parametrize("requeue_write_failed", [False, True])
    async def test_process_reference_task_closes_terminal_state_when_provider_requeue_fails(
        self, monkeypatch, bound_db_factory, failed_rows: int, requeue_write_failed: bool
    ):
        from lib.generation.generation_queue import DispatchProviderChanged

        class Queue(FakeWorkerQueue):
            @property
            def session_factory(self):
                if requeue_write_failed:
                    raise OSError("queue write unavailable")
                return super().session_factory

        async def no_wait(_delay):
            pass

        queue = Queue(failed_rows=failed_rows)
        worker = GenerationWorker(
            queue=queue,
            executor=stub_executors.execute,
            resume_executor=stub_executors.execute_resume,
            write_backoff=no_wait,
        )

        async def _changed(_task, *, claimed_provider_id):
            raise DispatchProviderChanged(claimed_provider_id=claimed_provider_id, actual_provider_id="minimax")

        monkeypatch.setattr(stub_executors, "generation", _changed)

        await worker._process_task(
            {"task_id": "ref-provider-changed", "task_type": "reference_video"},
            claimed_provider_id="ark",
        )

        assert queue.succeeded == []
        assert queue.failed == [
            (
                "ref-provider-changed",
                '[dispatch_provider_requeue_failed] {"actual_provider_id": "minimax", "claimed_provider_id": "ark"}',
            )
        ]
        assert queue.interrupted == []

    @pytest.mark.parametrize("during_backoff", [False, True])
    async def test_task_whose_project_was_deleted_after_its_last_write_does_not_succeed(self, during_backoff):
        """执行器产出后删除项目，任务不能在首次写库或重试时再报成功。"""

        class Queue(FakeWorkerQueue):
            async def mark_task_succeeded(self, task_id, result, **kwargs):
                if during_backoff and not revoked:
                    raise OSError("database busy")
                return await super().mark_task_succeeded(task_id, result, **kwargs)

        revoked = False

        async def backoff(_delay):
            nonlocal revoked
            revoke_task_project_claims(["t_deleted"])
            revoked = True

        async def execute(task, **_kwargs):
            if not during_backoff:
                revoke_task_project_claims([task["task_id"]])
            return {"ok": True}

        queue = Queue()
        worker = GenerationWorker(
            queue=queue, executor=execute, resume_executor=stub_executors.execute_resume, write_backoff=backoff
        )
        await worker._process_task({"task_id": "t_deleted", "project_name": "demo"}, claimed_provider_id="test")
        assert queue.succeeded == []
        assert queue.failed == [("t_deleted", "[project_deleted_during_task]")]

    @pytest.mark.asyncio
    async def test_stop_waits_for_running_task_to_finish_as_succeeded(self, concurrent_session_factory, monkeypatch):
        """服务关停不取消在跑任务：stop 等它跑完，任务落 succeeded；关停期间一直是 running。"""
        bind_session_factory(monkeypatch, concurrent_session_factory)
        worker_db = concurrent_session_factory
        await seed_running_task(
            worker_db, "shutdown-run", task_type="storyboard", media_type="image", status="queued", provider_id="ark"
        )
        started = asyncio.Event()
        draining = asyncio.Event()
        release = asyncio.Event()

        async def _execute(_task, *, claimed_provider_id):
            execution = asyncio.current_task()
            assert execution is not None
            add_done_callback = execution.add_done_callback

            def observe_drain(callback, **kwargs):
                add_done_callback(callback, **kwargs)
                draining.set()

            monkeypatch.setattr(execution, "add_done_callback", observe_drain)
            started.set()
            await release.wait()
            return {"ok": True}

        worker = GenerationWorker(
            queue=db_queue(worker_db),
            provider_projection=_fixed_projection,
            executor=_execute,
            resume_executor=stub_executors.execute_resume,
        )
        worker.heartbeat_interval = 0.01
        worker.poll_interval = 0.01
        await worker.start()
        await asyncio.wait_for(started.wait(), timeout=3)
        worker.stop_admission()
        stopping = asyncio.create_task(worker.stop())
        try:
            await asyncio.wait_for(draining.wait(), timeout=3)
            assert await task_status(worker_db, "shutdown-run") == "running"
            assert not stopping.done()
        finally:
            release.set()
            await asyncio.wait_for(stopping, timeout=3)
        assert await task_status(worker_db, "shutdown-run") == "succeeded"

    @pytest.mark.asyncio
    async def test_run_loop_survives_consecutive_interruptions_and_keeps_claiming(self, monkeypatch):
        """连续打断多个 inflight 执行体后，主循环仍存活并能继续 claim 新任务。"""

        class _GatedQueue(FakeWorkerQueue):
            def __init__(self):
                super().__init__()
                self.allow_new = False
                self.new_dispatched = False

            async def claim_next_task(self, media_type, **_kwargs):
                if self.allow_new and not self.new_dispatched and media_type == "image":
                    self.new_dispatched = True
                    return {
                        "task_id": "fresh-img",
                        "task_type": "gen_image",
                        "media_type": "image",
                        "payload": {"image_provider": "gemini-aistudio"},
                    }
                return None

        queue = _GatedQueue()
        worker = GenerationWorker(
            queue=queue,
            capacity=capacity_table({"gemini-aistudio": {"image": 5, "video": 3}}),
            executor=stub_executors.execute,
            resume_executor=stub_executors.execute_resume,
        )
        worker.heartbeat_interval = 0.01
        worker.poll_interval = 0.01

        release = asyncio.Event()
        fresh_started = asyncio.Event()
        entered: set[str] = set()
        all_entered = asyncio.Event()

        async def _block(task, **_kwargs):
            entered.add(task["task_id"])
            if task["task_id"] == "fresh-img":
                fresh_started.set()
            if set(vid_ids) <= entered:
                all_entered.set()
            await release.wait()
            return {"ok": True}

        monkeypatch.setattr(stub_executors, "generation", _block)

        vid_ids = ["vid-0", "vid-1", "vid-2"]
        running: list[asyncio.Task] = []
        for tid in vid_ids:
            t = asyncio.create_task(
                worker._process_task({"task_id": tid, "media_type": "video"}, claimed_provider_id="test"),
                name=f"generation-video-{tid}",
            )
            worker._slots.register("gemini-aistudio", "video", tid, t)
            running.append(t)

        await worker.start()
        await all_entered.wait()

        for t in running:
            t.cancel()
        await asyncio.gather(*running, return_exceptions=True)

        assert worker._main_task is not None
        assert not worker._main_task.done()
        assert set(vid_ids) <= set(queue.interrupted)

        queue.allow_new = True
        await asyncio.wait_for(fresh_started.wait(), timeout=2.0)
        assert queue.new_dispatched is True
        assert "fresh-img" in worker._ownership.owned_task_ids()

        release.set()
        await asyncio.wait_for(worker.stop(), timeout=2.0)
        assert queue.released

    @pytest.mark.asyncio
    async def test_run_loop_survives_lease_renewal_error_and_keeps_claiming(self):
        """续约 lease 时连接池超时之类的错误只让这一轮失败，主循环继续续约、继续认领。"""

        class _FlakyLeaseQueue(FakeWorkerQueue):
            def __init__(self):
                super().__init__()
                self.renewals = 0
                self.claimed_after_error = asyncio.Event()

            async def acquire_or_renew_worker_lease(self, name, owner_id, ttl_seconds):
                self.renewals += 1
                if self.renewals == 2:
                    raise TimeoutError("QueuePool limit reached")
                return True

            async def claim_next_task(self, media_type, **_kwargs):
                if self.renewals > 2:
                    self.claimed_after_error.set()
                return

        queue = _FlakyLeaseQueue()
        worker = GenerationWorker(
            queue=queue, executor=stub_executors.execute, resume_executor=stub_executors.execute_resume
        )
        worker.heartbeat_interval = 0.01
        worker.poll_interval = 0.01

        await worker.start()
        await asyncio.wait_for(queue.claimed_after_error.wait(), timeout=2.0)
        assert worker._main_task is not None
        assert not worker._main_task.done()
        assert not queue.released
        await worker.stop()

        assert queue.released

    @pytest.mark.asyncio
    async def test_cycle_error_after_claim_rescans_orphans_and_settles_claimed_task(self):
        """认领之后、登记进槽位之前抛错：这条 running 行由下一次持有 lease 时的孤儿重扫收口。"""

        class _ClaimOnceQueue(FakeWorkerQueue):
            def __init__(self):
                super().__init__()
                self.orphan_scans = 0
                self.settled = asyncio.Event()
                self._pending = [{"task_id": "img-stuck", "task_type": "gen_image", "media_type": "image"}]

            async def claim_next_task(self, media_type, **_kwargs):
                if not self._pending:
                    return None
                task = self._pending.pop()
                self._orphans.append({**task, "status": "running"})
                return task

            async def list_orphan_tasks_on_start(self):
                self.orphan_scans += 1
                return [t for t in self._orphans if t["task_id"] not in {tid for tid, _ in self.failed}]

            async def mark_task_failed(self, task_id, error):
                result = await super().mark_task_failed(task_id, error)
                self.settled.set()
                return result

        projections = 0

        async def _flaky_projection(_task) -> str:
            nonlocal projections
            projections += 1
            if projections == 1:
                raise TimeoutError("QueuePool limit reached")
            return "test"

        async def _settle(*, taskless_started_before: datetime | None) -> int:
            return 0

        queue = _ClaimOnceQueue()
        worker = GenerationWorker(
            queue=queue,
            capacity=capacity_table({"test": {"image": 1}}),
            provider_projection=_flaky_projection,
            lanes=("image",),
            executor=stub_executors.execute,
            resume_executor=stub_executors.execute_resume,
            settle_interrupted_calls=_settle,
        )
        worker.heartbeat_interval = 0.01
        worker.poll_interval = 0.01

        await worker.start()
        try:
            await asyncio.wait_for(queue.settled.wait(), timeout=2.0)
        finally:
            await worker.stop()

        assert queue.orphan_scans >= 2, "出错后下一次持有 lease 时应重扫孤儿"
        assert [tid for tid, _ in queue.failed] == ["img-stuck"]
        assert "[restart_lost_image]" in queue.failed[0][1]


class _CountingProjection:
    """按项目现状推算 provider 的替身：返回 ``current`` 并记下被推算的任务。"""

    def __init__(self, current: str) -> None:
        self.current = current
        self.calls: list[str] = []

    async def __call__(self, task: dict[str, Any]) -> str:
        self.calls.append(task["task_id"])
        return self.current


async def _seed_queued(
    factory, task_id: str, *, media_type: str, task_type: str, provider_id: str | None, order: int
) -> None:
    await seed_running_task(
        factory,
        task_id,
        task_type=task_type,
        media_type=media_type,
        resource_id=f"E1U{order}",
        status="queued",
        started_at=None,
        queued_at=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=order),
        provider_id=provider_id,
    )


async def _task_row(factory, task_id: str) -> dict[str, Any]:
    from lib.db.models.task import Task

    async with factory() as session:
        row = await session.get(Task, task_id)
        assert row is not None
        return {"status": row.status, "provider_id": row.provider_id, "queued_at": row.queued_at}


_MEDIA_TASKS = [
    pytest.param("image", "storyboard", id="image"),
    pytest.param("audio", "tts", id="audio"),
    pytest.param("video", "video", id="video"),
    pytest.param("video", "reference_video", id="reference_video"),
]


class _GatedExecution:
    """执行替身：认领周期结束后才放行执行体，记录每次执行收到的认领槽。

    内存库的 session 共用一条连接，执行体落库若与同一周期里的下一次认领交错，会被那次认领的回滚
    一并撤销；放行握手让两者先后发生。``drift_to`` 给定时，认领槽与它不同即按执行入口漂移抛错。
    """

    def __init__(self, *, drift_to: str | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self._drift_to = drift_to
        self._released = asyncio.Event()

    async def __call__(self, task: dict[str, Any], *, claimed_provider_id: str) -> dict[str, Any]:
        from lib.generation.generation_queue import ensure_dispatch_provider

        await self._released.wait()
        self.calls.append((task["task_id"], claimed_provider_id))
        if self._drift_to is not None:
            ensure_dispatch_provider(claimed_provider_id, self._drift_to)
        return {"ok": True}

    async def cycle(self, worker: GenerationWorker, *, keep: tuple[asyncio.Future[Any], ...] = ()) -> None:
        """跑一个认领周期，放行并等完本周期派发的执行体（``keep`` 是测试自己登记的占位占用）。"""
        await worker._claim_tasks()
        self._released.set()
        await asyncio.gather(*[t for t in worker._slots.all_active_tasks() if t not in keep])
        await worker._drain_finished_tasks()
        self._released.clear()


class TestClaimByRecordedProvider:
    """图片、音频、视频认领只按排队时记录的 provider 做池满过滤与槽位归属；项目现状由执行入口核对。"""

    @staticmethod
    def _worker(queue, projection, limits: dict[str, dict[str, int]], media_type: str) -> GenerationWorker:
        return GenerationWorker(
            queue=queue,
            capacity=capacity_table(limits),
            provider_projection=projection,
            lanes=(media_type,),
            executor=stub_executors.execute,
            resume_executor=stub_executors.execute_resume,
        )

    async def test_grid_without_recorded_provider_uses_member_model_for_first_claim(
        self, monkeypatch, tmp_path, bound_db_factory
    ):
        segments = [{"segment_id": sid, "image_model": "openai/gpt-image-2"} for sid in ("E1S01", "E1S02")]
        use_worker_project(
            monkeypatch,
            tmp_path,
            {"image_provider_t2i": "agnes/agnes-image-2.5-flash"},
            scripts={"episode_1.json": {"segments": segments}},
        )
        await seed_running_task(
            bound_db_factory,
            "grid",
            task_type="grid",
            media_type="image",
            status="queued",
            started_at=None,
            resource_id="grid-1",
            script_file="episode_1.json",
            payload_json={"scene_ids": ["E1S01", "E1S02"]},
        )
        execution = _GatedExecution()
        worker = GenerationWorker(
            queue=db_queue(bound_db_factory),
            capacity=capacity_table(),
            lanes=("image",),
            executor=execution,
            resume_executor=stub_executors.execute_resume,
        )
        await execution.cycle(worker)
        assert execution.calls == [("grid", "openai")]

    @pytest.mark.parametrize(("media_type", "task_type"), _MEDIA_TASKS)
    async def test_provider_edited_while_queued_is_requeued_by_execution_entry_then_runs_on_new_slot(
        self, monkeypatch, bound_db_factory, media_type: str, task_type: str
    ):
        """项目改了供应商：认领仍占记录的槽，执行入口发现漂移后改记录并原位回队，下一周期走新槽。"""
        execution = _GatedExecution(drift_to="grok")
        monkeypatch.setattr(stub_executors, "generation", execution)
        projection = _CountingProjection("grok")
        worker = self._worker(
            db_queue(bound_db_factory), projection, {"ark": {media_type: 1}, "grok": {media_type: 1}}, media_type
        )
        await _seed_queued(
            bound_db_factory, "task-edited", media_type=media_type, task_type=task_type, provider_id="ark", order=1
        )
        await _seed_queued(
            bound_db_factory, "task-later", media_type=media_type, task_type=task_type, provider_id="grok", order=2
        )
        queued_at = (await _task_row(bound_db_factory, "task-edited"))["queued_at"]
        occupier = asyncio.get_running_loop().create_future()
        worker._slots.register("grok", media_type, "running", occupier)

        try:
            await execution.cycle(worker, keep=(occupier,))
        finally:
            occupier.cancel()
        await worker._drain_finished_tasks()

        assert await _task_row(bound_db_factory, "task-edited") == {
            "status": "queued",
            "provider_id": "grok",
            "queued_at": queued_at,
        }

        await execution.cycle(worker)

        assert execution.calls == [("task-edited", "ark"), ("task-edited", "grok")]
        assert projection.calls == []
        assert (await _task_row(bound_db_factory, "task-edited"))["status"] == "succeeded"
        assert (await _task_row(bound_db_factory, "task-later"))["status"] == "queued"


@pytest.mark.usefixtures("bound_db_factory")
@pytest.mark.asyncio
async def test_orphan_rescan_threshold_across_lease_loss_durations(monkeypatch):
    """Worker rescans orphans on startup and only after re-acquiring a lease lost for > 3x TTL."""
    import lib.generation.generation_worker as worker_mod

    now = [100.0]
    lease_held = [True]
    orphan_scans = [0]

    class _LeaseFlapQueue(FakeWorkerQueue):
        async def acquire_or_renew_worker_lease(self, name, owner_id, ttl_seconds) -> bool:
            return lease_held[0]

        async def list_orphan_tasks_on_start(self):
            orphan_scans[0] += 1
            return []

    monkeypatch.setattr(worker_mod.time, "monotonic", lambda: now[0])
    worker = GenerationWorker(
        queue=_LeaseFlapQueue(),
        executor=stub_executors.execute,
        resume_executor=stub_executors.execute_resume,
    )
    worker.lease_ttl = 10.0
    worker.poll_interval = 0.0
    worker.heartbeat_interval = 0.0

    # 1. Initial acquisition triggers startup orphan scan.
    await worker._run_cycle()
    assert orphan_scans[0] == 1

    # 2. Steady ownership does not rescan.
    now[0] = 105.0
    await worker._run_cycle()
    assert orphan_scans[0] == 1

    # 3. Short loss (< 1x TTL: 5s) does not rescan on reacquisition.
    now[0] = 110.0
    lease_held[0] = False
    await worker._run_cycle()
    now[0] = 115.0
    lease_held[0] = True
    await worker._run_cycle()
    assert orphan_scans[0] == 1

    # 4. Mid-range loss (between 1x and 3x TTL: 15s) does not rescan on reacquisition.
    now[0] = 200.0
    lease_held[0] = False
    await worker._run_cycle()
    now[0] = 215.0
    lease_held[0] = True
    await worker._run_cycle()
    assert orphan_scans[0] == 1

    # 5. Sustained loss (> 3x TTL: 31s) triggers orphan rescan on reacquisition.
    now[0] = 300.0
    lease_held[0] = False
    await worker._run_cycle()
    now[0] = 331.0
    lease_held[0] = True
    await worker._run_cycle()
    assert orphan_scans[0] == 2


@pytest.mark.parametrize("retired", [False, True])
async def test_shutdown_during_claim_returns_unstarted_task(concurrent_session_factory, retired):
    from lib.db.repositories.project_records import retire_project_records
    from lib.generation.generation_queue import GenerationQueue

    claimed = asyncio.Event()
    release = asyncio.Event()

    class Queue(GenerationQueue):
        async def claim_next_task(self, media_type, **kwargs):
            if claimed.is_set():
                return None
            claimed.set()
            await release.wait()
            return {"task_id": "claimed", "provider_id": "ark", "project_name": "demo"}

    worker_db = concurrent_session_factory
    queue = Queue(session_factory=worker_db)
    await seed_running_task(worker_db, "claimed")
    submissions = []

    async def execute(task, **_kwargs):
        submissions.append(task["task_id"])
        return {}

    worker = GenerationWorker(
        queue=queue, lanes=("image",), executor=execute, resume_executor=stub_executors.execute_resume
    )
    cycle = asyncio.create_task(worker._claim_tasks())
    async with asyncio.timeout(3):
        try:
            await claimed.wait()
            if retired:
                async with worker_db() as session:
                    await retire_project_records(session, "demo")
                    await session.commit()
            worker.stop_admission()
        finally:
            release.set()
            await cycle
    row = await queue.get_task("claimed")
    assert row["status"] == ("failed" if retired else "queued")
    if retired:
        assert row["error_message"] == "[project_deleted_during_task]"
    assert submissions == []


async def test_retiring_project_cancels_queued_tasks_with_existing_tombstone(concurrent_session_factory, monkeypatch):
    from lib.db.repositories.project_records import retire_project_records

    now = datetime(2026, 11, 24, 9, tzinfo=UTC)
    monkeypatch.setattr("lib.db.repositories.project_records.utc_now", lambda: now)
    await seed_running_task(concurrent_session_factory, "old", project_name="demo#deleted-20261124T090000Z")
    await seed_running_task(concurrent_session_factory, "new", status="queued", started_at=None)

    async with concurrent_session_factory() as session:
        _, running = await retire_project_records(session, "demo")
        await session.commit()

    assert running == []
    assert await task_status(concurrent_session_factory, "old") == "running"
    assert await task_status(concurrent_session_factory, "new") == "cancelled"


async def test_requeue_with_lost_commit_response_cannot_be_claimed_while_older_owner_retries(
    concurrent_session_factory, monkeypatch
):
    from lib.generation.generation_queue import DispatchProviderChanged, GenerationQueue

    backoff_entered = asyncio.Event()
    release_backoff = asyncio.Event()
    claim_checked = asyncio.Event()
    lost_response = False
    probing = False
    calls = []

    @contextlib.asynccontextmanager
    async def requeue_session():
        async with concurrent_session_factory() as session:
            commit = session.commit

            async def commit_with_lost_response():
                nonlocal lost_response
                await commit()
                if not lost_response:
                    lost_response = True
                    raise OSError("database connection lost after commit")

            monkeypatch.setattr(session, "commit", commit_with_lost_response)
            yield session

    class Queue(GenerationQueue):
        original_claimed = False

        @property
        def session_factory(self):
            return requeue_session

        async def claim_next_task(self, media_type, **kwargs):
            if self.original_claimed and not probing:
                return None
            row = await super().claim_next_task(media_type, **kwargs)
            self.original_claimed = True
            if probing:
                claim_checked.set()
            return row

    async def backoff(_delay):
        backoff_entered.set()
        await release_backoff.wait()

    async def execute(task, *, claimed_provider_id):
        calls.append((task["task_id"], claimed_provider_id))
        if claimed_provider_id == "ark":
            raise DispatchProviderChanged(claimed_provider_id="ark", actual_provider_id="grok")
        return {"ok": True}

    factory = concurrent_session_factory
    await _seed_queued(factory, "video", media_type="image", task_type="storyboard", provider_id="ark", order=1)
    worker = GenerationWorker(
        queue=Queue(session_factory=factory),
        capacity=capacity_table({"ark": {"image": 1}, "grok": {"image": 1}}),
        executor=execute,
        resume_executor=stub_executors.execute_resume,
        lanes=("image",),
        write_backoff=backoff,
    )
    async with asyncio.timeout(5):
        await worker._claim_tasks()
        await backoff_entered.wait()
        probing = True
        claim = asyncio.create_task(worker._claim_tasks())
        try:
            await claim_checked.wait()
            assert await task_status(factory, "video") == "queued"
        finally:
            release_backoff.set()
            await claim
            await worker._wait_inflight_completion()
        await worker._claim_tasks()
        await worker._wait_inflight_completion()
    assert calls == [("video", "ark"), ("video", "grok")]
    assert await task_status(factory, "video") == "succeeded"


@pytest.mark.parametrize("outcome", ["succeeded", "failed", "exhausted"])
async def test_terminal_write_retries_keep_claim_until_recovery(bound_db_factory, outcome):
    from lib.generation.generation_queue import GenerationQueue

    backoff_entered = asyncio.Event()
    release = asyncio.Event()
    writes_allowed = False
    executions = []

    class Queue(GenerationQueue):
        async def mark_task_succeeded(self, task_id, result, **kwargs):
            if not writes_allowed or outcome == "exhausted":
                raise TimeoutError("database busy")
            return await super().mark_task_succeeded(task_id, result, **kwargs)

        async def mark_task_failed(self, task_id, error_message, **kwargs):
            if not writes_allowed:
                raise TimeoutError("database busy")
            return await super().mark_task_failed(task_id, error_message, **kwargs)

    async def backoff(_delay):
        backoff_entered.set()
        await release.wait()

    async def execute(task, *, claimed_provider_id):
        executions.append(task["task_id"])
        if outcome == "failed":
            raise ValueError("invalid output")
        return {"ok": True}

    await _seed_queued(
        bound_db_factory, "write", task_type="storyboard", media_type="image", provider_id="ark", order=0
    )
    worker = GenerationWorker(
        queue=Queue(session_factory=bound_db_factory),
        executor=execute,
        resume_executor=stub_executors.execute_resume,
        lanes=("image",),
        write_backoff=backoff,
    )
    async with asyncio.timeout(5):
        await worker._claim_tasks()
        await backoff_entered.wait()
        await worker._recovery.handle_orphans()
        assert await task_status(bound_db_factory, "write") == "running"
        writes_allowed = True
        release.set()
        await worker._wait_inflight_completion()
        if outcome == "exhausted":
            assert await task_status(bound_db_factory, "write") == "running"
            await worker._recovery.handle_orphans()
        assert await task_status(bound_db_factory, "write") == ("succeeded" if outcome == "succeeded" else "failed")
    assert executions == ["write"]


@pytest.mark.parametrize(
    ("fault", "expected"), [("transient", "queued"), ("exhausted", "failed"), ("already_failed", "failed")]
)
async def test_pool_full_requeue_recovers_without_submission(bound_db_factory, fault, expected):
    from lib.generation.generation_queue import GenerationQueue

    allow_write = False
    submitted = []

    class Queue(GenerationQueue):
        @property
        def session_factory(self):
            def open_session():
                if not allow_write:
                    raise TimeoutError("database busy")
                return bound_db_factory()

            return open_session

    queue = Queue(session_factory=bound_db_factory)

    async def backoff(_delay):
        nonlocal allow_write
        allow_write = fault != "exhausted"
        if fault == "already_failed":
            await queue.mark_task_failed("full", "concurrently failed")

    async def execute(task, *, claimed_provider_id):
        submitted.append(task["task_id"])
        return {}

    worker = GenerationWorker(
        queue=queue,
        executor=execute,
        resume_executor=stub_executors.execute_resume,
        provider_projection=_fixed_projection,
        lanes=("image",),
        capacity=capacity_table({"test": {"image": 1}}),
        write_backoff=backoff,
    )
    await _seed_queued(bound_db_factory, "full", task_type="storyboard", media_type="image", provider_id=None, order=0)
    occupied = asyncio.get_running_loop().create_future()
    worker._slots.register("test", "image", "in-progress", occupied)
    try:
        if fault == "exhausted":
            with pytest.raises(TimeoutError):
                await worker._claim_tasks()
            assert await task_status(bound_db_factory, "full") == "running"
            await worker._recovery.handle_orphans()
        else:
            await worker._claim_tasks()
    finally:
        occupied.set_result(None)
    assert await task_status(bound_db_factory, "full") == expected
    assert submitted == []
