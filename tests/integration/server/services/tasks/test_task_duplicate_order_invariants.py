"""Real-SQLite stateful invariants for duplicate-order prevention across crashes, lease expiry, and lost receipts.

Drives real ``GenerationQueue``, ``GenerationWorker``, ``execute_generation_task``,
``execute_resume_video_task``, ``RestartRecovery``, ``DeclarativeVideoBackend``, and
``VersionManager`` against an isolated SQLite database and real project files.
Only outbound provider HTTP is intercepted at the ``httpx2`` transport boundary
via ``capture_http()`` to record upstream order cardinality and inject faults.
"""

import asyncio
import io
import json
from collections import Counter
from contextlib import AbstractAsyncContextManager, ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

import httpx2
import pytest
import time_machine
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    initialize,
    invariant,
    precondition,
    rule,
    run_state_machine_as_test,
)
from PIL import Image

from lib.artifacts.artifact_manifest import ArtifactBasis, ArtifactKey, ArtifactManifest, ProjectArtifactManifestAdapter
from lib.artifacts.version_manager import VersionManager
from lib.backends.backend_runtime import install_provider_job_id_store
from lib.backends.http_status_errors import ProviderRejectedError
from lib.config.service import ConfigService
from lib.db.models.task import Task
from lib.db.repositories.task_repo import TaskRepository
from lib.generation.generation_queue import TASK_WORKER_LEASE_TTL_SEC, GenerationQueue
from lib.generation.generation_worker import GenerationWorker
from lib.generation.task_failure import parse_failure
from lib.infra.app_data_dir import app_data_dir
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from server.services.tasks.generation_context import invalidate_backend_cache
from server.services.tasks.generation_tasks import execute_generation_task
from server.services.tasks.resume_executor import execute_resume_video_task
from tests.factories import custom_endpoint_definition
from tests.fakes import bind_session_factory
from tests.http_capture import capture_http, request_json
from tests.integration.server.services.tasks.video_recovery_support import (
    configure_chain_project,
    seed_custom_video_rows,
)
from tests.invariant_profiles import is_nightly_profile, state_machine_settings

pytestmark = pytest.mark.invariant

SHOT_IDS = ("E1S01", "E1S02", "E1S03", "E1S04")
SubmitFault = Literal[
    "normal",
    "crash_after_job_id",
    "lost_receipt",
    "crash_after_disk_commit",
    "upstream_400_reject",
]


class _SimulatedProcessCrash(RuntimeError):
    """Raised at the transport or receipt boundary to mimic an abrupt worker crash."""


@dataclass
class TrackedVideoTask:
    task_id: str
    shot_id: str
    prompt_tag: str
    status: str = "queued"
    job_id: str | None = None
    has_checkpoint: bool = False
    accepted_upstream: bool = False
    disk_committed: bool = False
    expected_failure_code: str | None = None


def _tiny_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), color=(32, 64, 96)).save(buf, format="PNG")
    return buf.getvalue()


