"""Live 写入点管道：SDK 消息流 → 事件日志条目 + 流式预览态（draft）。

- 条目：normalize 后落库分配 seq，再以 ``log_entry`` 广播（SSE 事件 id 即 seq）。
- draft：服务端内存态，身份为消息 ``message_id``；delta 为瞬时广播事件
  （引用 message_id + block index），不入日志；消息完成时被同 message_id
  的权威条目精确清除。``rev`` 单调递增，重连首帧快照携带当前 rev，客户端
  以此过滤订阅间隙内重复投递的 delta——身份比对，不做内容比对。
"""

import asyncio
import copy
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from server.agent_runtime.event_log import (
    ENTRY_SUBTYPE_AGENT_TURN_FAILURE,
    ENTRY_TYPE_ASSISTANT,
    REPLAYED_USER_ECHO_ENTRY_UUID_KEY,
    REPLAYED_USER_ECHO_KEY,
    EventLogStore,
    SdkMessageNormalizer,
    build_interrupt_entry,
    is_interrupt_entry,
)
from server.agent_runtime.failure_observation import failure_observation_json
from server.agent_runtime.turn_schema import normalize_block

logger = logging.getLogger(__name__)

_APPEND_ATTEMPTS = 3
_APPEND_RETRY_BASE_S = 0.05

_T = TypeVar("_T")


