"""会话事件日志 — UI 时间线唯一读源。

条目在写入点定型：SDK 消息流在入日志一处完成规范化（tool_result 定型为独立
条目、subagent 消息带 parent_tool_use_id 标记、stream_event 不进日志），
渲染端与读取端不做语义嗅探、不做去重。日志是 SDK transcript 的物化视图：
仅有 transcript 的旧会话首次访问时重放重建（懒生成）。
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete as sa_delete
from sqlalchemy import exists, func, select, update
from sqlalchemy.exc import IntegrityError

from lib.db import safe_session_factory
from lib.db.base import DEFAULT_USER_ID, utc_now
from lib.db.models.session_event import AgentSessionEventLogEntry
from lib.db.models.session_message_link import AgentSessionUserMessageLink
from server.agent_runtime.failure_observation import build_turn_failure_observation
from server.agent_runtime.message_serialization import utc_now_iso
from server.agent_runtime.result_status import result_indicates_error
from server.agent_runtime.turn_schema import normalize_content, stringify_content

logger = logging.getLogger(__name__)

ENTRY_TYPE_USER = "user"
ENTRY_TYPE_ASSISTANT = "assistant"
ENTRY_TYPE_TOOL_RESULT = "tool_result"
ENTRY_TYPE_SYSTEM = "system"
_RETRACTED = "retracted"

ENTRY_SUBTYPE_INTERRUPT = "interrupt"
ENTRY_SUBTYPE_TASK_NOTIFICATION = "task_notification"
ENTRY_SUBTYPE_QUESTION_ANSWER = "question_answer"
ENTRY_SUBTYPE_AGENT_TURN_FAILURE = "agent_turn_failure"
ENTRY_SUBTYPE_COMPACT_SUMMARY = "compact_summary"
ENTRY_SUBTYPE_SUBAGENT_OUTCOME = "subagent_outcome"

SYSTEM_SUBTYPE_SKILL_INVOCATION = "skill_invocation"

_TASK_SUBTYPES = {"task_started", "task_progress", "task_notification"}

_SKILL_INJECTION_PREFIXES = ("Base directory for this skill:", "Skill content:")

_PARENT_KEY_VARIANTS = ("parent_tool_use_id", "parentToolUseID", "parentToolUseId")

_INTERRUPT_ECHO_PREFIX = "[Request interrupted"

_COMPACT_SUMMARY_PREFIX = "This session is being continued from a previous conversation"

_SUBAGENT_DESCRIPTION_MAX_CHARS = 200

_TASK_NOTIFICATION_RE = re.compile(r"<task-notification>\s*.*?</task-notification>", re.DOTALL)

_MODEL_COMMAND_RE = re.compile(
    r"<command-name>/model</command-name>\s*"
    r"<command-message>model</command-message>\s*"
    r"<command-args>[^<>]*</command-args>"
)
_LOCAL_COMMAND_TAGS = ("local-command-caveat", "local-command-stdout", "local-command-stderr")

_ASK_USER_QUESTION_TOOL = "askuserquestion"

_MAX_APPEND_RETRY = 16
_APPEND_BACKOFF_CAP_S = 0.05

_PG_UNIQUE_VIOLATION_SQLSTATE = "23505"

_SQLITE_UNIQUE_ERRORNAMES = {"SQLITE_CONSTRAINT_UNIQUE", "SQLITE_CONSTRAINT_PRIMARYKEY"}

REPLAYED_USER_ECHO_KEY = "_replayed_user_echo"

REPLAYED_USER_ECHO_ENTRY_UUID_KEY = "_replayed_user_echo_entry_uuid"


def _extract_parent(message: dict[str, Any]) -> str | None:
    """写入点归一化 subagent 归属键（大小写变体只在此处识别）。"""
    for key in _PARENT_KEY_VARIANTS:
        parent = message.get(key)
        if isinstance(parent, str) and parent.strip():
            return parent
    return None


def _copy_parent(message: dict[str, Any], entry: dict[str, Any]) -> None:
    parent = _extract_parent(message)
    if parent:
        entry["parent_tool_use_id"] = parent


def _is_skill_injection_text(text: str) -> bool:
    return text.startswith(_SKILL_INJECTION_PREFIXES)


def _parse_skill_name_from_injection(text: str) -> str | None:
    """从注入首行的 skill 基目录路径提取名称（无先行 Skill tool_use 时的兜底）。"""
    first_line = text.split("\n", 1)[0].strip()
    prefix = "Base directory for this skill:"
    if not first_line.startswith(prefix):
        return None
    path = first_line[len(prefix) :].strip().replace("\\", "/").rstrip("/")
    segments = [segment for segment in path.split("/") if segment]
    if segments and segments[-1].upper() == "SKILL.MD":
        segments = segments[:-1]
    return segments[-1] if segments else None


def build_interrupt_entry(
    *,
    uuid: str | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """构造中断的 typed 条目（时间线事件，进日志）。"""
    return {
        "type": ENTRY_TYPE_SYSTEM,
        "subtype": ENTRY_SUBTYPE_INTERRUPT,
        "uuid": uuid or f"interrupt-{uuid4().hex}",
        "timestamp": timestamp or utc_now_iso(),
    }


def is_interrupt_entry(entry: dict[str, Any]) -> bool:
    return entry.get("type") == ENTRY_TYPE_SYSTEM and entry.get("subtype") == ENTRY_SUBTYPE_INTERRUPT


def _blocks_text(blocks: list[dict[str, Any]]) -> str:
    return "\n".join(str(b.get("text") or "") for b in blocks if b.get("type") == "text")


def _is_interrupt_echo(blocks: list[dict[str, Any]]) -> bool:
    """整条内容即单个中断回显文本块时才判定，正文中途出现同字样不误判。"""
    if len(blocks) != 1 or blocks[0].get("type") != "text":
        return False
    return str(blocks[0].get("text") or "").strip().startswith(_INTERRUPT_ECHO_PREFIX)


def _is_local_command(blocks: list[dict[str, Any]]) -> bool:
    if len(blocks) != 1 or blocks[0].get("type") != "text":
        return False
    text = str(blocks[0].get("text") or "").strip()
    if _MODEL_COMMAND_RE.fullmatch(text):
        return True
    for tag in _LOCAL_COMMAND_TAGS:
        if text.startswith(f"<{tag}>"):
            _, closing, rest = text.partition(f"</{tag}>")
            return bool(closing) and not rest
    return False


def _is_compact_summary(message: dict[str, Any], blocks: list[dict[str, Any]]) -> bool:
    if message.get("is_compact_summary") is True:
        return True
    return _blocks_text(blocks).lstrip().startswith(_COMPACT_SUMMARY_PREFIX)


def _extract_task_notifications(blocks: list[dict[str, Any]]) -> list[dict[str, str]]:
    """提取消息文本中的全部 task-notification XML（同一 tick 可能批了多条）。"""
    text = _blocks_text(blocks)

    def _tag(xml: str, name: str) -> str:
        m = re.search(rf"<{name}>(.*?)</{name}>", xml, re.DOTALL)
        return m.group(1).strip() if m else ""

    return [
        {
            "task_id": _tag(match.group(0), "task-id"),
            "tool_use_id": _tag(match.group(0), "tool-use-id"),
            "status": _tag(match.group(0), "status"),
            "summary": _tag(match.group(0), "summary"),
        }
        for match in _TASK_NOTIFICATION_RE.finditer(text)
    ]


def _extract_structured_answers(message: dict[str, Any]) -> dict[str, str] | None:
    """从消息级 tool_use_result（CLI 的结构化工具结果）提取答案映射。"""
    tool_use_result = message.get("tool_use_result")
    if not isinstance(tool_use_result, dict):
        return None
    answers = tool_use_result.get("answers")
    if not isinstance(answers, dict) or not answers:
        return None
    return {str(k): str(v) for k, v in answers.items()}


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
    if assistant_message is not None:
        _copy_parent(assistant_message, entry)
    elif result_message is not None:
        _copy_parent(result_message, entry)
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


class SdkMessageNormalizer:
    """写入点定型器：把 SDK 消息 dict 规范化为零或多个日志条目。

    - assistant(error) → 暂存到 result 后定型为单条 agent_turn_failure 系统
      条目；普通 assistant → 单条 assistant 条目（携带 message_id，供 draft 精确替换）；
      AskUserQuestion 的 tool_use_id 登记进实例状态，供答复定型；Skill
      tool_use 登记进实例状态，供随后到达的注入消息定型为 skill_invocation
      系统条目
    - user → interrupt 回显定型为 system/interrupt 条目；task 通知 XML
      （同一 tick 可能批多条）定型为 system/task_notification 条目；
      AskUserQuestion 的 tool_result 定型为 user/question_answer 条目
      （结构化答案取自消息级 tool_use_result）；skill 注入文本定型为
      skill_invocation 系统条目（只记 skill 名与入参，注入全文不进日志）；
      其余 tool_result 块定型为独立条目（引用 tool_use_id）；剩余内容以
      通用 user 条目收录；SDK 回放副本（已打标）不入日志
    - system(task_*) → typed system 条目
    - result(error) → 与暂存的 assistant(error) 合并为 agent_turn_failure；
      stream_event / 其它 → 不进日志

    实例维护跨消息关联状态：Skill tool_use → 随后到达的注入用户消息；
    AskUserQuestion tool_use → 随后到达的答复 tool_result。Skill 状态按
    归属上下文（parent_tool_use_id，主线为 None）分槽——live 流中主线与各
    subagent 的消息交错到达，各自独立关联。live 管道与懒生成重放共用本类，
    保证两条路径产出相同的 typed 条目。
    """

    def __init__(self, *, capture_failures: bool = True) -> None:
        self._capture_failures = capture_failures
        self._pending_skills: dict[str | None, list[dict[str, Any]]] = {}
        self.question_tool_use_ids: set[str] = set()
        self._pending_turn_failures: dict[str | None, dict[str, Any]] = {}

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

        if msg_type == "assistant":
            if self._capture_failures and message.get("error") is not None:
                parent = _extract_parent(message)
                self._pending_turn_failures[parent] = dict(message)
                return []
            content = normalize_content(message.get("content", []))
            for block in content:
                if (
                    block.get("type") == "tool_use"
                    and str(block.get("name") or "").strip().lower() == _ASK_USER_QUESTION_TOOL
                    and block.get("id")
                ):
                    self.question_tool_use_ids.add(str(block["id"]))
            entry: dict[str, Any] = {
                "type": ENTRY_TYPE_ASSISTANT,
                "content": content,
                "message_id": message.get("message_id"),
                "uuid": message.get("uuid") or f"entry-{uuid4().hex}",
                "timestamp": message.get("timestamp") or utc_now_iso(),
            }
            _copy_parent(message, entry)
            self._track_skill_tool_use(message, entry)
            return [entry]

        if msg_type == "result":
            if not self._capture_failures:
                return []
            parent = _extract_parent(message)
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

        if msg_type == "user":
            entries = self._normalize_user(message)
            if native_uuid := message.get("uuid"):
                for entry in entries:
                    entry["native_message_uuid"] = native_uuid
            return entries

        if msg_type == "system" and message.get("subtype") in _TASK_SUBTYPES:
            sys_entry: dict[str, Any] = {
                "type": ENTRY_TYPE_SYSTEM,
                "subtype": message.get("subtype"),
                "task_id": message.get("task_id"),
                "description": message.get("description", ""),
                "summary": message.get("summary"),
                "task_status": message.get("status"),
                "usage": message.get("usage"),
                "tool_use_id": message.get("tool_use_id"),
                "uuid": message.get("uuid") or f"entry-{uuid4().hex}",
                "timestamp": message.get("timestamp") or utc_now_iso(),
            }
            _copy_parent(message, sys_entry)
            return [sys_entry]

        return []

    def _normalize_user(self, message: dict[str, Any]) -> list[dict[str, Any]]:
        if message.get(REPLAYED_USER_ECHO_KEY):
            return []
        blocks = normalize_content(message.get("content", ""))
        tool_results = [b for b in blocks if b.get("type") == "tool_result"]
        timestamp = message.get("timestamp") or utc_now_iso()
        base_uuid = message.get("uuid")
        parent = _extract_parent(message)

        if not tool_results:
            if _is_compact_summary(message, blocks):
                summary_entry: dict[str, Any] = {
                    "type": ENTRY_TYPE_USER,
                    "subtype": ENTRY_SUBTYPE_COMPACT_SUMMARY,
                    "content": blocks,
                    "uuid": base_uuid or f"entry-{uuid4().hex}",
                    "timestamp": timestamp,
                }
                _copy_parent(message, summary_entry)
                return [summary_entry]
            if _is_interrupt_echo(blocks):
                interrupt = build_interrupt_entry(uuid=base_uuid, timestamp=message.get("timestamp"))
                _copy_parent(message, interrupt)
                return [interrupt]
            if _is_local_command(blocks):
                return []
            task_infos = _extract_task_notifications(blocks)
            if task_infos:
                multiple = len(task_infos) > 1
                notification_entries = [
                    {
                        "type": ENTRY_TYPE_SYSTEM,
                        "subtype": ENTRY_SUBTYPE_TASK_NOTIFICATION,
                        "task_id": task_info["task_id"] or None,
                        "description": "",
                        "summary": task_info["summary"] or None,
                        "task_status": task_info["status"] or None,
                        "tool_use_id": task_info["tool_use_id"] or None,
                        "uuid": (
                            f"{base_uuid}-tn{i}" if multiple and base_uuid else (base_uuid or f"entry-{uuid4().hex}")
                        ),
                        "timestamp": timestamp,
                    }
                    for i, task_info in enumerate(task_infos)
                ]
                if parent:
                    for notification_entry in notification_entries:
                        notification_entry["parent_tool_use_id"] = parent
                return notification_entries

        # tool_use_result 是消息级字段（CLI 单条 toolUseResult，非按 tool_use_id
        # 分片）：仅当本消息只批了一个待答复的 tool_result 时，才能确定该结构化
        # 答案属于它；同一消息里批了多个提问的 tool_result 时无法判定各自归属，
        # 宁可回退到原始文本也不要把同一份答案错配给多个问题。
        question_result_count = sum(
            1
            for block in tool_results
            if block.get("tool_use_id") and str(block["tool_use_id"]) in self.question_tool_use_ids
        )

        entries: list[dict[str, Any]] = []
        others: list[dict[str, Any]] = []
        tool_result_index = 0
        skill_index = 0
        for block in blocks:
            if block.get("type") == "tool_result":
                tool_use_id = block.get("tool_use_id")
                if tool_use_id and str(tool_use_id) in self.question_tool_use_ids:
                    qa_entry: dict[str, Any] = {
                        "type": ENTRY_TYPE_USER,
                        "subtype": ENTRY_SUBTYPE_QUESTION_ANSWER,
                        "tool_use_id": tool_use_id,
                        "content": stringify_content(block.get("content", "")),
                        "is_error": bool(block.get("is_error", False)),
                        "answers": _extract_structured_answers(message) if question_result_count == 1 else None,
                        "uuid": f"{base_uuid}-tr{tool_result_index}" if base_uuid else f"entry-{uuid4().hex}",
                        "timestamp": timestamp,
                    }
                    _copy_parent(message, qa_entry)
                    entries.append(qa_entry)
                    tool_result_index += 1
                    continue
                tr_entry: dict[str, Any] = {
                    "type": ENTRY_TYPE_TOOL_RESULT,
                    "tool_use_id": tool_use_id,
                    "content": block.get("content", ""),
                    "is_error": bool(block.get("is_error", False)),
                    "uuid": f"{base_uuid}-tr{tool_result_index}" if base_uuid else f"entry-{uuid4().hex}",
                    "timestamp": timestamp,
                }
                _copy_parent(message, tr_entry)
                entries.append(tr_entry)
                tool_result_index += 1
                continue
            text = block.get("text") if block.get("type") == "text" else None
            if isinstance(text, str) and _is_skill_injection_text(text.strip()):
                entries.append(self._build_skill_entry(text.strip(), timestamp, base_uuid, skill_index, parent))
                skill_index += 1
                continue
            others.append(block)
        if others:
            user_entry: dict[str, Any] = {
                "type": ENTRY_TYPE_USER,
                "content": others,
                "uuid": base_uuid or f"entry-{uuid4().hex}",
                "timestamp": timestamp,
            }
            _copy_parent(message, user_entry)
            entries.append(user_entry)
        return entries

    def _build_skill_entry(
        self,
        text: str,
        timestamp: str,
        base_uuid: Any,
        index: int,
        parent: str | None,
    ) -> dict[str, Any]:
        queue = self._pending_skills.get(parent)
        pending = queue.pop(0) if queue else {}
        if queue is not None and not queue:
            self._pending_skills.pop(parent, None)
        entry: dict[str, Any] = {
            "type": ENTRY_TYPE_SYSTEM,
            "subtype": SYSTEM_SUBTYPE_SKILL_INVOCATION,
            "skill_name": pending.get("name") or _parse_skill_name_from_injection(text),
            "skill_args": pending.get("args"),
            "tool_use_id": pending.get("tool_use_id"),
            "uuid": f"{base_uuid}-skill{index}" if base_uuid else f"entry-{uuid4().hex}",
            "timestamp": timestamp,
        }
        if parent:
            entry["parent_tool_use_id"] = parent
        return entry

    def _track_skill_tool_use(self, message: dict[str, Any], entry: dict[str, Any]) -> None:
        parent = _extract_parent(message)
        for block in entry.get("content") or []:
            if not isinstance(block, dict) or block.get("type") != "tool_use" or block.get("name") != "Skill":
                continue
            raw_input = block.get("input")
            input_data: dict[str, Any] = raw_input if isinstance(raw_input, dict) else {}
            name = input_data.get("skill") or input_data.get("name")
            args = input_data.get("args")
            self._pending_skills.setdefault(parent, []).append(
                {
                    "tool_use_id": block.get("id"),
                    "name": name if isinstance(name, str) and name else None,
                    "args": args if isinstance(args, str) and args else None,
                }
            )


def normalize_sdk_message_to_entries(message: Any) -> list[dict[str, Any]]:
    """一次性定型单条消息（skill 注入/AskUserQuestion 的跨消息关联需持有
    SdkMessageNormalizer 实例）。"""
    return SdkMessageNormalizer().normalize(message)


def infer_subagent_outcome(
    tool_use_id: str,
    messages: list[dict[str, Any]],
    description: str | None = None,
) -> dict[str, Any] | None:
    """为主线缺锚点 tool_use 的子代理，按子时间线推断描述与终态。

    压缩续接后，主线从续接摘要开始，摘要之前发起的子代理没有锚点，也就没有
    调用参数里的描述与 tool_result。描述优先用原始载荷里调用参数的
    ``description``（由调用方传入），没有时取子时间线的首条指令；多行合并为
    一行再截断。最后一条是不再调用工具的回答时视为已完成，结论即回答正文；
    最后一条带 SDK 错误标记时视为失败；其余（停在工具调用中途）视为已停止。
    """
    conversation = [m for m in messages if m.get("type") in (ENTRY_TYPE_USER, ENTRY_TYPE_ASSISTANT)]
    if not conversation:
        return None
    text = (description or "").strip()
    if not text:
        for message in conversation:
            if message.get("type") != ENTRY_TYPE_USER:
                continue
            text = _blocks_text(normalize_content(message.get("content", ""))).strip()
            if text:
                break
    description = " ".join(text.split())[:_SUBAGENT_DESCRIPTION_MAX_CHARS]

    last = conversation[-1]
    last_blocks = normalize_content(last.get("content", ""))
    summary: str | None = None
    if last.get("type") == ENTRY_TYPE_ASSISTANT and last.get("error") is not None:
        status = "failed"
    elif (
        last.get("type") == ENTRY_TYPE_ASSISTANT
        and not any(block.get("type") == "tool_use" for block in last_blocks)
        and _blocks_text(last_blocks).strip()
    ):
        status = "completed"
        summary = _blocks_text(last_blocks).strip()
    else:
        status = "stopped"
    return {
        "type": ENTRY_TYPE_SYSTEM,
        "subtype": ENTRY_SUBTYPE_SUBAGENT_OUTCOME,
        "tool_use_id": tool_use_id,
        "description": description,
        "task_status": status,
        "summary": summary,
        "uuid": f"subagent-outcome-{tool_use_id}",
        "timestamp": last.get("timestamp") or utc_now_iso(),
    }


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
                client_key_conflict = unique_violation and client_key is not None and _is_client_key_violation(exc)
                if client_key_conflict and client_key is not None:
                    existing = await self.find_by_client_key(session_id, client_key)
                    if existing is not None:
                        return [existing]
                    raise
                is_seq_race = unique_violation and not client_key_conflict
                if not is_seq_race or attempt == _MAX_APPEND_RETRY - 1:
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

    async def find_new_session_by_client_key(self, client_key: str) -> tuple[str, dict[str, Any]] | None:
        """跨会话按幂等键定位新会话的受理条目（seq 0），返回 (session_id, 权威条目)。

        client_key 唯一索引按 (session_id, client_key) 分区，覆盖不到
        session_id 尚不存在的新会话受理；进程内映射在重启 / LRU 淘汰后丢失时，
        由本查询兜底让重试命中既有会话，而非重复建会话。限定 seq 0 是因为只有
        新会话的首条用户条目落在该位置，常规消息的幂等键不参与匹配。
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(
                    AgentSessionEventLogEntry.session_id,
                    AgentSessionEventLogEntry.seq,
                    AgentSessionEventLogEntry.payload,
                )
                .where(
                    AgentSessionEventLogEntry.client_key == client_key,
                    AgentSessionEventLogEntry.seq == 0,
                )
                .order_by(AgentSessionEventLogEntry.created_at)
                .limit(1)
            )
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
                payload = dict(row.payload or {})
                if payload.get("uuid") == anchor_entry_uuid:
                    anchor_found = True
                    break
                prefix_rows.append((str(row.entry_type or ""), payload))
            if not anchor_found:
                return -1

            copied_uuids: set[str] = set()
            for seq, (entry_type, payload) in enumerate(prefix_rows):
                entry_uuid = payload.get("uuid")
                if isinstance(entry_uuid, str) and entry_uuid:
                    copied_uuids.add(entry_uuid)
                session.add(
                    AgentSessionEventLogEntry(
                        session_id=new_session_id,
                        seq=seq,
                        entry_type=entry_type,
                        payload=payload,
                        client_key=None,
                        user_id=self._user_id,
                        created_at=now_dt,
                        updated_at=now_dt,
                    )
                )

            if copied_uuids:
                links_res = await session.execute(
                    select(
                        AgentSessionUserMessageLink.user_entry_uuid,
                        AgentSessionUserMessageLink.sdk_entry_uuid,
                    ).where(
                        AgentSessionUserMessageLink.session_id == origin_session_id,
                        AgentSessionUserMessageLink.user_entry_uuid.in_(copied_uuids),
                    )
                )
                for link_row in links_res.all():
                    session.add(
                        AgentSessionUserMessageLink(
                            session_id=new_session_id,
                            user_entry_uuid=str(link_row.user_entry_uuid),
                            sdk_entry_uuid=str(link_row.sdk_entry_uuid),
                            user_id=self._user_id,
                            created_at=now_dt,
                            updated_at=now_dt,
                        )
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
        project_cwd: Path | str | None = None,
        *,
        after_seq: int = -1,
    ) -> list[dict[str, Any]]:
        _ = project_cwd
        return await self._store.list_after(session_id, after_seq)

    async def resolve_prefix_anchor(self, session_id: str, prefix: list[dict[str, Any]]) -> str | None:
        """Return the last top-level transcript message represented by the selected prefix."""
        for entry in reversed(prefix):
            if entry.get("parent_tool_use_id"):
                continue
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
        project_cwd: Path | str | None = None,
    ) -> str | None:
        """把事件日志里的用户条目 uuid 解析为引擎线程内的锚点 uuid。"""
        _ = project_cwd
        return await self._store.find_user_message_link(session_id, entry_uuid)
