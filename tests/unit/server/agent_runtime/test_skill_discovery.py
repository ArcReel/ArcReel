import asyncio
import json
import sys
from pathlib import Path

import pytest

from lib.agent.skill_manager import SkillManager
from lib.db.models.agent import Agent
from lib.project.project_manager import ProjectManager
from server.agent_runtime.driver import EngineInputNotSentError, EngineSessionSpec
from server.agent_runtime.drivers import codex
from server.agent_runtime.drivers.acp import AcpSessionHandle
from server.agent_runtime.drivers.claude_code import ClaudeCodeSessionHandle
from server.agent_runtime.drivers.pi import PiSessionHandle
from server.agent_runtime.skill_discovery import SkillDiscovery
from tests.unit.server.agent_runtime.cli_process_support import CliProcess


def write_skill(root, name, flag="true"):
    path = root / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {name}\ndescription: trigger: {name}\nuser-invocable: {flag}\n---\n")


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.delenv("ARCREEL_PROFILE_DIR")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    pm = ProjectManager(tmp_path / "data")
    project = pm.create_project("demo")
    return SkillDiscovery(pm), project


async def test_project_compact_skill_has_distinct_trigger_even_before_session(workspace):
    discovery, project = workspace
    path = project / ".agents/skills/compact/SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("---\nname: compact\ndescription: Shorten a script\nmetadata:\n  title: 精简脚本\n---\n")
    for agent in (None, Agent(id=8, engine_kind="pi")):
        rows = [r for r in await discovery.snapshot("demo", agent) if r["name"] == "compact"]
        assert [r["kind"] for r in rows] == (["command", "skill"] if agent else ["skill"])
        assert rows[-1]["trigger"] == "/skill:compact"
        assert rows[-1]["title"] == "精简脚本"


async def test_disabled_global_skill_cannot_be_resolved_from_source_or_mirror(workspace):
    from server.agent_runtime.slash_commands import parse_skill_invocation

    discovery, project = workspace
    pm = discovery.pm
    source = pm.layout.global_skills_dir / "compact/SKILL.md"
    source.parent.mkdir(parents=True)
    source.write_text("---\nname: compact\ndescription: Shorten a script\n---\n")
    manager = SkillManager(pm, "demo")
    agent = Agent(engine_kind="claude_code")
    spec = EngineSessionSpec("s", "demo", project, pm.layout.root, "default", connection=agent)
    await asyncio.to_thread(manager.change, "toggle", "global", ["compact"], enabled=False)
    assert source.is_file()
    assert (await parse_skill_invocation("/skill:compact", spec)).path is None
    write_skill(project / ".claude/skills", "compact")
    assert (await parse_skill_invocation("/skill:compact", spec)).path is None
    await asyncio.to_thread(manager.change, "toggle", "global", ["compact"], enabled=True)
    assert (await parse_skill_invocation("/skill:compact", spec)).path == project / ".agents/skills/compact/SKILL.md"


async def test_claude_plugins_settings_and_fresh(workspace, tmp_path):
    from server.agent_runtime.slash_commands import resolve_skill_markdown_path

    discovery, project = workspace
    config = tmp_path / "instance"
    agent = Agent(id=1, engine_kind="claude_code", state_dir=str(config))
    for flag in ("true", "false", "yes", "no", "on", "off"):
        write_skill(config / "skills", "flag-" + flag, flag)
    plugin = config / "plugins/cache/shop/tool/1"
    write_skill(plugin / "skills", "inspect")
    (config / "plugins/installed_plugins.json").write_text(
        json.dumps(
            {"plugins": {"tool@shop": [{"installPath": str(plugin)}], "other@shop": [{"installPath": str(plugin)}]}}
        )
    )
    (config / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"tool@shop": True}, "skillOverrides": {"flag-on": "off"}})
    )
    (project / ".claude/settings.local.json").write_text(json.dumps({"skillOverrides": {"flag-yes": "off"}}))
    rows = await discovery.snapshot("demo", agent)
    assert {r["name"] for r in rows if r["scope"] == "engine"} == {"flag-true", "tool:inspect", "compact"}
    for name in ("flag-true", "flag-on", "flag-yes", "flag-false"):
        path = resolve_skill_markdown_path(
            name, project_cwd=project, engine_kind="claude_code", env_overrides={"CLAUDE_CONFIG_DIR": str(config)}
        )
        assert path == (config / f"skills/{name}/SKILL.md" if name == "flag-true" else None)
    write_skill(config / "skills", "new")
    assert await discovery.snapshot("demo", agent) == rows
    assert "new" in {s["name"] for s in await discovery.snapshot("demo", agent, fresh=True)}


async def test_acp_before_turn_and_pi_commands_are_isolated(workspace, tmp_path):
    discovery, project = workspace
    agent = Agent(id=1, engine_kind="acp", state_dir=str(tmp_path / "state"))
    write_skill(tmp_path / "state/skills", "state")
    write_skill(tmp_path / ".agents/skills", "shared")
    write_skill(project / ".pi/skills", "pi-project")
    spec = EngineSessionSpec("s", "demo", project, tmp_path, "default", connection=agent)
    await discovery.snapshot("demo", agent)
    AcpSessionHandle(spec=spec)._handle_session_update(
        {
            "update": {
                "sessionUpdate": "available_commands_update",
                "availableCommands": [{"name": "early", "description": "Hello"}],
            }
        }
    )
    rows = await discovery.snapshot("demo", agent)
    assert {r["name"] for r in rows if r["scope"] == "engine"} == {"early", "state", "shared"}
    pi = Agent(id=2, engine_kind="pi")
    spec.connection = pi
    handle = PiSessionHandle(spec=spec, cli_path=None, cli_manager=object())
    proc = CliProcess(())
    handle._process = proc
    commands = [
        {"source": "skill", "name": "skill:learn"},
        {"source": "extension", "name": "outline"},
        {"source": "extension", "name": "arcreel-set-permission"},
        {"source": "extension", "name": "arcreel-verify-mcp"},
    ]
    proc.emit(type="response", id="skill-discovery", data={"commands": commands})
    proc.exit(0)
    await handle._read_stdout()
    rows = await discovery.snapshot("demo", pi)
    assert {r["name"] for r in rows if r["scope"] == "engine"} == {
        "learn",
        "pi-project",
        "shared",
        "outline",
        "compact",
    }
    assert {r["name"] for r in rows if r["kind"] == "command"} == {"outline", "compact"}


