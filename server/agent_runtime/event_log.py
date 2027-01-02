"""会话事件日志 — UI 时间线唯一读源。

条目在写入点定型：SDK 消息流在入日志一处完成规范化（tool_result 定型为独立
条目、subagent 消息带 parent_tool_use_id 标记、stream_event 不进日志），
渲染端与读取端不做语义嗅探、不做去重。日志是 SDK transcript 的物化视图：
仅有 transcript 的旧会话首次访问时重放重建（懒生成）。
"""

import asyncio
import random
import re
from collections.abc import AsyncGenerator
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete as sa_delete
from sqlalchemy import exists, func, select, update
from sqlalchemy import insert as sa_insert
from sqlalchemy.exc import IntegrityError

from lib.agent.event_log_normalizer import (
    ENTRY_SUBTYPE_COMPACT_SUMMARY,
    ENTRY_SUBTYPE_INTERRUPT,
    ENTRY_SUBTYPE_QUESTION_ANSWER,
    ENTRY_TYPE_ASSISTANT,
    ENTRY_TYPE_SYSTEM,
    ENTRY_TYPE_TOOL_RESULT,
    ENTRY_TYPE_USER,
    SYSTEM_SUBTYPE_SKILL_INVOCATION,
    EventLogNormalizer,
    copy_parent,
    extract_parent,
)
from lib.agent.event_log_normalizer import ENTRY_SUBTYPE_TASK_NOTIFICATION as ENTRY_SUBTYPE_TASK_NOTIFICATION
from lib.agent.event_log_normalizer import REPLAYED_USER_ECHO_KEY as REPLAYED_USER_ECHO_KEY
from lib.agent.event_log_normalizer import build_interrupt_entry as build_interrupt_entry
from lib.agent.event_log_normalizer import is_interrupt_entry as is_interrupt_entry
from lib.agent.turn_schema import normalize_content
from lib.db import safe_session_factory
from lib.db.base import DEFAULT_USER_ID, utc_now
from lib.db.models.session import AgentSession
from lib.db.models.session_event import AgentSessionEventLogEntry
from lib.db.models.session_message_link import AgentSessionUserMessageLink
from server.agent_runtime.failure_observation import build_turn_failure_observation
from server.agent_runtime.message_serialization import utc_now_iso
from server.agent_runtime.result_status import result_indicates_error

_RETRACTED = "retracted"
ENTRY_SUBTYPE_AGENT_TURN_FAILURE = "agent_turn_failure"
ENTRY_SUBTYPE_SUBAGENT_OUTCOME = "subagent_outcome"
_MAX_APPEND_RETRY = 16
_APPEND_BACKOFF_CAP_S = 0.05
_STREAM_BATCH_SIZE = 200
_BULK_INSERT_CHUNK_SIZE = 500

_PG_UNIQUE_VIOLATION_SQLSTATE = "23505"

_SQLITE_UNIQUE_ERRORNAMES = {"SQLITE_CONSTRAINT_UNIQUE", "SQLITE_CONSTRAINT_PRIMARYKEY"}

REPLAYED_USER_ECHO_ENTRY_UUID_KEY = "_replayed_user_echo_entry_uuid"


