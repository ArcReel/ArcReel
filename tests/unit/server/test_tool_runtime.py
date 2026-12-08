from __future__ import annotations

import ast
import asyncio
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import ClassVar

import pytest

from lib.catalog.errors import ModelNotInCatalogError
from lib.generation.generation_queue import ActiveTaskRequestConflict
from lib.infra.async_thread import run_sync_transaction
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import ProjectMigrationError
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.workflow.workflow_plan import WorkflowPlanRequest, build_workflow_plan
from lib.workflow.workflow_state import WorkflowStatus
from server import text_generation as shared_text_generation
from server import tool_runtime
from server.tool_runtime import (
    CallerContext,
    EpisodeScriptRequest,
    GenerationBatchToolRequest,
    ListProjectFilesRequest,
    ModelCapabilitiesRequest,
    NoArguments,
    PatchEpisodeMetaRequest,
    PatchEpisodeScriptRequest,
    ProjectFileRequest,
    ProjectScope,
    ScriptPlanContentRequest,
    Services,
    ToolRequest,
    get_episode_script,
    get_generation_batch,
    get_model_capabilities,
    get_project_content,
    get_script_plan_content,
    get_workflow_plan,
    list_project_files,
    patch_episode_meta,
    patch_episode_script,
    read_project_file,
)


class _Projects:
    def __init__(self, project: dict):
        self.project = project
        self.load_script_threads: list[int] = []
        self.project_loads = 0

    def get_project_path(self, name: str) -> Path:
        assert name == "demo"
        return Path("/projects/demo")

    def load_project(self, name: str) -> dict:
        assert name == "demo"
        self.project_loads += 1
        return self.project

    def load_script(self, name: str, script: str) -> dict:
        assert name == "demo"
        assert script == "episode_1.json"
        self.load_script_threads.append(threading.get_ident())
        return {"episode": 1, "segments": []}


class _Planner:
    def __init__(self, status: WorkflowStatus):
        self.status = status

    async def get_plan(
        self,
        project_name: str,
        request: WorkflowPlanRequest,
        *,
        user_id: str,
        queue=None,
        config_resolver=None,
    ):
        assert project_name == "demo"
        assert user_id == "u1"
        return build_workflow_plan(self.status)


class _Capabilities:
    pass


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        imported
        for node in ast.walk(tree)
        for imported in (
            [node.module]
            if isinstance(node, ast.ImportFrom) and node.module
            else [alias.name for alias in node.names]
            if isinstance(node, ast.Import)
            else []
        )
    }


def _status() -> WorkflowStatus:
    return WorkflowStatus.model_validate(
        {
            "project_revision": "sha256-v1:project",
            "source_revision": None,
            "project": {"content_mode": "ad", "generation_mode": "storyboard", "grid_storyboard": False},
            "target": {
                "episode": 1,
                "script": "scripts/episode_1.json",
                "script_filename": "episode_1.json",
                "source": "source/episode_1.txt",
            },
            "content": None,
            "blockers": [],
            "gates": {"script_plan_review": {"state": "not_applicable", "revision": None}},
            "artifacts": {
                "asset_sheets": {},
                "script_plan": {"state": "not_applicable"},
                "script": {"state": "missing"},
                "storyboards": {"current_ids": [], "stale_ids": [], "missing_ids": []},
                "videos": {"current_ids": [], "stale_ids": [], "missing_ids": []},
                "audio": {"state": "not_applicable", "current_ids": [], "stale_ids": [], "missing_ids": []},
            },
            "next_action": {"type": "generate_script", "reason": "script missing"},
        }
    )


async def test_workflow_plan_returns_typed_domain_outcome() -> None:
    project = {"generation_mode": "storyboard"}
    outcome = await get_workflow_plan(
        ToolRequest(WorkflowPlanRequest(episode_id=1)),
        ProjectScope("demo", Path("/projects")),
        CallerContext(user_id="u1", source="session_mcp"),
        Services(projects=_Projects(project), workflow_planner=_Planner(_status()), capabilities=_Capabilities()),
    )

    assert outcome.problem is None
    assert outcome.value is not None
    assert outcome.value.status.target is not None
    assert outcome.value.status.target.episode == 1


