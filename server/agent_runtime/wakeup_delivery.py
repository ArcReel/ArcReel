"""Persistent completion wakeup delivery state machine for async batches and delegated tasks.

Every async batch submitted from a session MCP call (or async ``delegate_task``) creates a
per-session ``agent_wakeup_deliveries`` row in ``pending`` state. When the batch reaches a
submitted terminal state (or the delegated task finishes), :class:`WakeupDeliveryCoordinator`
acquires the session's shared serialization lock (mutually exclusive with user sends, message
rewrites, config switches, and session deletion), verifies the session is still live and not
superseded, atomically claims ``pending -> dispatched``, invokes the engine dispatcher, and
transitions to ``acknowledged`` or ``suppressed``.

If the process crashes or the dispatcher fails ambiguously after ``dispatched``, recovery never
re-dispatches an autonomous turn and never replays paid generation tasks: it checks whether the
wakeup turn was already recorded, and otherwise passively appends the strongly-typed terminal
result to the session event log and marks the delivery ``suppressed``.
"""

import asyncio
import json
import logging
from collections.abc import Callable, Collection
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from sqlalchemy import select

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver, active_artifact_currency_resolver
from lib.artifacts.artifact_manifest import ArtifactKey
from lib.artifacts.version_manager import MediaEvaluationRecord, VersionManager
from lib.db import safe_session_factory
from lib.db.base import as_utc, dt_to_iso, utc_now
from lib.db.models.task import Task
from lib.db.repositories.wakeup_delivery_repo import (
    WakeupDeliveryRecord,
    WakeupDeliveryRepository,
    WakeupSourceKind,
)
from lib.generation.generation_batch import GenerationBatchReadModel
from lib.generation.generation_queue import (
    BatchLifecycleEvent,
    GenerationBatchNotFound,
    GenerationQueue,
    add_batch_lifecycle_listener,
)
from lib.generation.generation_result import (
    generation_warnings_from_result,
    observe_artifact_status,
    provider_checkpoint_from_task,
)
from lib.infra.api_errors import ApiError, BadRequestError
from lib.material.materials import get_project_material
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import ProjectMigrationError
from server.agent_runtime.event_log import ENTRY_TYPE_SYSTEM, EventLogStore
from server.agent_runtime.keyed_locks import KeyedLocks
from server.agent_runtime.session_store import SessionMetaStore
from server.services.media_evaluation.coordinator import PostGenerationCoordinator
from server.services.media_evaluation.readout import evaluation_fields

logger = logging.getLogger(__name__)

WakeupDispatchOutcome = Literal["acknowledged", "queued_unconfirmed", "blocked", "unconfirmed"]

_STRANDED_SUBMITTING_AGE_SECONDS = 60.0
_WAKEUP_RETRY_DELAYS = (0.05, 0.1)


class WakeupBlockedError(RuntimeError):
    """Pre-dispatch blocking condition (deleted connection, account change, archived session)."""

    def __init__(self, reason: str, message: str = "") -> None:
        self.reason = reason
        super().__init__(message or reason)


WAKEUP_CLIENT_KEY_PREFIX = "wakeup:"
WAKEUP_PRESENTATION_CLIENT_KEY_PREFIX = "wakeup-presentation:"
ENTRY_SUBTYPE_WAKEUP_TERMINAL_RESULT = "wakeup_terminal_result"


def wakeup_client_key(delivery_id: str) -> str:
    return f"{WAKEUP_CLIENT_KEY_PREFIX}{delivery_id}"


def wakeup_presentation_client_key(delivery_id: str) -> str:
    return f"{WAKEUP_PRESENTATION_CLIENT_KEY_PREFIX}{delivery_id}"


@dataclass(frozen=True, slots=True)
class WakeupDeliveryEnvelope:
    """Strongly-typed completion wakeup payload delivered to an engine runtime."""

    delivery_id: str
    origin_session_id: str
    project_name: str
    user_id: str
    tool_call_id: str | None
    source_kind: WakeupSourceKind
    batch_id: str | None
    delegated_session_id: str | None
    operation: str
    terminal_payload: dict[str, Any]
    batch_read_model: dict[str, Any] | None
    summary_text: str


class WakeupDispatcher(Protocol):
    """Engine-agnostic callback that drives one autonomous wakeup turn on a session."""

    async def dispatch_wakeup(self, envelope: WakeupDeliveryEnvelope) -> WakeupDispatchOutcome: ...


class WakeupReceiptChecker(Protocol):
    """Optional engine-side check confirming whether a ``dispatched`` wakeup was received."""

    async def confirm_wakeup_received(self, delivery: WakeupDeliveryRecord) -> bool: ...


