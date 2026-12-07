"""Zero-SDK-dependency backfiller for 1.0.0-rc legacy Claude SDK transcript migration.

Before dropping ``agent_session_entries`` / ``agent_session_summaries``, every legacy
``agent_sessions`` row is backfilled into ``agent_session_event_log`` (covering both
database-mirrored transcripts and local filesystem JSONL transcripts, subagent timelines,
titles, and branch pointers — specifically rescuing sessions whose event log was wiped by
migration ``3b841838ac16`` and never reopened).

If any session fails parsing or post-write verification, its source rows are preserved and
the session is marked ``migration_status='backfill_failed_needs_review'`` instead of
silently dropping conversation history.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import unicodedata
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Never
from uuid import uuid4
from xml.etree import ElementTree

import sqlalchemy as sa
from sqlalchemy.util import await_only

from lib.db.base import DEFAULT_USER_ID, dt_to_iso, utc_now
from lib.infra.data_root_layout import DataRootLayout

logger = logging.getLogger(__name__)

MIGRATION_STATUS_OK = "migrated_readonly"
MIGRATION_STATUS_FAILED = "backfill_failed_needs_review"

_SKILL_INJECTION_PREFIXES = ("Base directory for this skill:", "Skill content:")
_INTERRUPT_ECHO_PREFIX = "[Request interrupted"
_COMPACT_SUMMARY_PREFIX = "This session is being continued from a previous conversation"
_TASK_NOTIFICATION_RE = re.compile(r"<task-notification>\s*.*?</task-notification>", re.DOTALL)
_MODEL_COMMAND_RE = re.compile(
    r"<command-name>/model</command-name>\s*"
    r"<command-message>model</command-message>\s*"
    r"<command-args>[^<>]*</command-args>"
)
_LOCAL_COMMAND_TAGS = ("local-command-caveat", "local-command-stdout", "local-command-stderr")
_ASK_USER_QUESTION_TOOL = "askuserquestion"
_SUBAGENT_DESCRIPTION_MAX_CHARS = 200


@dataclass
class BackfillReport:
    migrated_sessions: list[str] = field(default_factory=list)
    already_populated_sessions: list[str] = field(default_factory=list)
    empty_source_sessions: list[str] = field(default_factory=list)
    failed_sessions: dict[str, str] = field(default_factory=dict)

    @property
    def all_succeeded(self) -> bool:
        return not self.failed_sessions


def _make_legacy_project_key(cwd: Path) -> str:
    """Derive Claude Code's historical project key from a project directory path."""
    raw = unicodedata.normalize("NFC", str(cwd.resolve()))
    key = re.sub(r"[^A-Za-z0-9]", "-", raw)
    if len(key) <= 200:
        return key
    value = 0
    for char in raw:
        value = (31 * value + ord(char)) & 0xFFFFFFFF
    value = abs(value if value < 0x80000000 else value - 0x100000000)
    suffix = ""
    while value:
        value, digit = divmod(value, 36)
        suffix = "0123456789abcdefghijklmnopqrstuvwxyz"[digit] + suffix
    return f"{key[:200]}-{suffix or '0'}"


def _default_legacy_sdk_config_dirs(data_root: Path) -> list[Path]:
    dirs: list[Path] = []
    explicit = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    if explicit:
        dirs.append(Path(explicit).expanduser())
    dirs.extend([data_root / "runtime" / "claude-config", data_root / ".claude-config"])
    home_claude = Path.home() / ".claude"
    if home_claude not in dirs:
        dirs.append(home_claude)
    return dirs


def _normalize_content(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, str):
        return [{"type": "text", "text": raw}] if raw else []
    if isinstance(raw, list):
        blocks: list[dict[str, Any]] = []
        for item in raw:
            if isinstance(item, dict):
                blocks.append(dict(item))
            elif isinstance(item, str) and item:
                blocks.append({"type": "text", "text": item})
        return blocks
    return []


def _stringify_content(raw: Any) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        parts: list[str] = []
        for item in raw:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
        return "\n".join(parts)
    return str(raw) if raw is not None else ""


