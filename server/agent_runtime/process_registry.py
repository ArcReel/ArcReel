"""One atomic lease per CLI process. Only a verified orphan may be reclaimed at startup."""

import logging
import os
import signal
import time
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

import psutil
from pydantic import BaseModel, Field

from lib.infra.data_root_layout import DataRootLayout
from lib.infra.json_io import atomic_write_json, load_json

logger = logging.getLogger(__name__)


class ProcessLease(BaseModel):
    owner_pid: int = Field(gt=0)
    owner_start_time: float = Field(gt=0)
    child_pid: int = Field(gt=1)
    child_start_time: float = Field(gt=0)
    session_id: str
    engine: str


def register_process(pid: int, root: Path | None, session_id: str, engine: str) -> Path | None:
    try:
        started = psutil.Process(pid).create_time()
    except psutil.NoSuchProcess:
        return None  # A short-lived probe already exited.
    lease = ProcessLease(
        owner_pid=os.getpid(),
        owner_start_time=psutil.Process().create_time(),
        child_pid=pid,
        child_start_time=started,
        session_id=session_id,
        engine=engine,
    )
    layout = DataRootLayout(root) if root is not None else DataRootLayout.current()
    path = layout.runtime_dir / "agent-processes" / f"{pid}-{uuid4().hex}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, lease.model_dump())
    return path


def _matches(pid: int, started: float) -> bool:
    try:
        proc = psutil.Process(pid)
        return proc.create_time() == started and proc.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def terminate_group(pid: int, grace: float) -> None:
    """Run on a worker thread. The leader can exit before its last descendant."""
    if os.name == "nt":
        try:
            proc = psutil.Process(pid)
            tree = [*proc.children(recursive=True), proc]
        except psutil.NoSuchProcess:
            return
        for member in tree:
            with suppress(psutil.NoSuchProcess):
                member.terminate()
        for member in psutil.wait_procs(tree, timeout=grace)[1]:
            with suppress(psutil.NoSuchProcess):
                member.kill()
        return

    # macOS reports EPERM when only unreaped zombies remain in the group.
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGTERM)
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            os.killpg(pid, 0)
            time.sleep(0.025)
        os.killpg(pid, signal.SIGKILL)


def sweep_orphans(root: Path) -> None:
    directory = DataRootLayout(root).runtime_dir / "agent-processes"
    for path in directory.glob("*.json"):
        try:
            lease = ProcessLease.model_validate(load_json(path), strict=True)
            if _matches(lease.owner_pid, lease.owner_start_time):
                continue
            pid = lease.child_pid
            if _matches(pid, lease.child_start_time):
                # Never signal a shared group or the server itself.
                if pid == os.getpid() or (os.name == "posix" and os.getsid(pid) != pid):
                    continue
                terminate_group(pid, 2.0)
            path.unlink(missing_ok=True)
        except OSError, ValueError, psutil.Error:
            logger.warning("Could not verify or reclaim agent lease %s", path.name, exc_info=True)
