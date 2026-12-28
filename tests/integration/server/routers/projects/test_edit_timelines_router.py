"""剪辑时间线路由：命令结果、缺视频时新建，以及领域错误到 HTTP 状态码的映射。"""

from functools import partial
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.edit_timeline import EditTimelineError, EditTimelineService, RevisionAuthor
from lib.final_cut.overview import episode_edit_overview
from lib.project.project_manager import ProjectManager
from server.http.error_handlers import register_error_handlers
from server.routers.projects import edit_timelines
from tests.auth_deps import override_auth

pytestmark = pytest.mark.usefixtures("bound_db_factory")


class _FailingService:
    def __init__(self, error: EditTimelineError) -> None:
        self.error = error

    async def list_timelines(self, *_args: Any, **_kwargs: Any) -> Any:
        raise self.error

    async def create_from_script(self, *_args: Any, **_kwargs: Any) -> Any:
        raise self.error

    async def read(self, *_args: Any, **_kwargs: Any) -> Any:
        raise self.error

    async def media(self, *_args: Any, **_kwargs: Any) -> Any:
        raise self.error


def _client(service: Any) -> TestClient:
    app = FastAPI()
    register_error_handlers(app)
    override_auth(app)
    app.include_router(edit_timelines.router, prefix="/api/v1")
    app.dependency_overrides[edit_timelines.get_edit_timeline_service] = lambda: service
    app.dependency_overrides[edit_timelines.get_timeline_preview_service] = lambda: service
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (EditTimelineError("project_not_found", "", project="demo"), 404),
        (EditTimelineError("episode_not_found", "", episode=9), 404),
        (EditTimelineError("timeline_not_found", "", timeline_id="tl-0000abcd"), 404),
        (EditTimelineError("revision_not_found", "", timeline_id="tl-0000abcd", revision=9, latest_revision=2), 404),
        (EditTimelineError("timeline_name_conflict", "", episode=1, name="完整版"), 409),
        (EditTimelineError("timeline_name_invalid", "", name=""), 422),
        (EditTimelineError("script_invalid", "", episode=1), 422),
        (EditTimelineError("timeline_invalid", "", file="tl-0000abcd.json"), 422),
    ],
)
def test_domain_errors_map_to_status_codes(error: EditTimelineError, status: int) -> None:
    client = _client(_FailingService(error))

    responses = [
        client.get("/api/v1/projects/demo/edit-timelines"),
        client.post("/api/v1/projects/demo/episodes/1/edit-timelines", json={"from": "script", "name": "完整版"}),
        client.get("/api/v1/projects/demo/edit-timelines/tl-0000abcd"),
        client.get("/api/v1/projects/demo/edit-timelines/tl-0000abcd/preview-media"),
    ]

    assert [response.status_code for response in responses] == [status] * 4
    assert all(response.json()["detail"] for response in responses)


def test_create_without_video_answers_201_with_the_first_revision(timeline_project: ProjectManager) -> None:
    client = _client(EditTimelineService(timeline_project))
    created = client.post("/api/v1/projects/demo/episodes/1/edit-timelines", json={"from": "script", "name": "完整版"})
    listed = client.get("/api/v1/projects/demo/edit-timelines", params={"episode": 1})

    assert created.status_code == 201
    assert created.json()["revision"] == 1
    assert listed.status_code == 200
    assert [item["name"] for item in listed.json()["timelines"]] == ["完整版"]


def test_create_leaves_a_missing_project_or_episode_to_the_command(timeline_project: ProjectManager) -> None:
    client = _client(EditTimelineService(timeline_project))
    body = {"from": "script", "name": "完整版"}

    responses = [
        client.post("/api/v1/projects/ghost/episodes/1/edit-timelines", json=body),
        client.post("/api/v1/projects/demo/episodes/9/edit-timelines", json=body),
    ]

    assert [response.status_code for response in responses] == [404, 404]


def test_create_rejects_unknown_source() -> None:
    client = _client(_FailingService(EditTimelineError("episode_not_found", "", episode=1)))

    response = client.post("/api/v1/projects/demo/episodes/1/edit-timelines", json={"from": "blank", "name": "x"})

    assert response.status_code == 422


async def test_edit_overview_states_the_episode_timelines(timeline_project: ProjectManager) -> None:
    await EditTimelineService(timeline_project).create_from_script(
        "demo", episode=1, name="完整版", author=RevisionAuthor(kind="creator", user_id="u1")
    )
    app = FastAPI()
    register_error_handlers(app)
    override_auth(app)
    app.include_router(edit_timelines.router, prefix="/api/v1")
    app.dependency_overrides[edit_timelines.get_episode_edit_overview] = lambda: partial(
        episode_edit_overview, timeline_project
    )

    with TestClient(app) as client:
        response = client.get("/api/v1/projects/demo/episodes/1/edit-overview")

    assert response.status_code == 200
    body = response.json()
    assert (body["timeline_count"], body["latest"]["name"], body["stale_final_cuts"]) == (1, "完整版", [])


def test_create_reports_retained_auto_pick(timeline_project, monkeypatch, evaluation_events):
    from lib.artifacts.version_manager import MediaEvaluationRecord, VersionManager
    from lib.project.resource_paths import resource_relative_path
    from lib.telemetry.client import telemetry
    from tests.fakes import use_project_manager

    use_project_manager(monkeypatch, timeline_project)
    root = timeline_project.get_project_path("demo")
    vm = VersionManager(root)
    for unit in ("E1U1", "E1U2"):
        current = root / resource_relative_path("reference_videos", unit)
        current.parent.mkdir(parents=True, exist_ok=True)
        current.write_bytes(b"clip")
        version = vm.add_version(
            "reference_videos", unit, "private prompt", current, candidate_group_id="private-group"
        )
        vm.set_evaluation(
            "reference_videos",
            unit,
            version,
            MediaEvaluationRecord(
                score=85, auto_selected=unit == "E1U1", input_mode="native_av", model="openai/ep-private"
            ),
        )

    client = _client(EditTimelineService(timeline_project))
    created = client.post("/api/v1/projects/demo/episodes/1/edit-timelines", json={"from": "script", "name": "完整版"})
    assert created.status_code == 201
    assert evaluation_events() == [
        {
            "phase": "feedback",
            "feedback_source": "timeline_create",
            "auto_pick_kept": True,
            "project_hash": telemetry.anon_ref("demo"),
            "target_hash": telemetry.anon_ref("E1U1"),
            "candidate_group_hash": telemetry.anon_ref("private-group"),
            "resource_type": "reference_videos",
            "input_mode": "native_av",
            "provider_host": "official:openai",
            "model_id": "custom_redacted",
            "model_known": False,
            "picked_score": 85,
            "auto_picked_score": 85,
            "score_delta": 0,
        }
    ]