async def test_codex_rpc_dedup_and_disabled_invalidation(workspace, tmp_path, monkeypatch):
    discovery, project = workspace
    agent = Agent(id=3, engine_kind="codex", state_dir=str(tmp_path / "instance"))
    frames = []

    async def spawn(*args, **kwargs):
        assert args[1:] == ("app-server", "--stdio")
        assert kwargs["env"]["CODEX_HOME"] == agent.state_dir
        proc = CliProcess(args)

        def receive(raw):
            frame = json.loads(raw)
            frames.append(frame)
            if "id" in frame:
                proc.emit(
                    id=frame["id"],
                    result={
                        "data": [
                            {
                                "skills": [
                                    {"name": "skill-creator"},
                                    {"name": "blocked", "enabled": False},
                                    {"name": "extra", "interface": {"displayName": "Extra"}},
                                ]
                            }
                        ]
                    },
                )

        proc.stdin.write.side_effect = receive
        return proc

    monkeypatch.setattr(codex, "spawn_cli", spawn)
    monkeypatch.setattr(codex, "_require_codex_cli_path", lambda *a, **kw: sys.executable)
    rows = await discovery.snapshot("demo", agent, fresh=True)
    assert [r["scope"] for r in rows if r["name"] == "skill-creator"] == ["builtin"]
    assert [r["title"] for r in rows if r["scope"] == "engine" and r["kind"] == "skill"] == ["Extra"]
    (compact,) = [r for r in rows if r["kind"] == "command"]
    assert compact["name"] == "compact"
    assert "argument_hint" not in compact
    assert [f["method"] for f in frames] == ["initialize", "initialized", "skills/list"]
    assert frames[-1]["params"] == {"cwds": [str(project)], "forceReload": True}
    manager = SkillManager(discovery.pm, "demo")
    await asyncio.to_thread(manager.change, "toggle", "builtin", ["skill-creator"], enabled=False)
    assert "skill-creator" not in {r["name"] for r in await discovery.snapshot("demo", agent)}
    assert frames[-1]["params"]["forceReload"] is False


async def test_codex_timeout_fallback(workspace, tmp_path, monkeypatch):
    discovery, _ = workspace
    agent = Agent(id=4, engine_kind="codex", state_dir=str(tmp_path / "instance"))
    write_skill(tmp_path / "instance/skills/.system", "system")

    async def timeout(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(codex, "_require_codex_cli_path", lambda *a, **kw: sys.executable)
    monkeypatch.setattr(codex, "list_codex_skills", timeout)
    assert "system" in {s["name"] for s in await discovery.snapshot("demo", agent)}


@pytest.mark.parametrize("field", ["slash_commands", "commands"])
async def test_claude_init_filters_tui_and_preserves_skills(workspace, tmp_path, field):
    discovery, project = workspace
    agent = Agent(id=5, engine_kind="claude_code", state_dir=str(tmp_path / "state"))
    write_skill(project / ".claude/skills", "inspect")
    spec = EngineSessionSpec("s", "demo", project, tmp_path, "default", connection=agent)
    handle = ClaudeCodeSessionHandle(spec=spec, cli_path=None, limits_cache={}, cli_manager=object())
    proc = CliProcess(())
    handle._process = proc
    await discovery.snapshot("demo", agent)
    with pytest.raises(EngineInputNotSentError):
        await handle.send_message("/compact keep notes", message_uuid="bad", priority="now")
    await handle.send_message("/compact", message_uuid="good")
    assert [f["message"]["content"] for f in proc.written] == ["/compact"]
    commands = ["skill-creator", "inspect", "compact", "/model", "QUIT", "mcp", "reload-plugins", {"name": "review"}]
    proc.emit(type="system", subtype="init", **{field: commands})
    proc.exit(0)
    await handle._read_stdout()
    rows = await discovery.snapshot("demo", agent)
    assert {r["name"] for r in rows if r["kind"] == "command"} == {"compact", "review"}
    assert [(r["scope"], r["kind"]) for r in rows if r["name"] == "skill-creator"] == [("builtin", "skill")]
    assert [r["kind"] for r in rows if r["name"] == "inspect"] == ["skill"]
    assert next(r for r in rows if r["name"] == "compact")["argument_hint"]


async def test_acp_only_offers_reported_safe_commands(workspace, tmp_path):
    discovery, project = workspace
    agent = Agent(id=7, engine_kind="acp")
    spec = EngineSessionSpec("s", "demo", project, tmp_path, "default", connection=agent)
    handle = AcpSessionHandle(spec=spec)
    assert not any(r["kind"] == "command" for r in await discovery.snapshot("demo", agent))
    handle._handle_session_update(
        {
            "update": {
                "sessionUpdate": "available_commands_update",
                "availableCommands": [{"name": "new"}, {"name": "/compact", "input": {"hint": "[focus]"}}],
            }
        }
    )
    (compact,) = [r for r in await discovery.snapshot("demo", agent) if r["kind"] == "command"]
    assert (compact["name"], compact["argument_hint"]) == ("compact", "[focus]")
