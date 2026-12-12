import asyncio
import contextlib
import json
import threading

import pytest
from fastapi import Depends, FastAPI
from httpx2 import ASGITransport, AsyncClient

from lib.artifacts.artifact_activation import register_current_artifact, register_current_resource_artifact
from lib.artifacts.artifact_manifest import ArtifactKey
from lib.artifacts.version_manager import MANUAL_UPLOAD_VERSION_SOURCE, VersionManager
from lib.edit_timeline import EditTimelineService
from lib.generation.generation_queue import GenerationQueue
from lib.project.focus import WindowSource, WorkerSource
from lib.project.project_change_hints import (
    change_origin,
    emit_project_change_batch,
    emit_project_change_hint,
    project_change_source,
)
from lib.project.project_manager import ProjectManager
from lib.project.project_summary import ProjectSummaryService
from lib.workflow.workflow_plan import WorkflowPlanRequest
from lib.workflow.workflow_state import WorkflowStateService, workflow_finished
from server.agent_toolset.edit_timelines import MANAGE_TIMELINE
from server.http.dependencies import bind_window_origin, require_project_migration_ok
from server.routers.assets import characters
from server.routers.generation import generate
from server.routers.projects import edit_timelines
from server.services.project.project_events import (
    PROJECT_DELETED_EVENT,
    ProjectEventService,
    read_project_state,
)
from server.services.project.project_state_projection import ProjectState
from server.services.project.workflow_planner import WorkflowPlanner
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.factories import make_test_video
from tests.fakes import bind_session_factory, use_generation_queue, use_project_manager
from tests.integration.server.agent_tool_support import ToolHarness, run_declared_tool


class _ControlledReader:
    """read_state seam 的测试 adapter：委托真实只读加载；设了 ``hook`` 后每次读盘经它放行。"""

    def __init__(self, pm: ProjectManager):
        self._pm = pm
        self.hook = None

    def __call__(self, project_name: str) -> ProjectState:
        def read() -> ProjectState:
            return read_project_state(self._pm, project_name)

        return read() if self.hook is None else self.hook(read)


def _pending_assets() -> dict:
    return {
        "storyboard_image": None,
        "video_clip": None,
        "video_uri": None,
        "status": "pending",
    }


def _terminal_task_change(task_id: str) -> dict:
    """任务终态事件：触发显式重建，且不描述任何文件侧实体变更。"""
    return {
        "entity_type": "task",
        "action": "task_succeeded",
        "entity_id": task_id,
        "label": task_id,
        "important": False,
        "task_type": "video",
    }


async def _next_event(stream, *, timeout: float) -> tuple[str, dict]:  # noqa: ASYNC109 -- 测试轮询 helper 的等待上限，非生产取消语义
    """Pull the next real (event_name, payload) tuple, skipping ``_idle`` sentinels."""

    async def _pull() -> tuple[str, dict]:
        async for item in stream:
            if isinstance(item, dict):
                if item.get("type") == "_idle":
                    continue
                raise AssertionError(f"unexpected dict sentinel: {item}")
            return item
        raise AssertionError("stream ended before a real event arrived")

    return await asyncio.wait_for(_pull(), timeout=timeout)


