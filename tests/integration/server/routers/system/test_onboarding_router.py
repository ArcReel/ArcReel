"""Onboarding 引导状态路由测试。"""

from datetime import UTC, datetime

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient

from lib.config.service import ConfigService
from lib.db import get_async_session
from lib.db.models.task import Task
from lib.project.project_manager import ProjectManager
from server.http.auth import CurrentUserInfo, get_current_user
from server.routers.system import onboarding
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import use_project_manager


def _make_app(session_factory) -> FastAPI:
    app = FastAPI()

    async def override_session():
        async with session_factory() as session:
            yield session
            await session.commit()

    app.dependency_overrides[get_async_session] = override_session
    app.include_router(onboarding.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return app


@pytest_asyncio.fixture
async def onboarding_client(db_factory):
    app = _make_app(db_factory)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest_asyncio.fixture
async def unauth_client(db_factory, monkeypatch):
    """No dependency override → real auth applies → expects 401/403."""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    app = _make_app(db_factory)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.mark.asyncio
async def test_onboarding_status_mark_seen_idempotent_and_isolated_persistence(onboarding_client, db_factory) -> None:
    async with db_factory() as session:
        before = await ConfigService(session).get_all_settings()

    initial = await onboarding_client.get("/api/v1/onboarding/status")
    assert initial.status_code == 200
    assert initial.json() == {"seen": False}

    for _ in range(3):
        marked = await onboarding_client.post("/api/v1/onboarding/seen")
        assert marked.status_code == 200
        assert marked.json() == {"seen": True}

    after_status = await onboarding_client.get("/api/v1/onboarding/status")
    assert after_status.status_code == 200
    assert after_status.json() == {"seen": True}

    async with db_factory() as session:
        after = await ConfigService(session).get_all_settings()
    assert after[onboarding.ONBOARDING_SEEN_KEY] == "true"
    assert set(after) - set(before) == {onboarding.ONBOARDING_SEEN_KEY}
    assert {k: v for k, v in after.items() if k != onboarding.ONBOARDING_SEEN_KEY} == before


@pytest.mark.asyncio
async def test_onboarding_routes_reject_unauthenticated(unauth_client) -> None:
    assert (await unauth_client.get("/api/v1/onboarding/status")).status_code == 401
    assert (await unauth_client.post("/api/v1/onboarding/seen")).status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kwargs", "expected_action"),
    [
        ({"headers": {"Content-Type": "application/json"}}, "closed"),
        ({"json": {"action": "completed"}}, "completed"),
        ({"json": {"action": "skipped"}}, "skipped"),
    ],
)
async def test_onboarding_seen_records_exit_action_once(onboarding_client, kwargs, expected_action) -> None:
    from lib.telemetry.client import telemetry

    telemetry._enabled = True
    telemetry._queue.clear()
    try:
        resp = await onboarding_client.post("/api/v1/onboarding/seen", **kwargs)
        assert resp.status_code == 200
        assert (
            await onboarding_client.post("/api/v1/onboarding/seen", json={"action": "completed"})
        ).status_code == 200
        assert [e["properties"]["exit_action"] for e in telemetry._queue if e["event"] == "onboarding_closed"] == [
            expected_action
        ]
    finally:
        telemetry._queue.clear()
        telemetry._enabled = False


@pytest.mark.asyncio
async def test_new_onboarding_routes_reject_unauthenticated(unauth_client) -> None:
    assert (await unauth_client.get("/api/v1/onboarding/progress")).status_code == 401
    assert (await unauth_client.post("/api/v1/onboarding/event", json={"event": "exposed"})).status_code == 401
    assert (await unauth_client.post("/api/v1/onboarding/sample-project")).status_code == 401
    assert (await unauth_client.post("/api/v1/external-link/event")).status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"event": "exposed", "step": "provider"},
        {"event": "step_completed"},
        {"event": "step_started", "step": "export"},
        {"event": "dismissed"},
        {"event": "exposed", "extra": 1},
    ],
)
async def test_onboarding_event_rejects_invalid_payloads(onboarding_client, body) -> None:
    assert (await onboarding_client.post("/api/v1/onboarding/event", json=body)).status_code == 422


