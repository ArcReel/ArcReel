"""Issue #4253 高价值边界与契约测试。

锁定：
1. ``patch_project`` 与 Web ``PATCH /api/v1/projects/{name}`` 共享校验与事务写入入口（含广告/非广告跨字段互斥、风格模板与模型设置）；
2. ``manage_episode`` 集生命周期（新建、调序、空白正式脚本、两步确认移入回收站及在途任务拒绝）；
3. ``list_active_tasks``、``cancel_task``（严格拒绝跨项目 task_id 与运行中任务）及 ``get_project_cost``；
4. ``manage_end_frame``（尾帧选定/移除进回收站、参考生视频拒绝）、``get_model_capabilities(media_type="grid")``、
   ``list_grids``、``regenerate_grid`` 以及 ``manage_timeline(action="delete")``（回收站契约与在途渲染拒绝）；
5. 只读视觉评审子智能体白名单持续与全部新增写/控制工具隔离。
"""

import asyncio
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from lib.config.resolver import ConfigResolver
from lib.db.base import DEFAULT_USER_ID, utc_now
from lib.db.models.api_call import ApiCall
from lib.db.models.task import Task
from lib.generation.generation_batch import GenerationBatchReadModel
from lib.generation.generation_queue import GenerationQueue
from lib.generation.task_failure import encode_failure
from lib.project import project_trash
from lib.project.project_manager import ProjectManager
from lib.script.grid.grid_manager import GridManager
from lib.script.grid.models import GridGeneration
from server.agent_toolset.declaration import invoke_declaration
from server.agent_toolset.edit_timelines import MANAGE_TIMELINE
from server.agent_toolset.episode_planning import MANAGE_EPISODE
from server.agent_toolset.generation_batches import CANCEL_TASK, GET_PROJECT_COST, LIST_ACTIVE_TASKS
from server.agent_toolset.grid_storyboards import LIST_GRIDS, REGENERATE_GRID
from server.agent_toolset.media_generation import MANAGE_END_FRAME
from server.agent_toolset.orientation import GET_MODEL_CAPABILITIES
from server.agent_toolset.repair_channel import PATCH_PROJECT
from server.services.project.workflow_planner import WorkflowPlanner
from server.services.runtime import CallerContext, ProjectScope, Services

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _png_bytes(color: tuple[int, int, int] = (20, 120, 220)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="PNG")
    return buf.getvalue()


def _services(tmp_path: Path, session_factory: Any) -> tuple[ProjectManager, GenerationQueue, Services]:
    manager = ProjectManager(tmp_path / "data")
    queue = GenerationQueue()
    caps = ConfigResolver(session_factory)
    services = Services(
        projects=manager,
        queue=queue,
        capabilities=caps,
        sessions=session_factory,
        workflow_planner=WorkflowPlanner(manager, queue),
    )
    return manager, queue, services


def _caller() -> CallerContext:
    return CallerContext(user_id=DEFAULT_USER_ID, source="mcp")


def _scope(manager: ProjectManager, name: str) -> ProjectScope:
    return ProjectScope(name, manager.data_root)


