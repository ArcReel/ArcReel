"""High-value state-machine tests for persistent wakeup_delivery orchestration.

Covers:
1. Normal batch terminal wakeup (pending -> dispatched -> acknowledged) with strongly-typed
   terminal_payload isomorphic to external /mcp polling (script partial, episode cursor, final cut URL).
2. Empty and all-blocked batches settling immediately on submission_state -> submitted.
3. Startup reconciliation and session-recovery reconciliation for unconsumed terminal batches.
4. Per-session serialization lock mutual exclusion against user send, message rewrite, and config switch.
5. Silent suppression for deleted and branch-superseded sessions.
6. Crash after dispatch: confirms via event log when recorded, otherwise passively presents
   terminal result without ever re-dispatching or replaying paid tasks.
"""

import asyncio
import sqlite3
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy import exc as sa_exc
from sqlalchemy import update

from arcreel_catalog_core import DecisionFacts
from lib.artifacts.artifact_activation import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import ArtifactComparison, ArtifactKey, ArtifactStatus
from lib.artifacts.version_manager import MediaEvaluationRecord, VersionManager
from lib.db.base import utc_now
from lib.db.models.task import Task
from lib.db.repositories.wakeup_delivery_repo import WakeupDeliveryRepository
from lib.generation.generation_batch import (
    GenerationBatchBlockedItem,
    GenerationBatchRequestedItem,
    GenerationBatchRequestSnapshot,
)
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_queue_client import TaskSpec, submit_generation_batch
from lib.generation.generation_result import (
    GenerationAction,
    GenerationItemResult,
    GenerationItemState,
    GenerationProblem,
    GenerationSelectionMode,
    GenerationSkippedItem,
)
from lib.video_runtime.decision import EffectiveDecisionTarget
from server.agent_runtime.event_log import EventLogStore
from server.agent_runtime.keyed_locks import KeyedLocks
from server.agent_runtime.session_store import SessionMetaStore
from server.agent_runtime.wakeup_delivery import (
    ENTRY_SUBTYPE_WAKEUP_TERMINAL_RESULT,
    WakeupDeliveryCoordinator,
    WakeupDeliveryEnvelope,
    WakeupDispatchOutcome,
    wakeup_client_key,
)
from server.services.media_evaluation import coordinator as post_generation
from server.services.media_evaluation.coordinator import PostGenerationCoordinator
from tests.fakes import bind_session_factory, use_project_manager
from tests.integration.server.agent_tool_support import session_mcp_client
from tests.integration.server.services.tasks.generation_tasks_support import seed_real_task_project


class _RecordingDispatcher:
    def __init__(
        self,
        *,
        outcome: WakeupDispatchOutcome = "acknowledged",
        error: Exception | None = None,
        on_dispatch: Any = None,
    ) -> None:
        self.envelopes: list[WakeupDeliveryEnvelope] = []
        self._outcome: WakeupDispatchOutcome = outcome
        self._error = error
        self._on_dispatch = on_dispatch

    async def dispatch_wakeup(self, envelope: WakeupDeliveryEnvelope) -> WakeupDispatchOutcome:
        self.envelopes.append(envelope)
        if self._on_dispatch is not None:
            await self._on_dispatch(envelope)
        if self._error is not None:
            raise self._error
        return self._outcome


async def _seed_session(meta_store: SessionMetaStore, session_id: str, project_name: str = "demo") -> None:
    await meta_store.create(project_name, session_id)


@pytest.mark.parametrize(
    ("operation", "task_type", "media_type", "unit_id", "task_result", "expected_kind"),
    [
        (
            "render_final_cut",
            "render_final_cut",
            "render",
            "tl-1.without_narration.burned_subtitles",
            {
                "file_path": "renders/ep1/final_cut.mp4",
                "final_cut": {
                    "timeline_id": "tl-1",
                    "revision": 2,
                    "version": 4,
                    "artifact_path": "renders/ep1/final_cut.mp4",
                },
            },
            "final_cut",
        ),
    ],
)
async def test_batch_terminal_wakeup_delivers_payload_isomorphic_to_batch_polling(
    db_factory,
    operation: str,
    task_type: str,
    media_type: str,
    unit_id: str,
    task_result: dict[str, Any],
    expected_kind: str,
) -> None:
    queue = GenerationQueue(session_factory=db_factory)
    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="worker", ttl_seconds=60)
    meta_store = SessionMetaStore(session_factory=db_factory)
    event_log_store = EventLogStore(session_factory=db_factory)
    locks = KeyedLocks()
    dispatcher = _RecordingDispatcher()
    await _seed_session(meta_store, "sess-1")

    coordinator = WakeupDeliveryCoordinator(
        queue=queue,
        meta_store=meta_store,
        session_locks=locks,
        event_log_store=event_log_store,
        dispatcher=dispatcher,
        session_factory=db_factory,
    )
    coordinator.attach()
    try:
        batch, enqueued, _failures = await submit_generation_batch(
            project_name="demo",
            operation=operation,
            requested=GenerationBatchRequestSnapshot(
                selection=GenerationSelectionMode.EXPLICIT,
                requested=[GenerationBatchRequestedItem(unit_id=unit_id)],
            ),
            blocked=[],
            specs=[TaskSpec(task_type=task_type, media_type=media_type, resource_id=unit_id, unit_id=unit_id)],
            source="session_mcp",
            origin_session_id="sess-1",
            origin_tool_call_id="call-1",
            queue=queue,
        )
        assert batch.submission_state == "submitted"
        assert batch.done is False
        await coordinator.drain()
        assert dispatcher.envelopes == []

        claimed = await queue.claim_next_task(media_type)
        assert claimed is not None
        assert claimed["task_id"] == enqueued[0].task_id
        assert await queue.mark_task_succeeded(claimed["task_id"], task_result) == 1
        await coordinator.drain()

        polled = await queue.get_generation_batch(project_name="demo", batch_id=batch.batch_id)
        assert polled.done is True
        assert polled.terminal_payload is not None
        assert polled.terminal_payload.kind == expected_kind

        assert len(dispatcher.envelopes) == 1
        delivered = dispatcher.envelopes[0]
        assert delivered.origin_session_id == "sess-1"
        assert delivered.tool_call_id == "call-1"
        assert delivered.batch_id == batch.batch_id
        assert delivered.terminal_payload == polled.terminal_payload.model_dump(mode="json")
        assert delivered.batch_read_model == polled.model_dump(mode="json")

        async with db_factory() as db:
            [record] = await WakeupDeliveryRepository(db).list_by_batch(batch.batch_id)
        assert record.status == "acknowledged"
        assert record.dispatch_attempt_count == 1
    finally:
        await coordinator.stop()


