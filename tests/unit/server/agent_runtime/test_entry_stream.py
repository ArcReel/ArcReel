"""SSE entry 流与 REST entries：cursor 续传、draft 首帧、状态事件、常驻不关流。"""

from __future__ import annotations

import asyncio
import contextlib

import pytest
from fastapi import FastAPI
from fastapi.sse import ServerSentEvent
from fastapi.testclient import TestClient

from server.agent_runtime.event_log import EventLogService, EventLogStore
from server.agent_runtime.models import Heartbeat, LiveMessage, SubscriptionReady
from server.agent_runtime.service import AssistantService
from server.auth import CurrentUserInfo, get_current_user
from server.i18n import get_translator
from server.routers import assistant
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import make_session_meta, make_translator

SESSION_ID = "entry-stream-s1"
HEARTBEAT = object()


class _FakeMetaStore:
    def __init__(self, meta):
        self._meta = meta

    async def get(self, session_id):
        return self._meta if session_id == self._meta.id else None

    async def update_status(self, session_id, status):
        if session_id == self._meta.id:
            self._meta.status = status


class _FakeAdapter:
    def __init__(self, messages=None):
        self._messages = messages or []

    async def read_raw_messages(self, sdk_session_id=None, project_cwd=None):
        return list(self._messages)

    async def read_subagent_timelines(self, sdk_session_id=None, project_cwd=None):
        return {}

    async def read_subagent_descriptions(self, sdk_session_id=None, project_cwd=None, tool_use_ids=()):
        return {}


class _FakeEntrySessionManager:
    def __init__(self, status="running", draft_state=None, pending=None):
        self.streams_stopped = asyncio.Event()
        self.status_value = status
        self.queue: asyncio.Queue = asyncio.Queue()
        self.draft_state = draft_state or {"draft": None, "rev": 0}
        self.pending = pending or []

    async def get_status(self, session_id):
        return self.status_value

    def config_revision(self, session_id):
        return 0

    def get_draft_state(self, session_id):
        return dict(self.draft_state)

    async def get_pending_questions_snapshot(self, session_id):
        return list(self.pending)

    def get_queued_messages_snapshot(self, session_id):
        return []

    def end_stream(self):
        """模拟客户端离开：常驻流本身不会结束，测试据此收尾。"""
        self.queue.put_nowait(None)

    @contextlib.asynccontextmanager
    async def stream_messages(self, session_id, *, idle_timeout=20.0):
        async def _iter():
            yield SubscriptionReady()
            while True:
                message = await self.queue.get()
                if message is None:
                    return
                if message is HEARTBEAT:
                    yield Heartbeat()
                    continue
                if callable(message):
                    message()
                    continue
                yield LiveMessage(message=message)

        yield _iter()


@pytest.fixture
async def entry_service(db_factory, tmp_path):
    store = EventLogStore(session_factory=db_factory)

    service = AssistantService(project_root=tmp_path)
    meta = make_session_meta(id=SESSION_ID, status="running")
    service.meta_store = _FakeMetaStore(meta)
    service.event_log_store = store
    service.event_log = EventLogService(store, _FakeAdapter())
    return service, store


_CLI_IDLE_COMPLETED = {"type": "runtime_status", "status": "completed", "reason": "cli idle", "subtype": "success"}


def _collect(event: ServerSentEvent) -> tuple[str, dict, str | None]:
    data = event.data if isinstance(event.data, dict) else {}
    return event.event or "", data, event.id