@pytest.mark.parametrize("entry", ["agent", "http"])
async def test_timeline_creation_refreshes_project_events_and_completes_workflow(tmp_path, db_factory, entry):
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    pm.create_project_metadata(
        "demo", "Demo", "", "ad", target_duration=4, extras={"generation_mode": "reference_video"}
    )
    project_path = pm.get_project_path("demo")
    pm.save_script(
        "demo",
        {
            "episode": 1,
            "title": "广告",
            "content_mode": "ad",
            "generation_mode": "reference_video",
            "video_units": [
                {
                    "unit_id": "E1U01",
                    "text": "镜头",
                    "duration_seconds": 4,
                    "generated_assets": {"video_clip": "reference_videos/E1U01.mp4"},
                }
            ],
        },
        "episode_1.json",
    )
    register_current_artifact(project_path, ArtifactKey.episode_script(1))
    staged = tmp_path / "video.mp4"
    make_test_video(staged, duration_sec=1)
    VersionManager(project_path).commit_staged_version(
        "reference_videos",
        "E1U01",
        "",
        staged_file=staged,
        current_file=project_path / "reference_videos/E1U01.mp4",
        source=MANUAL_UPLOAD_VERSION_SOURCE,
    )
    register_current_resource_artifact(
        project_path, resource_type="reference_videos", resource_id="E1U01", script_file="scripts/episode_1.json"
    )
    queue = GenerationQueue(session_factory=db_factory, project_manager=pm)
    planner = WorkflowPlanner(pm)
    request = WorkflowPlanRequest(episode_id=1)
    before = await planner.get_plan("demo", request, queue=queue)
    assert before.next_action.type == "create_edit_timeline"
    assert before.steps[-1].state == "ready"

    service = ProjectEventService(tmp_path, poll_interval=30)
    await service.start()
    try:
        async with service.stream_events("demo") as stream:
            assert (await anext(stream))[0] == "snapshot"
            with project_change_source("worker") if entry == "agent" else contextlib.nullcontext():
                if entry == "agent":
                    created = await run_declared_tool(
                        MANAGE_TIMELINE,
                        ToolHarness("demo", tmp_path / "projects", pm, queue=queue),
                        {"action": "create", "from": "script", "episode": 1, "name": "完整版"},
                    )
                    assert created.problem is None
                else:
                    app = FastAPI(dependencies=[Depends(bind_window_origin)])
                    override_auth(app)
                    app.dependency_overrides[require_project_migration_ok] = lambda: None
                    app.dependency_overrides[edit_timelines.get_edit_timeline_service] = lambda: EditTimelineService(pm)
                    app.dependency_overrides[edit_timelines.get_workflow_state_service] = lambda: WorkflowStateService(
                        pm
                    )
                    app.include_router(edit_timelines.router)
                    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                        response = await client.post(
                            "/projects/demo/episodes/1/edit-timelines",
                            headers={"X-ArcReel-Window-Id": "tab-2"},
                            json={"from": "script", "name": "完整版"},
                        )
                    assert response.status_code == 201
            event_name, payload = await _next_event(stream, timeout=1)
            assert event_name == "changes"
            assert payload["source"] == ("worker" if entry == "agent" else "webui")
            assert payload["changes"][0]["entity_type"] == "episode"
            assert payload["changes"][0]["episode"] == 1
            target = payload["changes"][0]["target"]
            assert target["kind"] == "timeline"
            assert target["episode_id"] == 1
            assert target["version"] == 1
            if entry == "http":
                assert payload["origin"] == {"kind": "webui", "window_id": "tab-2"}
            after = await planner.get_plan("demo", request, queue=queue)
            assert after.next_action.type == "none"
            assert workflow_finished(after.status)
            assert after.steps[-1].state == "completed"
    finally:
        await service.shutdown()