async def test_empty_and_all_blocked_batches_trigger_wakeup_only_after_submitted(db_factory) -> None:
    queue = GenerationQueue(session_factory=db_factory)
    meta_store = SessionMetaStore(session_factory=db_factory)
    event_log_store = EventLogStore(session_factory=db_factory)
    dispatcher = _RecordingDispatcher()
    await _seed_session(meta_store, "sess-empty")

    coordinator = WakeupDeliveryCoordinator(
        queue=queue,
        meta_store=meta_store,
        session_locks=KeyedLocks(),
        event_log_store=event_log_store,
        dispatcher=dispatcher,
        session_factory=db_factory,
    )
    coordinator.attach()
    try:
        empty_id = await queue.create_generation_batch(
            project_name="demo",
            operation="generate_storyboards",
            requested=GenerationBatchRequestSnapshot(
                selection=GenerationSelectionMode.MISSING_ONLY,
                requested=[],
                skipped=[GenerationSkippedItem(unit_id="E1S01")],
            ),
            blocked=[],
            source="session_mcp",
            origin_session_id="sess-empty",
            origin_tool_call_id="call-empty",
        )
        assert await coordinator.evaluate_batch(empty_id) == []
        assert dispatcher.envelopes == []

        await queue.mark_generation_batch_submitted(project_name="demo", batch_id=empty_id)
        await coordinator.drain()
        assert len(dispatcher.envelopes) == 1
        assert dispatcher.envelopes[0].batch_id == empty_id

        blocked_item = GenerationBatchBlockedItem(
            item=GenerationItemResult(
                unit_id="E1S02",
                state=GenerationItemState.BLOCKED,
                problem=GenerationProblem(
                    code="admission_blocked", detail="no prompt", action=GenerationAction.FIX_INPUT
                ),
            ),
            admission={},
        )
        blocked_id = await queue.create_generation_batch(
            project_name="demo",
            operation="generate_storyboards",
            requested=GenerationBatchRequestSnapshot(
                selection=GenerationSelectionMode.EXPLICIT,
                requested=[GenerationBatchRequestedItem(unit_id="E1S02")],
            ),
            blocked=[blocked_item],
            source="session_mcp",
            origin_session_id="sess-empty",
            origin_tool_call_id="call-blocked",
        )
        assert await coordinator.evaluate_batch(blocked_id) == []
        await queue.mark_generation_batch_submitted(project_name="demo", batch_id=blocked_id)
        await coordinator.drain()
        assert len(dispatcher.envelopes) == 2
        assert dispatcher.envelopes[1].batch_id == blocked_id
        assert dispatcher.envelopes[1].terminal_payload["generation_result"]["blocked"] == ["E1S02"]
    finally:
        await coordinator.stop()


async def test_startup_and_session_recovery_reconcile_unconsumed_terminal_batches(db_factory) -> None:
    queue = GenerationQueue(session_factory=db_factory)
    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="worker", ttl_seconds=60)
    meta_store = SessionMetaStore(session_factory=db_factory)
    event_log_store = EventLogStore(session_factory=db_factory)
    await _seed_session(meta_store, "sess-restart")
    await _seed_session(meta_store, "sess-recover")

    for sid in ("sess-restart", "sess-recover"):
        _batch, enqueued, _ = await submit_generation_batch(
            project_name="demo",
            operation="generate_storyboards",
            requested=GenerationBatchRequestSnapshot(
                selection=GenerationSelectionMode.EXPLICIT,
                requested=[GenerationBatchRequestedItem(unit_id=f"u-{sid}")],
            ),
            blocked=[],
            specs=[TaskSpec(task_type="storyboard", media_type="image", resource_id=f"u-{sid}", unit_id=f"u-{sid}")],
            source="session_mcp",
            origin_session_id=sid,
            origin_tool_call_id=f"call-{sid}",
            queue=queue,
        )
        claimed = await queue.claim_next_task("image")
        assert claimed is not None
        assert claimed["task_id"] == enqueued[0].task_id
        await queue.mark_task_succeeded(claimed["task_id"], {"file_path": f"storyboards/{sid}.png"})

    dispatcher = _RecordingDispatcher()
    coordinator = WakeupDeliveryCoordinator(
        queue=queue,
        meta_store=meta_store,
        session_locks=KeyedLocks(),
        event_log_store=event_log_store,
        dispatcher=dispatcher,
        session_factory=db_factory,
    )
    session_counts = await coordinator.reconcile_session("sess-recover")
    assert session_counts["acknowledged"] == 1
    assert [env.origin_session_id for env in dispatcher.envelopes] == ["sess-recover"]

    startup_counts = await coordinator.reconcile_on_startup()
    assert startup_counts["acknowledged"] == 1
    assert [env.origin_session_id for env in dispatcher.envelopes] == ["sess-recover", "sess-restart"]

    assert (await coordinator.reconcile_on_startup())["acknowledged"] == 0
    assert len(dispatcher.envelopes) == 2


