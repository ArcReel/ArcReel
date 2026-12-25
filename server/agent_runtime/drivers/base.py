"""Shared subprocess lifecycle and JSON-line transport base for AgentEngineDriver handles."""

import asyncio
import contextlib
import json
import logging
import os
import platform
import shutil
import subprocess
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Coroutine, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Literal

from arcreel_catalog_core import ReasoningEffort
from lib.agent.cli_lifecycle import windows_npm_command
from lib.infra.async_thread import run_noninterruptible_async, settle_transaction
from lib.infra.logging_utils import redact_diagnostic_text
from server.agent_runtime.driver import (
    EngineCLINotFoundError,
    EngineConnectionError,
    EngineError,
    EngineInputNotSentError,
    EngineSessionHandle,
    EngineSessionSpec,
    OAuthInteraction,
    OAuthLoginStart,
)
from server.agent_runtime.process_registry import register_process, terminate_group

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


_leases: dict[asyncio.subprocess.Process, Path | None] = {}


async def spawn_cli(
    *args: str, engine: str, spec: EngineSessionSpec | None = None, **kwargs: Any
) -> asyncio.subprocess.Process:
    if platform.system() == "Windows" and args[0].lower().endswith((".cmd", ".bat")):
        search_path = (kwargs.get("env") or os.environ).get("PATH")
        command = await asyncio.to_thread(windows_npm_command, Path(args[0]), search_path)
        if not command:
            raise FileNotFoundError(f"Cannot resolve npm shim or node.exe for {args[0]!r}")
        args = (*command, *args[1:])
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = await asyncio.create_subprocess_exec(*args, **kwargs)
    if getattr(proc, "pid", None) is None:
        return proc

    async def register() -> None:
        _leases[proc] = await asyncio.to_thread(
            register_process, proc.pid, spec.data_root if spec else None, spec.session_id if spec else "probe", engine
        )

    _leases[proc] = None
    try:
        await settle_transaction(register())
    except BaseException:
        await run_noninterruptible_async(terminate_subprocess(proc))
        raise
    return proc


