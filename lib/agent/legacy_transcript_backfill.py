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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.util import await_only

from lib.db.base import DEFAULT_USER_ID, dt_to_iso, utc_now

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


def _make_legacy_project_key(cwd: Path | str) -> str:
    """Derive Claude Code's historical project key from a project directory path."""
    raw = str(Path(cwd).resolve()) if cwd else ""
    return re.sub(r"[^A-Za-z0-9]", "-", raw)


def _default_legacy_sdk_config_dirs() -> list[Path]:
    dirs: list[Path] = []
    explicit = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    if explicit:
        dirs.append(Path(explicit))
    data_dir = os.environ.get("ARCREEL_DATA_DIR", "").strip()
    if data_dir:
        dirs.append(Path(data_dir) / "runtime" / "claude-config")
        dirs.append(Path(data_dir) / ".claude-config")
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
            matches = list(_TASK_NOTIFICATION_RE.finditer(_blocks_text(blocks)))
            if matches:
                out: list[dict[str, Any]] = []
                for idx, match in enumerate(matches):
                    xml = match.group(0)

                    def _tag(name: str, src: str = xml) -> str | None:
                        found = re.search(rf"<{name}>(.*?)</{name}>", src, re.DOTALL)
                        return found.group(1).strip() if found and found.group(1).strip() else None

                    item: dict[str, Any] = {
                        "type": "system",
                        "subtype": "task_notification",
                        "task_id": _tag("task-id"),
                        "description": "",
                        "summary": _tag("summary"),
                        "task_status": _tag("status"),
                        "tool_use_id": _tag("tool-use-id"),
                        "uuid": f"{base_uuid}-tn{idx}"
                        if len(matches) > 1 and base_uuid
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


def _load_local_jsonl_session(
    session_id: str,
    *,
    project_name: str,
    projects_dir: Path | None,
    sdk_config_dirs: list[Path],
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Read local JSONL transcript and subagent JSONL files if present."""
    candidate_dirs: list[Path] = []
    if projects_dir is not None and project_name:
        key = _make_legacy_project_key(projects_dir / project_name)
        candidate_dirs.extend(cfg_dir / "projects" / key for cfg_dir in sdk_config_dirs)

    main_file: Path | None = None
    for project_dir in candidate_dirs:
        p = project_dir / f"{session_id}.jsonl"
        if p.is_file():
            main_file = p
            break

    if main_file is None:
        for cfg_dir in sdk_config_dirs:
            root = cfg_dir / "projects"
            if not root.is_dir():
                continue
            for child in sorted(root.iterdir()):
                if not child.is_dir():
                    continue
                p = child / f"{session_id}.jsonl"
                if p.is_file():
                    main_file = p
                    break
            if main_file is not None:
                break

    if main_file is None:
        return [], {}

    main_entries: list[dict[str, Any]] = []
    for line in main_file.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parsed = json.loads(stripped)
        if not isinstance(parsed, dict):
            raise ValueError(f"corrupt JSONL line in {main_file}")
        main_entries.append(parsed)

    subagents: dict[str, list[dict[str, Any]]] = {}
    subagents_dir = main_file.parent / session_id / "subagents"
    if subagents_dir.is_dir():
        for sub_file in sorted(subagents_dir.glob("agent-*.jsonl")):
            agent_id = sub_file.stem.removeprefix("agent-")
            sub_rows: list[dict[str, Any]] = []
            for line in sub_file.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                parsed = json.loads(stripped)
                if not isinstance(parsed, dict):
                    raise ValueError(f"corrupt JSONL line in {sub_file}")
                sub_rows.append(parsed)
            if sub_rows:
                subagents[agent_id] = sub_rows
    return main_entries, subagents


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
                if tool_use_id:
                    anchors.setdefault(agent_id, tool_use_id)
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
        if not tool_use_id:
            continue
        sub_chain = _reconstruct_linear_chain(sub_rows)
        if sub_chain:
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


def _verify_backfilled_entries(
    conn: sa.Connection,
    *,
    session_id: str,
    expected_count: int,
    expected_subagent_parents: set[str],
) -> None:
    rows = conn.execute(
        sa.text("SELECT seq, payload FROM agent_session_event_log WHERE session_id = :sid ORDER BY seq"),
        {"sid": session_id},
    ).fetchall()
    if len(rows) != expected_count:
        raise ValueError(f"backfill count mismatch: expected {expected_count}, got {len(rows)}")
    seen_parents: set[str] = set()
    for idx, row in enumerate(rows):
        if int(row[0]) != idx:
            raise ValueError(f"non-contiguous seq at index {idx}: got {row[0]}")
        payload = _parse_json_payload(row[1])
        parent = payload.get("parent_tool_use_id")
        if isinstance(parent, str) and parent:
            seen_parents.add(parent)
    missing_parents = expected_subagent_parents - seen_parents
    if missing_parents:
        raise ValueError(f"missing backfilled subagent timelines: {sorted(missing_parents)}")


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
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())
    has_entries_table = "agent_session_entries" in existing_tables
    has_summaries_table = "agent_session_summaries" in existing_tables
    if "agent_sessions" not in existing_tables or "agent_session_event_log" not in existing_tables:
        return report

    config_dirs = sdk_config_dirs if sdk_config_dirs is not None else _default_legacy_sdk_config_dirs()
    sessions = conn.execute(
        sa.text("SELECT sdk_session_id, project_name, title, user_id FROM agent_sessions")
    ).fetchall()

    now_val = utc_now()
    dialect = conn.dialect.name

    for row in sessions:
        session_id = str(row[0])
        project_name = str(row[1] or "")
        current_title = str(row[2] or "").strip()
        user_id = str(row[3] or DEFAULT_USER_ID)

        try:
            summary_title: str | None = None
            if has_summaries_table and not current_title:
                summary_rows = conn.execute(
                    sa.text(
                        "SELECT data FROM agent_session_summaries WHERE session_id = :sid ORDER BY mtime_ms DESC LIMIT 1"
                    ),
                    {"sid": session_id},
                ).fetchall()
                if summary_rows:
                    summary_title = _extract_summary_title(summary_rows[0][0])

            existing_log_count = int(
                conn.execute(
                    sa.text("SELECT COUNT(*) FROM agent_session_event_log WHERE session_id = :sid"),
                    {"sid": session_id},
                ).scalar_one()
            )
            if existing_log_count > 0:
                if not current_title and summary_title:
                    conn.execute(
                        sa.text("UPDATE agent_sessions SET title = :title WHERE sdk_session_id = :sid"),
                        {"title": summary_title, "sid": session_id},
                    )
                conn.execute(
                    sa.text("UPDATE agent_sessions SET migration_status = :status WHERE sdk_session_id = :sid"),
                    {"status": MIGRATION_STATUS_OK, "sid": session_id},
                )
                report.already_populated_sessions.append(session_id)
                continue

            main_raw: list[dict[str, Any]] = []
            subagents_raw: dict[str, list[dict[str, Any]]] = {}

            if has_entries_table:
                db_rows = conn.execute(
                    sa.text(
                        "SELECT subpath, payload FROM agent_session_entries "
                        "WHERE session_id = :sid ORDER BY subpath, seq"
                    ),
                    {"sid": session_id},
                ).fetchall()
                for subpath_val, payload_val in db_rows:
                    subpath = str(subpath_val or "")
                    parsed = _parse_json_payload(payload_val)
                    if not subpath:
                        main_raw.append(parsed)
                    elif subpath.startswith("subagents/agent-"):
                        agent_id = subpath.removeprefix("subagents/agent-")
                        subagents_raw.setdefault(agent_id, []).append(parsed)

            if not main_raw:
                try:
                    asyncio.get_running_loop()
                    has_loop = True
                except RuntimeError:
                    has_loop = False
                if has_loop:
                    local_main, local_subs = await_only(
                        asyncio.to_thread(
                            _load_local_jsonl_session,
                            session_id,
                            project_name=project_name,
                            projects_dir=projects_dir,
                            sdk_config_dirs=config_dirs,
                        )
                    )
                else:
                    local_main, local_subs = _load_local_jsonl_session(
                        session_id,
                        project_name=project_name,
                        projects_dir=projects_dir,
                        sdk_config_dirs=config_dirs,
                    )
                if local_main:
                    main_raw = local_main
                    subagents_raw = local_subs

            if not main_raw:
                if not current_title and summary_title:
                    conn.execute(
                        sa.text("UPDATE agent_sessions SET title = :title WHERE sdk_session_id = :sid"),
                        {"title": summary_title, "sid": session_id},
                    )
                conn.execute(
                    sa.text("UPDATE agent_sessions SET migration_status = :status WHERE sdk_session_id = :sid"),
                    {"status": MIGRATION_STATUS_OK, "sid": session_id},
                )
                report.empty_source_sessions.append(session_id)
                continue

            normalized, inferred_title = build_event_log_entries_from_raw_transcript(main_raw, subagents_raw)
            has_conversation = any(_is_transcript_message(item) for item in main_raw)
            if has_conversation and not normalized:
                raise ValueError("transcript contained conversation messages but produced zero event log entries")

            expected_subagent_parents = {
                str(e["parent_tool_use_id"])
                for e in normalized
                if isinstance(e.get("parent_tool_use_id"), str) and e.get("parent_tool_use_id")
            }

            with conn.begin_nested():
                for seq, entry in enumerate(normalized):
                    payload_param: Any = json.dumps(entry, ensure_ascii=False) if dialect == "sqlite" else entry
                    insert_stmt = sa.text(
                        "INSERT INTO agent_session_event_log "
                        "(session_id, seq, entry_type, payload, client_key, user_id, created_at, updated_at) "
                        "VALUES (:session_id, :seq, :entry_type, :payload, NULL, :user_id, :created_at, :updated_at)"
                    )
                    if dialect == "postgresql":
                        insert_stmt = sa.text(
                            "INSERT INTO agent_session_event_log "
                            "(session_id, seq, entry_type, payload, client_key, user_id, created_at, updated_at) "
                            "VALUES (:session_id, :seq, :entry_type, CAST(:payload AS json), NULL, :user_id, :created_at, :updated_at)"
                        )
                        payload_param = json.dumps(entry, ensure_ascii=False)
                    conn.execute(
                        insert_stmt,
                        {
                            "session_id": session_id,
                            "seq": seq,
                            "entry_type": str(entry.get("type") or ""),
                            "payload": payload_param,
                            "user_id": user_id,
                            "created_at": now_val,
                            "updated_at": now_val,
                        },
                    )
                _verify_backfilled_entries(
                    conn,
                    session_id=session_id,
                    expected_count=len(normalized),
                    expected_subagent_parents=expected_subagent_parents,
                )
                final_title = current_title or summary_title or inferred_title or ""
                conn.execute(
                    sa.text(
                        "UPDATE agent_sessions SET title = :title, migration_status = :status "
                        "WHERE sdk_session_id = :sid"
                    ),
                    {"title": final_title, "status": MIGRATION_STATUS_OK, "sid": session_id},
                )

            report.migrated_sessions.append(session_id)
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