async def test_video_capabilities_returns_typed_domain_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    from server import tool_runtime

    expected = {
        "provider_id": "fake",
        "model": "video-1",
        "supported_durations": [4, 6],
        "end_frame_unit_durations": {
            "without_end_frame": [4, 6],
            "with_end_frame": [4, 6],
            "excluded": {},
            "problem": None,
        },
        "duration_constraints": {
            "resolution": None,
            "uses_reference_images": False,
            "allowed": [4, 6],
            "excluded": {},
        },
    }
    monkeypatch.setattr(tool_runtime, "resolve_agent_video_capabilities", AsyncMock(return_value=dict(expected)))
    project = {"generation_mode": "storyboard", "content_mode": "drama"}
    projects = _Projects(project)
    outcome = await get_model_capabilities(
        ToolRequest(ModelCapabilitiesRequest(media_type="video")),
        ProjectScope("demo", Path("/projects")),
        CallerContext(user_id="u1", source="session_mcp"),
        Services(projects=projects, workflow_planner=_Planner(_status()), capabilities=_Capabilities()),
    )

    assert outcome.problem is None
    assert outcome.value == {"media_type": "video", "video": expected}
    assert projects.project_loads == 1


async def test_video_capabilities_model_not_in_catalog_guides_reselect(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    from server import tool_runtime

    monkeypatch.setattr(
        tool_runtime,
        "resolve_agent_video_capabilities",
        AsyncMock(side_effect=ModelNotInCatalogError(provider_id="ark", model_id="old-video", media_type="video")),
    )

    outcome = await get_model_capabilities(
        ToolRequest(ModelCapabilitiesRequest(media_type="video")),
        ProjectScope("demo", Path("/projects")),
        CallerContext(user_id="u1", source="session_mcp"),
        Services(
            projects=_Projects({"generation_mode": "storyboard"}),
            workflow_planner=_Planner(_status()),
            capabilities=_Capabilities(),
        ),
    )

    assert outcome.problem is not None
    assert outcome.problem.code == "model_not_in_provider_catalog"
    assert outcome.problem.action == "configure_provider"
    assert outcome.problem.params == {"provider": "ark", "model": "old-video"}


async def test_generation_batch_remains_readable_when_project_migration_is_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _MigrationBlockedProjects(_Projects):
        def get_project_path(self, name: str) -> Path:
            assert name == "demo"
            return Path("/projects/demo")

    class _Queue:
        calls: ClassVar[list[dict]] = []

        async def get_generation_batch(self, **kwargs):
            self.calls.append(kwargs)
            return {"batch_id": "batch-1", "done": False}

    def _blocked_resolver(*_args):
        raise ProjectMigrationError("project schema is outdated")

    monkeypatch.setattr(tool_runtime, "active_artifact_currency_resolver", _blocked_resolver)
    queue = _Queue()
    outcome = await get_generation_batch(
        ToolRequest(GenerationBatchToolRequest(batch_id="batch-1")),
        ProjectScope("demo", Path("/projects")),
        CallerContext(user_id="u1", source="mcp"),
        Services(
            projects=_MigrationBlockedProjects({}),
            workflow_planner=_Planner(_status()),
            capabilities=_Capabilities(),
            queue=queue,
        ),
    )

    assert outcome.value == {"batch_id": "batch-1", "done": False}
    assert queue.calls == [
        {
            "project_name": "demo",
            "batch_id": "batch-1",
            "user_id": "u1",
            "resolver": None,
        }
    ]


async def test_text_task_service_registration_is_cleaned_when_batch_read_fails() -> None:
    async def waiter(**_kwargs):
        pytest.fail("batch read should fail before waiting")

    class _Queue:
        async def get_active_tasks_for_resources(self, **_kwargs):
            return []

        async def create_generation_batch(self, **_kwargs):
            return "batch-1"

        async def is_worker_online(self, **_kwargs):
            return True

        async def enqueue_task(self, **_kwargs):
            return {"task_id": "task-1", "deduped": False}

        async def mark_generation_batch_submitted(self, **_kwargs):
            return None

        async def get_generation_batch(self, **_kwargs):
            assert tool_runtime._TEXT_BATCH_SERVICES["batch-1"][1] is services
            raise RuntimeError("database unavailable")

        async def delete_fresh_generation_batch(self, **_kwargs):
            raise OSError("cleanup database unavailable")

    services = Services(
        projects=_Projects({}),
        workflow_planner=_Planner(_status()),
        capabilities=_Capabilities(),
        queue=_Queue(),
    )

    with pytest.raises(RuntimeError, match="database unavailable") as exc_info:
        await tool_runtime._submit_text_task(
            task_type="text_episode_script",
            operation="generate_episode_script",
            unit_id="episode-1",
            payload={},
            scope=ProjectScope("demo", Path("/projects")),
            caller=CallerContext(user_id="u1", source="session_mcp", batch_waiter=waiter),
            services=services,
        )

    assert "batch-1" not in tool_runtime._TEXT_BATCH_SERVICES
    assert exc_info.value.__notes__ == ["fresh batch cleanup also failed: cleanup database unavailable"]


async def test_mcp_dedupe_does_not_remove_embedded_text_task_registration() -> None:
    class _Queue:
        async def get_active_tasks_for_resources(self, **_kwargs):
            return []

        async def create_generation_batch(self, **_kwargs):
            return "batch-2"

        async def is_worker_online(self, **_kwargs):
            return True

        async def enqueue_task(self, **_kwargs):
            return {"task_id": "task-shared", "deduped": True}

        async def mark_generation_batch_submitted(self, **_kwargs):
            return None

        async def get_generation_batch(self, **_kwargs):
            return {"batch_id": "batch-2", "done": False}

    owner = (
        ProjectScope("demo", Path("/projects")),
        Services(projects=_Projects({}), workflow_planner=_Planner(_status()), capabilities=_Capabilities()),
    )
    services = Services(
        projects=_Projects({}),
        workflow_planner=_Planner(_status()),
        capabilities=_Capabilities(),
        queue=_Queue(),
    )
    tool_runtime._TEXT_BATCH_SERVICES["batch-owner"] = owner
    try:
        outcome = await tool_runtime._submit_text_task(
            task_type="text_episode_script",
            operation="generate_episode_script",
            unit_id="episode-1",
            payload={},
            scope=ProjectScope("demo", Path("/projects")),
            caller=CallerContext(user_id="u1", source="mcp"),
            services=services,
        )

        assert outcome.value == {"batch_id": "batch-2", "done": False}
        assert tool_runtime._TEXT_BATCH_SERVICES["batch-owner"] is owner
    finally:
        tool_runtime._TEXT_BATCH_SERVICES.pop("batch-owner", None)


async def test_text_task_batch_services_are_available_before_enqueue_returns() -> None:
    claimed_during_enqueue: list[tuple[ProjectScope, Services] | None] = []

    async def waiter(**_kwargs):
        return None

    class _Queue:
        async def get_active_tasks_for_resources(self, **_kwargs):
            return []

        async def create_generation_batch(self, **_kwargs):
            return "batch-race"

        async def is_worker_online(self, **_kwargs):
            return True

        async def enqueue_task(self, **kwargs):
            claimed_during_enqueue.append(tool_runtime._TEXT_BATCH_SERVICES.pop(kwargs["batch_id"], None))
            return {"task_id": "task-race", "deduped": False}

        async def mark_generation_batch_submitted(self, **_kwargs):
            return None

        async def get_generation_batch(self, **_kwargs):
            return {"batch_id": "batch-race", "done": True}

        async def get_task(self, _task_id: str):
            return {
                "task_id": "task-race",
                "status": "succeeded",
                "result": {"message": "ok"},
            }

    scope = ProjectScope("demo", Path("/projects"))
    services = Services(
        projects=_Projects({}),
        workflow_planner=_Planner(_status()),
        capabilities=_Capabilities(),
        queue=_Queue(),
    )

    outcome = await tool_runtime._submit_text_task(
        task_type="text_episode_script",
        operation="generate_episode_script",
        unit_id="episode-1",
        payload={},
        scope=scope,
        caller=CallerContext(user_id="u1", source="session_mcp", batch_waiter=waiter),
        services=services,
    )

    assert outcome.problem is None
    assert claimed_during_enqueue == [(scope, services)]
    assert "batch-race" not in tool_runtime._TEXT_BATCH_SERVICES


async def test_text_task_conflict_deletes_the_unassociated_batch() -> None:
    class _Queue:
        deleted: ClassVar[list[tuple[str, str, str]]] = []

        async def get_active_tasks_for_resources(self, **_kwargs):
            return []

        async def create_generation_batch(self, **_kwargs):
            return "orphan-batch"

        async def is_worker_online(self, **_kwargs):
            return True

        async def enqueue_task(self, **_kwargs):
            raise ActiveTaskRequestConflict(resource_id="episode-1", existing_task_id="task-existing")

        async def delete_fresh_generation_batch(self, *, project_name, batch_id, user_id):
            self.deleted.append((project_name, batch_id, user_id))
            return 1

    queue = _Queue()
    outcome = await tool_runtime._submit_text_task(
        task_type="text_episode_script",
        operation="generate_episode_script",
        unit_id="episode-1",
        payload={},
        scope=ProjectScope("demo", Path("/projects")),
        caller=CallerContext(user_id="u1", source="mcp"),
        services=Services(
            projects=_Projects({}),
            workflow_planner=_Planner(_status()),
            capabilities=_Capabilities(),
            queue=queue,
        ),
    )

    assert outcome.problem is not None
    assert outcome.problem.code == "generation_active_task_conflict"
    assert queue.deleted == [("demo", "orphan-batch", "u1")]


async def test_patch_episode_script_returns_typed_revision_conflict() -> None:
    project = {"generation_mode": "storyboard"}
    projects = _Projects(project)
    caller_thread = threading.get_ident()
    outcome = await patch_episode_script(
        ToolRequest(
            PatchEpisodeScriptRequest.model_validate(
                {
                    "script": "episode_1.json",
                    "base_revision": "sha256-v1:" + "0" * 64,
                    "operations": [{"op": "remove", "id": "E1S01"}],
                }
            )
        ),
        ProjectScope("demo", Path("/projects")),
        CallerContext(user_id="u1", source="session_mcp"),
        Services(projects=projects, workflow_planner=_Planner(_status()), capabilities=_Capabilities()),
    )

    assert outcome.problem is None
    assert outcome.value is not None
    assert outcome.value.problems[0].code == "revision_conflict"
    assert projects.load_script_threads
    assert all(thread != caller_thread for thread in projects.load_script_threads)


async def test_sync_transaction_finishes_worker_before_propagating_cancellation() -> None:
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def transaction() -> None:
        started.set()
        release.wait()
        finished.set()

    task = asyncio.create_task(run_sync_transaction(transaction))
    try:
        assert await asyncio.to_thread(started.wait, 1)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
        task_results = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=1)

    assert isinstance(task_results[0], asyncio.CancelledError)
    assert finished.is_set()