def _blocks_text(blocks: list[dict[str, Any]]) -> str:
    return "\n".join(str(b.get("text") or "") for b in blocks if b.get("type") == "text")


def _extract_raw_content_blocks(entry: dict[str, Any]) -> list[dict[str, Any]]:
    message = entry.get("message")
    if isinstance(message, dict):
        return _normalize_content(message.get("content", ""))
    return _normalize_content(entry.get("content", ""))


def _first_tool_result_use_id(entry: dict[str, Any]) -> str | None:
    for block in _extract_raw_content_blocks(entry):
        if block.get("type") == "tool_result":
            tool_use_id = block.get("tool_use_id")
            if isinstance(tool_use_id, str) and tool_use_id:
                return tool_use_id
    return None


def _is_transcript_message(entry: dict[str, Any]) -> bool:
    entry_type = entry.get("type")
    if entry_type not in ("user", "assistant"):
        return False
    return entry.get("isMeta") is not True


def _reconstruct_linear_chain(raw_entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Reconstruct active main-branch messages from raw transcript entries.

    Walks ``parentUuid`` from the latest non-sidechain message when chain pointers exist,
    falling back to file/seq order when entries lack ``uuid`` / ``parentUuid``.
    """
    candidates = [e for e in raw_entries if _is_transcript_message(e)]
    if not candidates:
        return []

    by_uuid: dict[str, dict[str, Any]] = {}
    for entry in candidates:
        entry_uuid = entry.get("uuid")
        if isinstance(entry_uuid, str) and entry_uuid:
            by_uuid[entry_uuid] = entry

    if not by_uuid:
        return candidates

    main_candidates = [e for e in candidates if not e.get("isSidechain")]
    if not main_candidates:
        main_candidates = candidates

    has_parent_links = any(isinstance(e.get("parentUuid"), str) and e.get("parentUuid") for e in main_candidates)
    if not has_parent_links:
        return main_candidates

    leaf = main_candidates[-1]
    chain: list[dict[str, Any]] = []
    seen: set[str] = set()
    curr: dict[str, Any] = leaf
    while True:
        curr_uuid = curr.get("uuid")
        if isinstance(curr_uuid, str) and curr_uuid:
            if curr_uuid in seen:
                break
            seen.add(curr_uuid)
        chain.append(curr)
        parent_uuid = curr.get("parentUuid")
        if isinstance(parent_uuid, str) and parent_uuid in by_uuid:
            curr = by_uuid[parent_uuid]
        else:
            break
    chain.reverse()
    return chain


def _adapt_raw_transcript_entry(raw: dict[str, Any], *, parent_tool_use_id: str | None = None) -> dict[str, Any]:
    raw_msg = raw.get("message")
    message: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else {}
    content = message.get("content", raw.get("content", ""))
    adapted: dict[str, Any] = {
        "type": raw.get("type", ""),
        "content": content,
        "uuid": raw.get("uuid"),
        "timestamp": raw.get("timestamp"),
    }
    if message.get("id"):
        adapted["message_id"] = message.get("id")
    if isinstance(raw.get("toolUseResult"), dict):
        adapted["tool_use_result"] = raw["toolUseResult"]
    if raw.get("isCompactSummary") is True:
        adapted["is_compact_summary"] = True
    if raw.get("error") is not None:
        adapted["error"] = raw.get("error")
    effective_parent = parent_tool_use_id or raw.get("parent_tool_use_id") or raw.get("parentToolUseID")
    if isinstance(effective_parent, str) and effective_parent.strip():
        adapted["parent_tool_use_id"] = effective_parent
    return adapted


def _whole_task_notifications(blocks: list[dict[str, Any]], text: str) -> list[ElementTree.Element]:
    if not text.startswith("<task-notification>") or any(b.get("type") != "text" for b in blocks):
        return []
    if _TASK_NOTIFICATION_RE.sub("", text).strip():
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


class _LegacyNormalizer:
    """Self-contained event-log normalizer matching ``SdkMessageNormalizer`` semantics."""

    def __init__(self) -> None:
        self._pending_skills: dict[str | None, list[dict[str, Any]]] = {}
        self._question_tool_use_ids: set[str] = set()

    def normalize(self, message: dict[str, Any]) -> list[dict[str, Any]]:
        msg_type = message.get("type")
        parent = message.get("parent_tool_use_id")
        parent_str = parent if isinstance(parent, str) and parent.strip() else None
        raw_ts = message.get("timestamp")
        timestamp = raw_ts if isinstance(raw_ts, str) and raw_ts else (dt_to_iso(utc_now()) or "")

        if msg_type == "assistant":
            content = _normalize_content(message.get("content", []))
            for block in content:
                if (
                    block.get("type") == "tool_use"
                    and str(block.get("name") or "").strip().lower() == _ASK_USER_QUESTION_TOOL
                    and block.get("id")
                ):
                    self._question_tool_use_ids.add(str(block["id"]))
                if block.get("type") == "tool_use" and block.get("name") == "Skill":
                    raw_input = block.get("input")
                    tool_input: dict[str, Any] = raw_input if isinstance(raw_input, dict) else {}
                    self._pending_skills.setdefault(parent_str, []).append(
                        {
                            "tool_use_id": block.get("id"),
                            "name": tool_input.get("skill") or tool_input.get("name"),
                            "args": tool_input.get("args"),
                        }
                    )
            entry: dict[str, Any] = {
                "type": "assistant",
                "content": content,
                "message_id": message.get("message_id"),
                "uuid": message.get("uuid") or f"entry-{uuid4().hex}",
                "timestamp": timestamp,
            }
            if parent_str:
                entry["parent_tool_use_id"] = parent_str
            return [entry]

        if msg_type == "user":
            return self._normalize_user(message, parent_str, timestamp)

        return []

    def _normalize_user(self, message: dict[str, Any], parent: str | None, timestamp: str) -> list[dict[str, Any]]:
        blocks = _normalize_content(message.get("content", ""))
        tool_results = [b for b in blocks if b.get("type") == "tool_result"]
        base_uuid = message.get("uuid")

        if not tool_results:
            text = _blocks_text(blocks).strip()
            if message.get("is_compact_summary") is True or text.startswith(_COMPACT_SUMMARY_PREFIX):
                entry: dict[str, Any] = {
                    "type": "user",
                    "subtype": "compact_summary",
                    "content": blocks,
                    "uuid": base_uuid or f"entry-{uuid4().hex}",
                    "timestamp": timestamp,
                }
                if parent:
                    entry["parent_tool_use_id"] = parent
                return [entry]
            if len(blocks) == 1 and blocks[0].get("type") == "text":
                if text.startswith(_INTERRUPT_ECHO_PREFIX):
                    return [
                        {
                            "type": "system",
                            "subtype": "interrupt",
                            "uuid": base_uuid or f"interrupt-{uuid4().hex}",
                            "timestamp": timestamp,
                        }
                    ]
                if _MODEL_COMMAND_RE.fullmatch(text) or any(
                    text.startswith(f"<{tag}>") and text.endswith(f"</{tag}>") for tag in _LOCAL_COMMAND_TAGS
                ):
                    return []
            notices = _whole_task_notifications(blocks, text)
            if notices:
                out: list[dict[str, Any]] = []
                for idx, notice in enumerate(notices):
                    item: dict[str, Any] = {
                        "type": "system",
                        "subtype": "task_notification",
                        "task_id": (notice.findtext("task-id") or "").strip() or None,
                        "description": "",
                        "summary": (notice.findtext("summary") or "").strip() or None,
                        "task_status": (notice.findtext("status") or "").strip() or None,
                        "tool_use_id": (notice.findtext("tool-use-id") or "").strip() or None,
                        "uuid": f"{base_uuid}-tn{idx}"
                        if len(notices) > 1 and base_uuid
                        else (base_uuid or f"entry-{uuid4().hex}"),
                        "timestamp": timestamp,
                    }
                    if parent:
                        item["parent_tool_use_id"] = parent
                    out.append(item)
                return out

        tool_use_result = message.get("tool_use_result")
        structured_answers: dict[str, str] | None = None
        if isinstance(tool_use_result, dict) and isinstance(tool_use_result.get("answers"), dict):
            raw_answers = tool_use_result["answers"]
            if raw_answers:
                structured_answers = {str(k): str(v) for k, v in raw_answers.items()}

        question_result_count = sum(
            1
            for block in tool_results
            if block.get("tool_use_id") and str(block["tool_use_id"]) in self._question_tool_use_ids
        )

        entries: list[dict[str, Any]] = []
        others: list[dict[str, Any]] = []
        tr_idx = 0
        skill_idx = 0

        for block in blocks:
            if block.get("type") == "tool_result":
                tool_use_id = block.get("tool_use_id")
                if tool_use_id and str(tool_use_id) in self._question_tool_use_ids:
                    qa: dict[str, Any] = {
                        "type": "user",
                        "subtype": "question_answer",
                        "tool_use_id": tool_use_id,
                        "content": _stringify_content(block.get("content", "")),
                        "is_error": bool(block.get("is_error", False)),
                        "answers": structured_answers if question_result_count == 1 else None,
                        "uuid": f"{base_uuid}-tr{tr_idx}" if base_uuid else f"entry-{uuid4().hex}",
                        "timestamp": timestamp,
                    }
                    if parent:
                        qa["parent_tool_use_id"] = parent
                    entries.append(qa)
                    tr_idx += 1
                    continue
                tr: dict[str, Any] = {
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": block.get("content", ""),
                    "is_error": bool(block.get("is_error", False)),
                    "uuid": f"{base_uuid}-tr{tr_idx}" if base_uuid else f"entry-{uuid4().hex}",
                    "timestamp": timestamp,
                }
                if parent:
                    tr["parent_tool_use_id"] = parent
                entries.append(tr)
                tr_idx += 1
                continue

            block_text = block.get("text") if block.get("type") == "text" else None
            if isinstance(block_text, str) and block_text.strip().startswith(_SKILL_INJECTION_PREFIXES):
                queue = self._pending_skills.get(parent)
                pending = queue.pop(0) if queue else {}
                skill_entry: dict[str, Any] = {
                    "type": "system",
                    "subtype": "skill_invocation",
                    "skill_name": pending.get("name"),
                    "skill_args": pending.get("args"),
                    "tool_use_id": pending.get("tool_use_id"),
                    "uuid": f"{base_uuid}-skill{skill_idx}" if base_uuid else f"entry-{uuid4().hex}",
                    "timestamp": timestamp,
                }
                if parent:
                    skill_entry["parent_tool_use_id"] = parent
                entries.append(skill_entry)
                skill_idx += 1
                continue

            others.append(block)

        if others:
            user_entry: dict[str, Any] = {
                "type": "user",
                "content": others,
                "uuid": base_uuid or f"entry-{uuid4().hex}",
                "timestamp": timestamp,
            }
            if parent:
                user_entry["parent_tool_use_id"] = parent
            entries.append(user_entry)

        return entries


def _infer_subagent_outcome(
    tool_use_id: str, messages: list[dict[str, Any]], description: str | None = None
) -> dict[str, Any] | None:
    conversation = [m for m in messages if m.get("type") in ("user", "assistant")]
    if not conversation:
        return None
    text = (description or "").strip()
    if not text:
        for msg in conversation:
            if msg.get("type") == "user":
                text = _blocks_text(_normalize_content(msg.get("content", ""))).strip()
                if text:
                    break
    desc = " ".join(text.split())[:_SUBAGENT_DESCRIPTION_MAX_CHARS]
    last = conversation[-1]
    last_blocks = _normalize_content(last.get("content", ""))
    summary: str | None = None
    if last.get("type") == "assistant" and last.get("error") is not None:
        status = "failed"
    elif (
        last.get("type") == "assistant"
        and not any(b.get("type") == "tool_use" for b in last_blocks)
        and _blocks_text(last_blocks).strip()
    ):
        status = "completed"
        summary = _blocks_text(last_blocks).strip()
    else:
        status = "stopped"
    return {
        "type": "system",
        "subtype": "subagent_outcome",
        "tool_use_id": tool_use_id,
        "description": desc,
        "task_status": status,
        "summary": summary,
        "uuid": f"subagent-outcome-{tool_use_id}",
        "timestamp": last.get("timestamp") or dt_to_iso(utc_now()),
    }


def _parse_json_payload(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("transcript payload JSON is not an object")
        return parsed
    raise ValueError(f"unsupported transcript payload type: {type(raw).__name__}")


type _Timeline = list[dict[str, Any]]


def _covers(longer: _Timeline, shorter: _Timeline) -> bool:
    remaining = iter(longer)
    return all(any(row == candidate for candidate in remaining) for row in shorter)


def _merge_timeline(first: _Timeline, second: _Timeline) -> _Timeline:
    if not first or not second or first == second:
        return first or second
    shorter, longer = sorted((first, second), key=len)
    if _covers(longer, shorter):
        merged = longer
    else:
        for prefix, suffix in ((first, second), (second, first)):
            start_id = suffix[0].get("uuid")
            if not start_id:
                continue
            overlap = next((i for i, row in enumerate(prefix) if row.get("uuid") == start_id), len(prefix))
            if overlap == len(prefix):
                if not prefix[-1].get("uuid") or prefix[-1]["uuid"] != suffix[0].get("parentUuid"):
                    continue
            elif prefix[overlap:] != suffix[: len(prefix) - overlap]:
                continue
            merged = prefix[:overlap] + suffix
            break
        else:
            raise ValueError("transcript sources disagree on message content or order")

    active = _reconstruct_linear_chain(merged)
    if not all(_covers(active, _reconstruct_linear_chain(rows)) for rows in (first, second)):
        raise ValueError("transcript sources have divergent active branches")
    return merged


def _raise_read_error(error: OSError) -> Never:
    raise error


def _select_project_key(keys: set[str], current: str | None) -> str | None:
    if current is not None and current in keys:
        return current
    if len(keys) > 1:
        raise ValueError("cannot identify the current transcript project key")
    return next(iter(keys), None)


def _load_local_timelines(
    session_id: str,
    project_name: str,
    projects_dir: Path | None,
    sdk_config_dirs: list[Path] | None,
    db_keys: set[str],
) -> tuple[str | None, dict[str, _Timeline]]:
    if projects_dir is None:
        projects_dir = DataRootLayout.current().projects_dir
    if sdk_config_dirs is None:
        sdk_config_dirs = _default_legacy_sdk_config_dirs(projects_dir.parent)
    current_key = _make_legacy_project_key(projects_dir / project_name) if project_name else None
    sources: dict[str, list[tuple[str, Path]]] = {}
    for config_dir in sdk_config_dirs:
        root = config_dir / "projects"
        if not root.is_dir():
            continue
        for directory in root.iterdir():
            main_file = directory / f"{session_id}.jsonl"
            if main_file.is_file():
                sources.setdefault(directory.name, []).append(("", main_file))
            session_dir = directory / session_id
            subagents_dir = session_dir / "subagents"
            if subagents_dir.is_dir():
                for folder, _, names in subagents_dir.walk(on_error=_raise_read_error):
                    for name in names:
                        if name.startswith("agent-") and name.endswith(".jsonl"):
                            sub_file = folder / name
                            subpath = sub_file.relative_to(session_dir).with_suffix("").as_posix()
                            sources.setdefault(directory.name, []).append((subpath, sub_file))

    db_key = _select_project_key(db_keys, current_key)
    local_key = _select_project_key(set(sources), current_key)
    if local_key != db_key:
        if local_key in db_keys:
            local_key = None
        elif db_key in sources:
            db_key = None
    timelines: dict[str, _Timeline] = {}
    if local_key is not None:
        for subpath, path in sources[local_key]:
            with path.open(encoding="utf-8") as stream:
                rows = [_parse_json_payload(line) for line in stream if line.strip()]
            timelines[subpath] = _merge_timeline(timelines.get(subpath, []), rows)
    return db_key, timelines


def build_event_log_entries_from_raw_transcript(
    main_raw: list[dict[str, Any]],
    subagent_raw_by_agent_id: dict[str, list[dict[str, Any]]],
) -> tuple[list[dict[str, Any]], str | None]:
    """Convert raw Claude SDK transcript rows (main + subagents) into normalized event-log entries and title."""
    anchors: dict[str, str] = {}
    descriptions: dict[str, str] = {}
    for entry in main_raw:
        tur = entry.get("toolUseResult")
        if isinstance(tur, dict):
            agent_id = tur.get("agentId")
            if isinstance(agent_id, str) and agent_id:
                tool_use_id = _first_tool_result_use_id(entry)
                if tool_use_id and anchors.setdefault(agent_id, tool_use_id) != tool_use_id:
                    raise ValueError(f"ambiguous parent tool call for subagent {agent_id}")
        for block in _extract_raw_content_blocks(entry):
            if block.get("type") == "tool_use" and isinstance(block.get("id"), str):
                tool_input = block.get("input")
                if isinstance(tool_input, dict):
                    desc = tool_input.get("description")
                    if isinstance(desc, str) and desc.strip():
                        descriptions.setdefault(block["id"], desc.strip())

    main_chain = _reconstruct_linear_chain(main_raw)
    adapted_main = [_adapt_raw_transcript_entry(e) for e in main_chain]

    subagent_timelines: dict[str, list[dict[str, Any]]] = {}
    for agent_id, sub_rows in subagent_raw_by_agent_id.items():
        tool_use_id = anchors.get(agent_id)
        sub_chain = _reconstruct_linear_chain(sub_rows)
        if sub_chain:
            if not tool_use_id or tool_use_id in subagent_timelines:
                raise ValueError(f"cannot identify a unique parent tool call for subagent {agent_id}")
            subagent_timelines[tool_use_id] = [
                _adapt_raw_transcript_entry(e, parent_tool_use_id=tool_use_id) for e in sub_chain
            ]

    normalizer = _LegacyNormalizer()
    entries: list[dict[str, Any]] = []
    merged_subagents: set[str] = set()

    for msg in adapted_main:
        entries.extend(normalizer.normalize(msg))
        if msg.get("type") == "assistant":
            for block in _normalize_content(msg.get("content", [])):
                if block.get("type") != "tool_use":
                    continue
                tid = block.get("id")
                if isinstance(tid, str) and tid in subagent_timelines and tid not in merged_subagents:
                    merged_subagents.add(tid)
                    for sub_msg in subagent_timelines[tid]:
                        entries.extend(normalizer.normalize(sub_msg))

    for tid, sub_msgs in subagent_timelines.items():
        if tid in merged_subagents:
            continue
        for sub_msg in sub_msgs:
            entries.extend(normalizer.normalize(sub_msg))
        outcome = _infer_subagent_outcome(tid, sub_msgs, description=descriptions.get(tid))
        if outcome is not None:
            entries.append(outcome)

    inferred_title: str | None = None
    for entry in entries:
        if entry.get("type") == "user" and not entry.get("subtype") and not entry.get("parent_tool_use_id"):
            candidate = " ".join(_blocks_text(_normalize_content(entry.get("content", []))).split())
            if candidate:
                inferred_title = candidate[:120]
                break

    return entries, inferred_title


def _extract_summary_title(summary_data: Any) -> str | None:
    if isinstance(summary_data, str):
        try:
            summary_data = json.loads(summary_data)
        except ValueError:
            return None
    if not isinstance(summary_data, dict):
        return None
    for key in ("customTitle", "summary", "firstPrompt"):
        val = summary_data.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()[:120]
    return None


def _load_transcript(
    conn: sa.Connection,
    session_id: str,
    project_name: str,
    projects_dir: Path | None,
    config_dirs: list[Path] | None,
    tables: set[str],
) -> tuple[_Timeline, dict[str, _Timeline], str | None]:
    params = {"sid": session_id}
    db_rows = (
        conn.execute(
            sa.text(
                "SELECT project_key, subpath, payload FROM agent_session_entries "
                "WHERE session_id = :sid ORDER BY project_key, subpath, seq"
            ),
            params,
        ).all()
        if "agent_session_entries" in tables
        else []
    )
    summaries = (
        dict(
            conn.execute(
                sa.text("SELECT project_key, data FROM agent_session_summaries WHERE session_id = :sid"), params
            )
            .tuples()
            .all()
        )
        if "agent_session_summaries" in tables
        else {}
    )
    read_local = partial(
        _load_local_timelines,
        session_id,
        project_name,
        projects_dir,
        config_dirs,
        {row.project_key for row in db_rows} | summaries.keys(),
    )
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        key, timelines = read_local()
    else:
        key, timelines = await_only(asyncio.to_thread(read_local))

    db_timelines: dict[str, _Timeline] = {}
    for project_key, subpath, payload in db_rows:
        if project_key == key:
            db_timelines.setdefault(subpath, []).append(_parse_json_payload(payload))
    for subpath, rows in db_timelines.items():
        timelines[subpath] = _merge_timeline(rows, timelines.get(subpath, []))

    if db_rows and not any(timelines.values()):
        raise ValueError("current project key has no transcript for the mirrored conversation")

    main = timelines.pop("", [])
    subagents: dict[str, _Timeline] = {}
    for subpath in sorted(timelines):
        filename = subpath.rsplit("/", 1)[-1]
        if not subpath.startswith("subagents/") or not filename.startswith("agent-"):
            raise ValueError(f"unknown transcript subpath {subpath}")
        agent_id = filename.removeprefix("agent-")
        if agent_id in subagents:
            raise ValueError(f"ambiguous transcript subpath for subagent {agent_id}")
        subagents[agent_id] = timelines[subpath]
    return main, subagents, _extract_summary_title(summaries.get(key))


type _LogPlan = list[tuple[int | None, dict[str, Any]]]


def _reconcile_event_log(existing: _Timeline, source: _Timeline, user_links: dict[str, str]) -> _LogPlan:
    source_by_uuid = {entry["uuid"]: i for i, entry in enumerate(source)}
    if len(source_by_uuid) != len(source):
        raise ValueError("duplicate UUID in reconstructed transcript")
    matched: dict[int, int] = {}
    last = -1
    for seq, event in enumerate(existing):
        uuid = event.get("uuid")
        if isinstance(uuid, str) and event.get("type") == "user":
            uuid = user_links.get(uuid, uuid)
        index = source_by_uuid.get(uuid)
        if index is None:
            continue
        expected = source[index]
        if (
            index <= last
            or any(event.get(key) != value for key, value in expected.items() if key not in ("uuid", "timestamp"))
            or event.get("parent_tool_use_id") != expected.get("parent_tool_use_id")
            or event.get("subtype") != expected.get("subtype")
        ):
            raise ValueError("existing event differs from the source transcript")
        matched[index] = seq
        last = index

    if len(matched) < len(source) and any(e.get("type") != "system" for e in existing):
        raise ValueError("existing conversation does not cover the source transcript")

    plan: _LogPlan = []
    next_existing = 0
    for index, entry in enumerate(source):
        if index not in matched:
            plan.append((None, entry))
            continue
        through = matched[index] + 1
        plan.extend((i, existing[i]) for i in range(next_existing, through))
        next_existing = through
    plan.extend((i, existing[i]) for i in range(next_existing, len(existing)))
    return plan


def _read_event_log(conn: sa.Connection, session_id: str) -> _Timeline:
    rows = conn.execute(
        sa.text("SELECT seq, payload FROM agent_session_event_log WHERE session_id = :sid ORDER BY seq"),
        {"sid": session_id},
    )
    entries = []
    for i, row in enumerate(rows):
        if i != row.seq:
            raise ValueError(f"non-contiguous event log at index {i}")
        entries.append(_parse_json_payload(row.payload))
    return entries


def _write_event_log(conn: sa.Connection, session_id: str, user_id: str, plan: _LogPlan) -> None:
    payload = "CAST(:payload AS json)" if conn.dialect.name == "postgresql" else ":payload"
    insert = sa.text(
        "INSERT INTO agent_session_event_log "
        "(session_id, seq, entry_type, payload, client_key, user_id, created_at, updated_at) "
        f"VALUES (:sid, :seq, :entry_type, {payload}, NULL, :user_id, :now, :now)"
    )
    now = utc_now()
    for seq in reversed(range(len(plan))):
        old_seq, entry = plan[seq]
        if old_seq is None:
            conn.execute(
                insert,
                {
                    "sid": session_id,
                    "seq": seq,
                    "entry_type": entry["type"],
                    "payload": json.dumps(entry, ensure_ascii=False),
                    "user_id": user_id,
                    "now": now,
                },
            )
        elif old_seq != seq:
            conn.execute(
                sa.text("UPDATE agent_session_event_log SET seq = :seq WHERE session_id = :sid AND seq = :old"),
                {"sid": session_id, "seq": seq, "old": old_seq},
            )
    if _read_event_log(conn, session_id) != [entry for _, entry in plan]:
        raise ValueError("persisted event log differs from the verified migration plan")


def backfill_legacy_sessions_sync(
    conn: sa.Connection,
    *,
    projects_dir: Path | None = None,
    sdk_config_dirs: list[Path] | None = None,
) -> BackfillReport:
    """Backfill and verify ``agent_session_event_log`` for all legacy sessions before table removal.

    Executed synchronously inside an Alembic upgrade migration (compatible with both SQLite and
    PostgreSQL). Never drops source rows for any session whose backfill fails.
    """
    report = BackfillReport()
    tables = set(sa.inspect(conn).get_table_names())
    if not {"agent_sessions", "agent_session_event_log"} <= tables:
        return report
    sessions = conn.execute(sa.text("SELECT sdk_session_id, project_name, title, user_id FROM agent_sessions")).all()
    for session_id, project_name, current_title, user_id in sessions:
        try:
            with conn.begin_nested():
                main, subagents, summary_title = _load_transcript(
                    conn, session_id, project_name, projects_dir, sdk_config_dirs, tables
                )
                source, inferred_title = build_event_log_entries_from_raw_transcript(main, subagents)
                if not source and any(_is_transcript_message(row) for row in main):
                    raise ValueError("transcript contained conversation messages but produced zero event log entries")
                existing = _read_event_log(conn, session_id)
                user_links = {}
                if source and existing and "agent_session_user_message_links" in tables:
                    user_links = dict(
                        conn.execute(
                            sa.text(
                                "SELECT user_entry_uuid, sdk_entry_uuid FROM agent_session_user_message_links WHERE session_id = :sid"
                            ),
                            {"sid": session_id},
                        )
                        .tuples()
                        .all()
                    )
                plan = _reconcile_event_log(existing, source, user_links)
                if len(plan) > len(existing):
                    _write_event_log(conn, session_id, user_id or DEFAULT_USER_ID, plan)
                    succeeded = report.migrated_sessions
                elif existing:
                    succeeded = report.already_populated_sessions
                else:
                    succeeded = report.empty_source_sessions
                conn.execute(
                    sa.text(
                        "UPDATE agent_sessions SET title = :title, migration_status = :status WHERE sdk_session_id = :sid"
                    ),
                    {
                        "title": (current_title or "").strip() or summary_title or inferred_title or "",
                        "status": MIGRATION_STATUS_OK,
                        "sid": session_id,
                    },
                )
            succeeded.append(session_id)
        except Exception as exc:
            logger.error("历史会话 %s 回填校验失败，保留源记录待检查: %s", session_id, exc)
            conn.execute(
                sa.text("UPDATE agent_sessions SET migration_status = :status WHERE sdk_session_id = :sid"),
                {"status": MIGRATION_STATUS_FAILED, "sid": session_id},
            )
            report.failed_sessions[session_id] = str(exc)

    return report


__all__ = [
    "MIGRATION_STATUS_FAILED",
    "MIGRATION_STATUS_OK",
    "BackfillReport",
    "backfill_legacy_sessions_sync",
    "build_event_log_entries_from_raw_transcript",
]
