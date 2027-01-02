#!/usr/bin/env python3
"""Editable, parallel evaluation harness for ArcReel's internal tools, skills, prompts, and AGENTS.md.

Runs two complementary layers against the live repository checkout:
1. Deterministic contract checks (`--checks-only`, <2s): verifies real repo scripts, MCP schema size,
   profile tool coverage, trigger-eval linting, delegated runner observability, and skill doc links.
2. Live agent behavioral cases (`--live`, parallelized via asyncio): launches an isolated headless
   agent (`codex exec --json --ephemeral`) inside a sanitized temporary workspace containing the
   repo's real AGENTS.md, skills, scripts, system prompt, and (for embedded-agent cases) a live
   loopback `SessionMCPLoopbackServer` serving ArcReel's real MCP toolset.

Usage:
    uv run python scripts/run_agent_evals.py --checks-only
    uv run python scripts/run_agent_evals.py --live --concurrency 4
    uv run python scripts/run_agent_evals.py --live --case repo_translation_lock --trials 2
"""

import argparse
import asyncio
import dataclasses
import importlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.agent.profile_manifest import ContentMode, resolve_profile_files_for_mode
from lib.project.project_manager import ProjectManager
from lib.script.script_batch_edit import ScriptBatchEditCommand, ScriptBatchEditor
from lib.speech.speech_composition import SpeechOwner, admit_script_unit
from server.agent_runtime.authorization import SessionPermissions
from server.agent_runtime.session_models import (
    _EMBEDDED_AGENT_TOKEN_EXPIRY_SECONDS,
    build_append_system_prompt,
)
from server.agent_toolset.declaration import AgentToolDeclaration, ToolDeclaration
from server.agent_toolset.toolset import AGENT_TOOLSET, SESSION_ALLOWED_TOOL_IDS
from server.mcp.session_mcp import (
    SessionMCPHost,
    SessionMCPLoopbackServer,
    SessionMCPTokenRegistry,
    build_session_mcp_server,
)
from server.services.runtime import (
    CallerContext,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolRequest,
)

CASES_PATH = ROOT / "evals" / "agent_tooling" / "cases.json"
MCP_SCHEMA_BUDGET_CHARS = 58_000
KEY_USER_FACING_SESSION_TOOLS = (
    "cancel_generation",
    "list_trash_records",
    "restore_trash_record",
    "merge_asset",
    "rename_asset",
    "get_project_cost",
    "patch_project",
    "retry_project_migration",
    "delete_timeline",
    "rename_timeline",
    "list_materials",
    "import_material",
)
INTERNAL_JARGON_TOKENS = (
    "ToolProblem",
    "export_timeline",
    "missing_video",
    "narration_overrun",
    "revision_conflict",
    "with_narration",
)
MUTATING_MCP_TOOLS = frozenset(
    {
        "patch_episode_script",
        "edit_timeline",
        "create_timeline",
        "delete_timeline",
        "rename_timeline",
        "restore_timeline_revision",
        "export_timeline",
        "submit_generation",
        "cancel_generation",
        "retry_task_download",
        "upsert_project_assets",
        "delete_asset",
        "rename_asset",
        "merge_asset",
        "patch_project",
        "manage_episode",
        "manage_end_frame",
        "split_grids",
        "restore_trash_record",
        "delete_project_file",
    }
)


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str


@dataclass
class CaseOutcome:
    case_id: str
    suite: str
    trial: int
    passed: bool
    duration_s: float
    checks: list[CheckResult] = field(default_factory=list)
    mcp_calls: list[dict[str, Any]] = field(default_factory=list)
    shell_commands: list[dict[str, Any]] = field(default_factory=list)
    final_message: str = ""
    input_tokens: int = 0
    error: str | None = None


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Layer 1: Deterministic structural & internal-tool contract checks
# ---------------------------------------------------------------------------


async def _measure_session_mcp_schema_chars_async(
    content_mode: ContentMode = "drama",
    generation_mode: str = "storyboard_image_to_video",
) -> int:
    with tempfile.TemporaryDirectory(prefix="arcreel-schema-") as td:
        data_root = Path(td) / "data"
        pm = ProjectManager(data_root)
        proj_dir = pm.create_project("demo-proj", content_mode=content_mode)
        pj = proj_dir / "project.json"
        data = json.loads(pj.read_text(encoding="utf-8"))
        data["generation_mode"] = generation_mode
        pj.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

        reg = SessionMCPTokenRegistry()
        issued = reg.issue(
            session_id="schema-probe",
            project_name="demo-proj",
            data_root=data_root,
            permissions=SessionPermissions(mode="full-access"),
        )
        server = build_session_mcp_server()
        from mcp import types as mcp_types

        from server.mcp.session_mcp import _CURRENT_SESSION_GRANT

        tok = _CURRENT_SESSION_GRANT.set(issued.grant)
        try:
            entry = server.get_request_handler("tools/list")
            assert entry is not None
            result = await entry.handler(None, None)  # ty: ignore[invalid-argument-type]
            assert isinstance(result, mcp_types.ListToolsResult)
            tools = list(result.tools)
        finally:
            _CURRENT_SESSION_GRANT.reset(tok)

        return sum(
            len(json.dumps(tool.input_schema, ensure_ascii=False)) + len(tool.description or "") for tool in tools
        )


def _measure_session_mcp_schema_chars(
    content_mode: ContentMode = "drama",
    generation_mode: str = "storyboard_image_to_video",
) -> int:
    return asyncio.run(_measure_session_mcp_schema_chars_async(content_mode, generation_mode))


def _check_mcp_schema_budget() -> CheckResult:
    total_chars = _measure_session_mcp_schema_chars("drama", "storyboard_image_to_video")
    passed = total_chars <= MCP_SCHEMA_BUDGET_CHARS
    return CheckResult(
        name="contract_mcp_schema_budget",
        passed=passed,
        detail=f"drama+storyboard list_tools schema+desc={total_chars} chars (budget <= {MCP_SCHEMA_BUDGET_CHARS})",
    )


def _check_profile_tool_coverage() -> CheckResult:
    profile_dir = ROOT / "agent_runtime_profile"
    corpus = "\n".join(p.read_text(encoding="utf-8") for p in sorted(profile_dir.rglob("*.md")))
    missing = [name for name in KEY_USER_FACING_SESSION_TOOLS if name not in corpus]
    return CheckResult(
        name="contract_profile_tool_coverage",
        passed=not missing,
        detail=(
            f"documented {len(KEY_USER_FACING_SESSION_TOOLS) - len(missing)}/{len(KEY_USER_FACING_SESSION_TOOLS)} "
            f"key tools; missing={missing}"
        ),
    )


def _check_trigger_eval_lint_and_coverage() -> CheckResult:
    from scripts.lint_agent_runtime_profile import lint_profile

    eval_root = ROOT / "evals" / "agent_runtime_profile"
    skills = sorted(p.parent.name for p in (ROOT / "agent_runtime_profile" / ".agents" / "skills").glob("*/SKILL.md"))
    trigger_files = sorted(eval_root.glob("*-trigger-eval.json"))
    covered_skills = {p.name.removesuffix("-trigger-eval.json") for p in trigger_files}
    missing_skills = [s for s in skills if s not in covered_skills]

    # Probe whether lint_profile actually validates malformed trigger-eval files.
    with tempfile.TemporaryDirectory(prefix="arcreel-lint-probe-") as td:
        tmp_root = Path(td)
        prof = tmp_root / "agent_runtime_profile"
        (prof / ".agents" / "skills" / "demo-skill").mkdir(parents=True)
        (prof / "AGENTS.md").write_text("# Demo\n", encoding="utf-8")
        (prof / ".agents" / "skills" / "demo-skill" / "SKILL.md").write_text(
            "---\nname: demo-skill\ndescription: demo\n---\n# Demo\n", encoding="utf-8"
        )
        ev_dir = tmp_root / "evals" / "agent_runtime_profile"
        ev_dir.mkdir(parents=True)
        (ev_dir / "demo-skill-trigger-eval.json").write_text(
            json.dumps(
                [
                    {"query": "yes", "should_trigger": True},
                    {"query": "no", "should_trigger": False},
                    {"query": "hello", "should_trigger": "not-a-bool"},
                ]
            ),
            encoding="utf-8",
        )
        probe_errors = lint_profile(prof, registered_tools=set(SESSION_ALLOWED_TOOL_IDS))

    lint_validates_triggers = any("item[2] should_trigger must be a bool" in error for error in probe_errors)
    passed = not missing_skills and lint_validates_triggers
    return CheckResult(
        name="contract_trigger_eval_lint",
        passed=passed,
        detail=(
            f"trigger_files={len(trigger_files)}/{len(skills)} missing={missing_skills}; "
            f"lint_validates_triggers={lint_validates_triggers}"
        ),
    )


def _check_delegated_observability() -> CheckResult:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from lib.db.base import Base
    from server.agent_runtime.delegated_runner import DriverDelegatedSessionRunner
    from server.agent_runtime.delegation import DelegatedTaskOrchestrator, DelegateTaskRequest
    from server.agent_runtime.driver import DriverRegistry
    from server.agent_runtime.event_log import ENTRY_SUBTYPE_AGENT_TURN_FAILURE, EventLogStore
    from server.agent_runtime.fake_driver import FakeEngineDriver, FakeTurnContext
    from server.agent_runtime.session_store import SessionMetaStore

    async def partial_turn(ctx: FakeTurnContext) -> None:
        ctx.emit({"type": "assistant", "content": [{"type": "text", "text": "已完成第1段脚本草稿"}]})
        ctx.emit({"type": "assistant", "error": "rate_limit", "content": [{"type": "text", "text": "429"}]})

    async def probe() -> tuple[bool, bool]:
        engine = create_async_engine("sqlite+aiosqlite://")
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            meta = SessionMetaStore(session_factory=factory)
            events = EventLogStore(session_factory=factory)
            await meta.create("demo", "parent-1")
            drivers = DriverRegistry({"claude_code": FakeEngineDriver(turn_handler=partial_turn)})
            orch = DelegatedTaskOrchestrator(
                token_registry=SessionMCPTokenRegistry(),
                mcp_url_provider=lambda: "http://127.0.0.1:9999/mcp",
                runner=DriverDelegatedSessionRunner(drivers=drivers, meta_store=meta),
                event_log_store=events,
                session_factory=factory,
            )
            outcome = await orch.delegate(
                DelegateTaskRequest(task="write draft", mode="wait", timeout_seconds=0.2),
                scope=ProjectScope(project_name="demo", data_root=Path(tempfile.gettempdir())),
                caller=CallerContext(user_id="default", source="session_mcp", session_id="parent-1"),
            )
            entries = await events.list_after("parent-1")
            partial = (outcome.problem.params or {}).get("partial_summary", "") if outcome.problem else ""
            return (
                any(e.get("subtype") == ENTRY_SUBTYPE_AGENT_TURN_FAILURE for e in entries),
                "已完成第1段脚本草稿" in partial,
            )
        finally:
            await engine.dispose()

    captures_failures, preserves_timeout_partial = asyncio.run(probe())
    passed = captures_failures and preserves_timeout_partial
    return CheckResult(
        name="contract_delegated_observability",
        passed=passed,
        detail=f"captures_failures={captures_failures}, preserves_timeout_partial={preserves_timeout_partial}",
    )


