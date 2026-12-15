import asyncio
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal

import pytest
from sqlalchemy import func, select

from lib.backends.http_status_errors import TextWaitTimeout
from lib.backends.text_backends.base import TextGenerationResult as BackendTextGenerationResult
from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import ConfigResolver
from lib.db import async_session_factory
from lib.db.base import DEFAULT_USER_ID
from lib.db.models.task import GenerationBatch
from lib.episode.episode_planner import (
    EPISODE_PLANNING_SLOT,
    EpisodePlanner,
    EpisodePlanningError,
    EpisodePlanSummary,
    PlanResult,
)
from lib.generation.generation_batch import GenerationBatchRequestedItem, GenerationBatchRequestSnapshot
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_queue_client import wait_for_task
from lib.generation.generation_result import (
    GenerationAction,
    GenerationSelectionMode,
    problem_from_task_failure,
)
from lib.generation.generation_worker import GenerationWorker
from lib.infra.app_data_dir import AppDataDirStore, set_app_data_dir_store
from lib.infra.data_root_layout import DataRootLayout
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import ProjectMigrationError, record_migration_failure
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from server.services.episodes.planning import PlanEpisodesRequest, plan_episodes
from server.services.runtime import CallerContext, ProjectScope, Services, ToolRequest
from server.services.tasks.text_tasks import execute_queued_text_task
from tests.factories import register_project_sources
from tests.fakes import bind_session_factory, refuse_resume_execution, use_text_generator


def _seed_source(projects: ProjectManager, project_name: str) -> None:
    register_project_sources(
        projects,
        project_name,
        whole_source={"novel.txt": "第一章\n张三走向村口。"},
        own_episodes=("张三走向村口。",),
    )


async def _start_text_worker(
    queue: GenerationQueue,
    executor: Callable[..., Awaitable[dict[str, Any]]],
) -> GenerationWorker:
    worker = GenerationWorker(
        queue=queue,
        executor=executor,
        lanes=("text",),
        resume_executor=refuse_resume_execution,
    )
    worker.poll_interval = 0.01
    worker.heartbeat_interval = 0.01
    assert await queue.acquire_or_renew_worker_lease(
        name=worker.lease_name,
        owner_id=worker.owner_id,
        ttl_seconds=worker.lease_ttl,
    )
    await worker.start()
    return worker


async def test_text_mcp_rejects_lost_worker_lease_without_persisting_queue_state(
    tmp_path: Path,
    file_db_factory,
) -> None:
    projects = ProjectManager(tmp_path / "projects")
    projects.create_project("drama", content_mode="drama")
    projects.create_project_metadata("drama", "Drama", "", "drama")
    _seed_source(projects, "drama")
    queue = GenerationQueue(session_factory=file_db_factory, project_manager=projects)
    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="lost-worker", ttl_seconds=60)
    await queue.release_worker_lease(name="default", owner_id="lost-worker")
    services = Services(
        projects=projects,
        capabilities=ConfigResolver(async_session_factory),
        queue=queue,
    )

    outcome = await plan_episodes(
        ToolRequest(PlanEpisodesRequest()),
        ProjectScope(project_name="drama", data_root=projects.data_root),
        CallerContext(user_id=DEFAULT_USER_ID, source="mcp"),
        services,
    )

    assert outcome.problem is not None
    assert outcome.problem.code == "generation_enqueue_failed"
    assert (await queue.list_tasks(project_name="drama"))["total"] == 0
    async with file_db_factory() as session:
        batch_count = await session.scalar(select(func.count()).select_from(GenerationBatch))
    assert batch_count == 0


