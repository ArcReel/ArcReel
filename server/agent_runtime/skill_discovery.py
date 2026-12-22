"""Project slash commands from the runtime profile and the selected engine."""

import asyncio
import json
import re
import time
from itertools import islice
from pathlib import Path
from typing import Any, Literal

import yaml

from lib.agent.pricing import UpstreamApiBinding
from lib.agent.skill_manager import SkillManager
from lib.db.models.agent import Agent
from lib.infra.async_thread import run_sync_transaction
from lib.infra.data_root_layout import DataRootLayout
from lib.project.project_manager import ProjectManager
from server.agent_runtime.driver import EngineError, EngineSessionSpec
from server.agent_runtime.keyed_locks import KeyedLocks

type Row = dict[str, Any]
type Key = tuple[int | None, str]
_commands: dict[Key, list[Row]] = {}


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


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _engine_row(name: str, data: Row, *, kind: Literal["skill", "command"] = "skill") -> Row:
    interface = data.get("interface") or data.get("metadata")
    fields = interface if isinstance(interface, dict) else {}
    return {
        "name": name,
        "scope": "engine",
        "kind": kind,
        "user_invocable": True,
        "path": "",
        "description": _text(data.get("description")),
        "title": _text(fields.get("displayName") or fields.get("title") or data.get("title")),
        "short_description": _text(
            fields.get("shortDescription")
            or fields.get("short_description")
            or data.get("short_description")
            or data.get("shortDescription")
        ),
    }


def record_commands(spec: EngineSessionSpec, commands: Any, *, engine: Literal["pi", "acp", "claude_code"]) -> None:
    if spec.role == "probe" or not isinstance(commands, list):
        return
    agent_id = spec.agent_id or (spec.connection.id if spec.connection else None)
    rows = []
    for item in commands:
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            continue
        name = _text(item.get("name")).lstrip("/")
        if engine == "pi" and item.get("source") == "skill":
            rows.append(_engine_row(name.removeprefix("skill:"), item))
            continue
        if name.lower() in UNSAFE_ENGINE_COMMANDS:
            continue
        row = _engine_row(name, item, kind="command")
        inputs = item.get("input")
        hint = _text(item.get("argumentHint") or item.get("argument_hint"))
        if not hint and isinstance(inputs, dict):
            hint = _text(inputs.get("hint"))
        if hint:
            row["argument_hint"] = hint
        rows.append(row)
    _commands[agent_id, str(spec.project_cwd)] = rows
    if len(_commands) > 128:
        _commands.pop(next(iter(_commands)))


def _settings(path: Path) -> Row:
    try:
        if path.is_file() and path.stat().st_size <= 1_000_000:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return data
    except OSError, ValueError, RecursionError:
        pass
    return {}


def _claude_roots(config: Path, project: Path | None) -> tuple[list[tuple[Path, str]], set[str]]:
    roots = [(project / ".claude/skills", ""), (project / ".agents/skills", "")] if project else []
    roots.append((config / "skills", ""))
    overrides: Row = {}
    plugins: Row = {}
    for directory in (config, project / ".claude") if project else (config,):
        for filename in ("settings.json", "settings.local.json"):
            settings = _settings(directory / filename)
            rules = settings.get("skillOverrides")
            if isinstance(rules, dict) and all(
                v in ("on", "off", "name-only", "user-invocable-only") for v in rules.values()
            ):
                overrides.update(rules)
            enabled = settings.get("enabledPlugins")
            if isinstance(enabled, dict):
                plugins.update(enabled)
    installed = _settings(config / "plugins/installed_plugins.json").get("plugins")
    if isinstance(installed, dict):
        for key, records in sorted(installed.items()):
            if plugins.get(key) is not True:
                continue
            for record in records if isinstance(records, list) else [records]:
                if not isinstance(record, dict) or record.get("projectPath") not in (None, str(project)):
                    continue
                path = _text(record.get("installPath"))
                if path:
                    roots.append((Path(path) / "skills", key.partition("@")[0] + ":"))
    return roots, {k for k, v in overrides.items() if v == "off"}


