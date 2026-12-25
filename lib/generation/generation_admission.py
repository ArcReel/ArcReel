"""Cross-process admission guard for generation and media selection."""

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Generator, Sequence
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import BinaryIO

import portalocker

from lib.infra.async_thread import run_sync_transaction
from lib.infra.content_digest import canonical_json_digest
from lib.infra.data_root_layout import DataRootLayout

_POLL_SECONDS = 0.05


def _lock_path(*key: str) -> Path:
    digest = canonical_json_digest(list(key))
    root = DataRootLayout.current().generation_admission_locks_dir
    root.mkdir(parents=True, exist_ok=True)
    return root / f"{digest}.lock"


@asynccontextmanager
async def generation_admission_lock(
    *,
    project_name: str,
    resource_id: str,
) -> AsyncGenerator[None]:
    """Serialize task admission with guarded media selection for one unit.

    Non-blocking lock attempts keep the event loop responsive and cancellation
    safe: no background thread can acquire the lock after the awaiting task has
    already exited.
    """

    async with admission_file_lock(project_name, resource_id):
        yield


@asynccontextmanager
async def admission_file_lock(*key: str) -> AsyncGenerator[None]:
    handles: list[BinaryIO] = []

    def _open_lock_file() -> BinaryIO:
        handle = _lock_path(*key).open("a+b")
        handles.append(handle)
        return handle

    try:
        handle = await run_sync_transaction(_open_lock_file)
    except BaseException:
        for opened in handles:
            opened.close()
        raise
    acquired = False
    try:
        while not acquired:
            try:
                portalocker.lock(handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
                acquired = True
            except portalocker.AlreadyLocked:
                await asyncio.sleep(_POLL_SECONDS)
        yield
    finally:
        try:
            if acquired:
                portalocker.unlock(handle)
        finally:
            handle.close()


@asynccontextmanager
async def admission_file_locks(keys: Sequence[tuple[str, ...]]) -> AsyncGenerator[None]:
    """Acquire multiple admission file locks in deterministic sorted order.

    Uses try-lock-all-or-release-and-retry so no partial lock subset is ever held
    while sleeping on contention, preventing both cross-lock deadlocks and
    starvation of concurrent single-resource callers.
    """
    unique_keys = sorted(set(keys))
    if not unique_keys:
        yield
        return

    opened_handles: list[BinaryIO] = []

    def _open_all() -> list[BinaryIO]:
        opened_handles.extend(_lock_path(*key).open("a+b") for key in unique_keys)
        return opened_handles

    try:
        handles = await run_sync_transaction(_open_all)
    except BaseException:
        for handle in opened_handles:
            with contextlib.suppress(Exception):
                handle.close()
        raise

    acquired: list[BinaryIO] = []
    try:
        while True:
            contested = False
            for handle in handles:
                try:
                    portalocker.lock(handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
                    acquired.append(handle)
                except portalocker.AlreadyLocked:
                    contested = True
                    break
            if not contested:
                break
            for handle in reversed(acquired):
                with contextlib.suppress(Exception):
                    portalocker.unlock(handle)
            acquired.clear()
            await asyncio.sleep(_POLL_SECONDS)
        yield
    finally:
        for handle in reversed(acquired):
            with contextlib.suppress(Exception):
                portalocker.unlock(handle)
        for handle in handles:
            with contextlib.suppress(Exception):
                handle.close()


@contextmanager
def generation_admission_lock_sync(
    *,
    project_name: str,
    resource_id: str,
    blocking: bool = True,
) -> Generator[None]:
    """Synchronous guard; non-blocking callers receive ``AlreadyLocked`` on contention."""

    path = _lock_path(project_name, resource_id)
    handle = path.open("a+b")
    acquired = False
    try:
        portalocker.lock(handle, portalocker.LOCK_EX if blocking else portalocker.LOCK_EX | portalocker.LOCK_NB)
        acquired = True
        yield
    finally:
        try:
            if acquired:
                portalocker.unlock(handle)
        finally:
            handle.close()


__all__ = ["admission_file_lock", "admission_file_locks", "generation_admission_lock", "generation_admission_lock_sync"]
