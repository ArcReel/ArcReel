"""Shared subprocess lifecycle and JSON-line transport base for AgentEngineDriver handles."""

import asyncio
import contextlib
import json
import logging
import shutil
from collections.abc import AsyncIterator, Callable, Coroutine, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar

from lib.agent.cli_lifecycle import CliLease
from lib.infra.async_thread import run_noninterruptible_async
from lib.infra.logging_utils import redact_diagnostic_text
from server.agent_runtime.cli_manager import CliLifecycleManager
from server.agent_runtime.driver import (
    EngineError,
    EngineInputNotSentError,
    EngineSessionHandle,
    EngineSessionSpec,
)

logger = logging.getLogger(__name__)


async def iter_json_object_lines(
    stream: asyncio.StreamReader, *, logger: logging.Logger, label: str
) -> AsyncIterator[dict[str, Any]]:
    """Yield JSON object frames, skipping CLI chatter and malformed JSON lines."""
    while True:
        raw = await stream.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").strip()
        if not line or not line.startswith("{"):
            continue
        try:
            frame = json.loads(line)
        except json.JSONDecodeError:
            logger.warning("Skipping invalid JSON line from %s", label)
            continue
        if isinstance(frame, dict):
            yield frame


async def terminate_subprocess(proc: asyncio.subprocess.Process, *, grace_seconds: float = 2.0) -> None:
    """Terminate a child process gracefully, escalating to SIGKILL on timeout."""
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.terminate()
    try:
        async with asyncio.timeout(grace_seconds):
            await proc.wait()
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.kill()
        with contextlib.suppress(ProcessLookupError, OSError):
            await proc.wait()


def close_subprocess_stdin(proc: asyncio.subprocess.Process) -> None:
    """Close a subprocess stdin pipe if it is still open."""
    if proc.stdin is not None and not proc.stdin.is_closing():
        with contextlib.suppress(OSError, RuntimeError):
            proc.stdin.close()


async def shutdown_subprocess(
    proc: asyncio.subprocess.Process | None,
    *,
    close_stdin_wait: float | None = None,
    terminate_grace: float = 2.0,
) -> None:
    """Close stdin, optionally wait for clean exit, then terminate/kill if still alive."""
    if proc is None:
        return
    close_subprocess_stdin(proc)
    if close_stdin_wait is not None:
        try:
            async with asyncio.timeout(close_stdin_wait):
                await proc.wait()
            return
        except TimeoutError:
            pass
    await terminate_subprocess(proc, grace_seconds=terminate_grace)


async def cancel_and_drain_tasks(tasks: Iterable[asyncio.Task[Any] | None]) -> None:
    """Cancel pending background tasks, await completion, and retrieve exceptions from already-done tasks."""
    active: list[asyncio.Task[Any]] = []
    for task in tasks:
        if task is None:
            continue
        if task.done():
            if not task.cancelled():
                exc = task.exception()
                if exc is not None:
                    logger.debug("drained failed background task %s: %s", task.get_name(), exc)
            continue
        task.cancel()
        active.append(task)
    if active:
        await asyncio.gather(*active, return_exceptions=True)


def fail_pending_futures(pending: Mapping[Any, asyncio.Future[Any]], exc: BaseException) -> None:
    """Fail every unresolved future in a pending RPC/control map."""
    for fut in list(pending.values()):
        if not fut.done():
            fut.set_exception(exc)


async def probe_cli_version(
    cli_path: str,
    env: Mapping[str, str],
    *,
    args: Sequence[str] = ("--version",),
    timeout_seconds: float = 10.0,
) -> str | None:
    """Run ``<cli_path> --version`` and return the first non-empty output line."""
    try:
        proc = await asyncio.create_subprocess_exec(
            cli_path,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=dict(env),
        )
    except OSError:
        return None
    try:
        async with asyncio.timeout(timeout_seconds):
            out, err = await proc.communicate()
    except TimeoutError:
        await run_noninterruptible_async(terminate_subprocess(proc))
        return None
    except BaseException:
        await run_noninterruptible_async(terminate_subprocess(proc))
        raise
    if proc.returncode != 0:
        return None
    text = (out or err).decode("utf-8", errors="replace").strip()
    return text.splitlines()[0].strip() if text else None