@pytest.mark.parametrize("module", [shared_text_generation], ids=lambda module: module.__name__)
def test_shared_text_and_draft_handlers_stay_host_independent(module) -> None:
    path = Path(module.__file__)
    shared_imports = _imported_modules(path)

    assert "claude_agent_sdk" not in shared_imports
    assert not any(
        name.startswith(("server.agent_runtime", "server.agent_toolset.embedded", "server.agent_toolset.remote"))
        for name in shared_imports
    )
    assert '"is_error"' not in path.read_text(encoding="utf-8")


async def test_patch_episode_meta_returns_typed_domain_outcome(tmp_path: Path, monkeypatch) -> None:
    from lib.project.project_manager import ProjectManager

    projects = ProjectManager(tmp_path / "projects")
    projects.create_project("demo")
    projects.create_project_metadata("demo", "Demo", "", "narration")
    projects.save_script("demo", {"title": "旧标题", "segments": []}, "episode_1.json", validate=False)
    services = Services(projects=projects, workflow_planner=_Planner(_status()), capabilities=_Capabilities())
    caller_thread = threading.get_ident()
    mutation_threads: list[int] = []
    original_locked_script = projects.locked_script

    @contextmanager
    def tracked_locked_script(project_name: str, filename: str):
        mutation_threads.append(threading.get_ident())
        with original_locked_script(project_name, filename) as script:
            yield script

    monkeypatch.setattr(projects, "locked_script", tracked_locked_script)

    outcome = await patch_episode_meta(
        ToolRequest(PatchEpisodeMetaRequest(script="episode_1.json", field="title", value=" 新标题 ")),
        ProjectScope("demo", projects.data_root),
        CallerContext(user_id="u1", source="mcp"),
        services,
    )

    assert outcome.problem is None
    assert outcome.value is not None
    assert outcome.value.model_dump(mode="json") == {
        "message": "✅ 已更新分集title为「新标题」",
        "script": "episode_1.json",
        "field": "title",
        "value": "新标题",
    }
    assert projects.load_script("demo", "episode_1.json")["title"] == "新标题"
    assert mutation_threads
    assert all(thread != caller_thread for thread in mutation_threads)