async def test_patch_project_shared_validation_and_creative_settings(tmp_path: Path, bound_db_factory: Any) -> None:
    manager, _queue, services = _services(tmp_path, bound_db_factory)
    manager.create_project("drama-p", content_mode="drama")
    manager.create_project_metadata("drama-p", "原名", "", "drama")
    manager.create_project("ad-p", content_mode="ad")
    manager.create_project_metadata("ad-p", "广告", "", "ad")

    ok = await invoke_declaration(
        PATCH_PROJECT,
        {
            "settings": {
                "title": "新剧名",
                "style": "cinematic neon",
                "aspect_ratio": "16:9",
                "default_duration": 8,
                "grid_storyboard": True,
                "video_generate_audio": False,
                "speech_rate_units_per_second": 4.5,
                "model_settings": {"image": {"resolution": "2K"}},
            }
        },
        _scope(manager, "drama-p"),
        _caller(),
        services,
    )
    assert ok.problem is None
    saved = manager.load_project("drama-p")
    assert saved["title"] == "新剧名"
    assert saved["style"] == "cinematic neon"
    assert saved["aspect_ratio"] == "16:9"
    assert saved["default_duration"] == 8
    assert saved["grid_storyboard"] is True
    assert saved["video_generate_audio"] is False
    assert saved["speech_rate_units_per_second"] == 4.5
    assert saved["model_settings"] == {"image": {"resolution": "2K"}}

    bad_non_ad = await invoke_declaration(
        PATCH_PROJECT,
        {"settings": {"title": "不应落盘", "target_duration": 30}},
        _scope(manager, "drama-p"),
        _caller(),
        services,
    )
    assert bad_non_ad.problem is not None
    assert manager.load_project("drama-p")["title"] == "新剧名"

    bad_ad_dur = await invoke_declaration(
        PATCH_PROJECT,
        {"settings": {"default_duration": 5}},
        _scope(manager, "ad-p"),
        _caller(),
        services,
    )
    assert bad_ad_dur.problem is not None

    bad_ad_grid = await invoke_declaration(
        PATCH_PROJECT,
        {"settings": {"grid_storyboard": True}},
        _scope(manager, "ad-p"),
        _caller(),
        services,
    )
    assert bad_ad_grid.problem is not None

    project_file = manager.get_project_path("drama-p") / "project.json"
    before = project_file.read_bytes()
    for settings in ({"default_duration": 0}, {"title": 123}, {"speech_rate_units_per_second": 10**400}):
        invalid = await invoke_declaration(
            PATCH_PROJECT, {"settings": settings}, _scope(manager, "drama-p"), _caller(), services
        )
        assert invalid.problem is not None
        assert invalid.problem.code == "invalid_request"
        assert project_file.read_bytes() == before

    from pydantic import ValidationError

    from lib.infra.api_errors import UnprocessableError
    from server.routers.projects.projects import UpdateProjectRequest
    from server.services.project.project_settings_patch import patch_project_settings

    with pytest.raises(ValidationError):
        UpdateProjectRequest(default_duration=0)
    with pytest.raises(UnprocessableError):
        await patch_project_settings(
            manager=manager,
            project_name="drama-p",
            patch={"default_duration": 0},
            change_source="webui",
        )
    assert manager.load_project("drama-p")["default_duration"] == 8


@pytest.mark.parametrize(
    ("has_template", "explicit_style", "saved_style", "template_action"),
    [(True, "手绘", "手绘", "clear"), (True, None, "", "clear"), (False, None, "原风格", "noop")],
)
async def test_clear_template_diagnostics(
    tmp_path, bound_db_factory, has_template, explicit_style, saved_style, template_action
):
    manager, _, services = _services(tmp_path, bound_db_factory)
    manager.create_project("style-p")
    manager.create_project_metadata("style-p", "风格", "", "drama")
    initial = {"style": "原风格"}
    if has_template:
        initial["style_template_id"] = "live_premium_drama"
    manager.update_project("style-p", lambda project: project.update(initial))
    settings = {"style_template_id": None}
    if explicit_style is not None:
        settings["style"] = explicit_style
    result = await invoke_declaration(
        PATCH_PROJECT, {"settings": settings}, _scope(manager, "style-p"), _caller(), services
    )
    assert result.value is not None
    assert result.value.changes["style_template_id"] == (template_action, None)
    if explicit_style is not None:
        assert result.value.changes["style"] == ("set", explicit_style)
    project = manager.load_project("style-p")
    assert project["style"] == saved_style
    assert "style_template_id" not in project