class _TaskCheckpointBarrierSession:
    """Thin AsyncSession wrapper that synchronizes overlapping task-checkpoint SQL statements."""

    def __init__(self, inner: Any, coordinator: _SynchronizingSessionFactory) -> None:
        self._inner = inner
        self._coordinator = coordinator

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        stmt_text = str(statement)
        touches_tasks = "tasks" in stmt_text.lower()
        is_select = touches_tasks and stmt_text.lstrip().upper().startswith("SELECT")
        if touches_tasks:
            await self._coordinator.wait_before_task_sql()
        result = await self._inner.execute(statement, *args, **kwargs)
        if is_select:
            await self._coordinator.wait_after_task_select()
        return result

    async def get(self, entity: Any, ident: Any, *args: Any, **kwargs: Any) -> Any:
        is_task = entity is Task
        if is_task:
            await self._coordinator.wait_before_task_sql()
        result = await self._inner.get(entity, ident, *args, **kwargs)
        if is_task:
            await self._coordinator.wait_after_task_select()
        return result

    async def scalar(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        stmt_text = str(statement)
        touches_tasks = "tasks" in stmt_text.lower()
        is_select = touches_tasks and stmt_text.lstrip().upper().startswith("SELECT")
        if touches_tasks:
            await self._coordinator.wait_before_task_sql()
        result = await self._inner.scalar(statement, *args, **kwargs)
        if is_select:
            await self._coordinator.wait_after_task_select()
        return result

    async def scalars(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        stmt_text = str(statement)
        touches_tasks = "tasks" in stmt_text.lower()
        is_select = touches_tasks and stmt_text.lstrip().upper().startswith("SELECT")
        if touches_tasks:
            await self._coordinator.wait_before_task_sql()
        result = await self._inner.scalars(statement, *args, **kwargs)
        if is_select:
            await self._coordinator.wait_after_task_select()
        return result


class _SynchronizingSessionContext(AbstractAsyncContextManager[_TaskCheckpointBarrierSession]):
    def __init__(self, inner_cm: Any, coordinator: _SynchronizingSessionFactory) -> None:
        self._inner_cm = inner_cm
        self._coordinator = coordinator

    async def __aenter__(self) -> _TaskCheckpointBarrierSession:
        session = await self._inner_cm.__aenter__()
        return _TaskCheckpointBarrierSession(session, self._coordinator)

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        return await self._inner_cm.__aexit__(exc_type, exc, tb)


class _SynchronizingSessionFactory:
    """Real session_factory wrapper that forces concurrent checkpoint writers to overlap on SQLite."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self._before_barrier: asyncio.Barrier | None = None
        self._after_select_barrier: asyncio.Barrier | None = None
        self.barrier_hits = 0

    def __call__(self, *args: Any, **kwargs: Any) -> _SynchronizingSessionContext:
        return _SynchronizingSessionContext(self._inner(*args, **kwargs), self)

    def arm_task_checkpoint_race(self, parties: int = 2) -> None:
        self._before_barrier = asyncio.Barrier(parties)
        self._after_select_barrier = asyncio.Barrier(parties)
        self.barrier_hits = 0

    def disarm(self) -> None:
        self._before_barrier = None
        self._after_select_barrier = None

    async def wait_before_task_sql(self) -> None:
        barrier = self._before_barrier
        if barrier is None:
            return
        self.barrier_hits += 1
        idx = await asyncio.wait_for(barrier.wait(), timeout=5.0)
        if idx == 0:
            self._before_barrier = None

    async def wait_after_task_select(self) -> None:
        barrier = self._after_select_barrier
        if barrier is None:
            return
        idx = await asyncio.wait_for(barrier.wait(), timeout=5.0)
        if idx == 0:
            self._after_select_barrier = None


class _FaultableJobIdStore:
    """Public ``ProviderJobIdStore`` wrapper that delegates to real SQLite or drops the receipt."""

    def __init__(self, queue: GenerationQueue) -> None:
        self._queue = queue
        self.fail_next_persist = False

    async def persist_provider_job_id(
        self,
        task_id: str,
        job_id: str,
        *,
        endpoint: str | None = None,
        base_url: str | None = None,
    ) -> None:
        if self.fail_next_persist:
            self.fail_next_persist = False
            raise _SimulatedProcessCrash(f"simulated worker crash before persisting job_id={job_id}")
        await self._queue.persist_provider_job_id(task_id, job_id, endpoint=endpoint, base_url=base_url)


class TaskDuplicateOrderMachine(RuleBasedStateMachine):
    """Stateful invariant verifier proving upstream video orders are never duplicated."""

    def __init__(self, open_database, directory: Path | None = None) -> None:
        super().__init__()
        self.stack = ExitStack()
        try:
            self.root = Path(self.stack.enter_context(TemporaryDirectory(dir=directory)))
            self.runner = self.stack.enter_context(asyncio.Runner())
            self.run = self.runner.run

            database = open_database(self.root / "duplicate_order.sqlite3")
            raw_factory = self.run(database.__aenter__())
            self.stack.callback(lambda: self.run(database.__aexit__(None, None, None)))
            self.factory = _SynchronizingSessionFactory(raw_factory)

            self.clock = self.stack.enter_context(time_machine.travel(datetime(2026, 6, 1, tzinfo=UTC), tick=False))
            self.patch = self.stack.enter_context(pytest.MonkeyPatch.context())
            self.project_dir = configure_chain_project(self.factory, self.root, self.patch)
            bind_session_factory(self.patch, self.factory)
            app_data_dir.cache_clear()
            self.stack.callback(app_data_dir.cache_clear)
            invalidate_backend_cache()
            self.stack.callback(invalidate_backend_cache)

            self.queue = GenerationQueue(session_factory=self.factory)
            self.job_id_store = _FaultableJobIdStore(self.queue)
            previous_store = install_provider_job_id_store(lambda: self.job_id_store)
            self.stack.callback(lambda: install_provider_job_id_store(previous_store))

            definition = custom_endpoint_definition(
                enum_maps={"duration": {"8": 8}},
            )
            definition["submit"]["body"] = {
                "prompt": "{{ prompt }}",
                "image": "{{ inputs.first_frame }}",
                "duration": "{{ duration }}",
            }
            rows = self.run(seed_custom_video_rows(self.factory, definition=definition))
            self.provider_id: str = rows["provider_id"]
            self.endpoint_key: str = rows["endpoint_keys"][0]
            self.run(self._configure_default_video_backend())

            self._seed_real_storyboard_project()

            # Real recording HTTP transport stub: tracks every outbound POST/GET.
            self.next_post_reject_400 = False
            self.crash_poll_for_jobs: set[str] = set()
            self.post_attempts_by_prompt: Counter[str] = Counter()
            self.accepted_orders_by_prompt: Counter[str] = Counter()
            self.job_to_prompt: dict[str, str] = {}
            self.poll_calls_by_job: Counter[str] = Counter()
            self.download_calls_by_job: Counter[str] = Counter()
            self.order_serial = 0
            self.prompt_serial = 0

            http = self.stack.enter_context(capture_http())
            http.post("https://relay.test/v1/video/create").mock(side_effect=self._handle_submit_post)
            http.route(method="GET", url__regex=r"^https://relay\.test/v1/video/fetch/job-\d+$").mock(
                side_effect=self._handle_poll_get
            )
            http.route(method="GET", url__regex=r"^https://relay\.test/files/job-\d+\.mp4$").mock(
                side_effect=self._handle_download_get
            )

            self.tasks: dict[str, TrackedVideoTask] = {}
            self.active_worker = self._new_worker()
            self.lease_acquired_at: datetime | None = None
            self._acquire_active_lease()
        except BaseException:
            self.stack.close()
            raise

    def teardown(self) -> None:
        self.stack.close()

    async def _configure_default_video_backend(self) -> None:
        async with self.factory() as session:
            await ConfigService(session).set_setting("default_video_backend", f"{self.provider_id}/video-x")
            await ConfigService(session).set_setting("default_video_backend_i2v", f"{self.provider_id}/video-x")
            await session.commit()

    def _seed_real_storyboard_project(self) -> None:
        png = _tiny_png_bytes()
        storyboards_dir = self.project_dir / "storyboards"
        storyboards_dir.mkdir(parents=True, exist_ok=True)
        segments = []
        for sid in SHOT_IDS:
            rel_img = f"storyboards/scene_{sid}.png"
            (self.project_dir / rel_img).write_bytes(png)
            segments.append(
                {
                    "segment_id": sid,
                    "novel_text": f"shot {sid}",
                    "duration_seconds": 8,
                    "video_prompt": {"action": f"initial-{sid}", "camera_motion": "Static"},
                    "generated_assets": {"storyboard_image": rel_img},
                }
            )
        (self.project_dir / "project.json").write_text(
            json.dumps(
                {
                    "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                    "content_mode": "narration",
                    "generation_mode": "storyboard",
                    "default_duration": 8,
                    "aspect_ratio": "9:16",
                    "default_video_backend": f"{self.provider_id}/video-x",
                    "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json"}],
                }
            ),
            encoding="utf-8",
        )
        (self.project_dir / "scripts" / "episode_1.json").write_text(
            json.dumps({"episode": 1, "content_mode": "narration", "segments": segments}),
            encoding="utf-8",
        )
        manifest = ArtifactManifest(ProjectArtifactManifestAdapter(self.project_dir))
        manifest.register(
            ArtifactKey.episode_script(1),
            artifact_path="scripts/episode_1.json",
            basis=ArtifactBasis.build("test/episode-script", kind_version=1, inputs={}),
        )
        for sid in SHOT_IDS:
            manifest.register(
                ArtifactKey.episode_storyboard(1, sid),
                artifact_path=f"storyboards/scene_{sid}.png",
                basis=ArtifactBasis.build("test/storyboard", kind_version=1, inputs={"sid": sid}),
            )

    def _set_shot_prompt_tag(self, shot_id: str, prompt_tag: str) -> None:
        script_path = self.project_dir / "scripts" / "episode_1.json"
        script = json.loads(script_path.read_text(encoding="utf-8"))
        for seg in script["segments"]:
            if seg["segment_id"] == shot_id:
                seg["video_prompt"] = {"action": prompt_tag, "camera_motion": "Static"}
                break
        script_path.write_text(json.dumps(script), encoding="utf-8")

    def _handle_submit_post(self, request: httpx2.Request) -> httpx2.Response:
        body = request_json(request)
        prompt_text = str(body.get("prompt") or "")
        tag = self._extract_prompt_tag(prompt_text)
        self.post_attempts_by_prompt[tag] += 1
        if self.next_post_reject_400:
            self.next_post_reject_400 = False
            return httpx2.Response(
                400,
                request=request,
                json={"error": {"message": "invalid prompt rejected upstream"}},
            )
        self.order_serial += 1
        job_id = f"job-{self.order_serial}"
        self.accepted_orders_by_prompt[tag] += 1
        self.job_to_prompt[job_id] = tag
        return httpx2.Response(200, request=request, json={"task_id": job_id})

    def _handle_poll_get(self, request: httpx2.Request) -> httpx2.Response:
        job_id = request.url.path.rsplit("/", 1)[-1]
        self.poll_calls_by_job[job_id] += 1
        if job_id in self.crash_poll_for_jobs:
            self.crash_poll_for_jobs.discard(job_id)
            raise _SimulatedProcessCrash(f"simulated worker crash while polling {job_id}")
        return httpx2.Response(
            200,
            request=request,
            json={"status": "completed", "video_url": f"https://relay.test/files/{job_id}.mp4"},
        )

    def _handle_download_get(self, request: httpx2.Request) -> httpx2.Response:
        filename = request.url.path.rsplit("/", 1)[-1]
        job_id = filename.removesuffix(".mp4")
        self.download_calls_by_job[job_id] += 1
        return httpx2.Response(200, request=request, content=f"paid-video-{job_id}".encode())

    @staticmethod
    def _extract_prompt_tag(prompt_text: str) -> str:
        for token in prompt_text.replace("\n", " ").split():
            cleaned = token.strip(".,;:\"'()[]{}")
            if cleaned.startswith("ORDER_TAG_"):
                return cleaned
        return prompt_text

    def _new_worker(self) -> GenerationWorker:
        worker = GenerationWorker(
            queue=self.queue,
            executor=execute_generation_task,
            resume_executor=execute_resume_video_task,
            lanes=("video",),
        )
        self.run(worker.reload_limits())
        return worker

    def _acquire_active_lease(self) -> None:
        acquired = self.run(
            self.queue.acquire_or_renew_worker_lease(
                name=self.active_worker.lease_name,
                owner_id=self.active_worker.owner_id,
                ttl_seconds=self.active_worker.lease_ttl,
            )
        )
        assert acquired is True
        self.lease_acquired_at = datetime.now(UTC)

    def _active_shots(self) -> set[str]:
        return {task.shot_id for task in self.tasks.values() if task.status in {"queued", "running"}}

    def _queued_tasks(self) -> list[TrackedVideoTask]:
        return [task for task in self.tasks.values() if task.status == "queued"]

    def _checkpointed_running_tasks(self) -> list[TrackedVideoTask]:
        return [task for task in self.tasks.values() if task.status == "running" and task.has_checkpoint]

    @initialize(
        initial_fault=st.sampled_from(("normal", "crash_after_job_id", "lost_receipt", "crash_after_disk_commit"))
    )
    def seed_first_submission(self, initial_fault: SubmitFault) -> None:
        """Start every history with one enqueued and fault-injected video submission."""
        self.enqueue_video_task(0)
        self.submit_queued_video_task(initial_fault)

    @precondition(lambda self: len(self._active_shots()) < len(SHOT_IDS))
    @rule(shot_idx=st.integers(0, len(SHOT_IDS) - 1))
    def enqueue_video_task(self, shot_idx: int) -> None:
        free_shots = [sid for sid in SHOT_IDS if sid not in self._active_shots()]
        shot_id = free_shots[shot_idx % len(free_shots)]
        self.prompt_serial += 1
        prompt_tag = f"ORDER_TAG_{self.prompt_serial}_{shot_id}"
        self.clock.shift(timedelta(seconds=1))
        self._set_shot_prompt_tag(shot_id, prompt_tag)

        async def _enqueue() -> dict:
            async with self.factory() as session:
                return await TaskRepository(session).enqueue(
                    project_name="demo",
                    media_type="video",
                    task_type="video",
                    resource_id=shot_id,
                    script_file="scripts/episode_1.json",
                    payload={"script_file": "scripts/episode_1.json"},
                    provider_id=self.provider_id,
                )

        row = self.run(_enqueue())
        task_id = str(row["task_id"])
        assert task_id not in self.tasks
        self.tasks[task_id] = TrackedVideoTask(task_id=task_id, shot_id=shot_id, prompt_tag=prompt_tag)

    @precondition(lambda self: bool(self._queued_tasks()))
    @rule(
        fault=st.sampled_from(
            (
                "normal",
                "crash_after_job_id",
                "lost_receipt",
                "crash_after_disk_commit",
                "upstream_400_reject",
            )
        )
    )
    def submit_queued_video_task(self, fault: SubmitFault) -> None:
        """Claim a queued video task and execute it through the real backend with an optional crash boundary."""
        row = self.run(self.queue.claim_next_task("video"))
        assert row is not None
        task_id = str(row["task_id"])
        tracked = self.tasks[task_id]
        assert tracked.status == "queued"
        tracked.status = "running"

        # Ensure the shot's current prompt reflects this task's unique correlation marker.
        self._set_shot_prompt_tag(tracked.shot_id, tracked.prompt_tag)

        if fault == "upstream_400_reject":
            self.next_post_reject_400 = True
            with pytest.raises(ProviderRejectedError) as exc_info:
                self.run(execute_generation_task(row, claimed_provider_id=self.provider_id))
            assert exc_info.value.response.status_code == 400
            tracked.has_checkpoint = True
            tracked.accepted_upstream = False
            tracked.status = "failed"
            assert self.run(self.queue.mark_task_failed(task_id, f"upstream_400: {exc_info.value}")) == 1
            return

        if fault == "lost_receipt":
            self.job_id_store.fail_next_persist = True
        elif fault == "crash_after_job_id":
            self.crash_poll_for_jobs.add(f"job-{self.order_serial + 1}")

        if fault in {"lost_receipt", "crash_after_job_id"}:
            with pytest.raises(_SimulatedProcessCrash):
                self.run(execute_generation_task(row, claimed_provider_id=self.provider_id))
            # Abrupt process kill (SIGKILL/OOM): task remains `running` in SQLite without
            # running worker finally/mark_failed, exercising orphan recovery next.
            tracked.has_checkpoint = True
            tracked.accepted_upstream = True
            tracked.job_id = f"job-{self.order_serial}" if fault == "crash_after_job_id" else None
            return

        result = self.run(execute_generation_task(row, claimed_provider_id=self.provider_id))

        tracked.has_checkpoint = True
        tracked.accepted_upstream = True
        tracked.job_id = f"job-{self.order_serial}"
        tracked.disk_committed = True

        if fault == "crash_after_disk_commit":
            # Worker crashed after VersionManager committed the paid video on disk,
            # before mark_task_succeeded committed in SQLite.
            return

        assert self.run(self.queue.mark_task_succeeded(task_id, result)) == 1
        tracked.status = "succeeded"

    @precondition(lambda self: bool(self._checkpointed_running_tasks()))
    @rule(index=st.integers(0, 10))
    def split_brain_duplicate_submit_attempt(self, index: int) -> None:
        """Attempt to re-execute an already-checkpointed running task; SQLite guard must block before HTTP POST."""
        candidates = self._checkpointed_running_tasks()
        tracked = candidates[index % len(candidates)]
        row = self.run(self.queue.get_task(tracked.task_id))
        assert row is not None
        assert row["status"] == "running"
        posts_before = self.post_attempts_by_prompt[tracked.prompt_tag]
        with pytest.raises(ValueError, match="execution checkpoint persistence guard rejected task"):
            self.run(execute_generation_task(row, claimed_provider_id=self.provider_id))
        assert self.post_attempts_by_prompt[tracked.prompt_tag] == posts_before

    @precondition(lambda self: bool(self._queued_tasks()))
    @rule()
    def overlapping_split_brain_checkpoint_race(self) -> None:
        """Two overlapping workers race on the same newly claimed task at the SQLite checkpoint boundary."""
        row = self.run(self.queue.claim_next_task("video"))
        assert row is not None
        task_id = str(row["task_id"])
        tracked = self.tasks[task_id]
        assert tracked.status == "queued"
        tracked.status = "running"
        self._set_shot_prompt_tag(tracked.shot_id, tracked.prompt_tag)

        async def _race() -> list[Any]:
            self.factory.arm_task_checkpoint_race(parties=2)
            try:
                return list(
                    await asyncio.gather(
                        execute_generation_task(dict(row), claimed_provider_id=self.provider_id),
                        execute_generation_task(dict(row), claimed_provider_id=self.provider_id),
                        return_exceptions=True,
                    )
                )
            finally:
                self.factory.disarm()

        outcomes = self.run(_race())
        assert self.factory.barrier_hits == 2, "both split-brain executions must overlap at the checkpoint SQL boundary"

        successes = [item for item in outcomes if not isinstance(item, BaseException)]
        rejections = [
            item
            for item in outcomes
            if isinstance(item, ValueError) and "execution checkpoint persistence guard rejected task" in str(item)
        ]
        assert len(successes) == 1, f"expected exactly 1 winning execution, got outcomes={outcomes!r}"
        assert len(rejections) == 1, f"expected exactly 1 checkpoint guard rejection, got outcomes={outcomes!r}"
        assert self.post_attempts_by_prompt[tracked.prompt_tag] == 1
        assert self.accepted_orders_by_prompt[tracked.prompt_tag] == 1

        tracked.has_checkpoint = True
        tracked.accepted_upstream = True
        tracked.job_id = f"job-{self.order_serial}"
        tracked.disk_committed = True
        assert self.run(self.queue.mark_task_succeeded(task_id, successes[0])) == 1
        tracked.status = "succeeded"

    @rule(expire_lease=st.booleans())
    def competing_worker_lease_and_takeover(self, expire_lease: bool) -> None:
        """Verify worker lease exclusivity before TTL expiry, and safe orphan recovery after TTL expiry."""
        challenger = self._new_worker()
        if not expire_lease and self.lease_acquired_at is not None:
            # Advance only a fraction of TTL: challenger must be rejected.
            self.clock.shift(timedelta(seconds=max(1.0, TASK_WORKER_LEASE_TTL_SEC / 4)))
            elapsed = (datetime.now(UTC) - self.lease_acquired_at).total_seconds()
            if elapsed < TASK_WORKER_LEASE_TTL_SEC:
                acquired = self.run(
                    self.queue.acquire_or_renew_worker_lease(
                        name=challenger.lease_name,
                        owner_id=challenger.owner_id,
                        ttl_seconds=challenger.lease_ttl,
                    )
                )
                assert acquired is False
                return

        # Advance past TTL so the crashed worker's lease expires cleanly.
        self.clock.shift(timedelta(seconds=TASK_WORKER_LEASE_TTL_SEC + 5))
        acquired = self.run(
            self.queue.acquire_or_renew_worker_lease(
                name=challenger.lease_name,
                owner_id=challenger.owner_id,
                ttl_seconds=challenger.lease_ttl,
            )
        )
        assert acquired is True
        self.active_worker = challenger
        self.lease_acquired_at = datetime.now(UTC)
        self._run_orphan_recovery()

    @rule()
    def replay_orphan_recovery(self) -> None:
        """Repeated recovery replays must be idempotent and never create additional upstream orders."""
        self.active_worker = self._new_worker()
        self.clock.shift(timedelta(seconds=TASK_WORKER_LEASE_TTL_SEC + 5))
        self._acquire_active_lease()
        self._run_orphan_recovery()

    def _run_orphan_recovery(self) -> None:
        async def _recover() -> None:
            await self.active_worker._recovery.handle_orphans()
            await asyncio.wait_for(self.active_worker._recovery.wait_dispatchers(), timeout=15)

        posts_before = dict(self.accepted_orders_by_prompt)
        polls_before = dict(self.poll_calls_by_job)
        disk_committed_running = {
            task.job_id for task in self.tasks.values() if task.status == "running" and task.disk_committed
        }

        self.run(_recover())

        # Recovery MUST NEVER submit a single new upstream POST order.
        assert dict(self.accepted_orders_by_prompt) == posts_before

        for task in self.tasks.values():
            if task.status != "running":
                continue
            if task.disk_committed:
                task.status = "succeeded"
                assert task.job_id is not None
                # Restored straight from VersionManager on disk: zero extra upstream polls!
                assert self.poll_calls_by_job[task.job_id] == polls_before.get(task.job_id, 0)
            elif task.job_id is not None:
                task.status = "succeeded"
                task.disk_committed = True
            else:
                task.status = "failed"
                task.expected_failure_code = "restart_lost_checkpoint_no_job_id"

        # Sanity check for tracked disk-committed recoveries.
        for job_id in disk_committed_running:
            if job_id is not None:
                assert self.poll_calls_by_job[job_id] == polls_before.get(job_id, 0)

    @invariant()
    def no_duplicate_upstream_orders_and_consistent_state(self) -> None:
        # INV-1: No task ever triggers >1 upstream accepted order or >1 POST attempt.
        for tag, count in self.accepted_orders_by_prompt.items():
            assert count <= 1, f"duplicate upstream order for {tag}: count={count}"
        for tag, count in self.post_attempts_by_prompt.items():
            assert count <= 1, f"duplicate upstream POST attempt for {tag}: count={count}"

        expected_accepted = {task.prompt_tag for task in self.tasks.values() if task.accepted_upstream}
        assert set(self.accepted_orders_by_prompt.keys()) == expected_accepted

        # INV-2: SQLite rows match the model on status, checkpoint, job_id, and failure code.
        async def _snapshot() -> list[dict]:
            async with self.factory() as session:
                page = await TaskRepository(session).list_tasks(page_size=max(len(self.tasks), 1))
                return page["items"]

        rows = self.run(_snapshot())
        assert {str(r["task_id"]) for r in rows} == set(self.tasks.keys())

        vm = VersionManager(self.project_dir)
        for row in rows:
            task = self.tasks[str(row["task_id"])]
            assert row["status"] == task.status
            assert row["provider_job_id"] == task.job_id
            assert bool(row.get("execution_checkpoint_json")) == task.has_checkpoint
            if task.expected_failure_code is not None:
                parsed = parse_failure(row.get("error_message"))
                assert parsed is not None
                assert parsed[0] == task.expected_failure_code
            if task.status == "succeeded":
                assert task.job_id is not None
                history = vm.get_versions("videos", task.shot_id)
                matching = [
                    rec
                    for rec in history["versions"]
                    if rec.get("task_id", rec.get("execution_task_id")) == task.task_id
                ]
                assert len(matching) == 1
                assert (self.project_dir / matching[0]["file"]).read_bytes() == f"paid-video-{task.job_id}".encode()


@pytest.mark.timeout(600 if is_nightly_profile() else 180)
def test_task_duplicate_order_state_machine(example_database, tmp_path: Path) -> None:
    run_state_machine_as_test(
        lambda: TaskDuplicateOrderMachine(example_database, tmp_path),
        settings=state_machine_settings(),
    )
    assert list(tmp_path.iterdir()) == []


@pytest.fixture
def duplicate_order_machine(example_database, tmp_path: Path):
    machine = TaskDuplicateOrderMachine(example_database, tmp_path)
    try:
        yield machine
    finally:
        machine.teardown()


def test_replay_lost_receipt_never_resubmits(duplicate_order_machine: TaskDuplicateOrderMachine) -> None:
    """Lost upstream receipt (checkpoint saved, job_id lost) fails closed on recovery with zero re-POST."""
    machine = duplicate_order_machine
    machine.enqueue_video_task(0)
    machine.submit_queued_video_task("lost_receipt")
    machine.no_duplicate_upstream_orders_and_consistent_state()
    machine.split_brain_duplicate_submit_attempt(0)
    machine.competing_worker_lease_and_takeover(False)
    machine.competing_worker_lease_and_takeover(True)
    machine.replay_orphan_recovery()
    machine.no_duplicate_upstream_orders_and_consistent_state()
    (tracked,) = machine.tasks.values()
    assert tracked.status == "failed"
    assert tracked.expected_failure_code == "restart_lost_checkpoint_no_job_id"
    assert machine.accepted_orders_by_prompt[tracked.prompt_tag] == 1


def test_replay_crash_after_job_id_and_lease_expiry_resumes_once(
    duplicate_order_machine: TaskDuplicateOrderMachine,
) -> None:
    """Crash after job_id persisted + lease expiry resumes via GET poll and completes without re-POST."""
    machine = duplicate_order_machine
    machine.enqueue_video_task(0)
    machine.submit_queued_video_task("crash_after_job_id")
    machine.competing_worker_lease_and_takeover(False)
    machine.competing_worker_lease_and_takeover(True)
    machine.replay_orphan_recovery()
    machine.no_duplicate_upstream_orders_and_consistent_state()
    (tracked,) = machine.tasks.values()
    assert tracked.status == "succeeded"
    assert machine.accepted_orders_by_prompt[tracked.prompt_tag] == 1


def test_replay_crash_after_disk_commit_restores_without_repoll(
    duplicate_order_machine: TaskDuplicateOrderMachine,
) -> None:
    """Crash after VersionManager disk commit restores task from disk with zero extra POST or poll."""
    machine = duplicate_order_machine
    machine.enqueue_video_task(0)
    machine.submit_queued_video_task("crash_after_disk_commit")
    (tracked,) = machine.tasks.values()
    assert tracked.job_id is not None
    polls_before = machine.poll_calls_by_job[tracked.job_id]
    machine.competing_worker_lease_and_takeover(True)
    machine.no_duplicate_upstream_orders_and_consistent_state()
    assert tracked.status == "succeeded"
    assert machine.accepted_orders_by_prompt[tracked.prompt_tag] == 1
    assert machine.poll_calls_by_job[tracked.job_id] == polls_before


def test_overlapping_split_brain_checkpoint_race_submits_once(
    duplicate_order_machine: TaskDuplicateOrderMachine,
) -> None:
    """Two overlapping executions synchronized at SQLite persist_execution_checkpoint submit at most one POST."""
    machine = duplicate_order_machine
    machine.enqueue_video_task(0)
    machine.overlapping_split_brain_checkpoint_race()
    machine.no_duplicate_upstream_orders_and_consistent_state()
    (tracked,) = machine.tasks.values()
    assert tracked.status == "succeeded"
    assert machine.post_attempts_by_prompt[tracked.prompt_tag] == 1
    assert machine.accepted_orders_by_prompt[tracked.prompt_tag] == 1
