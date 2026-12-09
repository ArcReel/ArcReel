import asyncio
import json
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import record_migration_failure
from server.services.project import entry as entry_module
from server.services.project.entry import (
    CreateProjectToolRequest,
    UploadSourceRequest,
    create_project,
    list_projects,
    upload_source,
)
from server.services.runtime import CallerContext, NoArguments, ProjectScope, Services, ToolRequest


class _Unused:
    pass


def _services(tmp_path: Path) -> Services:
    return Services(
        projects=ProjectManager(tmp_path / "projects"),
        workflow_planner=_Unused(),
        capabilities=_Unused(),
    )


async def test_create_project_rolls_back_when_metadata_initialization_fails(tmp_path: Path) -> None:
    class FailingMetadataProjectManager(ProjectManager):
        def create_project_metadata(self, *_args, **_kwargs):
            raise OSError("disk full")

    projects_root = tmp_path / "projects"
    services = Services(
        projects=FailingMetadataProjectManager(projects_root),
        workflow_planner=_Unused(),
        capabilities=_Unused(),
    )
    request = ToolRequest(
        CreateProjectToolRequest(
            name="demo",
            title="Demo",
            content_mode="narration",
            generation_mode="storyboard",
        )
    )

    failed = await create_project(request, CallerContext(user_id="test", source="mcp"), services)

    assert failed.problem is not None
    assert failed.problem.code == "internal_error"
    assert not (projects_root / "demo").exists()
    ProjectManager(projects_root).create_project("demo")


async def test_create_project_settles_publication_before_propagating_cancellation(tmp_path: Path) -> None:
    started = threading.Event()
    release = threading.Event()

    class BlockingMetadataProjectManager(ProjectManager):
        def create_project_metadata(self, *args, **kwargs):
            started.set()
            release.wait()
            return super().create_project_metadata(*args, **kwargs)

    projects = BlockingMetadataProjectManager(tmp_path / "projects")
    services = Services(
        projects=projects,
        workflow_planner=_Unused(),
        capabilities=_Unused(),
    )
    caller = CallerContext(user_id="test", source="mcp")
    creation = asyncio.create_task(
        create_project(
            ToolRequest(CreateProjectToolRequest(name="demo", title="Demo")),
            caller,
            services,
        )
    )
    try:
        assert await asyncio.to_thread(started.wait, 10)
        assert not projects.project_exists("demo")
        listed = await list_projects(ToolRequest(NoArguments()), caller, services)
        assert listed.value == []
        creation.cancel()
        await asyncio.sleep(0)
        assert not creation.done()
    finally:
        release.set()
        creation_results = await asyncio.wait_for(asyncio.gather(creation, return_exceptions=True), timeout=10)

    assert isinstance(creation_results[0], asyncio.CancelledError)
    assert projects.project_exists("demo")


async def test_list_projects_does_not_persist_readonly_migrations(tmp_path: Path) -> None:
    services = _services(tmp_path)
    services.projects.create_project("demo")
    services.projects.create_project_metadata("demo", "Demo")
    project_file = services.projects.get_project_path("demo") / "project.json"
    legacy = json.loads(project_file.read_text(encoding="utf-8"))
    legacy["style"] = "Anime"
    legacy.pop("style_template_id", None)
    project_file.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    before = project_file.read_bytes()

    outcome = await list_projects(
        ToolRequest(NoArguments()),
        CallerContext(user_id="test", source="mcp"),
        services,
    )

    assert outcome.problem is None
    assert outcome.value
    assert outcome.value[0]["name"] == "demo"
    assert project_file.read_bytes() == before


async def test_upload_source_settles_write_before_propagating_cancellation(tmp_path: Path) -> None:
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    class BlockingSourceProjectManager(ProjectManager):
        @contextmanager
        def locked_source_mutation(self, project_name: str) -> Generator[Path]:
            with super().locked_source_mutation(project_name) as source_dir:
                started.set()
                release.wait()
                try:
                    yield source_dir
                finally:
                    finished.set()

    projects = BlockingSourceProjectManager(tmp_path / "projects")
    projects.create_project("demo")
    projects.create_project_metadata("demo", "Demo")
    services = Services(
        projects=projects,
        workflow_planner=_Unused(),
        capabilities=_Unused(),
    )
    task = asyncio.create_task(
        upload_source(
            ToolRequest(UploadSourceRequest(filename="novel.txt", content="hello")),
            ProjectScope(project_name="demo", data_root=projects.data_root),
            CallerContext(user_id="test", source="mcp"),
            services,
        )
    )
    try:
        assert await asyncio.to_thread(started.wait, 10)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
        task_results = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=10)

    assert isinstance(task_results[0], asyncio.CancelledError)
    assert finished.is_set()
    assert (projects.get_project_path("demo") / "source" / "novel.txt").read_text() == "hello"


def _uploadable_project(tmp_path: Path) -> tuple[Services, ProjectScope]:
    services = _services(tmp_path)
    services.projects.create_project("demo")
    services.projects.create_project_metadata("demo", "Demo")
    return services, ProjectScope(project_name="demo", data_root=services.projects.data_root)


