"""Normalize SDK messages for live sessions and legacy transcript recovery."""

import re
from typing import Any
from uuid import uuid4
from xml.etree import ElementTree

from lib.agent.turn_schema import normalize_content, stringify_content, utc_now_iso

ENTRY_TYPE_USER = "user"
ENTRY_TYPE_ASSISTANT = "assistant"
ENTRY_TYPE_TOOL_RESULT = "tool_result"
ENTRY_TYPE_SYSTEM = "system"

ENTRY_SUBTYPE_INTERRUPT = "interrupt"
ENTRY_SUBTYPE_TASK_NOTIFICATION = "task_notification"
ENTRY_SUBTYPE_QUESTION_ANSWER = "question_answer"
ENTRY_SUBTYPE_COMPACT_SUMMARY = "compact_summary"
SYSTEM_SUBTYPE_SKILL_INVOCATION = "skill_invocation"

_TASK_SUBTYPES = {"task_started", "task_progress", "task_notification"}

_SKILL_INJECTION_PREFIXES = ("Base directory for this skill:", "Skill content:")

_PARENT_KEY_VARIANTS = ("parent_tool_use_id", "parentToolUseID", "parentToolUseId")

_INTERRUPT_ECHO_PREFIX = "[Request interrupted"

_COMPACT_SUMMARY_PREFIX = "This session is being continued from a previous conversation"

_TASK_NOTIFICATION_RE = re.compile(r"<task-notification>\s*.*?</task-notification>", re.DOTALL)
_TASK_NOTIFICATION_TRAILER_RE = re.compile(r"Read the output file to retrieve the result:\s*\S+")

_MODEL_COMMAND_RE = re.compile(
    r"<command-name>/model</command-name>\s*"
    r"<command-message>model</command-message>\s*"
    r"<command-args>[^<>]*</command-args>"
)
_LOCAL_COMMAND_TAGS = ("local-command-caveat", "local-command-stdout", "local-command-stderr")

_ASK_USER_QUESTION_TOOL = "askuserquestion"

REPLAYED_USER_ECHO_KEY = "_replayed_user_echo"


def extract_parent(message: dict[str, Any]) -> str | None:
    """写入点归一化 subagent 归属键（大小写变体只在此处识别）。"""
    for key in _PARENT_KEY_VARIANTS:
        parent = message.get(key)
        if isinstance(parent, str) and parent.strip():
            return parent
    return None


def copy_parent(message: dict[str, Any], entry: dict[str, Any]) -> None:
    parent = extract_parent(message)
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


def blocks_text(blocks: list[dict[str, Any]]) -> str:
    return "\n".join(str(b.get("text") or "") for b in blocks if b.get("type") == "text")


def _is_interrupt_echo(blocks: list[dict[str, Any]]) -> bool:
    """整条内容即单个中断回显文本块时才判定，正文中途出现同字样不误判。"""
    if len(blocks) != 1 or blocks[0].get("type") != "text":
        return False
    return str(blocks[0].get("text") or "").strip().startswith(_INTERRUPT_ECHO_PREFIX)


def is_hidden_local_command(blocks: list[dict[str, Any]]) -> bool:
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
    return blocks_text(blocks).lstrip().startswith(_COMPACT_SUMMARY_PREFIX)


def _whole_task_notifications(blocks: list[dict[str, Any]]) -> list[ElementTree.Element]:
    text = blocks_text(blocks).strip()
    if not text.startswith("<task-notification>") or any(b.get("type") != "text" for b in blocks):
        return []
    remainder = _TASK_NOTIFICATION_RE.sub("", text).strip()
    if remainder and not all(
        _TASK_NOTIFICATION_TRAILER_RE.fullmatch(line.strip()) for line in remainder.splitlines() if line.strip()
    ):
        return []
    try:
        notices = [ElementTree.fromstring(xml) for xml in _TASK_NOTIFICATION_RE.findall(text)]
    except ElementTree.ParseError:
        return []
    if any(
        not (notice.findtext("task-id") or "").strip()
        or (notice.text or "").strip()
        or any((child.tail or "").strip() for child in notice)
        for notice in notices
    ):
        return []
    return notices


