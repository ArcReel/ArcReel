"""成片路由：提交入队到 render 车道、读取现状与下载地址，以及成片错误到 HTTP 状态码的映射。"""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import time_machine
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient

from lib.edit_timeline import EditTimelineService, RevisionAuthor
from lib.edit_timeline.model import AudioClip, TimelineRevision
from lib.edit_timeline.operations import SetVolume
from lib.edit_timeline.store import EditTimelineStore
from lib.final_cut.errors import FinalCutError
from lib.final_cut.service import FinalCutService
from lib.generation.generation_queue import GenerationQueue, get_generation_queue
from lib.project.project_manager import ProjectManager
from server.http.error_handlers import register_error_handlers
from server.routers.projects import edit_timelines
from tests.auth_deps import override_auth
from tests.factories import install_current_video, make_test_clip


def _install(timeline_project: ProjectManager, tmp_path: Path, unit_id: str) -> None:
    source = tmp_path / "media" / f"{unit_id}.mp4"
    make_test_clip(source, size="160x90", fps=30, seconds=0.5, tone=True)
    install_current_video(timeline_project.get_project_path("demo"), "reference_videos", unit_id, source)


async def _timeline(timeline_project: ProjectManager) -> str:
    readout = await EditTimelineService(timeline_project).create_from_script(
        "demo", episode=1, name="完整版", author=RevisionAuthor(kind="arcreel_agent")
    )
    return readout.timeline.id


def _app(service: Any, queue: Any) -> FastAPI:
    app = FastAPI()
    register_error_handlers(app)
    override_auth(app)
    app.include_router(edit_timelines.self_auth_router, prefix="/api/v1")
    app.include_router(edit_timelines.router, prefix="/api/v1")
    app.dependency_overrides[edit_timelines.get_final_cut_service] = lambda: service
    app.dependency_overrides[get_generation_queue] = lambda: queue
    return app


