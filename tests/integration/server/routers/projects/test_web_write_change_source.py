"""Web 端写入经真实项目事件服务按 ``webui`` 广播；Agent 的同类写入仍按原来源广播。

前端据来源区分自己的操作与外部改动：非 ``webui`` 的草稿新建会自动跳到对应集，其余变更弹通知、排队聚焦。
每个用例订阅事件流后发起一次写入，收齐这次写入引起的全部批次再断言来源：除了显式广播的那一批，
事件服务读盘补扫或 hint 唤醒扫描发现的连带变更（草稿消失、登记变化）同样要带上发起方的来源。

来源按扫描读盘前已到达的 hint 结算。一次写入若含多步落盘，前一步的 hint 唤醒的扫描可能读到后一步的
盘面，而后一步的 hint 尚未送达，这次变更就结算成 ``filesystem``；定时轮询落在写盘与 hint 之间同理。
这是来源按扫描窗口结算的已知窗口，不由本组用例覆盖：用例关掉定时轮询，并在写入在途期间扣住事件服务读盘，
写入返回后各步的 hint 均已送达，扫描才读盘。
"""

import asyncio
import contextlib
import json
import threading
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Generator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient

from lib.artifacts.artifact_activation import register_current_artifact, register_current_resource_artifact
from lib.artifacts.artifact_manifest import ArtifactKey
from lib.artifacts.version_manager import MANUAL_UPLOAD_VERSION_SOURCE, VersionManager
from lib.edit_timeline import EditTimelineService, RevisionAuthor
from lib.edit_timeline.operations import SetReason
from lib.generation.generation_queue import GenerationQueue, get_generation_queue
from lib.project.project_change_hints import emit_project_change_batch
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_report import (
    MigrationAdjustment,
    build_migration_report,
    visible_migration_report,
    write_migration_report,
)
from lib.project.project_trash import list_records
from lib.workflow.workflow_state import WorkflowStateService
from server.http.error_handlers import register_error_handlers
from server.routers.generation import reference_videos
from server.routers.projects import edit_timelines, files, project_migration, source_overview_routes
from server.routers.projects import project_events as project_events_router
from server.services.project.project_events import ProjectEventService, read_project_state
from tests.auth_deps import override_auth
from tests.factories import install_current_video, make_test_clip
from tests.fakes import fake_reference_request_projector, use_project_manager, use_reference_projection

pytestmark = pytest.mark.usefixtures("video_request_facts")

_NOVEL = "张三在村口等人。"
_SEGMENT = {
    "segment_id": "E1S01",
    "novel_text": _NOVEL,
    "duration_seconds": 4,
    "segment_break": False,
    "characters_in_segment": [],
    "scenes": [],
    "props": [],
}
_DOC_TYPE = "narration_script_plan"
_POLL_SECONDS = 3600.0
_AGENT = RevisionAuthor(kind="arcreel_agent")


class _ConnectedRequest:
    def __init__(self, service: ProjectEventService):
        self.app = SimpleNamespace(state=SimpleNamespace(project_event_service=service))

    async def is_disconnected(self) -> bool:
        return False


@dataclass
class _Env:
    pm: ProjectManager
    project_path: Path
    client: AsyncClient
    batches: asyncio.Queue[dict]
    reads_open: threading.Event

    @contextlib.contextmanager
    def reads_held(self) -> Generator[None]:
        """写入在途期间扣住事件服务读盘；退出时各步的 hint 均已送达，被唤醒的扫描才读盘。"""
        self.reads_open.clear()
        try:
            yield
        finally:
            self.reads_open.set()

    async def batches_until(self, predicate: Callable[[dict], bool]) -> list[dict]:
        """等待真实变更，再用串行重建的两条屏障批次收齐连带变更。"""
        collected: list[dict] = []

        async def _pull_until_match() -> None:
            while True:
                data = await self.batches.get()
                collected.append(data)
                if any(predicate(change) for change in data["changes"]):
                    return

        await asyncio.wait_for(_pull_until_match(), timeout=5)
        return collected + await self.batches_after_barrier()

    async def batches_after_barrier(self) -> list[dict]:
        """用串行重建的两条屏障批次收齐此前写入引起、尚未取走的全部批次。"""
        collected: list[dict] = []
        for marker in ("scan", "done"):
            emit_project_change_batch(
                "demo",
                [{"entity_type": "test_scan_barrier", "action": "updated", "entity_id": marker}],
                source="filesystem",
            )
        async with asyncio.timeout(5):
            while True:
                data = await self.batches.get()
                if data["changes"][0]["entity_type"] == "test_scan_barrier":
                    if data["changes"][0]["entity_id"] == "done":
                        return collected
                else:
                    collected.append(data)


