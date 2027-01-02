"""Safe parsing and validation for Agent Profile Markdown frontmatter."""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_YAML_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def safe_load_yaml(source: str) -> Any:
    """Parse YAML with libyaml CSafeLoader when available, falling back to SafeLoader."""
    return yaml.load(source, Loader=_YAML_SAFE_LOADER)


class FrontmatterError(ValueError):
    """The Markdown frontmatter is missing, malformed, or has invalid metadata."""


@dataclass(frozen=True)
class ProfileMetadata:
    name: str
    description: str
    user_invocable: bool = True
    title: str | None = None
    short_description: str | None = None
    author: str | None = None
    icon: str | None = None


def parse_profile_metadata(path: Path) -> ProfileMetadata:
    """Parse validated YAML metadata from a Skill or Subagent Markdown file."""
    try:
        content = path.read_text(encoding="utf-8-sig")
    except UnicodeError as exc:
        raise FrontmatterError("frontmatter is not valid UTF-8") from exc

    return parse_skill_text(content)


def split_skill_text(content: str) -> tuple[dict[str, Any], str]:
    lines = content.lstrip("\ufeff").splitlines()
    if not lines or lines[0] != "---":
        raise FrontmatterError("frontmatter must start with a YAML delimiter")
    try:
        end = lines.index("---", 1)
    except ValueError as exc:
        raise FrontmatterError("frontmatter closing delimiter is missing") from exc
    source = "\n".join(lines[1:end])
    try:
        loaded: Any = safe_load_yaml(source)
    except yaml.YAMLError as exc:
        raise FrontmatterError(f"invalid YAML: {exc}") from exc
    if not isinstance(loaded, dict):
        raise FrontmatterError("frontmatter must be an object")

    return loaded, "".join(content.splitlines(keepends=True)[end + 1 :])


def parse_skill_text(content: str) -> ProfileMetadata:
    loaded, _ = split_skill_text(content)
    name = loaded.get("name")
    description = loaded.get("description")
    user_invocable = loaded.get("user-invocable", True)
    if not isinstance(name, str) or not name.strip():
        raise FrontmatterError("name must be a non-empty string")
    if not isinstance(description, str) or not description.strip():
        raise FrontmatterError("description must be a non-empty string")
    if not isinstance(user_invocable, bool):
        raise FrontmatterError("user-invocable must be a boolean")
    metadata = loaded.get("metadata")
    fields = {**loaded, **metadata} if isinstance(metadata, dict) else loaded
    raw_icon = fields.get("icon")
    icon = raw_icon.strip().lower() if isinstance(raw_icon, str) else ""
    return ProfileMetadata(
        icon=icon if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", icon) else None,
        name=name.strip(),
        description=description.strip(),
        user_invocable=user_invocable,
        author=fields.get("author") if isinstance(fields.get("author"), str) else None,
        title=fields.get("title") if isinstance(fields.get("title"), str) else None,
        short_description=fields.get("short_description") if isinstance(fields.get("short_description"), str) else None,
    )