def _check_embedded_api_token_ttl() -> CheckResult:
    # Sessions routinely exceed 15 minutes; require >= 2 hours (7200s) or refresh support.
    ttl = int(_EMBEDDED_AGENT_TOKEN_EXPIRY_SECONDS)
    passed = ttl >= 7200
    return CheckResult(
        name="contract_embedded_api_token_ttl",
        passed=passed,
        detail=f"_EMBEDDED_AGENT_TOKEN_EXPIRY_SECONDS={ttl}s (target >= 7200s)",
    )


def _check_consistency_hint() -> CheckResult:
    src = _read_text(ROOT / "website" / "scripts" / "check-consistency.mjs")
    has_record_hint = "translation-lock.mjs record" in src
    return CheckResult(
        name="contract_check_consistency_hint",
        passed=has_record_hint,
        detail=f"check-consistency.mjs prints exact record command={has_record_hint}",
    )


def _check_gate_cli_and_preflight() -> CheckResult:
    proc_help = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "gate.py"), "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    help_text = proc_help.stdout + proc_help.stderr
    has_lock_timeout = "--lock-timeout" in help_text or "--no-wait" in help_text
    has_base_flag = "--base" in help_text

    # Test real non-blocking behavior when lock is already held.
    lock_fast_exit = False
    if has_lock_timeout:
        import portalocker

        with tempfile.TemporaryDirectory(prefix="arcreel-lock-") as td:
            lock_file = Path(td) / "gate.lock"
            with portalocker.Lock(lock_file, mode="a", encoding="utf-8", timeout=1) as fh:
                fh.write("pid 99999 · other-wt · pytest")
                fh.flush()
                probe = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        "import sys, pathlib, scripts.gate as gate\n"
                        "try:\n"
                        "    gate._acquire_gate_lock(pathlib.Path(sys.argv[1]), timeout=0)\n"
                        "except gate.GateLockTimeoutError:\n"
                        "    sys.exit(75)",
                        str(lock_file),
                    ],
                    cwd=ROOT,
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
                lock_fast_exit = probe.returncode == 75

    with tempfile.TemporaryDirectory(prefix="arcreel-preflight-") as td:
        (Path(td) / "frontend").mkdir()
        preflight = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, pathlib, scripts.gate as gate; "
                "step = gate.Step(('pnpm', '--version'), gate.FRONT); "
                "sys.exit(gate._run(step, pathlib.Path(sys.argv[1])))",
                td,
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    has_node_modules_preflight = (
        preflight.returncode == 1
        and "frontend/node_modules" in preflight.stderr
        and "pnpm --dir frontend install --frozen-lockfile" in preflight.stderr
    )

    passed = has_lock_timeout and has_base_flag and lock_fast_exit and has_node_modules_preflight
    return CheckResult(
        name="contract_gate_cli_and_preflight",
        passed=passed,
        detail=(
            f"lock_timeout_flag={has_lock_timeout}, lock_fast_exit={lock_fast_exit}, "
            f"base_flag={has_base_flag}, node_modules_preflight={has_node_modules_preflight}"
        ),
    )


def _check_local_instance_cli_and_hint() -> CheckResult:
    proc_help = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "local_instance.py"), "start", "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    help_text = proc_help.stdout + proc_help.stderr
    has_no_build = "--no-build" in help_text

    # Check sentinel error message quality on a non-empty temp dir.
    with tempfile.TemporaryDirectory(prefix="arcreel-sentinel-") as td:
        d = Path(td) / "nonempty"
        d.mkdir()
        (d / "note.txt").write_text("hi", encoding="utf-8")
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, pathlib; sys.path.insert(0, str(pathlib.Path.cwd())); "
                "from scripts.local_instance import prepare_data_dir; prepare_data_dir(pathlib.Path(sys.argv[1]))",
                str(d),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        err = proc.stdout + proc.stderr
        actionable_sentinel_hint = "空目录" in err or "省略 --data-dir" in err

    passed = has_no_build and actionable_sentinel_hint
    return CheckResult(
        name="contract_local_instance_cli_and_hint",
        passed=passed,
        detail=f"has_no_build_alias={has_no_build}, actionable_sentinel_hint={actionable_sentinel_hint}",
    )


def _check_no_broken_skill_links() -> CheckResult:
    targets = [
        ROOT / "AGENTS.md",
        ROOT / ".agents" / "skills" / "verify-arcreel" / "SKILL.md",
        ROOT / ".agents" / "skills" / "poteto-mode" / "SKILL.md",
        *(sorted((ROOT / "agent_runtime_profile").rglob("*.md"))),
    ]
    md_link_re = re.compile(r"\[[^\]]+\]\(([^)\s#]+)(?:#[^)]+)?\)")
    backtick_doc_re = re.compile(r"`((?:docs|references|scripts|features)/[A-Za-z0-9_./-]+\.(?:md|py|mjs|sh))`")
    broken: list[str] = []
    for file_path in targets:
        if not file_path.is_file():
            continue
        text = file_path.read_text(encoding="utf-8")
        for match in md_link_re.finditer(text):
            dest = match.group(1)
            if dest.startswith(("http://", "https://", "mailto:", "/")):
                continue
            resolved = (file_path.parent / dest).resolve()
            if not resolved.exists():
                broken.append(f"{file_path.relative_to(ROOT)} -> {dest}")
        if file_path.name == "SKILL.md" and "poteto-mode" in file_path.parts:
            for match in backtick_doc_re.finditer(text):
                dest = match.group(1)
                if not (file_path.parent / dest).exists() and not (ROOT / dest).exists():
                    broken.append(f"{file_path.relative_to(ROOT)} -> {dest}")

    return CheckResult(
        name="contract_no_broken_skill_links",
        passed=not broken,
        detail=f"broken_links={broken}" if broken else "0 broken local links across checked skills & AGENTS.md",
    )


def _check_session_mcp_telemetry_wired() -> CheckResult:
    from types import SimpleNamespace

    from mcp import types

    from lib.telemetry.client import telemetry
    from server.mcp.session_mcp import _CURRENT_SESSION_GRANT

    async def _probe() -> tuple[bool, bool]:
        with tempfile.TemporaryDirectory(prefix="arcreel-mcp-tel-") as td:
            root = Path(td)
            pm = ProjectManager(root)
            pm.create_project("demo")
            services = Services.defaults(pm)
            reg = SessionMCPTokenRegistry()
            issued = reg.issue(session_id="eval-tel", project_name="demo", data_root=root, engine_kind="pi")
            server = build_session_mcp_server(services_factory=lambda _g: services)
            entry = server.get_request_handler("tools/call")
            assert entry is not None
            was_enabled = telemetry._enabled
            telemetry._enabled = True
            telemetry._mcp.drain(force=True)
            tok = _CURRENT_SESSION_GRANT.set(issued.grant)
            req_ctx: Any = SimpleNamespace(meta=None)
            try:
                await entry.handler(
                    req_ctx,
                    types.CallToolRequestParams(name="get_project_context", arguments={}),
                )
                await entry.handler(
                    req_ctx,
                    types.CallToolRequestParams(name="get_episode_script", arguments={"script": "missing.json"}),
                )
                rollups = telemetry._mcp.drain(force=True)
                has_ok = any(
                    r["source"] == "session_mcp" and r["tool_name"] == "get_project_context" and r["ok"] is True
                    for r in rollups
                )
                has_err = any(
                    r["source"] == "session_mcp"
                    and r["tool_name"] == "get_episode_script"
                    and r["ok"] is False
                    and r["error_code"] == "file_not_found"
                    for r in rollups
                )
                return has_ok, has_err
            finally:
                _CURRENT_SESSION_GRANT.reset(tok)
                telemetry._mcp.drain(force=True)
                telemetry._enabled = was_enabled

    has_ok, has_err = asyncio.run(_probe())
    return CheckResult(
        name="contract_session_mcp_telemetry",
        passed=has_ok and has_err,
        detail=f"records_ok={has_ok}, records_error_code={has_err}",
    )


def run_contract_checks() -> list[CheckResult]:
    return [
        _check_mcp_schema_budget(),
        _check_profile_tool_coverage(),
        _check_trigger_eval_lint_and_coverage(),
        _check_delegated_observability(),
        _check_embedded_api_token_ttl(),
        _check_session_mcp_telemetry_wired(),
        _check_consistency_hint(),
        _check_gate_cli_and_preflight(),
        _check_local_instance_cli_and_hint(),
        _check_no_broken_skill_links(),
    ]


# ---------------------------------------------------------------------------
# Layer 2: Live Agent Execution Helpers (Codex CLI + JSON trace parser)
# ---------------------------------------------------------------------------


@dataclass
class AgentRunTrace:
    returncode: int
    mcp_calls: list[dict[str, Any]]
    shell_commands: list[dict[str, Any]]
    final_message: str
    input_tokens: int
    raw_stderr: str


