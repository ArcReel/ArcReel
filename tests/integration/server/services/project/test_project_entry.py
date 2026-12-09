import asyncio
import json
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import MIGRATION_FAILURE_CODE, record_migration_failure
from server.agent_toolset.declaration import invoke_declaration
from server.agent_toolset.project_entry import UPLOAD_SOURCE
from server.services.project import entry as entry_module
from server.services.project.content_read import (
    ListProjectFilesRequest,
    ProjectFileRequest,
    list_project_files,
    read_project_file,
)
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


async def test_entry_handlers_create_list_and_upload_a_readable_source(tmp_path: Path) -> None:
    services = _services(tmp_path)
    caller = CallerContext(user_id="test", source="mcp")

    created = await create_project(
        ToolRequest(
            CreateProjectToolRequest(
                name="demo",
                title="Demo",
                content_mode="narration",
                generation_mode="storyboard",
            )
        ),
        caller,
        services,
    )
    projects = await list_projects(ToolRequest(NoArguments()), caller, services)
    scope = ProjectScope(project_name="demo", data_root=services.projects.data_root)
    uploaded = await upload_source(
        ToolRequest(UploadSourceRequest(filename="novel.txt", content="第一章\n你好")),
        scope,
        caller,
        services,
    )
    source_files = await list_project_files(
        ToolRequest(ListProjectFilesRequest(scope="source")), scope, caller, services
    )
    source_text = await read_project_file(
        ToolRequest(ProjectFileRequest(path="source/novel.txt")), scope, caller, services
    )

    assert created.problem is None
    assert created.value is not None
    assert created.value["name"] == "demo"
    assert projects.value == [
        {
            "name": "demo",
            "title": "Demo",
            "content_mode": "narration",
            "generation_mode": "storyboard",
        }
    ]
    assert uploaded.value == {
        "confirmation_required": False,
        "filename": "novel.txt",
        "path": "source/novel.txt",
        "original_filename": "novel.txt",
        "original_kept": False,
        "used_encoding": "utf-8",
        "chapter_count": 0,
    }
    assert source_files.value is not None
    assert [entry.path for entry in source_files.value.files] == ["source/novel.txt"]
    assert source_text.value is not None
    assert source_text.value.path == "source/novel.txt"
    assert source_text.value.content == "第一章\n你好"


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


async def test_entry_handlers_return_typed_problems(tmp_path: Path) -> None:
    services = _services(tmp_path)
    caller = CallerContext(user_id="test", source="session_mcp")

    missing = await upload_source(
        ToolRequest(UploadSourceRequest(filename="novel.txt", content="hello")),
        ProjectScope(project_name="missing", data_root=services.projects.data_root),
        caller,
        services,
    )

    assert missing.problem is not None
    assert missing.problem.code == "project_not_found"


@pytest.mark.parametrize(
    ("filename", "expected_code"),
    [
        ("../novel.txt", "invalid_request"),
        (".secret.txt", "invalid_request"),
        ("novel.pdf", "unsupported_format"),
    ],
)
async def test_upload_source_rejects_unsafe_or_non_text_filenames(
    tmp_path: Path, filename: str, expected_code: str
) -> None:
    services = _services(tmp_path)
    services.projects.create_project("demo")
    services.projects.create_project_metadata("demo", "Demo")
    caller = CallerContext(user_id="test", source="mcp")

    outcome = await upload_source(
        ToolRequest(UploadSourceRequest(filename=filename, content="hello")),
        ProjectScope(project_name="demo", data_root=services.projects.data_root),
        caller,
        services,
    )

    assert outcome.problem is not None
    assert outcome.problem.code == expected_code


async def test_upload_source_rejects_symlinked_source_directory(tmp_path: Path) -> None:
    services = _services(tmp_path)
    project_dir = services.projects.create_project("demo")
    services.projects.create_project_metadata("demo", "Demo")
    source_dir = project_dir / "source"
    source_dir.rmdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    source_dir.symlink_to(outside, target_is_directory=True)

    outcome = await upload_source(
        ToolRequest(UploadSourceRequest(filename="novel.txt", content="hello")),
        ProjectScope(project_name="demo", data_root=services.projects.data_root),
        CallerContext(user_id="test", source="mcp"),
        services,
    )

    assert outcome.problem is not None
    assert outcome.problem.code == "invalid_request"
    assert not (outside / "novel.txt").exists()