def _is(entity_type: str, action: str, entity_id: str | None = None) -> Callable[[dict], bool]:
    def predicate(change: dict) -> bool:
        return (
            change["entity_type"] == entity_type
            and change["action"] == action
            and (entity_id is None or change["entity_id"] == entity_id)
        )

    return predicate


def _sources(batches: list[dict]) -> set[str]:
    return {batch["source"] for batch in batches}


def _changes(batches: list[dict]) -> list[tuple[str, str, str]]:
    return [(c["entity_type"], c["action"], c["entity_id"]) for batch in batches for c in batch["changes"]]


_Overrides = dict[Callable[..., Any], Callable[[], Any]]


@pytest.fixture
def open_env(monkeypatch) -> Callable[..., contextlib.AbstractAsyncContextManager[_Env]]:
    """为 *pm* 下的 demo 项目订阅事件流、装好被测路由，产出 :class:`_Env`。"""

    @contextlib.asynccontextmanager
    async def _open(pm: ProjectManager, overrides: _Overrides | None = None) -> AsyncGenerator[_Env]:
        use_project_manager(monkeypatch, pm)
        app = FastAPI()
        register_error_handlers(app)
        override_auth(app)
        app.dependency_overrides.update(overrides or {})
        for module in (files, reference_videos, edit_timelines, project_migration, source_overview_routes):
            app.include_router(module.router)

        reads_open = threading.Event()
        reads_open.set()

        def _read_state_when_open(project_name: str):
            assert reads_open.wait(timeout=5), "写入在途过久，事件服务读盘一直被扣住"
            return read_project_state(pm, project_name)

        service = ProjectEventService(
            data_root=pm.data_root, poll_interval=_POLL_SECONDS, read_state=_read_state_when_open
        )
        await service.start()
        stream = project_events_router.stream_project_events("demo", _ConnectedRequest(service), service=service)
        assert (await anext(stream)).event == "snapshot"
        batches: asyncio.Queue[dict] = asyncio.Queue()

        async def _pump() -> None:
            async for event in stream:
                batches.put_nowait(event.data)

        pump = asyncio.create_task(_pump())
        try:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                yield _Env(pm, pm.get_project_path("demo"), client, batches, reads_open)
        finally:
            pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pump
            await stream.aclose()
            await service.shutdown()

    return _open


@pytest.fixture
async def env(tmp_path: Path, open_env) -> AsyncIterator[_Env]:
    """已订阅 demo 项目事件流的旁白项目：第 1 集自带原文，已有正式脚本规划。"""
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    pm.add_episode("demo", 1, "第一集", "scripts/episode_1.json")
    pm.update_project("demo", lambda project: project["episodes"][0].update(source_origin="own"))
    project_path = pm.get_project_path("demo")
    (project_path / "source").mkdir(exist_ok=True)
    (project_path / "source" / "episode_1.txt").write_text(_NOVEL, encoding="utf-8")
    formal = project_path / "drafts" / "episode_1" / "script_plan_segments.json"
    formal.parent.mkdir(parents=True)
    formal.write_text(json.dumps({"segments": [_SEGMENT]}, ensure_ascii=False), encoding="utf-8")

    async with open_env(pm) as opened:
        yield opened


async def test_creating_an_unregistered_source_file_broadcasts_as_webui(env: _Env) -> None:
    with env.reads_held():
        response = await env.client.put(
            "/projects/demo/source/novel.txt", content="甲乙丙丁", headers={"content-type": "text/plain"}
        )
    assert response.status_code == 200

    batches = await env.batches_until(lambda change: True)

    assert env.pm.load_project("demo")["whole_source_files"] == [{"source_file": "source/novel.txt"}]
    assert _sources(batches) == {"webui"}