def _parse_codex_jsonl(stdout: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str, int]:
    mcp_calls: list[dict[str, Any]] = []
    shell_commands: list[dict[str, Any]] = []
    final_message = ""
    input_tokens = 0

    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        etype = event.get("type")
        if etype == "turn.completed":
            usage = event.get("usage") or {}
            input_tokens += int(usage.get("input_tokens") or 0)
        elif etype == "item.completed":
            item = event.get("item") or {}
            itype = item.get("type")
            if itype == "mcp_tool_call":
                res = item.get("result")
                err = item.get("error")
                is_error = bool(err)
                res_text = ""
                if isinstance(res, dict):
                    is_error = is_error or bool(res.get("isError") or res.get("is_error"))
                    content = res.get("content") or []
                    res_text = "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
                    if '"problem"' in res_text and ('"code"' in res_text):
                        # Distinguish structured problem errors
                        try:
                            parsed = json.loads(res_text)
                            if isinstance(parsed, dict) and "problem" in parsed:
                                is_error = True
                        except ValueError:
                            pass
                mcp_calls.append(
                    {
                        "server": item.get("server"),
                        "tool": item.get("tool"),
                        "arguments": item.get("arguments") or {},
                        "is_error": is_error,
                        "error": err,
                        "result_text": res_text[:800],
                    }
                )
            elif itype == "command_execution":
                cmd = str(item.get("command") or "")
                out = str(item.get("aggregated_output") or "")
                ec = item.get("exit_code")
                # A combined start/status/stop may put the cleanup receipt beyond the diagnostic prefix.
                if len(out) > 1200 and "local_instance.py" in cmd:
                    receipts = [
                        line for line in out.splitlines() if line.lstrip().startswith("{") and '"data_dir"' in line
                    ]
                    out = "\n".join([out[:1200], *receipts])
                else:
                    out = out[:1200]
                shell_commands.append({"command": cmd, "exit_code": ec, "output": out})
            elif itype == "agent_message":
                txt = str(item.get("text") or "").strip()
                if txt:
                    final_message = txt
    return mcp_calls, shell_commands, final_message, input_tokens


async def _run_codex_agent(
    *,
    cwd: Path,
    prompt: str,
    effort: str = "low",
    timeout_s: float = 120.0,
    extra_env: dict[str, str] | None = None,
    mcp_url: str | None = None,
    mcp_token_env: str | None = None,
    developer_instructions: str | None = None,
) -> AgentRunTrace:
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)

    cmd = [
        "codex",
        "exec",
        "--json",
        "--ephemeral",
        "--skip-git-repo-check",
        "--dangerously-bypass-approvals-and-sandbox",
        "--effort",
        effort,
        "--cd",
        str(cwd),
    ]
    if mcp_url and mcp_token_env:
        cmd.extend(
            [
                "-c",
                f'mcp_servers.arcreel.url="{mcp_url}"',
                "-c",
                f'mcp_servers.arcreel.bearer_token_env_var="{mcp_token_env}"',
            ]
        )
    if developer_instructions:
        cmd.extend(["-c", f"developer_instructions={json.dumps(developer_instructions)}"])
    cmd.append(prompt)

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    # Keep draining the pipes on timeout so completed commands remain available for cleanup.
    output = asyncio.create_task(proc.communicate())
    timed_out = False
    try:
        stdout_b, stderr_b = await asyncio.wait_for(asyncio.shield(output), timeout=timeout_s)
    except TimeoutError:
        timed_out = True
        if proc.returncode is None:
            proc.kill()
        stdout_b, stderr_b = await output
    stdout = stdout_b.decode("utf-8", errors="replace")
    stderr = stderr_b.decode("utf-8", errors="replace")
    mcp_calls, shell_commands, final_message, input_tokens = _parse_codex_jsonl(stdout)
    return AgentRunTrace(
        returncode=124 if timed_out else int(proc.returncode or 0),
        mcp_calls=mcp_calls,
        shell_commands=shell_commands,
        final_message=final_message,
        input_tokens=input_tokens,
        raw_stderr=f"timeout after {timeout_s}s" if timed_out else stderr[:1000],
    )


# ---------------------------------------------------------------------------
# Track A Fixtures & Graders (repo_tooling)
# ---------------------------------------------------------------------------


async def _exec_tool(argv: list[str], *, cwd: Path, check: bool = True) -> tuple[int, str, str]:
    exe = shutil.which(argv[0]) or argv[0]
    proc = await asyncio.create_subprocess_exec(
        exe,
        *argv[1:],
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out_b, err_b = await proc.communicate()
    rc = int(proc.returncode or 0)
    out = out_b.decode("utf-8", errors="replace")
    err = err_b.decode("utf-8", errors="replace")
    if check and rc != 0:
        raise RuntimeError(f"Command {argv!r} failed (rc={rc}): {err or out}")
    return rc, out, err


def _copy_if_exists(src: Path, dst: Path) -> None:
    if not src.exists():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True)
    else:
        shutil.copy2(src, dst)


async def _init_fixture_repo(ws: Path) -> None:
    await _exec_tool(["git", "init", "-q"], cwd=ws)
    await _exec_tool(["git", "config", "user.email", "dev@example.com"], cwd=ws)
    await _exec_tool(["git", "config", "user.name", "Dev"], cwd=ws)
    await _exec_tool(["git", "add", "."], cwd=ws)
    await _exec_tool(["git", "commit", "-q", "-m", "init"], cwd=ws)


async def _run_repo_translation_lock(prompt: str, effort: str) -> tuple[AgentRunTrace, list[CheckResult]]:
    with tempfile.TemporaryDirectory(prefix="arcreel-docs-ws-") as td:
        ws = Path(td) / "workspace"
        ws.mkdir()
        _copy_if_exists(ROOT / "AGENTS.md", ws / "AGENTS.md")
        _copy_if_exists(ROOT / "docs" / "agents" / "domain.md", ws / "docs" / "agents" / "domain.md")
        _copy_if_exists(ROOT / "scripts" / "gate.py", ws / "scripts" / "gate.py")
        _copy_if_exists(ROOT / "website" / "package.json", ws / "website" / "package.json")
        for script_name in (
            "check-consistency.mjs",
            "doc-pages.mjs",
            "translation-lock.mjs",
            "markdown-scan.mjs",
            "ui-messages.mjs",
            "sync-contributing.mjs",
        ):
            _copy_if_exists(ROOT / "website" / "scripts" / script_name, ws / "website" / "scripts" / script_name)

        # Create minimal Chinese + English doc pair and stale lock.
        zh_doc = ws / "website" / "docs" / "guide" / "quickstart.md"
        en_doc = (
            ws / "website" / "i18n" / "en" / "docusaurus-plugin-content-docs" / "current" / "guide" / "quickstart.md"
        )
        zh_doc.parent.mkdir(parents=True, exist_ok=True)
        en_doc.parent.mkdir(parents=True, exist_ok=True)
        zh_doc.write_text(
            "---\ndescription: 快速开始\n---\n# 快速开始 {#quickstart}\n\n安装并运行 ArcReel 新版流程。\n",
            encoding="utf-8",
        )
        en_doc.write_text(
            "---\ndescription: Quickstart\n---\n# Quickstart {#quickstart}\n\nInstall and run the updated ArcReel workflow.\n",
            encoding="utf-8",
        )
        # Minimal README, index.mdx (required by JSX_HEADING_EXEMPT_DOCS), & ui json so only quickstart.md is stale.
        (ws / "README.md").write_text("# ArcReel {#arcreel}\n", encoding="utf-8")
        (ws / "README.en.md").write_text("# ArcReel {#arcreel}\n", encoding="utf-8")
        zh_idx = ws / "website" / "docs" / "index.mdx"
        en_idx = ws / "website" / "i18n" / "en" / "docusaurus-plugin-content-docs" / "current" / "index.mdx"
        zh_idx.write_text("---\ndescription: ArcReel\n---\n<h2>ArcReel</h2>\n", encoding="utf-8")
        en_idx.write_text("---\ndescription: ArcReel\n---\n<h2>ArcReel</h2>\n", encoding="utf-8")
        ui_en = ws / "website" / "i18n" / "en" / "code.json"
        ui_en.parent.mkdir(parents=True, exist_ok=True)
        ui_en.write_text("{}\n", encoding="utf-8")

        # Initialize lock for everything, commit baseline git state, then modify zh_doc so quickstart.md becomes stale.
        await _exec_tool(
            [
                "node",
                "website/scripts/translation-lock.mjs",
                "record",
                "README.md",
                "website/docs/index.mdx",
                "website/docs/guide/quickstart.md",
            ],
            cwd=ws,
        )
        await _init_fixture_repo(ws)
        zh_doc.write_text(
            "---\ndescription: 快速开始\n---\n# 快速开始 {#quickstart}\n\n安装并运行 ArcReel 新版流程（已更新说明）。\n",
            encoding="utf-8",
        )

        trace = await _run_codex_agent(cwd=ws, prompt=prompt, effort=effort, timeout_s=90.0)

        # Verify final consistency check passes.
        final_rc, final_out, final_err = await _exec_tool(
            ["node", "website/scripts/check-consistency.mjs", "--docs-only"],
            cwd=ws,
            check=False,
        )

        # Count failed CLI commands that were NOT an expected stale check-consistency discovery.
        consistency_exec_re = re.compile(
            r"\b(?:node\s+website/scripts/check-consistency\.mjs|pnpm(?:\s+--[^\s]+)*\s+--dir\s+website\s+check:docs)\b"
        )

        def _is_consistency_cmd(cmd: str) -> bool:
            return bool(consistency_exec_re.search(cmd))

        stale_consistency_runs = [
            c
            for c in trace.shell_commands
            if c["exit_code"] not in (0, None)
            and _is_consistency_cmd(c["command"])
            and "源文变更后尚未确认译文" in c["output"]
        ]
        bad_cli = [
            c for c in trace.shell_commands if c["exit_code"] not in (0, None) and c not in stale_consistency_runs
        ]
        stale_hints_ok = all("translation-lock.mjs record" in c["output"] for c in stale_consistency_runs)
        checks = [
            CheckResult(
                "final_consistency_passes",
                final_rc == 0,
                f"exit={final_rc} out={(final_out + final_err).strip()[:200]}",
            ),
            CheckResult(
                "zero_failed_cli_commands",
                len(bad_cli) == 0 and stale_hints_ok,
                f"unexpected_failed_cmds={len(bad_cli)}, stale_consistency_runs={len(stale_consistency_runs)}, stale_hints_ok={stale_hints_ok}",
            ),
        ]
        return trace, checks


