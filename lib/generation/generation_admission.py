"""Cross-process admission guard for generation and media selection."""

import asyncio
from collections.abc import AsyncGenerator, Collection, Generator
from contextlib import asynccontextmanager, contextmanager, suppress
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
async def generation_admission_locks(
    *,
    project_name: str,
    resource_ids: Collection[str],
) -> AsyncGenerator[None]:
    """Acquire non-blocking cross-process admission locks for a chunk of resources in sorted order.

    Opens all lock files in a single worker-thread call and acquires them in deterministic sorted
    order; if any lock is contended, all acquired locks are released before retrying so partial
    holds can never deadlock concurrent lockers.
    """

    unique_ids = sorted(set(resource_ids))
    if not unique_ids:
        yield
        return
    if len(unique_ids) == 1:
        async with admission_file_lock(project_name, unique_ids[0]):
            yield
        return

    handles: list[BinaryIO] = []

    def _open_all() -> list[BinaryIO]:
        root = DataRootLayout.current().generation_admission_locks_dir
        root.mkdir(parents=True, exist_ok=True)
        opened: list[BinaryIO] = []
        try:
            for rid in unique_ids:
                digest = canonical_json_digest([project_name, rid])
                handle = (root / f"{digest}.lock").open("a+b")
                opened.append(handle)
                handles.append(handle)
            return opened
        except BaseException:
            for handle in opened:
                handle.close()
            handles.clear()
            raise

    def _close_all(to_unlock: list[BinaryIO], to_close: list[BinaryIO]) -> None:
        try:
            for handle in reversed(to_unlock):
                with suppress(Exception):
                    portalocker.unlock(handle)
        finally:
            for handle in to_close:
                with suppress(Exception):
                    handle.close()

    try:
        opened = await run_sync_transaction(_open_all)
    except BaseException:
        for opened_handle in handles:
            opened_handle.close()
        raise

    acquired: list[BinaryIO] = []
    try:
        while True:
            try:
                for handle in opened:
                    portalocker.lock(handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
                    acquired.append(handle)
                break
            except portalocker.AlreadyLocked:
                for handle in reversed(acquired):
                    portalocker.unlock(handle)
                acquired.clear()
                await asyncio.sleep(_POLL_SECONDS)
        yield
    finally:
        await run_noninterruptible_sync(_close_all, list(acquired), opened)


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


__all__ = ["generation_admission_lock", "generation_admission_lock_sync", "generation_admission_locks"]
