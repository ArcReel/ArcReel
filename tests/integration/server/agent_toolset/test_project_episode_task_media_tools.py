"""Issue #4253 高价值边界与契约测试。

锁定：
1. ``patch_project`` 与 Web ``PATCH /api/v1/projects/{name}`` 共享校验与事务写入入口（含广告/非广告跨字段互斥、风格模板与模型设置）；
2. ``manage_episode`` 集生命周期（新建、调序、空白正式脚本、两步确认移入回收站及在途任务拒绝）；
3. ``list_active_tasks``、``cancel_task``（严格拒绝跨项目 task_id 与运行中任务）及 ``get_project_cost``；
4. ``manage_end_frame``（尾帧选定/移除进回收站、参考生视频拒绝）、``get_model_capabilities(media_type="grid")``、
   ``list_grids``、``regenerate_grid`` 以及 ``manage_timeline(action="delete")``（回收站契约与在途渲染拒绝）；
5. 只读视觉评审子智能体白名单持续与全部新增写/控制工具隔离。
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from lib.config.resolver import ConfigResolver
from lib.db.base import DEFAULT_USER_ID, utc_now
from lib.db.models.api_call import ApiCall
from lib.db.models.task import Task
from lib.generation.generation_queue import GenerationQueue
from lib.project import project_trash
from lib.project.project_manager import ProjectManager
from lib.script.grid.grid_manager import GridManager
from lib.script.grid.models import GridGeneration
from server.agent_runtime.agent_access_policy import AgentAccessPolicy
from server.agent_toolset.declaration import invoke_declaration
from server.agent_toolset.edit_timelines import MANAGE_TIMELINE
from server.agent_toolset.episode_planning import MANAGE_EPISODE
from server.agent_toolset.generation_batches import CANCEL_TASK, GET_PROJECT_COST, LIST_ACTIVE_TASKS
from server.agent_toolset.grid_storyboards import LIST_GRIDS, REGENERATE_GRID
from server.agent_toolset.media_generation import MANAGE_END_FRAME
from server.agent_toolset.orientation import GET_MODEL_CAPABILITIES
from server.agent_toolset.repair_channel import PATCH_PROJECT
from server.services.project.workflow_planner import WorkflowPlanner
from server.tool_runtime import CallerContext, ProjectScope, Services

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


async def test_end_frame_grid_and_timeline_delete_contracts(tmp_path: Path, bound_db_factory: Any) -> None:
    manager, queue, services = _services(tmp_path, bound_db_factory)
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
    gm.save(grid)

    listed = await invoke_declaration(LIST_GRIDS, {"episode": 1}, scope, _caller(), services)
    assert listed.problem is None
    assert listed.value is not None
    assert listed.value.total == 1
    assert listed.value.grids[0]["id"] == grid.id

    missing_grid = await invoke_declaration(LIST_GRIDS, {"grid_id": "grid_does_not_exist"}, scope, _caller(), services)
    assert missing_grid.problem is not None
    assert missing_grid.problem.code == "grid_not_found"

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
    write_or_control_tools = {
        "patch_project",
        "manage_episode",
        "cancel_task",
        "manage_end_frame",
        "regenerate_grid",
        "manage_timeline",
    }
    for agent_name, allowed in AgentAccessPolicy.READ_ONLY_SUBAGENT_TOOLS.items():
        bare_names = {tool.removeprefix("mcp__arcreel__") for tool in allowed}
        assert bare_names.isdisjoint(write_or_control_tools), (
            f"只读子智能体 {agent_name} 白名单不应包含写/控制工具: {bare_names & write_or_control_tools}"
        )
