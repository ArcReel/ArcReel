"""视频准入、逐目标提交和调用方隔离。"""

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from lib.db.models.user import User
from server.services.runtime import ToolOutcome
from tests.factories import make_video_request_facts
from tests.fakes import use_reference_projection
from tests.integration.server.agent_tool_support import (
    ToolHarness,
    fake_reference_projection,
    reference_video_script,
    run_generate_videos,
    session_mcp_client,
    use_reference_route,
)


@pytest.fixture(autouse=True)
def storyboard_request_facts(set_admission_video_request_facts) -> None:
    facts = make_video_request_facts(provider_id="fake", model_id="fake-video", audio_switch_controllable=True)
    set_admission_video_request_facts(facts)


_EPISODE_1 = {"scope": "episode", "episode_id": 1}
_ALL = {"scope": "all"}
_UNREADABLE_CLIP = "../outside/E1S02.mp4"


def _admission_codes(out: ToolOutcome[Any]) -> dict[str, list[str]]:
    assert isinstance(out.value, dict)
    return {
        unit["unit_id"]: [problem["code"] for problem in unit["problems"]]
        for unit in out.value["batch_admission"]["units"]
    }


async def test_video_batch_submits_free_targets_while_reporting_occupied_targets(
    fake_ctx: ToolHarness, concurrent_session_factory
) -> None:
    """只在当前用户内去重，输入冲突不阻止其他目标。"""
    fake_ctx.pm.script_payload["segments"] = [
        {"segment_id": "E1S01", "novel_text": "第一段旁白。", "video_prompt": "第一镜"},
        {"segment_id": "E1S02", "novel_text": "第二段旁白。", "video_prompt": "第二镜"},
    ]
    project_dir = fake_ctx.pm.get_project_path("demo")
    for segment_id in ("E1S01", "E1S02"):
        image = project_dir / "storyboards" / f"scene_{segment_id}.png"
        image.write_bytes(b"png")
        for item in fake_ctx.pm.script_payload["segments"]:
            if item["segment_id"] == segment_id:
                item["generated_assets"] = {"storyboard_image": f"storyboards/scene_{segment_id}.png"}

    async with concurrent_session_factory() as session:
        session.add(User(id="tenant-user", username="tenant-user"))
        await session.commit()
    from dataclasses import replace

    fake_ctx.caller = replace(fake_ctx.caller, user_id="tenant-user", batch_waiter=None)
    other_user = await fake_ctx.queue.enqueue_task(
        project_name="demo",
        task_type="video",
        media_type="video",
        resource_id="E1S01",
        script_file="episode_1.json",
    )
    occupied = await fake_ctx.queue.enqueue_task(
        project_name="demo",
        task_type="video",
        media_type="video",
        resource_id="E1S02",
        script_file="episode_1.json",
        user_id="tenant-user",
    )
    caller_active = await fake_ctx.queue.get_active_tasks_for_resources(
        project_name="demo",
        task_type="video",
        resource_ids=["E1S01", "E1S02"],
        script_file="episode_1.json",
        user_id="tenant-user",
    )
    assert (await fake_ctx.queue.get_task(other_user["task_id"])) is not None
    assert [task["task_id"] for task in caller_active] == [occupied["task_id"]]

    out = await run_generate_videos(fake_ctx, _EPISODE_1)

    other_task = await fake_ctx.queue.get_task(other_user["task_id"])
    occupied_task = await fake_ctx.queue.get_task(occupied["task_id"])
    assert other_task is not None
    assert other_task["user_id"] == "default"
    assert occupied_task is not None
    assert occupied_task["user_id"] == "tenant-user"
    assert {m.unit_id: m.receipt for m in out.value.members} == {"E1S01": "submitted", "E1S02": "conflict"}


_WEB_SCRIPT_FILE = "scripts/episode_1.json"


