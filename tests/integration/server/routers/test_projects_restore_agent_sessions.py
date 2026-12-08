"""已删除项目换名恢复后，项目会话元数据改归新项目名，session_event_log 历史照常可读且与同名新项目会话隔离。"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from httpx2 import ASGITransport, AsyncClient

from lib.db.repositories.session_repo import SessionRepository
from lib.project.project_manager import ProjectManager
from server.agent_runtime.event_log import EventLogService, EventLogStore, build_user_entry
from tests.integration.server.routers.projects_router_support import build_projects_client

DELETED = "/api/v1/deleted-projects"
SID = "11111111-2222-4333-8444-555555555555"
OLD_ONLY_SID = "22222222-2222-4333-8444-555555555555"
NEW_DEMO_SID = "33333333-2222-4333-8444-555555555555"


def _create(manager: ProjectManager, title: str) -> Path:
    manager.create_project("demo")
    manager.create_project_metadata("demo", title, "Anime", "narration")
    return manager.get_project_path("demo")


@asynccontextmanager
async def _client(monkeypatch, manager: ProjectManager, session_factory) -> AsyncGenerator[AsyncClient]:
    app = build_projects_client(monkeypatch, manager, session_factory=session_factory).app
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as http:
        yield http


async def test_renamed_restore_rebinds_sessions_and_preserves_event_log(tmp_path, monkeypatch, session_factory):
    manager = ProjectManager(tmp_path / "data")
    _create(manager, "Old")
    event_log_store = EventLogStore(session_factory=session_factory)
    event_log = EventLogService(event_log_store)

    for sid in (SID, OLD_ONLY_SID):
        async with session_factory() as session:
            await SessionRepository(session).create("demo", sid, title="旧会话")
        await event_log_store.append(sid, [build_user_entry("记住暗号 42")])

    assert len(await event_log.list_entries(SID)) == 1

    async with _client(monkeypatch, manager, session_factory) as client:
        assert (await client.delete("/api/v1/projects/demo")).status_code == 200
        _create(manager, "New")
        async with session_factory() as session:
            await SessionRepository(session).create("demo", NEW_DEMO_SID, title="新会话")
        await event_log_store.append(NEW_DEMO_SID, [build_user_entry("新项目问题")])

        [entry] = (await client.get(DELETED)).json()["projects"]
        restored = await client.post(f"{DELETED}/{quote(entry['id'], safe='')}/restore")
        assert restored.status_code == 200
        assert restored.json()["name"] == "demo-2"

    async with session_factory() as session:
        repo = SessionRepository(session)
        restored_sessions = await repo.list(project_name="demo-2")
        new_demo_sessions = await repo.list(project_name="demo")
    assert {s["sdk_session_id"] for s in restored_sessions} == {SID, OLD_ONLY_SID}
    assert {s["sdk_session_id"] for s in new_demo_sessions} == {NEW_DEMO_SID}

    for sid in (SID, OLD_ONLY_SID):
        entries = await event_log.list_entries(sid)
        assert len(entries) == 1
        assert entries[0]["content"] == [{"type": "text", "text": "记住暗号 42"}]
    new_entries = await event_log.list_entries(NEW_DEMO_SID)
    assert len(new_entries) == 1
    assert new_entries[0]["content"] == [{"type": "text", "text": "新项目问题"}]
