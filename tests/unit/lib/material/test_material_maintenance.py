"""Unit tests for MaterialMaintenance deferred initial sweep and clean cancellation."""

import asyncio
from datetime import timedelta
from functools import partial
from pathlib import Path

import pytest

import lib.material.maintenance as maintenance_mod
from lib.material.maintenance import MaterialMaintenance


def _noop_session_factory():
    raise AssertionError("dummy session factory should not be opened by monkeypatched maintenance hooks")


@pytest.fixture
def maintenance_calls(monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], asyncio.Event]:
    calls: list[str] = []
    second_sweep_done = asyncio.Event()

    async def record(name: str, *_args, **_kwargs) -> None:
        calls.append(name)
        if name == "sweep_external_image_leases" and calls.count(name) == 2:
            second_sweep_done.set()

    for hook in (
        "recover_formal_commits",
        "sweep_formal_objects",
        "sweep_external_image_leases",
        "retain_formal_objects",
        "cleanup_work_cache",
        "cleanup_global_work_files",
    ):
        monkeypatch.setattr(maintenance_mod, hook, partial(record, hook))
    return calls, second_sweep_done


@pytest.mark.asyncio
async def test_material_maintenance_defers_first_sweep_and_cancels_cleanly_during_grace_window(
    tmp_path: Path,
    maintenance_calls,
) -> None:
    calls, _ = maintenance_calls
    runner = MaterialMaintenance(
        _noop_session_factory,
        tmp_path / "projects",
        data_root=tmp_path,
        initial_delay=60.0,
        sweep_interval=300.0,
    )
    runner.start()
    try:
        # Yield control several times at t=0: nothing may run during the initial grace delay.
        for _ in range(5):
            await asyncio.sleep(0)
        assert calls == []
    finally:
        await runner.stop()

    assert calls == []
    assert runner._task is None


@pytest.mark.asyncio
async def test_material_maintenance_runs_recovery_and_cleanup_after_initial_delay_then_throttles(
    tmp_path: Path,
    maintenance_calls,
) -> None:
    calls, second_sweep_done = maintenance_calls
    runner = MaterialMaintenance(
        _noop_session_factory,
        tmp_path / "projects",
        data_root=tmp_path,
        initial_delay=0.02,
        sweep_interval=0.02,
        cache_cleanup_interval=timedelta(hours=1),
    )
    runner.start()
    try:
        await asyncio.sleep(0)
        assert calls == []
        async with asyncio.timeout(5):
            await second_sweep_done.wait()
    finally:
        await runner.stop()

    assert calls.count("recover_formal_commits") == 1
    assert calls.count("retain_formal_objects") == 1
    assert calls.count("cleanup_work_cache") == 1
    assert calls.count("cleanup_global_work_files") == 1
    assert calls.count("sweep_formal_objects") >= 2
    assert calls[0] == "recover_formal_commits"