@pytest.mark.usefixtures("video_request_facts")
async def test_content_readers_return_body_and_revision_from_the_same_snapshot(tmp_path: Path, monkeypatch) -> None:
    project_dir = tmp_path / "projects" / "demo"
    (project_dir / "scripts").mkdir(parents=True)
    script_plan_dir = project_dir / "drafts" / "episode_1"
    script_plan_dir.mkdir(parents=True)
    (project_dir / "project.json").write_text(
        f'{{"content_mode":"drama","schema_version":{CURRENT_PROJECT_SCHEMA_VERSION}}}', encoding="utf-8"
    )
    (project_dir / "scripts" / "episode_1.json").write_text(
        '{"episode":1,"title":"第一集","scenes":[]}', encoding="utf-8"
    )
    (script_plan_dir / "script_plan_normalized_script.json").write_text(
        '{"title":"第一集","scenes":[]}', encoding="utf-8"
    )
    projects = ProjectManager(tmp_path)
    services = Services(projects=projects, workflow_planner=_Planner(_status()), capabilities=_Capabilities())
    scope = ProjectScope("demo", tmp_path)
    caller = CallerContext(user_id="u1", source="mcp")
    caller_thread = threading.get_ident()
    reader_threads: list[int] = []
    original_load_project = projects.load_project
    original_load_script_readonly = projects.load_script_readonly

    def tracked_load_project(project_name: str) -> dict:
        reader_threads.append(threading.get_ident())
        return original_load_project(project_name)

    def tracked_load_script_readonly(project_name: str, filename: str) -> dict:
        reader_threads.append(threading.get_ident())
        return original_load_script_readonly(project_name, filename)

    monkeypatch.setattr(projects, "load_project", tracked_load_project)
    monkeypatch.setattr(projects, "load_script_readonly", tracked_load_script_readonly)

    project = await get_project_content(ToolRequest(NoArguments()), scope, caller, services)
    script = await get_episode_script(
        ToolRequest(EpisodeScriptRequest(script="episode_1.json")), scope, caller, services
    )
    script_plan = await get_script_plan_content(
        ToolRequest(ScriptPlanContentRequest(episode_id=1)), scope, caller, services
    )

    assert project.problem is None
    assert project.value is not None
    assert project.value.project == {"content_mode": "drama", "schema_version": CURRENT_PROJECT_SCHEMA_VERSION}
    assert project.value.revision.startswith("sha256-v1:")
    assert script.problem is None
    assert script.value is not None
    assert script.value.script["title"] == "第一集"
    assert script.value.revision.startswith("sha256-v1:")
    assert script_plan.problem is None
    assert script_plan.value is not None
    assert script_plan.value.content["title"] == "第一集"
    assert len(reader_threads) == 4
    assert all(thread != caller_thread for thread in reader_threads)


