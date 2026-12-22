"""Native slash commands that can run in a headless session."""

import asyncio
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from server.agent_runtime.driver import EngineSessionSpec

type Content = str | list[dict[str, Any]]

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
    content: Content, *, allow_instructions: bool | None = None, engine_kind: str | None = None
) -> tuple[bool, str | None]:
    if allow_instructions is None:
        allow_instructions = engine_kind != "codex"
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


def is_non_steerable_command(content: Content, *, engine_kind: str | None = None) -> bool:
    return parse_compact_command(content, engine_kind=engine_kind)[0]


def resolve_skill_markdown_path(
    name: str, *, project_cwd: Path | None, data_root: Path | None = None, state_dir: str | Path | None = None
) -> Path | None:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", name) or ".." in name or name == ".":
        return None
    roots = []
    if project_cwd:
        roots.extend(project_cwd / folder / "skills" for folder in (".arcreel", ".agents", ".claude", ".pi"))
    if data_root:
        roots.append(data_root / "global_skills")
    if state_dir:
        roots.append(Path(state_dir).expanduser() / "skills")
    home = Path.home()
    roots.extend(home / folder / "skills" for folder in (".codex", ".claude", ".gemini/config", ".agents"))
    for root in roots:
        path = root / name / "SKILL.md"
        if path.is_file():
            return path
    return None


@dataclass(frozen=True)
class SkillInvocation:
    name: str
    rest: str
    path: Path | None
    text_index: int

    def replace_text(self, content: Content, text: str) -> Content:
        if isinstance(content, str):
            return text
        blocks = content.copy()
        blocks[self.text_index] = {**blocks[self.text_index], "text": text}
        return blocks


async def parse_skill_invocation(content: Content, spec: EngineSessionSpec) -> SkillInvocation | None:
    index = 0
    if isinstance(content, str):
        text = content
    else:
        index = next((i for i, block in enumerate(content) if block.get("type") == "text"), -1)
        if index < 0:
            return None
        text = str(content[index].get("text") or "")
    match = re.fullmatch(r"/skill:([A-Za-z0-9._-]+)(?:\s+(.*))?", text, re.DOTALL)
    if not match:
        return None
    name, rest = match.groups()
    path = await asyncio.to_thread(
        resolve_skill_markdown_path,
        name,
        project_cwd=spec.project_cwd,
        data_root=spec.data_root,
        state_dir=spec.connection.state_dir if spec.connection else None,
    )
    return SkillInvocation(name, rest or "", path, index)


async def expand_skill_prompt(content: Content, spec: EngineSessionSpec) -> Content:
    """Give engines without a native /skill: trigger an explicit instruction."""
    skill = await parse_skill_invocation(content, spec)
    if not skill:
        return content
    instruction = (
        f"Follow the instructions at: {skill.path}"
        if skill.path
        else f'Use the "{skill.name}" skill to handle this request.'
    )
    prefix = f"{skill.rest}\n\n" if skill.rest else ""
    return skill.replace_text(content, f'{prefix}[The user invoked skill "{skill.name}". {instruction}]')
