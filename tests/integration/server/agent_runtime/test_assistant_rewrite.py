"""消息改写编排集成测试：基于 FakeEngineDriver + 真实 SQLite + EventLogStore 的改写、幂等与归档拒写。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from lib.db.repositories.agent_connection_repo import AgentConnectionRepository
from server.agent_runtime.driver import DriverRegistry
from server.agent_runtime.event_log import EventLogStore
from server.agent_runtime.fake_driver import FakeEngineDriver
from server.agent_runtime.service import AssistantService
from server.agent_runtime.session_manager import SessionArchivedError
from server.agent_runtime.session_store import SessionMetaStore
from tests.fakes import bind_session_factory


async def _wait_idle(service: AssistantService, session_id: str) -> None:
    async with asyncio.timeout(5.0):
        while True:
            status = await service.session_manager.get_status(session_id)
            if status in ("completed", "idle", "interrupted", "error"):
                return
            await asyncio.sleep(0.02)


@pytest.mark.asyncio
async def test_rewrite_branches_and_dispatches_and_is_idempotent(tmp_path: Path, file_db_factory, monkeypatch) -> None:
    bind_session_factory(monkeypatch, file_db_factory)
    data_root = tmp_path / "data"
    proj_dir = data_root / "projects" / "demo"
    proj_dir.mkdir(parents=True)
    (proj_dir / "project.json").write_text('{"name":"demo","title":"Demo"}', encoding="utf-8")

    driver = FakeEngineDriver(default_reply="")
    service = AssistantService(
        project_root=tmp_path,
        data_root=data_root,
        drivers=DriverRegistry({"claude_code": driver}),
        meta_store=SessionMetaStore(session_factory=file_db_factory),
        event_log_store=EventLogStore(session_factory=file_db_factory),
    )
    try:
        async with file_db_factory() as db:
            conn = await AgentConnectionRepository(db).create(
                display_name="Primary",
                auth_mode="api_key",
                billing_mode="metered",
                protocol="anthropic",
                engine_kind="claude_code",
                base_url="https://api.anthropic.com",
                api_key="sk-test",
                model="claude-sonnet-4-6",
            )
            await AgentConnectionRepository(db).set_active(conn.id)
            await db.commit()
            conn_id = conn.id

        r1 = await service.send_or_create("demo", "第一句", connection_id_provided=True, connection_id=conn_id)
        sid = r1["session_id"]
        await _wait_idle(service, sid)
        await service.send_or_create("demo", "第二句", session_id=sid)
        await _wait_idle(service, sid)

        entries = await service.event_log.list_entries(sid)
        user_entries = [e for e in entries if e.get("type") == "user"]
        assert len(user_entries) >= 2
        anchor_uuid = user_entries[1]["uuid"]

        rewritten = await service.rewrite_message(
            "demo",
            sid,
            anchor_entry_uuid=anchor_uuid,
            content="修改后的第二句",
            client_key="rewrite-ck-1",
        )
        new_sid = rewritten["session_id"]
        assert new_sid != sid
        await _wait_idle(service, new_sid)

        child_entries = await service.event_log.list_entries(new_sid)
        assert any(
            e.get("type") == "assistant" and e.get("content") == [{"type": "text", "text": "echo: 修改后的第二句"}]
            for e in child_entries
        )

        parent = await service.meta_store.get(sid)
        assert parent is not None
        assert parent.superseded_by == new_sid

        retry = await service.rewrite_message(
            "demo",
            sid,
            anchor_entry_uuid=anchor_uuid,
            content="修改后的第二句",
            client_key="rewrite-ck-1",
        )
        assert retry["session_id"] == new_sid

        archived = await service.meta_store.create(
            "demo",
            "archived-1",
            engine_kind="legacy_sdk",
            archived_readonly=True,
        )
        with pytest.raises(SessionArchivedError):
            await service.rewrite_message("demo", archived.id, anchor_entry_uuid="u1", content="nope")
    finally:
        await service.shutdown()