def format_wakeup_summary(
    *,
    source_kind: WakeupSourceKind,
    operation: str,
    batch_id: str | None,
    delegated_session_id: str | None,
    terminal_payload: dict[str, Any],
) -> str:
    encoded = json.dumps(terminal_payload, ensure_ascii=False)
    if source_kind == "delegated_task":
        header = f"[Async Delegated Task Completed] operation={operation} delegated_session_id={delegated_session_id}"
    else:
        header = f"[Async Generation Batch Completed] operation={operation} batch_id={batch_id}"
    return f"{header}\n{encoded}"


def build_wakeup_presentation_entry(
    delivery: WakeupDeliveryRecord,
    *,
    terminal_payload: dict[str, Any],
    reason: str,
) -> dict[str, Any]:
    """Build a passive system event-log entry presenting a terminal result without replaying work."""
    return {
        "type": ENTRY_TYPE_SYSTEM,
        "subtype": ENTRY_SUBTYPE_WAKEUP_TERMINAL_RESULT,
        "delivery_id": delivery.delivery_id,
        "source_kind": delivery.source_kind,
        "operation": delivery.operation,
        "batch_id": delivery.batch_id,
        "delegated_session_id": delivery.delegated_session_id,
        "tool_call_id": delivery.tool_call_id,
        "reason": reason,
        "terminal_payload": terminal_payload,
        "timestamp": dt_to_iso(utc_now()),
    }


def _currency_resolver(projects: ProjectManager | None, project_name: str) -> ArtifactCurrencyResolver | None:
    if projects is None:
        return None
    try:
        project = projects.load_project(project_name)
        return active_artifact_currency_resolver(projects.get_project_path(project_name), project)
    except ProjectMigrationError, FileNotFoundError, ValueError:
        return None


def _use_selected_candidate(
    item: dict[str, Any],
    selected: dict[str, Any],
    artifact_path: str | None,
    resolver: ArtifactCurrencyResolver | None,
) -> None:
    result = selected["result"]
    checkpoint = provider_checkpoint_from_task(selected)
    artifact_status = None
    if resolver is not None and item["artifact_key"] is not None:
        artifact_status, _ = observe_artifact_status(
            resolver=resolver, key=ArtifactKey.decode(item["artifact_key"]), artifact_path=artifact_path
        )
    item.update(
        task_id=selected["task_id"],
        version=result["version"],
        artifact_path=artifact_path,
        artifact_status=artifact_status.value if artifact_status is not None else None,
        provider_checkpoint=checkpoint.model_dump(mode="json") if checkpoint else None,
        warnings=[w.model_dump(mode="json") for w in generation_warnings_from_result(result)],
    )