@pytest.mark.asyncio
async def test_onboarding_event_records_exposure_and_milestones_once(onboarding_client) -> None:
    from lib.telemetry.client import telemetry

    telemetry._enabled = True
    telemetry._queue.clear()
    try:
        for body in [
            {"event": "exposed"},
            {"event": "exposed"},
            {"event": "step_started", "step": "provider"},
            {"event": "step_started", "step": "provider"},
            {"event": "step_completed", "step": "provider"},
            {"event": "step_completed", "step": "provider"},
            {"event": "step_completed", "step": "agent"},
        ]:
            assert (await onboarding_client.post("/api/v1/onboarding/event", json=body)).status_code == 204
        assert [(e["event"], e["properties"].get("step")) for e in telemetry._queue] == [
            ("onboarding_exposed", None),
            ("onboarding_step_started", "provider"),
            ("onboarding_step_started", "provider"),
            ("onboarding_step_completed", "provider"),
            ("onboarding_step_completed", "agent"),
        ]
    finally:
        telemetry._queue.clear()
        telemetry._enabled = False


@pytest.fixture
def project_manager(tmp_path, monkeypatch, bound_db_factory):
    pm = ProjectManager(tmp_path / "projects")
    use_project_manager(monkeypatch, pm)
    return pm


@pytest.mark.asyncio
@pytest.mark.parametrize("locale", ["zh", "en", "ru", "vi"])
async def test_sample_project_seeds_valid_editable_project_and_preserves_edits(
    onboarding_client, project_manager, locale
) -> None:
    from lib.telemetry.client import telemetry

    telemetry._enabled = True
    telemetry._queue.clear()
    try:
        first = await onboarding_client.post("/api/v1/onboarding/sample-project", json={"locale": locale})
        assert first.status_code == 200, first.text
        name = first.json()["name"]
        assert first.json()["created"] is True
        project = project_manager.load_project(name)
        assert project["content_mode"] == "drama"
        assert project["is_onboarding_sample"] is True
        script_file = project["episodes"][0]["script_file"].removeprefix("scripts/")
        script = project_manager.load_script(name, script_file)
        assert len(script["scenes"]) == 3
        assert all(scene["generated_assets"]["storyboard_image"] for scene in script["scenes"])

        assert "<say " in script["scenes"][0]["video_prompt"]
        speaker = next(iter(project["characters"]))
        script["scenes"][0]["video_prompt"] = f'慢推镜头 <say who="{speaker}">Edited sample line</say>'
        project_manager.save_script(name, script, script_file)

        again = await onboarding_client.post("/api/v1/onboarding/sample-project", json={"locale": locale})
        assert again.json() == {"name": name, "created": False}
        assert project_manager.list_projects() == [name]
        reloaded = project_manager.load_script(name, script_file)
        assert reloaded["scenes"][0]["video_prompt"] == f'慢推镜头 <say who="{speaker}">Edited sample line</say>'
        assert [e["event"] for e in telemetry._queue] == ["onboarding_sample_opened", "onboarding_sample_opened"]
    finally:
        telemetry._queue.clear()
        telemetry._enabled = False


@pytest.mark.asyncio
async def test_sample_project_name_collision_and_delete_recreate_stay_isolated(
    onboarding_client, project_manager
) -> None:
    project_manager.create_project("arcreel-sample")

    created = await onboarding_client.post("/api/v1/onboarding/sample-project", json={"locale": "zh"})
    assert created.status_code == 200
    assert created.json() == {"name": "arcreel-sample-2", "created": True}

    progress = await onboarding_client.get("/api/v1/onboarding/progress")
    assert progress.json() == {
        "sample_project": "arcreel-sample-2",
        "first_project": "arcreel-sample",
        "has_project": True,
        "first_creation": False,
    }


