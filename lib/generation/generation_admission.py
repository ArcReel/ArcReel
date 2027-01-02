"""Cross-process admission guard for generation and media selection."""

import asyncio
from collections.abc import AsyncGenerator, Generator, Sequence
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import BinaryIO

import portalocker

from lib.infra.async_thread import run_noninterruptible_sync, run_sync_transaction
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


def _release_lock_handles(handles: Sequence[BinaryIO]) -> None:
    for handle in reversed(handles):
        try:
            portalocker.unlock(handle)
        finally:
            handle.close()


def _try_acquire_batch_locks(project_name: str, sorted_ids: tuple[str, ...]) -> list[BinaryIO] | None:
    root = DataRootLayout.current().generation_admission_locks_dir
    root.mkdir(parents=True, exist_ok=True)
    acquired: list[BinaryIO] = []
    try:
        for resource_id in sorted_ids:
            digest = canonical_json_digest([project_name, resource_id])
            handle = (root / f"{digest}.lock").open("a+b")
            try:
                portalocker.lock(handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
            except portalocker.AlreadyLocked:
                handle.close()
                _release_lock_handles(acquired)
                return None
            except BaseException:
                handle.close()
                raise
            acquired.append(handle)
    except BaseException:
        _release_lock_handles(acquired)
        raise
    return acquired


@asynccontextmanager
async def generation_admission_locks_batch(
    *,
    project_name: str,
    resource_ids: Sequence[str],
) -> AsyncGenerator[None]:
    """Acquire non-blocking admission guards for a bounded unit batch in canonical sorted order.

    Acquiring all locks in sorted order avoids deadlocks across overlapping batches,
    and retrying via async sleep keeps the event loop responsive and cancellation-safe.
    """

    sorted_ids = tuple(sorted(set(resource_ids)))
    if not sorted_ids:
        yield
        return
    handles: list[BinaryIO] | None = None
    try:
        while handles is None:
            handles = await run_sync_transaction(_try_acquire_batch_locks, project_name, sorted_ids)
            if handles is None:
                await asyncio.sleep(_POLL_SECONDS)
        yield
    finally:
        if handles is not None:
            await run_noninterruptible_sync(_release_lock_handles, handles)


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


__all__ = ["generation_admission_lock", "generation_admission_lock_sync", "generation_admission_locks_batch"]