@pytest.mark.usefixtures("video_request_facts")
async def test_file_readers_share_a_business_file_allowlist_and_reject_symlinks(tmp_path: Path) -> None:
    project_dir = tmp_path / "projects" / "demo"
    (project_dir / "source").mkdir(parents=True)
    (project_dir / "scripts").mkdir()
    drafts = project_dir / "drafts" / "episode_1"
    drafts.mkdir(parents=True)
    (project_dir / "project.json").write_text('{"content_mode":"drama"}', encoding="utf-8")
    (project_dir / "source" / "novel.txt").write_text("原文", encoding="utf-8")
    (project_dir / "source" / "episode_1.txt").write_text("第一集原文", encoding="utf-8")
    (project_dir / "source" / "directory.txt").mkdir()
    (project_dir / "scripts" / "episode_1.json").write_text('{"episode":1,"scenes":[]}', encoding="utf-8")
    (drafts / "script_plan_normalized_script.json").write_text('{"title":"第一集","scenes":[]}', encoding="utf-8")
    (project_dir / ".env").write_text("SECRET=value", encoding="utf-8")
    (project_dir / "source" / "linked.txt").symlink_to(project_dir / ".env")
    projects = ProjectManager(tmp_path)
    services = Services(projects=projects, workflow_planner=_Planner(_status()), capabilities=_Capabilities())
    scope = ProjectScope("demo", tmp_path)
    caller = CallerContext(user_id="u1", source="mcp")
    sources = await list_project_files(ToolRequest(ListProjectFilesRequest(scope="source")), scope, caller, services)
    source = await read_project_file(
        ToolRequest(ProjectFileRequest(path="source/episode_1.txt")), scope, caller, services
    )
    script_plan = await get_script_plan_content(
        ToolRequest(ScriptPlanContentRequest(episode_id=1)), scope, caller, services
    )
    files = await list_project_files(ToolRequest(ListProjectFilesRequest()), scope, caller, services)
    script = await read_project_file(
        ToolRequest(ProjectFileRequest(path="scripts/episode_1.json")), scope, caller, services
    )
    sensitive = await read_project_file(ToolRequest(ProjectFileRequest(path=".env")), scope, caller, services)
    linked = await read_project_file(ToolRequest(ProjectFileRequest(path="source/linked.txt")), scope, caller, services)
    nonregular = await read_project_file(
        ToolRequest(ProjectFileRequest(path="source/directory.txt")), scope, caller, services
    )
    traversal = await read_project_file(
        ToolRequest(ProjectFileRequest(path="../demo/project.json")), scope, caller, services
    )

    assert sources.problem is None
    assert sources.value is not None
    assert [entry.path for entry in sources.value.files] == ["source/episode_1.txt", "source/novel.txt"]
    assert source.value is not None
    assert source.value.content == "第一集原文"
    assert script_plan.value is not None
    assert script_plan.value.content["title"] == "第一集"
    assert files.value is not None
    assert {entry.path for entry in files.value.files} == {
        "project.json",
        "source/episode_1.txt",
        "source/novel.txt",
        "scripts/episode_1.json",
        "drafts/episode_1/script_plan_normalized_script.json",
    }
    assert script.value is not None
    assert script.value.content["episode"] == 1
    assert script.value.etag.startswith("sha256-v1:")
    assert sensitive.problem is not None
    assert sensitive.problem.code == "unsafe_path"
    assert linked.problem is not None
    assert linked.problem.code == "unsafe_path"
    assert nonregular.problem is not None
    assert nonregular.problem.code == "unsafe_path"
    assert traversal.problem is not None
    assert traversal.problem.code == "unsafe_path"