async def test_manage_episode_lifecycle_and_trash_guard(tmp_path: Path, bound_db_factory: Any) -> None:
    manager, queue, services = _services(tmp_path, bound_db_factory)
    manager.create_project("ep-demo", content_mode="drama")
    manager.create_project_metadata("ep-demo", "Demo", "", "drama")
    scope = _scope(manager, "ep-demo")

    created_1 = await invoke_declaration(
        MANAGE_EPISODE,
        {"action": "create", "title": "第一集", "source_text": "开场暴雨。"},
        scope,
        _caller(),
        services,
    )
    assert created_1.problem is None
    assert created_1.value is not None
    ep1 = created_1.value.episode_id

    created_2 = await invoke_declaration(
        MANAGE_EPISODE,
        {"action": "create", "title": "第二集"},
        scope,
        _caller(),
        services,
    )
    assert created_2.problem is None
    assert created_2.value is not None
    ep2 = created_2.value.episode_id

    moved = await invoke_declaration(
        MANAGE_EPISODE,
        {"action": "move", "episode_id": ep2, "after": None},
        scope,
        _caller(),
        services,
    )
    assert moved.problem is None
    assert moved.value is not None
    assert moved.value.order == [ep2, ep1]

    blank = await invoke_declaration(
        MANAGE_EPISODE,
        {"action": "start_blank_script", "episode_id": ep2},
        scope,
        _caller(),
        services,
    )
    assert blank.problem is None
    assert blank.value is not None
    assert blank.value.script_file == f"episode_{ep2}.json"

    dup_blank = await invoke_declaration(
        MANAGE_EPISODE,
        {"action": "start_blank_script", "episode_id": ep2},
        scope,
        _caller(),
        services,
    )
    assert dup_blank.problem is not None
    assert dup_blank.problem.code == "blank_script_formal_exists"

    preview = await invoke_declaration(
        MANAGE_EPISODE,
        {"action": "delete", "episode_id": ep2},
        scope,
        _caller(),
        services,
    )
    assert preview.problem is None
    assert preview.value is not None
    assert preview.value.status == "confirmation_required"
    assert preview.value.impact is not None
    revision = preview.value.impact["revision"]

    active_task = await queue.enqueue_task(
        project_name="ep-demo",
        task_type="storyboard",
        media_type="image",
        resource_id=f"E{ep2}S01",
        script_file=f"episode_{ep2}.json",
        payload={"episode": ep2},
        user_id=DEFAULT_USER_ID,
    )
    blocked_delete = await invoke_declaration(
        MANAGE_EPISODE,
        {"action": "delete", "episode_id": ep2, "revision": revision},
        scope,
        _caller(),
        services,
    )
    assert blocked_delete.problem is not None
    assert blocked_delete.problem.code == "episode_tasks_active"

    await queue.cancel_task(active_task["task_id"])
    deleted = await invoke_declaration(
        MANAGE_EPISODE,
        {"action": "delete", "episode_id": ep2, "revision": revision},
        scope,
        _caller(),
        services,
    )
    assert deleted.problem is None
    assert deleted.value is not None
    assert deleted.value.status == "deleted"
    remaining_ids = [ep["episode"] for ep in manager.load_project("ep-demo")["episodes"]]
    assert remaining_ids == [ep1]
    assert project_trash.list_records(manager.get_project_path("ep-demo"))