class TestStreamEntryEvents:
    async def test_startup_failure_events_are_ephemeral_and_end_with_error_status(self, entry_service):
        service, store = entry_service
        failure = {
            "version": 1,
            "phase": "startup",
            "summary": {"source": "sdk_stderr", "type": "RuntimeError", "message": "provider failed"},
            "raw": {"exception_chain": [], "sdk_stderr": "provider failed"},
        }

        events = [_collect(event) async for event in service.stream_startup_failure_events(SESSION_ID, failure)]

        assert [name for name, _, _ in events] == ["entry", "status"]
        assert events[0][1]["subtype"] == "agent_turn_failure"
        assert events[0][1]["failure"] == failure
        assert events[1][1]["status"] == "error"
        assert await store.list_after(SESSION_ID) == []

    async def test_non_running_opens_with_entries_draft_queue_and_status(self, entry_service):
        service, store = entry_service
        manager = _FakeEntrySessionManager(status="completed")
        service.session_manager = manager
        await store.append(SESSION_ID, [{"type": "user", "uuid": "a"}, {"type": "assistant", "uuid": "b"}])
        manager.end_stream()

        events = [_collect(e) async for e in service.stream_entry_events(SESSION_ID)]

        assert [name for name, _, _ in events] == [
            "entry",
            "entry",
            "draft",
            "queue",
            "status",
            "session_config",
            "context_usage",
        ]
        assert [sse_id for _, _, sse_id in events[:2]] == ["0", "1"]
        assert events[3][1]["messages"] == []
        assert events[4][1]["status"] == "completed"
        assert events[5][1]["session_id"] == SESSION_ID
        assert events[6][1]["context_usage"] is None

    async def test_queue_upsert_on_a_terminal_stream_is_preceded_by_running(self, entry_service):
        """另一端发来的消息让会话重回 running：排队消息之前先推 running，不落在旧终态之下。"""
        service, _store = entry_service
        manager = _FakeEntrySessionManager(status="completed")
        service.session_manager = manager

        def _send():
            manager.status_value = "running"

        message = {"id": "user-1", "content": [{"type": "text", "text": "再改第 4 镜"}], "state": "queued"}
        manager.queue.put_nowait(_send)
        manager.queue.put_nowait({"type": "queued_message", "op": "upsert", "message": message})
        manager.end_stream()

        events = [_collect(e) async for e in service.stream_entry_events(SESSION_ID)]

        statuses = [data["status"] for name, data, _ in events if name == "status"]
        assert statuses == ["completed", "running"]
        assert events[-1][0] == "queue_upsert"
        assert events[-1][1]["message"] == message

    async def test_stream_stays_open_after_terminal_status_and_pushes_later_entries(self, entry_service):
        """终态 status 只更新状态、不关流：之后发送产生的新一轮照常推送。"""
        service, store = entry_service
        manager = _FakeEntrySessionManager(status="running")
        service.session_manager = manager
        await store.append(SESSION_ID, [{"type": "user", "uuid": "a"}])

        def _finish_turn():
            manager.status_value = "completed"

        def _send_next():
            manager.status_value = "running"
            manager.draft_state = {"draft": None, "rev": 0}

        manager.queue.put_nowait({"type": "result", "subtype": "success", "is_error": False})
        manager.queue.put_nowait({"type": "log_turn_complete", "session_id": SESSION_ID})
        manager.queue.put_nowait(_finish_turn)
        manager.queue.put_nowait(_CLI_IDLE_COMPLETED)
        manager.queue.put_nowait(_send_next)
        manager.queue.put_nowait(
            {"type": "log_entry", "session_id": SESSION_ID, "entry": {"seq": 1, "type": "user", "uuid": "c"}}
        )
        manager.queue.put_nowait(
            {"type": "log_entry", "session_id": SESSION_ID, "entry": {"seq": 2, "type": "assistant", "uuid": "d"}}
        )
        manager.end_stream()

        events = [_collect(e) async for e in service.stream_entry_events(SESSION_ID)]

        names = [name for name, _, _ in events]
        assert names == [
            "entry",
            "draft",
            "queue",
            "status",
            "session_config",
            "context_usage",
            "status",
            "status",
            "draft",
            "entry",
            "entry",
        ]
        assert [e[1]["status"] for e in events if e[0] == "status"] == ["running", "completed", "running"]
        assert [e[2] for e in events if e[0] == "entry"] == ["0", "1", "2"]

    async def test_heartbeat_reports_status_change_without_broadcast(self, entry_service):
        """驱逐等不经广播的状态变化由心跳补推，流不关闭。"""
        service, _store = entry_service
        manager = _FakeEntrySessionManager(status="running")
        service.session_manager = manager

        def _evicted():
            manager.status_value = "interrupted"

        manager.queue.put_nowait(_evicted)
        manager.queue.put_nowait(HEARTBEAT)
        manager.queue.put_nowait(HEARTBEAT)
        manager.end_stream()

        events = [_collect(e) async for e in service.stream_entry_events(SESSION_ID)]

        assert [e[1]["status"] for e in events if e[0] == "status"] == ["running", "interrupted"]

    async def test_after_cursor_skips_earlier_entries(self, entry_service):
        service, store = entry_service
        service.session_manager = _FakeEntrySessionManager(status="completed")
        await store.append(SESSION_ID, [{"type": "user", "uuid": "a"}, {"type": "assistant", "uuid": "b"}])

        service.session_manager.end_stream()
        events = [_collect(e) async for e in service.stream_entry_events(SESSION_ID, after_seq=0)]

        entry_events = [e for e in events if e[0] == "entry"]
        assert len(entry_events) == 1
        assert entry_events[0][2] == "1"

    async def test_running_stream_backlog_draft_live_and_dedup(self, entry_service):
        service, store = entry_service
        draft_state = {
            "draft": {"message_id": "msg_9", "content": [{"type": "text", "text": "部分"}], "rev": 7},
            "rev": 7,
        }
        manager = _FakeEntrySessionManager(status="running", draft_state=draft_state)
        service.session_manager = manager
        await store.append(SESSION_ID, [{"type": "user", "uuid": "a"}, {"type": "assistant", "uuid": "b"}])

        manager.queue.put_nowait(
            {"type": "log_entry", "session_id": SESSION_ID, "entry": {"seq": 1, "type": "assistant", "uuid": "b"}}
        )
        manager.queue.put_nowait(
            {"type": "log_entry", "session_id": SESSION_ID, "entry": {"seq": 2, "type": "tool_result", "uuid": "c"}}
        )
        manager.queue.put_nowait(
            {
                "type": "log_delta",
                "session_id": SESSION_ID,
                "message_id": "msg_9",
                "delta_type": "text_delta",
                "block_index": 0,
                "text": "内容",
                "rev": 8,
            }
        )
        manager.queue.put_nowait({"type": "result", "subtype": "success", "is_error": False})
        manager.queue.put_nowait({"type": "log_turn_complete", "session_id": SESSION_ID})
        manager.queue.put_nowait(_CLI_IDLE_COMPLETED)
        manager.end_stream()

        events = [_collect(e) async for e in service.stream_entry_events(SESSION_ID, after_seq=-1)]

        names = [name for name, _, _ in events]
        assert names == [
            "entry",
            "entry",
            "draft",
            "queue",
            "status",
            "session_config",
            "context_usage",
            "entry",
            "delta",
            "status",
        ]
        assert [e[2] for e in events if e[0] == "entry"] == ["0", "1", "2"]
        draft_payload = events[2][1]
        assert draft_payload["draft"]["message_id"] == "msg_9"
        assert draft_payload["rev"] == 7
        delta_event = next(e for e in events if e[0] == "delta")
        assert delta_event[2] is None
        assert delta_event[1]["text"] == "内容"
        assert events[-1][1]["status"] == "completed"

    async def test_running_stream_reconnect_cursor_no_full_replay(self, entry_service):
        """携带 cursor 订阅只收到其后的条目，重连不整帧重算。"""
        service, store = entry_service
        manager = _FakeEntrySessionManager(status="running")
        service.session_manager = manager
        await store.append(
            SESSION_ID,
            [{"type": "user", "uuid": "a"}, {"type": "assistant", "uuid": "b"}, {"type": "tool_result", "uuid": "c"}],
        )
        manager.queue.put_nowait({"type": "result", "subtype": "success", "is_error": False})
        manager.queue.put_nowait({"type": "log_turn_complete", "session_id": SESSION_ID})
        manager.end_stream()

        events = [_collect(e) async for e in service.stream_entry_events(SESSION_ID, after_seq=1)]

        entry_events = [e for e in events if e[0] == "entry"]
        assert [e[2] for e in entry_events] == ["2"]

    async def test_result_does_not_push_status_before_cli_idle(self, entry_service):
        """result 只代表一轮结束：状态停在 running，CLI 报 idle 后的 runtime_status 才推终态，排在本轮条目之后。"""
        service, store = entry_service
        manager = _FakeEntrySessionManager(status="running")
        service.session_manager = manager
        await store.append(SESSION_ID, [{"type": "user", "uuid": "a"}])

        manager.queue.put_nowait({"type": "result", "subtype": "success", "is_error": False})
        manager.queue.put_nowait(
            {"type": "log_entry", "session_id": SESSION_ID, "entry": {"seq": 1, "type": "assistant", "uuid": "b"}}
        )
        manager.queue.put_nowait({"type": "log_turn_complete", "session_id": SESSION_ID})
        manager.queue.put_nowait(HEARTBEAT)
        manager.queue.put_nowait(HEARTBEAT)
        manager.queue.put_nowait(_CLI_IDLE_COMPLETED)
        manager.end_stream()

        events = [_collect(e) async for e in service.stream_entry_events(SESSION_ID)]

        names = [name for name, _, _ in events]
        assert names[-2:] == ["entry", "status"]
        assert [e[2] for e in events if e[0] == "entry"] == ["0", "1"]
        assert [e[1]["status"] for e in events if e[0] == "status"] == ["running", "completed"]

    async def test_pending_questions_replayed_on_subscribe(self, entry_service):
        service, _store = entry_service
        question = {"type": "ask_user_question", "question_id": "aq-1", "questions": [{"question": "选哪个?"}]}
        manager = _FakeEntrySessionManager(status="running", pending=[question])
        service.session_manager = manager
        manager.queue.put_nowait({"type": "result", "subtype": "success", "is_error": False})
        manager.queue.put_nowait({"type": "log_turn_complete", "session_id": SESSION_ID})
        manager.end_stream()

        events = [_collect(e) async for e in service.stream_entry_events(SESSION_ID)]

        question_events = [e for e in events if e[0] == "question"]
        assert len(question_events) == 1
        assert question_events[0][1]["question_id"] == "aq-1"

    async def test_reconnect_re_reads_fresh_config_and_clears_stale_context_usage(self, entry_service):
        """重连时按订阅后最新元数据补发 session_config 与 context_usage=None，防止多标签页残留旧状态。"""
        service, _store = entry_service
        manager = _FakeEntrySessionManager(status="idle")
        service.session_manager = manager
        stale_meta = make_session_meta(
            id=SESSION_ID,
            status="idle",
            credential_id=1,
            model="old-model",
            reasoning_effort="high",
        )
        fresh_meta = make_session_meta(
            id=SESSION_ID,
            status="idle",
            credential_id=2,
            model="new-model",
            reasoning_effort=None,
            context_usage=None,
        )
        service.meta_store = _FakeMetaStore(fresh_meta)
        manager.end_stream()

        events = [_collect(e) async for e in service.stream_entry_events(SESSION_ID, meta=stale_meta)]

        cfg_event = next(data for name, data, _ in events if name == "session_config")
        assert cfg_event["credential_id"] == 2
        assert cfg_event["model"] == "new-model"
        assert cfg_event["reasoning_effort"] is None
        usage_event = next(data for name, data, _ in events if name == "context_usage")
        assert usage_event["context_usage"] is None