def _enqueue_reference_video_as_web(fake_ctx: ToolHarness) -> Any:
    return fake_ctx.queue.enqueue_task(
        project_name="demo",
        task_type="reference_video",
        media_type="video",
        resource_id="E1U1",
        payload={},
        script_file=_WEB_SCRIPT_FILE,
        provider_id="fake",
    )


async def test_submit_generation_waiting_for_duration_confirmation_is_not_an_error(fake_ctx, monkeypatch):
    use_reference_route(fake_ctx)
    fake_ctx.pm.script_payload = reference_video_script()
    use_reference_projection(monkeypatch, fake_reference_projection(slot_for=lambda *_: SimpleNamespace(seconds=8)))
    async with session_mcp_client(
        project_name=fake_ctx.project_name, data_root=fake_ctx.data_root, services_factory=lambda _: fake_ctx.services
    ) as session:
        request = {"scope": "single", "action": "video", "episode_id": 1, "unit_ids": ["E1U1"]}
        quote = await session.call_tool("estimate_generation", request)
        assert not (fake_ctx.project_path / "reference_videos").exists()
        assert quote.structured_content["targets"] == []
        assert quote.structured_content["skipped"][0]["request_duration_seconds"] == 8
        confirmed = await session.call_tool(
            "estimate_generation", {**request, "confirmed_request_durations": {"E1U1": 8}}
        )
        assert confirmed.structured_content["targets"] == [{"unit_id": "E1U1", "kind": "new"}]
        pending = await session.call_tool("submit_generation", request)
    assert not pending.is_error
    assert pending.structured_content["batch_admission"]["decision"] == "confirmation_required"
    assert pending.structured_content["generation_batch"]["members"][0]["task_id"] is None