async def test_tasks_cross_project_cancel_refused_and_project_cost(tmp_path: Path, bound_db_factory: Any) -> None:
    manager, queue, services = _services(tmp_path, bound_db_factory)
    for name in ("proj-a", "proj-b"):
        manager.create_project(name, content_mode="drama")
        manager.create_project_metadata(name, name, "", "drama")

    queued_a = await queue.enqueue_task(
        project_name="proj-a",
        task_type="storyboard",
        media_type="image",
        resource_id="E1S01",
        payload={},
        user_id=DEFAULT_USER_ID,
    )
    queued_b = await queue.enqueue_task(
        project_name="proj-b",
        task_type="storyboard",
        media_type="image",
        resource_id="E1S02",
        payload={},
        user_id=DEFAULT_USER_ID,
    )
    running_a = await queue.enqueue_task(
        project_name="proj-a",
        task_type="storyboard",
        media_type="image",
        resource_id="E1S03",
        payload={},
        user_id=DEFAULT_USER_ID,
    )
    async with bound_db_factory() as session:
        row = await session.get(Task, running_a["task_id"])
        assert row is not None
        row.status = "running"
        row.error_message = encode_failure("provider_unsupported_media", provider_id="grok", media_type="image")
        now = utc_now()
        session.add(
            ApiCall(
                project_name="proj-a",
                call_type="image",
                provider="doubao",
                model="seedream",
                status="completed",
                started_at=now,
                cost_amount=0.12,
                currency="CNY",
            )
        )
        session.add(
            ApiCall(
                project_name="proj-b",
                call_type="image",
                provider="doubao",
                model="seedream",
                status="completed",
                started_at=now,
                cost_amount=0.99,
                currency="CNY",
            )
        )
        await session.commit()

    scope_a = _scope(manager, "proj-a")

    active_a = await invoke_declaration(LIST_ACTIVE_TASKS, {}, scope_a, _caller(), services)
    assert active_a.problem is None
    assert active_a.value is not None
    active_ids = {item["task_id"] for item in active_a.value.items}
    assert active_ids == {queued_a["task_id"], running_a["task_id"]}
    running = next(item for item in active_a.value.items if item["task_id"] == running_a["task_id"])
    assert "Grok" in running["error_message"]
    assert running["error_params"]["provider_id"] == "grok"

    cross_cancel = await invoke_declaration(CANCEL_TASK, {"task_id": queued_b["task_id"]}, scope_a, _caller(), services)
    assert cross_cancel.problem is not None
    assert cross_cancel.problem.code == "task_not_found"
    task_b_after = await queue.get_task(queued_b["task_id"])
    assert task_b_after is not None
    assert task_b_after["status"] == "queued"

    running_cancel = await invoke_declaration(
        CANCEL_TASK, {"task_id": running_a["task_id"]}, scope_a, _caller(), services
    )
    assert running_cancel.problem is not None
    assert running_cancel.problem.code == "task_running_not_cancellable"

    ok_cancel = await invoke_declaration(CANCEL_TASK, {"task_id": queued_a["task_id"]}, scope_a, _caller(), services)
    assert ok_cancel.problem is None
    assert ok_cancel.value is not None
    assert len(ok_cancel.value.cancelled) == 1

    est = await invoke_declaration(GET_PROJECT_COST, {"view": "estimate"}, scope_a, _caller(), services)
    assert est.problem is None
    assert est.value is not None
    assert est.value.view == "estimate"
    assert est.value.estimate is not None

    usage = await invoke_declaration(GET_PROJECT_COST, {"view": "usage"}, scope_a, _caller(), services)
    assert usage.problem is None
    assert usage.value is not None
    assert usage.value.usage is not None
    usage_items = usage.value.usage["items"]
    assert len(usage_items) == 1
    assert usage_items[0]["project_name"] == "proj-a"


@pytest.fixture
def media_grid(tmp_path: Path, bound_db_factory: Any) -> tuple[Services, GridManager, GridGeneration]:
    manager, _queue, services = _services(tmp_path, bound_db_factory)
    manager.create_project("media-p", content_mode="drama")
    manager.create_project_metadata("media-p", "Media", "", "drama")
    manager.update_project("media-p", lambda p: p.__setitem__("grid_storyboard", True))
    project_path = manager.get_project_path("media-p")
    manager.save_script(
        "media-p",
        {
            "episode": 1,
            "title": "Ep1",
            "scenes": [
                {
                    "scene_id": "E1S01",
                    "characters_in_scene": [],
                    "image_prompt": "a hero standing in rain",
                }
            ],
        },
        "episode_1.json",
    )
    gm = GridManager(project_path)
    grid = GridGeneration.create(
        episode=1,
        script_file="episode_1.json",
        scene_ids=["E1S01"],
        grid_size="2x2",
        rows=2,
        cols=2,
        prompt="grid prompt",
        provider="doubao",
        model="seedream",
        video_aspect_ratio="9:16",
    )
    grid.status = "completed"
    gm.save(grid)

    return services, gm, grid