async def test_startup_reconcile_isolates_one_failing_delivery_and_keeps_it_for_retry(db_engine, db_factory) -> None:
    """一条投递对账失败时，其余会话照常对账；失败的那条保持 pending，下次对账重试。"""
    queue = GenerationQueue(session_factory=db_factory)
    meta_store = SessionMetaStore(session_factory=db_factory)
    event_log_store = EventLogStore(session_factory=db_factory)
    for sid in ("sess-broken", "sess-healthy"):
        await _seed_session(meta_store, sid)
        batch_id = await queue.create_generation_batch(
            project_name="demo",
            operation="generate_storyboards",
            requested=GenerationBatchRequestSnapshot(selection=GenerationSelectionMode.MISSING_ONLY, requested=[]),
            blocked=[],
            source="session_mcp",
            origin_session_id=sid,
            origin_tool_call_id=f"call-{sid}",
        )
        await queue.mark_generation_batch_submitted(project_name="demo", batch_id=batch_id)

    broken_reads = {"enabled": True}

    def _fail_broken_session_read(conn, cursor, statement, parameters, context, executemany) -> None:
        params = parameters.values() if isinstance(parameters, dict) else parameters or ()
        if broken_reads["enabled"] and "agent_sessions" in statement and "sess-broken" in params:
            raise sa_exc.OperationalError(statement, parameters, sqlite3.OperationalError("database is locked"))

    sa_event.listen(db_engine.sync_engine, "before_cursor_execute", _fail_broken_session_read)
    dispatcher = _RecordingDispatcher()
    coordinator = WakeupDeliveryCoordinator(
        queue=queue,
        meta_store=meta_store,
        session_locks=KeyedLocks(),
        event_log_store=event_log_store,
        dispatcher=dispatcher,
        session_factory=db_factory,
    )

    counts = await coordinator.reconcile_on_startup()
    assert counts["failed"] == 1
    assert counts["acknowledged"] == 1
    assert [env.origin_session_id for env in dispatcher.envelopes] == ["sess-healthy"]

    broken_reads["enabled"] = False
    retry = await coordinator.reconcile_on_startup()
    assert retry["acknowledged"] == 1
    assert [env.origin_session_id for env in dispatcher.envelopes] == ["sess-healthy", "sess-broken"]


async def test_wakeup_delivery_serializes_with_shared_per_session_lock(db_factory) -> None:
    queue = GenerationQueue(session_factory=db_factory)
    meta_store = SessionMetaStore(session_factory=db_factory)
    event_log_store = EventLogStore(session_factory=db_factory)
    shared_locks = KeyedLocks()
    await _seed_session(meta_store, "sess-lock")

    timeline: list[str] = []
    wakeup_entered = asyncio.Event()
    release_wakeup = asyncio.Event()

    async def _slow_dispatch(_env: WakeupDeliveryEnvelope) -> None:
        timeline.append("wakeup:start")
        wakeup_entered.set()
        await release_wakeup.wait()
        timeline.append("wakeup:end")

    coordinator = WakeupDeliveryCoordinator(
        queue=queue,
        meta_store=meta_store,
        session_locks=shared_locks,
        event_log_store=event_log_store,
        dispatcher=_RecordingDispatcher(on_dispatch=_slow_dispatch),
        session_factory=db_factory,
    )

    batch_id = await queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=GenerationBatchRequestSnapshot(selection=GenerationSelectionMode.MISSING_ONLY, requested=[]),
        blocked=[],
        source="session_mcp",
        origin_session_id="sess-lock",
        origin_tool_call_id="call-lock",
    )
    await queue.mark_generation_batch_submitted(project_name="demo", batch_id=batch_id)

    wakeup_task = asyncio.create_task(coordinator.evaluate_batch(batch_id))
    await wakeup_entered.wait()

    async def _contending_operation(name: str) -> None:
        async with shared_locks.lock_for("sess-lock"):
            timeline.append(f"{name}:acquired")

    send_task = asyncio.create_task(_contending_operation("send"))
    rewrite_task = asyncio.create_task(_contending_operation("rewrite"))
    config_task = asyncio.create_task(_contending_operation("config_switch"))
    await asyncio.sleep(0.02)
    assert timeline == ["wakeup:start"]

    release_wakeup.set()
    await asyncio.gather(wakeup_task, send_task, rewrite_task, config_task)
    assert timeline[:2] == ["wakeup:start", "wakeup:end"]
    assert set(timeline[2:]) == {"send:acquired", "rewrite:acquired", "config_switch:acquired"}


async def test_deleted_and_superseded_sessions_are_silently_suppressed(db_factory) -> None:
    queue = GenerationQueue(session_factory=db_factory)
    meta_store = SessionMetaStore(session_factory=db_factory)
    event_log_store = EventLogStore(session_factory=db_factory)
    dispatcher = _RecordingDispatcher()
    await _seed_session(meta_store, "sess-deleted")
    await _seed_session(meta_store, "sess-old")
    await _seed_session(meta_store, "sess-new")

    deleted_batch = await queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=GenerationBatchRequestSnapshot(selection=GenerationSelectionMode.MISSING_ONLY, requested=[]),
        blocked=[],
        source="session_mcp",
        origin_session_id="sess-deleted",
    )
    superseded_batch = await queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=GenerationBatchRequestSnapshot(selection=GenerationSelectionMode.MISSING_ONLY, requested=[]),
        blocked=[],
        source="session_mcp",
        origin_session_id="sess-old",
    )
    await queue.mark_generation_batch_submitted(project_name="demo", batch_id=deleted_batch)
    await queue.mark_generation_batch_submitted(project_name="demo", batch_id=superseded_batch)

    await meta_store.delete("sess-deleted")
    assert await meta_store.mark_superseded("sess-old", "sess-new") is True

    coordinator = WakeupDeliveryCoordinator(
        queue=queue,
        meta_store=meta_store,
        session_locks=KeyedLocks(),
        event_log_store=event_log_store,
        dispatcher=dispatcher,
        session_factory=db_factory,
    )
    assert await coordinator.evaluate_batch(deleted_batch) == ["suppressed"]
    assert await coordinator.evaluate_batch(superseded_batch) == ["suppressed"]
    assert dispatcher.envelopes == []

    async with db_factory() as db:
        repo = WakeupDeliveryRepository(db)
        [del_rec] = await repo.list_by_batch(deleted_batch)
        [sup_rec] = await repo.list_by_batch(superseded_batch)
    assert (del_rec.status, del_rec.suppression_reason) == ("suppressed", "session_deleted")
    assert (sup_rec.status, sup_rec.suppression_reason) == ("suppressed", "session_superseded")