def _attach_evaluations(
    projects: ProjectManager, project: str, items: list[dict[str, Any]], tasks: dict[str, dict[str, Any]]
) -> None:
    try:
        root = projects.get_project_path(project)
    except FileNotFoundError, ProjectMigrationError, ValueError:
        return
    versions = VersionManager(root)
    candidates: dict[tuple[str, str, str, int], dict[str, Any]] = {}
    picks: dict[str, str] = {}
    for task in tasks.values():
        result = task.get("result") or {}
        if group := task.get("candidate_group_id"):
            if task["candidate_index"] == 0 and task.get("pick_state"):
                picks[group] = task["pick_state"]
            if (
                task["status"] == "succeeded"
                and result.get("version")
                and result.get("resource_type")
                and result.get("resource_id")
            ):
                candidates[group, result["resource_type"], result["resource_id"], result["version"]] = task
    resolver = _currency_resolver(projects, project)
    needed_keys: list[tuple[str, str]] = []
    seen_keys: set[tuple[str, str]] = set()

    def _collect_key(kind: object, resource: object) -> None:
        if isinstance(kind, str) and isinstance(resource, str) and resource and kind in versions.RESOURCE_TYPES:
            key = (kind, resource)
            if key not in seen_keys:
                seen_keys.add(key)
                needed_keys.append(key)

    def _collect_views(result_obj: dict[str, Any]) -> None:
        committed = result_obj.get("committed_views")
        if not isinstance(committed, list):
            return
        for entry in committed:
            if isinstance(entry, dict):
                _collect_key(entry.get("resource_type"), entry.get("resource_id"))

    for item in items:
        task = tasks.get(item["task_id"], {})
        result = task.get("result") or {}
        if not result.get("material_id") and result.get("version"):
            _collect_key(result.get("resource_type"), result.get("resource_id"))
        _collect_views(result)
    for candidate_task in candidates.values():
        candidate_result = candidate_task.get("result") or {}
        _collect_views(candidate_result)

    histories: dict[str, dict[str, Any]] | None = None
    if needed_keys:
        try:
            histories = versions.resource_records(needed_keys)
        except OSError, ValueError, LookupError, ApiError:
            histories = None

    def _lookup_history(kind: str, resource: str) -> dict[str, Any]:
        if kind not in versions.RESOURCE_TYPES:
            raise BadRequestError("unsupported_resource_type", resource_type=kind)
        if histories is not None and (kind, resource) in seen_keys:
            record_data = histories.get(kind, {}).get(resource)
            if not record_data:
                return {"current_version": 0, "versions": []}
            return {
                "current_version": record_data.get("current_version", 0),
                "versions": record_data.get("versions", []),
            }
        return versions.get_versions(kind, resource)

    with resolver.batch_inspect() if resolver is not None else nullcontext():
        for item in items:
            task = tasks.get(item["task_id"], {})
            result = task.get("result") or {}
            group = task.get("candidate_group_id")
            record = None
            try:
                if material := result.get("material_id"):
                    params = get_project_material(root, material).generation_params or {}
                    if params.get("evaluation"):
                        record = MediaEvaluationRecord.model_validate(params["evaluation"])
                elif result.get("version") and result.get("resource_type") and result.get("resource_id"):
                    kind, resource = result["resource_type"], result["resource_id"]
                    history = _lookup_history(kind, resource)
                    # A newer batch or a manual switch outside this group must not replace this receipt.
                    if group:
                        task = candidates.get((group, kind, resource, history["current_version"]), task)
                        result = task["result"]
                    row = next((v for v in history["versions"] if v["version"] == result["version"]), None)
                    if result["version"] == history["current_version"]:
                        artifact_path = result.get("file_path") or item["artifact_path"]
                    else:
                        artifact_path = row.get("file") if row else None
                    _use_selected_candidate(item, task, artifact_path, resolver)
                    if row and row.get("evaluation"):
                        record = MediaEvaluationRecord.model_validate(row["evaluation"])
            except OSError, ValueError, LookupError, ApiError:
                logger.warning("Skipping unavailable evaluation for task %s", item["task_id"])
            item.update(
                evaluation_fields(record, task.get("eval_state"), picks.get(group) if group else None, summary=True)
            )
            if record is not None:
                item["evaluation"]["version"] = result.get("version", 1)
            if committed_views := result.get("committed_views"):
                per_slot: dict[str, Any] = {}
                for entry in committed_views:
                    if not isinstance(entry, dict):
                        continue
                    slot = entry.get("slot")
                    v_kind = entry.get("resource_type")
                    v_id = entry.get("resource_id")
                    v_num = entry.get("version")
                    if not (
                        isinstance(slot, str)
                        and isinstance(v_kind, str)
                        and isinstance(v_id, str)
                        and isinstance(v_num, int)
                    ):
                        continue
                    v_record = None
                    try:
                        v_history = _lookup_history(v_kind, v_id)
                        v_row = next((v for v in v_history["versions"] if v["version"] == v_num), None)
                        if v_row and v_row.get("evaluation"):
                            v_record = MediaEvaluationRecord.model_validate(v_row["evaluation"])
                    except OSError, ValueError, LookupError, ApiError:
                        logger.warning("Skipping unavailable view evaluation for %s/%s", task.get("task_id"), slot)
                    fields = evaluation_fields(v_record, task.get("eval_state"), None, summary=True)
                    if v_record is not None:
                        fields["evaluation"]["version"] = v_num
                    per_slot[slot] = fields
                if per_slot:
                    item["view_evaluations"] = per_slot


@dataclass
class _BatchEvalSlot:
    dirty: bool = False
    waiters: list[asyncio.Future[list[str]]] = field(default_factory=list)