@pytest.mark.parametrize("worker_completed", [False, True], ids=["queued", "completed"])
async def test_regenerate_grid_cancelled_during_batch_read(
    media_grid: tuple[Services, GridManager, GridGeneration], monkeypatch: pytest.MonkeyPatch, worker_completed: bool
) -> None:
    services, gm, grid = media_grid
    queue = services.queue

    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="test-worker", ttl_seconds=60)

    async def cancel_batch_read(**_kwargs: Any) -> None:
        if worker_completed:
            task = await queue.claim_next_task("image")
            assert task is not None
            assert task["resource_id"] == grid.id

            def finish(current: GridGeneration) -> None:
                current.status = "completed"
                current.provider = "new-provider"
                current.model = "new-model"

            await asyncio.to_thread(gm.update, grid.id, finish)
            assert await queue.mark_task_succeeded(task["task_id"], {}) == 1
        raise asyncio.CancelledError

    monkeypatch.setattr(queue, "get_generation_batch", cancel_batch_read)
    with pytest.raises(asyncio.CancelledError):
        await invoke_declaration(
            REGENERATE_GRID, {"grid_id": grid.id}, _scope(services.projects, "media-p"), _caller(), services
        )

    saved = gm.get(grid.id)
    assert saved is not None
    if worker_completed:
        assert (saved.status, saved.provider, saved.model) == ("completed", "new-provider", "new-model")
    else:
        task = await queue.claim_next_task("image")
        assert task is not None
        assert task["resource_id"] == grid.id
        assert saved.status == "pending"


async def test_regenerate_grid_restores_prior_record_when_worker_offline(
    media_grid: tuple[Services, GridManager, GridGeneration],
) -> None:
    services, gm, grid = media_grid
    outcome = await invoke_declaration(
        REGENERATE_GRID, {"grid_id": grid.id}, _scope(services.projects, "media-p"), _caller(), services
    )
    assert isinstance(outcome.value, GenerationBatchReadModel)
    assert outcome.value.members
    assert all(not member.task_id for member in outcome.value.members)
    assert gm.get(grid.id) == grid


async def test_regenerate_grid_cancelled_during_pending_write(
    media_grid: tuple[Services, GridManager, GridGeneration], monkeypatch: pytest.MonkeyPatch
) -> None:
    from lib.script.grid import grid_manager as grid_manager_mod

    services, gm, grid = media_grid
    loop = asyncio.get_running_loop()
    real_write = grid_manager_mod.atomic_write_json

    def cancel_during_write(path: Path, data: Any) -> None:
        if isinstance(data, dict) and data.get("status") == "pending":
            loop.call_soon_threadsafe(request.cancel)
        real_write(path, data)

    monkeypatch.setattr(grid_manager_mod, "atomic_write_json", cancel_during_write)
    request = asyncio.create_task(
        invoke_declaration(
            REGENERATE_GRID, {"grid_id": grid.id}, _scope(services.projects, "media-p"), _caller(), services
        )
    )
    with pytest.raises(asyncio.CancelledError):
        await request
    assert gm.get(grid.id) == grid
    assert await services.queue.claim_next_task("image") is None


