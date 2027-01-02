import asyncio
import json
import sys
from pathlib import Path

import pytest

from lib.agent.skill_manager import SkillManager
from lib.db.models.agent import Agent
from lib.infra.api_errors import UnprocessableError
from lib.project.project_manager import ProjectManager
from server.agent_runtime.driver import EngineInputNotSentError, EngineSessionSpec, SkillReference
from server.agent_runtime.drivers import codex
from server.agent_runtime.drivers.acp import AcpSessionHandle
from server.agent_runtime.drivers.claude_code import ClaudeCodeSessionHandle
from server.agent_runtime.drivers.pi import PiSessionHandle
from server.agent_runtime.skill_discovery import SkillDiscovery
from server.agent_runtime.slash_commands import resolve_skills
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


async def test_claude_plugins_settings_and_fresh(workspace, tmp_path):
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
    write_skill(config / "skills", "new")
    assert await discovery.snapshot("demo", agent) == rows
    assert "new" in {s["name"] for s in await discovery.snapshot("demo", agent, fresh=True)}


async def test_acp_before_turn_and_pi_commands_are_isolated(workspace, tmp_path, monkeypatch):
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
    handle = PiSessionHandle(spec=spec, cli_path=None)
    assert {"pi-project", "shared"} <= {r["name"] for r in await discovery.snapshot("demo", pi)}
    proc = CliProcess(())
    handle._process = proc
    commands = [
        {"source": "skill", "name": "skill:learn"},
        {"source": "extension", "name": "outline"},
        {
            "source": "skill",
            "name": "skill:outline",
            "sourceInfo": {"scope": "project", "path": "/project/outline/SKILL.md"},
        },
        {"source": "extension", "name": "arcreel-set-permission"},
        {"source": "extension", "name": "arcreel-verify-mcp"},
    ]
    proc.emit(type="response", id="skill-discovery", data={"commands": commands})
    proc.exit(0)
    await handle._read_stdout()
    rows = await discovery.snapshot("demo", pi)
    assert {r["name"] for r in rows if r["scope"] == "engine"} == {
        "learn",
        "outline",
        "compact",
    }
    assert {r["name"] for r in rows if r["kind"] == "command"} == {"outline", "compact"}
    skill = next(r for r in rows if r["name"] == "outline" and r["kind"] == "skill")
    assert skill["native_scope"] == "project"
    text = "检查 /skill:outline first\nsecond"
    refs = [SkillReference(skill_id=skill["skill_id"], start=3, end=17)]
    calls = []

    async def rpc(command):
        calls.append(command)

    monkeypatch.setattr(handle, "_rpc_command", rpc)
    await handle.send_message(text, message_uuid="selected", skills=resolve_skills(text, refs, rows, "pi"))
    await handle.send_message("/skill:outline first\nsecond\n\n检查", message_uuid="native")
    await handle.send_message("/outline", message_uuid="command")
    mid_no_args = "检查 /skill:outline"
    await handle.send_message(
        mid_no_args,
        message_uuid="mid-no-args",
        skills=resolve_skills(mid_no_args, [SkillReference(skill_id=skill["skill_id"], start=3, end=17)], rows, "pi"),
    )
    video = {"type": "video", "relative_path": "clip.mp4", "media_type": "video/mp4", "size_bytes": 12}
    await handle.send_message(
        [video, {"type": "text", "text": "/skill:outline"}],
        message_uuid="video-no-args",
        skills=resolve_skills(
            "/skill:outline", [SkillReference(skill_id=skill["skill_id"], start=0, end=14)], rows, "pi"
        ),
    )
    assert calls[0] == calls[1] == {"type": "prompt", "message": "/skill:outline first\nsecond\n\n检查"}
    assert calls[2]["message"] == "/outline"
    assert calls[3] == {"type": "prompt", "message": "/skill:outline 检查"}
    assert calls[4]["message"].startswith("/skill:outline ")
    assert "clip.mp4" in calls[4]["message"]
    with pytest.raises(EngineInputNotSentError):
        await handle.send_message(
            text,
            message_uuid="stale",
            skills=resolve_skills(text, refs, [{**skill, "path": "/other/outline/SKILL.md"}], "pi"),
        )
    assert len(calls) == 5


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


async def test_codex_disabled_overridden_global_does_not_hide_enabled_project(workspace, tmp_path, monkeypatch):
    from lib.agent.skill_files import Skill

    discovery, project = workspace
    global_mgr = SkillManager(discovery.pm)
    project_mgr = SkillManager(discovery.pm, "demo")
    body = {"SKILL.md": b"---\nname: demo\ndescription: Demo\n---\nBody\n"}
    await asyncio.to_thread(
        global_mgr.change, "install", "global", ["demo"], packages=[Skill("demo", body, "global", {})]
    )
    await asyncio.to_thread(
        project_mgr.change, "install", "project", ["demo"], packages=[Skill("demo", body, "project", {})]
    )
    await asyncio.to_thread(project_mgr.change, "toggle", "global", ["demo"], enabled=False)
    projected = (project / ".agents/skills/demo/SKILL.md").resolve()

    async def listing(*args, **kwargs):
        return {"data": [{"skills": [{"name": "demo", "path": str(projected), "scope": "repo"}]}]}

    monkeypatch.setattr(codex, "_require_codex_cli_path", lambda *a, **kw: sys.executable)
    monkeypatch.setattr(codex, "list_codex_skills", listing)
    agent = Agent(id=12, engine_kind="codex", state_dir=str(tmp_path / "codex-state"))
    rows = await discovery.snapshot("demo", agent, fresh=True)
    assert [r["name"] for r in rows if r["kind"] == "skill" and r["name"] == "demo"] == ["demo"]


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
    handle = ClaudeCodeSessionHandle(spec=spec, cli_path=None, limits_cache={})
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


