"""Project slash commands from the runtime profile and the selected engine."""

import asyncio
import hashlib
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
from lib.project.project_manager import ProjectManager
from server.agent_runtime.driver import EngineError, EngineSessionSpec
from server.agent_runtime.keyed_locks import KeyedLocks

type Row = dict[str, Any]
type Key = tuple[int | None, str, str | None]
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
    source = data["sourceInfo"] if isinstance(data.get("sourceInfo"), dict) else {}
    return {
        "name": name,
        "native_name": name,
        "native_scope": _text(source.get("scope") or data.get("scope")),
        "user_only": data.get("disable-model-invocation") is True or data.get("disableModelInvocation") is True,
        "scope": "engine",
        "kind": kind,
        "user_invocable": all(data.get(k) is not False for k in ("enabled", "userInvocable", "user_invocable")),
        "path": _text(source.get("path") or data.get("path")),
        "description": _text(data.get("description")),
        "title": _text(fields.get("displayName") or fields.get("title") or data.get("title")),
        "short_description": _text(
            fields.get("shortDescription")
            or fields.get("short_description")
            or data.get("short_description")
            or data.get("shortDescription")
        ),
    }


def _norm_path(value: str) -> str:
    if not value:
        return ""
    try:
        return str(Path(value).resolve())
    except OSError:
        return value


def cached_command_names(spec: EngineSessionSpec, *, engine: Literal["pi", "acp", "claude_code"]) -> set[str]:
    if spec.role == "probe":
        return set()
    agent_id = spec.agent_id or (spec.connection.id if spec.connection else None)
    rows = _commands.get((agent_id, str(spec.project_cwd), engine))
    if not rows:
        return set()
    return {"/" + row["name"] for row in rows if row.get("kind") == "command" and row.get("name")}


def record_commands(
    spec: EngineSessionSpec, commands: Any, *, engine: Literal["pi", "acp", "claude_code"], claude_skills: Any = None
) -> list[Row]:
    if spec.role == "probe" or not isinstance(commands, list):
        return []
    agent_id = spec.agent_id or (spec.connection.id if spec.connection else None)
    rows = []
    echoes = {name for name in claude_skills if isinstance(name, str)} if isinstance(claude_skills, list) else None
    for item in commands:
        legacy_echo = engine == "claude_code" and echoes is None and isinstance(item, str)
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            continue
        name = _text(item.get("name")).lstrip("/")
        if engine == "pi" and item.get("source") == "skill":
            row = _engine_row(name.removeprefix("skill:"), item)
            row["native_name"] = name
            rows.append(row)
            continue
        if name.lower() in UNSAFE_ENGINE_COMMANDS or (echoes and name in echoes):
            continue
        row = _engine_row(name, item, kind="command")
        if legacy_echo:
            row["possible_skill"] = True
        inputs = item.get("input")
        hint = _text(item.get("argumentHint") or item.get("argument_hint"))
        if not hint and isinstance(inputs, dict):
            hint = _text(inputs.get("hint"))
        if hint:
            row["argument_hint"] = hint
        rows.append(row)
    _commands[agent_id, str(spec.project_cwd), engine] = rows
    if len(_commands) > 128:
        _commands.pop(next(iter(_commands)))
    return rows


def _settings(path: Path) -> Row:
    try:
        if path.is_file() and path.stat().st_size <= 1_000_000:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return data
    except OSError, ValueError, RecursionError:
        pass
    return {}


def _claude_roots(config: Path, project: Path) -> tuple[list[tuple[Path, str]], Row]:
    roots = [(project / ".claude/skills", ""), (project / ".agents/skills", ""), (config / "skills", "")]
    overrides: Row = {}
    plugins: Row = {}
    for directory in (config, project / ".claude"):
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
    return roots, overrides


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


def _scan(roots: list[tuple[Path, str]], *, claude: bool = False) -> list[Row]:
    seen: set[Path] = set()
    rows = []
    remaining, budget = 10_000, 8_000_000

    def visit(directory: Path, prefix: str, depth: int) -> None:
        nonlocal remaining, budget
        if budget <= 0 or depth > 8:
            return
        try:
            real = directory.resolve(strict=True)
            if real in seen or not real.is_dir():
                return
            seen.add(real)
            path = real / "SKILL.md"
            if depth and path.is_file():
                if path.stat().st_size > min(1_000_000, budget):
                    return
                raw = path.read_bytes()
                budget -= len(raw)
                meta = _frontmatter(raw.decode("utf-8-sig"))
                flag = meta.get("user-invocable", True)
                name = directory.name if claude else _text(meta.get("name")) or directory.name
                row = _engine_row(prefix + name, meta)
                row["user_invocable"] = (
                    row["user_invocable"] and flag is not False and _text(flag).lower() not in {"no", "off", "false"}
                )
                row["path"] = str(path)
                rows.append(row)
                return
            if remaining <= 0 or (claude and depth):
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


