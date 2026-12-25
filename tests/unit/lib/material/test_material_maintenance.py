"""Unit tests for MaterialMaintenance deferred initial sweep and clean cancellation."""

import asyncio
from datetime import timedelta
from pathlib import Path

import pytest

import lib.material.maintenance as maintenance_mod
from lib.material.maintenance import MaterialMaintenance


def _noop_session_factory():
    raise AssertionError("dummy session factory should not be opened by monkeypatched maintenance hooks")


@pytest.mark.asyncio
async def test_material_maintenance_defers_first_sweep_and_cancels_cleanly_during_grace_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def _record(name: str, *_args, **_kwargs) -> None:
        calls.append(name)

    monkeypatch.setattr(maintenance_mod, "recover_formal_commits", lambda *a, **kw: _record("recover"))
    monkeypatch.setattr(maintenance_mod, "sweep_formal_objects", lambda *a, **kw: _record("sweep_formal"))
    monkeypatch.setattr(maintenance_mod, "sweep_external_image_leases", lambda *a, **kw: _record("sweep_leases"))
    monkeypatch.setattr(maintenance_mod, "retain_formal_objects", lambda *a, **kw: _record("retain"))
    monkeypatch.setattr(maintenance_mod, "cleanup_work_cache", lambda *a, **kw: _record("cleanup_cache"))
    monkeypatch.setattr(maintenance_mod, "cleanup_global_work_files", lambda *a, **kw: _record("cleanup_global"))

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
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    second_sweep_done = asyncio.Event()

    async def _record(name: str, *_args, **_kwargs) -> None:
        calls.append(name)
        if name == "sweep_leases" and calls.count("sweep_leases") >= 2:
            second_sweep_done.set()

    monkeypatch.setattr(maintenance_mod, "recover_formal_commits", lambda *a, **kw: _record("recover"))
    monkeypatch.setattr(maintenance_mod, "sweep_formal_objects", lambda *a, **kw: _record("sweep_formal"))
    monkeypatch.setattr(maintenance_mod, "sweep_external_image_leases", lambda *a, **kw: _record("sweep_leases"))
    monkeypatch.setattr(maintenance_mod, "retain_formal_objects", lambda *a, **kw: _record("retain"))
    monkeypatch.setattr(maintenance_mod, "cleanup_work_cache", lambda *a, **kw: _record("cleanup_cache"))
    monkeypatch.setattr(maintenance_mod, "cleanup_global_work_files", lambda *a, **kw: _record("cleanup_global"))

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
        # Immediately at t=0 nothing has run yet
        assert calls == []
        async with asyncio.timeout(5):
            await second_sweep_done.wait()
    finally:
        await runner.stop()

    # Recovery and hourly retention/cache cleanup ran exactly once after initial_delay,
    # while periodic sweeps ran twice.
    assert calls.count("recover") == 1
    assert calls.count("retain") == 1
    assert calls.count("cleanup_cache") == 1
    assert calls.count("cleanup_global") == 1
    assert calls.count("sweep_formal") >= 2
    assert calls.count("sweep_leases") >= 2
    assert calls[0] == "recover"
