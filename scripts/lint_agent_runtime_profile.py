#!/usr/bin/env python3
"""Static integrity checks for the materialized Agent Runtime Profile.

校验范围限于能对照代码真相源的结构：frontmatter 与变体身份、按创作类型物化后的
Markdown 指针可达性、`mcp__arcreel__*` 工具名是否对内嵌会话开放、eval id 是否唯一，以及 eval 点名的
skill 与工具是否仍存在。
档案散文本身不做措辞校验——越界行为（如直改正式脚本）由 ``AgentAccessPolicy``
在工具边界上拒绝，不靠对散文做黑名单。
"""

import argparse
import json
import posixpath
import re
from collections import defaultdict
from pathlib import Path
from typing import NoReturn, cast
from urllib.parse import unquote

from lib.agent.profile_frontmatter import FrontmatterError, ProfileMetadata, parse_profile_metadata
from lib.agent.profile_manifest import (
    VALID_CONTENT_MODES,
    ContentMode,
    ProfileMisconfiguredError,
    resolve_profile_files_for_mode,
)
from server.agent_toolset.toolset import SESSION_ALLOWED_TOOL_IDS

_MCP_RE = re.compile(r"mcp__arcreel__([a-zA-Z0-9_*.-]+)")
_MCP_SENTENCE_PUNCTUATION = ".,;:!?"
_TRIGGER_EVAL_SUFFIX = "-trigger-eval.json"
_URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_ROOT_POINTER_RE = re.compile(r"(?<![\w/])(\.(?:agents|claude)/[A-Za-z0-9_./-]+\.md)")
_MARKDOWN_INLINE_LINK_RE = re.compile(
    r"\[[^\]\n]*\]\(\s*(?:<([^>\n]+)>|([^\s)\n]+))"
    r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^()\n]*\)))?\s*\)"
)
_MARKDOWN_REFERENCE_LINK_RE = re.compile(
    r"^\s{0,3}\[[^\]\n]+\]:\s*(?:<([^>\n]+)>|([^\s\n]+))"
    r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^()\n]*\)))?\s*$",
    re.MULTILINE,
)


def _reject_json_constant(value: str) -> NoReturn:
    raise ValueError(f"non-standard JSON constant {value!r}")


def _metadata_files(profile_dir: Path) -> list[Path]:
    skills_root = profile_dir / ".agents" / "skills"
    skill_names = ("SKILL.md", *(f"SKILL.{mode}.md" for mode in sorted(VALID_CONTENT_MODES)))
    skills = (path for name in skill_names for path in skills_root.glob(f"*/{name}"))
    return sorted(skills)


def _validate_metadata(profile_dir: Path, errors: list[str]) -> None:
    variants: dict[str, list[tuple[Path, ProfileMetadata]]] = defaultdict(list)
    for path in _metadata_files(profile_dir):
        try:
            metadata = parse_profile_metadata(path)
        except (OSError, FrontmatterError) as exc:
            errors.append(f"{path.relative_to(profile_dir)}: invalid frontmatter: {exc}")
            continue
        logical = re.sub(r"\.(?:narration|drama|ad)(?=\.md$)", "", path.relative_to(profile_dir).as_posix())
        variants[logical].append((path, metadata))

    for logical, items in variants.items():
        identities = {(metadata.name, metadata.user_invocable) for _, metadata in items}
        if len(identities) > 1:
            errors.append(f"{logical}: variant metadata name/user-invocable drift")


def _projected_pointer(source_logical: str, pointer: str) -> str | None:
    if pointer.startswith((".agents/", ".claude/")):
        return posixpath.normpath(pointer)
    if pointer.startswith(("/", "#")) or _URI_SCHEME_RE.match(pointer):
        return None
    return posixpath.normpath(posixpath.join(posixpath.dirname(source_logical), pointer))


def _markdown_link_pointers(text: str) -> set[str]:
    pointers: set[str] = set()
    for pattern in (_MARKDOWN_INLINE_LINK_RE, _MARKDOWN_REFERENCE_LINK_RE):
        for match in pattern.finditer(text):
            destination = match.group(1) or match.group(2)
            path = unquote(destination.split("#", 1)[0])
            if path.lower().endswith(".md"):
                pointers.add(path)
    return pointers


def _validate_projection(
    profile_dir: Path,
    mode: ContentMode,
    registered_tools: set[str],
    errors: list[str],
) -> None:
    try:
        mapping = resolve_profile_files_for_mode(profile_dir, mode)
    except (ValueError, ProfileMisconfiguredError) as exc:
        errors.append(f"{mode}: invalid profile projection: {exc}")
        return
    projected = set(mapping)
    if not projected:
        errors.append(f"{mode}: profile projection is empty")
        return

    for logical, source_rel in sorted(mapping.items()):
        source = profile_dir / source_rel
        if source.suffix.lower() != ".md":
            continue
        try:
            text = source.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            errors.append(f"{mode}:{source_rel}: cannot read projected file: {exc}")
            continue
        pointers = set(_ROOT_POINTER_RE.findall(text)) | _markdown_link_pointers(text)
        for pointer in sorted(pointers):
            target = _projected_pointer(logical, pointer)
            if target is not None and target not in projected:
                errors.append(f"{mode}:{source_rel}: missing Markdown pointer {pointer!r}")
        tool_names = {match.rstrip(_MCP_SENTENCE_PUNCTUATION) for match in _MCP_RE.findall(text)}
        errors.extend(
            f"{mode}:{source_rel}: unregistered MCP tool mcp__arcreel__{tool_name}"
            for tool_name in sorted(tool_names)
            if tool_name != "*" and tool_name not in registered_tools
        )