async def test_skill_at_scan_limit_is_still_read(workspace, tmp_path, monkeypatch):
    discovery, _ = workspace
    config = tmp_path / "instance"
    root = config / "skills"
    write_skill(root, "inspect")
    original_iterdir = Path.iterdir

    def iterdir(path):
        if path == root:
            return iter([root / "inspect", *([root / ".ignored"] * 9999)])
        return original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    agent = Agent(id=1, engine_kind="claude_code", state_dir=str(config))
    assert "inspect" in {row["name"] for row in await discovery.snapshot("demo", agent)}


async def test_acp_client_roots_visibility_and_command_identity(workspace, tmp_path):
    discovery, project = workspace
    for root, name in [(".gemini/skills", "gemini"), (".gemini/config/skills", "agy"), (".agents/skills", "shared")]:
        write_skill(tmp_path / root, name)
        write_skill(tmp_path / root, "shared")
    write_skill(project / ".gemini/skills", "review")
    write_skill(project / ".gemini/skills", "disabled")
    write_skill(project / ".gemini/skills", "private", "false")
    (project / ".gemini/settings.json").write_text('{"skills":{"disabled":["disabled"]}}')
    gemini = Agent(id=6, engine_kind="acp", preset_id="gemini-cli-acp")
    spec = EngineSessionSpec("s", "demo", project, tmp_path, "default", connection=gemini)
    AcpSessionHandle(spec=spec)._handle_session_update(
        {"sessionUpdate": "available_commands_update", "availableCommands": [{"name": "review"}]}
    )
    rows = await discovery.snapshot("demo", gemini)
    assert [r["kind"] for r in rows if r["name"] == "review"] == ["command", "skill"]
    skills = {r["name"]: r for r in rows if r["kind"] == "skill"}
    assert "gemini" in skills
    assert not {"agy", "disabled", "private"} & skills.keys()
    assert skills["shared"]["path"] == str(tmp_path / ".agents/skills/shared/SKILL.md")
    agy = Agent(id=9, engine_kind="acp", preset_id="antigravity")
    other = await discovery.snapshot("demo", agy)
    names = {r["name"]: r for r in other}
    assert "agy" in names
    assert not {"gemini", "review"} & names.keys()
    assert names["shared"]["path"] == str(tmp_path / ".gemini/config/skills/shared/SKILL.md")
    ref = SkillReference(skill_id=skills["shared"]["skill_id"], start=0, end=7)
    with pytest.raises(UnprocessableError, match="skill_reference_invalid"):
        resolve_skills("/shared", [ref], other, "acp")
    selected = ref.model_copy(update={"skill_id": names["shared"]["skill_id"]})
    (target,) = resolve_skills("/shared", [selected], other, "acp")
    assert target.activation == "read_file"
    assert target.path == names["shared"]["path"]


@pytest.mark.parametrize("prefix", ["", "检查 🎬 "])
async def test_claude_user_only_skill_last_block_with_attachments(workspace, tmp_path, prefix):
    discovery, project = workspace
    agent = Agent(id=10, engine_kind="claude_code", state_dir=str(tmp_path / "state"))
    path = project / ".claude/skills/demo/SKILL.md"
    path.parent.mkdir()
    path.write_text(
        "---\nname: demo\ndescription: Test\ndisable-model-invocation: true\n---\nCLAUDE_MARK_4819 $ARGUMENTS"
    )
    rows = await discovery.snapshot("demo", agent)
    row = next(r for r in rows if r["name"] == "demo")
    assert row["user_only"]
    text = prefix + "/demo first\nsecond"
    start = len(prefix.encode("utf-16-le")) // 2
    refs = [SkillReference(skill_id=row["skill_id"], start=start, end=start + 5)]
    proc = CliProcess(())
    spec = EngineSessionSpec("s", "demo", project, tmp_path, "default", connection=agent)
    handle = ClaudeCodeSessionHandle(spec=spec, cli_path=None, limits_cache={})
    handle._process = proc
    image = {"type": "image", "source": {"data": "AA=="}}
    await handle.send_message(
        [image, {"type": "text", "text": text}],
        message_uuid="a",
        skills=resolve_skills(text, refs, rows, "claude_code"),
    )
    blocks = proc.written[-1]["message"]["content"]
    assert blocks == [
        image,
        *([{"type": "text", "text": prefix}] if prefix else []),
        {"type": "text", "text": "/demo first\nsecond"},
    ]
    path.write_text("---\nuser-invocable: false\n---\n")
    with pytest.raises(UnprocessableError, match="skill_reference_invalid"):
        resolve_skills(text, refs, await discovery.snapshot("demo", agent, fresh=True), "claude_code")


async def test_fresh_discovery_reflects_external_skill_markdown_edit(workspace, tmp_path):
    discovery, _project = workspace
    config = tmp_path / "ext-state"
    agent = Agent(id=15, engine_kind="claude_code", state_dir=str(config))
    skill_md = config / "skills/live-edit/SKILL.md"
    skill_md.parent.mkdir(parents=True)
    skill_md.write_text("---\nname: live-edit\ndescription: first: unquoted colon\n---\nBody\n", encoding="utf-8")

    rows = await discovery.snapshot("demo", agent, fresh=True)
    row = next(r for r in rows if r["name"] == "live-edit")
    assert row["description"] == "first: unquoted colon"

    skill_md.write_text("---\nname: live-edit\ndescription: second: updated text\n---\nBody\n", encoding="utf-8")
    rows = await discovery.snapshot("demo", agent, fresh=True)
    row = next(r for r in rows if r["name"] == "live-edit")
    assert row["description"] == "second: updated text"
