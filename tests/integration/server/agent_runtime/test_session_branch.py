"""分支会话服务集成测试：基于 session_event_log 的前缀拷贝、锚点校验、原会话 superseded 与回退。"""

from uuid import uuid4

import pytest

from server.agent_runtime.event_log import EventLogService, EventLogStore, SdkMessageNormalizer
from server.agent_runtime.session_branch import BranchAnchorError, SessionBranchError, SessionBranchService
from server.agent_runtime.session_store import SessionMetaStore

PROJECT_NAME = "demo"


async def _seed_session(
    meta_store: SessionMetaStore, log_store: EventLogStore, *, thread: bool = True, parent_uuid: str = "asst-1"
) -> tuple[str, str, str]:
    sid = str(uuid4())
    u1, u2 = "user-first", "user-second"
    await meta_store.create(
        PROJECT_NAME,
        sid,
        title="第一轮讨论",
        agent_id=1,
        engine_thread_id="native-parent" if thread else None,
        model="claude-sonnet-4-6",
        permission_mode="full-access",
    )
    await log_store.append(
        sid,
        [
            {"type": "user", "uuid": u1, "content": [{"type": "text", "text": "第一问"}]},
            {"type": "assistant", "uuid": parent_uuid, "content": [{"type": "text", "text": "第一答"}]},
            {"type": "user", "uuid": u2, "content": [{"type": "text", "text": "第二问"}]},
            {"type": "assistant", "uuid": "asst-2", "content": [{"type": "text", "text": "第二答"}]},
        ],
    )
    await log_store.record_user_message_link(sid, u2, "native-second")
    return sid, u1, u2


@pytest.fixture
async def seeded_branch(db_factory):
    meta_store = SessionMetaStore(session_factory=db_factory)
    log_store = EventLogStore(session_factory=db_factory)
    event_log = EventLogService(log_store)
    branch_service = SessionBranchService(meta_store=meta_store, event_log=event_log)

    sid, u1, u2 = await _seed_session(meta_store, log_store)
    return meta_store, event_log, branch_service, sid, u1, u2


async def test_rewrite_rejects_typed_and_nested_entries(seeded_branch):
    _, event_log, branch_service, sid, first, _ = seeded_branch
    entries = [
        {"type": "user", "subtype": "question_answer", "uuid": "u-ans-tr0"},
        {"type": "system", "subtype": "interrupted", "uuid": "i1"},
        {"type": "user", "uuid": "sub-u1", "parent_tool_use_id": "tu-agent"},
    ]
    await event_log.store.append(sid, entries)
    await branch_service.validate_rewrite_anchor(sid, first)
    for entry in entries:
        with pytest.raises(BranchAnchorError, match=entry["uuid"]):
            await branch_service.validate_rewrite_anchor(sid, entry["uuid"])


@pytest.mark.asyncio
async def test_branch_copies_prefix_and_marks_parent_superseded(seeded_branch) -> None:
    meta_store, event_log, branch_service, sid, _u1, u2 = seeded_branch
    branched = await branch_service.branch(sid, u2)

    assert branched.session_id != sid
    assert branched.resumable is True
    assert branched.fork_anchor_uuid == "asst-1"
    assert branched.fork_from_thread_id == "native-parent"

    child_meta = await meta_store.get(branched.session_id)
    assert child_meta is not None
    assert child_meta.agent_id == 1
    assert child_meta.model == "claude-sonnet-4-6"
    assert child_meta.permission_mode == "full-access"

    parent_after = await meta_store.get(sid)
    assert parent_after is not None
    assert parent_after.superseded_by == branched.session_id

    child_entries = await event_log.list_entries(branched.session_id)
    assert [e["uuid"] for e in child_entries] == ["user-first", "asst-1"]


@pytest.mark.asyncio
async def test_branch_before_first_user_creates_empty_prefix(seeded_branch) -> None:
    _meta_store, event_log, branch_service, sid, u1, _u2 = seeded_branch
    branched = await branch_service.branch(sid, u1)
    assert branched.resumable is False
    assert await event_log.list_entries(branched.session_id) == []


