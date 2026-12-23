"""Real subprocess startup test for direct ``python server/app.py`` execution.

Running ``server/app.py`` directly puts ``server/`` at ``sys.path[0]``, which would
otherwise allow ``server/http/`` to shadow Python's stdlib ``http`` package before
``httpx2`` and FastAPI are imported.
"""

import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import suppress
from pathlib import Path

import pytest

from lib import PROJECT_ROOT


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _terminate_process_tree(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        proc.terminate()
    else:
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            proc.kill()
        else:
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=5)


@pytest.mark.local_port
def test_direct_python_server_app_py_starts_and_serves_health(tmp_path: Path) -> None:
    port = _pick_free_port()
    env = {k: v for k, v in os.environ.items() if k not in {"DATABASE_URL", "AI_ANIME_PROJECTS"}}
    env.update(
        {
            "ARCREEL_DATA_DIR": str(tmp_path),
            "ARCREEL_SKIP_CATALOG_SYNC": "1",
            "ARCREEL_SKIP_LEGACY_LOG_MIGRATION": "1",
            "AUTH_ENABLED": "false",
            "LISTEN_HOST": "127.0.0.1",
            "LISTEN_PORT": str(port),
        }
    )

    proc = subprocess.Popen(
        [sys.executable, "server/app.py"],
        cwd=PROJECT_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        start_new_session=os.name != "nt",
    )
    url = f"http://127.0.0.1:{port}/health"
    deadline = time.monotonic() + 45.0
    ready = False
    try:
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                stdout, stderr = proc.communicate(timeout=5)
                pytest.fail(
                    f"`python server/app.py` exited prematurely with code {proc.returncode}\n"
                    f"stdout:\n{stdout}\nstderr:\n{stderr}"
                )
            try:
                with urllib.request.urlopen(url, timeout=1.0) as resp:
                    if resp.status == 200:
                        ready = True
                        break
            except urllib.error.URLError, TimeoutError, OSError:
                time.sleep(0.2)
    finally:
        _terminate_process_tree(proc)

    assert ready, f"`python server/app.py` did not serve 200 on {url} within 45s"
