"""Smoke-test a relocated desktop runtime without importing the checkout."""

import argparse
import hashlib
import http.client
import json
import os
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from desktop.scripts.runtime_manifest import MAX_RUNTIME_FILES, PI_VERSION, check_runtime, host_target

FLAGS = ["-s", "-E", "-B", "-u", "-X", "utf8"]
STAGES = ("boot", "importing", "migrating", "starting_workers", "ready")
PREFIX = "__ARCREEL_BOOT__:"
IMPORT_CHECK = """
import sys
from pathlib import Path
root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(root / 'backend'))
import lib, server, arcreel_catalog_core, arcreel_market_core, imageio_ffmpeg, boto3
import anthropic, fastapi, mcp, openai, pydantic, sqlalchemy
from anthropic.lib.streaming._messages import accumulate_event
with anthropic.Anthropic(api_key="smoke") as client:
    assert callable(client.messages.create) and callable(accumulate_event)
with openai.OpenAI(api_key="smoke") as client:
    assert callable(client.responses.create) and callable(client.chat.completions.create)
for module in (lib, server, arcreel_catalog_core, arcreel_market_core, imageio_ffmpeg, boto3, anthropic, fastapi, mcp, openai, pydantic, sqlalchemy):
    assert Path(module.__file__).resolve().is_relative_to(root), module
assert Path(imageio_ffmpeg.get_ffmpeg_exe()).resolve().is_relative_to(root)
from contextlib import closing
with closing(boto3.client("s3", region_name="us-east-1")) as s3:
    assert s3.meta.region_name == "us-east-1"
"""


def smoke_env(cwd: Path) -> dict[str, str]:
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "COMSPEC", "TMP", "TEMP", "TMPDIR") if k in os.environ}
    return {
        **env,
        "HOME": str(cwd),
        "USERPROFILE": str(cwd),
        "PATH": "",
        "PYTHONPATH": "/nonexistent/poison",
        "OPENAI_API_KEY": "leak",
        "PYTHON_DOTENV_DISABLED": "1",
        "AUTH_ENABLED": "false",
        "CORS_ORIGINS": "arcreel-app://local",
        "ARCREEL_DATA_DIR": str(cwd / "测试数据 目录"),
        "ARCREEL_OFFICIAL_SERVICE_URL": "",
        "ARCREEL_SKIP_CATALOG_SYNC": "1",
        "ARCREEL_SKIP_LEGACY_LOG_MIGRATION": "1",
        "NO_PROXY": "127.0.0.1,localhost,::1",
        "AWS_EC2_METADATA_DISABLED": "true",
    }


@contextmanager
def monitor_tree(proc: subprocess.Popen[str]) -> Generator[Callable[[], bool]]:
    if os.name == "posix":

        def alive() -> bool:
            try:
                os.killpg(proc.pid, 0)
            except ProcessLookupError, PermissionError:
                return False
            return True

        try:
            yield alive
        finally:
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
        return

    # A Windows job keeps accounting for descendants even if their parent exits.
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    job = wintypes.HANDLE(kernel.CreateJobObjectW(None, None))
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        kernel.OpenProcess.restype = wintypes.HANDLE
        handle = wintypes.HANDLE(kernel.OpenProcess(0x0101, False, proc.pid))  # SET_QUOTA | TERMINATE
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not kernel.AssignProcessToJobObject(job, handle):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel.CloseHandle(handle)

        class Accounting(ctypes.Structure):
            _fields_ = [
                ("times", ctypes.c_int64 * 4),
                ("faults", wintypes.DWORD),
                ("total", wintypes.DWORD),
                ("active", wintypes.DWORD),
                ("terminated", wintypes.DWORD),
            ]

        def job_alive() -> bool:
            stats = Accounting()
            if not kernel.QueryInformationJobObject(job, 1, ctypes.byref(stats), ctypes.sizeof(stats), None):
                raise ctypes.WinError(ctypes.get_last_error())
            return stats.active != 0

        yield job_alive
    finally:
        kernel.TerminateJobObject(job, 1)
        kernel.CloseHandle(job)