@pytest.mark.asyncio
async def test_branch_refuses_non_user_or_archived_or_superseded(seeded_branch) -> None:
    meta_store, event_log, branch_service, sid, _u1, u2 = seeded_branch
    with pytest.raises(BranchAnchorError):
        await branch_service.branch(sid, "asst-1")

    archived_id = str(uuid4())
    await meta_store.create(PROJECT_NAME, archived_id, engine_kind="legacy_sdk", archived_readonly=True)
    await event_log.store.append(
        archived_id, [{"type": "user", "uuid": "u-arch", "content": [{"type": "text", "text": "x"}]}]
    )
    with pytest.raises(SessionBranchError, match="archived"):
        await branch_service.branch(archived_id, "u-arch")

    branched = await branch_service.branch(sid, u2)
    with pytest.raises(SessionBranchError, match="superseded"):
        await branch_service.branch(sid, u2)

    await branch_service.discard(sid, branched.session_id)
    restored = await meta_store.get(sid)
    assert restored is not None
    assert restored.superseded_by is None
    assert await meta_store.get(branched.session_id) is None
    assert await event_log.list_entries(branched.session_id) == []


@pytest.mark.parametrize(("thread", "parent_uuid"), [(False, "asst-1"), (True, "entry-generated")])
async def test_missing_native_thread_or_anchor_needs_handoff(db_factory, thread, parent_uuid):
    meta = SessionMetaStore(session_factory=db_factory)
    log = EventLogStore(session_factory=db_factory)
    sid, _, anchor = await _seed_session(meta, log, thread=thread, parent_uuid=parent_uuid)
    child = await SessionBranchService(meta_store=meta, event_log=EventLogService(log)).branch(sid, anchor)
    assert not child.resumable
    assert child.fork_from_thread_id is None
    assert [e["uuid"] for e in await EventLogService(log).list_entries(child.session_id)] == ["user-first", parent_uuid]


@pytest.mark.parametrize("legacy", [False, True])
async def test_rewrite_uses_parent_tool_result_frame_without_subagent_or_status_ids(db_factory, legacy):
    meta = SessionMetaStore(session_factory=db_factory)
    log = EventLogStore(session_factory=db_factory)
    native = str(uuid4())
    sid = str(uuid4())
    await meta.create("demo", sid, engine_thread_id="parent")
    normalizer = SdkMessageNormalizer()
    results = normalizer.normalize(
        {"type": "user", "uuid": native, "content": [{"type": "tool_result", "tool_use_id": "tool", "content": "ok"}]}
    )
    if legacy:
        for entry in results:
            entry.pop("native_message_uuid")
    await log.append(
        sid,
        [
            {"type": "assistant", "uuid": "tool-call"},
            *results,
            *normalizer.normalize(
                {
                    "type": "user",
                    "uuid": str(uuid4()),
                    "content": "[Request interrupted by user]",
                    "parent_tool_use_id": "child",
                }
            ),
            {"type": "assistant", "uuid": "child-reply", "parent_tool_use_id": "child"},
            {"type": "system", "subtype": "task_progress", "uuid": "progress"},
            {"type": "user", "uuid": "rewrite"},
        ],
    )
    branch = await SessionBranchService(meta_store=meta, event_log=EventLogService(log)).branch(sid, "rewrite")
    assert branch.fork_anchor_uuid == native


async def test_consecutive_user_messages_use_preceding_native_binding(db_factory):
    meta = SessionMetaStore(session_factory=db_factory)
    log = EventLogStore(session_factory=db_factory)
    sid = str(uuid4())
    await meta.create("demo", sid, engine_thread_id="parent")
    await log.append(sid, [{"type": "user", "uuid": "first"}, {"type": "user", "uuid": "rewrite"}])
    await log.record_user_message_link(sid, "first", "native-first")
    await log.record_user_message_link(sid, "rewrite", "native-rewrite")
    branch = await SessionBranchService(meta_store=meta, event_log=EventLogService(log)).branch(sid, "rewrite")
    assert branch.fork_anchor_uuid == "native-first"