async def test_end_frame_grid_and_timeline_delete_contracts(
    media_grid: tuple[Services, GridManager, GridGeneration],
) -> None:
    services, gm, grid = media_grid
    manager, queue = services.projects, services.queue
    project_path = manager.get_project_path("media-p")
    (project_path / "storyboards").mkdir(parents=True, exist_ok=True)
    (project_path / "storyboards" / "scene_E1S01.png").write_bytes(_png_bytes())
    scope = _scope(manager, "media-p")

    selected = await invoke_declaration(
        MANAGE_END_FRAME,
        {
            "action": "select",
            "script": "episode_1.json",
            "shot_id": "E1S01",
            "source_path": "storyboards/scene_E1S01.png",
        },
        scope,
        _caller(),
        services,
    )
    assert selected.problem is None
    assert selected.value is not None
    assert selected.value.end_frame_image == "end_frames/scene_E1S01.png"

    removed = await invoke_declaration(
        MANAGE_END_FRAME,
        {"action": "remove", "script": "episode_1.json", "shot_id": "E1S01"},
        scope,
        _caller(),
        services,
    )
    assert removed.problem is None
    assert removed.value is not None
    assert removed.value.end_frame_image is None
    assert project_trash.list_records(project_path)

    grid_cap = await invoke_declaration(GET_MODEL_CAPABILITIES, {"media_type": "grid"}, scope, _caller(), services)
    assert grid_cap.problem is None
    assert grid_cap.value is not None
    assert "max_cell_count" in grid_cap.value["grid"]

    listed = await invoke_declaration(LIST_GRIDS, {"episode": 1}, scope, _caller(), services)
    assert listed.problem is None
    assert listed.value is not None
    assert listed.value.total == 1
    assert listed.value.grids[0]["id"] == grid.id

    missing_grid = await invoke_declaration(LIST_GRIDS, {"grid_id": "grid_does_not_exist"}, scope, _caller(), services)
    assert missing_grid.problem is not None
    assert missing_grid.problem.code == "grid_not_found"

    failed_regen = await invoke_declaration(
        REGENERATE_GRID,
        {"grid_id": grid.id},
        scope,
        CallerContext(source="session_mcp", user_id=DEFAULT_USER_ID, batch_waiter=None),
        services,
    )
    assert failed_regen.problem is not None or (
        failed_regen.value is not None
        and failed_regen.value.generation_result is not None
        and not failed_regen.value.generation_result.ok
    )
    restored_grid = gm.get(grid.id)
    assert restored_grid is not None
    assert restored_grid.status == "completed"
    assert restored_grid.provider == "doubao"
    assert restored_grid.model == "seedream"

    grid.status = "pending"
    gm.save(grid)
    await queue.enqueue_task(
        project_name="media-p",
        task_type="grid",
        media_type="image",
        resource_id=grid.id,
        script_file="episode_1.json",
        payload={},
        user_id=DEFAULT_USER_ID,
    )
    busy_regen = await invoke_declaration(REGENERATE_GRID, {"grid_id": grid.id}, scope, _caller(), services)
    assert busy_regen.problem is not None
    assert busy_regen.problem.code == "grid_generation_in_progress"

    created_tl = await invoke_declaration(
        MANAGE_TIMELINE,
        {"action": "create", "from": "script", "episode": 1, "name": "初剪"},
        scope,
        _caller(),
        services,
    )
    assert created_tl.problem is None
    assert created_tl.value is not None
    tl_id = created_tl.value.payload.timeline.id

    from server.services.tasks.render_tasks import timeline_render_resource_ids

    render_task_type, render_resource_ids = next(iter(timeline_render_resource_ids(tl_id).items()))
    render_task = await queue.enqueue_task(
        project_name="media-p",
        task_type=render_task_type,
        media_type="video",
        resource_id=render_resource_ids[0],
        payload={},
        user_id=DEFAULT_USER_ID,
    )
    busy_delete = await invoke_declaration(
        MANAGE_TIMELINE,
        {"action": "delete", "timeline": tl_id},
        scope,
        _caller(),
        services,
    )
    assert busy_delete.problem is not None
    assert busy_delete.problem.code == "edit_timeline_render_in_progress"

    await queue.cancel_task(render_task["task_id"])
    deleted_tl = await invoke_declaration(
        MANAGE_TIMELINE,
        {"action": "delete", "timeline": tl_id},
        scope,
        _caller(),
        services,
    )
    assert deleted_tl.problem is None
    assert deleted_tl.value is not None
    assert deleted_tl.value.payload.status == "deleted"