class TestListSessionEntries:
    async def test_response_shape_with_draft(self, entry_service):
        service, store = entry_service
        draft_state = {"draft": {"message_id": "m", "content": [], "rev": 3}, "rev": 3}
        service.session_manager = _FakeEntrySessionManager(status="running", draft_state=draft_state)
        await store.append(SESSION_ID, [{"type": "user", "uuid": "a"}])

        result = await service.list_session_entries(SESSION_ID)

        assert result["session_id"] == SESSION_ID
        assert result["status"] == "running"
        assert [e["seq"] for e in result["entries"]] == [0]
        assert result["draft"]["message_id"] == "m"
        assert result["draft_rev"] == 3

    async def test_non_running_has_no_draft(self, entry_service):
        service, _store = entry_service
        service.session_manager = _FakeEntrySessionManager(status="idle")
        result = await service.list_session_entries(SESSION_ID, after_seq=-1)
        assert result["draft"] is None
        assert result["entries"] == []


_FAKE_USER = CurrentUserInfo(id="default", sub="testuser", role="admin")
PROJECT = "demo"
PREFIX = f"/api/v1/projects/{PROJECT}/assistant"


class _CursorCapturingService:
    """记录 stream_entry_events 收到的 after_seq，验证路由层游标优先级。"""

    def __init__(self):
        self.captured_after = None
        self.meta = make_session_meta(id=SESSION_ID, status="idle", project_name=PROJECT)

    async def get_session(self, session_id):
        return self.meta if session_id == SESSION_ID else None

    async def stream_entry_events(self, session_id, *, meta=None, request=None, after_seq=-1):
        self.captured_after = after_seq
        yield ServerSentEvent(event="status", data={"status": "idle"})

    async def list_session_entries(self, session_id, *, meta=None, after_seq=-1):
        self.captured_after = after_seq
        return {"session_id": session_id, "status": "idle", "entries": [], "draft": None, "draft_rev": 0}