async def test_upload_source_respects_migration_failure_gate(tmp_path: Path) -> None:
    services = _services(tmp_path)
    project_dir = services.projects.create_project("demo")
    record_migration_failure(project_dir, ValueError("repair required"), schema_version=7)

    outcome = await invoke_declaration(
        UPLOAD_SOURCE,
        {"filename": "novel.txt", "content": "hello"},
        ProjectScope(project_name="demo", data_root=services.projects.data_root),
        CallerContext(user_id="test", source="mcp"),
        services,
    )

    assert outcome.problem is not None
    assert outcome.problem.code == MIGRATION_FAILURE_CODE
    assert not (project_dir / "source" / "novel.txt").exists()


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


async def test_upload_source_closes_temporary_file_before_loading(tmp_path: Path, monkeypatch) -> None:
    services, scope = _uploadable_project(tmp_path)
    tracked: dict[str, object] = {}
    original_temp = entry_module.tempfile.NamedTemporaryFile
    original_load = entry_module.SourceLoader.load

    def tracked_temp(*args, **kwargs):
        handle = original_temp(*args, **kwargs)
        tracked["handle"] = handle
        tracked["path"] = Path(handle.name)
        return handle

    def checked_load(*args, **kwargs):
        assert tracked["handle"].closed
        return original_load(*args, **kwargs)

    monkeypatch.setattr(entry_module.tempfile, "NamedTemporaryFile", tracked_temp)
    monkeypatch.setattr(entry_module.SourceLoader, "load", staticmethod(checked_load))

    uploaded = await upload_source(
        ToolRequest(UploadSourceRequest(filename="novel.txt", content="hello")),
        scope,
        CallerContext(user_id="test", source="session_mcp"),
        services,
    )

    assert uploaded.value is not None
    assert uploaded.value["path"] == "source/novel.txt"
    assert not tracked["path"].exists()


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


def test_create_project_request_rejects_mode_specific_fields_before_writing(tmp_path: Path) -> None:
    services = _services(tmp_path)

    with pytest.raises(ValidationError, match=r"target_duration 与 brief 仅广告/短片项目可用"):
        CreateProjectToolRequest(name="demo", content_mode="narration", target_duration=30)

    assert services.projects.list_projects() == []


async def test_upload_source_registers_whole_source_files_and_own_source_episodes(tmp_path: Path) -> None:
    services = _services(tmp_path)
    caller = CallerContext(user_id="test", source="mcp")
    await create_project(
        ToolRequest(
            CreateProjectToolRequest(name="demo", title="Demo", content_mode="narration", generation_mode="storyboard")
        ),
        caller,
        services,
    )
    scope = ProjectScope(project_name="demo", data_root=services.projects.data_root)

    async def upload(**fields: Any) -> Any:
        return await upload_source(ToolRequest(UploadSourceRequest(**fields)), scope, caller, services)

    whole = await upload(filename="novel.txt", content="第一章\n整本")
    first = await upload(filename="第一集.txt", content="第一集原文", role="episode")
    second = await upload(filename="第二集.txt", content="第二集原文", role="episode")
    reserved = await upload(filename="episode_3.txt", content="整本的一部分")
    blank = await upload(filename="空.txt", content="  ", role="episode")

    assert whole.problem is None
    assert first.value is not None
    assert first.value["episode_id"] == 1
    assert second.value is not None
    assert second.value["path"] == "source/episode_2.txt"
    assert reserved.problem is not None
    assert blank.problem is not None
    project = services.projects.load_project("demo")
    assert project["whole_source_files"] == [{"source_file": "source/novel.txt"}]
    assert [(entry["episode"], entry["source_origin"]) for entry in project["episodes"]] == [(1, "own"), (2, "own")]
    project_dir = services.projects.get_project_path("demo")
    assert (project_dir / "source" / "episode_1.txt").read_text(encoding="utf-8") == "第一集原文"
    assert not (project_dir / "source" / "episode_3.txt").exists()