def _coerce_index(value: Any) -> int | None:
    """Normalize stream event block index."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.isdigit():
            return int(stripped)
    return None


def _safe_json_parse(value: str) -> Any | None:
    """Parse JSON string and return None when incomplete/invalid."""
    try:
        return json.loads(value)
    except json.JSONDecodeError, ValueError:
        return None


def _join_chunks(chunks: list[str]) -> str:
    """Join and compact a list of string chunks in place."""
    if not chunks:
        return ""
    if len(chunks) == 1:
        return chunks[0]
    joined = "".join(chunks)
    chunks[:] = [joined]
    return joined


class DraftAccumulator:
    """流式预览态：按 message_id 累积 content block，服务端内存态、不落盘。"""

    def __init__(self) -> None:
        self._message_id: str | None = None
        self._parent_tool_use_id: str | None = None
        self._blocks: dict[int, dict[str, Any]] = {}
        self._text_chunks: dict[int, list[str]] = {}
        self._thinking_chunks: dict[int, list[str]] = {}
        self._tool_input_chunks: dict[int, list[str]] = {}
        self._tool_input_dirty: set[int] = set()
        self._rev = 0

    @property
    def message_id(self) -> str | None:
        return self._message_id

    @property
    def rev(self) -> int:
        return self._rev

    def apply_stream_event(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """处理一条 stream_event 消息，返回要广播的瞬时 delta 载荷（或 None）。"""
        event = message.get("event")
        if not isinstance(event, dict):
            return None
        event_type = event.get("type")

        if event_type == "message_start":
            raw_message = event.get("message")
            message_id = raw_message.get("id") if isinstance(raw_message, dict) else None
            self._reset_blocks()
            self._message_id = str(message_id) if message_id else None
            self._parent_tool_use_id = message.get("parent_tool_use_id") or None
            return None

        if self._message_id is None:
            return None

        if (message.get("parent_tool_use_id") or None) != self._parent_tool_use_id:
            return None

        if event_type == "content_block_start":
            index = self._resolve_index(event)
            content_block = event.get("content_block")
            if not isinstance(content_block, dict):
                content_block = {"type": "text", "text": ""}
            block = normalize_block(content_block)
            self._blocks[index] = block
            self._clear_index_chunks(index)
            return self._delta_payload("block_start", index, {"block": copy.deepcopy(block)})

        if event_type == "content_block_delta":
            delta = event.get("delta")
            if not isinstance(delta, dict):
                return None
            delta_type = delta.get("type")

            if delta_type == "text_delta":
                chunk = delta.get("text")
                if not isinstance(chunk, str) or chunk == "":
                    return None
                index = self._resolve_index(event)
                block = self._ensure_block(index, "text")
                block["type"] = "text"
                chunks = self._text_chunks.get(index)
                if chunks is None:
                    existing = block.get("text", "")
                    chunks = [existing] if isinstance(existing, str) and existing else []
                    self._text_chunks[index] = chunks
                chunks.append(chunk)
                return self._delta_payload("text_delta", index, {"text": chunk})

            if delta_type == "thinking_delta":
                chunk = delta.get("thinking")
                if not isinstance(chunk, str) or chunk == "":
                    return None
                index = self._resolve_index(event)
                block = self._ensure_block(index, "thinking")
                block["type"] = "thinking"
                chunks = self._thinking_chunks.get(index)
                if chunks is None:
                    existing = block.get("thinking", "")
                    chunks = [existing] if isinstance(existing, str) and existing else []
                    self._thinking_chunks[index] = chunks
                chunks.append(chunk)
                return self._delta_payload("thinking_delta", index, {"thinking": chunk})

            if delta_type == "input_json_delta":
                chunk = delta.get("partial_json")
                if not isinstance(chunk, str) or chunk == "":
                    return None
                index = self._resolve_index(event)
                block = self._ensure_block(index, "tool_use")
                block["type"] = "tool_use"
                if not isinstance(block.get("input"), dict):
                    block["input"] = {}
                chunks = self._tool_input_chunks.get(index)
                if chunks is None:
                    chunks = []
                    self._tool_input_chunks[index] = chunks
                chunks.append(chunk)
                self._tool_input_dirty.add(index)
                return self._delta_payload("input_json_delta", index, {"partial_json": chunk})

        return None

    def clear_for_message(self, message_id: Any) -> bool:
        """权威条目落库后按同 message_id 精确清除对应 draft。"""
        if not message_id or message_id != self._message_id:
            return False
        self._reset_blocks()
        self._message_id = None
        self._parent_tool_use_id = None
        return True

    def clear(self) -> None:
        """轮次终结（result / 中断）：预览态随内存丢弃。"""
        self._reset_blocks()
        self._message_id = None
        self._parent_tool_use_id = None

    def snapshot(self) -> dict[str, Any] | None:
        """重连首帧快照：当前累积态（无活跃 draft 时为 None）。

        ``tool_json`` 携带各 tool_use 块已累积的原始 partial JSON——重连客户端
        以此为前缀继续拼接后续 input_json_delta，否则纯后缀永远解析失败。
        """
        if self._message_id is None or not self._blocks:
            return None
        for index, chunks in self._text_chunks.items():
            block = self._blocks.get(index)
            if block is not None and chunks:
                block["text"] = _join_chunks(chunks)
        for index, chunks in self._thinking_chunks.items():
            block = self._blocks.get(index)
            if block is not None and chunks:
                block["thinking"] = _join_chunks(chunks)
        tool_json: dict[int, str] = {}
        for index, chunks in self._tool_input_chunks.items():
            raw_json = _join_chunks(chunks)
            tool_json[index] = raw_json
            if index in self._tool_input_dirty:
                self._tool_input_dirty.discard(index)
                block = self._blocks.get(index)
                if block is not None:
                    parsed = _safe_json_parse(raw_json)
                    if isinstance(parsed, dict):
                        block["input"] = parsed
        ordered = [copy.deepcopy(self._blocks[index]) for index in sorted(self._blocks)]
        return {
            "message_id": self._message_id,
            "parent_tool_use_id": self._parent_tool_use_id,
            "content": ordered,
            "rev": self._rev,
            "tool_json": tool_json,
        }

    def _clear_index_chunks(self, index: int) -> None:
        self._text_chunks.pop(index, None)
        self._thinking_chunks.pop(index, None)
        self._tool_input_chunks.pop(index, None)
        self._tool_input_dirty.discard(index)

    def _reset_blocks(self) -> None:
        self._blocks.clear()
        self._text_chunks.clear()
        self._thinking_chunks.clear()
        self._tool_input_chunks.clear()
        self._tool_input_dirty.clear()

    def _resolve_index(self, event: dict[str, Any]) -> int:
        index = _coerce_index(event.get("index"))
        if index is not None:
            return index
        if not self._blocks:
            return 0
        return max(self._blocks.keys())

    def _ensure_block(self, index: int, block_type: str) -> dict[str, Any]:
        block = self._blocks.get(index)
        if isinstance(block, dict):
            return block
        if block_type == "tool_use":
            block = {"type": "tool_use", "id": None, "name": "", "input": {}}
        elif block_type == "thinking":
            block = {"type": "thinking", "thinking": ""}
        else:
            block = {"type": "text", "text": ""}
        self._blocks[index] = block
        return block

    def _delta_payload(self, delta_type: str, index: int, extra: dict[str, Any]) -> dict[str, Any]:
        self._rev += 1
        return {
            "message_id": self._message_id,
            "parent_tool_use_id": self._parent_tool_use_id,
            "delta_type": delta_type,
            "block_index": index,
            "rev": self._rev,
            **extra,
        }


class SessionEntryPipeline:
    """每会话一个：消费 inbox 消息，产出日志条目写入与 log_entry / log_delta 广播。"""

    def __init__(
        self,
        store: EventLogStore,
        *,
        session_id_provider: Callable[[], str | None],
        broadcast: Callable[[dict[str, Any]], None],
        project_name_provider: Callable[[], str | None] | None = None,
    ) -> None:
        self._store = store
        self._session_id_provider = session_id_provider
        self._project_name_provider = project_name_provider or (lambda: None)
        self._broadcast = broadcast
        self._normalizer = SdkMessageNormalizer()
        self.draft = DraftAccumulator()
        self._interrupt_lock = asyncio.Lock()

    async def handle_message(self, msg_dict: dict[str, Any]) -> None:
        """写入点入口。失败只记日志不打断会话——时间线的修复手段是重放重建。"""
        try:
            await self._handle(msg_dict)
        except Exception:
            logger.exception(
                "事件日志写入点处理失败 session_id=%s msg_type=%s",
                self._session_id_provider(),
                msg_dict.get("type"),
            )

    async def _handle(self, msg_dict: dict[str, Any]) -> None:
        session_id = self._session_id_provider()
        if not session_id:
            return
        msg_type = msg_dict.get("type")

        if msg_type == "stream_event":
            delta = self.draft.apply_stream_event(msg_dict)
            if delta is not None:
                self._broadcast({"type": "log_delta", "session_id": session_id, **delta})
            return

        if msg_type == "result":
            entries = self._normalizer.normalize(
                msg_dict,
                project_name=self._project_name_provider(),
                session_id=session_id,
            )
            await self._append_normalized(session_id, entries)
            self.draft.clear()
            if str(msg_dict.get("session_status") or "") == "interrupted":
                appended = await self._append_interrupt_deduped(session_id, build_interrupt_entry())
                for entry in appended:
                    self._broadcast({"type": "log_entry", "session_id": session_id, "entry": entry})
            self._broadcast({"type": "log_turn_complete", "session_id": session_id})
            return

        if msg_dict.get(REPLAYED_USER_ECHO_KEY):
            await self._record_user_message_link(session_id, msg_dict)
            return

        entries = self._normalizer.normalize(
            msg_dict,
            project_name=self._project_name_provider(),
            session_id=session_id,
        )
        if msg_type == "assistant" and msg_dict.get("error") is not None:
            self.draft.clear_for_message(msg_dict.get("message_id"))
        if not entries:
            return
        await self._append_normalized(session_id, entries)

    async def _record_user_message_link(self, session_id: str, msg_dict: dict[str, Any]) -> None:
        """落库「服务端用户消息 id ↔ SDK transcript entry uuid」映射。

        两个 id 任一缺席（条目尚未分配身份、或 SDK 未在回放副本上带 uuid）时跳过：
        映射是消息改写定位锚点的可选增强，缺失只让该条消息不可作为改写锚点，
        不影响时间线本身。落库失败同理只记日志。
        """
        entry_uuid = msg_dict.get(REPLAYED_USER_ECHO_ENTRY_UUID_KEY)
        sdk_entry_uuid = msg_dict.get("native_message_uuid") or msg_dict.get("uuid")
        if not entry_uuid or not sdk_entry_uuid:
            return
        try:
            await self._store.record_user_message_link(session_id, str(entry_uuid), str(sdk_entry_uuid))
        except Exception:
            logger.exception(
                "用户消息身份映射落库失败 session_id=%s user_entry_uuid=%s",
                session_id,
                entry_uuid,
            )

    async def _append_normalized(self, session_id: str, entries: list[dict[str, Any]]) -> None:
        if not entries:
            return
        for entry in entries:
            if entry.get("type") == "system" and entry.get("subtype") == ENTRY_SUBTYPE_AGENT_TURN_FAILURE:
                failure = entry.get("failure")
                if isinstance(failure, dict):
                    logger.warning("agent turn failure failure_observation=%s", failure_observation_json(failure))
        if len(entries) == 1 and is_interrupt_entry(entries[0]):
            appended = await self._append_interrupt_deduped(session_id, entries[0])
        else:
            appended = await self._append_with_retry(session_id, entries)
        for entry in appended:
            self._broadcast({"type": "log_entry", "session_id": session_id, "entry": entry})
        for entry in appended:
            if entry.get("type") == ENTRY_TYPE_ASSISTANT and self.draft.clear_for_message(entry.get("message_id")):
                break

    async def append_user_entry(self, entry: dict[str, Any], *, client_key: str | None = None) -> bool:
        """排队消息被 Agent 接纳：写入用户条目并广播，条目排在此前已产生的输出之后。

        仅在同一条目写入并广播后返回 True。失败时记日志，交由接纳方对账。
        """
        session_id = self._session_id_provider()
        if not session_id:
            return False
        try:
            authoritative, _created = await self._retrying(
                lambda: self._store.append_user_entry(session_id, entry, client_key=client_key)
            )
        except Exception:
            logger.exception("用户条目写入事件日志失败 session_id=%s entry_uuid=%s", session_id, entry.get("uuid"))
            return False
        if authoritative.get("uuid") != entry.get("uuid"):
            return False
        self._broadcast({"type": "log_entry", "session_id": session_id, "entry": authoritative})
        return True

    async def append_interrupt(self) -> list[dict[str, Any]]:
        """中断动作的直接写入点（终态路径：SDK 回显不再经 inbox 到达时补写）。

        与 SDK 回显共用尾检去重——相邻 interrupt 竞态只产出一条条目。
        """
        session_id = self._session_id_provider()
        if not session_id:
            return []
        appended = await self._append_interrupt_deduped(session_id, build_interrupt_entry())
        for entry in appended:
            self._broadcast({"type": "log_entry", "session_id": session_id, "entry": entry})
        return appended

    async def _append_interrupt_deduped(self, session_id: str, entry: dict[str, Any]) -> list[dict[str, Any]]:
        async with self._interrupt_lock:
            tail = await self._store.last_entry(session_id)
            if tail is not None and is_interrupt_entry(tail):
                return []
            return await self._append_with_retry(session_id, [entry])

    async def _append_with_retry(self, session_id: str, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return await self._retrying(lambda: self._store.append(session_id, entries))

    @staticmethod
    async def _retrying(operation: Callable[[], Awaitable[_T]]) -> _T:
        """有界重试落库：瞬时 DB 错误不至于在 append-only 日志上留下永久空洞。"""
        for attempt in range(_APPEND_ATTEMPTS):
            try:
                return await operation()
            except Exception:
                if attempt == _APPEND_ATTEMPTS - 1:
                    raise
                await asyncio.sleep(_APPEND_RETRY_BASE_S * (attempt + 1))
        raise RuntimeError("unreachable")  # pragma: no cover
