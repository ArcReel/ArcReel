"""Native slash commands that can run in a headless session."""

from pathlib import Path
from typing import Any

from lib.infra.api_errors import UnprocessableError
from server.agent_runtime.driver import SkillInvocation, SkillReference
from server.agent_runtime.skill_discovery import UNSAFE_ENGINE_COMMANDS

type Content = str | list[dict[str, Any]]


def parse_compact_command(
    content: Content, *, allow_instructions: bool | None = None, engine_kind: str | None = None
) -> tuple[bool, str | None]:
    if allow_instructions is None:
        allow_instructions = engine_kind != "codex"
    if isinstance(content, list):
        if any(block.get("type") in ("image", "audio", "video") for block in content):
            return False, None
        content = "\n".join(str(block.get("text") or "") for block in content if block.get("type") == "text")
    parts = content.split(maxsplit=1)
    if not parts or parts[0].lower() != "/compact":
        return False, None
    if len(parts) == 1:
        return True, None
    return (True, parts[1].strip()) if allow_instructions else (False, None)


def is_non_steerable_command(content: Content, *, engine_kind: str | None = None) -> bool:
    return parse_compact_command(content, engine_kind=engine_kind)[0]


def resolve_skills(
    text: str, refs: list[SkillReference], rows: list[dict[str, Any]], engine: str
) -> tuple[SkillInvocation, ...]:
    targets = {
        r["skill_id"]: r
        for r in rows
        if r.get("skill_id") and r["kind"] == "skill" and r["user_invocable"] and r["engine_kind"] == engine
    }
    if len(refs) > 1 and engine != "codex":
        raise UnprocessableError("skill_single_only")
    encoded = text.encode("utf-16-le")
    result: list[SkillInvocation] = []
    for ref in sorted(refs, key=lambda r: r.start):
        row = targets.get(ref.skill_id)
        if row is None:
            raise UnprocessableError("skill_reference_invalid")
        name = row["name"]
        token = row.get("trigger") or f"/{name}"
        try:
            start = len(encoded[: ref.start * 2].decode("utf-16-le"))
        except UnicodeDecodeError as exc:
            raise UnprocessableError("skill_reference_invalid") from exc
        end = start + len(token)
        if (
            ref.end != ref.start + len(token.encode("utf-16-le")) // 2
            or text[start:end] != token
            or (start and not text[start - 1].isspace())
            or (end < len(text) and not text[end].isspace())
            or (result and start < result[-1].end)
        ):
            raise UnprocessableError("skill_reference_invalid")
        if engine == "claude_code" and (name.lower() in UNSAFE_ENGINE_COMMANDS | {"compact"} or row.get("trigger")):
            raise UnprocessableError("skill_command_conflict")
        if engine == "acp" and (
            not row.get("activation") or (row["activation"] == "read_file" and not Path(row["path"]).is_absolute())
        ):
            raise UnprocessableError("skill_activation_unavailable")
        if engine == "codex":
            path = Path(row["path"])
            if not path.is_absolute() or path.name != "SKILL.md" or any(skill.name == name for skill in result):
                raise UnprocessableError("skill_reference_invalid")
        result.append(SkillInvocation(name, row["native_name"], start, end, row["path"], row.get("activation")))
    return tuple(result)


def split_skill_content(content: Content) -> tuple[str, list[dict[str, Any]]]:
    """ArcReel builds one text block after the attachments."""
    if isinstance(content, str):
        return content, []
    return content[-1]["text"], content[:-1]