async def test_crash_after_dispatch_presents_terminal_result_and_never_replays_paid_tasks(db_factory) -> None:
    queue = GenerationQueue(session_factory=db_factory)
    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="worker", ttl_seconds=60)
    meta_store = SessionMetaStore(session_factory=db_factory)
    event_log_store = EventLogStore(session_factory=db_factory)
    await _seed_session(meta_store, "sess-crash")
    await _seed_session(meta_store, "sess-confirmed")

    batch, enqueued, _ = await submit_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=GenerationBatchRequestSnapshot(
            selection=GenerationSelectionMode.EXPLICIT,
            requested=[GenerationBatchRequestedItem(unit_id="E1S01")],
        ),
        blocked=[],
        specs=[TaskSpec(task_type="storyboard", media_type="image", resource_id="E1S01", unit_id="E1S01")],
        source="session_mcp",
        origin_session_id="sess-crash",
        origin_tool_call_id="call-paid",
        queue=queue,
    )
    claimed = await queue.claim_next_task("image")
    assert claimed is not None
    assert claimed["task_id"] == enqueued[0].task_id
    await queue.mark_task_succeeded(claimed["task_id"], {"file_path": "storyboards/E1S01.png"})

    crashing_dispatcher = _RecordingDispatcher(error=RuntimeError("engine socket dropped after send"))
    coordinator = WakeupDeliveryCoordinator(
        queue=queue,
        meta_store=meta_store,
        session_locks=KeyedLocks(),
        event_log_store=event_log_store,
        dispatcher=crashing_dispatcher,
        session_factory=db_factory,
    )
    assert await coordinator.evaluate_batch(batch.batch_id) == ["suppressed"]
    assert len(crashing_dispatcher.envelopes) == 1

    async with db_factory() as db:
        [rec] = await WakeupDeliveryRepository(db).list_by_batch(batch.batch_id)
    assert rec.status == "suppressed"
    assert rec.suppression_reason == "dispatch_unconfirmed_after_crash"
    assert rec.dispatch_attempt_count == 1
    assert len((await queue.list_tasks(project_name="demo"))["items"]) == 1

    entries = await event_log_store.list_after("sess-crash")
    assert len(entries) == 1
    assert entries[0]["subtype"] == ENTRY_SUBTYPE_WAKEUP_TERMINAL_RESULT
    assert entries[0]["batch_id"] == batch.batch_id
    assert entries[0]["terminal_payload"]["kind"] == "media_generation"

    stranded_batch_id = await queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=GenerationBatchRequestSnapshot(selection=GenerationSelectionMode.MISSING_ONLY, requested=[]),
        blocked=[],
        source="session_mcp",
        origin_session_id="sess-crash",
        origin_tool_call_id="call-stranded",
    )
    await queue.mark_generation_batch_submitted(project_name="demo", batch_id=stranded_batch_id)
    async with db_factory() as db:
        repo = WakeupDeliveryRepository(db)
        [stranded] = await repo.list_by_batch(stranded_batch_id)
        assert await repo.claim_for_dispatch(
            stranded.delivery_id,
            terminal_payload={"kind": "media_generation", "operation": "generate_storyboards", "ok": True},
        )

    confirmed_batch_id = await queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=GenerationBatchRequestSnapshot(selection=GenerationSelectionMode.MISSING_ONLY, requested=[]),
        blocked=[],
        source="session_mcp",
        origin_session_id="sess-confirmed",
        origin_tool_call_id="call-confirmed",
    )
    await queue.mark_generation_batch_submitted(project_name="demo", batch_id=confirmed_batch_id)
    async with db_factory() as db:
        repo = WakeupDeliveryRepository(db)
        [confirmed] = await repo.list_by_batch(confirmed_batch_id)
        assert await repo.claim_for_dispatch(
            confirmed.delivery_id,
            terminal_payload={"kind": "media_generation", "operation": "generate_storyboards", "ok": True},
        )
    await event_log_store.append(
        "sess-confirmed",
        [{"type": "user", "message": {"role": "user", "content": "already received"}}],
        client_key=wakeup_client_key(confirmed.delivery_id),
    )

    recovery_dispatcher = _RecordingDispatcher()
    recovery_coordinator = WakeupDeliveryCoordinator(
        queue=queue,
        meta_store=meta_store,
        session_locks=KeyedLocks(),
        event_log_store=event_log_store,
        dispatcher=recovery_dispatcher,
        session_factory=db_factory,
    )
    counts = await recovery_coordinator.reconcile_on_startup()
    assert counts["suppressed"] == 1
    assert counts["acknowledged"] == 1
    assert recovery_dispatcher.envelopes == []

    async with db_factory() as db:
        repo = WakeupDeliveryRepository(db)
        assert (await repo.get(stranded.delivery_id)).status == "suppressed"
        assert (await repo.get(confirmed.delivery_id)).status == "acknowledged"
    crash_entries = await event_log_store.list_after("sess-crash")
    assert any(e.get("batch_id") == stranded_batch_id for e in crash_entries)
    assert len((await queue.list_tasks(project_name="demo"))["items"]) == 1