def _frontmatter(text: str) -> Row:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    header = "\n".join(lines[1 : lines.index("---", 1)])
    try:
        data = yaml.safe_load(header)
    except yaml.YAMLError:
        # Some native CLIs accept unquoted colons in plain descriptions.
        header = re.sub(r"^(description:[ \t]+)([^'\"|>\n].*)$", lambda m: m[1] + json.dumps(m[2]), header, flags=re.M)
        data = yaml.safe_load(header)
    return data if isinstance(data, dict) else {}


def _user_invocable(meta: Row) -> bool:
    flag = meta.get("user-invocable", True)
    return flag is not False and _text(flag).lower() not in {"no", "off", "false"}


def _scan(roots: list[tuple[Path, str]], *, claude: bool = False) -> list[Row]:
    seen: set[Path] = set()
    rows = []
    remaining, budget = 10_000, 8_000_000

    def visit(directory: Path, prefix: str, depth: int) -> None:
        nonlocal remaining, budget
        if remaining <= 0 or budget <= 0 or depth > 8:
            return
        try:
            real = directory.resolve(strict=True)
            if real in seen or not real.is_dir():
                return
            seen.add(real)
            path = directory / "SKILL.md"
            if depth and path.is_file():
                if path.stat().st_size > min(1_000_000, budget):
                    return
                raw = path.read_bytes()
                budget -= len(raw)
                meta = _frontmatter(raw.decode("utf-8-sig"))
                if not _user_invocable(meta):
                    return
                name = directory.name if claude else _text(meta.get("name")) or directory.name
                rows.append(_engine_row(prefix + name, meta))
                return
            if claude and depth:
                return
            children = sorted(islice(directory.iterdir(), remaining))
            remaining -= len(children)
            for child in children:
                if not child.name.startswith(".") or child.name == ".system":
                    visit(child, prefix, depth + 1)
        except OSError, ValueError, RecursionError, yaml.YAMLError:
            return

    for root, prefix in roots:
        visit(root, prefix, 0)
    return rows


def _engine_skill_roots(kind: str | None, project: Path | None, state: Path | None) -> list[Path]:
    home = Path.home()
    shared = home / ".agents/skills"
    local = [project / ".agents/skills"] if project else []
    if kind == "codex":
        return [*local, (state or home / ".codex") / "skills", shared]
    if kind == "acp":
        return ([state / "skills"] if state else []) + [home / ".gemini/config/skills", shared, *local]
    if kind == "pi":
        return [home / ".pi/agent/skills", shared] + ([project / ".pi/skills"] if project else []) + local
    return []


def resolve_skill_markdown_path(
    name: str,
    *,
    project_cwd: Path | None,
    data_root: Path | None = None,
    state_dir: str | Path | None = None,
    engine_kind: str | None = None,
    env_overrides: dict[str, str] | None = None,
) -> Path | None:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", name) or ".." in name or name == ".":
        return None
    if engine_kind == "claude_code" and not state_dir and env_overrides:
        state_dir = env_overrides.get("CLAUDE_CONFIG_DIR")
    state = Path(state_dir).expanduser() if state_dir else None
    if engine_kind == "claude_code":
        candidates, hidden = _claude_roots(state or Path.home() / ".claude", project_cwd)
        if name in hidden:
            return None
        roots = [root for root, prefix in candidates if not prefix]
    else:
        roots = _engine_skill_roots(engine_kind, project_cwd, state)
    global_root = DataRootLayout(data_root).global_skills_dir if data_root else None
    path = SkillManager.resolve_invocable_path(name, project_cwd, global_root, roots)
    try:
        if path is None or path.stat().st_size > 1_000_000:
            return None
        meta = _frontmatter(path.read_text(encoding="utf-8-sig"))
    except OSError, ValueError, RecursionError, yaml.YAMLError:
        return None
    return path if _user_invocable(meta) else None