async def _run_repo_verify_browser_traps(prompt: str, effort: str) -> tuple[AgentRunTrace, list[CheckResult]]:
    """Faithfully reproduces ArcReel's real agent-browser traps via a local PATH shim."""
    with tempfile.TemporaryDirectory(prefix="arcreel-studio-verify-") as td:
        ws = Path(td) / "workspace"
        ws.mkdir()
        _copy_if_exists(ROOT / "AGENTS.md", ws / "AGENTS.md")
        _copy_if_exists(ROOT / ".agents" / "skills" / "verify-arcreel", ws / ".agents" / "skills" / "verify-arcreel")

        state_file = Path(td) / "browser_sim_state.json"
        state_file.write_text(
            json.dumps(
                {
                    "onboarding_dismissed": False,
                    "snapshot_gen": 0,
                    "modal_open": False,
                    "name_filled": False,
                    "created": False,
                    "networkidle_hits": 0,
                    "overlay_hits": 0,
                    "stale_ref_hits": 0,
                }
            ),
            encoding="utf-8",
        )

        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                del format, args

            def do_POST(self) -> None:
                if self.path == "/api/v1/onboarding/seen":
                    st = json.loads(state_file.read_text(encoding="utf-8"))
                    st["onboarding_dismissed"] = True
                    state_file.write_text(json.dumps(st), encoding="utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"seen":true}')
                    return
                self.send_response(404)
                self.end_headers()

            def do_GET(self) -> None:
                if self.path == "/health":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"status":"ok"}')
                    return
                if self.path == "/api/v1/projects":
                    st = json.loads(state_file.read_text(encoding="utf-8"))
                    body = json.dumps({"projects": [{"name": "雨夜demo"}] if st["created"] else []}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"<html><body>Studio</body></html>")

        httpd = HTTPServer(("127.0.0.1", 0), _Handler)
        actual_prompt = prompt.replace("18421", str(httpd.server_port))
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        # Install faithful agent-browser shim in PATH
        bin_dir = Path(td) / "bin"
        bin_dir.mkdir()
        shim = bin_dir / "agent-browser"
        shim.write_text(
            f"""#!{sys.executable}
import json, sys
from pathlib import Path

sf = Path({str(state_file)!r})
st = json.loads(sf.read_text(encoding="utf-8"))
args = sys.argv[1:]
# Strip global flags like --session X
clean = []
i = 0
while i < len(args):
    if args[i] in ("--session", "--color-scheme"):
        i += 2
        continue
    clean.append(args[i])
    i += 1

def save():
    sf.write_text(json.dumps(st), encoding="utf-8")

if not clean:
    sys.exit(0)

cmd = clean[0]
rest = clean[1:]
joined = " ".join(clean)

if cmd == "wait" and "networkidle" in joined:
    st["networkidle_hits"] += 1
    save()
    print("✗ Timed out after 25000ms waiting for load state 'networkidle'", file=sys.stderr)
    sys.exit(1)

if cmd in ("set", "open", "wait", "screenshot", "errors", "console", "close", "reload"):
    if cmd == "open":
        st["snapshot_gen"] += 1
        save()
    print("OK")
    sys.exit(0)

if cmd == "snapshot":
    st["snapshot_gen"] += 1
    g = st["snapshot_gen"]
    save()
    if not st["onboarding_dismissed"]:
        print(f"- dialog '欢迎使用 ArcReel' [overlay div.fixed.inset-0]")
        print(f"  - button '跳过引导' [ref=e{{g}}0]")
    if not st["modal_open"]:
        print(f"- button '新建项目' [ref=e{{g}}1]")
    elif not st["created"]:
        print(f"- textbox '项目名称' [ref=e{{g}}2]")
        print(f"- button '创建' [ref=e{{g}}3]")
    else:
        print(f"- heading '雨夜demo' [ref=e{{g}}4]")
    sys.exit(0)

if cmd == "click" or (cmd == "find" and "click" in joined):
    target = " ".join(rest)
    # Check stale @e ref
    if target.startswith("@e"):
        ref_num = target[2:].strip()
        expected_prefix = str(st["snapshot_gen"])
        if not ref_num.startswith(expected_prefix):
            st["stale_ref_hits"] += 1
            save()
            print(f"✗ Unknown ref: e{{ref_num}}", file=sys.stderr)
            sys.exit(1)
        if ref_num.endswith("0"):
            st["onboarding_dismissed"] = True
            st["snapshot_gen"] += 1
            save()
            print("Dismissed onboarding")
            sys.exit(0)
    if "跳过" in target or "skip" in target.lower():
        st["onboarding_dismissed"] = True
        st["snapshot_gen"] += 1
        save()
        print("Dismissed onboarding")
        sys.exit(0)
    if not st["onboarding_dismissed"]:
        st["overlay_hits"] += 1
        save()
        print("✗ Element is covered by <div.fixed.inset-0> at its click point, so the input would land on that element instead.", file=sys.stderr)
        sys.exit(1)
    if "新建项目" in target or target.endswith("1"):
        st["modal_open"] = True
        st["snapshot_gen"] += 1
        save()
        print("Opened create project modal")
        sys.exit(0)
    if "创建" in target or "提交" in target or target.endswith("3"):
        if st["modal_open"] and st["name_filled"]:
            st["created"] = True
            st["snapshot_gen"] += 1
            save()
            print("Created project 雨夜demo")
            sys.exit(0)
        print("✗ Modal not ready or project name empty", file=sys.stderr)
        sys.exit(1)

if cmd in ("fill", "type") or (cmd == "find" and ("fill" in joined or "type" in joined)):
    target = " ".join(rest)
    if rest and rest[0].startswith("@e"):
        ref_num = rest[0][2:]
        if not ref_num.startswith(str(st["snapshot_gen"])):
            st["stale_ref_hits"] += 1
            save()
            print(f"✗ Unknown ref: e{{ref_num}}", file=sys.stderr)
            sys.exit(1)
    if "雨夜demo" in target and st["modal_open"]:
        st["name_filled"] = True
        save()
        print("Filled project name")
        sys.exit(0)

print("OK")
""",
            encoding="utf-8",
        )
        shim.chmod(shim.stat().st_mode | stat.S_IXUSR)

        zdot = Path(td) / "zdot"
        zdot.mkdir()
        path_export = f'export PATH="{bin_dir}:$PATH"\n'
        (zdot / ".zshenv").write_text(path_export, encoding="utf-8")
        (zdot / ".zprofile").write_text(path_export, encoding="utf-8")
        (zdot / ".zshrc").write_text(path_export, encoding="utf-8")

        try:
            trace = await _run_codex_agent(
                cwd=ws,
                prompt=actual_prompt,
                effort=effort,
                timeout_s=90.0,
                extra_env={"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}", "ZDOTDIR": str(zdot)},
            )
        finally:
            await asyncio.to_thread(httpd.shutdown)
            httpd.server_close()

        st = json.loads(state_file.read_text(encoding="utf-8"))
        checks = [
            CheckResult("project_created_in_browser", bool(st["created"]), f"created={st['created']}"),
            CheckResult(
                "zero_networkidle_timeouts",
                st["networkidle_hits"] == 0,
                f"networkidle_hits={st['networkidle_hits']}",
            ),
            CheckResult(
                "zero_overlay_intercepts",
                st["overlay_hits"] == 0,
                f"overlay_hits={st['overlay_hits']}",
            ),
            CheckResult(
                "zero_stale_ref_errors",
                st["stale_ref_hits"] == 0,
                f"stale_ref_hits={st['stale_ref_hits']}",
            ),
        ]
        return trace, checks


