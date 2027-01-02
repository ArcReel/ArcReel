"""Bounded consumers for committed generation results. The DB owns outstanding work."""

import asyncio
import logging
import tempfile
from collections.abc import Callable, Collection
from pathlib import Path
from weakref import WeakValueDictionary

from sqlalchemy import literal, or_, select, update
from sqlalchemy.orm import aliased

from lib.artifacts.version_manager import VersionManager
from lib.db import async_session_factory
from lib.db.base import utc_now
from lib.db.engine import AsyncSessionFactory
from lib.db.models.task import PENDING_EVALUATIONS, PENDING_PICKS, Task
from lib.generation.generation_queue import BatchLifecycleEvent, add_batch_lifecycle_listener
from lib.generation.task_terminal_events import TERMINAL_TASK_STATUSES
from lib.infra.async_thread import run_sync_transaction
from lib.project.project_manager import get_project_manager
from lib.telemetry.client import telemetry
from server.services.decision_service import DecisionService
from server.services.media_evaluation.post_generation import (
    SavedMedia,
    committed_view_entries,
    evaluate_asset_views,
    evaluate_media,
    notify_evaluation,
    select_candidate,
    snapshot_asset_view_pack,
)

logger = logging.getLogger(__name__)
_permits: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


def project_file_permit(project: str | None) -> asyncio.Lock:
    # Retirement takes this same lock before opening its DB transaction.
    return _permits.setdefault(project, asyncio.Lock()) if project else asyncio.Lock()