async def test_burst_concurrent_completions_partial_failures_and_duplicate_notifications_coalesce_cleanly(
    file_db_factory,
) -> None:
    """Harsh-condition proof: rapid concurrent completions + mixed succeeded/failed/cancelled + duplicate triggers.

    Verifies:
    1. Lightweight SQL readiness check skips full ``get_generation_batch`` for intermediate non-ready tasks.
    2. Concurrent ``evaluate_batch`` and ``tasks_terminal`` bursts coalesce without dropping or double-delivering.
    3. Partial failures and cancellations settle into one exact terminal wakeup once the final task finishes.
    4. Duplicate terminal notifications after acknowledgement never re-dispatch.
    """
    queue = GenerationQueue(session_factory=file_db_factory)
    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="worker", ttl_seconds=60)
    meta_store = SessionMetaStore(session_factory=file_db_factory)
    event_log_store = EventLogStore(session_factory=file_db_factory)
    dispatcher = _RecordingDispatcher()
    await _seed_session(meta_store, "sess-burst")

    full_batch_loads = 0
    original_get_batch = queue.get_generation_batch

    async def _counting_get_batch(*args: Any, **kwargs: Any):
        nonlocal full_batch_loads
        full_batch_loads += 1
        return await original_get_batch(*args, **kwargs)

    queue.get_generation_batch = _counting_get_batch

    coordinator = WakeupDeliveryCoordinator(
        queue=queue,
        meta_store=meta_store,
        session_locks=KeyedLocks(),
        event_log_store=event_log_store,
        dispatcher=dispatcher,
        session_factory=file_db_factory,
    )
    coordinator.attach()
    try:
        total_tasks = 24
        specs = [
            TaskSpec(task_type="storyboard", media_type="image", resource_id=f"B{i:02d}", unit_id=f"B{i:02d}")
            for i in range(total_tasks)
        ]
        batch, enqueued, _ = await submit_generation_batch(
            project_name="demo",
            operation="generate_storyboards",
            requested=GenerationBatchRequestSnapshot(
                selection=GenerationSelectionMode.EXPLICIT,
                requested=[GenerationBatchRequestedItem(unit_id=f"B{i:02d}") for i in range(total_tasks)],
            ),
            blocked=[],
            specs=specs,
            source="session_mcp",
            origin_session_id="sess-burst",
            origin_tool_call_id="call-burst",
            queue=queue,
        )
        # submit_generation_batch calls get_generation_batch once; reset counter after submission
        await coordinator.drain()
        full_batch_loads = 0
        assert dispatcher.envelopes == []

        # Cancel 4 queued tasks, claim the remaining 20
        for item in enqueued[:4]:
            await queue.cancel_task(item.task_id)
        claimed_ids: list[str] = []
        for _ in range(total_tasks - 4):
            claimed = await queue.claim_next_task("image")
            assert claimed is not None
            claimed_ids.append(claimed["task_id"])

        # Complete first 19 concurrently (mix of succeeded and failed) while last task is still running
        async def _finish(idx: int, tid: str) -> None:
            if idx % 5 == 0:
                await queue.mark_task_failed(tid, "transient upstream error")
            else:
                await queue.mark_task_succeeded(tid, {"file_path": f"storyboards/{tid}.png"})

        await asyncio.gather(*(_finish(i, tid) for i, tid in enumerate(claimed_ids[:-1])))
        await coordinator.drain()
        assert dispatcher.envelopes == []
        # Readiness gate must have prevented full_batch_loads while the last task was still running!
        assert full_batch_loads == 0

        # Finish the final task and fire concurrent duplicate evaluate_batch + on_tasks_terminal calls
        await queue.mark_task_succeeded(claimed_ids[-1], {"file_path": "storyboards/last.png"})
        await asyncio.gather(
            coordinator.evaluate_batch(batch.batch_id),
            coordinator.evaluate_batch(batch.batch_id),
            coordinator.on_tasks_terminal(claimed_ids[-3:]),
            coordinator.drain(),
        )
        assert len(dispatcher.envelopes) == 1
        assert full_batch_loads == 1
        batch_read_model = dispatcher.envelopes[0].batch_read_model
        assert batch_read_model is not None
        delivered_counts = batch_read_model["counts"]
        assert delivered_counts["total"] == total_tasks
        assert delivered_counts["cancelled"] == 4
        assert delivered_counts["failed"] == 4
        assert delivered_counts["succeeded"] == 16

        # Duplicate notifications after acknowledgement must be no-ops
        assert await coordinator.evaluate_batch(batch.batch_id) == []
        assert await coordinator.on_tasks_terminal([claimed_ids[-1]]) == [batch.batch_id]
        assert len(dispatcher.envelopes) == 1
        assert full_batch_loads == 1
    finally:
        await coordinator.stop()


async def test_restart_recovery_delivers_batch_that_completed_while_coordinator_stopped(db_factory) -> None:
    """Tasks finishing while the coordinator is stopped are recovered cleanly once on startup."""
    queue = GenerationQueue(session_factory=db_factory)
    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="worker", ttl_seconds=60)
    meta_store = SessionMetaStore(session_factory=db_factory)
    event_log_store = EventLogStore(session_factory=db_factory)
    await _seed_session(meta_store, "sess-offline")

    first_dispatcher = _RecordingDispatcher()
    first_coord = WakeupDeliveryCoordinator(
        queue=queue,
        meta_store=meta_store,
        session_locks=KeyedLocks(),
        event_log_store=event_log_store,
        dispatcher=first_dispatcher,
        session_factory=db_factory,
    )
    first_coord.attach()
    batch, enqueued, _ = await submit_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=GenerationBatchRequestSnapshot(
            selection=GenerationSelectionMode.EXPLICIT,
            requested=[GenerationBatchRequestedItem(unit_id="OFF-1"), GenerationBatchRequestedItem(unit_id="OFF-2")],
        ),
        blocked=[],
        specs=[
            TaskSpec(task_type="storyboard", media_type="image", resource_id="OFF-1", unit_id="OFF-1"),
            TaskSpec(task_type="storyboard", media_type="image", resource_id="OFF-2", unit_id="OFF-2"),
        ],
        source="session_mcp",
        origin_session_id="sess-offline",
        origin_tool_call_id="call-offline",
        queue=queue,
    )
    # Task 1 completes before restart, Task 2 completes while coordinator is stopped
    c1 = await queue.claim_next_task("image")
    assert c1 is not None
    await queue.mark_task_succeeded(c1["task_id"], {"file_path": "storyboards/off1.png"})
    await first_coord.drain()
    assert first_dispatcher.envelopes == []
    await first_coord.stop()

    c2 = await queue.claim_next_task("image")
    assert c2 is not None
    await queue.mark_task_succeeded(c2["task_id"], {"file_path": "storyboards/off2.png"})

    second_dispatcher = _RecordingDispatcher()
    second_coord = WakeupDeliveryCoordinator(
        queue=queue,
        meta_store=meta_store,
        session_locks=KeyedLocks(),
        event_log_store=event_log_store,
        dispatcher=second_dispatcher,
        session_factory=db_factory,
    )
    counts = await second_coord.reconcile_on_startup()
    assert counts["acknowledged"] == 1
    assert len(second_dispatcher.envelopes) == 1
    assert second_dispatcher.envelopes[0].batch_id == batch.batch_id
    assert len(enqueued) == 2