def _skill_names(profile_dir: Path) -> set[str]:
    skills_root = profile_dir / ".agents" / "skills"
    return {path.parent.name for path in _metadata_files(profile_dir) if path.is_relative_to(skills_root)}


def _validate_eval_targets(label: str, record: dict[str, object], skills: set[str], tools: set[str]) -> list[str]:
    """eval 是验收资产：点名的 skill 或工具已退役时，按它验收就是在验一份不存在的契约。"""
    errors: list[str] = []
    target_skills = record.get("target_skills", [])
    if isinstance(target_skills, list):
        errors.extend(f"{label}: unknown target skill {skill!r}" for skill in target_skills if str(skill) not in skills)
    else:
        errors.append(f"{label}: target_skills must be a list")
    text = json.dumps(record, ensure_ascii=False)
    tool_names = {match.rstrip(_MCP_SENTENCE_PUNCTUATION) for match in _MCP_RE.findall(text)}
    errors.extend(
        f"{label}: unregistered MCP tool mcp__arcreel__{tool_name}"
        for tool_name in sorted(tool_names)
        if tool_name != "*" and tool_name not in tools
    )
    return errors


def _validate_trigger_evals(label: Path, filename: str, payload: object, skills: set[str]) -> list[str]:
    """校验 *-trigger-eval.json：目标 skill 存在、根节点非空列表、每项含非空 query 与 bool should_trigger 且正负例俱全。"""
    errors: list[str] = []
    target_skill = filename.removesuffix(_TRIGGER_EVAL_SUFFIX)
    if target_skill not in skills:
        errors.append(f"{label}: unknown trigger-eval target skill {target_skill!r}")
    if not isinstance(payload, list) or not payload:
        errors.append(f"{label}: trigger-eval root must be a non-empty list")
        return errors
    items = cast(list[object], payload)
    has_true = False
    has_false = False
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            errors.append(f"{label}: trigger-eval item[{index}] must be an object")
            continue
        entry = cast(dict[object, object], item)
        query = entry.get("query")
        if not isinstance(query, str) or not query.strip():
            errors.append(f"{label}: trigger-eval item[{index}] query must be a non-empty string")
        should_trigger = entry.get("should_trigger")
        if type(should_trigger) is not bool:
            errors.append(f"{label}: trigger-eval item[{index}] should_trigger must be a bool")
        elif should_trigger:
            has_true = True
        else:
            has_false = True
    if not (has_true and has_false):
        errors.append(f"{label}: trigger-eval must include at least one true and one false query")
    return errors


def _validate_evals(profile_dir: Path, registered_tools: set[str], errors: list[str]) -> None:
    seen: dict[object, Path] = {}
    skills = _skill_names(profile_dir)
    eval_dir = profile_dir.parent / "evals" / profile_dir.name
    paths = [path for path in profile_dir.rglob("*.json") if "eval" in path.relative_to(profile_dir).as_posix().lower()]
    paths.extend(eval_dir.rglob("*.json"))
    for path in sorted(paths):
        label = path.relative_to(profile_dir.parent)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_json_constant)
        except (OSError, UnicodeError, ValueError) as exc:
            errors.append(f"{label}: invalid eval JSON: {exc}")
            continue
        if path.name.endswith(_TRIGGER_EVAL_SUFFIX):
            errors.extend(_validate_trigger_evals(label, path.name, payload, skills))
            continue
        records: list[object]
        if isinstance(payload, list):
            records = payload
        elif isinstance(payload, dict) and isinstance(payload.get("evals"), list):
            records = payload["evals"]
        else:
            records = [payload]
        for record in records:
            if not isinstance(record, dict) or "id" not in record:
                continue
            eval_id = record["id"]
            errors.extend(_validate_eval_targets(f"{label}: eval {eval_id!r}", record, skills, registered_tools))
            try:
                duplicate = eval_id in seen
            except TypeError:
                errors.append(f"{label}: eval id must be a scalar")
                continue
            if duplicate:
                errors.append(f"{label}: duplicate eval id {eval_id!r} (first in {seen[eval_id]})")
            else:
                seen[eval_id] = label


def lint_profile(profile_dir: Path, *, registered_tools: set[str] | None = None) -> list[str]:
    """Return deterministic profile lint errors; an empty list means success."""
    errors: list[str] = []
    if not profile_dir.is_dir():
        return [f"profile directory does not exist: {profile_dir}"]
    _validate_metadata(profile_dir, errors)
    tool_ids = set(SESSION_ALLOWED_TOOL_IDS) if registered_tools is None else registered_tools
    for mode in sorted(VALID_CONTENT_MODES):
        _validate_projection(profile_dir, cast(ContentMode, mode), tool_ids, errors)
    _validate_evals(profile_dir, tool_ids, errors)
    return sorted(set(errors))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile-dir", type=Path, default=Path("agent_runtime_profile"))
    args = parser.parse_args()
    errors = lint_profile(args.profile_dir)
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1
    print(f"Agent Runtime Profile lint passed: {args.profile_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