class WakeupDeliveryCoordinator:
    """Drives persistent completion wakeup deliveries with strict per-session serialization."""

    def __init__(
        self,
        *,
        queue: GenerationQueue,
        meta_store: SessionMetaStore,
        session_locks: KeyedLocks,
        event_log_store: EventLogStore,
        dispatcher: WakeupDispatcher,
        session_factory=None,
        projects: ProjectManager | None = None,
        post_evaluation: PostGenerationCoordinator | None = None,
        receipt_checker: WakeupReceiptChecker | None = None,
        on_presented: Callable[[str, dict[str, Any]], None] | None = None,
        held_by_engine: Callable[[str, str], bool] | None = None,
    ) -> None:
        self._queue = queue
        self._meta_store = meta_store
        self._session_locks = session_locks
        self._event_log_store = event_log_store
        self._dispatcher = dispatcher
        self._session_factory = session_factory or getattr(queue, "session_factory", None) or safe_session_factory
        self._projects = projects
        self.post_evaluation = post_evaluation
        self._receipt_checker = receipt_checker
        self._on_presented = on_presented
        self._held_by_engine = held_by_engine
        self._unsubscribers: list[Callable[[], None]] = []
        self._tasks: set[asyncio.Task[Any]] = set()
        self._batch_eval_in_flight: dict[str, _BatchEvalSlot] = {}
        self._scheduled_batch_ids: set[str] = set()
        self._pending_terminal_task_ids: set[str] = set()
        self._terminal_flush_task: asyncio.Task[Any] | None = None
        self._stopped = False

    def attach(self, *, global_queue: bool = False) -> None:
        """Subscribe to post-commit batch submission and task terminal events."""
        self._stopped = False
        self._unsubscribers.append(self._queue.add_batch_listener(self._on_batch_event))
        if global_queue:
            self._unsubscribers.append(add_batch_lifecycle_listener(self._on_batch_event))

    async def stop(self) -> None:
        """Unsubscribe listeners and cancel/await any background evaluation tasks."""
        self._stopped = True
        self._pending_terminal_task_ids.clear()
        self._scheduled_batch_ids.clear()
        self._terminal_flush_task = None
        for unsub in self._unsubscribers:
            unsub()
        self._unsubscribers.clear()
        pending = list(self._tasks)
        for task in pending:
            if not task.done():
                task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._tasks.clear()

    async def drain(self) -> None:
        """Wait for all currently scheduled background evaluations to finish."""
        while self._tasks:
            batch = list(self._tasks)
            await asyncio.gather(*batch, return_exceptions=True)
            # 全部已完成时 gather 可能同步返回，不能依赖下一轮事件循环才执行的清理回调。
            self._tasks.difference_update(batch)

    def _schedule(self, coro: Any, *, name: str) -> asyncio.Task[Any] | None:
        if self._stopped:
            coro.close()
            return None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            return None
        task = loop.create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _schedule_batch_evaluation(self, batch_id: str) -> None:
        if self._stopped:
            return
        slot = self._batch_eval_in_flight.get(batch_id)
        if slot is not None:
            slot.dirty = True
            return
        if batch_id in self._scheduled_batch_ids:
            return
        self._scheduled_batch_ids.add(batch_id)
        task = self._schedule(
            self._evaluate_batch_safe(batch_id),
            name=f"wakeup-batch-{batch_id}",
        )
        if task is None:
            self._scheduled_batch_ids.discard(batch_id)

    def _on_batch_event(self, event: BatchLifecycleEvent) -> None:
        if self._stopped:
            return
        if event.kind == "batch_submitted" and event.batch_id:
            self._schedule_batch_evaluation(event.batch_id)
        elif event.kind == "tasks_terminal" and event.task_ids:
            self._pending_terminal_task_ids.update(event.task_ids)
            if self._terminal_flush_task is None or self._terminal_flush_task.done():
                self._terminal_flush_task = self._schedule(
                    self._flush_pending_terminal_tasks_safe(),
                    name="wakeup-tasks-terminal",
                )

    async def _flush_pending_terminal_tasks_safe(self) -> None:
        failures = 0
        while self._pending_terminal_task_ids and not self._stopped:
            task_ids = tuple(self._pending_terminal_task_ids)
            try:
                batch_ids = await self._queue.list_batch_ids_for_tasks(task_ids)
            except Exception:
                logger.exception("任务终态唤醒批次查询失败 task_ids=%s", task_ids)
                if failures == len(_WAKEUP_RETRY_DELAYS):
                    # Keep the IDs for the next notification. New arrivals still need their own attempt.
                    if not self._pending_terminal_task_ids.difference(task_ids):
                        return
                    failures = 0
                await asyncio.sleep(_WAKEUP_RETRY_DELAYS[failures])
                failures += 1
                continue
            failures = 0
            self._pending_terminal_task_ids.difference_update(task_ids)
            for batch_id in batch_ids:
                self._schedule_batch_evaluation(batch_id)

    async def _evaluate_batch_safe(self, batch_id: str) -> None:
        try:
            await self.evaluate_batch(batch_id)
        except Exception:
            logger.exception("批次完成唤醒评估失败 batch_id=%s", batch_id)
        finally:
            self._scheduled_batch_ids.discard(batch_id)

    async def on_tasks_terminal(self, task_ids: Collection[str]) -> list[str]:
        batch_ids = await self._queue.list_batch_ids_for_tasks(task_ids)
        for batch_id in batch_ids:
            await self.evaluate_batch(batch_id)
        return batch_ids

    async def evaluate_batch(self, batch_id: str) -> list[str]:
        """Evaluate one batch and drive wakeup delivery if ``submitted`` and ``done``.

        Concurrent calls for the same ``batch_id`` coalesce: a single runner evaluates the batch
        and re-runs once more if additional notifications arrived while an evaluation was in flight,
        so no terminal transition is ever dropped while avoiding redundant DB/Pydantic work.
        """
        self._scheduled_batch_ids.discard(batch_id)
        slot = self._batch_eval_in_flight.get(batch_id)
        if slot is not None:
            slot.dirty = True
            fut: asyncio.Future[list[str]] = asyncio.get_running_loop().create_future()
            slot.waiters.append(fut)
            try:
                return await fut
            finally:
                if fut in slot.waiters:
                    slot.waiters.remove(fut)

        slot = _BatchEvalSlot()
        self._batch_eval_in_flight[batch_id] = slot
        outcomes: list[str] = []
        failures = 0
        try:
            while True:
                slot.dirty = False
                try:
                    outcomes.extend(await self._evaluate_batch_once(batch_id))
                except Exception:
                    # Keep the slot and its waiters until the coalesced notification has been evaluated.
                    if self._stopped or failures == len(_WAKEUP_RETRY_DELAYS) or (not failures and not slot.dirty):
                        raise
                    logger.warning("重试批次完成唤醒评估 batch_id=%s", batch_id, exc_info=True)
                    await asyncio.sleep(_WAKEUP_RETRY_DELAYS[failures])
                    failures += 1
                    continue
                failures = 0
                if not slot.dirty:
                    for fut in slot.waiters:
                        if not fut.done():
                            fut.set_result(list(outcomes))
                    slot.waiters.clear()
                    return outcomes
        except BaseException as exc:
            for fut in slot.waiters:
                if not fut.done():
                    if isinstance(exc, asyncio.CancelledError):
                        fut.cancel()
                    else:
                        fut.set_exception(exc)
            slot.waiters.clear()
            raise
        finally:
            del self._batch_eval_in_flight[batch_id]

    async def _evaluate_batch_once(self, batch_id: str) -> list[str]:
        async with self._session_factory() as db:
            deliveries = await WakeupDeliveryRepository(db).list_by_batch(batch_id)
        outcomes: list[str] = []
        for delivery in deliveries:
            if delivery.status != "pending":
                continue
            batch = await self._load_batch_if_ready(delivery)
            if batch is None:
                continue
            outcome = await self._deliver_pending(
                delivery,
                terminal_payload=await self._terminal_payload(batch),
                batch_read_model=batch.model_dump(mode="json"),
            )
            outcomes.append(outcome)
        return outcomes

    async def on_delegated_task_terminal(
        self,
        delivery_id: str,
        terminal_payload: dict[str, Any],
    ) -> str:
        """Persist a delegated task's terminal payload and drive the shared wakeup state machine."""
        async with self._session_factory() as db:
            repo = WakeupDeliveryRepository(db)
            await repo.save_terminal_payload(delivery_id, terminal_payload)
            delivery = await repo.get(delivery_id)
        if delivery is None or delivery.status != "pending":
            return delivery.status if delivery is not None else "missing"
        return await self._deliver_pending(delivery, terminal_payload=terminal_payload, batch_read_model=None)

    async def reconcile_on_startup(self) -> dict[str, int]:
        """Reconcile all unconsumed ``pending`` and stranded ``dispatched`` deliveries at startup."""
        async with self._session_factory() as db:
            deliveries = await WakeupDeliveryRepository(db).list_by_statuses(("pending", "dispatched"))
        return await self._reconcile_deliveries(deliveries, is_startup=True)

    async def reconcile_session(self, session_id: str) -> dict[str, int]:
        """Reconcile unconsumed terminal deliveries when a session is resumed or inspected."""
        async with self._session_factory() as db:
            deliveries = await WakeupDeliveryRepository(db).list_for_session(
                session_id, statuses=("pending", "dispatched")
            )
        return await self._reconcile_deliveries(deliveries, is_startup=False)

    def schedule_session_reconcile(self, session_id: str) -> None:
        """Reconcile a resumed session in the background.

        Never awaited inline: delivery takes the session's admission lock, which is not reentrant.
        """
        self._schedule(self._reconcile_session_safe(session_id), name=f"wakeup-reconcile-{session_id}")

    async def _reconcile_session_safe(self, session_id: str) -> None:
        try:
            await self.reconcile_session(session_id)
        except Exception:
            logger.exception("会话恢复对账唤醒投递失败 session_id=%s", session_id)

    async def _reconcile_deliveries(
        self,
        deliveries: list[WakeupDeliveryRecord],
        *,
        is_startup: bool,
    ) -> dict[str, int]:
        counts = {"acknowledged": 0, "suppressed": 0, "skipped": 0, "failed": 0}
        for delivery in deliveries:
            try:
                if delivery.status == "dispatched":
                    outcome = await self._reconcile_dispatched(delivery)
                elif delivery.status == "pending":
                    outcome = await self._reconcile_pending(delivery, is_startup=is_startup)
                else:
                    outcome = "skipped"
            except Exception:
                logger.exception("对账唤醒投递失败 delivery_id=%s", delivery.delivery_id)
                outcome = "failed"
            counts[outcome] = counts.get(outcome, 0) + 1
        return counts

    async def _reconcile_pending(self, delivery: WakeupDeliveryRecord, *, is_startup: bool) -> str:
        ineligible_reason = await self._check_session_ineligible(delivery)
        if ineligible_reason is not None:
            async with self._session_locks.lock_for(delivery.origin_session_id):
                ineligible_reason = await self._check_session_ineligible(delivery)
                if ineligible_reason is not None:
                    async with self._session_factory() as db:
                        await WakeupDeliveryRepository(db).mark_suppressed(
                            delivery.delivery_id, reason=ineligible_reason
                        )
                    return "suppressed"

        if delivery.source_kind == "generation_batch":
            batch = await self._load_batch_if_ready(delivery, recover_stranded=True, is_startup=is_startup)
            if batch is None:
                return "skipped"
            return await self._deliver_pending(
                delivery,
                terminal_payload=await self._terminal_payload(batch),
                batch_read_model=batch.model_dump(mode="json"),
            )

        if delivery.terminal_payload is not None:
            return await self._deliver_pending(
                delivery,
                terminal_payload=delivery.terminal_payload,
                batch_read_model=None,
            )

        if is_startup:
            interrupted_payload = {
                "kind": "delegated_task",
                "operation": delivery.operation,
                "delegated_session_id": delivery.delegated_session_id,
                "status": "interrupted",
                "ok": False,
                "summary": "服务重启导致托管子任务中断，未自动重放，请核对当前状态后再决定是否重新委派。",
            }
            async with self._session_locks.lock_for(delivery.origin_session_id):
                await self._present_and_suppress(
                    delivery,
                    terminal_payload=interrupted_payload,
                    reason="delegated_task_interrupted_on_restart",
                )
            return "suppressed"
        return "skipped"

    async def _reconcile_dispatched(self, delivery: WakeupDeliveryRecord) -> str:
        """Reconcile a delivery stranded in ``dispatched`` after a crash: never re-dispatch or replay paid work."""
        async with self._session_locks.lock_for(delivery.origin_session_id):
            async with self._session_factory() as db:
                fresh = await WakeupDeliveryRepository(db).get(delivery.delivery_id)
            if fresh is None or fresh.status != "dispatched":
                return "skipped"

            ineligible_reason = await self._check_session_ineligible(fresh)
            if ineligible_reason is not None:
                async with self._session_factory() as db:
                    await WakeupDeliveryRepository(db).mark_suppressed(fresh.delivery_id, reason=ineligible_reason)
                return "suppressed"

            confirmed = await self._is_wakeup_confirmed(fresh)
            if not confirmed and self._held_by_engine is not None:
                if self._held_by_engine(fresh.origin_session_id, wakeup_client_key(fresh.delivery_id)):
                    return "skipped"
                confirmed = await self._is_wakeup_confirmed(fresh)
            if confirmed:
                async with self._session_factory() as db:
                    await WakeupDeliveryRepository(db).mark_acknowledged(fresh.delivery_id)
                return "acknowledged"

            terminal_payload = fresh.terminal_payload
            if terminal_payload is None and fresh.source_kind == "generation_batch":
                batch = await self._load_batch_if_ready(fresh)
                if batch is not None:
                    terminal_payload = await self._terminal_payload(batch)
            if terminal_payload is None:
                terminal_payload = {
                    "kind": fresh.source_kind,
                    "operation": fresh.operation,
                    "batch_id": fresh.batch_id,
                    "delegated_session_id": fresh.delegated_session_id,
                }

            await self._present_and_suppress(
                fresh,
                terminal_payload=terminal_payload,
                reason="dispatch_unconfirmed_after_crash",
            )
            return "suppressed"

    async def _is_wakeup_confirmed(self, delivery: WakeupDeliveryRecord) -> bool:
        recorded = await self._event_log_store.find_by_client_key(
            delivery.origin_session_id,
            wakeup_client_key(delivery.delivery_id),
        )
        if recorded is not None:
            return True
        if self._receipt_checker is not None:
            try:
                return bool(await self._receipt_checker.confirm_wakeup_received(delivery))
            except Exception:
                logger.warning("检查唤醒回执失败 delivery_id=%s", delivery.delivery_id, exc_info=True)
        return False

    async def _check_session_ineligible(self, delivery: WakeupDeliveryRecord) -> str | None:
        meta = await self._meta_store.get(delivery.origin_session_id)
        if meta is None:
            return "session_deleted"
        if meta.superseded_by is not None:
            return "session_superseded"
        if meta.archived_readonly:
            return "session_archived"
        if meta.project_name != delivery.project_name:
            return "project_mismatch"
        return None

    async def _load_batch_if_ready(
        self,
        delivery: WakeupDeliveryRecord,
        *,
        recover_stranded: bool = False,
        is_startup: bool = False,
    ) -> GenerationBatchReadModel | None:
        if not delivery.batch_id:
            return None
        readiness = await self._queue.get_generation_batch_wakeup_readiness(
            project_name=delivery.project_name,
            batch_id=delivery.batch_id,
            user_id=delivery.user_id,
        )
        if readiness is None:
            return None
        submission_state, has_active_tasks = readiness
        if submission_state == "submitted" and has_active_tasks:
            return None
        if submission_state != "submitted" and not recover_stranded:
            return None

        resolver = await asyncio.to_thread(_currency_resolver, self._projects, delivery.project_name)
        try:
            batch = await self._queue.get_generation_batch(
                project_name=delivery.project_name,
                batch_id=delivery.batch_id,
                user_id=delivery.user_id,
                resolver=resolver,
            )
        except GenerationBatchNotFound:
            return None
        if (
            batch.submission_state == "submitting"
            and recover_stranded
            and batch.counts.total > 0
            and not self._queue.is_batch_submitting_locally(delivery.batch_id)
        ):
            created_dt = datetime.fromisoformat(delivery.created_at)
            if created_dt.tzinfo is None:
                created_dt = created_dt.replace(tzinfo=UTC)
            age_seconds = max(0.0, (utc_now() - created_dt).total_seconds())
            if is_startup or age_seconds >= _STRANDED_SUBMITTING_AGE_SECONDS:
                promoted = await self._queue.recover_stranded_submitting_batch(
                    project_name=delivery.project_name,
                    batch_id=delivery.batch_id,
                    user_id=delivery.user_id,
                )
                if promoted:
                    batch = await self._queue.get_generation_batch(
                        project_name=delivery.project_name,
                        batch_id=delivery.batch_id,
                        user_id=delivery.user_id,
                        resolver=resolver,
                    )
        if batch.submission_state != "submitted" or not batch.done or batch.terminal_payload is None:
            return None
        return batch

    async def _terminal_payload(self, batch: GenerationBatchReadModel) -> dict[str, Any]:
        assert batch.terminal_payload is not None
        payload = batch.terminal_payload.model_dump(mode="json")
        if not self._projects or not batch.project or batch.terminal_payload.kind != "media_generation":
            return payload
        items = [
            item for item in payload["generation_result"]["items"] if item["state"] == "succeeded" and item["task_id"]
        ]
        if not items:
            return payload
        task_ids = {member.task_id for member in batch.members if member.task_id}
        tasks = await self._queue.get_tasks_by_id(list(task_ids), project_name=batch.project)
        if self.post_evaluation:
            groups = {group for task in tasks.values() if (group := task.get("candidate_group_id"))}
            finished = [
                as_utc(datetime.fromisoformat(t["finished_at"])) for t in tasks.values() if t.get("finished_at")
            ]
            if finished:
                age = max(0.0, (utc_now() - max(finished)).total_seconds())
                deadline = asyncio.get_running_loop().time() + max(0.0, 8.0 - age)
                await self.post_evaluation.wait_for_batch(batch.project, task_ids, groups, deadline)
        async with self._session_factory() as db:
            states = await db.execute(
                select(Task.task_id, Task.eval_state, Task.pick_state).where(
                    Task.project_name == batch.project, Task.task_id.in_(task_ids)
                )
            )
            for task_id, eval_state, pick_state in states:
                if task_id in tasks:
                    tasks[task_id].update(eval_state=eval_state, pick_state=pick_state)
        await asyncio.to_thread(_attach_evaluations, self._projects, batch.project, items, tasks)
        return payload

    async def _deliver_pending(
        self,
        delivery: WakeupDeliveryRecord,
        *,
        terminal_payload: dict[str, Any],
        batch_read_model: dict[str, Any] | None,
    ) -> str:
        async with self._session_locks.lock_for(delivery.origin_session_id):
            async with self._session_factory() as db:
                fresh = await WakeupDeliveryRepository(db).get(delivery.delivery_id)
            if fresh is None or fresh.status != "pending":
                return "skipped"

            ineligible_reason = await self._check_session_ineligible(fresh)
            if ineligible_reason is not None:
                async with self._session_factory() as db:
                    await WakeupDeliveryRepository(db).mark_suppressed(
                        fresh.delivery_id,
                        reason=ineligible_reason,
                        terminal_payload=terminal_payload,
                    )
                return "suppressed"

            async with self._session_factory() as db:
                claimed = await WakeupDeliveryRepository(db).claim_for_dispatch(
                    fresh.delivery_id,
                    terminal_payload=terminal_payload,
                )
            if not claimed:
                return "skipped"

            envelope = WakeupDeliveryEnvelope(
                delivery_id=fresh.delivery_id,
                origin_session_id=fresh.origin_session_id,
                project_name=fresh.project_name,
                user_id=fresh.user_id,
                tool_call_id=fresh.tool_call_id,
                source_kind=fresh.source_kind,
                batch_id=fresh.batch_id,
                delegated_session_id=fresh.delegated_session_id,
                operation=fresh.operation,
                terminal_payload=terminal_payload,
                batch_read_model=batch_read_model,
                summary_text=format_wakeup_summary(
                    source_kind=fresh.source_kind,
                    operation=fresh.operation,
                    batch_id=fresh.batch_id,
                    delegated_session_id=fresh.delegated_session_id,
                    terminal_payload=terminal_payload,
                ),
            )
            blocked_reason: str | None = None
            try:
                outcome = await self._dispatcher.dispatch_wakeup(envelope)
            except WakeupBlockedError as exc:
                blocked_reason = exc.reason
                outcome = "blocked"
            except Exception:
                logger.exception(
                    "唤醒派发后出现异常，仅呈现终态结果且绝不重放 delivery_id=%s session_id=%s",
                    fresh.delivery_id,
                    fresh.origin_session_id,
                )
                outcome = "unconfirmed"

            if outcome == "acknowledged":
                async with self._session_factory() as db:
                    await WakeupDeliveryRepository(db).mark_acknowledged(fresh.delivery_id)
                return "acknowledged"

            if outcome == "queued_unconfirmed":
                return "dispatched"

            await self._present_and_suppress(
                fresh,
                terminal_payload=terminal_payload,
                reason=blocked_reason or "dispatch_unconfirmed_after_crash",
            )
            return "suppressed"

    async def _present_and_suppress(
        self, delivery: WakeupDeliveryRecord, *, terminal_payload: dict[str, Any], reason: str
    ) -> None:
        entry = build_wakeup_presentation_entry(delivery, terminal_payload=terminal_payload, reason=reason)
        appended = await self._event_log_store.append(
            delivery.origin_session_id,
            [entry],
            client_key=wakeup_presentation_client_key(delivery.delivery_id),
        )
        if appended and self._on_presented is not None:
            try:
                self._on_presented(delivery.origin_session_id, appended[0])
            except Exception:
                logger.debug("唤醒终态呈现回调失败 session_id=%s", delivery.origin_session_id, exc_info=True)
        async with self._session_factory() as db:
            await WakeupDeliveryRepository(db).mark_suppressed(
                delivery.delivery_id, reason=reason, terminal_payload=terminal_payload
            )


__all__ = [
    "ENTRY_SUBTYPE_WAKEUP_TERMINAL_RESULT",
    "WAKEUP_CLIENT_KEY_PREFIX",
    "WAKEUP_PRESENTATION_CLIENT_KEY_PREFIX",
    "WakeupBlockedError",
    "WakeupDeliveryCoordinator",
    "WakeupDeliveryEnvelope",
    "WakeupDispatchOutcome",
    "WakeupDispatcher",
    "WakeupReceiptChecker",
    "build_wakeup_presentation_entry",
    "format_wakeup_summary",
    "wakeup_client_key",
    "wakeup_presentation_client_key",
]