@pytest.fixture
async def final_cut_client(
    file_db_factory, timeline_project: ProjectManager, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    from tests.fakes import bind_session_factory

    bind_session_factory(monkeypatch, file_db_factory)
    monkeypatch.setattr(edit_timelines, "get_project_manager", lambda: timeline_project)
    app = _app(
        FinalCutService(timeline_project),
        GenerationQueue(session_factory=file_db_factory, project_manager=timeline_project),
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def _authorized(client: AsyncClient, timeline: str, kind: str, **options: Any) -> dict[str, Any]:
    grant = await client.post(
        f"/api/v1/projects/demo/edit-timelines/{timeline}/download/token",
        json={"kind": kind, **options},
    )
    assert grant.status_code == 200
    return {**options, "download_token": grant.json()["download_token"]}


async def test_submit_queues_a_render_task_and_status_reads_missing_until_rendered(
    tmp_path: Path, timeline_project: ProjectManager, final_cut_client: AsyncClient, telemetry_events
) -> None:
    _install(timeline_project, tmp_path, "E1U1")
    _install(timeline_project, tmp_path, "E1U2")
    timeline_id = await _timeline(timeline_project)
    url = f"/api/v1/projects/demo/edit-timelines/{timeline_id}/final-cut"
    clean = {"subtitles": "no_subtitles"}

    submitted = await final_cut_client.post(url, json=clean)
    again = await final_cut_client.post(url, json=clean)
    pinned = await final_cut_client.post(url, json={**clean, "revision": 1})
    await EditTimelineService(timeline_project).edit(
        "demo",
        timeline_id,
        base_revision=1,
        summary="降低原声音量",
        operations=[SetVolume(op="set_volume", clip="c1", volume=0.6)],
        author=RevisionAuthor(kind="arcreel_agent"),
    )
    conflicting = await final_cut_client.post(url, json=clean)
    before = await final_cut_client.get(url, params=clean)

    assert submitted.status_code == 202
    assert submitted.json()["generation_batch"]["members"][0]["receipt"] == "submitted"
    for repeated in (again, pinned):
        assert repeated.json()["task_id"] == submitted.json()["task_id"]
        assert repeated.json()["generation_batch"]["members"][0]["receipt"] == "existing"
    conflict = conflicting.json()["generation_batch"]["members"][0]
    assert conflict["receipt"] == "conflict"
    assert conflict["problem"]["params"]["task_id"] == submitted.json()["task_id"]
    assert (before.json()["status"], before.json()["download_url"]) == ("missing", None)

    rendered = await FinalCutService(timeline_project).render(
        "demo", timeline_id, narration="without_narration", subtitles="no_subtitles"
    )
    after = await final_cut_client.get(url, params=clean)

    assert after.json()["status"] == "current"
    assert after.json()["artifact_path"] == submitted.json()["artifact_path"] == rendered.artifact_path
    assert after.json()["download_url"] == f"/api/v1/files/demo/{rendered.artifact_path}?v=1"

    download = f"{url}/download"

    async def fetch(version: int):
        params = await _authorized(
            final_cut_client, timeline_id, "final_cut", version=version, narration="without_narration", **clean
        )
        return await final_cut_client.get(download, params=params)

    original = (timeline_project.get_project_path("demo") / rendered.artifact_path).read_bytes()
    assert (await fetch(1)).content == original
    await FinalCutService(timeline_project).render(
        "demo", timeline_id, revision=1, narration="without_narration", subtitles="no_subtitles"
    )
    assert (await fetch(1)).status_code == 404
    assert (await final_cut_client.get(url, params=clean)).json()["status"] == "stale"
    older = await fetch(2)
    assert older.status_code == 200
    assert older.content != original
    assert [e["source"] for e in telemetry_events("delivery_completed")] == ["webui", "webui"]


async def test_omitted_options_follow_the_project_and_burn_subtitles_while_narration_needs_tts(
    tmp_path: Path, timeline_project: ProjectManager, final_cut_client: AsyncClient
) -> None:
    _install(timeline_project, tmp_path, "E1U1")
    _install(timeline_project, tmp_path, "E1U2")
    timeline_id = await _timeline(timeline_project)
    url = f"/api/v1/projects/demo/edit-timelines/{timeline_id}/final-cut"

    defaulted = await final_cut_client.post(url)
    status = await final_cut_client.get(url)
    narrated = await final_cut_client.post(url, json={"narration": "with_narration"})

    assert defaulted.status_code == 202
    assert defaulted.json()["artifact_path"].endswith("/final_cut.without_narration.burned_subtitles.mp4")
    assert (status.json()["narration"], status.json()["subtitles"]) == ("without_narration", "burned_subtitles")
    assert narrated.status_code == 422
    assert narrated.json()["detail"]


async def test_blocking_issues_answer_409_naming_the_units(
    tmp_path: Path, timeline_project: ProjectManager, final_cut_client: AsyncClient
) -> None:
    _install(timeline_project, tmp_path, "E1U1")
    timeline_id = await _timeline(timeline_project)

    response = await final_cut_client.post(f"/api/v1/projects/demo/edit-timelines/{timeline_id}/final-cut")

    assert response.status_code == 409
    assert "未命名集 · U2" in response.json()["detail"]
    assert [issue["unit_id"] for issue in response.json()["diagnostic"]["issues"]] == ["E1U2"]


class _RefusingService:
    def __init__(self, error: FinalCutError) -> None:
        self.error = error

    async def check(self, *_args: Any, **_kwargs: Any) -> Any:
        raise self.error


def _add_bgm(timeline_project: ProjectManager, timeline_id: str) -> None:
    store = EditTimelineStore(timeline_project, "demo")
    document = store.find(timeline_id)
    latest = document.latest
    revision = TimelineRevision(
        number=latest.number + 1,
        parent=latest.number,
        author=RevisionAuthor(kind="creator", user_id="u1"),
        summary="加 BGM",
        created_at=datetime.now(UTC).isoformat(),
        content=latest.content.model_copy(
            update={
                "audio_clips": (
                    AudioClip(id="b1", material_id="theme", role="music", start_us=0, in_us=0, out_us=500_000),
                )
            }
        ),
    )
    with store.locked_episode(document.episode):
        store.write(document.model_copy(update={"next_audio_number": 2, "latest": revision}))


@pytest.mark.parametrize(("content", "status"), [("missing_bgm", 409), ("empty", 422)])
async def test_timelines_with_missing_bgm_or_no_clips_are_refused(
    content: str,
    status: int,
    tmp_path: Path,
    timeline_project: ProjectManager,
    final_cut_client: AsyncClient,
) -> None:
    from lib.edit_timeline.operations import DeleteClip

    for unit_id in ("E1U1", "E1U2"):
        _install(timeline_project, tmp_path, unit_id)
    timeline_id = await _timeline(timeline_project)
    if content == "missing_bgm":
        _add_bgm(timeline_project, timeline_id)
    else:
        await EditTimelineService(timeline_project).edit(
            "demo",
            timeline_id,
            base_revision=1,
            summary="调整片段",
            operations=[DeleteClip(op="delete", clip="c1"), DeleteClip(op="delete", clip="c2")],
            author=RevisionAuthor(kind="creator", user_id="u1"),
        )

    response = await final_cut_client.post(f"/api/v1/projects/demo/edit-timelines/{timeline_id}/final-cut")

    assert response.status_code == status
    assert response.json()["detail"]


@pytest.mark.usefixtures("bound_db_factory")
async def test_unavailable_ffmpeg_answers_503() -> None:
    app = _app(_RefusingService(FinalCutError("final_cut_ffmpeg_unavailable", "")), queue=None)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        response = await http.post("/api/v1/projects/demo/edit-timelines/tl-0000abcd/final-cut")

    assert response.status_code == 503
    assert response.json()["detail"]


@pytest.mark.usefixtures("timeline_project", "bound_db_factory")
async def test_a_corrupted_version_answers_409_naming_the_unit_and_version() -> None:
    error = FinalCutError(
        "final_cut_video_version_corrupted", "诊断原文", unit_id="E1U2", resource_type="reference_videos", version=3
    )
    app = _app(_RefusingService(error), queue=None)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        response = await http.post("/api/v1/projects/demo/edit-timelines/tl-0000abcd/final-cut")

    assert response.status_code == 409
    assert response.json()["detail"] == (
        "视频单元 未命名集 · U2 当前使用的第 3 版视频文件已损坏，无法出成片。你可以为此单元选择其他版本，或重新生成。"
    )


async def _commit_boards(projects: ProjectManager, timeline: str, revision: int, content: bytes) -> None:
    from lib.artifacts.manifest_types import StoryboardFormat
    from lib.artifacts.rendered_artifact import commit_rendered_artifact
    from server.services.presentation.storyboard_export import prepare_export

    export = await prepare_export(projects, "demo", timeline, revision, StoryboardFormat.IMAGES)

    async def write(output: Path, workspace: Path) -> None:
        await asyncio.to_thread(output.write_bytes, content)

    async def accept(output: Path) -> None:
        assert await asyncio.to_thread(output.read_bytes) == content

    await commit_rendered_artifact(
        export.root, key=export.key, artifact_path=export.path, basis=export.basis, render=write, accept=accept
    )


async def test_storyboard_status_and_download_pin_the_actual_revision(
    timeline_project: ProjectManager, final_cut_client: AsyncClient, telemetry_events
) -> None:
    timeline = await _timeline(timeline_project)
    url = f"/api/v1/projects/demo/edit-timelines/{timeline}/storyboards/images"
    await EditTimelineService(timeline_project).edit(
        "demo",
        timeline,
        base_revision=1,
        summary="调整音量",
        operations=[SetVolume(op="set_volume", clip="c1", volume=0.6)],
        author=RevisionAuthor(kind="arcreel_agent"),
    )
    await _commit_boards(timeline_project, timeline, 2, b"second")
    older = (await final_cut_client.get(url, params={"revision": 1})).json()
    assert older["status"] == "stale"
    assert (older["revision"], older["version"]) == (2, 1)
    assert (await final_cut_client.get(url, params={"revision": 2})).json()["status"] == "current"
    wrong = await _authorized(final_cut_client, timeline, "images", version=1, revision=1)
    assert (await final_cut_client.get(f"{url}/download", params=wrong)).status_code == 404
    params = await _authorized(final_cut_client, timeline, "images", version=1, revision=2)
    assert (await final_cut_client.get(f"{url}/download", params={**params, "revision": 1})).status_code == 403
    first, second = await asyncio.gather(*(final_cut_client.get(f"{url}/download", params=params) for _ in range(2)))
    success, replay = sorted((first, second), key=lambda response: response.status_code)
    assert success.status_code == 200
    assert success.content == b"second"
    [delivery] = telemetry_events("delivery_completed")
    assert (delivery["source"], delivery["kind"]) == ("webui", "images")
    assert replay.status_code == 401
    assert "content-disposition" not in replay.headers


async def test_animatic_status_lists_only_missing_boards(
    timeline_project: ProjectManager, final_cut_client: AsyncClient
) -> None:
    timeline = await _timeline(timeline_project)
    _add_bgm(timeline_project, timeline)

    status = await final_cut_client.get(f"/api/v1/projects/demo/edit-timelines/{timeline}/storyboards/animatic")

    assert status.json()["missing"] == ["E1U1", "E1U2"]


async def test_storyboard_download_expires_before_first_use(
    timeline_project: ProjectManager, final_cut_client: AsyncClient
) -> None:
    timeline = await _timeline(timeline_project)
    await _commit_boards(timeline_project, timeline, 1, b"first")
    url = f"/api/v1/projects/demo/edit-timelines/{timeline}/storyboards/images/download"
    with time_machine.travel(datetime.now(UTC), tick=False) as clock:
        params = await _authorized(final_cut_client, timeline, "images", version=1, revision=1)
        clock.shift(301)
        assert (await final_cut_client.get(url, params=params)).status_code == 401


async def test_storyboard_download_survives_replacement_before_response_opens_file(
    timeline_project: ProjectManager, final_cut_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.responses import FileResponse

    timeline = await _timeline(timeline_project)
    url = f"/api/v1/projects/demo/edit-timelines/{timeline}/storyboards/images/download"
    await _commit_boards(timeline_project, timeline, 1, b"first")
    send_file = FileResponse.__call__

    async def replace_then_send(response, scope, receive, send):
        await _commit_boards(timeline_project, timeline, 1, b"replacement")
        await send_file(response, scope, receive, send)

    monkeypatch.setattr(FileResponse, "__call__", replace_then_send)
    params = await _authorized(final_cut_client, timeline, "images", version=1, revision=1)
    assert (await final_cut_client.get(url, params=params)).content == b"first"
    retry = await _authorized(final_cut_client, timeline, "images", version=1, revision=1)
    assert (await final_cut_client.get(url, params=retry)).status_code == 404


@pytest.mark.parametrize("kind", ["images", "pdf", "animatic", "final_cut", "jianying_draft"])
async def test_export_rejections_are_distinct_from_status_reads(kind, timeline_project, final_cut_client, monkeypatch):
    from collections import deque

    from lib.project.project_manager import bind_project_manager
    from lib.telemetry.client import telemetry

    await asyncio.to_thread(
        timeline_project.update_project, "demo", lambda project: project.update(is_onboarding_sample=True)
    )
    monkeypatch.setattr(telemetry, "_enabled", True)
    monkeypatch.setattr(telemetry, "_queue", deque())
    with bind_project_manager(timeline_project):
        created = await final_cut_client.post(
            "/api/v1/projects/demo/episodes/1/edit-timelines", json={"name": "private_title", "from": "script"}
        )
        assert created.status_code == 201
        timeline_id = created.json()["timeline"]["id"]
        route = kind.replace("_", "-") if kind in ("final_cut", "jianying_draft") else f"storyboards/{kind}"
        path = f"/api/v1/projects/demo/edit-timelines/{timeline_id}/{route}"
        await final_cut_client.get(path)
        response = await final_cut_client.post(path, params={"revision": 1})
        assert response.status_code == 409
    created_event, blocked = telemetry._queue
    common = {"project_hash": telemetry.anon_ref("demo"), "source": "webui", "is_sample": True}
    assert created_event["event"] == "timeline_created"
    assert created_event["properties"] == {**common, "creation_method": "from_script"}
    assert blocked["event"] == "delivery_blocked"
    code = f"{kind}_blocked" if kind in ("final_cut", "jianying_draft") else "storyboard_export_missing"
    assert blocked["properties"] == {**common, "kind": kind, "failure_code": code}


@pytest.mark.parametrize("kind", ["final_cut", "jianying_draft"])
async def test_tool_copy_and_preflight_preserve_source(timeline_project, kind, monkeypatch):
    from collections import deque

    from lib.telemetry.client import telemetry
    from server.services.presentation.edit_timelines import CreateTimelineRequest, create_timeline
    from server.services.presentation.timeline_export import ExportTimelineRequest, export_timeline
    from server.services.runtime import CallerContext, ProjectScope, Services, ToolRequest

    original = await _timeline(timeline_project)
    monkeypatch.setattr(telemetry, "_enabled", True)
    monkeypatch.setattr(telemetry, "_queue", deque())
    scope = ProjectScope("demo", timeline_project.projects_dir)
    caller = CallerContext(user_id="private_user", source="session_mcp")
    services = Services.defaults(timeline_project)
    result = await create_timeline(
        ToolRequest(CreateTimelineRequest(name="private_copy", timeline=original)), scope, caller, services
    )
    assert result.value
    request = ExportTimelineRequest(format=kind, timeline=result.value.timeline.id)
    export = await export_timeline(ToolRequest(request), scope, caller, services)
    assert export.problem
    copied, blocked = telemetry._queue
    common = {"project_hash": telemetry.anon_ref("demo"), "source": "session_mcp", "is_sample": False}
    assert copied["event"] == "timeline_created"
    assert copied["properties"] == {**common, "creation_method": "copy"}
    assert blocked["event"] == "delivery_blocked"
    assert blocked["properties"] == {**common, "kind": kind, "failure_code": export.problem.code}
