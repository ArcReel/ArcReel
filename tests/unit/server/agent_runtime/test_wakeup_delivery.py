import asyncio
from unittest.mock import AsyncMock

from lib.generation.generation_queue import GenerationQueue
from server.agent_runtime.event_log import EventLogStore
from server.agent_runtime.keyed_locks import KeyedLocks
from server.agent_runtime.session_store import SessionMetaStore
from server.agent_runtime.wakeup_delivery import WakeupDeliveryCoordinator


async def test_drain_returns_when_task_finished_before_its_cleanup_callback(monkeypatch):
    coordinator = WakeupDeliveryCoordinator(
        queue=GenerationQueue(),
        meta_store=SessionMetaStore(),
        session_locks=KeyedLocks(),
        event_log_store=EventLogStore(),
        dispatcher=AsyncMock(),
    )
    finished = asyncio.Event()

    async def reconcile(session_id):
        finished.set()
        return {}

    monkeypatch.setattr(coordinator, "reconcile_session", reconcile)
    coordinator.schedule_session_reconcile("session")
    # set 先唤醒当前协程，任务完成后的清理回调排在后面。
    await finished.wait()
    await coordinator.drain()