def test_read_only_subagent_whitelist_stays_isolated() -> None:
    from server.agent_toolset.toolset import ARCREEL_MCP_TOOL_IDS, READ_ONLY_TOOL_IDS, REVIEW_ROLE_TOOL_IDS

    review_tools = {"inspect_images", "inspect_video_units"}
    registered = set(ARCREEL_MCP_TOOL_IDS)
    assert review_tools <= REVIEW_ROLE_TOOL_IDS <= READ_ONLY_TOOL_IDS <= registered


@pytest.mark.parametrize("filters", [{"episode": 2}, {"script": "episode_2.json"}])
async def test_grid_id_respects_filters(media_grid, filters):
    services, _, grid = media_grid
    result = await invoke_declaration(
        LIST_GRIDS, {"grid_id": grid.id, **filters}, _scope(services.projects, "media-p"), _caller(), services
    )
    assert result.value is not None
    assert result.value.grids == []
    assert result.value.total == 0


@pytest.mark.parametrize("task_id", ["queued-task", ""], ids=["failed", "not_queued"])
async def test_failed_grid_regeneration_reports_grid_identity(media_grid, task_id):
    from lib.generation.generation_queue_client import BatchTaskResult
    from lib.generation.generation_result import GenerationAction, GenerationProblem, encode_generation_problem
    from server.services.grid.grid_submission import grid_artifact_key

    services, _, grid = media_grid
    problem = GenerationProblem(code="provider_error", detail="请稍后重试", action=GenerationAction.RETRY)
    raw_error = encode_generation_problem(problem) if task_id else "RAW_ENQUEUE_ERROR"
    failure = BatchTaskResult(grid.id, task_id, "failed", error=raw_error, enqueue_problem=None if task_id else problem)
    waiter_calls = 0

    async def waiter(**_kwargs):
        nonlocal waiter_calls
        waiter_calls += 1
        return [], [failure]

    result = await invoke_declaration(
        REGENERATE_GRID,
        {"grid_id": grid.id},
        _scope(services.projects, "media-p"),
        CallerContext(user_id=DEFAULT_USER_ID, source="session_mcp", batch_waiter=waiter),
        services,
    )
    assert waiter_calls == 1
    assert isinstance(result.value, dict)
    items = result.value["generation_result"].items
    key = grid_artifact_key(grid.episode, grid.id)
    assert [(item.unit_id, item.artifact_key, item.artifact_path) for item in items] == [
        (scene_id, key.encode(), f"grids/{grid.id}.png") for scene_id in grid.scene_ids
    ]
    for item in items:
        assert item.task_state == ("failed" if task_id else "not_queued")
        assert item.problem == problem
    assert problem.detail in result.value["summary"]
    assert raw_error not in result.value["summary"]
    assert problem.code not in result.value["summary"]