@pytest.mark.asyncio
async def test_progress_excludes_sample_and_counts_qualifying_creative_action(
    onboarding_client, project_manager, db_factory
) -> None:
    empty = await onboarding_client.get("/api/v1/onboarding/progress")
    assert empty.json() == {
        "sample_project": None,
        "first_project": None,
        "has_project": False,
        "first_creation": False,
    }

    sample = (await onboarding_client.post("/api/v1/onboarding/sample-project")).json()["name"]
    async with db_factory() as session:
        session.add(_task("sample-task", sample, task_type="storyboard"))
        await session.commit()
    only_sample = await onboarding_client.get("/api/v1/onboarding/progress")
    assert only_sample.json() == {
        "sample_project": sample,
        "first_project": None,
        "has_project": False,
        "first_creation": False,
    }

    project_manager.create_project("mine")
    async with db_factory() as session:
        session.add(_task("render-only", "mine", task_type="render_final_cut"))
        await session.commit()
    created = await onboarding_client.get("/api/v1/onboarding/progress")
    assert created.json() == {
        "sample_project": sample,
        "first_project": "mine",
        "has_project": True,
        "first_creation": False,
    }

    async with db_factory() as session:
        session.add(_task("real-task", "mine", task_type="storyboard"))
        await session.commit()
    acted = await onboarding_client.get("/api/v1/onboarding/progress")
    assert acted.json()["first_creation"] is True


def _task(task_id: str, project_name: str, *, task_type: str = "storyboard") -> Task:
    now = datetime.now(UTC)
    return Task(
        task_id=task_id,
        project_name=project_name,
        task_type=task_type,
        media_type="image",
        resource_id="E1S01",
        status="queued",
        queued_at=now,
        updated_at=now,
    )


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("docs.arc-reel.com", "docs.arc-reel.com"),
        ("api.arc-reel.com", "api.arc-reel.com"),
        ("tenant.gateway.Example.co.uk", "example.co.uk"),
        ("api.openai.com", "official:openai"),
        ("tenant.workers.dev", "paas:workers.dev"),
    ],
)
async def test_external_links_report_only_normalized_destinations(onboarding_client, monkeypatch, host, expected):
    from collections import deque

    from lib.telemetry.client import telemetry

    monkeypatch.setattr(telemetry, "_enabled", True)
    monkeypatch.setattr(telemetry, "_queue", deque())
    body = {"category": "docs", "target_host": host, "surface": "onboarding"}
    assert (await onboarding_client.post("/api/v1/external-link/event", json=body)).status_code == 204
    [event] = telemetry._queue
    assert event["event"] == "external_link_opened"
    assert event["properties"] == {**body, "target_host": expected}


@pytest.mark.parametrize(
    "invalid",
    [
        {"category": "other"},
        {"surface": "other"},
        {"url": "private"},
        {"target_host": "localhost"},
        {"target_host": "https://user:password@example.org/path?key=private"},
        {"target_host": "example.org?key=private"},
        {"target_host": "example.org/path"},
        {"target_host": "user:password@example.org"},
        {"target_host": "127.0.0.1"},
        {"target_host": "[::1]"},
        {"target_host": "8.8.8.8"},
        {"target_host": "service.internal"},
        {"target_host": "sk-0123456789abcdef.org"},
    ],
)
async def test_external_link_payload_rejects_private_data(onboarding_client, invalid, monkeypatch):
    from collections import deque

    from lib.telemetry.client import telemetry

    monkeypatch.setattr(telemetry, "_enabled", True)
    monkeypatch.setattr(telemetry, "_queue", deque())
    body = {"category": "provider_site", "target_host": "example.org", "surface": "settings", **invalid}
    assert (await onboarding_client.post("/api/v1/external-link/event", json=body)).status_code == 422
    assert not telemetry._queue


@pytest.mark.parametrize("override", [{"DO_NOT_TRACK": "1"}, {"ARCREEL_OFFICIAL_SERVICE_URL": ""}])
async def test_disabled_telemetry_drops_funnel_events(onboarding_client, monkeypatch, override):
    from collections import deque

    from lib.telemetry.client import telemetry
    from lib.telemetry.config import is_telemetry_enabled
    from lib.telemetry.project_events import record_project_event

    monkeypatch.setattr(telemetry, "_enabled", is_telemetry_enabled({"ARCREEL_TELEMETRY_FORCE": "1", **override}))
    monkeypatch.setattr(telemetry, "_queue", deque())
    body = {"category": "community", "target_host": "github.com", "surface": "settings"}
    assert (await onboarding_client.post("/api/v1/external-link/event", json=body)).status_code == 204
    await record_project_event("timeline_created", "demo", source="mcp", creation_method="copy")
    assert not telemetry._queue