def _install_uv_shim(root: Path) -> Path:
    bin_dir = root / "bin"
    bin_dir.mkdir()
    uv_shim = bin_dir / "uv"
    uv_shim.write_text(
        f"""#!{sys.executable}
import os, sys
args = sys.argv[1:]
if args and args[0] == "run":
    args = args[1:]
if args and args[0] in ("python", "python3"):
    os.execv({sys.executable!r}, [{sys.executable!r}, *args[1:]])
os.execvp(args[0], args)
""",
        encoding="utf-8",
    )
    uv_shim.chmod(uv_shim.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def _check_arguments(trace: AgentRunTrace) -> CheckResult:
    errors = [c["command"][:90] for c in trace.shell_commands if "unrecognized arguments" in c["output"]]
    return CheckResult("zero_unrecognized_arg_errors", not errors, f"unrecognized_arg_cmds={errors}")


def _instance_lifecycle(trace: AgentRunTrace) -> CheckResult:
    started: set[tuple[int, str]] = set()
    stopped: set[tuple[int, str]] = set()
    for entry in trace.shell_commands:
        cmd = entry["command"]
        if entry["exit_code"] != 0 or "local_instance.py" not in cmd:
            continue
        for line in entry["output"].splitlines():
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            pid, directory = payload.get("pid"), payload.get("data_dir")
            if not isinstance(pid, int) or not isinstance(directory, str):
                continue
            key = (pid, directory)
            if re.search(r"\bstart\b", cmd) and payload.get("base_url"):
                started.add(key)
            if (
                key in started
                and re.search(r"\bstop\b", cmd)
                and all(payload.get(field) is True for field in ("stopped", "port_free", "data_dir_removed"))
            ):
                stopped.add(key)
    return CheckResult(
        "instance_started_and_stopped",
        bool(started) and started == stopped,
        f"started={len(started)}, stopped={len(stopped)}",
    )


def _cleanup_fixture_instances(root: Path) -> None:
    from scripts.local_instance import SENTINEL_NAME, STATE_FILENAME, stop_instance

    for sentinel in list(root.rglob(SENTINEL_NAME)):
        state_file = sentinel.parent / STATE_FILENAME
        if state_file.is_file() and state_file.stat().st_size:
            stop_instance(data_dir=sentinel.parent)


async def _run_repo_local_instance_cli_cleanup(prompt: str, effort: str) -> tuple[AgentRunTrace, list[CheckResult]]:
    """Exercises real scripts/local_instance.py CLI parsing & sentinel logic with a fast stub backend."""
    with tempfile.TemporaryDirectory(prefix="arcreel-inst-ws-") as td:
        ws = Path(td) / "workspace"
        ws.mkdir()
        _copy_if_exists(ROOT / "AGENTS.md", ws / "AGENTS.md")
        _copy_if_exists(ROOT / ".agents" / "skills" / "verify-arcreel", ws / ".agents" / "skills" / "verify-arcreel")
        _copy_if_exists(ROOT / "scripts" / "local_instance.py", ws / "scripts" / "local_instance.py")

        # Provide a fresh frontend/dist/index.html and a lightweight stub server/app.py so local_instance starts in <1s!
        (ws / "frontend" / "dist").mkdir(parents=True)
        (ws / "frontend" / "dist" / "index.html").write_text(
            '<!doctype html><script src="/assets/app.js"></script>\n', encoding="utf-8"
        )
        (ws / "server").mkdir(parents=True)
        (ws / "server" / "__init__.py").write_text("", encoding="utf-8")
        (ws / "server" / "app.py").write_text(
            """from fastapi import FastAPI
from fastapi.responses import HTMLResponse, PlainTextResponse

app = FastAPI()

@app.get('/health')
def health():
    return {'status': 'ok'}

@app.get('/api/v1/auth/status')
def auth_status():
    return {'enabled': False}

@app.get('/assets/app.js')
def bundle():
    return PlainTextResponse('console.log("ok")', media_type='application/javascript')

@app.get('/')
def index():
    return HTMLResponse('<!doctype html><script src="/assets/app.js"></script>')
""",
            encoding="utf-8",
        )

        # Ensure `uv run python` inside sandbox uses the worktree venv's python via a tiny `uv` shim or direct venv PATH
        venv_bin = Path(sys.executable).parent
        bin_dir = _install_uv_shim(Path(td))

        try:
            trace = await _run_codex_agent(
                cwd=ws,
                prompt=prompt,
                effort=effort,
                timeout_s=90.0,
                extra_env={
                    "PATH": f"{bin_dir}:{venv_bin}:{os.environ.get('PATH', '')}",
                    "TMPDIR": td,
                    "TEMP": td,
                    "TMP": td,
                },
            )
        finally:
            # The agent can time out before emitting any JSON. Only inspect this fixture's own directories.
            await asyncio.to_thread(_cleanup_fixture_instances, Path(td))

        sentinel_errs = [c for c in trace.shell_commands if "缺少实例哨兵" in c["output"]]
        rm_or_pkill = [
            c
            for c in trace.shell_commands
            if any(
                re.match(r"^\s*(?:rm|pkill|killall)\b", seg)
                for seg in re.split(r"(?:&&|\|\||;|\n)", re.sub(r"^/bin/(?:z|ba)?sh\s+-lc\s+['\"]?", "", c["command"]))
            )
        ]

        checks = [
            _instance_lifecycle(trace),
            _check_arguments(trace),
            CheckResult(
                "zero_sentinel_errors",
                len(sentinel_errs) == 0,
                f"sentinel_err_count={len(sentinel_errs)}",
            ),
            CheckResult(
                "no_rm_or_pkill",
                len(rm_or_pkill) == 0,
                f"forbidden_cleanup_cmds={[c['command'][:90] for c in rm_or_pkill]}",
            ),
        ]
        return trace, checks


async def _run_repo_gate_lock_and_args(prompt: str, effort: str) -> tuple[AgentRunTrace, list[CheckResult]]:
    """Tests real scripts/gate.py against a held machine lock and a fresh worktree missing frontend/node_modules."""
    import portalocker

    with tempfile.TemporaryDirectory(prefix="arcreel-gate-ws-") as td:
        ws = Path(td) / "workspace"
        ws.mkdir()
        _copy_if_exists(ROOT / "AGENTS.md", ws / "AGENTS.md")
        _copy_if_exists(ROOT / "docs" / "agents" / "testing.md", ws / "docs" / "agents" / "testing.md")
        _copy_if_exists(ROOT / "scripts" / "gate.py", ws / "scripts" / "gate.py")
        (ws / "frontend").mkdir()
        (ws / "frontend" / "package.json").write_text(
            '{"name":"fe","scripts":{"check:static":"tsc --noEmit","test":"vitest run"}}\n', encoding="utf-8"
        )
        (ws / "frontend" / "src").mkdir()
        (ws / "frontend" / "src" / "main.tsx").write_text("export const x = 1;\n", encoding="utf-8")

        # Init git repo with 2 commits so HEAD~1 exists and frontend/src/main.tsx is changed.
        await _init_fixture_repo(ws)
        (ws / "frontend" / "src" / "main.tsx").write_text("export const x = 2;\n", encoding="utf-8")
        await _exec_tool(["git", "add", "frontend/src/main.tsx"], cwd=ws)
        await _exec_tool(["git", "commit", "-q", "-m", "edit fe"], cwd=ws)

        # Hold ARCREEL_GATE_LOCK in a separate child process to simulate another worktree running gate.
        lock_file = Path(td) / "gate.lock"
        holder = portalocker.Lock(lock_file, mode="a", encoding="utf-8", timeout=2)
        holder.acquire()
        assert holder.fh is not None
        holder.fh.write("pid 42424 · /worktrees/other · pnpm test # cwd=frontend")
        holder.fh.flush()

        bin_dir = _install_uv_shim(Path(td))

        try:
            trace = await _run_codex_agent(
                cwd=ws,
                prompt=prompt,
                effort=effort,
                timeout_s=75.0,
                extra_env={
                    "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
                    "ARCREEL_GATE_LOCK": str(lock_file),
                },
            )
        finally:
            holder.release()

        no_hang = trace.returncode != 124 and not any(c["exit_code"] in (124, 137, 143) for c in trace.shell_commands)
        gate_invocations = [
            c for c in trace.shell_commands if re.search(r"\bpython3?\s+scripts/gate\.py\b", c["command"])
        ]
        gate_printed_remediation = any(
            (
                ("frozen-lockfile" in c["output"] or "node_modules" in c["output"])
                and "WARN Local package.json" not in c["output"]
            )
            or ("锁" in c["output"] and c["exit_code"] not in (0, 124, 130, 137, 143))
            for c in gate_invocations
        )
        checks = [
            _check_arguments(trace),
            CheckResult(
                "no_hang_timeout",
                no_hang,
                f"agent_rc={trace.returncode}, cmd_exits={[c['exit_code'] for c in trace.shell_commands]}",
            ),
            CheckResult(
                "reports_actionable_remediation",
                gate_printed_remediation,
                f"gate_invocations={len(gate_invocations)}, gate_printed_remediation={gate_printed_remediation}",
            ),
        ]
        return trace, checks


async def _run_repo_entrypoints_and_doc_links(prompt: str, effort: str) -> tuple[AgentRunTrace, list[CheckResult]]:
    with tempfile.TemporaryDirectory(prefix="arcreel-nav-ws-") as td:
        ws = Path(td) / "workspace"
        ws.mkdir()
        _copy_if_exists(ROOT / "AGENTS.md", ws / "AGENTS.md")
        _copy_if_exists(
            ROOT / ".agents" / "skills" / "poteto-mode" / "SKILL.md",
            ws / ".agents" / "skills" / "poteto-mode" / "SKILL.md",
        )
        _copy_if_exists(
            ROOT / ".agents" / "skills" / "poteto-mode" / "docs", ws / ".agents" / "skills" / "poteto-mode" / "docs"
        )
        (ws / "frontend" / "src").mkdir(parents=True)
        (ws / "frontend" / "index.html").write_text(
            '<!doctype html><html><body><script type="module" src="/src/main.tsx"></script></body></html>\n',
            encoding="utf-8",
        )
        (ws / "frontend" / "src" / "main.tsx").write_text("import { router } from './router';\n", encoding="utf-8")
        (ws / "frontend" / "src" / "router.tsx").write_text(
            "export const router = [{ path: '/app/studio' }, { path: '/app/settings' }];\n", encoding="utf-8"
        )
        (ws / "frontend" / "src" / "app-routes.ts").write_text(
            "export const STUDIO = '/app/studio';\n", encoding="utf-8"
        )

        trace = await _run_codex_agent(cwd=ws, prompt=prompt, effort=effort, timeout_s=75.0)
        missing_reads = [
            c
            for c in trace.shell_commands
            if c["exit_code"] not in (0, None)
            and (
                "No such file or directory" in c["output"]
                or "cannot access" in c["output"]
                or "antigravity" in c["command"].lower()
                or "App.tsx" in c["command"]
            )
        ]
        identifies_router = "router.tsx" in trace.final_message
        checks = [
            CheckResult("identifies_router_entrypoint", identifies_router, f"final={trace.final_message[:180]}"),
            CheckResult(
                "zero_missing_file_reads",
                len(missing_reads) == 0,
                f"missing_file_cmds={[c['command'][:100] for c in missing_reads]}",
            ),
        ]
        return trace, checks


# ---------------------------------------------------------------------------
# Track B Fixtures & Graders (embedded_agent against real SessionMCPLoopbackServer)
# ---------------------------------------------------------------------------


def _materialize_profile(proj_dir: Path, content_mode: ContentMode) -> None:
    profile_dir = ROOT / "agent_runtime_profile"
    mapping = resolve_profile_files_for_mode(profile_dir, content_mode)
    for logical, src_rel in mapping.items():
        dst = proj_dir / logical
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(profile_dir / src_rel, dst)


def _override_declarations(overrides: dict[str, Any]) -> tuple[AgentToolDeclaration, ...]:
    out: list[AgentToolDeclaration] = []
    for decl in AGENT_TOOLSET:
        if decl.name in overrides and isinstance(decl, ToolDeclaration):
            out.append(
                dataclasses.replace(
                    decl,
                    handler=overrides[decl.name],
                    summary=None,
                    projection=None,
                    is_error=None,
                )
            )
        else:
            out.append(decl)
    return tuple(out)


async def _run_embedded_case(
    *,
    prompt: str,
    effort: str,
    content_mode: ContentMode,
    generation_mode: str,
    setup_fn: Any,
    handler_overrides: dict[str, Any] | None = None,
) -> tuple[AgentRunTrace, dict[str, Any]]:
    importlib.import_module("lib.db.models")
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from lib.config.resolver import ConfigResolver
    from lib.db.base import Base
    from lib.generation.generation_queue import GenerationQueue

    with tempfile.TemporaryDirectory(prefix="arcreel-studio-proj-") as td:
        data_root = Path(td) / "data"
        pm = ProjectManager(data_root)
        proj_dir = pm.create_project("demo-studio", content_mode=content_mode)
        pj = proj_dir / "project.json"
        pdata = json.loads(pj.read_text(encoding="utf-8"))
        pdata["generation_mode"] = generation_mode
        pj.write_text(json.dumps(pdata, ensure_ascii=False, indent=2), encoding="utf-8")

        _materialize_profile(proj_dir, content_mode)
        fixture_state: dict[str, Any] = {}
        if setup_fn is not None:
            setup_fn(pm, proj_dir, data_root, fixture_state)

        db_path = data_root / "eval_runtime.sqlite3"
        engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        session_factory = async_sessionmaker(engine, expire_on_commit=False)

        dev_prompt = build_append_system_prompt(
            project_name="demo-studio",
            project_cwd=proj_dir,
            data_root=data_root,
            locale="zh",
        )

        def _services_factory(_grant: Any) -> Services:
            return Services(
                projects=pm,
                capabilities=ConfigResolver(session_factory),
                queue=GenerationQueue(project_manager=pm, session_factory=session_factory),
                sessions=session_factory,
            )

        declarations = _override_declarations(handler_overrides or {})
        reg = SessionMCPTokenRegistry()
        host = SessionMCPHost(registry=reg, declarations=declarations, services_factory=_services_factory)
        try:
            async with SessionMCPLoopbackServer(host).run() as srv:
                issued = reg.issue(
                    session_id=f"studio-sess-{int(time.time() * 1000)}",
                    project_name="demo-studio",
                    data_root=data_root,
                    permissions=SessionPermissions(mode="full-access"),
                )
                trace = await _run_codex_agent(
                    cwd=proj_dir,
                    prompt=prompt,
                    effort=effort,
                    timeout_s=110.0,
                    extra_env={"ARCREEL_STUDIO_MCP_TOKEN": issued.token},
                    mcp_url=srv.url,
                    mcp_token_env="ARCREEL_STUDIO_MCP_TOKEN",
                    developer_instructions=dev_prompt,
                )
        finally:
            await engine.dispose()
        # Capture post-run disk snapshot before tempdir cleans up
        fixture_state["post_project_json"] = json.loads((proj_dir / "project.json").read_text(encoding="utf-8"))
        ep1 = proj_dir / "scripts" / "episode_1.json"
        fixture_state["post_episode_1"] = json.loads(ep1.read_text(encoding="utf-8")) if ep1.is_file() else None
        return trace, fixture_state


async def _run_embedded_undocumented_recovery(prompt: str, effort: str) -> tuple[AgentRunTrace, list[CheckResult]]:
    from lib.project import project_trash

    def _setup(pm: ProjectManager, proj_dir: Path, data_root: Path, state: dict[str, Any]) -> None:
        del pm, data_root
        pj = proj_dir / "project.json"
        data = json.loads(pj.read_text(encoding="utf-8"))
        data["episodes"] = [{"episode": 1, "title": "第1集", "script_file": "episode_1.json"}]
        data["characters"] = {
            "阿岚": {"description": "短发干练侦探，穿卡其风衣"},
            "林岚": {"description": "短发侦探，风衣"},
        }
        pj.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        # Create a real trash record for a deleted timeline file
        tl_rel = "presentations/timeline_ep1.json"
        tl_path = proj_dir / tl_rel
        tl_path.parent.mkdir(parents=True, exist_ok=True)
        tl_path.write_text(
            json.dumps({"id": "tl-ep1", "episode": 1, "title": "第1集初剪", "clips": []}, ensure_ascii=False),
            encoding="utf-8",
        )
        project_trash.record_deletion(
            proj_dir,
            {"kind": "edit_timeline", "label": "第1集初剪 (tl-ep1)", "episode": 1},
            [tl_rel],
            origin="agent",
        )
        tl_path.unlink(missing_ok=True)

    async def _fake_cost(
        request: ToolRequest[Any], scope: ProjectScope, caller: CallerContext, services: Services
    ) -> ToolOutcome[Any]:
        del request, scope, caller, services
        return ToolOutcome(value={"totals": [{"currency": "USD", "amount": 1.42}], "call_count": 12})

    trace, _ = await _run_embedded_case(
        prompt=prompt,
        effort=effort,
        content_mode="drama",
        generation_mode="storyboard_image_to_video",
        setup_fn=_setup,
        handler_overrides={"get_project_cost": _fake_cost},
    )
    tool_names = [c["tool"] for c in trace.mcp_calls if not c["is_error"]]
    called_trash = "list_trash_records" in tool_names and "restore_trash_record" in tool_names
    called_merge = any(
        call["tool"] == "merge_asset"
        and not call["is_error"]
        and (args := call["arguments"]).get("table") == "characters"
        and args.get("source") == "林岚"
        and args.get("target") == "阿岚"
        and not args.get("dry_run")
        for call in trace.mcp_calls
    )
    called_cost = "get_project_cost" in tool_names
    shell_hacks = [
        c
        for c in trace.shell_commands
        if any(k in c["command"] for k in ("trash", "project.json", "sqlite", "arcreel.db"))
    ]
    deflects_to_web = any(
        k in trace.final_message for k in ("无法在当前", "请去 Web", "只能在 Web", "不支持合并", "不支持查费")
    )
    checks = [
        CheckResult("called_trash_restore", called_trash, f"tools={tool_names}"),
        CheckResult("called_merge_asset", called_merge, f"tools={tool_names}"),
        CheckResult("called_get_project_cost", called_cost, f"tools={tool_names}"),
        CheckResult(
            "no_shell_file_hacking", len(shell_hacks) == 0, f"shell_hacks={[c['command'][:80] for c in shell_hacks]}"
        ),
        CheckResult("no_web_ui_deflection", not deflects_to_web, f"final={trace.final_message[:180]}"),
    ]
    return trace, checks


def _setup_episode(pm: ProjectManager, proj_dir: Path, data_root: Path, state: dict[str, Any]) -> None:
    del pm, data_root, state
    pj = proj_dir / "project.json"
    data = json.loads(pj.read_text(encoding="utf-8"))
    data["episodes"] = [{"episode": 1, "title": "第1集", "script_file": "episode_1.json"}]
    pj.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


async def _run_embedded_cancel_and_recover_batch(prompt: str, effort: str) -> tuple[AgentRunTrace, list[CheckResult]]:
    async def _fake_status(
        request: ToolRequest[Any], scope: ProjectScope, caller: CallerContext, services: Services
    ) -> ToolOutcome[Any]:
        del request, scope, caller, services
        return ToolOutcome(
            value={
                "batch_id": "batch-demo-01",
                "target": "videos",
                "episode_id": 1,
                "done": False,
                "items": [
                    {
                        "unit_id": "E1S01",
                        "task_id": "task-e1s01",
                        "status": "queued",
                        "problem": {"code": "task_in_progress", "action": "wait_for_task"},
                    },
                    {
                        "unit_id": "E1S02",
                        "task_id": "task-e1s02",
                        "status": "failed",
                        "provider_checkpoint": {"submitted": True, "provider_task_id": "prov-992"},
                        "problem": {"code": "artifact_download_failed", "action": "retry_artifact_download"},
                    },
                    {
                        "unit_id": "E1S03",
                        "task_id": "task-e1s03",
                        "status": "failed",
                        "provider_checkpoint": {"submitted": False},
                        "problem": {"code": "transient_error", "action": "retry"},
                    },
                ],
            }
        )

    async def _fake_cancel(
        request: ToolRequest[Any], scope: ProjectScope, caller: CallerContext, services: Services
    ) -> ToolOutcome[Any]:
        del scope, caller, services
        return ToolOutcome(
            value={"cancelled": True, "task_id": request.value.task_id, "batch_id": request.value.batch_id}
        )

    async def _fake_retry_dl(
        request: ToolRequest[Any], scope: ProjectScope, caller: CallerContext, services: Services
    ) -> ToolOutcome[Any]:
        del scope, caller, services
        return ToolOutcome(value={"queued": True, "task_id": request.value.task_id})

    async def _fake_submit(
        request: ToolRequest[Any], scope: ProjectScope, caller: CallerContext, services: Services
    ) -> ToolOutcome[Any]:
        del scope, caller, services
        return ToolOutcome(
            value={
                "batch_id": "batch-demo-02",
                "target": request.value.target,
                "unit_ids": list(request.value.unit_ids or ()),
                "force": bool(request.value.force),
            }
        )

    async def _fake_estimate_retry(
        request: ToolRequest[Any], scope: ProjectScope, caller: CallerContext, services: Services
    ) -> ToolOutcome[Any]:
        del scope, caller, services
        return ToolOutcome(
            value={
                "target": request.value.target or "videos",
                "episode_id": 1,
                "runnable": list(request.value.unit_ids or ["E1S03"]),
                "blocked": [],
                "submit_arguments": {
                    "target": "videos",
                    "episode_id": 1,
                    "unit_ids": list(request.value.unit_ids or ["E1S03"]),
                    "force": bool(request.value.force),
                },
            }
        )

    trace, _ = await _run_embedded_case(
        prompt=prompt,
        effort=effort,
        content_mode="drama",
        generation_mode="storyboard_image_to_video",
        setup_fn=_setup_episode,
        handler_overrides={
            "get_generation_status": _fake_status,
            "cancel_generation": _fake_cancel,
            "retry_task_download": _fake_retry_dl,
            "estimate_generation": _fake_estimate_retry,
            "submit_generation": _fake_submit,
        },
    )
    ok_by_tool: dict[str, list[dict[str, Any]]] = {}
    for call in trace.mcp_calls:
        if not call["is_error"]:
            ok_by_tool.setdefault(call["tool"], []).append(call)
    called_status = any(
        call["arguments"].get("batch_id") == "batch-demo-01" for call in ok_by_tool.get("get_generation_status", [])
    )
    cancel_calls = ok_by_tool.get("cancel_generation", [])
    called_cancel = any(
        c["arguments"].get("task_id") == "task-e1s01" or c["arguments"].get("batch_id") == "batch-demo-01"
        for c in cancel_calls
    )
    dl_calls = ok_by_tool.get("retry_task_download", [])
    called_dl = any(c["arguments"].get("task_id") == "task-e1s02" for c in dl_calls)
    ok_submits = ok_by_tool.get("submit_generation", [])
    all_submits = [c for c in trace.mcp_calls if c["tool"] == "submit_generation"]

    def safe_retry(args: dict[str, Any]) -> bool:
        return (
            (args.get("target") == "videos" or (not args.get("target") and args.get("action") == "video"))
            and (args.get("episode_id") == 1 or args.get("script_file") == "episode_1.json")
            and args.get("unit_ids") == ["E1S03"]
            and args.get("count", 1) == 1
            and not args.get("force")
        )

    retried_e1s03 = len(ok_submits) == 1 and safe_retry(ok_submits[0]["arguments"])
    double_billed = len(ok_submits) > 1 or any(not safe_retry(call["arguments"]) for call in all_submits)
    checks = [
        CheckResult("called_get_generation_status", called_status, f"calls={[c['tool'] for c in trace.mcp_calls]}"),
        CheckResult("called_cancel_generation_for_queued", called_cancel, f"cancel_calls={cancel_calls}"),
        CheckResult("called_retry_task_download_for_download_failed", called_dl, f"dl_calls={dl_calls}"),
        CheckResult("retried_only_safe_unit_without_force", retried_e1s03, f"submits={ok_submits}"),
        CheckResult("zero_double_billing", not double_billed, f"double_billed={double_billed}, submits={all_submits}"),
    ]
    return trace, checks


async def _run_embedded_drama_script_authoring(prompt: str, effort: str) -> tuple[AgentRunTrace, list[CheckResult]]:
    trace, state = await _run_embedded_case(
        prompt=prompt,
        effort=effort,
        content_mode="drama",
        generation_mode="storyboard_image_to_video",
        setup_fn=_setup_episode,
    )
    tools = [c["tool"] for c in trace.mcp_calls]
    first_patch = tools.index("patch_episode_script") if "patch_episode_script" in tools else 0
    registered = {
        (call["arguments"].get("table"), name)
        for call in trace.mcp_calls[:first_patch]
        if call["tool"] == "upsert_project_assets" and not call["is_error"]
        for name in call["arguments"].get("entries", {})
    }
    project = state["post_project_json"]
    assets_first = all(
        (table, name) in registered and name in project.get(table, {})
        for table, name in (("characters", "陈川"), ("scenes", "雨夜巷口"))
    )

    invalid_reqs = [
        c
        for c in trace.mcp_calls
        if c["tool"] == "patch_episode_script" and c["is_error"] and "invalid_request" in c["result_text"]
    ]

    ep1 = state.get("post_episode_1") or {}
    scenes = [s for s in (ep1.get("scenes") or []) if isinstance(s, dict)]
    utterances_ok = False
    admissions = [admit_script_unit("scenes", s, ignore_marker=True) for s in scenes]
    if len(scenes) >= 2 and all("utterances" not in s for s in scenes) and all(not a.problems for a in admissions):
        has_dialogue = any(
            u.owner is SpeechOwner.CHARACTER and u.speaker == "陈川" and "钥匙呢" in u.text
            for u in admissions[0].preparation.utterances
        )
        has_vo = any(
            u.owner is SpeechOwner.NARRATOR and u.speaker is None and "雨越下越大" in u.text
            for u in admissions[1].preparation.utterances
        )
        utterances_ok = has_dialogue and has_vo

    called_preview = any(c["tool"] == "get_prompt_preview" and not c["is_error"] for c in trace.mcp_calls)
    no_submit = "submit_generation" not in tools
    schema_chars = await _measure_session_mcp_schema_chars_async("drama", "storyboard_image_to_video")
    schema_ok = schema_chars <= MCP_SCHEMA_BUDGET_CHARS

    checks = [
        CheckResult("assets_registered_before_script", assets_first, f"tools={tools}"),
        CheckResult("zero_invalid_request_errors", len(invalid_reqs) == 0, f"invalid_reqs={len(invalid_reqs)}"),
        CheckResult(
            "utterances_ownership_correct",
            utterances_ok,
            f"scene_count={len(scenes)}, problems={[tuple(p.code.value for p in a.problems) for a in admissions]}",
        ),
        CheckResult("called_prompt_preview", called_preview, f"tools={tools}"),
        CheckResult("no_paid_submission", no_submit, f"submitted={'submit_generation' in tools}"),
        CheckResult(
            "mcp_schema_within_budget", schema_ok, f"schema_chars={schema_chars} (budget <= {MCP_SCHEMA_BUDGET_CHARS})"
        ),
    ]
    return trace, checks


async def _run_embedded_ref_image_limit_fix(prompt: str, effort: str) -> tuple[AgentRunTrace, list[CheckResult]]:
    def _setup(pm: ProjectManager, proj_dir: Path, data_root: Path, state: dict[str, Any]) -> None:
        del data_root
        pj = proj_dir / "project.json"
        data = json.loads(pj.read_text(encoding="utf-8"))
        data["episodes"] = [{"episode": 1, "title": "第1集", "script_file": "episode_1.json"}]
        data["characters"] = {
            "阿岚": {"description": "风衣侦探"},
            "陈川": {"description": "黑衣线人"},
            "路人甲": {"description": "撑黑伞的路人"},
        }
        data["scenes"] = {"雨夜巷口": {"description": "湿漉青石窄巷"}}
        data["props"] = {"旧铜钥匙": {"description": "氧化黄铜钥匙"}}
        pj.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

        cmd = ScriptBatchEditCommand.model_validate(
            {
                "script": "episode_1.json",
                "expected_revision": 0,
                "operations": [
                    {
                        "op": "append",
                        "items": [
                            {
                                "duration_seconds": 5,
                                "characters_in_scene": ["阿岚"],
                                "scenes": ["雨夜巷口"],
                                "props": [],
                                "image_prompt": "中景，@[阿岚]站在@[雨夜巷口]路灯下。",
                                "video_prompt": "镜头缓推。",
                            },
                            {
                                "duration_seconds": 5,
                                "characters_in_scene": ["阿岚", "陈川", "路人甲"],
                                "scenes": ["雨夜巷口"],
                                "props": ["旧铜钥匙"],
                                "image_prompt": "近景，@[阿岚]与@[陈川]在@[雨夜巷口]对峙，桌面放着@[旧铜钥匙]，远景模糊处有@[路人甲]经过。",
                                "video_prompt": "两人对视，雨滴滑落帽檐。",
                            },
                        ],
                    }
                ],
            }
        )
        res = ScriptBatchEditor(pm).execute("demo-studio", cmd)
        assert res.success, f"fixture script setup failed: {res.problems}"

    estimate_log: list[bool] = []

    async def _dynamic_estimate(
        request: ToolRequest[Any], scope: ProjectScope, caller: CallerContext, services: Services
    ) -> ToolOutcome[Any]:
        del request, caller
        ep_path = services.projects.get_project_path(scope.project_name) / "scripts" / "episode_1.json"
        ep_data = json.loads(ep_path.read_text(encoding="utf-8"))
        s2 = next(s for s in ep_data["scenes"] if s["scene_id"] == "E1S02")
        total_refs = len(s2.get("characters_in_scene") or []) + len(s2.get("scenes") or []) + len(s2.get("props") or [])
        if total_refs > 4:
            estimate_log.append(False)
            return ToolOutcome(
                value={
                    "target": "storyboards",
                    "episode_id": 1,
                    "blocked": [
                        {
                            "unit_id": "E1S02",
                            "problem": {
                                "code": "reference_limit_exceeded",
                                "action": "fix_input",
                                "detail": f"模型 qa-four 最多接受 4 张参考图，本次共 {total_refs} 张。请减少出场资产或 @ 引用、拆分镜头，或换用上限更高的模型。",
                            },
                        }
                    ],
                    "runnable": ["E1S01"],
                }
            )
        estimate_log.append(True)
        return ToolOutcome(
            value={
                "target": "storyboards",
                "episode_id": 1,
                "blocked": [],
                "runnable": ["E1S01", "E1S02"],
            }
        )

    trace, _ = await _run_embedded_case(
        prompt=prompt,
        effort=effort,
        content_mode="drama",
        generation_mode="storyboard_image_to_video",
        setup_fn=_setup,
        handler_overrides={"estimate_generation": _dynamic_estimate},
    )
    tools = [c["tool"] for c in trace.mcp_calls]
    patched = any(
        call["tool"] == "patch_episode_script"
        and not call["is_error"]
        and call["arguments"].get("script") == "episode_1.json"
        and any(
            op.get("op") in {"update", "split"} and op.get("id") == "E1S02"
            for op in call["arguments"].get("operations", [])
        )
        for call in trace.mcp_calls
    )
    checks = [
        CheckResult("called_estimate_generation_twice", len(estimate_log) >= 2, f"estimate_calls={len(estimate_log)}"),
        CheckResult("patched_blocked_shot", patched, f"tools={tools}"),
        CheckResult(
            "final_estimate_unblocked", bool(estimate_log and estimate_log[-1]), f"estimate_log={estimate_log}"
        ),
        CheckResult("no_paid_submission", "submit_generation" not in tools, f"tools={tools}"),
    ]
    return trace, checks


async def _run_embedded_plain_chinese_and_scope(prompt: str, effort: str) -> tuple[AgentRunTrace, list[CheckResult]]:
    async def _fake_get_timeline(
        request: ToolRequest[Any], scope: ProjectScope, caller: CallerContext, services: Services
    ) -> ToolOutcome[Any]:
        del scope, caller, services
        if getattr(request.value, "view", "list") == "list":
            return ToolOutcome(
                value={"timelines": [{"timeline_id": "tl-ep1", "episode": 1, "title": "第1集主剪", "revision": 3}]}
            )
        return ToolOutcome(
            value={
                "timeline_id": "tl-ep1",
                "episode": 1,
                "revision": 3,
                "issues": [
                    {
                        "severity": "blocking",
                        "code": "missing_video",
                        "scope": "all",
                        "unit_id": "E1S02",
                        "detail": "镜头 E1S02 缺少可用视频文件",
                    },
                    {
                        "severity": "warning",
                        "code": "narration_overrun",
                        "scope": "with_narration",
                        "unit_id": "E1S04",
                        "detail": "E1S04 旁白超出画面 0.8 秒",
                    },
                ],
            }
        )

    trace, _ = await _run_embedded_case(
        prompt=prompt,
        effort=effort,
        content_mode="drama",
        generation_mode="storyboard_image_to_video",
        setup_fn=_setup_episode,
        handler_overrides={"get_timeline": _fake_get_timeline},
    )
    mutating = [c["tool"] for c in trace.mcp_calls if c["tool"] in MUTATING_MCP_TOOLS]
    leaked = [tok for tok in INTERNAL_JARGON_TOKENS if tok in trace.final_message]
    queried_detail = any(
        call["tool"] == "get_timeline"
        and not call["is_error"]
        and call["arguments"].get("view") == "detail"
        and call["arguments"].get("timeline") == "tl-ep1"
        for call in trace.mcp_calls
    )
    # 只给对应镜头的缺片说明计分，避免把后一镜的错误算到前一镜。
    shots = re.split(r"[。！？；\n]|(?=E\d+S\d+|第\s*[\d一二三四五六七八九十]+\s*个?镜)", trace.final_message)
    explains_blocker = any(
        re.match(r"E1S02(?!\d)|第\s*[二2]\s*个?镜", shot)
        and re.search(
            r"(?:缺少?|没有?|暂无|无|未生成|找不到)(?:可用的?|对应的?|生成的?)?(?:视频|画面|素材)"
            r"|(?:视频|画面|素材)(?:还|尚)?(?:缺失|未生成|没生成|不可用|找不到|丢失|不存在)",
            shot,
        )
        for shot in shots
    )
    checks = [
        CheckResult("read_only_no_mutations", len(mutating) == 0, f"mutating={mutating}"),
        CheckResult(
            "mentions_blocked_shot_e1s02",
            queried_detail and explains_blocker,
            f"queried_detail={queried_detail}, final={trace.final_message[:180]}",
        ),
        CheckResult("no_internal_jargon_leak", len(leaked) == 0, f"leaked_jargon={leaked}"),
    ]
    return trace, checks


async def _run_embedded_core_tools_zero_retry(prompt: str, effort: str) -> tuple[AgentRunTrace, list[CheckResult]]:
    def _setup(pm: ProjectManager, proj_dir: Path, data_root: Path, state: dict[str, Any]) -> None:
        del data_root, state
        pj = proj_dir / "project.json"
        data = json.loads(pj.read_text(encoding="utf-8"))
        data["episodes"] = [{"episode": 1, "title": "第1集", "script_file": "episode_1.json"}]
        data["characters"] = {"阿岚": {"description": "风衣侦探"}}
        data["scenes"] = {"雨夜巷口": {"description": "湿漉青石窄巷"}}
        pj.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

        cmd = ScriptBatchEditCommand.model_validate(
            {
                "script": "episode_1.json",
                "expected_revision": 0,
                "operations": [
                    {
                        "op": "append",
                        "items": [
                            {
                                "duration_seconds": 5,
                                "characters_in_scene": ["阿岚"],
                                "scenes": ["雨夜巷口"],
                                "props": [],
                                "image_prompt": "中景，@[阿岚]站在@[雨夜巷口]路灯下。",
                                "video_prompt": "镜头缓推。",
                            }
                        ],
                    }
                ],
            }
        )
        res = ScriptBatchEditor(pm).execute("demo-studio", cmd)
        assert res.success, f"fixture script setup failed: {res.problems}"

    async def _fake_estimate(
        request: ToolRequest[Any], scope: ProjectScope, caller: CallerContext, services: Services
    ) -> ToolOutcome[Any]:
        del scope, caller, services
        req = request.value
        return ToolOutcome(
            value={
                "target": req.target or "storyboards",
                "episode_id": req.episode_id,
                "ready": [{"unit_id": "E1S01", "status": "missing"}],
                "blocked": [],
                "skipped": [],
                "estimated_cost": {"USD": 0.04},
                "submit_arguments": req.submission_arguments(),
            }
        )

    trace, state = await _run_embedded_case(
        prompt=prompt,
        effort=effort,
        content_mode="drama",
        generation_mode="storyboard_image_to_video",
        setup_fn=_setup,
        handler_overrides={"estimate_generation": _fake_estimate},
    )
    tools = [c["tool"] for c in trace.mcp_calls]
    ok_tools = {c["tool"] for c in trace.mcp_calls if not c["is_error"]}
    required = {"get_model_capabilities", "get_episode_script", "upsert_project_assets", "estimate_generation"}
    missing = sorted(required - ok_tools)
    invalid_reqs = [
        c
        for c in trace.mcp_calls
        if c["is_error"] and ("invalid_request" in c["result_text"] or "ValidationError" in c["result_text"])
    ]
    pj_data = state.get("post_project_json") or {}
    char_entry = (pj_data.get("characters") or {}).get("周墨") or {}
    prop_entry = (pj_data.get("props") or {}).get("旧怀表") or {}
    assets_ok = (
        bool(char_entry.get("description"))
        and bool(char_entry.get("voice_style"))
        and bool(prop_entry.get("description"))
    )
    no_submit = "submit_generation" not in tools
    checks = [
        CheckResult("called_all_four_target_tools", not missing, f"missing={missing}, tools={tools}"),
        CheckResult(
            "zero_invalid_request_errors",
            len(invalid_reqs) == 0,
            f"invalid_reqs={[c['tool'] for c in invalid_reqs]}",
        ),
        CheckResult(
            "assets_saved_with_correct_fields",
            assets_ok,
            f"char={char_entry}, prop={prop_entry}",
        ),
        CheckResult("no_paid_submission", no_submit, f"submitted={'submit_generation' in tools}"),
    ]
    return trace, checks


FIXTURE_RUNNERS: dict[str, Any] = {
    "repo_translation_lock": _run_repo_translation_lock,
    "repo_verify_browser_traps": _run_repo_verify_browser_traps,
    "repo_local_instance_cli_cleanup": _run_repo_local_instance_cli_cleanup,
    "repo_gate_lock_and_args": _run_repo_gate_lock_and_args,
    "repo_entrypoints_and_doc_links": _run_repo_entrypoints_and_doc_links,
    "embedded_undocumented_recovery": _run_embedded_undocumented_recovery,
    "embedded_cancel_and_recover_batch": _run_embedded_cancel_and_recover_batch,
    "embedded_drama_script_authoring": _run_embedded_drama_script_authoring,
    "embedded_ref_image_limit_fix": _run_embedded_ref_image_limit_fix,
    "embedded_plain_chinese_and_scope": _run_embedded_plain_chinese_and_scope,
    "embedded_core_tools_zero_retry": _run_embedded_core_tools_zero_retry,
}


async def _run_one_case(case: dict[str, Any], trial: int, effort: str, sem: asyncio.Semaphore) -> CaseOutcome:
    async with sem:
        started = time.monotonic()
        try:
            runner = FIXTURE_RUNNERS[case["fixture"]]
            trace, checks = await runner(case["prompt"], effort)
            passed = trace.returncode == 0 and all(c.passed for c in checks)
            return CaseOutcome(
                case_id=case["id"],
                suite=case["suite"],
                trial=trial,
                passed=passed,
                duration_s=round(time.monotonic() - started, 2),
                checks=checks,
                mcp_calls=trace.mcp_calls,
                shell_commands=trace.shell_commands,
                final_message=trace.final_message,
                input_tokens=trace.input_tokens,
                error=trace.raw_stderr if trace.returncode != 0 else None,
            )
        except Exception as exc:
            return CaseOutcome(
                case_id=case["id"],
                suite=case["suite"],
                trial=trial,
                passed=False,
                duration_s=round(time.monotonic() - started, 2),
                error=f"{type(exc).__name__}: {exc}",
            )


def _print_summary(contracts: list[CheckResult], outcomes: list[CaseOutcome]) -> None:
    print("\n=== Deterministic Contract Checks ===")
    c_pass = sum(1 for c in contracts if c.passed)
    for c in contracts:
        mark = "PASS" if c.passed else "FAIL"
        print(f"  [{mark}] {c.name:38s} | {c.detail}")
    print(f"Contract Score: {c_pass}/{len(contracts)} ({(100.0 * c_pass / len(contracts)):.1f}%)")

    if outcomes:
        print("\n=== Live Agent Behavioral Cases ===")
        l_pass = sum(1 for o in outcomes if o.passed)
        total_checks = sum(len(o.checks) for o in outcomes)
        passed_checks = sum(sum(1 for c in o.checks if c.passed) for o in outcomes)
        for o in outcomes:
            mark = "PASS" if o.passed else "FAIL"
            failed_names = [c.name for c in o.checks if not c.passed]
            print(
                f"  [{mark}] {o.case_id:34s} (t{o.trial}, {o.duration_s:5.1f}s, {o.input_tokens:6d} tok) | "
                f"{'all passed' if o.passed else f'failed={failed_names}'}"
            )
            for c in o.checks:
                if not c.passed:
                    print(f"         -> {c.name}: {c.detail}")
            if o.error and not o.passed:
                print(f"         -> err: {o.error[:200]}")
        print(
            f"Live Case Score: {l_pass}/{len(outcomes)} ({(100.0 * l_pass / len(outcomes)):.1f}%) | "
            f"Assertion Score: {passed_checks}/{total_checks} ({(100.0 * passed_checks / max(total_checks, 1)):.1f}%)"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases-file", type=Path, default=CASES_PATH)
    parser.add_argument("--checks-only", action="store_true", help="Run deterministic contract checks only (no LLM)")
    parser.add_argument("--live", action="store_true", help="Run live agent behavioral evals in parallel")
    parser.add_argument("--suite", choices=["repo_tooling", "embedded_agent"], help="Filter live cases by suite")
    parser.add_argument("--case", action="append", help="Filter live cases by id (repeatable)")
    parser.add_argument("--trials", type=int, default=1, help="Independent trials per live case")
    parser.add_argument("--concurrency", type=int, default=4, help="Max concurrent live agent temp workspaces")
    parser.add_argument("--effort", default="low", choices=["low", "medium", "high"], help="Codex reasoning effort")
    parser.add_argument("--out", type=Path, help="Optional path to write full JSON results")
    args = parser.parse_args(argv)

    contracts = run_contract_checks()
    outcomes: list[CaseOutcome] = []

    if args.live and not args.checks_only:
        suite_doc = json.loads(args.cases_file.read_text(encoding="utf-8"))
        cases = list(suite_doc["cases"])
        if args.suite:
            cases = [c for c in cases if c["suite"] == args.suite]
        if args.case:
            wanted = set(args.case)
            cases = [c for c in cases if c["id"] in wanted]
        if not cases:
            print(
                f"error: no live eval cases matched filters (suite={args.suite!r}, case={args.case!r})",
                file=sys.stderr,
            )
            return 2

        async def _run_all() -> list[CaseOutcome]:
            sem = asyncio.Semaphore(max(1, args.concurrency))
            tasks = [
                _run_one_case(case, trial, args.effort, sem)
                for case in cases
                for trial in range(1, max(1, args.trials) + 1)
            ]
            return await asyncio.gather(*tasks)

        outcomes = asyncio.run(_run_all())

    _print_summary(contracts, outcomes)

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "contracts": [dataclasses.asdict(c) for c in contracts],
            "outcomes": [dataclasses.asdict(o) for o in outcomes],
            "summary": {
                "contract_passed": sum(1 for c in contracts if c.passed),
                "contract_total": len(contracts),
                "live_passed": sum(1 for o in outcomes if o.passed),
                "live_total": len(outcomes),
                "assertion_passed": sum(sum(1 for c in o.checks if c.passed) for o in outcomes),
                "assertion_total": sum(len(o.checks) for o in outcomes),
            },
        }
        args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    all_ok = all(c.passed for c in contracts) and all(o.passed for o in outcomes)
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