def build_user_entry(
    content_blocks: list[dict[str, Any]],
    *,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """构造用户消息的权威条目：身份在发送时分配，消息被 Agent 接纳时写入日志。"""
    return {
        "type": ENTRY_TYPE_USER,
        "content": normalize_content(content_blocks),
        "uuid": f"user-{uuid4().hex}",
        "timestamp": timestamp or utc_now_iso(),
    }


def _build_turn_failure_entry(
    *,
    assistant_message: dict[str, Any] | None,
    result_message: dict[str, Any] | None,
    project_name: str | None,
    session_id: str | None,
) -> dict[str, Any]:
    source = assistant_message if assistant_message is not None else (result_message or {})
    entry: dict[str, Any] = {
        "type": ENTRY_TYPE_SYSTEM,
        "subtype": ENTRY_SUBTYPE_AGENT_TURN_FAILURE,
        "failure": build_turn_failure_observation(
            assistant_message=assistant_message,
            result_message=result_message,
            project_name=project_name,
            session_id=session_id,
        ),
        "uuid": source.get("uuid") or f"failure-{uuid4().hex}",
        "timestamp": source.get("timestamp") or utc_now_iso(),
    }
    copy_parent(source, entry)
    return entry


def build_failure_entry(observation: dict[str, Any]) -> dict[str, Any]:
    """把已脱敏的故障观测定型为系统事件。"""
    timestamp = observation.get("timestamp")
    return {
        "type": ENTRY_TYPE_SYSTEM,
        "subtype": ENTRY_SUBTYPE_AGENT_TURN_FAILURE,
        "failure": observation,
        "uuid": f"failure-{uuid4().hex}",
        "timestamp": timestamp if isinstance(timestamp, str) and timestamp else utc_now_iso(),
    }


class SdkMessageNormalizer(EventLogNormalizer):
    """Add live failure observations and native message links to normalized entries."""

    def __init__(self) -> None:
        super().__init__()
        self._pending_turn_failures: dict[str | None, dict[str, Any]] = {}

    def flush_pending_failures(
        self,
        *,
        project_name: str | None = None,
        session_id: str | None = None,
    ) -> list[dict[str, Any]]:
        if not self._pending_turn_failures:
            return []
        pending = list(self._pending_turn_failures.values())
        self._pending_turn_failures.clear()
        return [
            _build_turn_failure_entry(
                assistant_message=assistant,
                result_message={},
                project_name=project_name,
                session_id=session_id,
            )
            for assistant in pending
        ]

    def normalize(
        self,
        message: Any,
        *,
        project_name: str | None = None,
        session_id: str | None = None,
    ) -> list[dict[str, Any]]:
        if not isinstance(message, dict):
            return []
        msg_type = message.get("type")

        if msg_type == "assistant" and message.get("error") is not None:
            self._pending_turn_failures[extract_parent(message)] = dict(message)
            return []

        if msg_type == "result":
            parent = extract_parent(message)
            assistant = self._pending_turn_failures.pop(parent, None)
            if str(message.get("session_status") or "") == "interrupted":
                return []
            if assistant is not None or result_indicates_error(message):
                return [
                    _build_turn_failure_entry(
                        assistant_message=assistant,
                        result_message=message,
                        project_name=project_name,
                        session_id=session_id,
                    )
                ]
            return []

        entries = super().normalize(message)
        if msg_type == "user" and (native_uuid := message.get("uuid")):
            for entry in entries:
                entry["native_message_uuid"] = native_uuid
        return entries


def _first_driver_attr(exc: IntegrityError, *attr_names: str) -> Any:
    """沿 ``exc.orig`` 的 ``__cause__``/``__context__`` 链查找首个非 None 的驱动侧属性值。

    SQLAlchemy 的 asyncpg 适配把原始驱动异常挂在翻译后异常的 cause 上，
    唯一约束判定与 client_key 冲突判定都需要沿此链探测驱动暴露的属性。
    优先取显式 ``__cause__``（``raise ... from ...``）；驱动或中间层改为隐式
    包装（裸 ``raise``）时回退 ``__context__``。按 ``id()`` 记录已访问异常，
    防御性异常链本身出现环（正常传播不会产生，但不排除病态构造）导致死循环。
    """
    err: BaseException | None = exc.orig
    seen: set[int] = set()
    while err is not None and id(err) not in seen:
        seen.add(id(err))
        for name in attr_names:
            value = getattr(err, name, None)
            if value is not None:
                return value
        err = err.__cause__ or err.__context__
    return None


def _is_unique_violation(exc: IntegrityError) -> bool:
    """判定唯一约束冲突：错误码优先（PostgreSQL SQLSTATE / SQLite errorname），
    文案子串仅作兜底。

    PostgreSQL 错误文案随服务端 lc_messages 本地化，非英文环境下不含
    "duplicate key" 字样，子串匹配会把可重试的竞态误判为真实错误。
    """
    sqlstate = _first_driver_attr(exc, "sqlstate", "pgcode")
    if sqlstate is not None:
        return str(sqlstate) == _PG_UNIQUE_VIOLATION_SQLSTATE
    errorname = _first_driver_attr(exc, "sqlite_errorname")
    if errorname is not None:
        return errorname in _SQLITE_UNIQUE_ERRORNAMES
    msg = str(exc.orig) if exc.orig else str(exc)
    return "UNIQUE" in msg or "duplicate key" in msg


def _is_client_key_violation(exc: IntegrityError) -> bool:
    """判定冲突是否落在 client_key 唯一索引：约束名优先（不随 locale 翻译），
    驱动未暴露约束名时回退错误文本——两个后端的文案都会带索引/列名。

    ``exc.orig`` 为 None 时的兜底不能直接用 ``str(exc)`` 全文匹配：
    SQLAlchemy 的 ``StatementError`` 文本里带 ``[SQL: INSERT INTO ...
    client_key ...]``，INSERT 语句本身的列名就含 "client_key"，会让任何
    （包括与 client_key 无关的 seq 主键竞争）异常都误判为 client_key 冲突，
    需先剥离 ``[SQL: ...]`` 之后的部分再匹配。
    """
    constraint = _first_driver_attr(exc, "constraint_name")
    if constraint:
        return "client_key" in str(constraint)
    msg = str(exc.orig) if exc.orig else str(exc).split("[SQL:", 1)[0]
    return "client_key" in msg


class EventLogStore:
    """事件日志 DB 访问：seq 单调分配（append-only）+ 幂等键查重。"""

    def __init__(self, *, session_factory=None, user_id: str = DEFAULT_USER_ID):
        self._session_factory = session_factory or safe_session_factory
        self._user_id = user_id

    async def append(
        self,
        session_id: str,
        entries: list[dict[str, Any]],
        *,
        client_key: str | None = None,
    ) -> list[dict[str, Any]]:
        """追加条目并返回带 seq 的权威条目列表。

        seq 分配采用 max+1 + 主键冲突重试（与 DbSessionStore.append 同模式）；
        ``client_key`` 只对单条 user 条目有意义，唯一索引兜底并发重试。
        """
        if not entries:
            return []
        for attempt in range(_MAX_APPEND_RETRY):
            try:
                return await self._append_once(session_id, entries, client_key)
            except IntegrityError as exc:
                unique_violation = _is_unique_violation(exc)
                if unique_violation and client_key is not None and _is_client_key_violation(exc):
                    existing = await self.find_by_client_key(session_id, client_key)
                    if existing is not None:
                        return [existing]
                    raise
                if not unique_violation or attempt == _MAX_APPEND_RETRY - 1:
                    raise
                delay = random.uniform(0, min(_APPEND_BACKOFF_CAP_S, 0.001 * (2**attempt)))
                await asyncio.sleep(delay)
        raise RuntimeError("unreachable")  # pragma: no cover

    async def _append_once(
        self,
        session_id: str,
        entries: list[dict[str, Any]],
        client_key: str | None,
    ) -> list[dict[str, Any]]:
        now_dt = utc_now()
        async with self._session_factory() as session:
            seq_start_row = await session.execute(
                select(func.coalesce(func.max(AgentSessionEventLogEntry.seq), -1) + 1).where(
                    AgentSessionEventLogEntry.session_id == session_id,
                )
            )
            seq_start = int(seq_start_row.scalar_one())
            enriched: list[dict[str, Any]] = []
            for i, entry in enumerate(entries):
                seq = seq_start + i
                session.add(
                    AgentSessionEventLogEntry(
                        session_id=session_id,
                        seq=seq,
                        entry_type=str(entry.get("type") or ""),
                        payload=entry,
                        client_key=client_key if len(entries) == 1 else None,
                        user_id=self._user_id,
                        created_at=now_dt,
                        updated_at=now_dt,
                    )
                )
                enriched.append({"seq": seq, **entry})
            await session.commit()
        return enriched

    async def append_user_entry(
        self,
        session_id: str,
        entry: dict[str, Any],
        *,
        client_key: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """幂等追加用户条目：同一幂等键重试返回既有条目，不产生重复。

        Returns:
            (权威条目, 是否新写入)
        """
        if client_key:
            existing = await self.find_by_client_key(session_id, client_key)
            if existing is not None:
                return existing, False
        appended = await self.append(session_id, [entry], client_key=client_key)
        authoritative = appended[0]
        created = authoritative.get("uuid") == entry.get("uuid")
        return authoritative, created

    async def retract_unsent_entry(self, session_id: str, seq: int) -> None:
        async with self._session_factory() as session:
            await session.execute(
                update(AgentSessionEventLogEntry)
                .where(
                    AgentSessionEventLogEntry.session_id == session_id,
                    AgentSessionEventLogEntry.seq == seq,
                    AgentSessionEventLogEntry.entry_type == ENTRY_TYPE_USER,
                )
                .values(entry_type=_RETRACTED, payload={}, client_key=None)
            )
            await session.commit()

    async def find_by_client_key(self, session_id: str, client_key: str) -> dict[str, Any] | None:
        async with self._session_factory() as session:
            result = await session.execute(
                select(AgentSessionEventLogEntry.seq, AgentSessionEventLogEntry.payload).where(
                    AgentSessionEventLogEntry.session_id == session_id,
                    AgentSessionEventLogEntry.client_key == client_key,
                )
            )
            row = result.first()
        if row is None:
            return None
        return {"seq": int(row.seq), **row.payload}

    async def find_new_session_by_client_key(
        self, client_key: str, *, project_name: str
    ) -> tuple[str, dict[str, Any]] | None:
        """只重放同项目仍存在的会话首条消息，排除孤立日志和后续消息的幂等键。"""
        stmt = (
            select(
                AgentSessionEventLogEntry.session_id,
                AgentSessionEventLogEntry.seq,
                AgentSessionEventLogEntry.payload,
            )
            .join(AgentSession, AgentSession.sdk_session_id == AgentSessionEventLogEntry.session_id)
            .where(
                AgentSession.project_name == project_name,
                AgentSessionEventLogEntry.client_key == client_key,
                AgentSessionEventLogEntry.seq == 0,
            )
            .order_by(AgentSessionEventLogEntry.created_at)
            .limit(1)
        )
        async with self._session_factory() as session:
            result = await session.execute(stmt)
            row = result.first()
        if row is None:
            return None
        return str(row.session_id), {"seq": int(row.seq), **row.payload}

    async def list_after(self, session_id: str, after_seq: int = -1) -> list[dict[str, Any]]:
        async with self._session_factory() as session:
            result = await session.execute(
                select(AgentSessionEventLogEntry.seq, AgentSessionEventLogEntry.payload)
                .where(
                    AgentSessionEventLogEntry.session_id == session_id,
                    AgentSessionEventLogEntry.seq > after_seq,
                    AgentSessionEventLogEntry.entry_type != _RETRACTED,
                )
                .order_by(AgentSessionEventLogEntry.seq)
            )
            rows = result.all()
        return [{"seq": int(row.seq), **row.payload} for row in rows]

    async def iter_after_batches(
        self,
        session_id: str,
        after_seq: int = -1,
        *,
        batch_size: int = _STREAM_BATCH_SIZE,
    ) -> AsyncGenerator[list[dict[str, Any]]]:
        """Cursor-chunked replay batches so SSE streaming holds O(batch_size) entries in memory."""
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        cursor = after_seq
        while True:
            async with self._session_factory() as session:
                result = await session.execute(
                    select(AgentSessionEventLogEntry.seq, AgentSessionEventLogEntry.payload)
                    .where(
                        AgentSessionEventLogEntry.session_id == session_id,
                        AgentSessionEventLogEntry.seq > cursor,
                        AgentSessionEventLogEntry.entry_type != _RETRACTED,
                    )
                    .order_by(AgentSessionEventLogEntry.seq)
                    .limit(batch_size)
                )
                rows = result.all()
            if not rows:
                break
            batch = [{"seq": int(row.seq), **row.payload} for row in rows]
            cursor = batch[-1]["seq"]
            yield batch
            if len(rows) < batch_size:
                break

    async def iter_after(
        self,
        session_id: str,
        after_seq: int = -1,
        *,
        batch_size: int = _STREAM_BATCH_SIZE,
    ) -> AsyncGenerator[dict[str, Any]]:
        """Stream event-log entries after ``after_seq`` in cursor-bounded batches."""
        async for batch in self.iter_after_batches(session_id, after_seq, batch_size=batch_size):
            for entry in batch:
                yield entry

    async def record_user_message_link(
        self,
        session_id: str,
        user_entry_uuid: str,
        sdk_entry_uuid: str,
    ) -> None:
        """记录用户消息条目 ↔ SDK transcript entry 的身份映射（幂等）。

        同一条目重复记录（回放副本被二次处理）不产生第二行，也不改写既有映射：
        transcript entry 身份一旦确定就不再变化，首次写入即权威。
        """
        now_dt = utc_now()
        try:
            async with self._session_factory() as session:
                session.add(
                    AgentSessionUserMessageLink(
                        session_id=session_id,
                        user_entry_uuid=user_entry_uuid,
                        sdk_entry_uuid=sdk_entry_uuid,
                        user_id=self._user_id,
                        created_at=now_dt,
                        updated_at=now_dt,
                    )
                )
                await session.commit()
        except IntegrityError as exc:
            if not _is_unique_violation(exc):
                raise

    async def find_user_message_link(self, session_id: str, user_entry_uuid: str) -> str | None:
        """按事件日志用户条目 uuid 查回 SDK transcript entry uuid；无映射返回 None。"""
        async with self._session_factory() as session:
            result = await session.execute(
                select(AgentSessionUserMessageLink.sdk_entry_uuid).where(
                    AgentSessionUserMessageLink.session_id == session_id,
                    AgentSessionUserMessageLink.user_entry_uuid == user_entry_uuid,
                )
            )
            row = result.first()
        return str(row.sdk_entry_uuid) if row is not None else None

    async def delete_session(self, session_id: str) -> None:
        async with self._session_factory() as session:
            await session.execute(
                sa_delete(AgentSessionEventLogEntry).where(AgentSessionEventLogEntry.session_id == session_id)
            )
            await session.execute(
                sa_delete(AgentSessionUserMessageLink).where(AgentSessionUserMessageLink.session_id == session_id)
            )
            await session.commit()

    async def has_entries(self, session_id: str) -> bool:
        async with self._session_factory() as session:
            result = await session.execute(
                select(
                    exists().where(
                        AgentSessionEventLogEntry.session_id == session_id,
                        AgentSessionEventLogEntry.entry_type != _RETRACTED,
                    )
                )
            )
            return bool(result.scalar())

    async def last_entry(self, session_id: str) -> dict[str, Any] | None:
        """尾条条目（interrupt 相邻去重的写入点检查用）。"""
        async with self._session_factory() as session:
            result = await session.execute(
                select(AgentSessionEventLogEntry.seq, AgentSessionEventLogEntry.payload)
                .where(
                    AgentSessionEventLogEntry.session_id == session_id,
                    AgentSessionEventLogEntry.entry_type != _RETRACTED,
                )
                .order_by(AgentSessionEventLogEntry.seq.desc())
                .limit(1)
            )
            row = result.first()
        if row is None:
            return None
        return {"seq": int(row.seq), **row.payload}

    async def copy_prefix_before_anchor(
        self,
        origin_session_id: str,
        new_session_id: str,
        anchor_entry_uuid: str,
        *,
        native: bool = True,
    ) -> int:
        """Clone event-log entries strictly before ``anchor_entry_uuid`` into ``new_session_id``."""
        now_dt = utc_now()
        async with self._session_factory() as session:
            result = await session.execute(
                select(
                    AgentSessionEventLogEntry.seq,
                    AgentSessionEventLogEntry.entry_type,
                    AgentSessionEventLogEntry.payload,
                )
                .where(
                    AgentSessionEventLogEntry.session_id == origin_session_id,
                    AgentSessionEventLogEntry.entry_type != _RETRACTED,
                )
                .order_by(AgentSessionEventLogEntry.seq)
            )
            rows = result.all()
            prefix_rows: list[tuple[str, dict[str, Any]]] = []
            anchor_found = False
            for row in rows:
                raw_payload = row.payload or {}
                if raw_payload.get("uuid") == anchor_entry_uuid:
                    anchor_found = True
                    break
                payload = raw_payload if native else {**raw_payload, "handoff_history": True}
                prefix_rows.append((str(row.entry_type or ""), payload))
            if not anchor_found:
                return -1

            copied_uuids: set[str] = set()
            entry_values: list[dict[str, Any]] = []
            for seq, (entry_type, payload) in enumerate(prefix_rows):
                entry_uuid = payload.get("uuid")
                if isinstance(entry_uuid, str) and entry_uuid:
                    copied_uuids.add(entry_uuid)
                entry_values.append(
                    {
                        "session_id": new_session_id,
                        "seq": seq,
                        "entry_type": entry_type,
                        "payload": payload,
                        "client_key": None,
                        "user_id": self._user_id,
                        "created_at": now_dt,
                        "updated_at": now_dt,
                    }
                )
            for start in range(0, len(entry_values), _BULK_INSERT_CHUNK_SIZE):
                await session.execute(
                    sa_insert(AgentSessionEventLogEntry),
                    entry_values[start : start + _BULK_INSERT_CHUNK_SIZE],
                )

            if native and copied_uuids:
                links_res = await session.execute(
                    select(
                        AgentSessionUserMessageLink.user_entry_uuid,
                        AgentSessionUserMessageLink.sdk_entry_uuid,
                    ).where(AgentSessionUserMessageLink.session_id == origin_session_id)
                )
                link_values = [
                    {
                        "session_id": new_session_id,
                        "user_entry_uuid": str(link_row.user_entry_uuid),
                        "sdk_entry_uuid": str(link_row.sdk_entry_uuid),
                        "user_id": self._user_id,
                        "created_at": now_dt,
                        "updated_at": now_dt,
                    }
                    for link_row in links_res.all()
                    if str(link_row.user_entry_uuid) in copied_uuids
                ]
                for start in range(0, len(link_values), _BULK_INSERT_CHUNK_SIZE):
                    await session.execute(
                        sa_insert(AgentSessionUserMessageLink),
                        link_values[start : start + _BULK_INSERT_CHUNK_SIZE],
                    )

            await session.commit()
        return len(prefix_rows)


class EventLogService:
    """事件日志读取入口：``agent_session_event_log`` 为唯一权威时间线读源。"""

    def __init__(self, store: EventLogStore) -> None:
        self._store = store

    @property
    def store(self) -> EventLogStore:
        return self._store

    async def list_entries(
        self,
        session_id: str,
        *,
        after_seq: int = -1,
    ) -> list[dict[str, Any]]:
        return await self._store.list_after(session_id, after_seq)

    async def iter_entry_batches(
        self,
        session_id: str,
        *,
        after_seq: int = -1,
        batch_size: int = _STREAM_BATCH_SIZE,
    ) -> AsyncGenerator[list[dict[str, Any]]]:
        async for batch in self._store.iter_after_batches(session_id, after_seq, batch_size=batch_size):
            yield batch

    async def iter_entries(
        self,
        session_id: str,
        *,
        after_seq: int = -1,
        batch_size: int = _STREAM_BATCH_SIZE,
    ) -> AsyncGenerator[dict[str, Any]]:
        async for entry in self._store.iter_after(session_id, after_seq, batch_size=batch_size):
            yield entry

    async def resolve_prefix_anchor(self, session_id: str, prefix: list[dict[str, Any]]) -> str | None:
        """Return the last top-level transcript message represented by the selected prefix."""
        for entry in reversed(prefix):
            if entry.get("parent_tool_use_id"):
                continue
            if entry.get("handoff_history"):
                return None
            if native_uuid := entry.get("native_message_uuid"):
                return native_uuid
            entry_uuid = entry.get("uuid")
            if entry.get("subtype") == ENTRY_SUBTYPE_AGENT_TURN_FAILURE:
                failed_assistant = entry.get("failure", {}).get("raw", {}).get("assistant_message")
                if isinstance(failed_assistant, dict):
                    return failed_assistant.get("uuid")
            if entry["type"] == ENTRY_TYPE_ASSISTANT:
                return entry_uuid if entry_uuid and not entry_uuid.startswith("entry-") else None
            if entry["type"] == ENTRY_TYPE_USER and not entry.get("subtype") and entry_uuid:
                return await self.resolve_user_message_anchor(session_id, entry_uuid)
            if entry["type"] == ENTRY_TYPE_TOOL_RESULT or entry.get("subtype") in {
                ENTRY_SUBTYPE_QUESTION_ANSWER,
                ENTRY_SUBTYPE_COMPACT_SUMMARY,
                SYSTEM_SUBTYPE_SKILL_INVOCATION,
                ENTRY_SUBTYPE_INTERRUPT,
            }:
                native_uuid = re.sub(r"-(?:tr|skill)\d+$", "", entry_uuid or "")
                try:
                    return str(UUID(native_uuid))
                except ValueError:
                    if entry.get("subtype") != ENTRY_SUBTYPE_INTERRUPT:
                        return None
            if entry["type"] != ENTRY_TYPE_SYSTEM:
                return None
        return None

    async def resolve_user_message_anchor(
        self,
        session_id: str,
        entry_uuid: str,
    ) -> str | None:
        """把事件日志里的用户条目 uuid 解析为引擎线程内的锚点 uuid。"""
        return await self._store.find_user_message_link(session_id, entry_uuid)
