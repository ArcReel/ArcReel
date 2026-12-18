"""User-specific refresh hints. Slow listeners keep the latest bounded window."""

import asyncio
from contextlib import contextmanager, suppress
from threading import Lock
from typing import Any

_lock = Lock()
_listeners: dict[str, dict[asyncio.Queue, asyncio.AbstractEventLoop]] = {}


@contextmanager
def subscribe_user_events(user_id: str):
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
    with _lock:
        _listeners.setdefault(user_id, {})[queue] = asyncio.get_running_loop()
    try:
        yield queue
    finally:
        with _lock:
            del _listeners[user_id][queue]
            if not _listeners[user_id]:
                del _listeners[user_id]


def _deliver(queue: asyncio.Queue, change: dict[str, Any]) -> None:
    if queue.full():
        queue.get_nowait()
    queue.put_nowait(change)


def emit_user_event(user_id: str, change: dict[str, Any]) -> None:
    with _lock:
        targets = list(_listeners.get(user_id, {}).items())
    for queue, loop in targets:
        with suppress(RuntimeError):
            loop.call_soon_threadsafe(_deliver, queue, change)