def read_boot(proc: subprocess.Popen[str], start: float, *, allow_trampoline_pid: bool = False) -> int:
    events: queue.Queue[tuple[float, str]] = queue.Queue()
    tail: deque[str] = deque(maxlen=24)

    def drain() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            if line.startswith(PREFIX):
                events.put((time.monotonic(), line[len(PREFIX) :]))
            else:
                tail.append(line)
        events.put((time.monotonic(), ""))

    threading.Thread(target=drain, daemon=True).start()
    event = {}
    times = {}
    for expected in STAGES:
        try:
            now, line = events.get(timeout=90)
        except queue.Empty as exc:
            raise TimeoutError(f"Waiting for {expected}: {''.join(tail)}") from exc
        event = json.loads(line) if line else {}
        if event.get("stage") != expected:
            raise RuntimeError(f"Expected {expected}, got {event}: {''.join(tail)}")
        times[expected] = now - start
        print(f"{expected}: {times[expected] * 1000:.1f} ms", flush=True)
        if expected == "boot":
            reported_pid = event.get("pid")
            if not isinstance(reported_pid, int) or reported_pid <= 0:
                raise RuntimeError(f"Invalid sidecar pid: {reported_pid!r}")
            if not allow_trampoline_pid and reported_pid != proc.pid:
                raise RuntimeError(f"Wrong sidecar pid: expected {proc.pid}, got {reported_pid}")
    if times["migrating"] - times["importing"] < 0.01:
        raise RuntimeError("Boot events buffered until after import")
    if event["host"] != "127.0.0.1" or not event["engineVersion"] or not 0 < event["port"] <= 65535:
        raise RuntimeError(f"Invalid ready event: {event}")
    return event["port"]


def check_health(port: int) -> None:
    for host, expected in ((f"127.0.0.1:{port}", 200), ("attacker.example", 403)):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", "/health", headers={"Host": host})
            response = conn.getresponse()
            body = json.loads(response.read())
            if (
                response.status != expected
                or (expected == 200 and body.get("status") != "ok")
                or (expected == 403 and body != {"detail": "Invalid Host header"})
            ):
                raise RuntimeError(f"Health check failed: {host} {response.status} {body}")
            print(f"GET /health Host={host}: {response.status}")
        finally:
            conn.close()


def verify_sidecar(
    python: Path,
    backend: Path,
    cwd: Path,
    env: dict[str, str],
    *,
    allow_trampoline_pid: bool = False,
) -> None:
    command = [
        str(python),
        *FLAGS,
        str(backend / "server/desktop_entry.py"),
        "--preferred-port",
        "0",
        "--own-process-group",
    ]
    start = time.monotonic()
    proc = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        with monitor_tree(proc) as alive:
            port = read_boot(proc, start, allow_trampoline_pid=allow_trampoline_pid)
            check_health(port)
            assert proc.stdin is not None
            eof = time.monotonic()
            proc.stdin.close()
            status = proc.wait(timeout=5)
            if status:
                raise RuntimeError(f"Sidecar exited with {status}")
            while alive() and time.monotonic() - eof < 5:
                time.sleep(0.02)
            elapsed = time.monotonic() - eof
            if elapsed >= 5 or alive():
                raise RuntimeError("Sidecar process tree did not terminate within five seconds")
            print(f"stdin EOF: exited {status} in {elapsed * 1000:.1f} ms, 0 surviving children")
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)
        if proc.stdin:
            proc.stdin.close()
        if proc.stdout:
            proc.stdout.close()


def runtime_snapshot(root: Path) -> dict[str, str | bytes]:
    files: dict[str, str | bytes] = {}
    for path in root.rglob("*"):
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            files[name] = os.readlink(path)
        elif path.is_file():
            with path.open("rb") as file:
                files[name] = hashlib.file_digest(file, "sha256").digest()
    return files


def verify(root: Path, max_files: int = MAX_RUNTIME_FILES) -> None:
    target = host_target()
    python = root / target.python
    pi = root / target.pi
    count, size = check_runtime(root, target, max_files)
    before = runtime_snapshot(root)
    print(f"{target.name}: {count} files, {size} bytes, 0 editable paths", flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        cwd = Path(tmp)
        env = {**smoke_env(cwd), "ARCREEL_PI_BUNDLED_PATH": str(pi)}
        subprocess.run([python, *FLAGS, "-c", IMPORT_CHECK, root], cwd=cwd, env=env, check=True, timeout=120)
        print("Relocated imports, ffmpeg and S3: PASS")
        version = subprocess.check_output([pi, "--version"], cwd=cwd, env=env, timeout=30, encoding="utf-8").strip()
        if version != PI_VERSION:
            raise RuntimeError(f"Unexpected pi version: {version}")
        print(f"pi --version (empty PATH): {version}")
        verify_sidecar(python, root / "backend", cwd, env)
    after_count, _ = check_runtime(root, target, max_files)
    if after_count != count:
        raise RuntimeError(f"Runtime mutated during smoke: {count} -> {after_count} files")
    after = runtime_snapshot(root)
    if before != after:
        changed = sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))
        raise RuntimeError(f"Runtime mutated during smoke: {len(changed)} paths changed, first: {changed[0]}")
    print(f"Runtime immutability: PASS ({after_count} files unchanged)")
    print("Runtime smoke: PASS")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", type=Path, required=True)
    parser.add_argument("--max-files", type=int, default=MAX_RUNTIME_FILES)
    args = parser.parse_args()
    verify(args.runtime_dir.resolve(), args.max_files)