async def test_concurrent_submission_flip_and_final_task_completion_never_drops_wakeup(file_db_factory) -> None:
    """Race proof: ``submission_state -> submitted`` concurrent with final task completion delivers exactly once."""
    queue = GenerationQueue(session_factory=file_db_factory)
    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="worker", ttl_seconds=60)
    meta_store = SessionMetaStore(session_factory=file_db_factory)
    event_log_store = EventLogStore(session_factory=file_db_factory)
    dispatcher = _RecordingDispatcher()
    await _seed_session(meta_store, "sess-race")

    coordinator = WakeupDeliveryCoordinator(
        queue=queue,
        meta_store=meta_store,
        session_locks=KeyedLocks(),
        event_log_store=event_log_store,
        dispatcher=dispatcher,
        session_factory=file_db_factory,
    )
    coordinator.attach()
    try:
        # Exercise both interleavings repeatedly:
        # (a) final task completes BEFORE mark_generation_batch_submitted flips state
        # (b) final task completes CONCURRENTLY with mark_generation_batch_submitted
        for idx in range(6):
            unit_ids = (f"R{idx}-A", f"R{idx}-B")
            batch_id = await queue.create_generation_batch(
                project_name="demo",
                operation="generate_storyboards",
                requested=GenerationBatchRequestSnapshot(
                    selection=GenerationSelectionMode.EXPLICIT,
                    requested=[GenerationBatchRequestedItem(unit_id=u) for u in unit_ids],
                ),
                blocked=[],
                source="session_mcp",
                origin_session_id="sess-race",
                origin_tool_call_id=f"call-race-{idx}",
                submission_state="submitting",
            )
            tids: list[str] = []
            for u in unit_ids:
                res = await queue.enqueue_task(
                    project_name="demo",
                    task_type="storyboard",
                    media_type="image",
                    resource_id=u,
                    batch_id=batch_id,
                    batch_unit_id=u,
                )
                tids.append(res["task_id"])
            claimed = [await queue.claim_next_task("image") for _ in unit_ids]
            assert all(c is not None for c in claimed)

            if idx % 2 == 0:
                # Tasks finish while still submitting, then submission_state flips to submitted
                await asyncio.gather(
                    *(queue.mark_task_succeeded(tid, {"file_path": f"storyboards/{tid}.png"}) for tid in tids)
                )
                await queue.mark_generation_batch_submitted(project_name="demo", batch_id=batch_id)
            else:
                # Both tasks finish concurrently with mark_generation_batch_submitted
                await asyncio.gather(
                    queue.mark_task_succeeded(tids[0], {"file_path": f"storyboards/{tids[0]}.png"}),
                    queue.mark_task_succeeded(tids[1], {"file_path": f"storyboards/{tids[1]}.png"}),
                    queue.mark_generation_batch_submitted(project_name="demo", batch_id=batch_id),
                )
            await coordinator.drain()

        assert len(dispatcher.envelopes) == 6
        assert len({env.batch_id for env in dispatcher.envelopes}) == 6
    finally:
        await coordinator.stop()


async def test_blocked_session_does_not_head_of_line_block_other_session_wakeup(file_db_factory) -> None:
    """A wakeup waiting on Session A's lock must not stall Session B's batch wakeup."""
    queue = GenerationQueue(session_factory=file_db_factory)
    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="worker", ttl_seconds=60)
    meta_store = SessionMetaStore(session_factory=file_db_factory)
    event_log_store = EventLogStore(session_factory=file_db_factory)
    shared_locks = KeyedLocks()
    await _seed_session(meta_store, "sess-blocked")
    await _seed_session(meta_store, "sess-fast")

    fast_delivered = asyncio.Event()

    async def _on_dispatch(env: WakeupDeliveryEnvelope) -> None:
        if env.origin_session_id == "sess-fast":
            fast_delivered.set()

    dispatcher = _RecordingDispatcher(on_dispatch=_on_dispatch)
    coordinator = WakeupDeliveryCoordinator(
        queue=queue,
        meta_store=meta_store,
        session_locks=shared_locks,
        event_log_store=event_log_store,
        dispatcher=dispatcher,
        session_factory=file_db_factory,
    )
    coordinator.attach()
    try:
        _b1, eq1, _ = await submit_generation_batch(
            project_name="demo",
            operation="generate_storyboards",
            requested=GenerationBatchRequestSnapshot(
                selection=GenerationSelectionMode.EXPLICIT,
                requested=[GenerationBatchRequestedItem(unit_id="HOL-1")],
            ),
            blocked=[],
            specs=[TaskSpec(task_type="storyboard", media_type="image", resource_id="HOL-1", unit_id="HOL-1")],
            source="session_mcp",
            origin_session_id="sess-blocked",
            origin_tool_call_id="call-hol-1",
            queue=queue,
        )
        _b2, eq2, _ = await submit_generation_batch(
            project_name="demo",
            operation="generate_storyboards",
            requested=GenerationBatchRequestSnapshot(
                selection=GenerationSelectionMode.EXPLICIT,
                requested=[GenerationBatchRequestedItem(unit_id="HOL-2")],
            ),
            blocked=[],
            specs=[TaskSpec(task_type="storyboard", media_type="image", resource_id="HOL-2", unit_id="HOL-2")],
            source="session_mcp",
            origin_session_id="sess-fast",
            origin_tool_call_id="call-hol-2",
            queue=queue,
        )
        c1 = await queue.claim_next_task("image")
        c2 = await queue.claim_next_task("image")
        assert c1 is not None
        assert c2 is not None

        # Hold sess-blocked's lock while both batches finish
        async with shared_locks.lock_for("sess-blocked"):
            await queue.mark_task_succeeded(eq1[0].task_id, {"file_path": "storyboards/hol1.png"})
            await queue.mark_task_succeeded(eq2[0].task_id, {"file_path": "storyboards/hol2.png"})
            await asyncio.wait_for(fast_delivered.wait(), timeout=2.0)
            assert [env.origin_session_id for env in dispatcher.envelopes] == ["sess-fast"]

        await coordinator.drain()
        assert {env.origin_session_id for env in dispatcher.envelopes} == {"sess-fast", "sess-blocked"}
    finally:
        await coordinator.stop()