def _acp_activation(agent: Agent) -> Literal["activate_skill", "read_file"] | None:
    binary = Path(agent.cli_path or "").stem.lower()
    if agent.preset_id in {"gemini", "gemini-cli-acp"} or binary == "gemini":
        return "activate_skill"
    if (
        agent.preset_id in {"antigravity", "antigravity-acp"}
        or binary in {"agy", "antigravity"}
        or (not agent.preset_id and not binary)
    ):
        return "read_file"
    return None


def _acp_skills(agent: Agent, project: Path, home: Path) -> tuple[list[Row], set[str]]:
    state = Path(agent.state_dir).expanduser() if agent.state_dir else home / ".gemini"
    shared = home / ".agents/skills"
    workspace = project / ".agents/skills"
    hidden = set()
    activation = _acp_activation(agent)
    if activation == "activate_skill":
        paths = [workspace, project / ".gemini/skills", shared, state / "skills"]
        for root in (state, project / ".gemini"):
            settings = _settings(root / "settings.json").get("skills")
            if isinstance(settings, dict):
                if settings.get("enabled") is False:
                    return [], {"*"}
                disabled = settings.get("disabled")
                if isinstance(disabled, list):
                    hidden.update(n.lower() for n in disabled if isinstance(n, str))
    elif activation == "read_file":
        paths = [workspace, project / ".agent/skills", state / "config/skills", shared]
        if agent.state_dir:
            paths.insert(1, state / "skills")
    else:
        paths = [workspace, shared]
    return _scan([(p, "") for p in paths]), hidden