class TestProjectEventService:
    @pytest.mark.asyncio
    async def test_emitted_batch_is_broadcast_without_waiting_for_snapshot_diff(self, tmp_path):
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")

        service = ProjectEventService(tmp_path, poll_interval=1.0)
        await service.start()

        async with service.stream_events("demo", idle_timeout=0.1) as stream:
            event_name, snapshot = await anext(stream)
            assert event_name == "snapshot"
            assert snapshot["fingerprint"]

            emit_project_change_batch(
                "demo",
                [
                    {
                        "entity_type": "segment",
                        "action": "storyboard_ready",
                        "entity_id": "E1S01",
                        "label": "分镜「E1S01」",
                        "important": True,
                    }
                ],
                source="worker",
            )

            event_name, payload = await _next_event(stream, timeout=1.0)
            assert event_name == "changes"
            assert payload["source"] == "worker"
            assert payload["fingerprint"] == snapshot["fingerprint"]
            assert payload["changes"][0]["action"] == "storyboard_ready"

        await service.shutdown()

    @pytest.mark.asyncio
    async def test_stale_rebuild_does_not_broadcast_reverse_diff(self, tmp_path):
        """两次显式重建读盘耗时不同而乱序结算时，先读到旧盘的一方不广播反向变更。

        补扫对基线做 diff，故陈旧快照被写回基线会把实际存在的实体 diff 成 ``deleted``。
        重建锁把「读盘 → 结算基线 → 广播」串成一段读-改-写，后发起的一方等到前一方
        结算完才读盘，读到的必然更新。
        """
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")

        reader = _ControlledReader(pm)
        service = ProjectEventService(tmp_path, poll_interval=30.0, read_state=reader)
        await service.start()

        release_first = asyncio.Event()

        try:
            async with service.stream_events("demo", idle_timeout=0.1) as stream:
                event_name, _snapshot = await anext(stream)
                assert event_name == "snapshot"

                calls = 0
                first_read_done = asyncio.Event()
                second_read_done = asyncio.Event()
                loop = asyncio.get_running_loop()

                def _read_holding_first(read):
                    nonlocal calls
                    calls += 1
                    index = calls
                    result = read()
                    if index == 1:
                        loop.call_soon_threadsafe(first_read_done.set)
                        asyncio.run_coroutine_threadsafe(release_first.wait(), loop).result(timeout=5)
                    else:
                        loop.call_soon_threadsafe(second_read_done.set)
                    return result

                reader.hook = _read_holding_first

                emit_project_change_batch("demo", [_terminal_task_change("task-1")], source="worker")
                await asyncio.wait_for(first_read_done.wait(), timeout=5.0)

                project_json = pm.get_project_path("demo") / "project.json"
                data = json.loads(project_json.read_text(encoding="utf-8"))
                data.setdefault("characters", {})["新角色"] = {"name": "新角色", "description": "d"}
                project_json.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

                # 第二次重建：无锁时它能在此期间读到新盘并抢先结算，等它的读盘完成信号，
                # 不用固定 sleep（调度慢于 sleep 时第二次重建还没开始，摘掉锁也测不出回归）。
                # 有锁时它被挡在锁外、信号必然等不到，这时超时本身就是锁生效的证据。
                emit_project_change_batch("demo", [_terminal_task_change("task-2")], source="worker")
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(second_read_done.wait(), timeout=1.0)
                release_first.set()

                broadcast_changes = []
                for _ in range(2):
                    event_name, payload = await _next_event(stream, timeout=5.0)
                    assert event_name == "changes"
                    broadcast_changes.extend(payload["changes"])
                while True:
                    try:
                        event_name, payload = await _next_event(stream, timeout=0.5)
                    except TimeoutError:
                        break
                    assert event_name == "changes"
                    broadcast_changes.extend(payload["changes"])

                character_changes = [change for change in broadcast_changes if change["entity_type"] == "character"]
                assert [change["action"] for change in character_changes] == ["created"]
        finally:
            # 断言或 _next_event 提前失败时，被刻意挂起的重建线程仍卡在 release_first 上，
            # 放行后 shutdown 才收得掉 watch task 与 project_change_hints 的全局监听注册。
            release_first.set()
            await service.shutdown()

    @pytest.mark.asyncio
    async def test_emitted_batch_does_not_duplicate_change_it_already_describes(self, tmp_path):
        """资产已落盘再发本批事件（worker 成功路径的真实次序）时，补扫不重复广播同一条变更。"""
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")

        script = {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "segments": [
                {
                    "segment_id": "E1S01",
                    "narration_text": "开场",
                    "image_prompt": "p",
                    "video_prompt": "v",
                    "characters_in_scene": [],
                    "scenes": [],
                    "props": [],
                    "generated_assets": _pending_assets(),
                }
            ],
        }
        with project_change_source("filesystem"):
            pm.save_script("demo", script, "episode_1.json", validate=False)

        service = ProjectEventService(tmp_path, poll_interval=30.0)
        await service.start()

        try:
            async with service.stream_events("demo", idle_timeout=0.1) as stream:
                event_name, _snapshot = await anext(stream)
                assert event_name == "snapshot"

                script["segments"][0]["generated_assets"]["storyboard_image"] = "storyboards/E1S01.png"
                script_path = pm.get_project_path("demo") / "scripts" / "episode_1.json"
                script_path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

                emit_project_change_batch(
                    "demo",
                    [
                        {
                            "entity_type": "segment",
                            "action": "storyboard_ready",
                            "entity_id": "E1S01",
                            "label": "分镜「E1S01」",
                            "important": True,
                            "script_file": "episode_1.json",
                            "episode": 1,
                        }
                    ],
                    source="worker",
                )

                broadcast_changes = []
                event_name, payload = await _next_event(stream, timeout=2.0)
                assert event_name == "changes"
                broadcast_changes.extend(payload["changes"])
                while True:
                    try:
                        event_name, payload = await _next_event(stream, timeout=0.5)
                    except TimeoutError:
                        break
                    assert event_name == "changes"
                    broadcast_changes.extend(payload["changes"])

                ready = [
                    change
                    for change in broadcast_changes
                    if change["action"] == "storyboard_ready" and change["entity_id"] == "E1S01"
                ]
                assert len(ready) == 1
        finally:
            await service.shutdown()

    @pytest.mark.parametrize("entry", ["http", "agent"])
    @pytest.mark.parametrize("deferred", [False, True])
    @pytest.mark.parametrize("edit_description", [False, True])
    async def test_voice_sample_batch_only_covers_audio_fields(
        self, tmp_path, monkeypatch, db_factory, entry, deferred, edit_description
    ):
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo")
        pm.add_character("demo", "林夕", "旧描述")
        (pm.get_project_path("demo") / "sample.wav").write_bytes(b"sample")
        queue = GenerationQueue(session_factory=db_factory, project_manager=pm)
        bind_session_factory(monkeypatch, db_factory)
        use_project_manager(monkeypatch, pm)
        use_generation_queue(monkeypatch, queue)
        task = await queue.enqueue_task(
            project_name="demo", task_type="voice_sample", media_type="audio", resource_id="林夕"
        )
        await queue.claim_next_task(media_type="audio")
        await queue.mark_task_succeeded(task["task_id"], result={"file_path": "sample.wav"})
        app = FastAPI(dependencies=[Depends(bind_window_origin), *AUTH_DEPENDENCIES])
        override_auth(app)
        app.include_router(generate.router)
        app.include_router(characters.router)
        reader = _ControlledReader(pm)
        service = ProjectEventService(tmp_path, poll_interval=30, read_state=reader)
        loop = asyncio.get_running_loop()
        scanning, failed = asyncio.Event(), asyncio.Event()
        release = threading.Event()

        def fail_once(read):
            reader.hook = None
            loop.call_soon_threadsafe(failed.set)
            raise OSError("transient read failure")

        def hold_scan(read):
            # 延迟分支先读旧盘面，让下一次显式重建失败；在途分支等两次写入完成才读。
            old = read() if deferred else None
            reader.hook = fail_once if deferred else None
            loop.call_soon_threadsafe(scanning.set)
            assert release.wait(5)
            return old if old is not None else read()

        await service.start()
        try:
            async with (
                service.stream_events("demo") as stream,
                AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            ):
                assert (await anext(stream))[0] == "snapshot"
                reader.hook = hold_scan
                emit_project_change_hint("demo")
                await asyncio.wait_for(scanning.wait(), timeout=2)
                path = "/projects/demo/characters/林夕"
                if entry == "http":
                    response = await client.post(
                        f"{path}/voice-sample/confirm",
                        json={"task_id": task["task_id"]},
                        headers={"X-ArcReel-Window-Id": "A"},
                    )
                    assert response.status_code == 200, response.text
                    origin = {"kind": "webui", "window_id": "A"}
                else:
                    result = await run_declared_tool(
                        "confirm_character_voice_sample",
                        ToolHarness("demo", tmp_path / "projects", pm, queue=queue),
                        {"character_name": "林夕", "task_id": task["task_id"]},
                    )
                    assert result.problem is None
                    origin = {"kind": "worker"}
                if deferred:
                    release.set()
                    await asyncio.wait_for(failed.wait(), timeout=2)
                if edit_description:
                    response = await client.patch(
                        path, json={"description": "新描述"}, headers={"X-ArcReel-Window-Id": "B"}
                    )
                    assert response.status_code == 200, response.text
                elif deferred:
                    emit_project_change_hint("demo")
                release.set()

                _, first = await _next_event(stream, timeout=2)
                # 等下一批到达，避免用短超时判断有没有多余的音频通知。
                emit_project_change_batch("demo", [_terminal_task_change("end")], source="worker")
                events = [first]
                while True:
                    _, event = await _next_event(stream, timeout=2)
                    if event["changes"] == [_terminal_task_change("end")]:
                        break
                    events.append(event)
                (audio,) = [event for event in events if event["origin"] == origin]
                (change,) = audio["changes"]
                assert not change["important"]
                assert change["fields"] == ["reference_audio", "voice_updated_at"]
                assert list(change["asset_fingerprints"]) == ["characters/refs_audio/林夕.wav"]
                swept = [event for event in events if event is not audio]
                assert len(swept) == int(edit_description)
                if edit_description:
                    assert swept[0]["origin"] == {"kind": "unknown"}
                    (extra,) = swept[0]["changes"]
                    assert (extra["entity_id"], extra["fields"], extra["important"]) == ("林夕", ["description"], True)
        finally:
            release.set()
            await service.shutdown()

    @pytest.mark.parametrize("recovery", ["poll", "hint", "batch"])
    async def test_scan_covered_batch_survives_failed_explicit_rebuild(self, tmp_path, recovery):
        """扫描已读到 B 并把广播让给在途批次，显式重建失败也不能丢失 B 或改写其来源。"""
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        reader = _ControlledReader(pm)
        service = ProjectEventService(tmp_path, poll_interval=0.1 if recovery == "poll" else 30, read_state=reader)
        loop = asyncio.get_running_loop()
        failed = asyncio.Event()
        change = {
            "entity_type": "character",
            "action": "created",
            "entity_id": "林夕",
            "label": "窗口 B 新建角色",
            "important": True,
            "fields": ["description"],
        }

        def fail_once(read):
            reader.hook = None
            loop.call_soon_threadsafe(failed.set)
            raise OSError("transient read failure")

        def emit_before_scan_returns(read):
            state = read()
            reader.hook = fail_once
            # 批次先于本次读盘结果投递给事件循环，重建需等本轮扫描释放锁。
            with change_origin(WindowSource(window_id="B")):
                emit_project_change_batch("demo", [change], source="webui")
            return state

        def write_without_hint():
            with pm.file_lock(pm.get_project_path("demo") / pm.PROJECT_FILE):
                pm.update_project_locked("demo", lambda project: project["characters"].update({"林夕": {}}))

        await service.start()
        try:
            async with service.stream_events("demo") as stream:
                _, initial = await anext(stream)
                reader.hook = emit_before_scan_returns
                await asyncio.to_thread(write_without_hint)
                if recovery != "poll":
                    emit_project_change_hint("demo", source="webui")
                await asyncio.wait_for(failed.wait(), timeout=2)
                if recovery == "hint":
                    emit_project_change_hint("demo")
                elif recovery == "batch":
                    emit_project_change_batch("demo", [_terminal_task_change("task-1")], source="worker")

                name, payload = await _next_event(stream, timeout=2)
                assert name == "changes"
                assert payload["fingerprint"] != initial["fingerprint"]
                assert payload["changes"] == [
                    {**change, "target": {"kind": "asset", "asset_type": "character", "asset_id": "林夕"}}
                ]
                assert payload["source"] == "webui"
                assert payload["origin"] == {"kind": "webui", "window_id": "B"}
                if recovery == "batch":
                    _, task = await _next_event(stream, timeout=2)
                    assert task["changes"] == [_terminal_task_change("task-1")]
                    assert task["source"] == "worker"
                    assert task["origin"] == {"kind": "worker"}

                await asyncio.to_thread(pm.update_project, "demo", lambda project: project.update(style="水彩"))
                _, following = await _next_event(stream, timeout=2)
                assert [item["entity_type"] for item in following["changes"]] == ["project"]
        finally:
            await service.shutdown()

    @pytest.mark.parametrize("delete_project", [False, True])
    async def test_failed_batch_does_not_follow_a_new_subscription(self, tmp_path, delete_project):
        """原通道退订或项目删除后，同名项目的新订阅不应接到旧批次。"""
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        reader = _ControlledReader(pm)
        service = ProjectEventService(tmp_path, poll_interval=30, read_state=reader)
        loop = asyncio.get_running_loop()
        failed = asyncio.Event()

        def fail_read(read):
            loop.call_soon_threadsafe(failed.set)
            raise OSError("persistent read failure")

        await service.start()
        try:
            async with service.stream_events("demo") as stream:
                assert (await anext(stream))[0] == "snapshot"
                reader.hook = fail_read
                emit_project_change_batch("demo", [_terminal_task_change("old")], source="worker")
                await asyncio.wait_for(failed.wait(), timeout=2)
                if delete_project:
                    await asyncio.to_thread(pm.delete_project_directory, "demo")
                    emit_project_change_hint("demo")
                    assert (await _next_event(stream, timeout=2))[0] == PROJECT_DELETED_EVENT

            if delete_project:
                pm.create_project("demo")
                pm.create_project_metadata("demo", "Demo Reborn", "Anime", "narration")
            reader.hook = None
            async with service.stream_events("demo") as stream:
                assert (await anext(stream))[0] == "snapshot"
                emit_project_change_batch("demo", [_terminal_task_change("new")], source="worker")
                _, payload = await _next_event(stream, timeout=2)
                assert payload["changes"] == [_terminal_task_change("new")]
        finally:
            await service.shutdown()

    @pytest.mark.parametrize("swept", [False, True])
    async def test_scan_does_not_assign_an_unannounced_write_to_the_only_hint_window(self, tmp_path, swept):
        """A 的 hint 已到，扫描读到 B 刚写完、还没发 hint 的角色变更。A 也必须收到通知。"""
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        reader = _ControlledReader(pm)
        service = ProjectEventService(tmp_path, poll_interval=30, read_state=reader)

        def write_before_read(read):
            reader.hook = None
            with (
                change_origin(WindowSource(window_id="B")),
                pm.file_lock(pm.get_project_path("demo") / pm.PROJECT_FILE),
            ):
                pm.update_project_locked("demo", lambda project: project["characters"].update({"林夕": {}}))
            return read()

        await service.start()
        try:
            async with service.stream_events("demo") as stream:
                assert (await anext(stream))[0] == "snapshot"
                reader.hook = write_before_read
                if swept:
                    emit_project_change_batch("demo", [_terminal_task_change("task-1")], source="worker")
                with change_origin(WindowSource(window_id="A")):
                    emit_project_change_hint("demo", source="webui", changed_paths=[pm.PROJECT_FILE])

                if swept:
                    _, explicit = await _next_event(stream, timeout=2)
                    assert explicit["origin"] == {"kind": "worker"}
                    assert [change["entity_id"] for change in explicit["changes"]] == ["task-1"]
                name, payload = await _next_event(stream, timeout=2)
                assert name == "changes"
                assert [(change["entity_id"], change["important"]) for change in payload["changes"]] == [("林夕", True)]
                assert payload["source"] == "webui"
                assert payload["origin"] == {"kind": "unknown"}
        finally:
            await service.shutdown()

    @pytest.mark.asyncio
    async def test_hint_of_a_write_the_scan_read_missed_settles_the_next_scan(self, tmp_path):
        """多步 Web 写入的后一步落在扫描读盘之后、hint 在这轮结算前送达：下一轮扫描读到它，仍按 webui 广播。

        前一步的 hint 唤醒扫描；扫描读完盘、尚未结算时，后一步写盘并发出 hint。这轮扫描没读到后一步，
        它的来源标记要留给下一轮，不能随这轮结算一并清掉，否则下一轮读到的变更会被标成 filesystem。
        """
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        reader = _ControlledReader(pm)
        service = ProjectEventService(tmp_path, poll_interval=30.0, read_state=reader)
        await service.start()
        loop = asyncio.get_running_loop()
        read_done = asyncio.Event()
        release = threading.Event()

        def _read_then_hold(read):
            reader.hook = None
            state = read()
            loop.call_soon_threadsafe(read_done.set)
            assert release.wait(timeout=5)
            return state

        try:
            async with service.stream_events("demo", idle_timeout=0.1) as stream:
                assert (await anext(stream))[0] == "snapshot"
                reader.hook = _read_then_hold

                emit_project_change_hint("demo", source="webui")
                await asyncio.wait_for(read_done.wait(), timeout=5)
                # 写盘线程返回前已把 hint 投给事件循环，等它返回即保证 hint 先于这轮结算送达
                with project_change_source("webui"):
                    await asyncio.to_thread(pm.update_project, "demo", lambda project: project.update(style="水彩"))
                release.set()

                event_name, payload = await _next_event(stream, timeout=5)
                assert event_name == "changes"
                assert [change["entity_type"] for change in payload["changes"]] == ["project"]
                assert payload["source"] == "webui"
        finally:
            release.set()
            await service.shutdown()

    @pytest.mark.parametrize("edited_input", ["project_json", "existing_script", "new_script"])
    async def test_polling_pushes_change_to_any_input_file(self, tmp_path, edited_input):
        """首轮快照之后，任一输入文件在盘上变化（绕过 hint，只靠轮询比对输入标识发现）：照常推送。"""
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "drama")
        scene = {
            "scene_id": "E1S01",
            "duration_seconds": 8,
            "utterances": [{"kind": "dialogue", "speaker": "甲", "text": "旧台词"}],
            "generated_assets": _pending_assets(),
        }
        script = {"episode": 1, "title": "第一集", "content_mode": "drama", "scenes": [scene]}
        with project_change_source("filesystem"):
            pm.save_script("demo", script, "episode_1.json", validate=False)
        project_path = pm.get_project_path("demo")

        def edit_on_disk() -> None:
            if edited_input == "project_json":
                path = project_path / ProjectManager.PROJECT_FILE
                data = json.loads(path.read_text(encoding="utf-8"))
                data.setdefault("characters", {})["新角色"] = {"description": "d"}
                path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            elif edited_input == "existing_script":
                path = project_path / "scripts" / "episode_1.json"
                data = json.loads(path.read_text(encoding="utf-8"))
                data["scenes"][0]["utterances"][0]["text"] = "新台词，比旧台词长"
                path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            else:
                other = {**script, "episode": 2, "title": "第二集"}
                (project_path / "scripts" / "episode_2.json").write_text(
                    json.dumps(other, ensure_ascii=False), encoding="utf-8"
                )

        expected_entity_type = {
            "project_json": "character",
            "existing_script": "drama_scene",
            "new_script": "episode",
        }[edited_input]

        service = ProjectEventService(tmp_path, poll_interval=0.1)
        await service.start()
        try:
            async with service.stream_events("demo", idle_timeout=0.1) as stream:
                event_name, _snapshot = await anext(stream)
                assert event_name == "snapshot"

                await asyncio.to_thread(edit_on_disk)

                seen: set[str] = set()
                while expected_entity_type not in seen:
                    event_name, payload = await _next_event(stream, timeout=3.0)
                    assert event_name == "changes"
                    seen |= {change["entity_type"] for change in payload["changes"]}
        finally:
            await service.shutdown()

    @pytest.mark.asyncio
    async def test_subscribe_cancellation_cleans_up_subscriber(self, tmp_path, monkeypatch):
        """客户端在首次扫描期间断开 → _subscribe 被取消 → 订阅者与 watch task 不泄漏。"""
        import threading

        import server.services.project.project_events as project_events_module

        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")

        service = ProjectEventService(tmp_path, poll_interval=0.05)
        await service.start()

        loop = asyncio.get_running_loop()
        watch_started = asyncio.Event()
        release_scan = threading.Event()
        original_stamp = project_events_module.project_input_stamp

        def _blocked_stamp(project_manager, name):
            loop.call_soon_threadsafe(watch_started.set)
            release_scan.wait(timeout=5)
            return original_stamp(project_manager, name)

        monkeypatch.setattr(project_events_module, "project_input_stamp", _blocked_stamp)

        async def subscribe():
            async with service.stream_events("demo"):
                pytest.fail("首次扫描完成前，订阅不应返回")

        task = asyncio.create_task(subscribe())
        try:
            await asyncio.wait_for(watch_started.wait(), timeout=5)
            channel = service._channels["demo"]
            assert channel.sse.has_subscribers
            watch_task = channel.task
            assert watch_task is not None

            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

            assert "demo" not in service._channels
            release_scan.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(watch_task, timeout=5)
        finally:
            release_scan.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await service.shutdown()

    @pytest.mark.asyncio
    async def test_new_subscriber_entering_during_stop_watch_stays_registered(self, tmp_path, monkeypatch):
        """末订阅者收尾挂起在 watch task 收尾等待点时，并发进入的新订阅者归属注册表现行通道，
        收得到经注册表路由的 hint 广播，且旧 watch task 退役、无脱离注册表的 task。"""
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")

        service = ProjectEventService(tmp_path, poll_interval=1.0)
        await service.start()

        import server.services.project.project_events as project_events_module

        entered_cancel = asyncio.Event()
        allow_exit = asyncio.Event()
        stop_task: asyncio.Task | None = None
        real_wait_for = asyncio.wait_for

        try:

            async def _paused_cancel_wait_for(awaitable, *args, **kwargs):
                try:
                    return await real_wait_for(awaitable, *args, **kwargs)
                except asyncio.CancelledError:
                    if not entered_cancel.is_set():
                        entered_cancel.set()
                        await allow_exit.wait()
                    raise

            monkeypatch.setattr(project_events_module.asyncio, "wait_for", _paused_cancel_wait_for)

            _sse_a, queue_a, _snap_a = await service._subscribe("demo")
            old_channel = service._channels["demo"]
            old_watch_task = old_channel.task

            stop_task = asyncio.create_task(service._unsubscribe("demo", queue_a))
            await real_wait_for(entered_cancel.wait(), timeout=1.0)

            _sse_b, queue_b, _snap_b = await service._subscribe("demo")

            allow_exit.set()
            await real_wait_for(stop_task, timeout=1.0)

            assert "demo" in service._channels
            assert service._channels["demo"] is not old_channel

            service._apply_emitted_batch(
                "demo",
                WorkerSource(),
                (
                    {
                        "entity_type": "segment",
                        "action": "storyboard_ready",
                        "entity_id": "E1S01",
                        "label": "分镜「E1S01」",
                        "important": True,
                    },
                ),
            )
            await asyncio.gather(*list(service._pending_batch_tasks), return_exceptions=True)
            event_name, _payload = queue_b.get_nowait()
            assert event_name == "changes"

            assert old_watch_task.done()
        finally:
            # 断言或 wait_for 提前失败时，被刻意挂起的 watch/stop task 仍需释放，
            # 否则会跨用例泄漏后台任务与 project_change_hints 的全局监听注册。
            allow_exit.set()
            if stop_task is not None and not stop_task.done():
                await asyncio.gather(stop_task, return_exceptions=True)
            await service.shutdown()

    @pytest.mark.asyncio
    async def test_new_subscriber_after_project_recreated_gets_fresh_channel(self, tmp_path):
        """项目删除后原通道终止；同名项目重建后新订阅走全新通道，行为与现在一致。"""
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")

        service = ProjectEventService(tmp_path, poll_interval=0.05)
        await service.start()

        async with service.stream_events("demo", idle_timeout=0.1) as stream:
            first = await anext(stream)
            assert first[0] == "snapshot"

            pm.delete_project_directory("demo")

            event_name, _payload = await _next_event(stream, timeout=1.5)
            assert event_name == PROJECT_DELETED_EVENT

        assert "demo" not in service._channels

        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo Reborn", "Anime", "narration")

        async with service.stream_events("demo", idle_timeout=0.1) as stream:
            first = await anext(stream)
            assert first[0] == "snapshot"
            assert "demo" in service._channels

        await service.shutdown()