async def test_submission_during_transient_evaluation_failure_keeps_wakeup(session_factory, monkeypatch) -> None:
    queue = GenerationQueue(session_factory=session_factory)
    meta = SessionMetaStore(session_factory=session_factory)
    await _seed_session(meta, "sess-retry")
    dispatcher = _RecordingDispatcher()
    coordinator = WakeupDeliveryCoordinator(
        queue=queue,
        meta_store=meta,
        session_locks=KeyedLocks(),
        event_log_store=EventLogStore(session_factory=session_factory),
        dispatcher=dispatcher,
    )
    batch_id = await queue.create_generation_batch(
        project_name="demo",
        operation="generate_storyboards",
        requested=GenerationBatchRequestSnapshot(selection=GenerationSelectionMode.MISSING_ONLY, requested=[]),
        blocked=[],
        source="session_mcp",
        origin_session_id="sess-retry",
        origin_tool_call_id="call-retry",
    )
    readiness = queue.get_generation_batch_wakeup_readiness

    async def submit_then_fail(**kwargs):
        monkeypatch.setattr(queue, "get_generation_batch_wakeup_readiness", readiness)
        await queue.mark_generation_batch_submitted(project_name="demo", batch_id=batch_id)
        raise TimeoutError("transient readiness failure")

    monkeypatch.setattr(queue, "get_generation_batch_wakeup_readiness", submit_then_fail)
    coordinator.attach()
    try:
        assert await coordinator.evaluate_batch(batch_id) == ["acknowledged"]
        await coordinator.drain()
        assert [env.batch_id for env in dispatcher.envelopes] == [batch_id]
    finally:
        await coordinator.stop()


async def test_transient_bulk_lookup_failure_retries_both_sessions(concurrent_session_factory, monkeypatch) -> None:
    queue = GenerationQueue(session_factory=concurrent_session_factory)
    meta = SessionMetaStore(session_factory=concurrent_session_factory)
    dispatcher = _RecordingDispatcher()
    coordinator = WakeupDeliveryCoordinator(
        queue=queue,
        meta_store=meta,
        session_locks=KeyedLocks(),
        event_log_store=EventLogStore(session_factory=concurrent_session_factory),
        dispatcher=dispatcher,
    )
    for sid in ("sess-a", "sess-b"):
        await _seed_session(meta, sid)
        await submit_generation_batch(
            project_name="demo",
            operation="generate_storyboards",
            requested=GenerationBatchRequestSnapshot(
                selection=GenerationSelectionMode.EXPLICIT, requested=[GenerationBatchRequestedItem(unit_id=sid)]
            ),
            blocked=[],
            specs=[TaskSpec(task_type="storyboard", media_type="image", resource_id=sid, unit_id=sid)],
            source="session_mcp",
            origin_session_id=sid,
            origin_tool_call_id=f"call-{sid}",
            queue=queue,
        )
    lookup = queue.list_batch_ids_for_tasks

    async def fail_once(task_ids):
        monkeypatch.setattr(queue, "list_batch_ids_for_tasks", lookup)
        raise TimeoutError("transient bulk lookup failure")

    monkeypatch.setattr(queue, "list_batch_ids_for_tasks", fail_once)
    coordinator.attach()
    try:
        await queue.cancel_all_queued("demo")
        await coordinator.drain()
        assert sorted(env.origin_session_id for env in dispatcher.envelopes) == ["sess-a", "sess-b"]
    finally:
        await coordinator.stop()


async def _completed_video_batch(projects, db_factory, count, session_id="eval"):
    queue = GenerationQueue(session_factory=db_factory, project_manager=projects)
    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="worker", ttl_seconds=60)
    meta_store = SessionMetaStore(session_factory=db_factory)
    await _seed_session(meta_store, session_id)
    dispatcher = _RecordingDispatcher()
    coordinator = WakeupDeliveryCoordinator(
        queue=queue,
        meta_store=meta_store,
        session_locks=KeyedLocks(),
        event_log_store=EventLogStore(session_factory=db_factory),
        dispatcher=dispatcher,
        projects=projects,
        session_factory=db_factory,
    )
    batch, _, _ = await submit_generation_batch(
        project_name="demo",
        operation="generate_videos",
        requested=GenerationBatchRequestSnapshot(
            selection=GenerationSelectionMode.EXPLICIT,
            requested=[
                GenerationBatchRequestedItem(
                    unit_id="E1S01", artifact_key=ArtifactKey.episode_video(1, "E1S01").encode()
                )
            ],
        ),
        blocked=[],
        specs=[
            TaskSpec(
                task_type="video", media_type="video", resource_id="E1S01", unit_id="E1S01", payload={"count": count}
            )
        ],
        source="session_mcp",
        origin_session_id=session_id,
        origin_tool_call_id="call",
        queue=queue,
    )
    task_ids = []
    for version in range(1, count + 1):
        task = await queue.claim_next_task("video")
        assert task is not None
        task_ids.append(task["task_id"])
        await queue.mark_task_succeeded(
            task["task_id"],
            {
                "version": version,
                "file_path": f"videos/v{version}.mp4",
                "resource_type": "videos",
                "resource_id": "E1S01",
            },
        )
    return coordinator, dispatcher, batch, task_ids


@pytest.mark.parametrize("count", [1, 2])
async def test_expired_wakeup_leaves_background_work_for_free_version_lookup(
    tmp_path, file_db_factory, monkeypatch, count
):
    projects, root = seed_real_task_project(tmp_path, seed_files=False)
    bind_session_factory(monkeypatch, file_db_factory)
    use_project_manager(monkeypatch, projects)
    versions = VersionManager(root)
    for version in range(1, count + 1):
        clip = root / "source.mp4"
        clip.write_bytes(str(version).encode())
        versions.add_version("videos", "E1S01", "prompt", clip)
    started = asyncio.Event()
    release = asyncio.Event()
    service = AsyncMock()
    service.current_target.return_value = EffectiveDecisionTarget("p", "m", "e", DecisionFacts(video_input=True))

    async def evaluate(*args, **kwargs):
        if count == 1:
            started.set()
            await release.wait()
        return MediaEvaluationRecord(
            verdict="trim_recoverable", score=4, confidence=0.95, tags=("tail_decay",), recommended_out_sec=3
        )

    async def pick(tasks):
        started.set()
        await release.wait()
        return False

    monkeypatch.setattr(post_generation, "evaluate_media", evaluate)
    monkeypatch.setattr(post_generation, "select_candidate", pick)
    post = PostGenerationCoordinator(service, file_db_factory)
    await post.start()
    try:
        coordinator, dispatcher, _, ids = await _completed_video_batch(projects, file_db_factory, count)
        coordinator.post_evaluation = post
        await asyncio.wait_for(started.wait(), 3)
        async with file_db_factory() as db:
            age = timedelta(seconds=7.8) if count == 1 else timedelta(minutes=5)
            await db.execute(update(Task).where(Task.task_id.in_(ids)).values(finished_at=utc_now() - age))
            await db.commit()
            first = await db.get(Task, ids[0])
            assert first
            group = first.candidate_group_id
        async with asyncio.timeout(2):
            await coordinator.reconcile_on_startup()
        [item] = dispatcher.envelopes[0].terminal_payload["generation_result"]["items"]
        assert item["evaluation_state"] == ("pending" if count == 1 else "recorded")
        assert "recommended_out_sec" not in item.get("evaluation", {})
        if count == 2:
            assert item["selection_state"] == "pending"
        else:
            assert "selection_state" not in item

        async with session_mcp_client(project_name="demo", data_root=projects.data_root) as session:

            async def current():
                result = await session.call_tool(
                    "list_resource_versions", {"resource_type": "video", "resource_id": "E1S01"}
                )
                assert not result.is_error, result.structured_content
                return next(v for v in result.structured_content["resource_versions"]["versions"] if v["is_current"])

            pending = await current()
            assert pending["evaluation_state"] == item["evaluation_state"]
            assert pending.get("selection_state") == item.get("selection_state")
            assert "recommended_out_sec" not in (pending.get("evaluation") or {})
            release.set()
            assert await post.wait_for_batch(
                "demo", ids, [group] if group else [], asyncio.get_running_loop().time() + 3
            )
            settled = await current()
            assert settled["evaluation_state"] == "recorded"
            assert settled["evaluation"]["recommended_out_sec"] == 3
            if count == 2:
                assert settled["selection_state"] == "unchanged"
            assert await asyncio.to_thread(versions.dismiss_evaluation, "videos", "E1S01", count)
            dismissed = (await current())["evaluation"]
            assert dismissed["dismissed"]
            assert "recommended_out_sec" not in dismissed
    finally:
        release.set()
        await post.stop()


