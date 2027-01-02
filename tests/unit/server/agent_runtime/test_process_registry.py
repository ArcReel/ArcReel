import json
import os

import psutil
import pytest

from server.agent_runtime import process_registry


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
