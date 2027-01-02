"""FastAPI 启动：数据根布局迁移先于一切遍历项目的步骤，随后跑完项目 schema 迁移与过期备份回收。"""

import json
import os
import time
from pathlib import Path

import pytest
from starlette.datastructures import State

import server.app as app_module
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.infra.data_root_layout import DataRootLayout
from lib.project.project_manager import ProjectManager
from lib.project.project_migrations.runner import CURRENT_SCHEMA_VERSION
from tests.factories import snapshot_tree as _snapshot_tree
from tests.fakes import use_project_manager
from tests.unit.server.app_lifespan_support import stub_lifespan_dependencies


def _seed_stale_project(projects_root: Path) -> tuple[Path, Path]:
    """当前 schema 的项目仍需在启动时激活版本历史。"""
    project_dir = projects_root / "p1"
    (project_dir / "versions").mkdir(parents=True)
    (project_dir / "project.json").write_text(
        json.dumps({"schema_version": CURRENT_SCHEMA_VERSION, "name": "p1"}),
        encoding="utf-8",
    )
    (project_dir / "versions" / "versions.json").write_text("{}", encoding="utf-8")
    stale_backup = project_dir / "project.json.bak.v21-100000000"
    stale_backup.write_text("recovery", encoding="utf-8")
    expired = time.time() - 8 * 86400
    os.utime(stale_backup, (expired, expired))
    return project_dir, stale_backup


