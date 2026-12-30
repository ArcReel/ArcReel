"""Native slash commands that can run in a headless session."""

import re
from typing import Any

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


def translate_skill_command(content: Content, *, engine_kind: str) -> Content:
    if engine_kind not in {"codex", "claude_code", "acp"}:
        return content
    index = 0
    if isinstance(content, str):
        text = content
    else:
        index = next((i for i, block in enumerate(content) if block.get("type") == "text"), None)
        if index is None:
            return content
        text = str(content[index].get("text") or "")
    match = re.fullmatch(r"/skill:([A-Za-z0-9._-]+)(?:\s+(.*))?", text, re.DOTALL)
    if not match:
        return content
    name, rest = match.groups()
    if engine_kind == "codex":
        translated = f"${name}" + (f" {rest}" if rest else "")
    else:
        translated = (f"{rest}\n\n" if rest else "") + (
            f'[The user invoked the "{name}" skill. Invoke the Skill tool for "{name}" and follow its instructions.]'
        )
    if isinstance(content, str):
        return translated
    blocks = content.copy()
    blocks[index] = {**blocks[index], "text": translated}
    return blocks