async def test_text_mcp_migration_rejection_cleans_only_the_fresh_batch(
    tmp_path: Path,
    file_db_factory,
) -> None:
    projects = ProjectManager(tmp_path / "projects")
    projects.create_project("drama", content_mode="drama")
    projects.create_project_metadata("drama", "Drama", "", "drama")
    _seed_source(projects, "drama")
    queue = GenerationQueue(session_factory=file_db_factory, project_manager=projects)
    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="test-worker", ttl_seconds=60)
    services = Services(
        projects=projects,
        capabilities=ConfigResolver(async_session_factory),
        queue=queue,
    )
    request = ToolRequest(PlanEpisodesRequest())
    scope = ProjectScope(project_name="drama", data_root=projects.data_root)
    caller = CallerContext(user_id=DEFAULT_USER_ID, source="mcp")
    submitted = await plan_episodes(request, scope, caller, services)
    assert submitted.value is not None
    existing_batch_id = submitted.value.batch_id
    record_migration_failure(
        projects.get_project_path("drama"),
        ProjectMigrationError("repair required"),
        schema_version=CURRENT_PROJECT_SCHEMA_VERSION,
    )

    refused = await plan_episodes(request, scope, caller, services)
    assert refused.problem
    assert refused.problem.code == "project_migration_failed"

    assert (await queue.list_tasks(project_name="drama"))["total"] == 1
    existing_batch = await queue.get_generation_batch(project_name="drama", batch_id=existing_batch_id)
    assert len(existing_batch.members) == 1
    async with file_db_factory() as session:
        batch_count = await session.scalar(select(func.count()).select_from(GenerationBatch))
    assert batch_count == 1


async def test_concurrent_different_requests_leave_one_batch_and_point_to_the_same_task(
    tmp_path: Path, concurrent_session_factory
):
    ready = asyncio.Barrier(2)

    class RacingQueue(GenerationQueue):
        async def enqueue_task(self, **kwargs):
            await asyncio.wait_for(ready.wait(), timeout=5)
            return await super().enqueue_task(**kwargs)

    projects = ProjectManager(tmp_path / "projects")
    projects.create_project("book", content_mode="narration")
    projects.create_project_metadata("book", "Book", "", "narration")
    _seed_source(projects, "book")
    queue = RacingQueue(session_factory=concurrent_session_factory, project_manager=projects)
    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="worker", ttl_seconds=60)
    services = Services(projects, ConfigResolver(concurrent_session_factory), queue)
    results = await asyncio.gather(
        *(
            plan_episodes(
                ToolRequest(PlanEpisodesRequest(instructions=instruction)),
                ProjectScope("book", projects.data_root),
                CallerContext(user_id=DEFAULT_USER_ID, source="mcp"),
                services,
            )
            for instruction in ("按章节", "按场景")
        )
    )
    [batch] = [r.value for r in results if r.value]
    [conflict] = [r.problem for r in results if r.problem]
    assert conflict.code == "generation_active_task_conflict"
    assert conflict.params["task_id"] == batch.members[0].task_id
    async with concurrent_session_factory() as session:
        assert (await session.scalars(select(GenerationBatch.batch_id))).all() == [batch.batch_id]


