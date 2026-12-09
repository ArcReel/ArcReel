import asyncio

import portalocker
import pytest

from lib.generation import generation_admission
from lib.generation.asset_admission import AssetTarget, asset_admission_locks
from lib.infra.data_root_layout import DataRootLayout
from tests.fakes import observe_file_lock_contention


async def test_asset_admission_uses_one_lock_for_equivalent_project_names(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(tmp_path))
    target = AssetTarget("character", "Alice", "image")
    for project_name in ("demo", " demo "):
        async with asset_admission_locks(project_name, target):
            pass

    assert len(list(DataRootLayout.current().generation_admission_locks_dir.glob("*.lock"))) == 1


async def test_admission_guard_serializes_one_resource_across_script_rebinds(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(tmp_path))
    contended = observe_file_lock_contention(monkeypatch)
    acquired = asyncio.Event()

    async def _acquire_rebound_binding() -> None:
        async with generation_admission.generation_admission_lock(
            project_name="demo",
            script_file="rebound_episode_01.json",
            resource_id="E1S01",
        ):
            acquired.set()

    async with (
        asyncio.TaskGroup() as tasks,
        generation_admission.generation_admission_lock(
            project_name="demo",
            script_file="episode_01.json",
            resource_id="E1S01",
        ),
    ):
        tasks.create_task(_acquire_rebound_binding())
        await asyncio.wait_for(contended.wait(), timeout=5)
        assert not acquired.is_set()

    assert acquired.is_set()


async def test_sync_compensation_guard_shares_the_async_resource_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(tmp_path))

    def acquire_for_compensation(*, blocking: bool) -> None:
        with generation_admission.generation_admission_lock_sync(
            project_name="demo",
            script_file="rebound_episode_01.json",
            resource_id="E1S01",
            blocking=blocking,
        ):
            pass

    async with generation_admission.generation_admission_lock(
        project_name="demo",
        script_file="episode_01.json",
        resource_id="E1S01",
    ):
        with pytest.raises(portalocker.AlreadyLocked):
            await asyncio.to_thread(acquire_for_compensation, blocking=False)

    await asyncio.to_thread(acquire_for_compensation, blocking=True)
