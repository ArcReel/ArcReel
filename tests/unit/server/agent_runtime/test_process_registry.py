import asyncio
import json
import os
import signal
import subprocess
import sys
from contextlib import suppress

import psutil
import pytest

from server.agent_runtime import process_registry
from server.agent_runtime.driver import EngineSessionSpec
from server.agent_runtime.drivers.base import shutdown_subprocess, spawn_cli


@pytest.mark.skipif(os.name != "posix", reason="POSIX group signals")
async def test_shutdown_kills_stubborn_descendant_after_leader_exits(tmp_path):
    spec = EngineSessionSpec(
        session_id="test", project_name="demo", project_cwd=tmp_path, data_root=tmp_path, user_id="u"
    )
    proc = await spawn_cli(
        sys.executable,
        "-c",
        "import os,signal,time\n"
        "if not os.fork():\n"
        " signal.signal(signal.SIGTERM,signal.SIG_IGN)\n"
        " print(os.getpid(),flush=True)\n"
        "time.sleep(30)",
        engine="codex",
        spec=spec,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(5):
            grandchild = int(await proc.stdout.readline())
            descendant = await asyncio.to_thread(psutil.Process, grandchild)
            assert os.getsid(proc.pid) == os.getpgid(grandchild) == proc.pid
            [lease] = list((tmp_path / "runtime" / "agent-processes").glob("*.json"))
            assert json.loads(lease.read_text())["session_id"] == "test"
            await shutdown_subprocess(proc, terminate_grace=0.1)
            assert not lease.exists()
            await asyncio.to_thread(descendant.wait, timeout=2)
            assert not await asyncio.to_thread(descendant.is_running)
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()


@pytest.mark.skipif(os.name != "posix", reason="POSIX group signals")
def test_terminate_group_before_reaping_leader():
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True) as proc:
        process_registry.terminate_group(proc.pid, 1.0)
        assert proc.wait(timeout=2) == -signal.SIGTERM


@pytest.mark.parametrize(
    ("owner_matches", "child_matches", "swept"), [(True, True, False), (False, False, False), (False, True, True)]
)
def test_orphan_sweep_checks_both_process_identities(tmp_path, monkeypatch, owner_matches, child_matches, swept):
    path = process_registry.register_process(os.getpid(), tmp_path, "session", "acp")
    lease = json.loads(path.read_text())
    lease["child_pid"] = 12345
    if not owner_matches:
        lease["owner_start_time"] -= 100
    if not child_matches:
        lease["child_start_time"] -= 100
    path.write_text(json.dumps(lease))
    real_process = psutil.Process
    monkeypatch.setattr(psutil, "Process", lambda pid: real_process(os.getpid() if pid == 12345 else pid))
    monkeypatch.setattr(os, "getsid", lambda pid: pid, raising=False)
    killed = []
    monkeypatch.setattr(process_registry, "terminate_group", lambda pid, grace: killed.append(pid))
    process_registry.sweep_orphans(tmp_path)
    assert killed == ([12345] if swept else [])
    assert path.exists() == owner_matches