@pytest.mark.parametrize("source", ["mcp", "session_mcp"])
@pytest.mark.parametrize("cancel_state", ["fresh", "task", "membership"])
async def test_text_submission_cancellation_only_cleans_a_fresh_batch(
    tmp_path: Path,
    concurrent_session_factory,
    source: Literal["mcp", "session_mcp"],
    cancel_state: str,
) -> None:
    reached_cancel_seam = asyncio.Event()

    class CancellationQueue(GenerationQueue):
        async def enqueue_task(self, **kwargs):
            if cancel_state == "fresh":
                reached_cancel_seam.set()
                await asyncio.Event().wait()
            return await super().enqueue_task(**kwargs)

        async def get_generation_batch(self, **kwargs):
            if cancel_state != "fresh" and not reached_cancel_seam.is_set():
                reached_cancel_seam.set()
                await asyncio.Event().wait()
            return await super().get_generation_batch(**kwargs)

    projects = ProjectManager(tmp_path / "projects")
    projects.create_project("drama", content_mode="drama")
    projects.create_project_metadata("drama", "Drama", "", "drama")
    _seed_source(projects, "drama")
    queue = CancellationQueue(session_factory=concurrent_session_factory, project_manager=projects)
    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="test-worker", ttl_seconds=60)
    historical_batch_id = await queue.create_generation_batch(
        project_name="drama",
        operation="historical",
        requested=GenerationBatchRequestSnapshot(
            selection=GenerationSelectionMode.EXPLICIT,
            requested=[
                GenerationBatchRequestedItem(unit_id=EPISODE_PLANNING_SLOT if cancel_state == "membership" else "old")
            ],
        ),
        blocked=[],
        source="mcp",
    )
    historical_task = await GenerationQueue.enqueue_task(
        queue,
        project_name="drama",
        task_type="text_episode_plan",
        media_type="text",
        resource_id=EPISODE_PLANNING_SLOT if cancel_state == "membership" else "old",
        payload=PlanEpisodesRequest().model_dump(mode="json") | {"projects_root": str(projects.data_root)},
        batch_id=historical_batch_id,
        batch_unit_id=EPISODE_PLANNING_SLOT if cancel_state == "membership" else "old",
    )
    services = Services(
        projects=projects,
        capabilities=ConfigResolver(async_session_factory),
        queue=queue,
    )

    submission = asyncio.create_task(
        plan_episodes(
            ToolRequest(PlanEpisodesRequest()),
            ProjectScope(project_name="drama", data_root=projects.data_root),
            CallerContext(user_id=DEFAULT_USER_ID, source=source),
            services,
        )
    )
    await reached_cancel_seam.wait()
    submission.cancel()
    with pytest.raises(asyncio.CancelledError):
        await submission

    async with concurrent_session_factory() as session:
        batch_ids = set((await session.scalars(select(GenerationBatch.batch_id))).all())
    if cancel_state != "fresh":
        submitted_batch_id = (batch_ids - {historical_batch_id}).pop()
        submitted = await GenerationQueue.get_generation_batch(queue, project_name="drama", batch_id=submitted_batch_id)
        assert [member.unit_id for member in submitted.members] == [EPISODE_PLANNING_SLOT]
        assert submitted.members[0].deduped is (cancel_state == "membership")
        if cancel_state == "membership":
            assert submitted.members[0].task_id == historical_task["task_id"]
        else:
            submitted_task_id = submitted.members[0].task_id
            assert submitted_task_id is not None
            submitted_task = await queue.get_task(submitted_task_id)
            assert submitted_task is not None
            assert submitted_task["batch_id"] == submitted_batch_id
    else:
        assert batch_ids == {historical_batch_id}
    historical = await GenerationQueue.get_generation_batch(queue, project_name="drama", batch_id=historical_batch_id)
    assert [(member.unit_id, member.task_id) for member in historical.members] == [
        (EPISODE_PLANNING_SLOT if cancel_state == "membership" else "old", historical_task["task_id"])
    ]


@pytest.mark.parametrize("legacy_data_root", [False, True])
async def test_queued_plan_resolves_data_root_from_current_config_and_preserves_typed_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, legacy_data_root: bool
) -> None:
    projects = ProjectManager(tmp_path / "projects")
    projects.create_project("planning", content_mode="narration")
    projects.create_project_metadata("planning", "Planning", "", "narration")
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(projects.data_root))
    set_app_data_dir_store(AppDataDirStore(projects.data_root))
    payload: dict[str, Any] = {"instructions": "按章节"}
    if legacy_data_root:
        payload["projects_root"] = str(tmp_path / "moved-away")
    task = {
        "task_id": "task-plan",
        "project_name": "planning",
        "task_type": "text_episode_plan",
        "payload": payload,
    }

    class Planner:
        @classmethod
        async def create(cls, _project_path):
            return cls()

        async def plan(self, instructions=None):
            assert instructions == "按章节"
            return PlanResult(
                episodes=[
                    EpisodePlanSummary(
                        episode=1,
                        title="第一集",
                        hook="悬念",
                        reading_units=800,
                        first_sentence="第一句。",
                        last_sentence="最后一句。",
                    )
                ],
                cursor=None,
            )

    result = await execute_queued_text_task(task, planner_cls=Planner)
    assert result["episodes"][0]["title"] == "第一集"
    assert result["episodes"][0]["first_sentence"] == "第一句。"
    assert result["episodes"][0]["last_sentence"] == "最后一句。"

    class FailingPlanner(Planner):
        async def plan(self, instructions=None):
            raise EpisodePlanningError("invalid source window")

    with pytest.raises(RuntimeError) as raised:
        await execute_queued_text_task(task, planner_cls=FailingPlanner)
    problem = problem_from_task_failure(str(raised.value))
    assert problem.code == "episode_planning_failed"
    assert problem.action is GenerationAction.RETRY
    assert problem.detail == "invalid source window"