def _extract_structured_answers(message: dict[str, Any]) -> dict[str, str] | None:
    """从消息级 tool_use_result（CLI 的结构化工具结果）提取答案映射。"""
    tool_use_result = message.get("tool_use_result")
    if not isinstance(tool_use_result, dict):
        return None
    answers = tool_use_result.get("answers")
    if not isinstance(answers, dict) or not answers:
        return None
    return {str(k): str(v) for k, v in answers.items()}


class EventLogNormalizer:
    """Correlate Skill injections and question answers across interleaved subagent messages."""

    def __init__(self) -> None:
        self._pending_skills: dict[str | None, list[dict[str, Any]]] = {}
        self.question_tool_use_ids: set[str] = set()

    def normalize(self, message: dict[str, Any]) -> list[dict[str, Any]]:
        msg_type = message.get("type")
        if msg_type == "assistant":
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
            copy_parent(message, entry)
            self._track_skill_tool_use(message, entry)
            return [entry]

        if msg_type == "user":
            entries = self._normalize_user(message)
            for entry in entries:
                copy_parent(message, entry)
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
            copy_parent(message, sys_entry)
            return [sys_entry]

        return []

    def _normalize_user(self, message: dict[str, Any]) -> list[dict[str, Any]]:
        if message.get(REPLAYED_USER_ECHO_KEY):
            return []
        blocks = normalize_content(message.get("content", ""))
        tool_results = [b for b in blocks if b.get("type") == "tool_result"]
        timestamp = message.get("timestamp") or utc_now_iso()
        base_uuid = message.get("uuid")
        parent = extract_parent(message)

        if not tool_results:
            if _is_compact_summary(message, blocks):
                summary_entry: dict[str, Any] = {
                    "type": ENTRY_TYPE_USER,
                    "subtype": ENTRY_SUBTYPE_COMPACT_SUMMARY,
                    "content": blocks,
                    "uuid": base_uuid or f"entry-{uuid4().hex}",
                    "timestamp": timestamp,
                }
                return [summary_entry]
            if _is_interrupt_echo(blocks):
                return [build_interrupt_entry(uuid=base_uuid, timestamp=timestamp)]
            if is_hidden_local_command(blocks):
                return []
            notices = _whole_task_notifications(blocks)
            if notices:
                return [
                    {
                        "type": ENTRY_TYPE_SYSTEM,
                        "subtype": ENTRY_SUBTYPE_TASK_NOTIFICATION,
                        "task_id": notice.findtext("task-id", "").strip(),
                        "description": "",
                        "summary": (notice.findtext("summary") or "").strip() or None,
                        "task_status": (notice.findtext("status") or "").strip() or None,
                        "tool_use_id": (notice.findtext("tool-use-id") or "").strip() or None,
                        "uuid": f"{base_uuid}-tn{i}"
                        if len(notices) > 1 and base_uuid
                        else (base_uuid or f"entry-{uuid4().hex}"),
                        "timestamp": timestamp,
                    }
                    for i, notice in enumerate(notices)
                ]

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
                tr_entry: dict[str, Any] = {
                    "type": ENTRY_TYPE_TOOL_RESULT,
                    "tool_use_id": tool_use_id,
                    "content": block.get("content", ""),
                    "is_error": bool(block.get("is_error", False)),
                    "uuid": f"{base_uuid}-tr{tool_result_index}" if base_uuid else f"entry-{uuid4().hex}",
                    "timestamp": timestamp,
                }
                if tool_use_id and str(tool_use_id) in self.question_tool_use_ids:
                    tr_entry.update(
                        type=ENTRY_TYPE_USER,
                        subtype=ENTRY_SUBTYPE_QUESTION_ANSWER,
                        content=stringify_content(tr_entry["content"]),
                        answers=_extract_structured_answers(message) if question_result_count == 1 else None,
                    )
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
        return entry

    def _track_skill_tool_use(self, message: dict[str, Any], entry: dict[str, Any]) -> None:
        parent = extract_parent(message)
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
