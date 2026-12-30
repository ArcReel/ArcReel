"""剪辑时间线管理路由：复制、改名、修订历史、回滚、删除与从项目回收站恢复，在真实项目目录与任务队列上验证。"""

import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient

from lib.artifacts.artifact_manifest import ProjectArtifactManifestAdapter
from lib.edit_timeline import EditTimelineService
from lib.edit_timeline.trash import take_edit_timeline
from lib.final_cut.basis import FinalCutVariant, final_cut_key
from lib.final_cut.service import FinalCutService
from lib.generation.generation_queue import GenerationQueue, get_generation_queue
from lib.infra.api_errors import ConflictError
from lib.project.project_manager import ProjectManager
from lib.project.trash_restore import Landing
from server.http.error_handlers import register_error_handlers
from server.routers.projects import edit_timelines
from server.routers.projects import project_trash as trash_router
from tests.auth_deps import override_auth
from tests.factories import install_current_video, install_uploaded_video, make_test_clip
from tests.fakes import use_project_manager


@pytest.fixture
async def timeline_client(
    file_db_factory, timeline_project: ProjectManager, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    from tests.fakes import bind_session_factory

    bind_session_factory(monkeypatch, file_db_factory)
    install_uploaded_video(timeline_project.get_project_path("demo"), "reference_videos", "E1U1", seconds=0.5)
    use_project_manager(monkeypatch, timeline_project)
    app = FastAPI()
    register_error_handlers(app)
    override_auth(app)
    app.include_router(edit_timelines.router, prefix="/api/v1")
    app.include_router(trash_router.router, prefix="/api/v1")
    app.dependency_overrides[edit_timelines.get_final_cut_service] = lambda: FinalCutService(timeline_project)
    app.dependency_overrides[get_generation_queue] = lambda: GenerationQueue(
        session_factory=file_db_factory, project_manager=timeline_project
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http


def _install(timeline_project: ProjectManager, tmp_path: Path, unit_id: str) -> None:
    source = tmp_path / "media" / f"{unit_id}.mp4"
    make_test_clip(source, size="160x90", fps=30, seconds=0.5, tone=True)
    install_current_video(timeline_project.get_project_path("demo"), "reference_videos", unit_id, source)


async def _create(timeline_client: AsyncClient, name: str = "完整版") -> str:
    created = await timeline_client.post(
        "/api/v1/projects/demo/episodes/1/edit-timelines", json={"from": "script", "name": name}
    )
    assert created.status_code == 201
    return created.json()["timeline"]["id"]


def _url(timeline_id: str, suffix: str = "") -> str:
    return f"/api/v1/projects/demo/edit-timelines/{timeline_id}{suffix}"


async def test_copy_rename_and_listing_follow_each_other(timeline_client: AsyncClient) -> None:
    source_id = await _create(timeline_client)

    copied = await timeline_client.post(_url(source_id, "/copy"), json={"name": "快节奏版"})
    renamed = await timeline_client.patch(_url(source_id), json={"name": "定稿"})
    listed = await timeline_client.get("/api/v1/projects/demo/edit-timelines", params={"episode": 1})

    assert copied.status_code == 201
    assert (copied.json()["timeline"]["name"], copied.json()["revision"]) == ("快节奏版", 1)
    assert renamed.status_code == 200
    assert (renamed.json()["id"], renamed.json()["name"], renamed.json()["revision"]) == (source_id, "定稿", 1)
    assert {item["name"] for item in listed.json()["timelines"]} == {"定稿", "快节奏版"}


@pytest.mark.parametrize(
    ("method", "suffix", "body", "status"),
    [
        ("post", "/copy", {"name": "完整版"}, 409),
        ("post", "/copy", {"name": "副本", "revision": 9}, 404),
        ("post", "/copy", {"name": "  "}, 422),
        ("patch", "", {"name": "  "}, 422),
        ("post", "/restore", {"base_revision": 1, "revision": 9}, 404),
        ("post", "/restore", {"base_revision": 1, "revision": 1}, 409),
    ],
)
async def test_domain_errors_map_to_status_codes(
    timeline_client: AsyncClient, method: str, suffix: str, body: dict[str, Any], status: int
) -> None:
    timeline_id = await _create(timeline_client)

    response = await timeline_client.request(method, _url(timeline_id, suffix), json=body)

    assert response.status_code == status
    assert response.json()["detail"]


async def test_unknown_timelines_answer_404_on_every_management_route(timeline_client: AsyncClient) -> None:
    unknown = "tl-0000abcd"

    responses = [
        await timeline_client.post(_url(unknown, "/copy"), json={"name": "副本"}),
        await timeline_client.patch(_url(unknown), json={"name": "新名"}),
        await timeline_client.get(_url(unknown, "/revisions")),
        await timeline_client.post(_url(unknown, "/restore"), json={"base_revision": 1, "revision": 1}),
        await timeline_client.delete(_url(unknown)),
    ]

    assert [response.status_code for response in responses] == [404] * 5


async def test_revision_history_and_rollback(timeline_client: AsyncClient, telemetry_events) -> None:
    timeline_id = await _create(timeline_client)
    body = {
        "base_revision": 1,
        "summary": "降低原声",
        "operations": [{"op": "set_volume", "clip": "c1", "volume": 0.6}],
    }
    saved = await timeline_client.post(_url(timeline_id, "/edit"), json=body)
    assert saved.json()["revision"] == 2
    body["operations"] = [{"op": "delete", "clip": "c2"}]
    conflict = await timeline_client.post(_url(timeline_id, "/edit"), json=body)
    assert conflict.status_code == 409
    problem = conflict.json()["diagnostic"]
    assert (problem["code"], problem["latest_revision"], problem["summary"]) == ("revision_conflict", 2, "降低原声")

    history = await timeline_client.get(_url(timeline_id, "/revisions"))
    stale = await timeline_client.post(_url(timeline_id, "/restore"), json={"base_revision": 1, "revision": 1})
    assert stale.status_code == 409
    restored = await timeline_client.post(_url(timeline_id, "/restore"), json={"base_revision": 2, "revision": 1})
    after = await timeline_client.get(_url(timeline_id, "/revisions"))

    assert history.status_code == 200
    assert [(item["number"], item["author"]["kind"]) for item in history.json()["revisions"]] == [
        (1, "creator"),
        (2, "creator"),
    ]
    assert restored.status_code == 200
    [event] = telemetry_events("rework_performed")
    assert (event["action"], event["source"], event["is_sample"]) == ("timeline_restore", "webui", False)
    assert (restored.json()["revision"], restored.json()["base_revision"]) == (3, 2)
    last = after.json()["revisions"][-1]
    assert (last["number"], last["restored_from"], last["author"]["kind"]) == (3, 1, "creator")
    read = await timeline_client.get(_url(timeline_id))
    assert read.json()["clips"][0]["source_volume"] == 1.0
    previous = await timeline_client.get(_url(timeline_id), params={"revision": 2})
    assert previous.json()["clips"][0]["source_volume"] == 0.6


async def test_delete_removes_the_timeline_and_the_agent_listing_follows(
    timeline_client: AsyncClient, timeline_project: ProjectManager
) -> None:
    doomed = await _create(timeline_client)
    kept = await _create(timeline_client, "保留版")

    deleted = await timeline_client.delete(_url(doomed))
    read = await timeline_client.get(_url(doomed))
    agent_listing = await EditTimelineService(timeline_project).list_timelines("demo", episode=1)

    assert deleted.status_code == 204
    assert read.status_code == 404
    assert [item.id for item in agent_listing] == [kept]


async def test_delete_clears_the_rendered_final_cut_and_its_claim(
    tmp_path: Path, timeline_client: AsyncClient, timeline_project: ProjectManager
) -> None:
    for unit_id in ("E1U1", "E1U2"):
        _install(timeline_project, tmp_path, unit_id)
    timeline_id = await _create(timeline_client)
    rendered = await FinalCutService(timeline_project).render(
        "demo", timeline_id, narration="without_narration", subtitles="no_subtitles"
    )
    project_dir = timeline_project.get_project_path("demo")
    adapter = ProjectArtifactManifestAdapter(project_dir)
    key = final_cut_key(1, timeline_id, FinalCutVariant())
    assert (project_dir / rendered.artifact_path).is_file()
    assert adapter.get_entry(key) is not None

    deleted = await timeline_client.delete(_url(timeline_id))

    assert deleted.status_code == 204
    assert adapter.get_entry(key) is None
    assert not (project_dir / "renders" / "episode_1" / timeline_id).exists()


async def test_delete_protects_queued_render_and_recovers_after_cancel_write_failure(
    tmp_path: Path, timeline_client: AsyncClient, timeline_project: ProjectManager, file_db_factory
) -> None:
    for unit_id in ("E1U1", "E1U2"):
        _install(timeline_project, tmp_path, unit_id)
    timeline_id = await _create(timeline_client)
    submitted = await timeline_client.post(_url(timeline_id, "/final-cut"))
    assert submitted.status_code == 202

    refused = await timeline_client.delete(_url(timeline_id))

    assert refused.status_code == 409
    assert submitted.json()["task_id"] in refused.json()["detail"]
    assert (await timeline_client.get(_url(timeline_id))).status_code == 200

    queue = GenerationQueue(session_factory=file_db_factory, project_manager=timeline_project)
    with patch("lib.project.revision_store.atomic_write_bytes", side_effect=OSError("disk full")):
        await queue.cancel_task(submitted.json()["task_id"])
    assert (await timeline_client.delete(_url(timeline_id))).status_code == 204


async def _only_trash_record(timeline_client: AsyncClient) -> dict[str, Any]:
    listed = await timeline_client.get("/api/v1/projects/demo/trash")
    [record] = listed.json()["records"]
    return record


async def test_a_deleted_timeline_comes_back_from_the_trash_with_its_final_cut(
    tmp_path: Path, timeline_client: AsyncClient, timeline_project: ProjectManager
) -> None:
    for unit_id in ("E1U1", "E1U2"):
        _install(timeline_project, tmp_path, unit_id)
    timeline_id = await _create(timeline_client)
    final_cut = FinalCutService(timeline_project)
    rendered = await final_cut.render("demo", timeline_id, narration="without_narration", subtitles="no_subtitles")
    project_dir = timeline_project.get_project_path("demo")
    adapter = ProjectArtifactManifestAdapter(project_dir)
    key = final_cut_key(1, timeline_id, FinalCutVariant())
    claim = adapter.get_entry(key)
    project_json = (project_dir / "project.json").read_bytes()

    assert (await timeline_client.delete(_url(timeline_id))).status_code == 204
    record = await _only_trash_record(timeline_client)
    assert (record["object"]["kind"], record["object"]["id"], record["has_snapshot"]) == (
        "edit_timeline",
        timeline_id,
        True,
    )
    assert f"edit_timelines/episode_1/{timeline_id}.json" in record["files"]
    assert rendered.artifact_path in record["files"]

    restored = await timeline_client.post(f"/api/v1/projects/demo/trash/{record['id']}/restore")

    assert restored.status_code == 200, restored.text
    listed = await timeline_client.get("/api/v1/projects/demo/edit-timelines", params={"episode": 1})
    assert [(item["id"], item["name"]) for item in listed.json()["timelines"]] == [(timeline_id, "完整版")]
    assert (await timeline_client.get(_url(timeline_id))).status_code == 200
    assert (project_dir / rendered.artifact_path).is_file()
    assert adapter.get_entry(key) == claim
    assert (project_dir / "project.json").read_bytes() == project_json
    assert (await timeline_client.get("/api/v1/projects/demo/trash")).json()["records"] == []
    rerendered = await final_cut.render("demo", timeline_id, narration="without_narration", subtitles="no_subtitles")
    assert rerendered.artifact_path == rendered.artifact_path


async def test_a_restored_timeline_takes_a_suffixed_name_when_its_name_is_taken(
    timeline_client: AsyncClient,
) -> None:
    deleted_id = await _create(timeline_client)
    assert (await timeline_client.delete(_url(deleted_id))).status_code == 204
    recreated_id = await _create(timeline_client)
    record = await _only_trash_record(timeline_client)

    restored = await timeline_client.post(f"/api/v1/projects/demo/trash/{record['id']}/restore")

    assert restored.status_code == 200, restored.text
    listed = await timeline_client.get("/api/v1/projects/demo/edit-timelines", params={"episode": 1})
    names = {item["id"]: item["name"] for item in listed.json()["timelines"]}
    assert names == {recreated_id: "完整版", deleted_id: "完整版 (1)"}


def _drop_episode_1(projects: ProjectManager) -> None:
    project = projects.load_project("demo")
    project["episodes"] = [entry for entry in project["episodes"] if entry.get("episode") != 1]
    projects.save_project("demo", project)


async def test_a_timeline_whose_episode_was_deleted_restores_only_its_files(
    tmp_path: Path, timeline_client: AsyncClient, timeline_project: ProjectManager
) -> None:
    for unit_id in ("E1U1", "E1U2"):
        _install(timeline_project, tmp_path, unit_id)
    timeline_id = await _create(timeline_client)
    rendered = await FinalCutService(timeline_project).render(
        "demo", timeline_id, narration="without_narration", subtitles="no_subtitles"
    )
    project_dir = timeline_project.get_project_path("demo")
    assert (await timeline_client.delete(_url(timeline_id))).status_code == 204
    record = await _only_trash_record(timeline_client)
    _drop_episode_1(timeline_project)

    restored = await timeline_client.post(f"/api/v1/projects/demo/trash/{record['id']}/restore")

    assert restored.status_code == 200, restored.text
    document = f"edit_timelines/episode_1/{timeline_id}.json"
    assert restored.json()["degraded"]
    kept = {document, f"revisions/timeline/{timeline_id}/index.json", f"revisions/timeline/{timeline_id}/1.json"}
    assert set(restored.json()["download_only"]) == kept
    assert not (project_dir / document).exists()
    assert (project_dir / rendered.artifact_path).is_file()
    assert set((await _only_trash_record(timeline_client))["files"]) == kept


async def test_an_episode_deleted_before_landing_fails_the_timeline_landing(
    tmp_path: Path, timeline_client: AsyncClient, timeline_project: ProjectManager
) -> None:
    """取出之后、落地之前集被删除：落地在锁内再核对一次，抛错让本次恢复撤回、记录保留。"""
    timeline_id = await _create(timeline_client)
    project_dir = timeline_project.get_project_path("demo")
    staged = tmp_path / "staged" / "demo"
    shutil.copytree(project_dir, staged)
    restoration = take_edit_timeline(project_dir, staged, {"kind": "edit_timeline", "id": timeline_id})
    _drop_episode_1(timeline_project)

    with pytest.raises(ConflictError):
        restoration.land(Landing(project_dir))


async def test_a_failed_timeline_restore_leaves_the_project_and_the_record_as_they_were(
    tmp_path: Path, timeline_client: AsyncClient, timeline_project: ProjectManager
) -> None:
    for unit_id in ("E1U1", "E1U2"):
        _install(timeline_project, tmp_path, unit_id)
    timeline_id = await _create(timeline_client)
    await FinalCutService(timeline_project).render(
        "demo", timeline_id, narration="without_narration", subtitles="no_subtitles"
    )
    project_dir = timeline_project.get_project_path("demo")
    assert (await timeline_client.delete(_url(timeline_id))).status_code == 204
    record = await _only_trash_record(timeline_client)
    (tmp_path / "outside").mkdir()
    (project_dir / "renders" / "episode_1").rmdir()
    (project_dir / "renders" / "episode_1").symlink_to(tmp_path / "outside")
    restore = f"/api/v1/projects/demo/trash/{record['id']}/restore"

    blocked = await timeline_client.post(restore)

    assert blocked.status_code == 409
    assert not (project_dir / "edit_timelines" / "episode_1" / f"{timeline_id}.json").exists()
    assert (await _only_trash_record(timeline_client))["id"] == record["id"]

    (project_dir / "renders" / "episode_1").unlink()
    assert (await timeline_client.post(restore)).status_code == 200
    assert (await timeline_client.get(_url(timeline_id))).status_code == 200


async def test_a_retry_after_a_failed_landing_keeps_the_timeline_id_and_its_final_cut(
    tmp_path: Path, timeline_client: AsyncClient, timeline_project: ProjectManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """落地中途失败时，本次新建的目录也一并撤掉；重试不会把空渲染目录当成身份冲突而换掉 ID、丢掉成片登记。"""
    for unit_id in ("E1U1", "E1U2"):
        _install(timeline_project, tmp_path, unit_id)
    timeline_id = await _create(timeline_client)
    await FinalCutService(timeline_project).render(
        "demo", timeline_id, narration="without_narration", subtitles="no_subtitles"
    )
    project_dir = timeline_project.get_project_path("demo")
    adapter = ProjectArtifactManifestAdapter(project_dir)
    key = final_cut_key(1, timeline_id, FinalCutVariant())
    claim = adapter.get_entry(key)
    assert (await timeline_client.delete(_url(timeline_id))).status_code == 204
    record = await _only_trash_record(timeline_client)
    restore = f"/api/v1/projects/demo/trash/{record['id']}/restore"

    def disk_full(*_args: object, **_kwargs: object) -> None:
        raise OSError("No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr("lib.edit_timeline.trash.register_artifact_entries_atomically", disk_full)
        with pytest.raises(OSError, match="No space"):
            await timeline_client.post(restore)
    assert not (project_dir / "renders" / "episode_1" / timeline_id).exists()

    assert (await timeline_client.post(restore)).status_code == 200
    listed = await timeline_client.get("/api/v1/projects/demo/edit-timelines", params={"episode": 1})
    assert [item["id"] for item in listed.json()["timelines"]] == [timeline_id]
    assert adapter.get_entry(key) == claim


async def test_web_agent_material_history_gap_and_rebind(
    timeline_client: AsyncClient, timeline_project: ProjectManager
):
    from lib.final_cut.errors import FinalCutError
    from lib.jianying_draft.errors import JianyingDraftError
    from lib.material.materials import create_project_material_from_bytes, delete_project_material
    from lib.project.reference_index import inspect_material_impact
    from server.services.presentation.edit_timelines import EditTimelineRequest, edit_timeline
    from server.services.presentation.timeline_jianying_draft import TimelineJianyingDraftService
    from server.services.presentation.timeline_preview import TimelinePreviewService
    from server.services.runtime import CallerContext, ProjectScope, Services, ToolRequest
    from tests.factories import image_bytes, wav_bytes

    pm = timeline_project
    root = pm.get_project_path("demo")
    first = await create_project_material_from_bytes(root, image_bytes(60), "first.png")
    replacement = await create_project_material_from_bytes(root, image_bytes(130), "replacement.png")
    sound = await create_project_material_from_bytes(root, wav_bytes(0.2, tone_hz=340), "fx.wav")
    timeline = await _create(timeline_client)
    url = _url(timeline)
    body = {
        "base_revision": 1,
        "summary": "insert",
        "operations": [
            {"op": "delete", "clip": "c2"},
            {"op": "insert", "material_id": first.id, "after": "c1", "duration": 1.25},
            {"op": "add_audio", "material_id": sound.id, "role": "sfx", "start": 0},
        ],
    }
    web = await timeline_client.post(url + "/edit", json=body)
    assert web.status_code == 200, web.text
    assert web.json()["audio_clips"][0]["id"] == "a1"

    async def agent(revision, operations):
        return await edit_timeline(
            ToolRequest(
                EditTimelineRequest.model_validate(
                    {"timeline": timeline, "base_revision": revision, "summary": "agent", "operations": operations}
                )
            ),
            ProjectScope("demo", pm.data_root),
            CallerContext("user", "session_mcp"),
            Services.defaults(pm),
        )

    remove = [{"op": "delete", "clip": "c3"}, {"op": "delete_audio", "clip": "a1"}]
    conflict = await agent(1, remove)
    assert conflict.problem
    assert conflict.problem.code == "revision_conflict"
    saved = await agent(2, remove)
    assert saved.value
    assert saved.value.revision == 3
    for item in [first, sound]:
        impact = await inspect_material_impact(root, item.id)
        assert not impact["current_timelines"]
        assert [(r["timeline_id"], r["revision"]) for r in impact["historical_revisions"]] == [(timeline, 2)]
    await delete_project_material(root, first.id)
    await delete_project_material(root, sound.id)
    other_sound = await create_project_material_from_bytes(root, wav_bytes(1.0, tone_hz=460), "other.wav")
    restored = await timeline_client.post(url + "/restore", json={"base_revision": 3, "revision": 2})
    assert restored.status_code == 200, restored.text
    read = (await timeline_client.get(url)).json()
    assert read["audio_clips"][0]["status"] == "missing"
    gap = read["clips"][-1]
    assert (gap["status"], gap["duration"], gap["material_id"]) == ("missing", 1.25, first.id)
    preview = await TimelinePreviewService(pm).media("demo", timeline)
    assert preview.schedule.clips[-1].missing_us == 1_250_000
    mp4 = FinalCutService(pm)
    draft = TimelineJianyingDraftService(pm)
    with pytest.raises(FinalCutError, match="material_missing"):
        await mp4.check("demo", timeline)
    with pytest.raises(JianyingDraftError, match="material_missing"):
        await draft.check("demo", timeline)
    repaired = await agent(
        4,
        [
            {"op": "rebind_material", "clip": "c3", "material_id": replacement.id},
            {"op": "rebind_material", "clip": "a1", "material_id": other_sound.id},
        ],
    )
    assert repaired.value
    assert repaired.value.clips[0].status == "ready"
    rebound = repaired.value.audio_clips[0]
    assert (rebound.status, rebound.role, rebound.source_out, rebound.content_version_id) == (
        "ready",
        "sfx",
        0.2,
        other_sound.content_version_id,
    )
    assert (await mp4.check("demo", timeline)).duration == read["duration"]
    assert (await draft.check("demo", timeline)).duration == read["duration"]


async def test_mcp_creates_copies_and_queues_both_exports(timeline_client, timeline_project, tmp_path, file_db_factory):
    from server.services.runtime import CallerContext
    from tests.integration.server.agent_tool_support import ToolHarness, run_declared_tool

    for unit_id in ("E1U1", "E1U2"):
        _install(timeline_project, tmp_path, unit_id)
    ctx = ToolHarness(
        "demo",
        timeline_project.data_root,
        timeline_project,
        queue=GenerationQueue(session_factory=file_db_factory, project_manager=timeline_project),
        caller=CallerContext(user_id="default", source="session_mcp"),
    )
    original = await run_declared_tool("create_timeline", ctx, {"episode": 1, "name": "原版"})
    copied = await run_declared_tool(
        "create_timeline", ctx, {"timeline": original.value.timeline.id, "revision": 1, "name": "副本"}
    )
    assert copied.value.timeline.id != original.value.timeline.id
    assert copied.value.clips == original.value.clips
    for output, operation in (("final_cut", "render_final_cut"), ("jianying_draft", "export_jianying_draft")):
        export = await run_declared_tool(
            "export_timeline",
            ctx,
            {
                "format": output,
                "timeline": copied.value.timeline.id,
                "narration": "without_narration",
            },
        )
        assert export.problem is None
        assert export.value.operation == operation
        assert export.value.members[0].status == "queued"