async def test_queued_text_task_with_a_retired_text_model_fails_with_a_reselectable_problem(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content_mode = "narration"
    task_type = "text_episode_plan"
    projects = ProjectManager(DataRootLayout.current().root)
    projects.create_project("retired", content_mode=content_mode)
    projects.create_project_metadata("retired", "Retired", "", content_mode)
    _seed_source(projects, "retired")

    async def raise_retired(*_args, **_kwargs):
        raise ModelNotInCatalogError(provider_id="gemini-aistudio", model_id="retired-model", media_type="text")

    use_text_generator(monkeypatch, raise_retired)
    task = {"task_id": "task-retired", "project_name": "retired", "task_type": task_type, "payload": {"episode": 1}}

    with pytest.raises(RuntimeError) as raised:
        await execute_queued_text_task(task)

    problem = problem_from_task_failure(str(raised.value))
    assert (problem.code, problem.action, problem.params) == (
        "model_not_in_provider_catalog",
        GenerationAction.CONFIGURE_PROVIDER,
        {"provider": "gemini-aistudio", "model": "retired-model"},
    )


async def test_cancel_during_started_episode_plan_commit_leaves_member_running_to_success(
    tmp_path: Path,
    file_db_factory,
    monkeypatch,
) -> None:
    bind_session_factory(monkeypatch, file_db_factory)
    projects = ProjectManager(tmp_path / "projects")
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(projects.data_root))
    set_app_data_dir_store(AppDataDirStore(projects.data_root))
    project_path = projects.create_project("planning", content_mode="narration")
    projects.create_project_metadata("planning", "Planning", "", "narration")
    register_project_sources(projects, "planning", whole_source={"novel.txt": "第一章。少年得到古玉，玉中藏着剑诀。"})
    before_project = (project_path / "project.json").read_bytes()
    started = threading.Event()
    release = threading.Event()

    class Generator:
        model = "fake-model"
        planning_output_budget = 64000

        async def generate(self, _request, project_name=None):
            return BackendTextGenerationResult(
                text='{"episodes":[{"title":"古玉藏诀","hook":"悬念","end_anchor":"玉中藏着剑诀。"}]}',
                provider="fake",
                model="fake-model",
            )

    from contextlib import contextmanager

    class BlockingProjectManager(ProjectManager):
        @contextmanager
        def locked_source_registration(self, *args, **kwargs):
            with super().locked_source_registration(*args, **kwargs) as registration:
                yield registration
            started.set()
            release.wait()

    async def create_planner(_cls, path):
        def _build() -> EpisodePlanner:
            planner = EpisodePlanner(path, generator=Generator())
            planner.pm = BlockingProjectManager(projects.data_root)
            return planner

        return await asyncio.to_thread(_build)

    monkeypatch.setattr(EpisodePlanner, "create", classmethod(create_planner))
    queue = GenerationQueue(session_factory=file_db_factory, project_manager=projects)

    async def execute(task: dict[str, Any], *, claimed_provider_id: str | None = None) -> dict[str, Any]:
        del claimed_provider_id
        return await execute_queued_text_task(task)

    worker = await _start_text_worker(queue, execute)
    services = Services(
        projects=projects,
        capabilities=ConfigResolver(async_session_factory),
        queue=queue,
    )
    try:
        submitted = await plan_episodes(
            ToolRequest(PlanEpisodesRequest()),
            ProjectScope(project_name="planning", data_root=projects.data_root),
            CallerContext(user_id=DEFAULT_USER_ID, source="mcp"),
            services,
        )
        assert submitted.value is not None
        batch_id = submitted.value.batch_id
        task_id = submitted.value.members[0].task_id
        assert task_id is not None
        assert await asyncio.to_thread(started.wait, 1)
        cancelled = await queue.cancel_generation_batch(project_name="planning", batch_id=batch_id)
        assert cancelled.model_dump() == {"cancelled": [], "skipped_running": [task_id], "skipped_terminal": []}
    finally:
        release.set()
    try:
        task = await wait_for_task(task_id, 0.01, queue=queue)
        assert task["status"] == "succeeded"
    finally:
        await worker.stop()

    batch = await queue.get_generation_batch(project_name="planning", batch_id=batch_id)
    assert batch.done is True
    assert batch.members[0].status == "succeeded"
    assert (project_path / "project.json").read_bytes() != before_project
    assert [episode["title"] for episode in projects.load_project("planning")["episodes"]] == ["古玉藏诀"]
    assert (project_path / "source" / "episode_1.txt").exists()