@pytest.mark.parametrize("count", [1, 2])
async def test_wakeup_waits_for_new_batch_and_reports_terminal_states(tmp_path, file_db_factory, count, monkeypatch):
    projects, _ = seed_real_task_project(tmp_path, seed_files=False)
    use_project_manager(monkeypatch, projects)
    release = asyncio.Event()

    async def target():
        await release.wait()
        return

    service = AsyncMock()
    service.current_target.side_effect = target
    post = PostGenerationCoordinator(service, file_db_factory)
    await post.start()
    try:
        coordinator, dispatcher, batch, ids = await _completed_video_batch(projects, file_db_factory, count)
        coordinator.post_evaluation = post
        if count == 2:
            async with file_db_factory() as db:
                await db.execute(
                    update(Task).where(Task.task_id == ids[0]).values(finished_at=utc_now() - timedelta(minutes=5))
                )
                await db.commit()
        delivery = asyncio.create_task(coordinator.evaluate_batch(batch.batch_id))
        done, _ = await asyncio.wait({delivery}, timeout=0.15)
        release.set()
        assert await asyncio.wait_for(delivery, 3) == ["acknowledged"]
        assert not done
        [item] = dispatcher.envelopes[0].terminal_payload["generation_result"]["items"]
        assert item["evaluation_state"] == "skipped"
        if count == 2:
            assert item["selection_state"] == "unchanged"
    finally:
        release.set()
        await post.stop()


@pytest.mark.parametrize("dismissed", [False, True])
@pytest.mark.parametrize(("count", "current", "expected"), [(1, 2, 1), (2, 2, 2), (2, 3, 1)])
async def test_wakeup_reports_the_current_successful_candidate_or_the_batch_result(
    tmp_path, db_factory, count, current, expected, dismissed, monkeypatch
):
    def compare(self, key, *, artifact_path):
        assert key == ArtifactKey.episode_video(1, "E1S01")
        status = ArtifactStatus.CURRENT if artifact_path == "videos/v2.mp4" else ArtifactStatus.MISSING
        if artifact_path == snapshot:
            status = ArtifactStatus.STALE
        return ArtifactComparison(status=status, artifact_path=artifact_path)

    monkeypatch.setattr(ArtifactCurrencyResolver, "compare", compare)
    projects, root = seed_real_task_project(tmp_path, seed_files=False)
    versions = VersionManager(root)
    clip = root / "source.mp4"
    for number in range(1, current + 1):
        clip.write_bytes(str(number).encode())
        assert versions.add_version("videos", "E1S01", str(number), clip) == number
    record = MediaEvaluationRecord(
        verdict="trim_recoverable",
        score=4,
        confidence=0.97,
        tags=("tail_decay",),
        recommended_out_sec=4.0,
        auto_selected=True,
        dismissed=dismissed,
    )
    snapshot = next(
        row["file"] for row in versions.get_versions("videos", "E1S01")["versions"] if row["version"] == expected
    )
    assert versions.set_evaluation("videos", "E1S01", expected, record)
    coordinator, dispatcher, batch, task_ids = await _completed_video_batch(projects, db_factory, count)
    async with db_factory() as db:
        await db.execute(update(Task).where(Task.task_id.in_(task_ids)).values(eval_state="recorded"))
        if count == 2:
            await db.execute(update(Task).where(Task.task_id == task_ids[0]).values(pick_state="selected"))
        await db.commit()
    await coordinator.reconcile_on_startup()
    [envelope] = dispatcher.envelopes
    assert "[Async Generation Batch Completed]" in envelope.summary_text
    [item] = envelope.terminal_payload["generation_result"]["items"]
    assert item["evaluation_state"] == "recorded"
    assert item.get("selection_state") == ("selected" if count == 2 else None)
    assert item["version"] == expected
    assert item["task_id"] == task_ids[expected - 1]
    if expected == current:
        assert item["artifact_path"] == f"videos/v{expected}.mp4"
        assert item["artifact_status"] == "current"
    else:
        assert item["artifact_path"] == snapshot
        assert await asyncio.to_thread((root / item["artifact_path"]).read_bytes) == str(expected).encode()
        assert item["artifact_status"] == "stale"
    assert item["evaluation"] == {
        "version": expected,
        "verdict": "trim_recoverable",
        "score": 4,
        "tags": ["tail_decay"],
        **({"dismissed": True} if dismissed else {"recommended_out_sec": 4.0}),
        "auto_selected": True,
    }
    async with db_factory() as db:
        [delivery] = await WakeupDeliveryRepository(db).list_by_batch(batch.batch_id)
    assert delivery.terminal_payload == envelope.terminal_payload