async def test_list_grids_strips_persisted_traceback_host_paths_and_credentials(
    media_grid: tuple[Services, GridManager, GridGeneration],
) -> None:
    import traceback

    services, gm, grid = media_grid
    host_path = "/Users/alice/secret-host/grid_runner.py"
    api_key = "sk-test-secret-key-987654321"
    bearer_token = "tok-secret-abc123"
    url_password = "pass-secret-456"
    query_secret = "query-secret-xyz"

    def _failing_helper() -> None:
        raise RuntimeError(
            f"upstream grid generation failed at {host_path} with api_key={api_key} "
            f"Authorization: Bearer {bearer_token} "
            f"https://user:{url_password}@api.example.com/v1?api_key={query_secret}"
        )

    with pytest.raises(RuntimeError) as exc_info:
        _failing_helper()
    raw_traceback = "".join(traceback.format_exception(exc_info.value))

    assert "Traceback (most recent call last):" in raw_traceback
    assert __file__ in raw_traceback

    grid.status = "failed"
    grid.error_message = raw_traceback
    gm.save(grid)

    listed = await invoke_declaration(
        LIST_GRIDS,
        {"grid_id": grid.id},
        _scope(services.projects, "media-p"),
        _caller(),
        services,
    )
    assert listed.problem is None
    assert listed.value is not None
    assert listed.value.total == 1
    error_message = listed.value.grids[0]["error_message"]
    assert isinstance(error_message, str)
    assert error_message
    assert "Traceback" not in error_message
    assert 'File "' not in error_message
    assert "_failing_helper" not in error_message
    assert __file__ not in error_message
    assert host_path not in error_message
    for secret in (api_key, bearer_token, url_password, query_secret):
        assert secret not in error_message
    assert "upstream grid generation failed" in error_message
    assert "••••" in error_message


async def test_list_grids_preserves_structured_failure_code_and_redacts_params(
    media_grid: tuple[Services, GridManager, GridGeneration],
) -> None:
    from lib.generation.task_failure import encode_failure

    services, gm, grid = media_grid
    secret = "sk-structured-secret-987654"
    grid.status = "failed"
    grid.error_message = encode_failure(
        "provider_rejected",
        status=401,
        provider_reason=f"invalid api_key={secret} from /opt/arcreel/secret.py",
    )
    gm.save(grid)

    listed = await invoke_declaration(
        LIST_GRIDS,
        {"grid_id": grid.id},
        _scope(services.projects, "media-p"),
        _caller(),
        services,
    )
    assert listed.problem is None
    assert listed.value is not None
    error_message = listed.value.grids[0]["error_message"]
    assert isinstance(error_message, str)
    assert error_message.startswith("[provider_rejected]")
    assert secret not in error_message
    assert "/opt/arcreel/secret.py" not in error_message
    assert "••••" in error_message


async def test_failed_regeneration_sanitizes_worker_error_and_summary(media_grid):
    from lib.generation.generation_queue_client import BatchTaskResult

    services, _, grid = media_grid
    failure = BatchTaskResult(
        grid.id, "queued-task", "failed", error="upstream failed api_key=sk-worker-secret-12345 at /srv/private/grid.py"
    )

    async def _waiter(**_kwargs):
        return [], [failure]

    result = await invoke_declaration(
        REGENERATE_GRID,
        {"grid_id": grid.id},
        _scope(services.projects, "media-p"),
        CallerContext(user_id=DEFAULT_USER_ID, source="session_mcp", batch_waiter=_waiter),
        services,
    )
    assert isinstance(result.value, dict)
    [item] = result.value["generation_result"].items
    assert item.problem.detail == "upstream failed api_key=•••• at <path>"
    summary = result.value["summary"]
    assert item.problem.detail in summary
    assert "sk-worker-secret-12345" not in summary
    assert "/srv/private/grid.py" not in summary


async def test_list_grids_returns_generation_problem_detail(media_grid):
    from lib.generation.generation_result import GenerationAction, GenerationProblem, encode_generation_problem

    services, gm, grid = media_grid
    grid.status = "failed"
    grid.error_message = encode_generation_problem(
        GenerationProblem(code="provider_error", detail="failed at /srv/private/grid.py", action=GenerationAction.RETRY)
    )
    gm.save(grid)
    listed = await invoke_declaration(
        LIST_GRIDS, {"grid_id": grid.id}, _scope(services.projects, "media-p"), _caller(), services
    )
    assert listed.value is not None
    assert listed.value.grids[0]["error_message"] == "failed at <path>"
