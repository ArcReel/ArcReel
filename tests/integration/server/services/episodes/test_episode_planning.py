"""「AI 规划分集」逐窗串联：真实队列与 worker 上经服务命令规划到结尾、停止与接续。"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from lib.backends.text_backends.base import TextGenerationResult
from lib.config.resolver import ConfigResolver
from lib.db import async_session_factory
from lib.db.base import DEFAULT_USER_ID
from lib.db.models.task import Task
from lib.episode.episode_deletion import EpisodeDeletionConfirmationRequired, delete_episode
from lib.episode.episode_planner import EpisodePlanner
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_worker import GenerationWorker
from lib.infra.app_data_dir import AppDataDirStore, set_app_data_dir_store
from lib.project.project_manager import ProjectManager
from server.services.episodes.planning import (
    PlanEpisodesRequest,
    plan_episodes,
    start_episode_planning,
    stop_episode_planning,
)
from server.services.runtime import CallerContext, ProjectScope, Services, ToolRequest
from server.services.tasks.text_tasks import execute_queued_text_task
from tests.factories import register_project_sources
from tests.fakes import bind_session_factory, refuse_resume_execution

_CHAPTERS = (
    "第一章。少年得到古玉，玉中藏着剑诀。",
    "第二章。他在山下遇到被追杀的少女。",
    "第三章。两人从此卷入江湖漩涡之中。",
)
_ANCHORS = ("玉中藏着剑诀。", "被追杀的少女。", "卷入江湖漩涡之中。")
_WINDOW_CHARS = len(_CHAPTERS[0]) + 3


class _Generator:
    """窗口里出现的每个锚点各回一集；``hold`` 置位时第一次调用停在模型请求里，直到测试放行。"""

    model = "fake-model"

    def __init__(self, *, hold: bool = False, planning_output_budget: int = 64000, stuck: bool = False) -> None:
        self.planning_output_budget = planning_output_budget
        self.stuck = stuck
        self.prompts: list[str] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        if not hold:
            self.release.set()

    async def generate(self, request: Any, project_name: str | None = None) -> TextGenerationResult:
        del project_name
        self.prompts.append(request.prompt)
        self.started.set()
        await self.release.wait()
        window = request.prompt.rsplit("---", 2)[-2]
        episodes = [
            {"title": f"第{index + 1}集", "hook": "悬念", "end_anchor": anchor}
            for index, anchor in enumerate(_ANCHORS)
            if anchor in window and not self.stuck
        ]
        body = {"episodes": episodes}
        return TextGenerationResult(text=json.dumps(body, ensure_ascii=False), provider="fake", model="fake-model")


class _PlanningQueue(GenerationQueue):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.pause_followup = False
        self.followup_entered = asyncio.Event()
        self.release_followup = asyncio.Event()
        self.pause_stop_after_read = False
        self.followup_enqueued = asyncio.Event()
        self.fail_next_cancel = False

    async def get_active_tasks_for_resources(self, **kwargs: Any) -> list[dict[str, Any]]:
        active = await super().get_active_tasks_for_resources(**kwargs)
        if self.pause_stop_after_read and any(task["status"] == "running" for task in active):
            self.pause_stop_after_read = False
            self.release_followup.set()
            await asyncio.wait_for(self.followup_enqueued.wait(), timeout=5)
        return active

    async def enqueue_task(self, **kwargs: Any) -> dict[str, Any]:
        if self.pause_followup and kwargs.get("dependency_task_id") is not None:
            self.pause_followup = False
            self.followup_entered.set()
            await self.release_followup.wait()
            result = await super().enqueue_task(**kwargs)
            self.followup_enqueued.set()
            return result
        return await super().enqueue_task(**kwargs)

    async def cancel_task(self, task_id: str) -> dict[str, Any]:
        if self.fail_next_cancel:
            self.fail_next_cancel = False
            raise RuntimeError("transient cancel failure")
        return await super().cancel_task(task_id)


@pytest.fixture
async def planning(tmp_path: Path, file_db_factory, monkeypatch: pytest.MonkeyPatch):
    bind_session_factory(monkeypatch, file_db_factory)
    projects = ProjectManager(tmp_path / "projects")
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(projects.data_root))
    set_app_data_dir_store(AppDataDirStore(projects.data_root))
    projects.create_project("planning", content_mode="narration")
    projects.create_project_metadata("planning", "Planning", "", "narration")
    register_project_sources(projects, "planning", whole_source={"novel.txt": "".join(_CHAPTERS)})
    queue = _PlanningQueue(session_factory=file_db_factory, project_manager=projects)
    services = Services(
        projects=projects,
        capabilities=ConfigResolver(async_session_factory),
        queue=queue,
    )

    async def execute(task: dict[str, Any], *, claimed_provider_id: str | None = None) -> dict[str, Any]:
        del claimed_provider_id
        return await execute_queued_text_task(task, services=services)

    worker = GenerationWorker(
        queue=queue,
        executor=execute,
        lanes=("text",),
        resume_executor=refuse_resume_execution,
    )
    worker.poll_interval = 0.01
    worker.heartbeat_interval = 0.01
    assert await queue.acquire_or_renew_worker_lease(
        name=worker.lease_name, owner_id=worker.owner_id, ttl_seconds=worker.lease_ttl
    )
    await worker.start()
    try:
        yield projects, services, file_db_factory
    finally:
        queue.release_followup.set()
        queue.followup_enqueued.set()
        await worker.stop()


def _use_generator(
    monkeypatch: pytest.MonkeyPatch, generator: _Generator, *, window_chars: int = _WINDOW_CHARS
) -> None:
    async def create(_cls, path):
        return await asyncio.to_thread(EpisodePlanner, path, generator=generator, window_chars=window_chars)

    monkeypatch.setattr(EpisodePlanner, "create", classmethod(create))


_WEB = CallerContext(user_id=DEFAULT_USER_ID, source="webui")


def _scope(projects: ProjectManager) -> ProjectScope:
    return ProjectScope(project_name="planning", data_root=projects.data_root)


async def _planning_tasks(session_factory) -> list[Task]:
    async with session_factory() as session:
        rows = await session.execute(
            select(Task).where(Task.task_type == "text_episode_plan").order_by(Task.queued_at, Task.task_id)
        )
        return list(rows.scalars())


async def _wait_until_idle(session_factory) -> list[Task]:
    for _ in range(500):
        tasks = await _planning_tasks(session_factory)
        if tasks and all(task.status in ("succeeded", "failed", "cancelled") for task in tasks):
            return tasks
        await asyncio.sleep(0.01)
    raise AssertionError("分集规划没有在限定时间内结束")


def _titles(projects: ProjectManager) -> list[str]:
    return [episode["title"] for episode in projects.load_project("planning")["episodes"]]


async def test_web_planning_runs_window_by_window_to_the_end(planning, monkeypatch: pytest.MonkeyPatch) -> None:
    projects, services, session_factory = planning
    generator = _Generator()
    _use_generator(monkeypatch, generator)

    outcome = await start_episode_planning(
        ToolRequest(PlanEpisodesRequest(instructions="按章节")), _scope(projects), _WEB, services
    )

    assert outcome.problem is None
    tasks = await _wait_until_idle(session_factory)
    assert [task.status for task in tasks] == ["succeeded", "succeeded", "succeeded"]
    assert _titles(projects) == ["第1集", "第2集", "第3集"]
    assert all("按章节" in prompt for prompt in generator.prompts)
    assert (tasks[-1].result_json or {})["source_exhausted"] is True


async def test_web_planning_continues_into_source_appended_during_final_window(planning, monkeypatch):
    projects, services, session_factory = planning
    generator = _Generator(hold=True)
    _use_generator(monkeypatch, generator, window_chars=len("".join(_CHAPTERS)))
    await start_episode_planning(ToolRequest(PlanEpisodesRequest()), _scope(projects), _WEB, services)
    await asyncio.wait_for(generator.started.wait(), timeout=5)
    try:
        await asyncio.to_thread(register_project_sources, projects, "planning", whole_source={"next.txt": _CHAPTERS[0]})
    finally:
        generator.release.set()

    tasks = await _wait_until_idle(session_factory)
    assert [task.status for task in tasks] == ["succeeded", "succeeded"]
    assert tasks[1].dependency_task_id == tasks[0].task_id
    assert _titles(projects) == ["第1集", "第2集", "第3集", "第1集"]


async def test_a_final_window_capped_by_the_batch_size_keeps_planning_to_the_end(
    planning, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects, services, session_factory = planning
    _use_generator(monkeypatch, _Generator(planning_output_budget=400), window_chars=len("".join(_CHAPTERS)))

    await start_episode_planning(ToolRequest(PlanEpisodesRequest()), _scope(projects), _WEB, services)
    tasks = await _wait_until_idle(session_factory)

    assert [task.status for task in tasks] == ["succeeded", "succeeded", "succeeded"]
    assert _titles(projects) == ["第1集", "第2集", "第3集"]


async def test_stop_keeps_finished_windows_and_the_next_run_resumes_from_the_cursor(
    planning, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects, services, session_factory = planning
    generator = _Generator(hold=True)
    _use_generator(monkeypatch, generator)
    await start_episode_planning(ToolRequest(PlanEpisodesRequest()), _scope(projects), _WEB, services)
    await asyncio.wait_for(generator.started.wait(), timeout=5)

    stopped = await stop_episode_planning(_scope(projects), _WEB, services)
    generator.release.set()

    assert len(stopped.cancelled) == 1
    assert len(stopped.running) == 1
    tasks = await _wait_until_idle(session_factory)
    assert [task.status for task in tasks] == ["succeeded", "cancelled"]
    assert _titles(projects) == ["第1集"]

    _use_generator(monkeypatch, _Generator())
    await start_episode_planning(ToolRequest(PlanEpisodesRequest()), _scope(projects), _WEB, services)
    await _wait_until_idle(session_factory)

    assert _titles(projects) == ["第1集", "第2集", "第3集"]


async def _stop_while_followup_is_entering(scope: ProjectScope, services: Services, queue: _PlanningQueue) -> None:
    await asyncio.wait_for(queue.followup_entered.wait(), timeout=5)

    try:
        stopped = await asyncio.wait_for(stop_episode_planning(scope, _WEB, services), timeout=5)
        assert stopped.cancelled == []
        assert len(stopped.running) == 1
    finally:
        queue.release_followup.set()


async def test_stop_during_followup_enqueue_preserves_progress_and_allows_an_explicit_resume(
    planning, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects, services, session_factory = planning
    queue = services.queue
    assert isinstance(queue, _PlanningQueue)
    queue.pause_followup = True
    generator = _Generator()
    _use_generator(monkeypatch, generator)
    scope = _scope(projects)
    request = ToolRequest(PlanEpisodesRequest())

    outcome = await start_episode_planning(request, scope, _WEB, services)
    assert outcome.problem is None
    await _stop_while_followup_is_entering(scope, services, queue)

    tasks = await _wait_until_idle(session_factory)
    assert len(generator.prompts) == 1, [task.status for task in tasks]
    assert _titles(projects) == ["第1集"]

    resumed = await start_episode_planning(request, scope, _WEB, services)
    assert resumed.problem is None
    await _wait_until_idle(session_factory)

    assert _titles(projects) == ["第1集", "第2集", "第3集"]
    assert len(generator.prompts) == 3


async def test_stop_after_followup_enqueue_completes_before_stop_mark_still_cancels_followup(
    planning, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects, services, session_factory = planning
    queue = services.queue
    assert isinstance(queue, _PlanningQueue)
    queue.pause_followup = True
    queue.pause_stop_after_read = True
    generator = _Generator(hold=True)
    _use_generator(monkeypatch, generator)
    scope = _scope(projects)
    request = ToolRequest(PlanEpisodesRequest())

    try:
        outcome = await start_episode_planning(request, scope, _WEB, services)
        assert outcome.problem is None
        await asyncio.wait_for(queue.followup_entered.wait(), timeout=5)
        stopped = await asyncio.wait_for(stop_episode_planning(scope, _WEB, services), timeout=5)
    finally:
        generator.release.set()
    assert len(stopped.running) == 1
    assert len(stopped.cancelled) == 1

    tasks = await _wait_until_idle(session_factory)
    assert [task.status for task in tasks] == ["succeeded", "cancelled"]
    assert len(generator.prompts) == 1
    assert _titles(projects) == ["第1集"]

    resumed_generator = _Generator()
    _use_generator(monkeypatch, resumed_generator)
    resumed = await start_episode_planning(request, scope, _WEB, services)
    assert resumed.problem is None
    await _wait_until_idle(session_factory)

    assert _titles(projects) == ["第1集", "第2集", "第3集"]
    assert len(resumed_generator.prompts) == 2


async def test_transient_followup_cancel_error_preserves_capped_window_commit_and_retries_before_finish(
    planning, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects, services, session_factory = planning
    queue = services.queue
    assert isinstance(queue, _PlanningQueue)
    queue.pause_followup = True
    queue.fail_next_cancel = True
    generator = _Generator(planning_output_budget=400)
    _use_generator(monkeypatch, generator, window_chars=len("".join(_CHAPTERS)))
    scope = _scope(projects)
    request = ToolRequest(PlanEpisodesRequest())

    outcome = await start_episode_planning(request, scope, _WEB, services)
    assert outcome.problem is None
    await _stop_while_followup_is_entering(scope, services, queue)

    tasks = await _wait_until_idle(session_factory)
    assert [task.status for task in tasks] == ["succeeded", "cancelled"]
    assert len(generator.prompts) == 1
    assert _titles(projects) == ["第1集"]


async def test_stop_during_a_capped_final_window_does_not_queue_another(
    planning, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects, services, session_factory = planning
    generator = _Generator(hold=True, planning_output_budget=400)
    _use_generator(monkeypatch, generator, window_chars=len("".join(_CHAPTERS)))
    await start_episode_planning(ToolRequest(PlanEpisodesRequest()), _scope(projects), _WEB, services)
    await asyncio.wait_for(generator.started.wait(), timeout=5)

    stopped = await stop_episode_planning(_scope(projects), _WEB, services)
    generator.release.set()

    assert stopped.cancelled == []
    assert len(stopped.running) == 1
    tasks = await _wait_until_idle(session_factory)
    await asyncio.sleep(0.1)
    assert [task.status for task in await _planning_tasks(session_factory)] == ["succeeded"]
    assert [task.task_id for task in tasks] == stopped.running
    assert _titles(projects) == ["第1集"]


async def test_a_running_web_planning_refuses_another_planning_request(
    planning, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects, services, _session_factory = planning
    generator = _Generator(hold=True)
    _use_generator(monkeypatch, generator)
    await start_episode_planning(ToolRequest(PlanEpisodesRequest()), _scope(projects), _WEB, services)
    await asyncio.wait_for(generator.started.wait(), timeout=5)

    try:
        web_again = await start_episode_planning(ToolRequest(PlanEpisodesRequest()), _scope(projects), _WEB, services)
        agent = await plan_episodes(
            ToolRequest(PlanEpisodesRequest()),
            _scope(projects),
            CallerContext(user_id=DEFAULT_USER_ID, source="mcp"),
            services,
        )
    finally:
        await stop_episode_planning(_scope(projects), _WEB, services)
        generator.release.set()

    assert web_again.problem is not None
    assert web_again.problem.code == "generation_active_task_conflict"
    assert agent.problem is not None
    assert agent.problem.code == "generation_active_task_conflict"


async def test_deleting_an_episode_never_rewinds_the_split_position(planning, monkeypatch: pytest.MonkeyPatch) -> None:
    projects, services, session_factory = planning
    _use_generator(monkeypatch, _Generator())
    await start_episode_planning(ToolRequest(PlanEpisodesRequest()), _scope(projects), _WEB, services)
    await _wait_until_idle(session_factory)
    middle = projects.load_project("planning")["episodes"][1]
    preview = delete_episode(projects, "planning", middle["episode"])
    assert isinstance(preview, EpisodeDeletionConfirmationRequired)
    delete_episode(projects, "planning", middle["episode"], revision=preview.impact.revision)

    again = await start_episode_planning(ToolRequest(PlanEpisodesRequest()), _scope(projects), _WEB, services)
    assert again.problem is None
    await _wait_until_idle(session_factory)
    assert _titles(projects) == ["第1集", "第3集"]