class SubprocessSessionHandleBase(EngineSessionHandle):
    """Common JSON-line subprocess transport and shutdown helpers for CLI-backed session handles."""

    engine_label: ClassVar[str] = "Agent"
    stderr_log_prefix: ClassVar[str] = "agent"

    _spec: EngineSessionSpec
    _cli_manager: CliLifecycleManager
    _cli_lease: CliLease | None
    _process: asyncio.subprocess.Process | None
    _stdout_task: asyncio.Task[None] | None
    _stderr_task: asyncio.Task[None] | None
    _write_lock: asyncio.Lock
    _event_queue: asyncio.Queue[dict[str, Any] | BaseException | None]
    _closed: bool
    _temp_dir: Path | None
    _close_task: asyncio.Task[None] | None

    @staticmethod
    def _consume_close_task_exception(task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.debug("background session teardown raised: %s", exc)

    async def _run_close_once(self, close_impl: Callable[[], Coroutine[Any, Any, None]]) -> None:
        """Run teardown once in a shielded task so caller cancellation never strands leases, temp dirs, or sentinels."""
        task = getattr(self, "_close_task", None)
        if task is None:
            self._closed = True
            task = asyncio.create_task(close_impl())
            task.add_done_callback(self._consume_close_task_exception)
            self._close_task = task
        await asyncio.shield(task)

    async def _write_json_line(self, payload: Mapping[str, Any]) -> None:
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            proc = self._process
            if proc is None or proc.stdin is None or proc.stdin.is_closing() or proc.returncode is not None:
                raise EngineInputNotSentError(f"{self.engine_label} CLI stdin is closed")
            try:
                proc.stdin.write(data)
            except (BrokenPipeError, ConnectionResetError) as exc:
                raise EngineInputNotSentError(f"{self.engine_label} CLI stdin rejected input") from exc
            await proc.stdin.drain()

    async def _read_stderr(self) -> None:
        proc = self._process
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                raw = await proc.stderr.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line:
                    continue
                if self._spec.on_stderr is not None:
                    self._spec.on_stderr(line)
                else:
                    logger.debug("%s stderr: %s", self.stderr_log_prefix, redact_diagnostic_text(line))
        except asyncio.CancelledError:
            raise
        except OSError, ValueError:
            logger.debug("%s stderr reader exited", self.stderr_log_prefix, exc_info=True)

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        while True:
            item = await self._event_queue.get()
            if item is None:
                return
            if isinstance(item, BaseException):
                raise item
            yield item

    async def _interrupt_best_effort(self, *, timeout_seconds: float = 3.0) -> None:
        try:
            async with asyncio.timeout(timeout_seconds):
                await self.interrupt()
        except EngineError, OSError, TimeoutError, RuntimeError, ValueError:
            logger.debug("%s interrupt during close failed", self.stderr_log_prefix, exc_info=True)

    def _cleanup_temp_dir(self) -> None:
        if self._temp_dir is not None:
            temp_dir, self._temp_dir = self._temp_dir, None
            shutil.rmtree(temp_dir, ignore_errors=True)  # hard-delete: temp -- 清理会话临时目录

    async def _release_cli_lease(self) -> None:
        if self._cli_lease is not None:
            lease = self._cli_lease
            self._cli_lease = None
            await self._cli_manager.release_lease(lease)


__all__ = [
    "SubprocessSessionHandleBase",
    "cancel_and_drain_tasks",
    "close_subprocess_stdin",
    "fail_pending_futures",
    "probe_cli_version",
    "shutdown_subprocess",
    "terminate_subprocess",
]
