"""Desktop-only sidecar. Keep imports light until the boot pipe is live."""

import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import argparse
import asyncio
import gc
import json
import os
import re
import signal
import socket
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Literal

if TYPE_CHECKING:
    import uvicorn
    from fastapi import FastAPI
    from starlette.types import ASGIApp, Receive, Scope, Send

if __name__ == "__main__" and not __package__:
    server_dir = Path(__file__).resolve().parent
    sys.path[:] = [str(server_dir.parent), *(p for p in sys.path if Path(p or ".").resolve() != server_dir)]

BOOT_EVENT_PREFIX = "__ARCREEL_BOOT__:"
type BootStage = Literal["boot", "importing", "migrating", "starting_workers", "ready", "error"]


def emit_boot_event(stage: BootStage, **fields: Any) -> None:
    payload = {"stage": stage, **fields}
    print(f"{BOOT_EVENT_PREFIX}{json.dumps(payload, ensure_ascii=False)}", flush=True)


def bind_loopback_socket(host: str = "127.0.0.1", preferred_port: int = 12410) -> tuple[socket.socket, int]:
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("Desktop host must be loopback")
    sock = socket.socket(socket.AF_INET6 if host == "::1" else socket.AF_INET, socket.SOCK_STREAM)
    # Windows SO_REUSEADDR would let two instances share a listener.
    address = "127.0.0.1" if host == "localhost" else host
    try:
        if preferred_port > 0:
            try:
                sock.bind((address, preferred_port))
            except OSError:
                sock.bind((address, 0))
        else:
            sock.bind((address, 0))
        return sock, sock.getsockname()[1]
    except BaseException:
        sock.close()
        raise


_HOST = re.compile(rb"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]+)?|::1", re.IGNORECASE)
_ALLOWED_ORIGIN = re.compile(
    rb"(?:https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]+)?|arcreel-app://local)",
    re.IGNORECASE,
)
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_ALLOWED_FETCH_SITES = frozenset({b"same-origin", b"none"})


async def _deny_guard(scope: Scope, receive: Receive, send: Send, detail: str) -> None:
    from starlette.responses import JSONResponse

    if scope["type"] == "websocket" and "websocket.http.response" not in scope.get("extensions", {}):
        await send({"type": "websocket.close", "code": 1008})
    else:
        await JSONResponse({"detail": detail}, status_code=403)(scope, receive, send)


class LoopbackHostGuardMiddleware:
    def __init__(self, asgi_app: ASGIApp) -> None:
        self.app = asgi_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in {"http", "websocket"}:
            headers = scope["headers"]
            hosts = [value for key, value in headers if key.lower() == b"host"]
            if len(hosts) != 1 or not _HOST.fullmatch(hosts[0]):
                await _deny_guard(scope, receive, send, "Invalid Host header")
                return
            mutating = scope["type"] == "websocket" or str(scope.get("method", "GET")).upper() not in _SAFE_METHODS
            if mutating:
                fetch_sites = [value.lower() for key, value in headers if key.lower() == b"sec-fetch-site"]
                origins = [value for key, value in headers if key.lower() == b"origin"]
                if any(site not in _ALLOWED_FETCH_SITES for site in fetch_sites) or any(
                    not _ALLOWED_ORIGIN.fullmatch(origin) for origin in origins
                ):
                    await _deny_guard(scope, receive, send, "Cross-site request rejected")
                    return
        await self.app(scope, receive, send)


_WINDOWS_JOB_HANDLE: int | None = None


