"""Real-SQLite integration tests for task cancel and cancel-preview endpoints."""

import httpx2
import pytest
from fastapi import FastAPI

from lib.generation.generation_queue import GenerationQueue
from lib.i18n import MESSAGES
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.generation import tasks as tasks_router
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import bind_session_factory


def _make_app() -> FastAPI:
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(tasks_router.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    register_error_handlers(app)
    return app


@pytest.fixture
def task_queue(db_factory, monkeypatch) -> GenerationQueue:
    bind_session_factory(monkeypatch, db_factory)
    queue = GenerationQueue(session_factory=db_factory)
    monkeypatch.setattr(tasks_router, "get_task_queue", lambda: queue)
    return queue


async def test_cancel_preview_and_cancel_queued_and_missing(task_queue: GenerationQueue):
    enqueued = await task_queue.enqueue_task(
        project_name="demo",
        task_type="video",
        media_type="video",
        resource_id="E1S01",
        payload={},
        script_file="episode_01.json",
    )
    tid = enqueued["task_id"]

    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=_make_app()), base_url="http://test") as client:
        assert (await client.get("/api/v1/tasks/missing/cancel-preview")).status_code == 400
        assert (await client.post("/api/v1/tasks/missing/cancel")).status_code == 400

        preview = await client.get(f"/api/v1/tasks/{tid}/cancel-preview")
        assert preview.status_code == 200
        assert preview.json()["task"]["task_id"] == tid
        assert preview.json()["cascaded"] == []

        cancelled = await client.post(f"/api/v1/tasks/{tid}/cancel")
        assert cancelled.status_code == 200
        assert [row["task_id"] for row in cancelled.json()["cancelled"]] == [tid]

        again = await client.post(f"/api/v1/tasks/{tid}/cancel")
        assert again.status_code == 200
        assert [row["task_id"] for row in again.json()["skipped_terminal"]] == [tid]


async def test_cancel_failed_task_renders_localized_failure_reason(task_queue: GenerationQueue):
    enqueued = await task_queue.enqueue_task(
        project_name="demo",
        task_type="video",
        media_type="video",
        resource_id="E1S01",
        payload={},
        script_file="episode_01.json",
    )
    tid = enqueued["task_id"]
    await task_queue.claim_next_task(media_type="video")
    await task_queue.mark_task_failed(tid, '[video_duration_not_supported] {"duration": 7, "supported": "5, 10"}')

    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=_make_app()), base_url="http://test") as client:
        resp = await client.post(f"/api/v1/tasks/{tid}/cancel", headers={"Accept-Language": "en"})
    assert resp.status_code == 200
    expected = MESSAGES["en"]["video_duration_not_supported"].format(duration=7, supported="5, 10")
    assert resp.json()["skipped_terminal"][0]["error_message"] == expected


@pytest.mark.parametrize("locale", ["zh", "en", "vi"])
@pytest.mark.parametrize(
    ("method", "path"),
    [("POST", "/api/v1/tasks/{id}/cancel"), ("GET", "/api/v1/tasks/{id}/cancel-preview")],
)
async def test_running_task_returns_409_in_request_locale_and_keeps_dependents_queued(
    task_queue: GenerationQueue, locale: str, method: str, path: str
):
    parent = await task_queue.enqueue_task(
        project_name="demo",
        task_type="video",
        media_type="video",
        resource_id="E1S01",
        payload={},
        script_file="episode_01.json",
    )
    claimed = await task_queue.claim_next_task(media_type="video")
    assert claimed is not None
    child = await task_queue.enqueue_task(
        project_name="demo",
        task_type="video",
        media_type="video",
        resource_id="E1S02",
        payload={},
        script_file="episode_01.json",
        dependency_task_id=parent["task_id"],
    )

    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=_make_app()), base_url="http://test") as client:
        resp = await client.request(method, path.format(id=parent["task_id"]), headers={"Accept-Language": locale})

    assert resp.status_code == 409
    assert resp.json()["detail"] == MESSAGES[locale]["task_running_not_cancellable"].format(id=parent["task_id"])
    parent_row = await task_queue.get_task(parent["task_id"])
    child_row = await task_queue.get_task(child["task_id"])
    assert parent_row is not None
    assert parent_row["status"] == "running"
    assert child_row is not None
    assert child_row["status"] == "queued"


async def test_cancel_all_preview_and_cancel_all_queued(task_queue: GenerationQueue):
    for rid in ("E1S01", "E1S02"):
        await task_queue.enqueue_task(
            project_name="demo",
            task_type="video",
            media_type="video",
            resource_id=rid,
            payload={},
            script_file="episode_01.json",
        )

    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=_make_app()), base_url="http://test") as client:
        empty_preview = await client.get("/api/v1/projects/empty-project/tasks/cancel-all-preview")
        assert empty_preview.json() == {"queued_count": 0}

        preview = await client.get("/api/v1/projects/demo/tasks/cancel-all-preview")
        assert preview.json() == {"queued_count": 2}

        cancelled = await client.post("/api/v1/projects/demo/tasks/cancel-all")
        assert cancelled.status_code == 200
        assert cancelled.json()["cancelled_count"] == 2
        assert cancelled.json()["skipped_running_count"] == 0