async def test_uploading_source_without_overview_broadcasts_as_webui_and_rolls_back_on_failure(
    env: _Env,
    bound_db_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /source 关闭概述生成时仍按 webui 广播，且登记写盘失败时必须保留原有源文件内容。"""
    with env.reads_held():
        response = await env.client.post(
            "/projects/demo/source",
            files={"file": ("chapter.txt", "第一章原文".encode())},
            data={"generate_overview": "false"},
        )
    assert response.status_code == 200, response.text

    batches = await env.batches_until(lambda change: True)
    assert _sources(batches) == {"webui"}
    target = env.project_path / "source" / "chapter.txt"
    assert target.read_text(encoding="utf-8") == "第一章原文"

    import server.routers.projects.source_overview_routes as source_overview_mod

    def _fail_register(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(source_overview_mod, "register_whole_source_file", _fail_register)
    with pytest.raises(OSError, match="disk full"):
        await env.client.post(
            "/projects/demo/source",
            files={"file": ("chapter.txt", "覆盖后的残缺内容".encode())},
            data={"generate_overview": "false"},
        )
    assert target.read_text(encoding="utf-8") == "第一章原文"


async def test_deleting_an_episode_own_source_broadcasts_as_webui(env: _Env) -> None:
    with env.reads_held():
        response = await env.client.delete("/projects/demo/source/episode_1.txt")
    assert response.status_code == 200

    batches = await env.batches_until(_is("episode", "updated"))

    assert env.pm.load_project("demo")["episodes"][0]["source_origin"] == "none"
    assert ("trash", "updated", "trash") in _changes(batches)
    assert _sources(batches) == {"webui"}


_UNITS = "/projects/demo/reference-videos/episodes/1/units"


@pytest.fixture
async def reference_env(timeline_project: ProjectManager, tmp_path: Path, open_env, monkeypatch) -> AsyncIterator[_Env]:
    """参考生视频项目：第 1 集有 E1U1、E1U2 两个单元，E1U2 已有当前视频。"""
    use_reference_projection(monkeypatch, fake_reference_request_projector(durations=(4, 8)))
    _install_video(timeline_project, tmp_path, "E1U2")
    async with open_env(timeline_project) as opened:
        yield opened


def _install_video(pm: ProjectManager, tmp_path: Path, unit_id: str) -> None:
    source = tmp_path / "media" / f"{unit_id}.mp4"
    make_test_clip(source, size="160x90", fps=30, seconds=0.5, tone=True)
    install_current_video(pm.get_project_path("demo"), "reference_videos", unit_id, source)


@pytest.mark.parametrize(
    ("method", "path", "body", "expected"),
    [
        ("post", _UNITS, {"prompt": "新镜头", "duration_seconds": 4}, _is("reference_unit", "created")),
        ("patch", f"{_UNITS}/E1U1", {"prompt": "改过的镜头"}, _is("reference_unit", "updated", "E1U1")),
    ],
    ids=["add", "patch"],
)
async def test_editing_reference_units_broadcasts_as_webui(
    reference_env: _Env, method: str, path: str, body: dict[str, Any], expected: Callable[[dict], bool]
) -> None:
    with reference_env.reads_held():
        response = await reference_env.client.request(method, path, json=body)
    assert response.status_code < 300, response.text

    batches = await reference_env.batches_until(expected)

    assert _sources(batches) == {"webui"}


async def test_deleting_a_reference_unit_with_its_video_broadcasts_as_webui(reference_env: _Env) -> None:
    """单元连同视频移入回收站：单元删除与回收站这批都按 webui 广播，回收站记录为用户删除。"""
    with reference_env.reads_held():
        response = await reference_env.client.delete(f"{_UNITS}/E1U2")
    assert response.status_code == 204

    batches = await reference_env.batches_until(_is("reference_unit", "deleted", "E1U2"))

    assert ("trash", "updated", "trash") in _changes(batches)
    assert _sources(batches) == {"webui"}
    assert [record.origin for record in list_records(reference_env.project_path)] == ["user"]


async def test_moving_a_reference_unit_broadcasts_episode_update_as_webui(reference_env: _Env) -> None:
    with reference_env.reads_held():
        response = await reference_env.client.post(f"{_UNITS}/E1U2/move", json={"after_unit_id": None})
    assert [unit["unit_id"] for unit in response.json()["units"]] == ["E1U2", "E1U1"]

    batches = await reference_env.batches_until(_is("episode", "updated", "1"))
    assert _sources(batches) == {"webui"}


_TIMELINES = "/projects/demo/edit-timelines"


@pytest.fixture
async def timeline_env(
    timeline_project: ProjectManager, tmp_path: Path, open_env, file_db_factory
) -> AsyncIterator[_Env]:
    """参考生视频项目：E1U1 已有用户上传、登记为当前产物的视频，可按脚本新建剪辑时间线。"""
    timeline_project.update_script_locked(
        "demo",
        "episode_1.json",
        lambda script: script["video_units"][0].update(generated_assets={"video_clip": "reference_videos/E1U1.mp4"}),
    )
    project_path = timeline_project.get_project_path("demo")
    register_current_artifact(project_path, ArtifactKey.episode_script(1))
    staged = tmp_path / "media" / "E1U1.mp4"
    make_test_clip(staged, size="160x90", fps=30, seconds=0.5, tone=True)
    VersionManager(project_path).commit_staged_version(
        "reference_videos",
        "E1U1",
        "",
        staged_file=staged,
        current_file=project_path / "reference_videos/E1U1.mp4",
        source=MANUAL_UPLOAD_VERSION_SOURCE,
    )
    register_current_resource_artifact(
        project_path, resource_type="reference_videos", resource_id="E1U1", script_file="scripts/episode_1.json"
    )
    overrides: _Overrides = {
        edit_timelines.get_edit_timeline_service: lambda: EditTimelineService(timeline_project),
        edit_timelines.get_workflow_state_service: lambda: WorkflowStateService(timeline_project),
        get_generation_queue: lambda: GenerationQueue(
            session_factory=file_db_factory, project_manager=timeline_project
        ),
    }
    async with open_env(timeline_project, overrides) as opened:
        yield opened


async def _agent_timeline(env: _Env) -> str:
    """Agent 建一条剪辑时间线并改出第 2 个修订，收完它引起的批次；返回时间线 id。"""
    service = EditTimelineService(env.pm)
    created = await service.create_from_script("demo", episode=1, name="完整版", author=_AGENT)
    timeline_id = created.timeline.id
    await service.edit(
        "demo",
        timeline_id,
        base_revision=1,
        summary="保留开场",
        operations=[SetReason(op="set_reason", clip="c1", reason="保留开场")],
        author=_AGENT,
    )
    await env.batches_until(_is("episode", "updated"))
    return timeline_id


async def test_creating_an_edit_timeline_broadcasts_as_webui(timeline_env: _Env) -> None:
    with timeline_env.reads_held():
        response = await timeline_env.client.post(
            "/projects/demo/episodes/1/edit-timelines", json={"from": "script", "name": "完整版"}
        )
    assert response.status_code == 201, response.text

    batches = await timeline_env.batches_until(_is("episode", "updated"))

    assert _sources(batches) == {"webui"}


@pytest.mark.parametrize(
    ("method", "suffix", "body"),
    [
        ("post", "/copy", {"name": "快节奏版"}),
        ("patch", "", {"name": "定稿"}),
        ("post", "/restore", {"revision": 1}),
        ("delete", "", None),
    ],
    ids=["copy", "rename", "restore", "delete"],
)
async def test_managing_an_edit_timeline_broadcasts_as_webui(
    timeline_env: _Env, method: str, suffix: str, body: dict[str, Any] | None
) -> None:
    timeline_id = await _agent_timeline(timeline_env)

    with timeline_env.reads_held():
        response = await timeline_env.client.request(method, f"{_TIMELINES}/{timeline_id}{suffix}", json=body)
    assert response.status_code < 300, response.text

    batches = await timeline_env.batches_until(_is("episode", "updated"))

    assert _sources(batches) == {"webui"}


@pytest.mark.usefixtures("bound_db_factory")
async def test_retrying_a_migration_broadcasts_its_changes_as_webui(
    tmp_path: Path, open_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """升级链改写 project.json 时不发 hint；重试入口补发，这些变更按 webui 广播。"""
    import lib.project.project_migrations.runner as migration_runner
    from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION

    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")

    next_version = CURRENT_PROJECT_SCHEMA_VERSION + 1

    def _bump(project_dir: Path) -> None:
        pj = project_dir / "project.json"
        data = json.loads(pj.read_text(encoding="utf-8"))
        data["schema_version"] = next_version
        pj.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setattr(migration_runner, "CURRENT_SCHEMA_VERSION", next_version)
    monkeypatch.setattr(migration_runner, "MIGRATORS", {CURRENT_PROJECT_SCHEMA_VERSION: _bump})

    async with open_env(pm) as env:
        with env.reads_held():
            response = await env.client.post("/projects/demo/migration/retry")
        assert response.status_code == 200, response.text

        batches = await env.batches_until(_is("project", "updated"))

    assert _sources(batches) == {"webui"}


async def test_acknowledging_a_migration_report_broadcasts_nothing_as_an_outside_change(env: _Env) -> None:
    """确认报告只改升级报告文件，不是项目状态的输入：不产生任何变更批次。"""
    write_migration_report(
        env.project_path,
        build_migration_report(
            None,
            from_schema_version=14,
            to_schema_version=18,
            adjusted=[MigrationAdjustment(code="placeholder_asset_added", params={"asset_type": "prop", "name": "伞"})],
        ),
    )
    shown = visible_migration_report(env.project_path)
    assert shown is not None

    with env.reads_held():
        response = await env.client.post(
            "/projects/demo/migration-report/acknowledge", json={"migrated_at": shown.migrated_at}
        )
    assert response.json()["acknowledged"] is True

    assert await env.batches_after_barrier() == []