async def test_shutdown_ends_first_snapshot_wait_and_late_project_stream(tmp_path):
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    reading = threading.Event()
    release = threading.Event()

    def read(project):
        reading.set()
        release.wait(5)
        return read_project_state(pm, project)

    service = ProjectEventService(tmp_path, read_state=read)

    async def collect():
        async with service.stream_events("demo") as stream:
            return [item async for item in stream]

    async with asyncio.timeout(3):
        pending = asyncio.create_task(collect())
        try:
            assert await asyncio.to_thread(reading.wait, 2)
            service.stop_streams()
            assert await pending == []
            assert await collect() == []
        finally:
            release.set()
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
            await service.shutdown()


async def test_script_plan_manifest_registration_after_mid_transaction_scan_emits_refresh(tmp_path):
    """正文与条目高水位落盘后、产物清单登记前若已触发扫描并读到 none，登记完成后须再次发出刷新事件。"""
    from lib.artifacts.artifact_provenance import build_script_plan_request
    from lib.script import script_plan_files, script_review
    from lib.script.item_ids import raise_item_id_high_water

    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "", "narration", extras={"generation_mode": "reference_video"})
    pm.add_episode("demo", 1, "第一集", "")
    project_path = pm.get_project_path("demo")
    source_path = project_path / "source" / "episode_1.txt"
    source_path.parent.mkdir(parents=True, exist_ok=True)
    source_path.write_text("山雨初歇，林夕推开茶馆木窗。", encoding="utf-8")
    project = pm.load_project("demo")
    plan_path = script_plan_files.official_reference_script_plan_path(project_path, 1)
    _, basis = build_script_plan_request(
        "山雨初歇，林夕推开茶馆木窗。",
        episode=1,
        project=project,
        expected_variant="reference_video",
    )
    content = {
        "units": [
            {
                "unit_id": "E1U1",
                "duration_seconds": 4,
                "source_text": "山雨初歇，林夕推开茶馆木窗。",
                "text": "林夕推开茶馆木窗。",
            }
        ]
    }

    entered_before_register = threading.Event()
    allow_register = threading.Event()
    writer_error: list[BaseException] = []

    def before_register() -> None:
        entered_before_register.set()
        assert allow_register.wait(timeout=5.0), "timed out waiting to release manifest registration"

    def write_plan() -> None:
        try:
            with script_plan_files.formal_script_plan_lock(project_path, 1, plan_path):
                script_review.write_formal_script_plan_locked(
                    project_path,
                    1,
                    plan_path,
                    content,
                    expected_fingerprint=None,
                    basis=basis,
                    project_update=lambda current: raise_item_id_high_water(current["episodes"][0], 2),
                    before_register=before_register,
                )
        except BaseException as exc:
            writer_error.append(exc)

    service = ProjectEventService(tmp_path, poll_interval=30.0)
    await service.start()
    writer = threading.Thread(target=write_plan, daemon=True)
    try:
        async with service.stream_events("demo", idle_timeout=0.1) as stream:
            assert (await anext(stream))[0] == "snapshot"

            writer.start()
            assert await asyncio.to_thread(entered_before_register.wait, 5.0)

            emit_project_change_hint("demo")
            event_name, mid_payload = await _next_event(stream, timeout=2.0)
            assert event_name == "changes"
            assert any(c["entity_type"] == "episode" and c.get("episode") == 1 for c in mid_payload["changes"])

            mid_summary = await asyncio.to_thread(
                ProjectSummaryService(pm).get_project_summary,
                "demo",
                currency="registered",
                workspace=True,
                episode_numbers=[1],
            )
            assert mid_summary.episodes[0].script_status == "none"

            allow_register.set()
            await asyncio.to_thread(writer.join, 5.0)
            assert not writer.is_alive()
            assert not writer_error

            event_name, post_payload = await _next_event(stream, timeout=2.0)
            assert event_name == "changes"
            assert any(c["entity_type"] == "script_plan" and c.get("episode") == 1 for c in post_payload["changes"])

            post_summary = await asyncio.to_thread(
                ProjectSummaryService(pm).get_project_summary,
                "demo",
                currency="registered",
                workspace=True,
                episode_numbers=[1],
            )
            assert post_summary.episodes[0].script_status == "segmented"
    finally:
        allow_register.set()
        if writer.is_alive():
            await asyncio.to_thread(writer.join, 5.0)
        await service.shutdown()
