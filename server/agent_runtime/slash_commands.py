"""Native slash commands that can run in a headless session."""

from typing import Any

# Interactive TUI actions and settings controlled by ArcReel.
UNSAFE_ENGINE_COMMANDS = frozenset(
    [
        "clear",
        "reset",
        "new",
        "fork",
        "resume",
        "login",
        "logout",
        "exit",
        "quit",
        "q",
        "vim",
        "terminal-setup",
        "ide",
        "config",
        "settings",
        "model",
        "permissions",
        "theme",
        "help",
        "bug",
        "feedback",
        "doctor",
        "mcp",
        "reload-skills",
        "reload-plugins",
        "install-github-app",
        "pr-comments",
        "release-notes",
        "upgrade",
        "statusline",
        "hooks",
        "agents",
        "plugin",
        "plugins",
        "skills",
        "arcreel-set-permission",
        "arcreel-verify-mcp",
    ]
)


def parse_compact_command(
    content: str | list[dict[str, Any]], *, allow_instructions: bool = True
) -> tuple[bool, str | None]:
    if isinstance(content, list):
        if any(block.get("type") == "image" for block in content):
            return False, None
        content = "\n".join(str(block.get("text") or "") for block in content if block.get("type") == "text")
    parts = content.split(maxsplit=1)
    if not parts or parts[0].lower() != "/compact":
        return False, None
    if len(parts) == 1:
        return True, None
    return (True, parts[1].strip()) if allow_instructions else (False, None)


def is_non_steerable_command(content: str | list[dict[str, Any]]) -> bool:
    return parse_compact_command(content)[0]