async def test_project_file_read_holds_the_checked_file_snapshot(tmp_path: Path, monkeypatch) -> None:
    if os.open not in os.supports_dir_fd:
        pytest.skip("requires openat-style directory descriptors")
    project_dir = tmp_path / "projects" / "demo"
    source_dir = project_dir / "source"
    source_dir.mkdir(parents=True)
    (project_dir / "project.json").write_text("{}", encoding="utf-8")
    source = source_dir / "novel.txt"
    source.write_text("safe", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    original_fdopen = os.fdopen

    def _swap_after_open(fd, *args, **kwargs):
        source.unlink()
        source.symlink_to(outside)
        return original_fdopen(fd, *args, **kwargs)

    monkeypatch.setattr(tool_runtime.os, "fdopen", _swap_after_open)
    services = Services(
        projects=ProjectManager(tmp_path), workflow_planner=_Planner(_status()), capabilities=_Capabilities()
    )

    outcome = await read_project_file(
        ToolRequest(ProjectFileRequest(path="source/novel.txt")),
        ProjectScope("demo", tmp_path),
        CallerContext(user_id="u1", source="mcp"),
        services,
    )

    assert outcome.problem is None
    assert outcome.value is not None
    assert outcome.value.content == "safe"


async def test_project_file_read_rejects_oversized_regular_file(tmp_path: Path) -> None:
    project_dir = tmp_path / "projects" / "demo"
    source_dir = project_dir / "source"
    source_dir.mkdir(parents=True)
    (project_dir / "project.json").write_text("{}", encoding="utf-8")
    with (source_dir / "novel.txt").open("wb") as handle:
        handle.seek(tool_runtime.BUSINESS_FILE_MAX_BYTES)
        handle.write(b"x")
    services = Services(
        projects=ProjectManager(tmp_path), workflow_planner=_Planner(_status()), capabilities=_Capabilities()
    )

    outcome = await read_project_file(
        ToolRequest(ProjectFileRequest(path="source/novel.txt")),
        ProjectScope("demo", tmp_path),
        CallerContext(user_id="u1", source="mcp"),
        services,
    )

    assert outcome.problem is not None
    assert outcome.problem.code == "file_too_large"


@pytest.mark.parametrize("entry_ids", [(1,), (["E1U01"],), ({"id": "E1U01"},)])
def test_text_generation_request_rejects_non_string_entry_ids(entry_ids: tuple[object, ...]) -> None:
    """entry_ids 经队列 payload JSON 往返回来，元素类型必须真的校验。"""

    with pytest.raises(ValueError, match="entry_ids must be non-empty strings"):
        shared_text_generation.TextGenerationRequest(episode=1, entry_ids=entry_ids)


def test_source_language_accepts_russian() -> None:
    """source_language 白名单包含 ru，俄语项目可保存；未登记语言仍被拒。"""
    from server.services.project.project_settings_patch import (
        SOURCE_LANGUAGE_VALUES,
        coerce_project_setting_value,
    )

    assert "ru" in SOURCE_LANGUAGE_VALUES
    assert coerce_project_setting_value("source_language", "ru") == "ru"
    with pytest.raises(ValueError, match="source_language"):
        coerce_project_setting_value("source_language", "klingon")