async def test_web_route_enqueue_dedupes_to_the_task_the_agent_tool_already_queued(
    fake_ctx: ToolHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Agent 先入队同一单元：Web 路由随后的入队落在同一个任务上，只产生一个任务。"""
    use_reference_projection(monkeypatch, fake_reference_projection())
    use_reference_route(fake_ctx)
    fake_ctx.pm.script_payload = reference_video_script()
    agent_task_ids: list[str] = []

    async def enqueue_as_agent(*, specs, **_batch_kwargs):
        for spec in specs:
            queued = await fake_ctx.queue.enqueue_task(
                project_name="demo",
                task_type=spec.task_type,
                media_type=spec.media_type,
                resource_id=spec.resource_id,
                payload=spec.payload,
                script_file=spec.script_file,
                provider_id="fake",
            )
            agent_task_ids.append(queued["task_id"])
        return [], []

    out = await run_generate_videos(fake_ctx, _EPISODE_1, batch_waiter=enqueue_as_agent)

    assert out.problem is None, out
    assert len(agent_task_ids) == 1
    web = await _enqueue_reference_video_as_web(fake_ctx)
    assert web["deduped"] is True
    assert web["task_id"] == agent_task_ids[0]


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"video_clip": _UNREADABLE_CLIP}, "generation_artifact_state_unavailable"),
        ({"characters_in_segment": ["无名氏"]}, "reference_asset_unregistered"),
    ],
)
async def test_one_unusable_target_does_not_withhold_the_other_video(fake_ctx: ToolHarness, changes, code):
    from dataclasses import replace

    fake_ctx.caller = replace(fake_ctx.caller, batch_waiter=None)
    image = "storyboards/scene_E1S02.png"
    fake_ctx.pm.script_payload["segments"].append(
        {
            "segment_id": "E1S02",
            "image_prompt": "山道清晨",
            "novel_text": "清晨的山道上落着薄雾。",
            "video_prompt": "镜头推近",
            "duration_seconds": 4,
            "characters_in_segment": changes.get("characters_in_segment", []),
            "generated_assets": {"storyboard_image": image, "video_clip": changes.get("video_clip")},
        }
    )
    (fake_ctx.project_path / "storyboards").mkdir(parents=True, exist_ok=True)
    (fake_ctx.project_path / image).write_bytes(b"png")
    out = await run_generate_videos(fake_ctx, _ALL)
    members = {m.unit_id: m for m in out.value.members}
    assert members["E1S01"].task_id
    assert members["E1S02"].problem.code == code
    assert members["E1S02"].task_id is None


async def test_generate_reference_episode_refuses_a_non_scalar_unit_id(
    fake_ctx: ToolHarness,
) -> None:
    """整集参考生成遇到非标量 unit_id：它按位置记名拒收，健康的兄弟条目不会独自入队计费。"""

    use_reference_route(fake_ctx)
    script = reference_video_script()
    healthy = script["video_units"][0]
    script["video_units"] = [{**healthy, "unit_id": ["U9"]}, healthy]
    fake_ctx.pm.script_payload = script
    enqueue = AsyncMock(return_value=([], []))

    out = await run_generate_videos(fake_ctx, _EPISODE_1, batch_waiter=enqueue)

    enqueue.assert_not_awaited()
    codes = _admission_codes(out)
    assert codes["video_units[0]"] == ["generation_unit_request_invalid"]
    assert healthy["unit_id"] in codes


async def test_generate_reference_units_refuses_a_duplicated_named_unit(
    fake_ctx: ToolHarness,
) -> None:
    """点名的 unit 在剧本里有两份：无从判定要做哪一条，整批停在建任务之前。"""

    use_reference_route(fake_ctx)
    script = reference_video_script()
    script["video_units"] = [*script["video_units"], {**script["video_units"][0]}]
    fake_ctx.pm.script_payload = script
    duplicated_id = script["video_units"][0]["unit_id"]
    enqueue = AsyncMock(return_value=([], []))

    out = await run_generate_videos(
        fake_ctx, {"scope": "selected", "ids": [duplicated_id]}, batch_waiter=enqueue, force=True
    )

    enqueue.assert_not_awaited()
    assert _admission_codes(out) == {duplicated_id: ["generation_unit_request_invalid"]}


async def test_generate_reference_videos_blocks_pending_authoring_in_preview_and_submit(
    fake_ctx: ToolHarness,
) -> None:
    """参考生视频待编写单元（非空规划正文）：MCP 预检 submittable=False，正式提交零入队（含单条 scene）。"""

    use_reference_route(fake_ctx)
    script = reference_video_script()
    unit_id = script["video_units"][0]["unit_id"]
    script["video_units"][0]["pending_authoring"] = True
    fake_ctx.pm.script_payload = script
    enqueue = AsyncMock(return_value=([], []))

    preview = await run_generate_videos(fake_ctx, _EPISODE_1, preview=True, batch_waiter=enqueue)
    assert preview.problem is None
    quote = preview.value["video_quote"]
    assert quote["submittable"] is False
    assert quote["units"][0]["unit_id"] == unit_id
    assert quote["units"][0]["outcome"] == "blocked"
    assert [p["code"] for p in quote["units"][0]["problems"]] == ["script_prompt_pending"]
    enqueue.assert_not_awaited()

    submit_ep = await run_generate_videos(fake_ctx, _EPISODE_1, batch_waiter=enqueue)
    assert submit_ep.value["batch_admission"]["decision"] == "blocked"
    assert _admission_codes(submit_ep) == {unit_id: ["script_prompt_pending"]}
    enqueue.assert_not_awaited()

    submit_single = await run_generate_videos(
        fake_ctx, {"scope": "scene", "ids": [unit_id]}, batch_waiter=enqueue, force=True
    )
    assert submit_single.value["batch_admission"]["decision"] == "blocked"
    assert _admission_codes(submit_single) == {unit_id: ["script_prompt_pending"]}
    enqueue.assert_not_awaited()


async def test_generate_storyboard_videos_blocks_pending_authoring_even_with_non_empty_prompt(
    fake_ctx: ToolHarness,
) -> None:
    """分镜图生视频待编写分镜即使 video_prompt 非空，MCP 预检与正式提交都必须阻断且零入队。"""

    fake_ctx.pm.script_payload["segments"][0]["video_prompt"] = "碰巧非空的视频提示词"
    fake_ctx.pm.script_payload["segments"][0]["pending_authoring"] = True
    enqueue = AsyncMock(return_value=([], []))

    preview = await run_generate_videos(fake_ctx, _EPISODE_1, preview=True, batch_waiter=enqueue)
    assert preview.problem is None
    quote = preview.value["video_quote"]
    assert quote["submittable"] is False
    assert quote["units"][0]["unit_id"] == "E1S01"
    assert quote["units"][0]["outcome"] == "blocked"
    assert [p["code"] for p in quote["units"][0]["problems"]] == ["script_prompt_pending"]
    enqueue.assert_not_awaited()

    submit = await run_generate_videos(fake_ctx, _EPISODE_1, batch_waiter=enqueue)
    assert submit.value["batch_admission"]["decision"] == "blocked"
    assert _admission_codes(submit) == {"E1S01": ["script_prompt_pending"]}
    enqueue.assert_not_awaited()


@pytest.mark.parametrize("phase", ["sources", "enqueue", "remote"])
async def test_export_does_not_enqueue_a_resolved_gap(fake_ctx, monkeypatch, phase):
    from dataclasses import replace

    from lib.edit_timeline import EditTimelineService, RevisionAuthor, service
    from lib.edit_timeline.operations import DeleteClip
    from lib.project.project_manager import ProjectManager
    from tests.integration.server.agent_tool_support import run_declared_tool

    fake_ctx.pm.mirror_to_disk()
    fake_ctx.pm = ProjectManager(fake_ctx.data_root)
    fake_ctx.caller = replace(fake_ctx.caller, batch_waiter=None)
    timelines = EditTimelineService(fake_ctx.pm)
    author = RevisionAuthor(kind="creator", user_id="default")
    view = await timelines.create_from_script("demo", episode=1, name="初剪", author=author)
    owner, method = (service, "load_episode_sources") if phase == "sources" else (fake_ctx.queue, "enqueue_task")
    original = getattr(owner, method)

    def select_remote():
        from lib.artifacts.sqlite_history import SQLiteHistory
        from lib.material.storage import ObjectLocator
        from lib.project.resource_paths import resource_relative_path
        from tests.factories import add_typed_video_version

        root = fake_ctx.pm.get_project_path("demo")
        history = SQLiteHistory(root)
        if not history.is_enabled():
            history.create({})
        add_typed_video_version(root, "videos", "E1S01")
        records = history.resources([("videos", "E1S01")])
        record = records["videos"]["E1S01"]["versions"][-1]
        record["storage"] = ObjectLocator(1, "bucket", "video.mp4").to_record()
        history.save(records)
        (root / record["file"]).unlink()
        (root / resource_relative_path("videos", "E1S01")).unlink()

    async def resolve_gap(*args, **kwargs):
        monkeypatch.setattr(owner, method, original)
        if phase == "remote":
            from lib.infra.async_thread import run_sync_transaction

            await run_sync_transaction(select_remote)
            return await original(*args, **kwargs)
        await timelines.edit(
            "demo",
            view.timeline.id,
            base_revision=1,
            summary="删片",
            operations=[DeleteClip(op="delete", clip="c1")],
            author=author,
        )
        return await original(*args, **kwargs)

    monkeypatch.setattr(owner, method, resolve_gap)
    outcome = await run_declared_tool(
        "submit_generation",
        fake_ctx,
        {"scope": "export", "action": "video", "timeline_id": view.timeline.id, "revision": 1, "unit_ids": ["E1S01"]},
    )
    assert (await fake_ctx.queue.list_tasks(project_name="demo"))["items"] == []
    if phase == "remote":
        assert outcome.problem is None
        assert outcome.value.counts.failed == 0
    else:
        assert outcome.problem is not None
        assert outcome.problem.code == "edit_timeline_revision_conflict"