def enter_process_group() -> None:
    """Isolate the sidecar so hard exit can terminate grandchildren on POSIX and Windows."""
    global _WINDOWS_JOB_HANDLE
    if os.name == "posix":
        if os.getpgrp() != os.getpid():
            os.setpgid(0, 0)
        return
    if os.name != "nt" or _WINDOWS_JOB_HANDLE is not None:
        return
    import ctypes
    from ctypes import wintypes

    class _BasicLimitInfo(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [(f"c{i}", ctypes.c_uint64) for i in range(6)]

    class _ExtendedLimitInfo(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimitInfo),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        return
    info = _ExtendedLimitInfo()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        kernel.CloseHandle(job)
        return
    if not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
        kernel.CloseHandle(job)
        return
    _WINDOWS_JOB_HANDLE = int(job)


def _hard_exit() -> None:
    if os.name == "posix" and os.getpgrp() == os.getpid():
        with suppress(OSError):
            os.killpg(os.getpid(), signal.SIGKILL)
            return
    if os.name == "nt" and _WINDOWS_JOB_HANDLE is not None:
        with suppress(OSError):
            import ctypes
            from ctypes import wintypes

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
            if kernel.TerminateJobObject(wintypes.HANDLE(_WINDOWS_JOB_HANDLE), 1):
                return
    os._exit(0)


class StdinShutdownWatchdog(threading.Thread):
    """Start before cold imports. EOF can precede creation of the event loop."""

    def __init__(self, stdin_stream: BinaryIO | None = None, hard_exit_timeout_s: float = 3.0) -> None:
        super().__init__(name="desktop-stdin", daemon=True)
        # Use the underlying pipe so a blocked daemon never holds the buffered
        # reader lock at interpreter finalization (e.g. a startup failure).
        self.stream = stdin_stream if stdin_stream is not None else getattr(sys.stdin.buffer, "raw", sys.stdin.buffer)
        self.timeout = hard_exit_timeout_s
        self._lock = threading.Lock()
        self._eof = False
        self._shutdown: Callable[[], None] | None = None

    def attach(self, server: uvicorn.Server, request_shutdown: Callable[[], None]) -> None:
        loop = asyncio.get_running_loop()

        def shutdown() -> None:
            server.should_exit = True
            with suppress(RuntimeError):  # loop already closed
                loop.call_soon_threadsafe(request_shutdown)

        with self._lock:
            self._shutdown = shutdown
            if self._eof:
                shutdown()

    def run(self) -> None:
        with suppress(OSError, ValueError):
            while self.stream.read(1):
                pass
        with self._lock:
            self._eof = True
            if self._shutdown:
                self._shutdown()
        timer = threading.Timer(self.timeout, _hard_exit)
        timer.daemon = True
        timer.start()


@contextmanager
def _gc_paused_for_import() -> Generator[None]:
    """Disable cyclic GC during heavy cold-start module imports to avoid redundant collections."""
    was_enabled = gc.isenabled()
    if was_enabled:
        gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


def _import_server_app() -> FastAPI:
    with _gc_paused_for_import():
        from server.app import app

        return app


async def _serve(sock: socket.socket, host: str, port: int, watchdog: StdinShutdownWatchdog | None) -> None:
    emit_boot_event("importing")
    with _gc_paused_for_import():
        import uvicorn

        from lib.app_version import app_version
        from lib.config.env_keys import PROVIDER_SECRET_KEYS
        from lib.market.official_service import get_official_service_gateway

        for key in PROVIDER_SECRET_KEYS:
            os.environ.pop(key, None)

        app = _import_server_app()

    app.state.desktop_boot_reporter = emit_boot_event
    engine_version = app_version()
    guarded = LoopbackHostGuardMiddleware(app)
    startup_error: Exception | None = None

    # Uvicorn turns a failed lifespan into SystemExit. Preserve the actual cause
    # for the host instead of exposing just the numeric exit status.
    async def application(scope: Scope, receive: Receive, send: Send) -> None:
        nonlocal startup_error
        try:
            await guarded(scope, receive, send)
        except Exception as exc:
            if scope["type"] == "lifespan":
                startup_error = exc
            raise

    class _DesktopUvicornServer(uvicorn.Server):
        async def startup(self, sockets: list[socket.socket] | None = None) -> None:
            try:
                await super().startup(sockets=sockets)
            except SystemExit:
                if startup_error is not None:
                    raise startup_error from None
                raise
            if not self.should_exit:
                instance_id = None
                with suppress(Exception):
                    instance_id = await get_official_service_gateway().get_or_create_instance_id()
                emit_boot_event("ready", host=host, port=port, engineVersion=engine_version, instanceId=instance_id)

    def request_shutdown() -> None:
        if controller := getattr(app.state, "shutdown_controller", None):
            controller.request()

    server = _DesktopUvicornServer(uvicorn.Config(application, host=host, port=port, lifespan="on", workers=1))
    if watchdog:
        watchdog.attach(server, request_shutdown)
    await server.serve(sockets=[sock])


def main() -> int:
    emit_boot_event("boot", pid=os.getpid())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--preferred-port", type=int, default=12410)
    parser.add_argument("--disable-stdin-watchdog", action="store_true")
    parser.add_argument("--hard-exit-timeout", type=float, default=3.0)
    parser.add_argument("--own-process-group", action="store_true")
    try:
        args = parser.parse_args()
        if args.own_process_group:
            enter_process_group()
        os.environ["ARCREEL_DESKTOP_RUNTIME"] = "1"
        os.environ["PYTHON_DOTENV_DISABLED"] = "1"
        sock, port = bind_loopback_socket(args.host, args.preferred_port)
        with sock:
            watchdog = None
            if not args.disable_stdin_watchdog:
                watchdog = StdinShutdownWatchdog(hard_exit_timeout_s=args.hard_exit_timeout)
                watchdog.start()
            asyncio.run(_serve(sock, args.host, port, watchdog))
    except (Exception, SystemExit) as exc:
        if isinstance(exc, SystemExit) and exc.code == 0:
            return 0
        emit_boot_event("error", code=type(exc).__name__, message=str(exc))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