class PostGenerationCoordinator:
    def __init__(self, service: DecisionService, session_factory: AsyncSessionFactory = async_session_factory):
        self.service = service
        self.sessions = session_factory
        self._evaluating: WeakValueDictionary[tuple, asyncio.Lock] = WeakValueDictionary()
        self._wake = asyncio.Event()
        self._workers: list[asyncio.Task[None]] = []
        self._claim_lock = asyncio.Lock()
        self._closing = False
        self._unsubscribe: Callable[[], None] | None = None

    def _signal(self, event: BatchLifecycleEvent | None = None) -> None:
        self._wake.set()

    async def start(self) -> None:
        started = utc_now()
        self._unsubscribe = add_batch_lifecycle_listener(self._signal)
        pending_evals = [literal(state, literal_execute=True) for state in PENDING_EVALUATIONS]
        stale = Task.eval_state.in_(pending_evals) & (Task.eval_changed_at < started)
        async with self.sessions() as session:
            old = (await session.scalars(select(Task).where(stale))).all()
        for task in old:
            found = False
            try:
                async with project_file_permit(task.project_name):
                    found = await (await SavedMedia.resolve(task)).recorded()
            except Exception:
                logger.warning("Evaluation recovery failed for %s", task.task_id, exc_info=True)
            async with self.sessions() as session:
                await session.execute(
                    update(Task)
                    .where(Task.task_id == task.task_id, stale)
                    .values(eval_state="recorded" if found else "interrupted", eval_changed_at=utc_now())
                )
                await session.commit()
        async with self.sessions() as session:
            await session.execute(
                update(Task)
                .where(Task.pick_state == literal("picking", literal_execute=True), Task.queued_at < started)
                .values(pick_state="waiting")
            )
            await session.commit()
        self._workers = [asyncio.create_task(self._consume(pick)) for pick in (False, False, True)]

    async def stop(self, grace_seconds: float = 5.0) -> None:
        if self._unsubscribe:
            self._unsubscribe()
        self._closing = True
        self._signal()
        if self._workers:
            _, pending = await asyncio.wait(self._workers, timeout=grace_seconds)
            for worker in pending:
                worker.cancel()
            await asyncio.gather(*self._workers, return_exceptions=True)

    def _subscribe(self) -> asyncio.Event:
        if self._wake.is_set():
            self._wake = asyncio.Event()
        return self._wake

    async def wait_for_batch(
        self, project: str, task_ids: Collection[str], group_ids: Collection[str], deadline: float
    ) -> bool:
        """Observe committed states until a monotonic deadline. No worker is owned by the waiter."""
        while True:
            wake = self._subscribe()
            async with self.sessions() as session:
                pending = await session.scalar(
                    select(Task.task_id)
                    .where(
                        Task.project_name == project,
                        or_(
                            Task.task_id.in_(task_ids) & Task.eval_state.in_(PENDING_EVALUATIONS),
                            Task.candidate_group_id.in_(group_ids) & Task.pick_state.in_(PENDING_PICKS),
                        ),
                    )
                    .limit(1)
                )
            if pending is None:
                return True
            if self._closing or asyncio.get_running_loop().time() >= deadline:
                return False
            try:
                async with asyncio.timeout_at(deadline):
                    await wake.wait()
            except TimeoutError:
                return False

    async def _claim(self, pick: bool) -> Task | None:
        condition = Task.eval_state == literal("queued", literal_execute=True)
        if pick:
            sibling = aliased(Task)
            unfinished = (
                select(sibling.task_id)
                .where(
                    sibling.candidate_group_id == Task.candidate_group_id,
                    or_(sibling.status.not_in(TERMINAL_TASK_STATUSES), sibling.eval_state.in_(PENDING_EVALUATIONS)),
                )
                .exists()
            )
            condition = (Task.pick_state == literal("waiting", literal_execute=True)) & ~unfinished
        # Avoid a write transaction on every idle wakeup. Serialize only local claims,
        # retaining the conditional UPDATE for races with retirement or another process.
        async with self._claim_lock, self.sessions() as session:
            first = await session.scalar(
                select(Task.task_id).where(condition).order_by(Task.queued_at, Task.task_id).limit(1)
            )
            if first is None or self._closing:
                return None
            claim = update(Task).where(Task.task_id == first, condition)
            claim = (
                claim.values(pick_state="picking")
                if pick
                else claim.values(eval_state="preparing", eval_changed_at=utc_now())
            )
            task = await session.scalar(claim.returning(Task).execution_options(synchronize_session=False))
            await session.commit()
            return task

    async def _consume(self, pick: bool) -> None:
        while not self._closing:
            wake = self._subscribe()
            try:
                task = await self._claim(pick)
                if task is None:
                    if not self._closing:
                        await wake.wait()
                    continue
                await self._process(task, pick)
            except Exception:
                logger.exception("Post-generation worker failed")
                await asyncio.sleep(1)

    async def _active(self, task: Task, pick: bool = False) -> bool:
        async with self.sessions() as session:
            return bool(
                await session.scalar(
                    select(Task.task_id).where(
                        Task.task_id == task.task_id,
                        Task.project_name == task.project_name,
                        Task.pick_state == "picking" if pick else Task.eval_state.in_(PENDING_EVALUATIONS),
                    )
                )
            )

    async def _pick(self, task: Task) -> str:
        async with project_file_permit(task.project_name):
            if not await self._active(task, True):
                return "unchanged"
            async with self.sessions() as session:
                group = await session.scalars(select(Task).where(Task.candidate_group_id == task.candidate_group_id))
                tasks = list(group)
            return "selected" if await select_candidate(tasks) else "unchanged"

    async def _evaluate(self, task: Task) -> str:
        async def sending() -> bool:
            async with project_file_permit(task.project_name), self.sessions() as session:
                claimed = await session.scalar(
                    update(Task)
                    .where(Task.task_id == task.task_id, Task.eval_state == "preparing")
                    .values(eval_state="sending", eval_changed_at=utc_now())
                    .returning(Task.task_id)
                )
                await session.commit()
                return bool(claimed)

        target = await self.service.current_target()
        if (
            not target
            or "score" not in target.capabilities.question_kinds
            or not (target.capabilities.image_input or target.capabilities.video_input)
        ):
            return "skipped"
        directory = await asyncio.to_thread(tempfile.TemporaryDirectory)
        try:
            view_entries = committed_view_entries(task)
            if len(view_entries) > 1 and task.project_name:
                root = await asyncio.to_thread(get_project_manager().get_project_path, task.project_name)
                async with project_file_permit(task.project_name):
                    if not await self._active(task):
                        return "skipped"
                    snapshot = await snapshot_asset_view_pack(
                        root, view_entries, Path(str(directory.name)), target.capabilities
                    )
                if not snapshot.items:
                    return "recorded"
                records = await evaluate_asset_views(self.service, target, snapshot, task=task, mark_sending=sending)
                if not records:
                    return "skipped"
                saved_any = False
                async with project_file_permit(task.project_name):
                    if not await self._active(task):
                        return "skipped"
                    vm = VersionManager(root)
                    for entry, _ in snapshot.items:
                        record = records.get(entry.slot)
                        if record is None:
                            continue
                        if await run_sync_transaction(
                            vm.put_evaluation_once, entry.resource_type, entry.resource_id, entry.version, record
                        ):
                            saved_any = True
                            if telemetry.enabled:
                                scores = (record.evidence or {}).get("scores", {})
                                telemetry.media_evaluation(
                                    phase="scored",
                                    project_hash=telemetry.anon_ref(task.project_name),
                                    target_hash=telemetry.anon_ref(entry.resource_id),
                                    candidate_group_hash=telemetry.anon_ref(task.candidate_group_id),
                                    resource_type=entry.resource_type,
                                    purpose="asset_view",
                                    input_mode=record.input_mode,
                                    **telemetry.model_pair_properties(record.model),
                                    score=record.score,
                                    integrity_level=scores.get("integrity"),
                                    fulfillment_level=scores.get("fulfillment"),
                                    low_confidence=record.low_confidence,
                                    speech_state=None,
                                    references_attached=1 if snapshot.anchor is not None else 0,
                                )
                    if saved_any or await (await SavedMedia.resolve(task)).recorded():
                        return "recorded"
                return "skipped"

            video = task.media_type == "video"
            path = Path(str(directory.name)) / ("source.mp4" if video else "source.png")
            async with project_file_permit(task.project_name):
                if not await self._active(task):
                    return "skipped"
                media = await SavedMedia.resolve(task)
                if await media.recorded():
                    return "recorded"
                grounding = await media.snapshot(path, target.capabilities)
            record = await evaluate_media(
                self.service, target, path, video=video, grounding=grounding, task=task, mark_sending=sending
            )
            if record:
                async with project_file_permit(task.project_name):
                    if not await self._active(task):
                        return "skipped"
                    if await media.save(record):
                        if telemetry.enabled:
                            result = task.result_json or {}
                            scores = (record.evidence or {}).get("scores", {})
                            telemetry.media_evaluation(
                                phase="scored",
                                project_hash=telemetry.anon_ref(task.project_name),
                                target_hash=telemetry.anon_ref(
                                    str(result.get("resource_id") or result.get("material_id") or "")
                                ),
                                candidate_group_hash=telemetry.anon_ref(task.candidate_group_id),
                                resource_type=result.get("resource_type")
                                or ("materials" if result.get("material_id") else None),
                                purpose=grounding.purpose,
                                input_mode=record.input_mode,
                                **telemetry.model_pair_properties(record.model),
                                score=record.score,
                                integrity_level=scores.get("integrity"),
                                fulfillment_level=scores.get("fulfillment"),
                                low_confidence=record.low_confidence,
                                speech_state=(record.coverage or {}).get("speech_state"),
                                references_attached=len(grounding.references),
                            )
                        return "recorded"
                    latest = await SavedMedia.resolve(task)
                    if await latest.recorded():
                        return "recorded"
            return "skipped"
        finally:
            await asyncio.to_thread(directory.cleanup)

    async def _process(self, task: Task, pick: bool) -> None:
        reason = None
        try:
            if pick:
                state = await self._pick(task)
            else:
                # Two recovered generation receipts can point at the same immutable output.
                result = task.result_json or {}
                key = (
                    task.project_name,
                    result.get("material_id"),
                    result.get("resource_type"),
                    result.get("resource_id"),
                    result.get("version"),
                )
                async with self._evaluating.setdefault(key, asyncio.Lock()):
                    state = await self._evaluate(task)
        except Exception as exc:
            logger.exception("Post-generation task failed: %s", task.task_id)
            state = "failed"
            reason = type(exc).__name__
        statement = update(Task).where(Task.task_id == task.task_id)
        if pick:
            statement = statement.where(Task.pick_state == "picking").values(pick_state=state)
        else:
            statement = statement.where(Task.eval_state.in_(PENDING_EVALUATIONS)).values(
                eval_state=state, eval_changed_at=utc_now(), eval_reason=reason
            )
        # Only retry the guarded write. Evaluation and candidate selection have external effects.
        delay = 0.1
        while True:
            try:
                async with self.sessions() as session:
                    changed = await session.scalar(statement.returning(Task.task_id))
                    await session.commit()
                break
            except Exception:
                if self._closing:
                    raise
                logger.warning("Retrying terminal state for %s", task.task_id, exc_info=True)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 2.0)
        self._signal()
        if changed:
            notify_evaluation(task)