async def test_missing_text_default_survives_submission_execution_and_persistence(
    tmp_path: Path,
    file_db_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_name = "planning"
    content_mode = "narration"
    generation_mode = "storyboard"
    expected_task_type = "text_episode_plan"
    projects = ProjectManager(tmp_path / "projects")
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(projects.data_root))
    set_app_data_dir_store(AppDataDirStore(projects.data_root))
    projects.create_project(project_name, content_mode=content_mode)
    projects.create_project_metadata(project_name, project_name, "", content_mode)
    projects.update_project(project_name, lambda project: project.update(generation_mode=generation_mode))
    _seed_source(projects, project_name)
    bind_session_factory(monkeypatch, file_db_factory)
    queue = GenerationQueue(session_factory=file_db_factory, project_manager=projects)

    async def execute(task: dict[str, Any], *, claimed_provider_id: str | None = None) -> dict[str, Any]:
        del claimed_provider_id
        return await execute_queued_text_task(task)

    worker = await _start_text_worker(queue, execute)
    try:
        services = Services(
            projects=projects,
            capabilities=ConfigResolver(file_db_factory),
            queue=queue,
        )
        scope = ProjectScope(project_name=project_name, data_root=projects.data_root)
        caller = CallerContext(user_id=DEFAULT_USER_ID, source="mcp")
        outcome = await plan_episodes(ToolRequest(PlanEpisodesRequest()), scope, caller, services)

        assert outcome.problem is None
        batch = outcome.value
        assert batch is not None
        task_id = batch.members[0].task_id
        assert task_id is not None

        task = await wait_for_task(task_id, 0.01, queue=queue)
    finally:
        await worker.stop()
    assert task["task_type"] == expected_task_type
    assert task["status"] == "failed"
    problem = problem_from_task_failure(task["error_message"])
    assert (problem.code, problem.action.value, problem.params) == (
        "text_default_model_not_set",
        "configure_default_model",
        {"media_type": "text"},
    )


@pytest.mark.parametrize("change", [{"text": "新原文。"}, {"source_kind": "screenplay"}])
async def test_writing_rechecks_source_before_model_call(tmp_path, file_db_factory, monkeypatch, change):
    from lib.episode.episode_source_commands import SourceEdit, read_episode_source, set_episode_source_text
    from server.services.episodes.writing import execute_writing
    from tests.fakes import FakeTextGenerator

    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("book")
    pm.create_project_metadata("book")
    _seed_source(pm, "book")
    source = read_episode_source(pm, "book", 1)
    generator = FakeTextGenerator("")

    async def create(*args, **kwargs):
        edit = SourceEdit(revision=source.revision, **change)
        await asyncio.to_thread(set_episode_source_text, pm, "book", 1, edit)
        return generator

    use_text_generator(monkeypatch, create)
    payload = {"episode_id": 1, "source_revision": source.revision}
    task = {"task_id": "writing", "user_id": DEFAULT_USER_ID, "payload": payload}
    services = Services(pm, ConfigResolver(file_db_factory))
    outcome = await execute_writing(task, ProjectScope("book", pm.data_root), services)
    assert not generator.requests
    assert outcome.problem is not None
    assert outcome.problem.code == "writing_source_changed"