async def test_upload_source_cleans_temporary_file_when_write_fails(tmp_path: Path, monkeypatch) -> None:
    services, scope = _uploadable_project(tmp_path)
    tracked: dict[str, Path] = {}
    original_temp = entry_module.tempfile.NamedTemporaryFile

    class FailingWrite:
        def __init__(self, *args, **kwargs):
            self.handle = original_temp(*args, **kwargs)
            self.name = self.handle.name
            tracked["path"] = Path(self.name)

        def __enter__(self):
            self.handle.__enter__()
            return self

        def __exit__(self, *args):
            return self.handle.__exit__(*args)

        def write(self, _content: bytes) -> None:
            raise OSError("disk full")

        def flush(self) -> None:
            self.handle.flush()

    monkeypatch.setattr(entry_module.tempfile, "NamedTemporaryFile", FailingWrite)

    uploaded = await upload_source(
        ToolRequest(UploadSourceRequest(filename="novel.txt", content="hello")),
        scope,
        CallerContext(user_id="test", source="session_mcp"),
        services,
    )

    assert uploaded.problem is not None
    assert not tracked["path"].exists()


async def test_reset_episode_planning_settles_real_write_before_propagating_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """取消 reset_episode_planning 时，已进入真实落盘阶段的事务必须写完再传播 CancelledError。"""
    from server.services.episodes.planning import ResetEpisodePlanningRequest, reset_episode_planning
    from tests.factories import register_project_sources

    services = _services(tmp_path)
    services.projects.create_project("demo")
    services.projects.create_project_metadata("demo", "Demo")
    register_project_sources(services.projects, "demo", whole_source={"novel.txt": "第一章。\n"})
    project_path = services.projects.get_project_path("demo")
    (project_path / "source" / "episode_1.txt").write_text("第一章。\n", encoding="utf-8")
    project = services.projects.load_project("demo")
    project["episodes"] = [
        {
            "episode": 1,
            "title": "EP1",
            "script_file": "scripts/episode_1.json",
            "source_origin": "whole_source",
            "source_range": {"source_file": "source/novel.txt", "start": 0, "end": len("第一章。\n")},
            "ledger_status": "planned",
        }
    ]
    services.projects.save_project("demo", project)
    scope = ProjectScope(project_name="demo", data_root=services.projects.data_root)
    caller = CallerContext(user_id="test", source="mcp")

    import lib.project.project_store as project_store_module

    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    orig_write = project_store_module.atomic_write_json

    def _pausing_write(path: Path, data: Any) -> None:
        if path.name == "project.json" and not started.is_set():
            started.set()
            release.wait(timeout=10)
            orig_write(path, data)
            finished.set()
            return
        orig_write(path, data)

    monkeypatch.setattr(project_store_module, "atomic_write_json", _pausing_write)
    task = asyncio.create_task(
        reset_episode_planning(ToolRequest(ResetEpisodePlanningRequest()), scope, caller, services)
    )
    try:
        assert await asyncio.to_thread(started.wait, 10)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
        results = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=10)

    assert isinstance(results[0], asyncio.CancelledError)
    assert finished.is_set()
    assert services.projects.load_project("demo")["episodes"] == []


async def test_rename_asset_settles_real_write_before_propagating_cancellation(
    tmp_path: Path, file_db_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """取消 rename_asset 时，已进入真实 project.json 原子写的重命名事务必须落盘再传播 CancelledError。"""
    import lib.project.asset_operations as asset_ops_module
    from server.services.assets.project_assets import RenameAssetRequest, rename_asset

    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo")
    pm.add_character("demo", "Alice", "old")
    services = Services(projects=pm, workflow_planner=_Unused(), capabilities=_Unused(), sessions=file_db_factory)
    scope = ProjectScope(project_name="demo", data_root=pm.data_root)
    caller = CallerContext(user_id="test", source="mcp")

    started = threading.Event()
    release = threading.Event()
    orig_write = asset_ops_module.atomic_write_json

    def _pausing_write(path: Path, data: Any) -> None:
        if path.name == "project.json" and not started.is_set():
            started.set()
            release.wait(timeout=10)
        orig_write(path, data)

    monkeypatch.setattr(asset_ops_module, "atomic_write_json", _pausing_write)
    task = asyncio.create_task(
        rename_asset(
            ToolRequest(RenameAssetRequest(table="characters", old_name="Alice", new_name="Alicia")),
            scope,
            caller,
            services,
        )
    )
    try:
        assert await asyncio.to_thread(started.wait, 10)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
        results = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=10)

    assert isinstance(results[0], asyncio.CancelledError)
    chars = pm.load_project("demo")["characters"]
    assert "Alicia" in chars
    assert "Alice" not in chars


async def test_retry_project_migration_settles_real_clear_before_propagating_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """取消 retry_project_migration 时，真实迁移收尾清理必须完成后再传播 CancelledError。"""
    import lib.project.project_migrations.runner as runner_module
    from lib.project.project_migration_failure import load_migration_failure
    from server.services.project.repair import retry_project_migration

    services = _services(tmp_path)
    services.projects.create_project("demo")
    services.projects.create_project_metadata("demo", "Demo")
    project_dir = services.projects.get_project_path("demo")
    record_migration_failure(project_dir, ValueError("transient schema failure"), schema_version=22)
    assert load_migration_failure(project_dir) is not None

    scope = ProjectScope(project_name="demo", data_root=services.projects.data_root)
    caller = CallerContext(user_id="test", source="mcp")
    started = threading.Event()
    release = threading.Event()
    orig_clear = runner_module.clear_migration_failure

    def _pausing_clear(target_dir: Path) -> None:
        if not started.is_set():
            started.set()
            release.wait(timeout=10)
        orig_clear(target_dir)

    monkeypatch.setattr(runner_module, "clear_migration_failure", _pausing_clear)
    task = asyncio.create_task(retry_project_migration(ToolRequest(NoArguments()), scope, caller, services))
    try:
        assert await asyncio.to_thread(started.wait, 10)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
        results = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=10)

    assert isinstance(results[0], asyncio.CancelledError)
    assert load_migration_failure(project_dir) is None