async def _run_startup_maintenance(data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_root))
    monkeypatch.setattr(app_module, "_STARTUP_MAINTENANCE_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(app_module, "_STARTUP_BACKUP_CLEANUP_DELAY_SECONDS", 0.0)
    stub_lifespan_dependencies(monkeypatch)

    app = app_module.app
    monkeypatch.setattr(app, "state", State())

    async with app_module.lifespan(app):
        assert app.state.startup_maintenance_task is not None
        await app.state.startup_maintenance_task


@pytest.mark.usefixtures("app_lifespan_stubs", "bound_db_factory")
async def test_startup_migrates_projects_and_reaps_stale_backups(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    project_dir, stale_backup = _seed_stale_project(DataRootLayout(data_root).projects_dir)

    use_project_manager(monkeypatch, ProjectManager(data_root))
    await _run_startup_maintenance(data_root, monkeypatch)

    migrated = json.loads((project_dir / "project.json").read_text(encoding="utf-8"))
    assert migrated["schema_version"] == CURRENT_SCHEMA_VERSION
    assert SQLiteHistory(project_dir).is_enabled()
    assert not stale_backup.exists()


@pytest.mark.usefixtures("app_lifespan_stubs", "bound_db_factory")
async def test_data_root_layout_migration_runs_before_every_project_walk(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    staged_project, stale_backup = _seed_stale_project(tmp_path / "staged")
    (staged_project / "source").mkdir()
    source_bytes = "春天来了".encode("gbk")
    (staged_project / "source" / "novel.txt").write_bytes(source_bytes)
    project_dir = DataRootLayout(data_root).projects_dir / staged_project.name

    async def migrate_layout(root: Path, **_kwargs) -> None:
        assert root == data_root.resolve()
        project_dir.parent.mkdir(parents=True, exist_ok=True)
        staged_project.rename(project_dir)

    monkeypatch.setattr(app_module, "migrate_data_root_layout", migrate_layout)
    monkeypatch.setattr("lib.project.project_manager.get_project_manager", lambda: ProjectManager(data_root))
    await _run_startup_maintenance(data_root, monkeypatch)

    migrated_source = (project_dir / "source" / "novel.txt").read_bytes()
    assert migrated_source.decode("utf-8") == "春天来了"
    assert (project_dir / "source" / "raw" / "novel.txt").read_bytes() == source_bytes
    assert (
        json.loads((project_dir / "project.json").read_text(encoding="utf-8"))["schema_version"]
        == CURRENT_SCHEMA_VERSION
    )
    assert not (project_dir / stale_backup.name).exists()
    assert (project_dir / "CLAUDE.md").is_file()


@pytest.mark.usefixtures("app_lifespan_stubs", "bound_db_factory")
async def test_startup_lifespan_does_not_mutate_incompatible_projects_or_delete_backups(tmp_path, monkeypatch):
    """Real app lifespan (source encoding scan + migrations + backup sweep + profile sync) leaves legacy, future and corrupt projects byte-identical."""
    data_root = tmp_path / "data"
    projects_dir = DataRootLayout(data_root).projects_dir
    expired = time.time() - 8 * 86400

    snapshots_before: dict[str, dict[str, bytes]] = {}
    for name, schema_value in (
        ("legacy-v21", 21),
        ("future", CURRENT_SCHEMA_VERSION + 1),
        ("corrupt-str", str(CURRENT_SCHEMA_VERSION)),
    ):
        project_dir = projects_dir / name
        (project_dir / "source").mkdir(parents=True)
        (project_dir / "versions").mkdir(parents=True)
        (project_dir / "project.json").write_text(
            json.dumps({"schema_version": schema_value, "name": name, "content_mode": "narration"}),
            encoding="utf-8",
        )
        (project_dir / "source" / "novel.txt").write_bytes("春天来了".encode("gbk"))
        (project_dir / "versions" / "versions.json").write_text("{}", encoding="utf-8")
        stale_backup = project_dir / "project.json.bak.v20-100000000"
        stale_backup.write_text("v20-recovery-backup", encoding="utf-8")
        os.utime(stale_backup, (expired, expired))
        snapshots_before[name] = _snapshot_tree(project_dir)

    use_project_manager(monkeypatch, ProjectManager(data_root))
    await _run_startup_maintenance(data_root, monkeypatch)

    for name, before in snapshots_before.items():
        project_dir = projects_dir / name
        assert _snapshot_tree(project_dir) == before, f"{name} was mutated during app lifespan"
        assert not (project_dir / "source" / "raw").exists()
        assert not (project_dir / "CLAUDE.md").exists()
        assert not (project_dir / ".agents").exists()
        assert not (project_dir / ".migration_failure.json").exists()


@pytest.mark.usefixtures("app_lifespan_stubs")
async def test_lifespan_keeps_model_references_to_retired_models(monkeypatch, file_db_factory):
    """设置里引用的旧型号启动后原样保留：下线只经目录条目的生命周期提示，启动时不按写死的映射改写。"""
    from lib.config.repository import SystemSettingRepository
    from tests.fakes import bind_session_factory

    references = {
        "text_backend_simple": "grok/grok-4-1-fast-reasoning",
        "default_text_backend": "ark/doubao-seed-2-0-lite-260215",
        "default_image_backend": "gemini-aistudio/gemini-3-pro-image-preview",
    }
    async with file_db_factory() as session:
        repo = SystemSettingRepository(session)
        for key, value in references.items():
            await repo.set(key, value)
        await session.commit()
    stub_lifespan_dependencies(monkeypatch)
    bind_session_factory(monkeypatch, file_db_factory)

    app = app_module.app
    app.state = State()
    async with app_module.lifespan(app):
        pass

    async with file_db_factory() as session:
        repo = SystemSettingRepository(session)
        assert {key: await repo.get(key) for key in references} == references


@pytest.mark.usefixtures("app_lifespan_stubs", "bound_db_factory")
async def test_lifespan_yields_immediately_and_cancels_inflight_slow_maintenance_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Harsh condition: slow I/O + immediate/dropped shutdown while background profile sync is in flight.

    Verifies lifespan yields without blocking on maintenance, signals cooperative cancellation,
    drains the worker thread before exiting, leaves zero unhandled exceptions, and keeps every
    project directory free of corrupt manifests or leftover temp files.
    """
    import asyncio
    import threading

    data_root = tmp_path / "data"
    projects_dir = DataRootLayout(data_root).projects_dir
    project_dirs = []
    for idx in range(12):
        pdir = projects_dir / f"slow-{idx:02d}"
        pdir.mkdir(parents=True)
        (pdir / "project.json").write_text(
            json.dumps({"schema_version": CURRENT_SCHEMA_VERSION, "name": pdir.name, "content_mode": "narration"}),
            encoding="utf-8",
        )
        SQLiteHistory(pdir).create({})
        project_dirs.append(pdir)

    pm = ProjectManager(data_root)
    real_sync_one = pm.sync_agent_profile
    loop = asyncio.get_running_loop()
    in_flight = asyncio.Event()
    worker_exited = threading.Event()
    cleanup_called = False
    synced_count = 0

    def _slow_sync_one(project_dir: Path, **kwargs):
        nonlocal synced_count
        result = real_sync_one(project_dir, **kwargs)
        synced_count += 1
        loop.call_soon_threadsafe(in_flight.set)
        # Simulate slow/old device I/O lag per project
        time.sleep(0.05)
        return result

    real_sync_all = pm.sync_all_agent_profiles

    def _tracked_sync_all(*, stop_event: threading.Event | None = None):
        try:
            return real_sync_all(stop_event=stop_event)
        finally:
            worker_exited.set()

    def _track_cleanup(*_args, **_kwargs):
        nonlocal cleanup_called
        cleanup_called = True

    pm.sync_agent_profile = _slow_sync_one
    pm.sync_all_agent_profiles = _tracked_sync_all

    monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_root))
    monkeypatch.setattr(app_module, "_STARTUP_MAINTENANCE_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(app_module, "_STARTUP_BACKUP_CLEANUP_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(app_module, "cleanup_stale_backups", _track_cleanup)
    use_project_manager(monkeypatch, pm)
    stub_lifespan_dependencies(monkeypatch)

    app = app_module.app
    app.state = State()

    async with app_module.lifespan(app):
        # Lifespan yielded immediately while slow sync has not finished all 12 projects
        assert app.state.startup_maintenance_task is not None
        assert not app.state.startup_maintenance_task.done()
        # Wait until background sync is actively in flight, then drop/shutdown immediately
        async with asyncio.timeout(5.0):
            await in_flight.wait()

    assert worker_exited.is_set()
    assert app.state.startup_maintenance_task is None
    assert 1 <= synced_count < len(project_dirs)
    assert cleanup_called is False

    for pdir in project_dirs:
        assert not list(pdir.glob("*.tmp"))
        manifest_path = pdir / ".arcreel_profile_manifest.json"
        if manifest_path.exists():
            parsed = json.loads(manifest_path.read_text(encoding="utf-8"))
            assert parsed["schema_version"] == 2


async def test_migrate_source_encoding_on_startup_skips_schema_parse_when_marker_exists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Warm restarts skip parsing project.json for projects already marked as migrated."""
    projects_dir = tmp_path / "projects"
    migrated_dir = projects_dir / "already-migrated"
    (migrated_dir / ".arcreel").mkdir(parents=True)
    (migrated_dir / ".arcreel" / "source_encoding_migrated").touch()
    (migrated_dir / "project.json").write_text(
        json.dumps({"schema_version": CURRENT_SCHEMA_VERSION, "name": "already-migrated"}),
        encoding="utf-8",
    )

    pending_dir = projects_dir / "needs-migration"
    (pending_dir / "source").mkdir(parents=True)
    (pending_dir / "project.json").write_text(
        json.dumps({"schema_version": CURRENT_SCHEMA_VERSION, "name": "needs-migration"}),
        encoding="utf-8",
    )
    (pending_dir / "source" / "chapter.txt").write_bytes("你好世界".encode("gbk"))

    inspected: list[str] = []
    real_has_supported = app_module.project_dir_has_supported_schema

    def _spy_has_supported(pdir: Path) -> bool:
        inspected.append(pdir.name)
        return real_has_supported(pdir)

    monkeypatch.setattr(app_module, "project_dir_has_supported_schema", _spy_has_supported)

    summary = await app_module._migrate_source_encoding_on_startup(projects_dir)

    assert inspected == ["needs-migration"]
    assert summary["already-migrated"] == {"skipped": True}
    assert summary["needs-migration"]["migrated"] == ["chapter.txt"]
    assert (pending_dir / "source" / "chapter.txt").read_text(encoding="utf-8") == "你好世界"