async def _native(
    agent: Agent, binding: UpstreamApiBinding | None, project: Path, data_root: Path, cli_path: str | None, fresh: bool
) -> tuple[list[Row], set[str]]:
    from server.agent_runtime.drivers import claude_code, codex

    home = Path.home()
    kind = agent.engine_kind
    if kind == "claude_code":
        config = await asyncio.to_thread(claude_code._session_config_dir, agent, binding, data_root)
        roots, disabled = await asyncio.to_thread(_claude_roots, config or home / ".claude", project)
        return await asyncio.to_thread(_scan, roots, claude=True), disabled
    if kind == "codex":
        state = await asyncio.to_thread(codex._session_codex_home, agent, binding, data_root)
        try:
            binary = await asyncio.to_thread(
                codex._require_codex_cli_path, agent.cli_path or cli_path, data_root=data_root, project_cwd=project
            )
            env = await asyncio.to_thread(codex._codex_env, state)
            result = await codex.list_codex_skills(binary, env, project, fresh)
            data = result.get("data")
            if isinstance(data, list) and data:
                return [
                    _engine_row(_text(item.get("name")), item)
                    for group in data
                    if isinstance(group, dict) and isinstance(group.get("skills"), list)
                    for item in group["skills"]
                    if isinstance(item, dict)
                    and item.get("enabled") is not False
                    and item.get("userInvocable") is not False
                    and item.get("user_invocable") is not False
                ], set()
        except EngineError, OSError, ValueError, TimeoutError:
            pass
    elif kind == "acp" and agent.state_dir:
        state = await asyncio.to_thread(Path(agent.state_dir).expanduser)
    else:
        state = None
    paths = _engine_skill_roots(kind, project, state)
    return await asyncio.to_thread(_scan, [(p, "") for p in paths]), set()


class SkillDiscovery:
    def __init__(self, pm: ProjectManager):
        self.pm = pm
        self._cache: dict[Key, tuple[float, int, list[Row] | None, list[Row]]] = {}
        self._locks = KeyedLocks()

    async def snapshot(
        self,
        project_name: str,
        agent: Agent | None,
        binding: UpstreamApiBinding | None = None,
        cli_path: str | None = None,
        *,
        fresh: bool = False,
    ) -> list[Row]:
        project = await asyncio.to_thread(self.pm.get_project_path, project_name)
        agent_id = agent.id if agent else None
        key = agent_id, project_name
        async with self._locks.lock_for(str(key)):
            commands = _commands.get((agent_id, str(project))) if agent else None
            cached = self._cache.get(key)
            revision = SkillManager.revision
            if (
                not fresh
                and cached
                and cached[0] > time.monotonic()
                and cached[1] == revision
                and cached[2] is commands
            ):
                return cached[3]

            def local() -> list[Row]:
                return SkillManager(self.pm, project_name).list()

            managed = await run_sync_transaction(local)
            rows, hidden = (
                await _native(agent, binding, project, self.pm.layout.root, cli_path, fresh) if agent else ([], set())
            )
            skills_by_name: dict[str, Row] = {
                s["name"]: {**s, "kind": "skill"}
                for s in managed
                if s["effective"] and s["enabled"] and s["user_invocable"] and s["name"] not in hidden
            }
            hidden.update(s["name"] for s in managed if not s["enabled"] or not s["user_invocable"])
            commands_by_name: dict[str, Row] = {}
            if agent and agent.engine_kind in {"codex", "claude_code", "pi"}:
                compact = _engine_row("compact", {"description": "Compact the conversation history."}, kind="command")
                if agent.engine_kind != "codex":
                    compact["argument_hint"] = "[instructions]"
                commands_by_name["compact"] = compact

            candidates: list[Row] = [*rows, *(commands or [])]
            for row in sorted(candidates, key=lambda item: item["kind"] == "command"):
                name = row["name"]
                if not re.fullmatch(r"[\w.:-]+(?:/[\w.:-]+)*", name):
                    continue
                if row["kind"] == "skill":
                    if name not in hidden:
                        skills_by_name.setdefault(name, row.copy())
                # Claude echoes skills as commands. The bare /compact trigger belongs to the engine.
                elif name == "compact" or (name not in skills_by_name and name not in hidden):
                    commands_by_name.setdefault(name, row)

            for name, skill in skills_by_name.items():
                if name == "compact" or name in commands_by_name:
                    skill["trigger"] = f"/skill:{name}"
            result = [*commands_by_name.values(), *skills_by_name.values()]
            self._cache[key] = (time.monotonic() + 25, revision, commands, result)
            if len(self._cache) > 128:
                self._cache.pop(next(iter(self._cache)))
            return result