def _build_client(monkeypatch, fake_service) -> TestClient:
    monkeypatch.setattr(assistant, "get_assistant_service", lambda: fake_service)
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: _FAKE_USER
    app.dependency_overrides[get_translator] = lambda: make_translator()
    app.include_router(
        assistant.router, prefix="/api/v1/projects/{project_name}/assistant", dependencies=AUTH_DEPENDENCIES
    )
    return TestClient(app)


class TestEntryStreamRouter:
    def test_last_event_id_takes_precedence_over_after(self, monkeypatch):
        fake = _CursorCapturingService()
        with _build_client(monkeypatch, fake) as client:
            resp = client.get(
                f"{PREFIX}/sessions/{SESSION_ID}/entries/stream?after=2",
                headers={"Last-Event-ID": "5"},
            )
        assert resp.status_code == 200
        assert fake.captured_after == 5

    def test_after_query_used_without_last_event_id(self, monkeypatch):
        fake = _CursorCapturingService()
        with _build_client(monkeypatch, fake) as client:
            resp = client.get(f"{PREFIX}/sessions/{SESSION_ID}/entries/stream?after=3")
        assert resp.status_code == 200
        assert fake.captured_after == 3

    def test_invalid_last_event_id_falls_back_to_after(self, monkeypatch):
        fake = _CursorCapturingService()
        with _build_client(monkeypatch, fake) as client:
            client.get(
                f"{PREFIX}/sessions/{SESSION_ID}/entries/stream?after=4",
                headers={"Last-Event-ID": "not-a-number"},
            )
        assert fake.captured_after == 4

    def test_entries_rest_endpoint(self, monkeypatch):
        fake = _CursorCapturingService()
        with _build_client(monkeypatch, fake) as client:
            resp = client.get(f"{PREFIX}/sessions/{SESSION_ID}/entries?after=7")
        assert resp.status_code == 200
        assert resp.json()["session_id"] == SESSION_ID
        assert fake.captured_after == 7

    def test_entries_404_for_unknown_session(self, monkeypatch):
        fake = _CursorCapturingService()
        with _build_client(monkeypatch, fake) as client:
            resp = client.get(f"{PREFIX}/sessions/unknown/entries")
        assert resp.status_code == 404