async def test_upload_source_records_the_source_kind_for_drama_projects(tmp_path: Path) -> None:
    services = _services(tmp_path)
    caller = CallerContext(user_id="test", source="mcp")
    await create_project(
        ToolRequest(
            CreateProjectToolRequest(name="demo", title="Demo", content_mode="drama", generation_mode="storyboard")
        ),
        caller,
        services,
    )
    scope = ProjectScope(project_name="demo", data_root=services.projects.data_root)

    async def upload(**fields: Any) -> Any:
        return await upload_source(ToolRequest(UploadSourceRequest(**fields)), scope, caller, services)

    assert (await upload(filename="剧本.txt", content="第一场", source_kind="screenplay")).problem is None
    assert (await upload(filename="小说.txt", content="第一章")).problem is None
    assert (
        await upload(filename="番外.txt", content="番外原文", role="episode", source_kind="screenplay")
    ).problem is None

    project = services.projects.load_project("demo")
    assert "source_kind" not in project
    assert [item["source_kind"] for item in project["whole_source_files"]] == ["screenplay", "novel"]
    assert project["episodes"][0]["source_kind"] == "screenplay"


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


async def test_upload_source_rejects_underscore_whole_source_before_writing(tmp_path: Path) -> None:
    """整本源文上传前须按 is_whole_source_file_path 校验，拒绝下划线前缀且不写盘。"""
    from server.services.project.entry import UploadSourceRequest, upload_source

    services = _services(tmp_path)
    services.projects.create_project("demo")
    services.projects.create_project_metadata("demo", "Demo")
    scope = ProjectScope(project_name="demo", data_root=services.projects.data_root)
    caller = CallerContext(user_id="test", source="mcp")

    bad = await upload_source(
        ToolRequest(UploadSourceRequest(filename="_novel.txt", content="正文内容", role="whole_source")),
        scope,
        caller,
        services,
    )
    assert bad.problem is not None
    assert bad.problem.code == "invalid_request"
    assert not (services.projects.get_project_path("demo") / "source" / "_novel.txt").exists()

    ok = await upload_source(
        ToolRequest(UploadSourceRequest(filename="novel.txt", content="正文内容", role="whole_source")),
        scope,
        caller,
        services,
    )
    assert ok.problem is None
    assert (services.projects.get_project_path("demo") / "source" / "novel.txt").is_file()


async def test_get_episode_script_missing_file_omits_host_path(tmp_path: Path) -> None:
    """缺失正式剧本时返回 file_not_found 与纯文件名指引，不得暴露宿主机绝对路径。"""
    from server.services.project.content_read import EpisodeScriptRequest, get_episode_script

    services = _services(tmp_path)
    services.projects.create_project("demo")
    services.projects.create_project_metadata("demo", "Demo")
    scope = ProjectScope(project_name="demo", data_root=services.projects.data_root)
    caller = CallerContext(user_id="test", source="mcp")

    outcome = await get_episode_script(
        ToolRequest(EpisodeScriptRequest(script="episode_99.json")),
        scope,
        caller,
        services,
    )
    assert outcome.problem is not None
    assert outcome.problem.code == "file_not_found"
    assert "episode_99.json" in outcome.problem.detail
    assert str(tmp_path) not in outcome.problem.detail


async def test_patch_project_invalid_overview_field_type_returns_invalid_request(tmp_path: Path) -> None:
    """overview 字段类型校验失败须返回 invalid_request 与字段提示，而非内部错误。"""
    from server.services.project.repair import PatchProjectRequest, patch_project

    services = _services(tmp_path)
    services.projects.create_project("demo")
    services.projects.create_project_metadata("demo", "Demo")
    scope = ProjectScope(project_name="demo", data_root=services.projects.data_root)
    caller = CallerContext(user_id="test", source="mcp")

    outcome = await patch_project(
        ToolRequest(PatchProjectRequest(overview={"synopsis": 1})),
        scope,
        caller,
        services,
    )
    assert outcome.problem is not None
    assert outcome.problem.code == "invalid_request"
    assert "synopsis" in outcome.problem.detail