async def terminate_subprocess(proc: asyncio.subprocess.Process, *, grace_seconds: float = 2.0) -> None:
    """Terminate a child process gracefully, escalating to SIGKILL on timeout."""
    if proc in _leases:
        await asyncio.to_thread(terminate_group, proc.pid, grace_seconds)
        await proc.wait()
        lease = _leases.pop(proc, None)
        if lease is not None:
            await asyncio.to_thread(lease.unlink, missing_ok=True)
        return
    if proc.returncode is not None:
        return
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
    if os.name == "nt" and proc in _leases:
        await terminate_subprocess(proc, grace_seconds=terminate_grace)
        return
    close_subprocess_stdin(proc)
    if close_stdin_wait is not None:
        try:
            async with asyncio.timeout(close_stdin_wait):
                await proc.wait()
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
    engine: str | None = None,
) -> str | None:
    """Run ``<cli_path> --version`` and return the first non-empty output line."""
    try:
        proc = await spawn_cli(
            cli_path,
            *args,
            engine=engine or Path(cli_path).name,
            stdin=asyncio.subprocess.DEVNULL,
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
        return None
    finally:
        await run_noninterruptible_async(terminate_subprocess(proc))
    if proc.returncode != 0:
        return None
    text = (out or err).decode("utf-8", errors="replace").strip()
    return text.splitlines()[0].strip() if text else None


CLI_STDOUT_BUFFER_LIMIT = 32 * 1024 * 1024


@dataclass
class OAuthLoginProcess:
    login_id: str
    mode: Literal["browser", "remote_callback"]
    cli_path: str
    state_dir: str | None
    process: asyncio.subprocess.Process | None = None
    status: Literal["pending", "verifying", "completed", "failed"] = "pending"
    interaction_kind: Literal["device_code", "paste_code", "paste_callback_url", "browser_only"] | None = None
    status_message: str | None = None
    authorize_url: str | None = None
    error: str | None = None
    account_ref: str | None = None
    account_label: str | None = None
    plan_tier: str | None = None
    reader_task: asyncio.Task[None] | None = None
    user_code: str | None = None


class OAuthDriverBase[LoginT: OAuthLoginProcess](ABC):
    """Shared login state, timeout handling and process cleanup for CLI drivers."""

    _oauth_logins: dict[str, LoginT]
    _oauth_timeout: float
    _oauth_retention: float

    @property
    @abstractmethod
    def engine_kind(self) -> str: ...

    @contextlib.asynccontextmanager
    async def _monitor_login(self, state: LoginT, ready: asyncio.Event) -> AsyncGenerator[None]:
        proc = state.process
        assert proc is not None
        try:
            async with asyncio.timeout(self._oauth_timeout):
                yield
        except TimeoutError:
            state.status = "failed"
            state.error = "OAuth login expired"
        except Exception as exc:
            state.status = "failed"
            state.error = redact_diagnostic_text(exc)
        finally:
            await terminate_subprocess(proc)
            state.process = None
            ready.set()
            asyncio.get_running_loop().call_later(self._oauth_retention, self._oauth_logins.pop, state.login_id, None)

    async def poll_oauth_login(self, login_id: str) -> OAuthLoginStart:
        state = self._oauth_logins.get(login_id)
        if state is None:
            raise KeyError(f"oauth login session not found: {login_id}")
        return self._to_oauth_response(state)

    def _to_oauth_response(self, state: LoginT) -> OAuthLoginStart:
        return OAuthLoginStart(
            login_id=state.login_id,
            engine_kind=self.engine_kind,
            mode=state.mode,
            status=state.status,
            status_message=state.status_message if state.status in ("pending", "verifying") else None,
            interaction=OAuthInteraction(
                kind=state.interaction_kind, authorize_url=state.authorize_url, user_code=state.user_code
            )
            if state.interaction_kind is not None
            else None,
            authorize_url=state.authorize_url,
            user_code=state.user_code,
            account_ref=state.account_ref,
            account_label=state.account_label,
            plan_tier=state.plan_tier,
            error=state.error,
        )


class SubprocessSessionHandleBase(EngineSessionHandle):
    """Common JSON-line subprocess transport and shutdown helpers for CLI-backed session handles."""

    engine_label: ClassVar[str] = "Agent"
    stderr_log_prefix: ClassVar[str] = "agent"

    _spec: EngineSessionSpec
    _process: asyncio.subprocess.Process | None
    _stdout_task: asyncio.Task[None] | None
    _stderr_task: asyncio.Task[None] | None
    _write_lock: asyncio.Lock
    _event_queue: asyncio.Queue[dict[str, Any] | BaseException | None]
    _closed: bool
    _temp_dir: Path | None
    _close_task: asyncio.Task[None] | None
    _active_reasoning_effort: ReasoningEffort | None

    @property
    def active_reasoning_effort(self) -> ReasoningEffort | None:
        return getattr(self, "_active_reasoning_effort", self._spec.reasoning_effort)

    @staticmethod
    def _consume_close_task_exception(task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.debug("background session teardown raised: %s", exc)

    async def _run_close_once(self, close_impl: Callable[[], Coroutine[Any, Any, None]]) -> None:
        """Run teardown once in a shielded task so caller cancellation never strands temp dirs or sentinels."""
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

    @abstractmethod
    async def _read_stdout(self) -> None: ...

    async def _spawn_and_attach(
        self, engine: str, cmd: Sequence[str], env: dict[str, str], *, observe: Callable[[str], None] | None = None
    ) -> None:
        try:
            self._process = await spawn_cli(
                *cmd,
                engine=engine,
                spec=self._spec,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(self._spec.project_cwd),
                env=env,
                limit=CLI_STDOUT_BUFFER_LIMIT,
            )
        except FileNotFoundError as exc:
            label = "ACP executable" if engine == "acp" else f"{self.engine_label} CLI"
            raise EngineCLINotFoundError(f"{label} not found at {cmd[0]!r}") from exc
        except (OSError, NotImplementedError) as exc:
            label = "ACP process" if engine == "acp" else f"{self.engine_label} CLI"
            raise EngineConnectionError(f"Failed to spawn {label}: {exc}") from exc

        self._stdout_task = asyncio.create_task(
            self._read_stdout(), name=f"{self.stderr_log_prefix}-stdout-{self._spec.session_id}"
        )
        self._stderr_task = asyncio.create_task(
            self._read_stderr(observe), name=f"{self.stderr_log_prefix}-stderr-{self._spec.session_id}"
        )

    async def _read_stderr(self, observe: Callable[[str], None] | None = None) -> None:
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
                if observe:
                    observe(line)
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
            shutil.rmtree(temp_dir, ignore_errors=True)


__all__ = [
    "CLI_STDOUT_BUFFER_LIMIT",
    "OAuthDriverBase",
    "OAuthLoginProcess",
    "SubprocessSessionHandleBase",
    "cancel_and_drain_tasks",
    "close_subprocess_stdin",
    "fail_pending_futures",
    "probe_cli_version",
    "shutdown_subprocess",
    "spawn_cli",
    "terminate_subprocess",
]