async def test_shutdown_ends_blocked_history_and_late_session_stream(entry_service, monkeypatch):
    service, _ = entry_service
    reading = asyncio.Event()

    async def read_history(*args, **kwargs):
        reading.set()
        await asyncio.Future()

    monkeypatch.setattr(service.event_log, "list_entries", read_history)
    async with asyncio.timeout(3):
        async with contextlib.aclosing(service.stream_entry_events(SESSION_ID)) as stream:
            pending = asyncio.create_task(anext(stream, None))
            try:
                await reading.wait()
                service.session_manager.stop_streams()
                assert await pending is None
            finally:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
        assert [event async for event in service.stream_entry_events(SESSION_ID)] == []


async def test_shutdown_stops_session_replay_at_current_entry(entry_service):
    service, store = entry_service
    await store.append(SESSION_ID, [{"type": "user", "uuid": "a"}, {"type": "assistant", "uuid": "b"}])
    async with contextlib.aclosing(service.stream_entry_events(SESSION_ID)) as stream:
        assert (await anext(stream)).event == "entry"
        service.session_manager.stop_streams()
        assert await anext(stream, None) is None


async def test_opening_session_stream_schedules_wakeup_reconcile_in_background(entry_service):
    """会话恢复（打开 entry 流）在订阅就绪后后台对账终态唤醒，不在流内 await 会话锁。"""
    service, store = entry_service
    scheduled: list[str] = []

    class _RecordingCoordinator:
        def schedule_session_reconcile(self, session_id: str) -> None:
            scheduled.append(session_id)

    service.wakeup_coordinator = _RecordingCoordinator()
    await store.append(SESSION_ID, [{"type": "user", "uuid": "a"}])
    async with contextlib.aclosing(service.stream_entry_events(SESSION_ID)) as stream:
        assert (await anext(stream)).event == "entry"
        service.session_manager.stop_streams()

    assert scheduled == [SESSION_ID]
