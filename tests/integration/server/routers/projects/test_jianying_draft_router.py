"""剪映草稿路由：提交入队到 render 车道、读取现状、凭下载 token 下载，以及领域错误到 HTTP 状态码的映射。"""

import zipfile
from collections.abc import AsyncIterator
from io import BytesIO

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient

from lib.artifacts.version_manager import VersionManager
from lib.edit_timeline import EditTimelineService, RevisionAuthor
from lib.edit_timeline.operations import SetVolume
from lib.generation.generation_queue import GenerationQueue, get_generation_queue
from lib.project.project_manager import ProjectManager
from server.http.auth import create_download_token
from server.http.error_handlers import register_error_handlers
from server.routers.projects import edit_timelines
from server.services.presentation.timeline_jianying_draft import TimelineJianyingDraftService
from tests.auth_deps import override_auth
from tests.factories import install_uploaded_video


def _install(timeline_project: ProjectManager, unit_id: str) -> None:
    install_uploaded_video(timeline_project.get_project_path("demo"), "reference_videos", unit_id, seconds=0.5)


async def _timeline(timeline_project: ProjectManager) -> str:
    readout = await EditTimelineService(timeline_project).create_from_script(
        "demo", episode=1, name="完整版", author=RevisionAuthor(kind="arcreel_agent")
    )
    return readout.timeline.id


@pytest.fixture
async def draft_client(
    file_db_factory, timeline_project: ProjectManager, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    from tests.fakes import bind_session_factory

    bind_session_factory(monkeypatch, file_db_factory)
    app = FastAPI()
    register_error_handlers(app)
    override_auth(app)
    app.include_router(edit_timelines.router, prefix="/api/v1")
    app.include_router(edit_timelines.self_auth_router, prefix="/api/v1")
    app.dependency_overrides[edit_timelines.get_jianying_draft_service] = lambda: TimelineJianyingDraftService(
        timeline_project
    )
    queue = GenerationQueue(session_factory=file_db_factory, project_manager=timeline_project)
    app.dependency_overrides[get_generation_queue] = lambda: queue
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http


def _download_params(token: str, narration: str = "without_narration") -> dict[str, str]:
    return {"draft_path": "/Users/me/JianyingPro Drafts", "download_token": token, "narration": narration}


async def test_submit_queues_an_export_and_the_registered_draft_downloads_for_the_local_directory(
    timeline_project: ProjectManager, draft_client: AsyncClient, telemetry_events
) -> None:
    _install(timeline_project, "E1U1")
    _install(timeline_project, "E1U2")
    timeline_id = await _timeline(timeline_project)
    url = f"/api/v1/projects/demo/edit-timelines/{timeline_id}/jianying-draft"
    download = f"{url}/download"
    token = create_download_token("testuser", "demo")

    submitted = await draft_client.post(url)
    again = await draft_client.post(url, json={"narration": "without_narration", "revision": 1})
    await EditTimelineService(timeline_project).edit(
        "demo",
        timeline_id,
        base_revision=1,
        summary="降低原声音量",
        operations=[SetVolume(op="set_volume", clip="c1", volume=0.6)],
        author=RevisionAuthor(kind="arcreel_agent"),
    )
    conflicting = await draft_client.post(url)
    before = await draft_client.get(url)
    not_exported = await draft_client.get(download, params=_download_params(token))

    assert submitted.status_code == 202
    assert submitted.json()["artifact_path"] == f"renders/episode_1/{timeline_id}/jianying_draft.without_narration.zip"
    assert submitted.json()["generation_batch"]["members"][0]["receipt"] == "submitted"
    for repeated in (again,):
        assert repeated.json()["task_id"] == submitted.json()["task_id"]
        assert repeated.json()["generation_batch"]["members"][0]["receipt"] == "existing"
    conflict = conflicting.json()["generation_batch"]["members"][0]
    assert conflict["receipt"] == "conflict"
    assert conflict["problem"]["params"]["task_id"] == submitted.json()["task_id"]
    assert (before.json()["status"], before.json()["version"]) == ("missing", None)
    assert not_exported.status_code == 404

    await TimelineJianyingDraftService(timeline_project).render("demo", timeline_id, narration="without_narration")
    after = await draft_client.get(url)
    downloaded = await draft_client.get(download, params=_download_params(token))
    other_project = await draft_client.get(download, params=_download_params(create_download_token("testuser", "x")))

    assert (after.json()["status"], after.json()["version"]) == ("current", 1)
    assert downloaded.status_code == 200
    [delivery] = telemetry_events("delivery_completed")
    assert (delivery["source"], delivery["kind"]) == ("webui", "jianying_draft")
    assert "attachment" in downloaded.headers["content-disposition"]
    with zipfile.ZipFile(BytesIO(downloaded.content)) as archive:
        assert "01_第一集_完整版/draft_info.json" in archive.namelist()
    assert other_project.status_code == 403

    await TimelineJianyingDraftService(timeline_project).render(
        "demo", timeline_id, narration="without_narration", revision=1
    )
    options = {"draft_path": "/Drafts", "narration": "without_narration", "jianying_version": "5"}
    for version, expected in ((1, 404), (2, 200)):
        grant = await draft_client.post(
            f"/api/v1/projects/demo/edit-timelines/{timeline_id}/download/token",
            json={"kind": "jianying_draft", **options, "version": version},
        )
        params = {**options, "version": version, "download_token": grant.json()["download_token"]}
        for changed in ({"draft_path": "/Other"}, {"jianying_version": "6"}, {"narration": "with_narration"}):
            assert (await draft_client.get(download, params={**params, **changed})).status_code == 403
        assert (await draft_client.get(download, params=params)).status_code == expected


async def test_submit_refusals_answer_before_anything_is_queued(
    timeline_project: ProjectManager, draft_client: AsyncClient
) -> None:
    _install(timeline_project, "E1U1")
    timeline_id = await _timeline(timeline_project)
    url = f"/api/v1/projects/demo/edit-timelines/{timeline_id}/jianying-draft"

    blocked = await draft_client.post(url)
    narration = await draft_client.post(url, json={"narration": "with_narration"})

    assert blocked.status_code == 409
    assert "未命名集 · U2" in blocked.json()["detail"]
    assert [issue["unit_id"] for issue in blocked.json()["diagnostic"]["issues"]] == ["E1U2"]
    assert narration.status_code == 422
    assert narration.json()["detail"]


async def test_a_draft_whose_project_media_is_gone_answers_409_on_download(
    timeline_project: ProjectManager, draft_client: AsyncClient
) -> None:
    _install(timeline_project, "E1U1")
    _install(timeline_project, "E1U2")
    timeline_id = await _timeline(timeline_project)
    await TimelineJianyingDraftService(timeline_project).render("demo", timeline_id, narration="without_narration")
    project_dir = timeline_project.get_project_path("demo")
    snapshot = VersionManager(project_dir).get_versions("reference_videos", "E1U1")["versions"][0]["file"]
    (project_dir / snapshot).unlink()

    response = await draft_client.get(
        f"/api/v1/projects/demo/edit-timelines/{timeline_id}/jianying-draft/download",
        params=_download_params(create_download_token("testuser", "demo")),
    )

    assert response.status_code == 409
    assert response.json()["detail"]