@pytest.mark.parametrize(
    ("interruption", "code"),
    [
        (ConnectionError("stream interrupted"), "writing_interrupted"),
        (TextWaitTimeout(), "text_wait_timeout"),
        (None, "stop"),
    ],
)
async def test_script_stream_resumes_only_unwritten_source_and_undo_keeps_manual_shot(
    tmp_path, file_db_factory, monkeypatch, interruption, code
):
    from lib.backends.text_backends.streaming import TextDelta, execute_stream
    from lib.episode.episode_management import create_episode
    from lib.project import revision_store
    from lib.script.script_batch_edit import ScriptBatchEditCommand, ScriptBatchEditor
    from lib.script.script_history import script_revision
    from server.services.episodes.writing import WriteScriptRequest, write_script

    bind_session_factory(monkeypatch, file_db_factory)
    monkeypatch.setattr(revision_store, "RECENT_LIMIT", 2)
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("book", content_mode="narration")
    pm.create_project_metadata("book", "Book", "", "narration")
    create_episode(pm, "book", source_text="早晨。午后。入夜。")
    queue = GenerationQueue(session_factory=file_db_factory, project_manager=pm)
    services = Services(pm, ConfigResolver(file_db_factory), queue)
    scope = ProjectScope("book", pm.data_root)
    first = '{"novel_text":"早晨。","characters_in_segment":[],"image_prompt":"日出","video_prompt":"太阳升起"}'
    afternoon = first.replace("早晨", "午后")
    last = first.replace("早晨", "入夜")
    prompts = []
    partial = asyncio.Event()

    async def stream(request):
        prompts.append(request.prompt)
        if len(prompts) == 1:
            yield TextDelta(first, thinking=True)
            yield TextDelta("<thi")
            yield TextDelta("nk>" + first + "</think>" + first[:5])
            yield TextDelta(first[5:])
            yield TextDelta("\n" + afternoon[:15])
            if interruption is None:
                partial.set()
                await asyncio.Event().wait()
                pytest.fail("Expected the user to stop the active writer")
            raise interruption
        yield TextDelta(afternoon + "\n" + last)
        yield BackendTextGenerationResult(afternoon + "\n" + last, "local", "stub")

    class Generator:
        async def generate(self, request, **kwargs):
            return await execute_stream(request, stream, provider="local", protocol="stub", model="stub")

    async def create(*args, **kwargs):
        return Generator()

    use_text_generator(monkeypatch, create)

    async def execute(task, **kwargs):
        return await execute_queued_text_task(task, services=services)

    async def run(*, stop_midway: bool):
        worker = await _start_text_worker(queue, execute)
        try:
            submitted = await write_script(
                ToolRequest(WriteScriptRequest(episode_id=1)),
                scope,
                CallerContext(user_id=DEFAULT_USER_ID, source="mcp"),
                services,
            )
            assert submitted.value, submitted.problem
            task_id = submitted.value.members[0].task_id
            if stop_midway:
                from server.services.tasks.text_tasks import stop_script_writer

                await asyncio.wait_for(partial.wait(), timeout=5)
                assert not await stop_script_writer("different-project", task_id)
                assert await stop_script_writer("book", task_id)
                assert not await stop_script_writer("book", task_id)
                return await queue.get_task(task_id)
            return await wait_for_task(task_id, 0.01, queue=queue)
        finally:
            await worker.stop()

    def read():
        return pm.load_script("book", "episode_1.json")

    def edit(**op):
        command = ScriptBatchEditCommand.model_validate(
            {"episode": 1, "expected_revision": script_revision(read()), "operations": [op]}
        )
        assert ScriptBatchEditor(pm).execute("book", command).success

    failed = await run(stop_midway=code == "stop")
    if code == "stop":
        assert failed["status"] == "cancelled"
    else:
        assert failed["status"] == "failed"
        assert problem_from_task_failure(failed["error_message"]).code == code
    [morning] = read()["segments"]
    assert (morning["novel_text"], morning["image_prompt"]) == ("早晨。", "日出")
    edit(op="insert", item={**morning, "novel_text": "手改。"})
    assert (await run(stop_midway=False))["status"] == "succeeded"
    assert len(prompts) == 2
    assert "早晨。" not in prompts[1]
    assert "午后。入夜。" in prompts[1]
    script = read()
    assert [row["novel_text"] for row in script["segments"]] == ["手改。", "早晨。", "午后。", "入夜。"]
    assert script["segments"][1]["segment_id"] == morning["segment_id"]
    assert script_revision(script) == 3  # 首批、手改、同片的两镜
    edit(op="undo_generation", revision=script_revision(script))
    [manual] = read()["segments"]
    assert manual["novel_text"] == "手改。"
    edit(op="update", id=manual["segment_id"], fields={"novel_text": "终稿。"})
    assert len(revision_store.RevisionStore(pm.get_project_path("book"), "script", "1").history()) == 2
