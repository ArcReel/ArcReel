"""Exercise the same isolated pipe protocol as the packaged desktop host."""

import json
import os
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

import psutil
import pytest

from desktop.scripts.verify_runtime import FLAGS, PREFIX, smoke_env, verify_sidecar
from lib import PROJECT_ROOT

pytestmark = [pytest.mark.integration, pytest.mark.local_port]


def test_direct_script_handshake_health_and_eof(tmp_path: Path):
    env = smoke_env(tmp_path)
    assert env["ARCREEL_OFFICIAL_SERVICE_URL"] == ""
    verify_sidecar(Path(sys.executable), PROJECT_ROOT, tmp_path, env, allow_trampoline_pid=os.name == "nt")
    assert Path(env["ARCREEL_DATA_DIR"]).is_dir()


def test_module_reports_fatal_startup_error(tmp_path: Path):
    env = smoke_env(tmp_path)
    Path(env["ARCREEL_DATA_DIR"]).touch()
    result = subprocess.run(
        [sys.executable, *FLAGS, "-m", "server.desktop_entry", "--preferred-port", "0", "--disable-stdin-watchdog"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        timeout=60,
        encoding="utf-8",
    )
    events = [json.loads(line.removeprefix(PREFIX)) for line in result.stdout.splitlines() if line.startswith(PREFIX)]
    assert result.returncode != 0
    assert [event["stage"] for event in events[:2]] == ["boot", "importing"]
    assert not any(event["stage"] == "ready" for event in events)
    assert events[-1]["stage"] == "error"
    assert events[-1]["code"] != "SystemExit"
    assert events[-1]["message"]


def test_eof_forces_stuck_sidecar_and_grandchild_to_exit(tmp_path: Path):
    # Simulate a stuck worker that cannot complete graceful shutdown while
    # its encoder subprocess is running. The test runner stays outside this group.
    program = """
import subprocess, sys
from server.desktop_entry import StdinShutdownWatchdog, enter_process_group
enter_process_group()
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
StdinShutdownWatchdog(hard_exit_timeout_s=0.25).start()
print(child.pid, flush=True)
child.wait()
"""
    proc = subprocess.Popen(
        [sys.executable, *FLAGS, "-c", program],
        cwd=PROJECT_ROOT,
        env=smoke_env(tmp_path),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    child: psutil.Process | None = None
    try:
        assert proc.stdout
        assert proc.stdin
        child = psutil.Process(int(proc.stdout.readline()))
        if os.name == "posix":
            assert os.getpgid(child.pid) == proc.pid
        start = time.monotonic()
        proc.stdin.close()
        exit_code = proc.wait(timeout=5)
        if os.name == "posix":
            assert exit_code == -signal.SIGKILL
        else:
            assert exit_code != 0
        child.wait(timeout=max(0, 5 - (time.monotonic() - start)))
        assert not child.is_running()
        assert time.monotonic() - start < 5
    finally:
        if os.name == "posix":
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
        else:
            with suppress(OSError, psutil.Error):
                proc.kill()
            if child is not None:
                with suppress(OSError, psutil.Error):
                    child.kill()
        proc.wait(timeout=5)
        if proc.stdout:
            proc.stdout.close()