async def _native(
    agent: Agent, binding: UpstreamApiBinding | None, project: Path, data_root: Path, cli_path: str | None, fresh: bool
) -> tuple[list[Row], set[str]]:
    from server.agent_runtime.drivers import claude_code, codex

    home = Path.home()
    kind = agent.engine_kind
    shared = home / ".agents/skills"
    if kind == "claude_code":
        config = await asyncio.to_thread(claude_code.CLAUDE_STATE.session_dir, binding or agent, data_root)
        roots, overrides = await asyncio.to_thread(_claude_roots, config or home / ".claude", project)
        rows = await asyncio.to_thread(_scan, roots, claude=True)
        for row in rows:
            if overrides.get(row["name"]) == "user-invocable-only":
                row["user_only"] = True
        return rows, {k for k, v in overrides.items() if v == "off"}
    if kind == "codex":
        state = await asyncio.to_thread(codex.CODEX_STATE.session_dir, binding or agent, data_root)
        try:
            binary = await asyncio.to_thread(
                codex._require_codex_cli_path, agent.cli_path or cli_path, data_root=data_root
            )
            env = await asyncio.to_thread(codex.CODEX_STATE.env, state)
            result = await codex.list_codex_skills(binary, env, project, fresh)
            data = result.get("data")
            if isinstance(data, list):
                return [
                    _engine_row(_text(item.get("name")), item)
                    for group in data
                    if isinstance(group, dict) and isinstance(group.get("skills"), list)
                    for item in group["skills"]
                    if isinstance(item, dict)
                ], set()
        except EngineError, OSError, ValueError, TimeoutError:
            pass
        paths = [project / ".agents/skills", (state or home / ".codex") / "skills", shared]
        # A fallback scan cannot establish whether Codex enabled a particular path.
        fallback = await asyncio.to_thread(_scan, [(p, "") for p in paths])
        return [{**row, "path": ""} for row in fallback], set()
    if kind == "acp":
        return await asyncio.to_thread(_acp_skills, agent, project, home)
    if kind == "pi":
        paths = [project / ".pi/skills", project / ".agents/skills", shared]
    else:
        return [], set()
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
        kind = agent.engine_kind if agent else None
        key = agent_id, project_name, kind
        async with self._locks.lock_for(str(key)):
            commands = _commands.get((agent_id, str(project), kind)) if agent else None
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

            def load_managed() -> list[Row]:
                return SkillManager(self.pm, project_name).list()

            managed = await run_sync_transaction(load_managed)
            rows, hidden = (
                await _native(agent, binding, project, self.pm.layout.root, cli_path, fresh) if agent else ([], set())
            )
            effective = {r["name"]: r for r in managed if r["effective"]}
            disabled_managed_names = {
                r["name"]
                for r in managed
                if (not r["enabled"] or not r["user_invocable"]) and r["name"] not in effective
            } | {n for n, r in effective.items() if not r["enabled"] or not r["user_invocable"]}
            disabled_managed_paths = {
                _norm_path(str(project / r["path"]))
                for r in managed
                if (not r["enabled"] or not r["user_invocable"]) and r["name"] not in effective and r.get("path")
            } | {
                _norm_path(str(project / r["path"]))
                for r in effective.values()
                if (not r["enabled"] or not r["user_invocable"]) and r.get("path")
            }
            if kind != "codex":
                hidden.update(disabled_managed_names)
            commands_by_name: dict[str, Row] = {}
            if kind in {"codex", "claude_code", "pi"}:
                compact = _engine_row("compact", {"description": "Compact the conversation history."}, kind="command")
                if kind != "codex":
                    compact["argument_hint"] = "[instructions]"
                commands_by_name["compact"] = compact

            # A name-only engine resolves the first source in its own search order.
            # Codex can address multiple sources independently by absolute path.
            skills: dict[tuple[str, str], Row] = {}
            seen: set[tuple[str, str]] = set()
            pi_reported = kind == "pi" and commands is not None
            if pi_reported:
                # The live RPC list is authoritative, including extension-provided skills.
                metadata = {(r["name"], _norm_path(r["path"])): r for r in rows}
                rows = []
                for item in commands or []:
                    source = metadata.get((item["name"], _norm_path(item["path"])))
                    if source and item["kind"] == "skill":
                        item = {
                            **item,
                            "user_invocable": item["user_invocable"] and source["user_invocable"],
                            "user_only": source["user_only"],
                        }
                    rows.append(item)
            else:
                rows = [*(commands or []), *rows]
            for row in rows:
                name = row["name"]
                if not re.fullmatch(r"[\w.:-]+(?:/[\w.:-]+)*", name):
                    continue
                if row["kind"] == "command":
                    if not row.get("possible_skill") or name not in hidden:
                        commands_by_name.setdefault(name, row)
                    continue
                path = _norm_path(row["path"])
                identity = (name, path if kind == "codex" else "")
                if identity in seen:
                    continue
                seen.add(identity)
                local = effective.get(name)
                local_path = _norm_path(str(project / local["path"])) if local and local.get("path") else ""
                claude_path = _norm_path(str(project / ".claude/skills" / name / "SKILL.md"))
                if local and (not path or path == local_path or (kind == "claude_code" and path == claude_path)):
                    invocable = bool(row["user_invocable"]) and bool(local["enabled"]) and bool(local["user_invocable"])
                    if not invocable and kind != "codex":
                        hidden.add(name)
                    row = {**row, **local, "path": path or local_path, "kind": "skill", "user_invocable": invocable}
                elif path:
                    row = {**row, "path": path}
                if kind == "codex" and (
                    path in disabled_managed_paths or (not path and name in disabled_managed_names)
                ):
                    continue
                if row["user_invocable"]:
                    skills[identity] = row.copy()

            for name, local in effective.items():
                if kind != "codex" and not pi_reported and (name, "") not in seen:
                    local_path = _norm_path(str(project / local["path"])) if local.get("path") else ""
                    skills[name, ""] = {
                        **local,
                        "path": local_path,
                        "kind": "skill",
                        "native_name": name,
                        "user_only": False,
                    }

            result = []
            for skill in skills.values():
                name = skill["name"]
                if name in hidden or (kind == "acp" and ("*" in hidden or name.lower() in hidden)):
                    continue
                if commands_by_name.get(name, {}).get("possible_skill"):
                    commands_by_name.pop(name)
                if kind == "pi" and not skill["native_name"].startswith("skill:"):
                    skill["native_name"] = "skill:" + name
                if name == "compact" or name in commands_by_name:
                    skill["trigger"] = "/skill:" + name
                if agent:
                    skill["engine_kind"] = kind
                    if kind == "acp":
                        skill["activation"] = _acp_activation(agent)
                    identity_data = [
                        str(project),
                        agent_id,
                        kind,
                        agent.preset_id,
                        agent.state_dir,
                        agent.cli_path,
                        skill["scope"],
                        skill["native_name"],
                        skill["path"],
                    ]
                    skill["skill_id"] = hashlib.sha256(json.dumps(identity_data).encode()).hexdigest()
                result.append(skill)
            result = [*commands_by_name.values(), *result]
            self._cache[key] = (time.monotonic() + 25, revision, commands, result)
            if len(self._cache) > 128:
                self._cache.pop(next(iter(self._cache)))
            return result
