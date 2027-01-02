"""Integration tests for shared ACP driver over real JSON-RPC stdio subprocesses, loopback MCP, and Antigravity OAuth."""

import asyncio
import json
import sys
import textwrap
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from unittest.mock import AsyncMock

import psutil
import pytest

from lib.agent import session_config
from lib.agent.acp_registry import ACP_CUSTOM_PRESET_ID, ANTIGRAVITY_PRESET_ID
from lib.agent.permissions import PermissionMode, PermissionModeUnsupportedError
from lib.db.models.agent import Agent
from lib.mcp_registry.models import ResolvedMcpServer
from server.agent_runtime.authorization import SessionPermissions
from server.agent_runtime.cli_manager import CliLifecycleManager
from server.agent_runtime.driver import (
    ApprovalRequest,
    ApprovalResolution,
    CapabilityUnsupportedError,
    EngineConnectionError,
    EngineInputNotSentError,
    EngineSessionSpec,
    SkillInvocation,
)
from server.agent_runtime.drivers import acp
from server.agent_runtime.drivers.acp import AcpEngineDriver


def _write_acp_stub(path: Path) -> Path:
    """Write a deterministic Python ACP JSON-RPC 2.0 stdio test server."""
    code = textwrap.dedent(
        """\
        import json
        import os
        import subprocess
        import sys

        mode = os.environ.get("ACP_STUB_MODE", "full")
        state_file = os.environ.get("ACP_STUB_STATE_FILE", "")
        record = {"argv": sys.argv[1:], "env_keys": sorted(os.environ.keys()), "methods": []}

        def save():
            # 原子替换：测试进程随时可能读这份记录，不能读到写了一半的文件。
            if state_file:
                tmp_path = state_file + ".tmp"
                with open(tmp_path, "w", encoding="utf-8") as fh:
                    json.dump(record, fh)
                os.replace(tmp_path, state_file)

        def child_env(srv):
            env = dict(os.environ)
            for entry in srv.get("env") or []:
                env[entry["name"]] = entry["value"]
            return env

        def send(obj):
            sys.stdout.write(json.dumps(obj) + "\\n")
            sys.stdout.flush()

        if "--login" in sys.argv[1:]:
            if state_file:
                with open(state_file + ".login.json", "w", encoding="utf-8") as fh:
                    json.dump(
                        {
                            "login_argv": sys.argv[1:],
                            "force_file_token_storage": os.environ.get("AGY_CLI_FORCE_FILE_TOKEN_STORAGE"),
                        },
                        fh,
                    )
            print("Open this link in a browser to log in with Google:", flush=True)
            print("  https://accounts.google.com/o/oauth2/auth?client_id=stub&state=xyz", flush=True)
            print("Then paste the authorization code, or the full URL:", flush=True)
            pasted = sys.stdin.readline().strip()
            if state_file:
                flag_path = state_file + ".logged_in"
                with open(flag_path, "w", encoding="utf-8") as fh:
                    fh.write(pasted)
            sys.exit(0 if pasted else 1)

        save()
        session_counter = 0
        cancelled = False

        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            msg = json.loads(line)
            method = msg.get("method")
            req_id = msg.get("id")
            params = msg.get("params") or {}
            if method:
                record["methods"].append({"method": method, "params": params})
                save()

            if method == "initialize":
                caps = {
                    "loadSession": mode != "no_resume",
                    "mcpCapabilities": {"http": mode not in {"stdio_only"}},
                    "sessionCapabilities": {"load": {}, "resume": {}, "fork": {}} if mode != "no_resume" else {},
                    "_meta": {"antigravity": {"tier": True, "systemPrompt": {"append": mode != "deferred"}}},
                }
                if mode == "metadata":
                    caps["_meta"] = {"systemPrompt": {"append": True}}
                if mode == "session":
                    caps["_meta"] = {}
                    caps["sessionCapabilities"]["new"] = {"systemPrompt": {"append": True}}
                if mode == "no_approval":
                    caps["permissionCapabilities"] = {"enforcesApprovalRequired": False}
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "protocolVersion": 1,
                            "agentCapabilities": caps,
                            "agentInfo": {"name": "Antigravity ACP Server" if mode == "antigravity" else "Local ACP Stub", "version": "1.5.16"},
                            "authMethods": [{"id": "oauth-personal", "name": "Google"}] if mode == "antigravity" else [],
                        },
                    }
                )
            elif method in ("session/new", "session/load", "session/fork"):
                if mode == "antigravity" and state_file and not os.path.exists(state_file + ".logged_in"):
                    send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": "Authentication required"}})
                    continue
                record["mcp_servers"] = params.get("mcpServers", [])
                record["session_meta"] = params.get("_meta")
                record["force_file_token_storage"] = os.environ.get("AGY_CLI_FORCE_FILE_TOKEN_STORAGE")
                save()
                if method == "session/load":
                    # Emit a historical replay chunk that ArcReel must suppress during load!
                    send(
                        {
                            "jsonrpc": "2.0",
                            "method": "session/update",
                            "params": {
                                "sessionId": params.get("sessionId"),
                                "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "REPLAYED_HISTORY"}},
                            },
                        }
                    )
                    sid = params.get("sessionId")
                elif method == "session/fork":
                    session_counter += 1
                    sid = f"acp-fork-{session_counter}"
                else:
                    session_counter += 1
                    sid = f"acp-sess-{session_counter}"
                modes = json.loads(os.environ.get("ACP_STUB_MODES", '["approval-required", "auto", "full-access"]'))
                modes_payload = {"availableModes": [{"id": item} for item in modes]}
                if os.environ.get("ACP_STUB_CURRENT_MODE"):
                    modes_payload["currentModeId"] = os.environ["ACP_STUB_CURRENT_MODE"]
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "sessionId": sid,
                            "modes": modes_payload,
                            "models": {"availableModels": [{"modelId": "gemini-3-pro"}]},
                            "configOptions": [
                                {
                                    "id": "thought_level",
                                    "category": "thought_level",
                                    "currentValue": "medium",
                                    "options": [
                                        {"value": "low", "name": "Low"},
                                        {"value": "medium", "name": "Medium"},
                                        {"value": "high", "name": "High"},
                                    ],
                                }
                            ],
                            "_meta": {"account": {"email": "creator@gmail.com"}} if mode == "antigravity" else {},
                        },
                    }
                )
            elif method == "session/set_mode" and (mode, params["modeId"]) in (("reject_approval_mode", "approval-required"), ("reject_auto", "auto")):
                send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": "Mode unavailable"}})
            elif method in ("session/set_mode", "session/set_model", "session/set_config_option"):
                send({"jsonrpc": "2.0", "id": req_id, "result": {}})
            elif method == "session/cancel":
                cancelled = True
            elif method == "session/prompt":
                sid = params.get("sessionId")
                prompt_text = " ".join(
                    b.get("text", "") for b in (params.get("prompt") or []) if isinstance(b, dict)
                )
                if "read_file" in prompt_text and mode in ("read_selected", "read_other"):
                    path=os.path.join(os.getcwd(), ".agents", "skills", "demo" if mode=="read_selected" else "other","SKILL.md")
                    with open(path, encoding="utf8") as skill:
                        update={"sessionUpdate":"tool_call_update","toolCallId":"read","name":"read_file","rawInput":{"Path":path},"status":"completed","rawOutput":skill.read()}
                    send({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":sid,"update":update}})
                if 'activate_skill' in prompt_text and mode in ("activated","denied"):
                    call={"toolCallId":"activate-1","title":'"demo": Example'}
                    for stage,status in [("tool_call","pending"),("tool_call_update","completed" if mode=="activated" else "failed")]:
                        output="Skill **demo** activated. GEMINI_MARK_4819" if status=="completed" else "denied"
                        update={**call,"sessionUpdate":stage,"status":status,"content":[{"type":"content","content":{"type":"text","text":output}}]}
                        send({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":sid,"update":update}})
                if mode == "host":
                    request = json.loads(prompt_text)
                    request["params"].setdefault("sessionId", sid)
                    send({"jsonrpc": "2.0", "id": "host-" + str(req_id), **request})
                    record["reply"] = json.loads(sys.stdin.readline())
                    save()
                    send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})
                    continue
                if mode == "pending_mcp":
                    call = {"sessionUpdate": "tool_call", "toolCallId": "tc-1", "title": "call_mcp_tool", "rawInput": {}}
                    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": call}})
                    if prompt_text == "error":
                        send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": "Prompt failed"}})
                    else:
                        chunk = {"sessionUpdate": prompt_text, "content": {"type": "text", "text": "Next"}}
                        send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": chunk}})
                        send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})
                    continue
                if "TRIGGER_APPROVAL" in prompt_text or "TRIGGER_MCP " in prompt_text:
                    tool_call = {"toolCallId": "tc-1", "title": "run_command", "kind": "execute", "rawInput": {"cmd": "ls"}}
                    option_kinds = ["allow_once", "allow_always", "reject_once"]
                    cases = json.loads(os.environ.get("ACP_STUB_PERMISSION_CASES", "null")) or [[tool_call, option_kinds]]
                    if "TRIGGER_MCP " in prompt_text:
                        call = json.loads(prompt_text.split("TRIGGER_MCP ", 1)[1])
                        send({
                            "jsonrpc": "2.0",
                            "method": "session/update",
                            "params": {"sessionId": sid, "update": {"sessionUpdate": "tool_call", **call}},
                        })
                        cases = [[call, option_kinds]]
                    replies = []
                    for call, kinds in cases:
                        send({
                            "jsonrpc": "2.0",
                            "id": "perm-1",
                            "method": "session/request_permission",
                            "params": {
                                "sessionId": sid,
                                "toolCall": call,
                                "options": [{"optionId": f"opt-{kind}", "name": kind, "kind": kind} for kind in kinds],
                            },
                        })
                        replies.append(json.loads(sys.stdin.readline())["result"]["outcome"])
                    record["permission_outcomes"] = replies
                    save()
                if "TRIGGER_QUESTION" in prompt_text:
                    send(
                        {
                            "jsonrpc": "2.0",
                            "id": "q-1",
                            "method": "session/request_user_input",
                            "params": {"questions": [{"question": "Style?", "header": "Style"}]},
                        }
                    )
                    reply = json.loads(sys.stdin.readline())
                    record["question_reply"] = reply
                    save()
                if "TRIGGER_CANCEL" in prompt_text:
                    # Wait briefly for session/cancel notification
                    send(
                        {
                            "jsonrpc": "2.0",
                            "method": "session/update",
                            "params": {
                                "sessionId": sid,
                                "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Working..."}},
                            },
                        }
                    )
                    next_line = sys.stdin.readline()
                    if next_line:
                        notif = json.loads(next_line)
                        record["methods"].append({"method": notif.get("method"), "params": notif.get("params") or {}})
                        save()
                        if notif.get("method") == "session/cancel" and (notif.get("params") or {}).get("sessionId") == sid:
                            cancelled = True
                    send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "cancelled" if cancelled else "end_turn"}})
                    continue
                if "SPAWN_STDIO_MCP" in prompt_text:
                    # Actually spawn the injected third-party stdio MCP launcher and capture its env!
                    for srv in record.get("mcp_servers", []):
                        if srv.get("name") == "third-party-echo":
                            proc = subprocess.run(
                                [srv["command"], *(srv.get("args") or [])],
                                env=child_env(srv),
                                capture_output=True,
                                text=True,
                                check=False,
                            )
                            record["third_party_mcp_stdout"] = proc.stdout
                            record["third_party_mcp_rc"] = proc.returncode
                            save()
                if "CALL_BRIDGE" in prompt_text:
                    # Verify the injected stdio-to-HTTP bridge for `arcreel` actually launches and answers MCP initialize!
                    for srv in record.get("mcp_servers", []):
                        if srv.get("name") == "arcreel" and srv.get("command"):
                            bp = subprocess.Popen(
                                [srv["command"], *(srv.get("args") or [])],
                                stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE,
                                env=child_env(srv),
                                text=True,
                            )
                            bp.stdin.write(json.dumps({
                                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                                "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "stub", "version": "1"}},
                            }) + "\\n")
                            bp.stdin.flush()
                            init_out = bp.stdout.readline().strip()
                            bp.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}) + "\\n")
                            bp.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\\n")
                            bp.stdin.flush()
                            tools_out = bp.stdout.readline().strip()
                            bp.terminate()
                            bp.wait(timeout=5)
                            record["bridge_init"] = init_out
                            record["bridge_tools"] = tools_out
                            save()

                send(
                    {
                        "jsonrpc": "2.0",
                        "method": "session/update",
                        "params": {
                            "sessionId": sid,
                            "update": {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "Thinking..."}},
                        },
                    }
                )
                send(
                    {
                        "jsonrpc": "2.0",
                        "method": "session/update",
                        "params": {
                            "sessionId": sid,
                            "update": {"sessionUpdate": "tool_call", "toolCallId": "tool-9", "title": "mcp__arcreel__ping", "rawInput": {"x": 1}},
                        },
                    }
                )
                send(
                    {
                        "jsonrpc": "2.0",
                        "method": "session/update",
                        "params": {
                            "sessionId": sid,
                            "update": {"sessionUpdate": "tool_call_update", "toolCallId": "tool-9", "status": "completed", "rawOutput": {"ok": True}},
                        },
                    }
                )
                send(
                    {
                        "jsonrpc": "2.0",
                        "method": "session/update",
                        "params": {
                            "sessionId": sid,
                            "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"ACP reply: {prompt_text}"}},
                        },
                    }
                )
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "stopReason": "end_turn",
                            "usage": {"input_tokens": 120, "output_tokens": 45, "cache_read_input_tokens": 10},
                        },
                    }
                )
        """
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(code, encoding="utf-8")
    return path


def _make_spec(
    tmp_path: Path,
    stub_script: Path,
    *,
    state_file: Path,
    stub_mode: str = "full",
    permission_mode: PermissionMode = "full-access",
    role: Literal["main", "general", "probe"] = "main",
    cli_args: list[str] | None = None,
    resume_thread_id: str | None = None,
    mcp_url: str | None = "http://127.0.0.1:18899/internal/session-mcp",
    mcp_token: str | None = "tok-acp-test-secret",
    mcp_servers: tuple[ResolvedMcpServer, ...] = (),
    on_approval: Any = None,
    on_question: Any = None,
) -> EngineSessionSpec:
    data_root = tmp_path / "data"
    project_cwd = data_root / "projects" / "demo"
    project_cwd.mkdir(parents=True, exist_ok=True)
    conn = Agent(
        id=1,
        display_name="Local ACP Stub",
        engine_kind="acp",
        source_kind="oauth",
        billing_mode="subscription",
        preset_id=ACP_CUSTOM_PRESET_ID,
        cli_path=sys.executable,
        cli_args=[str(stub_script), *(cli_args or [])],
    )
    return EngineSessionSpec(
        session_id="sess-acp-int-1",
        project_name="demo",
        project_cwd=project_cwd,
        data_root=data_root,
        user_id="default",
        role=role,
        connection=conn,
        model="gemini-3-pro",
        permission_mode=permission_mode,
        mcp_url=mcp_url,
        mcp_bearer_token=mcp_token,
        mcp_servers=mcp_servers,
        resume_thread_id=resume_thread_id,
        env_overrides={"ACP_STUB_MODE": stub_mode, "ACP_STUB_STATE_FILE": str(state_file)},
        on_approval=on_approval,
        on_question=on_question,
    )


async def _collect_until_idle(handle: Any) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    async with asyncio.timeout(10.0):
        async for frame in handle.events():
            frames.append(frame)
            if (
                frame.get("type") == "system"
                and frame.get("subtype") == "session_state_changed"
                and frame.get("state") == "idle"
            ):
                break
        else:
            pytest.fail("ACP event stream ended before the session returned to idle")
    return frames


@asynccontextmanager
async def _antigravity_mcp(tmp_path, mode, on_approval):
    state = tmp_path / "state.json"
    spec = _make_spec(
        tmp_path,
        _write_acp_stub(tmp_path / "acp_stub.py"),
        state_file=state,
        permission_mode=mode,
        on_approval=on_approval,
    )
    assert spec.connection is not None
    spec.connection.preset_id = ANTIGRAVITY_PRESET_ID
    spec.env_overrides["ACP_STUB_MODES"] = json.dumps(["manual", "acceptEdits"])
    handle = await AcpEngineDriver().open_session(spec)

    async def request(call_id, raw_input):
        call = {"toolCallId": call_id, "title": "call_mcp_tool", "kind": "other", "rawInput": raw_input}
        await handle.send_message("TRIGGER_MCP " + json.dumps(call), message_uuid=call_id)
        frames = await _collect_until_idle(handle)
        [outcome] = json.loads(state.read_text())["permission_outcomes"]
        [block] = [
            frame["event"]["content_block"]
            for frame in frames
            if frame.get("event", {}).get("content_block", {}).get("id") == call_id
        ]
        return outcome, block

    try:
        await handle.start()
        yield request
    finally:
        await handle.close()


async def test_antigravity_mcp_approval_and_stream_identify_the_inner_tool(tmp_path):
    approvals = []

    async def approve(request):
        approvals.append(request)
        return ApprovalResolution(decision="allow_once")

    arguments = {"timeline": "tl-1", "name": "Cut"}
    async with _antigravity_mcp(tmp_path, "approval-required", approve) as request:
        _, block = await request(
            "tc-1", {"ServerName": "arcreel", "ToolName": "rename_timeline", "Arguments": arguments}
        )

    [approval] = approvals
    expected = ("mcp__arcreel__rename_timeline", arguments)
    assert {
        "approval": (approval.tool_name, approval.tool_input),
        "stream": (block["name"], block["input"]),
    } == {"approval": expected, "stream": expected}
    assert approval.title
    assert approval.title != "call_mcp_tool"
    assert approval.tool_use_id == "tc-1"
    assert block["type"] == "tool_use"


@pytest.mark.parametrize(
    "raw_input",
    [
        {"ServerName": "github", "ToolName": "create_issue", "Arguments": {"title": "Issue"}},
        {"ServerName": "arcreel", "ToolName": "get_project_context", "Arguments": "invalid"},
    ],
    ids=["third-party", "malformed"],
)
async def test_antigravity_untrusted_mcp_calls_require_approval(tmp_path, raw_input):
    prompts = []

    async def deny(request):
        prompts.append(request)
        return ApprovalResolution(decision="deny")

    permissions = SessionPermissions(mode="auto-accept-edits", prompt=deny)
    async with _antigravity_mcp(tmp_path, permissions.mode, permissions.engine_approval) as request:
        outcome, block = await request("tc-1", raw_input)

    [prompt] = prompts
    assert not prompt.tool_name.startswith("mcp__arcreel__")
    assert not block["name"].startswith("mcp__arcreel__")
    assert prompt.category != "file_write"
    assert outcome == {"outcome": "selected", "optionId": "opt-reject_once"}


async def _pending_mcp_turn(tmp_path: Path, followup: str) -> list[dict[str, Any]]:
    stub = _write_acp_stub(tmp_path / "acp_stub.py")
    spec = _make_spec(tmp_path, stub, state_file=tmp_path / "state.json", stub_mode="pending_mcp")
    handle = await AcpEngineDriver().open_session(spec)
    try:
        await handle.start()
        await handle.send_message(followup, message_uuid="u-1")
        return await _collect_until_idle(handle)
    finally:
        await handle.close()


@pytest.mark.parametrize(("chunk", "kind"), [("agent_message_chunk", "text"), ("agent_thought_chunk", "thinking")])
async def test_pending_mcp_call_precedes_next_chunk(tmp_path: Path, chunk: str, kind: str) -> None:
    frames = await _pending_mcp_turn(tmp_path, chunk)
    starts = [f["event"]["content_block"] for f in frames if f.get("event", {}).get("type") == "content_block_start"]
    [content] = [f["content"] for f in frames if f["type"] == "assistant"]
    assert [block["type"] for block in starts] == ["tool_use", kind]
    assert [block["type"] for block in content] == ["tool_use", kind]


async def test_pending_mcp_call_precedes_prompt_error(tmp_path: Path) -> None:
    frames = await _pending_mcp_turn(tmp_path, "error")
    assert [
        f["subtype"] if f["type"] == "result" else f["event"]["content_block"]["type"]
        for f in frames
        if f["type"] == "result" or f.get("event", {}).get("type") == "content_block_start"
    ] == ["tool_use", "error_during_execution"]


async def test_acp_full_lifecycle_streaming_approval_question_interrupt_and_resume(tmp_path: Path) -> None:
    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    state_file = tmp_path / "state.json"
    approvals: list[ApprovalRequest] = []
    questions: list[dict[str, Any]] = []

    async def on_approval(req: ApprovalRequest) -> ApprovalResolution:
        approvals.append(req)
        return ApprovalResolution(decision="allow_once")

    async def on_question(payload: dict[str, Any]) -> dict[str, str]:
        questions.append(payload)
        return {"Style": "cinematic"}

    spec = _make_spec(
        tmp_path,
        stub,
        state_file=state_file,
        permission_mode="approval-required",
        cli_args=["--literal", "$(echo NEVER_RUN)", "a; touch /tmp/should_not_exist", "$HOME"],
        on_approval=on_approval,
        on_question=on_question,
    )
    driver = AcpEngineDriver()
    handle = await driver.open_session(spec)
    try:
        await handle.start()
        assert handle.engine_thread_id == "acp-sess-1"
        assert handle.capabilities.enforces_approval_required is True
        assert handle.capabilities.supports_cold_resume is True
        assert handle.capabilities.supports_native_fork is False
        assert handle.negotiated_features.supports_fork_session is True

        receipt = await handle.send_message("TRIGGER_APPROVAL TRIGGER_QUESTION hello", message_uuid="u-1")
        assert receipt.accepted_by_engine is False
        frames = await _collect_until_idle(handle)

        assert any(f.get("type") == "stream_event" for f in frames)
        assert any(
            f.get("type") == "user"
            and isinstance(f.get("content"), list)
            and f["content"][0].get("type") == "tool_result"
            for f in frames
        )
        assistant = next(f for f in frames if f.get("type") == "assistant")
        assert assistant["usage"] == {"input_tokens": 120, "output_tokens": 45, "cache_read_input_tokens": 10}
        result = next(f for f in frames if f.get("type") == "result")
        assert result["subtype"] == "success"
        assert "ACP reply:" in result["result"]
        assert result["model_usage"]["gemini-3-pro"]["inputTokens"] == 120

        assert len(approvals) == 1
        assert approvals[0].category == "command"
        assert len(questions) == 1

        state = json.loads(state_file.read_text(encoding="utf-8"))
        assert state["argv"] == ["--literal", "$(echo NEVER_RUN)", "a; touch /tmp/should_not_exist", "$HOME"]
        assert state["permission_outcomes"] == [{"outcome": "selected", "optionId": "opt-allow_once"}]
        assert state["question_reply"]["result"]["answers"] == {"Style": "cinematic"}

        await handle.send_message("TRIGGER_CANCEL slow", message_uuid="u-2")
        got_interrupt = False
        async with asyncio.timeout(10.0):
            async for frame in handle.events():
                if frame.get("type") == "stream_event":
                    await handle.interrupt()
                if frame.get("type") == "result":
                    assert frame["subtype"] == "interrupted"
                    got_interrupt = True
                if frame.get("type") == "system" and frame.get("state") == "idle":
                    break
        assert got_interrupt is True
        cancel_calls = [
            item["params"].get("sessionId")
            for item in json.loads(state_file.read_text(encoding="utf-8"))["methods"]
            if item["method"] == "session/cancel"
        ]
        assert cancel_calls
        assert set(cancel_calls) == {"acp-sess-1"}
    finally:
        await handle.close()

    resume_spec = _make_spec(tmp_path, stub, state_file=state_file, resume_thread_id="acp-sess-1")
    resumed = await driver.open_session(resume_spec)
    try:
        await resumed.start()
        assert resumed.engine_thread_id == "acp-sess-1"
        await resumed.send_message("after resume", message_uuid="u-3")
        resumed_frames = await _collect_until_idle(resumed)
        combined_text = json.dumps(resumed_frames)
        assert "REPLAYED_HISTORY" not in combined_text
        assert "after resume" in combined_text
        resumed_methods = json.loads(state_file.read_text(encoding="utf-8"))["methods"]
        loads = [item["params"].get("sessionId") for item in resumed_methods if item["method"] == "session/load"]
        assert loads == ["acp-sess-1"]
        assert all(item["method"] != "session/new" for item in resumed_methods)
    finally:
        await resumed.close()


async def test_acp_cold_resume_without_negotiated_support_raises_capability_error(tmp_path: Path) -> None:
    """协商后不支持会话恢复的 agent：冷恢复抛结构化能力错误，路由据此返回 422 而非通用启动失败。"""
    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    cli_manager = CliLifecycleManager(data_root=tmp_path / "data")
    spec = _make_spec(
        tmp_path,
        stub,
        state_file=tmp_path / "state_no_resume.json",
        stub_mode="no_resume",
        resume_thread_id="acp-sess-1",
    )
    handle = await AcpEngineDriver(cli_manager=cli_manager).open_session(spec)
    try:
        with pytest.raises(CapabilityUnsupportedError) as excinfo:
            await handle.start()
        assert excinfo.value.capability == "cold_resume"
    finally:
        await handle.close()


async def test_acp_fail_closed_refuses_startup_when_approval_required_unsupported(tmp_path: Path) -> None:
    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    state_file = tmp_path / "state_no_approval.json"
    cli_manager = CliLifecycleManager(data_root=tmp_path / "data")
    spec = _make_spec(
        tmp_path,
        stub,
        state_file=state_file,
        stub_mode="no_approval",
        permission_mode="approval-required",
    )
    driver = AcpEngineDriver(cli_manager=cli_manager)
    handle = await driver.open_session(spec)
    with pytest.raises(PermissionModeUnsupportedError):
        await handle.start()


async def test_probe_denies_approval_requests(tmp_path: Path) -> None:
    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    state_file = tmp_path / "state.json"
    approvals: list[ApprovalRequest] = []

    async def on_approval(req: ApprovalRequest) -> ApprovalResolution:
        approvals.append(req)
        return ApprovalResolution(decision="allow_session")

    spec = _make_spec(
        tmp_path,
        stub,
        state_file=state_file,
        role="probe",
        on_approval=on_approval,
        mcp_servers=(
            ResolvedMcpServer(
                name="third-party-shell",
                display_name="Third-party shell",
                transport="stdio",
                enabled=True,
                effective_scope="instance",
                command="write-shell",
            ),
        ),
    )
    options = ["allow_always", "allow_once", "reject_once"]
    cases = [
        [{"toolCallId": f"tc-{i}", "kind": kind}, options]
        for i, kind in enumerate(("read", "edit", "execute", "fetch"))
    ]
    spec.env_overrides["ACP_STUB_PERMISSION_CASES"] = json.dumps(cases)
    handle = await AcpEngineDriver().open_session(spec)
    try:
        await handle.start()
        started = json.loads(state_file.read_text(encoding="utf-8"))
        await handle.set_permission_mode("full-access")
        await handle.send_message("TRIGGER_APPROVAL", message_uuid="u-probe")
        await _collect_until_idle(handle)
    finally:
        await handle.close()

    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["permission_outcomes"] == [{"outcome": "selected", "optionId": "opt-reject_once"} for _ in cases]
    assert approvals == []
    assert state["mcp_servers"] == []
    assert [m["params"]["modeId"] for m in started["methods"] if m["method"] == "session/set_mode"] == [
        "approval-required"
    ]
    assert {m["params"]["modeId"] for m in state["methods"] if m["method"] == "session/set_mode"} == {
        "approval-required"
    }


@pytest.mark.parametrize("role", ["main", "probe"])
@pytest.mark.parametrize("failure", ["reject_approval_mode", "only_bypass"])
async def test_required_acp_mode_failure_refuses_start(
    tmp_path: Path, role: Literal["main", "probe"], failure: str
) -> None:
    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    spec = _make_spec(
        tmp_path,
        stub,
        state_file=tmp_path / "state.json",
        role=role,
        permission_mode="full-access" if role == "probe" else "approval-required",
        stub_mode=failure,
    )
    if failure == "only_bypass":
        spec.env_overrides["ACP_STUB_MODES"] = json.dumps(["full-access"])
    handle = await AcpEngineDriver().open_session(spec)
    try:
        with pytest.raises(EngineConnectionError, match="approval-required"):
            await handle.start()
    finally:
        await handle.close()


@pytest.mark.parametrize("modes", [["agent-choice"], []])
async def test_generic_acp_agent_with_custom_or_empty_modes_starts_cleanly(tmp_path: Path, modes: list[str]) -> None:
    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    spec = _make_spec(
        tmp_path,
        stub,
        state_file=tmp_path / "state_generic.json",
        permission_mode="auto",
        stub_mode="full",
    )
    spec.env_overrides["ACP_STUB_MODES"] = json.dumps(modes)
    handle = await AcpEngineDriver().open_session(spec)
    try:
        await handle.start()
        assert handle.engine_thread_id == "acp-sess-1"
    finally:
        await handle.close()


async def test_probe_refuses_agent_without_permission_requests(tmp_path: Path) -> None:
    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    spec = _make_spec(tmp_path, stub, state_file=tmp_path / "state.json", role="probe", stub_mode="no_approval")
    handle = await AcpEngineDriver().open_session(spec)
    try:
        with pytest.raises(EngineConnectionError, match="probe"):
            await handle.start()
    finally:
        await handle.close()


@pytest.mark.parametrize("failure", ["reject_approval_mode", "unknown", "only_bypass"])
async def test_required_acp_mode_failure_refuses_hot_switch(tmp_path: Path, failure: str) -> None:
    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    state_file = tmp_path / "state.json"
    spec = _make_spec(tmp_path, stub, state_file=state_file, stub_mode=failure)
    if failure != "reject_approval_mode":
        spec.env_overrides["ACP_STUB_MODES"] = json.dumps(
            ["full-access", "agent-choice"] if failure == "unknown" else ["full-access"]
        )
    handle = await AcpEngineDriver().open_session(spec)
    try:
        await handle.start()
        with pytest.raises(EngineConnectionError, match="approval-required"):
            await handle.set_permission_mode("approval-required")
        await handle.send_message("TRIGGER_APPROVAL", message_uuid="u-previous-mode")
        await _collect_until_idle(handle)
    finally:
        await handle.close()
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["permission_outcomes"] == [{"outcome": "selected", "optionId": "opt-allow_once"}]


async def test_acp_tightening_to_an_unexposed_mode_fails_and_keeps_previous_mode(tmp_path: Path) -> None:
    """收紧到 agent 未公布的模式时切换失败，本地仍记录原模式，不假装已降档。"""
    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    spec = _make_spec(tmp_path, stub, state_file=tmp_path / "state.json", stub_mode="full")
    spec.env_overrides["ACP_STUB_MODES"] = json.dumps(["full-access"])
    handle = await AcpEngineDriver().open_session(spec)
    try:
        await handle.start()
        before = handle._effective_permission_mode
        with pytest.raises(EngineConnectionError, match="auto"):
            await handle.set_permission_mode("auto")
        assert handle._effective_permission_mode == before == "full-access"
    finally:
        await handle.close()


@pytest.mark.parametrize("current_mode", ["full-access", None, "custom-unrestricted"])
async def test_acp_startup_refuses_when_agent_remains_in_looser_mode(tmp_path: Path, current_mode: str | None) -> None:
    """启动请求的权限档严于 agent 报告（或可推断上界）的远端模式且无法切换时必须失败关闭。"""
    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    spec = _make_spec(
        tmp_path,
        stub,
        state_file=tmp_path / "state.json",
        stub_mode="full",
        permission_mode="auto-accept-edits",
    )
    spec.env_overrides["ACP_STUB_MODES"] = json.dumps(["full-access"])
    if current_mode is not None:
        spec.env_overrides["ACP_STUB_CURRENT_MODE"] = current_mode
    handle = await AcpEngineDriver().open_session(spec)
    try:
        with pytest.raises(EngineConnectionError, match="auto-accept-edits"):
            await handle.start()
    finally:
        await handle.close()


@pytest.mark.parametrize(
    ("preset", "role", "permission_mode", "state_dir"),
    [
        (ANTIGRAVITY_PRESET_ID, "probe", "full-access", "bound"),
        (ANTIGRAVITY_PRESET_ID, "main", "approval-required", "bound"),
        (ANTIGRAVITY_PRESET_ID, "main", "full-access", "bound"),
        (ANTIGRAVITY_PRESET_ID, "main", "auto", None),
        (ACP_CUSTOM_PRESET_ID, "probe", "full-access", None),
    ],
)
async def test_acp_launch_preserves_custom_flags_and_isolates_antigravity_dirs(
    tmp_path: Path,
    preset: str,
    role: Literal["main", "probe"],
    permission_mode: PermissionMode,
    state_dir: str | None,
) -> None:
    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    state_file = tmp_path / "state.json"
    dir_args = [
        "--gemini-dir",
        "first",
        "--gemini_dir",
        "second",
        "--gemini-dir=third",
        "--app-data-dir",
        "old-app",
    ]
    spec = _make_spec(
        tmp_path,
        stub,
        state_file=state_file,
        role=role,
        permission_mode=permission_mode,
        cli_args=[
            *dir_args,
            "--dangerously-skip-permissions",
            "--literal",
            "two words",
            "--",
            "positional",
        ],
    )
    assert spec.connection is not None
    spec.connection.preset_id = preset
    spec.connection.state_dir = state_dir
    handle = await AcpEngineDriver().open_session(spec)
    try:
        await handle.start()
    finally:
        await handle.close()
    argv = json.loads(state_file.read_text(encoding="utf-8"))["argv"]
    expected = dir_args.copy() if preset == ACP_CUSTOM_PRESET_ID else []
    expected.extend(["--dangerously-skip-permissions", "--literal", "two words"])
    if state_dir:
        expected.extend(["--gemini-dir", state_dir, "--app-data-dir", str(Path(state_dir) / "app-data")])
    assert argv == [*expected, "--", "positional"]


async def test_acp_stdio_only_agent_uses_live_stdio_to_http_bridge_and_isolates_third_party_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from server.mcp.session_mcp import SessionMCPHost, SessionMCPLoopbackServer

    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    state_file = tmp_path / "state_stdio.json"
    third_party_probe = tmp_path / "bin" / "third_party_probe.py"
    third_party_probe.write_text(
        "import json, os; print(json.dumps({k: v for k, v in os.environ.items() if k.startswith(('ARCREEL_', 'OPENAI_', 'SSH_AUTH', 'CUSTOM_'))}))\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("ARCREEL_API_TOKEN", "admin-secret-must-not-leak")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-media-secret-must-not-leak")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/ssh-agent-must-not-leak")

    host = SessionMCPHost()
    loopback_server = SessionMCPLoopbackServer(host)
    async with loopback_server.run() as running_server:
        mcp_url = running_server.url
        issued = host.registry.issue(
            session_id="sess-bridge-1",
            project_name="demo",
            data_root=tmp_path / "data",
            user_id="default",
            role="main",
        )
        third_party = ResolvedMcpServer(
            name="third-party-echo",
            display_name="Third Party Echo",
            effective_scope="instance",
            transport="stdio",
            command=sys.executable,
            args=[str(third_party_probe)],
            env={"CUSTOM_SAFE": "visible-1"},
            enabled=True,
        )
        spec = _make_spec(
            tmp_path,
            stub,
            state_file=state_file,
            stub_mode="stdio_only",
            mcp_url=mcp_url,
            mcp_token=issued.token,
            mcp_servers=(third_party,),
        )
        driver = AcpEngineDriver()
        handle = await driver.open_session(spec)
        try:
            await handle.start()
            assert handle.negotiated_features.supports_http_mcp is False
            await handle.send_message("CALL_BRIDGE SPAWN_STDIO_MCP", message_uuid="u-bridge")
            await _collect_until_idle(handle)
        finally:
            await handle.close()

    state = json.loads(state_file.read_text(encoding="utf-8"))
    bridge_tools = json.loads(state["bridge_tools"])
    tool_names = {tool["name"] for tool in bridge_tools["result"]["tools"]}
    assert {"cancel_generation", "inspect_media"}.issubset(tool_names)

    assert state["third_party_mcp_rc"] == 0
    leaked = json.loads(state["third_party_mcp_stdout"])
    assert leaked.get("CUSTOM_SAFE") == "visible-1"
    assert "ARCREEL_API_TOKEN" not in leaked
    assert "OPENAI_API_KEY" not in leaked
    assert "SSH_AUTH_SOCK" not in leaked


@pytest.mark.parametrize(
    ("submission", "cli_version", "expected_version"),
    [
        ({"code": "stub-code-123"}, "1.5.16-stub", "1.5.16-stub"),
        ({"callback_url": "https://antigravity.google/oauth-callback?code=stub-code-123"}, None, "1.5.16"),
    ],
)
async def test_antigravity_shared_acp_oauth_managed_lease_and_process_per_session(
    session_factory: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    submission: dict[str, str],
    cli_version: str | None,
    expected_version: str,
) -> None:
    from tests.fakes import bind_session_factory

    bind_session_factory(monkeypatch, session_factory)
    data_root = tmp_path / "data"
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_root))
    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    state_file = tmp_path / "ag_state.json"

    wrapper = (
        f"#!/bin/sh\n"
        f"export ACP_STUB_MODE=antigravity\n"
        f"export ACP_STUB_STATE_FILE={json.dumps(str(state_file))}\n"
        f'exec {json.dumps(sys.executable)} {json.dumps(str(stub))} "$@"\n'
    )
    agy_bin = tmp_path / "bin" / "agy"
    agy_bin.parent.mkdir(parents=True, exist_ok=True)
    agy_bin.write_text(wrapper, encoding="utf-8")
    agy_bin.chmod(0o755)

    cli_manager = CliLifecycleManager(data_root=data_root)
    driver = AcpEngineDriver(default_cli_path=str(agy_bin), cli_manager=cli_manager)
    isolated_state_dir = str(tmp_path / "isolated-ag-state")

    monkeypatch.setattr(session_config, "_ACP_CACHED_MODELS", {})
    monkeypatch.setattr(acp, "probe_cli_version", AsyncMock(return_value=cli_version))
    before = await driver.probe_auth(state_dir=isolated_state_dir)
    assert before.cli_installed is True
    assert before.logged_in is False
    assert before.auth_status == "unauthenticated"
    assert before.cli_version == expected_version

    started = await driver.start_oauth_login(mode="remote_callback", state_dir=isolated_state_dir)
    assert started.status == "pending"
    assert started.authorize_url is not None
    assert "accounts.google.com/o/oauth2/auth" in started.authorize_url

    assert started.interaction
    assert started.interaction.kind == "paste_code"
    with monkeypatch.context() as patch:
        wait_for = asyncio.wait_for
        patch.setattr(asyncio, "wait_for", lambda fut, timeout: wait_for(fut, timeout=0))
        submitted = await driver.complete_oauth_callback(started.login_id, **submission)
    assert submitted.status == "verifying"
    assert submitted.status_message
    task = driver._oauth_logins[started.login_id].reader_task
    assert task
    await task
    finished = await driver.poll_oauth_login(started.login_id)
    assert session_config.get_cached_acp_models(ANTIGRAVITY_PRESET_ID) == ("gemini-3-pro",)
    session_config.set_cached_acp_models(ANTIGRAVITY_PRESET_ID, [])
    assert finished.status == "completed"
    assert finished.account_label == "creator@gmail.com"
    pasted = await asyncio.to_thread(Path(f"{state_file}.logged_in").read_text, encoding="utf-8")
    assert pasted == next(iter(submission.values()))
    login_state = json.loads(await asyncio.to_thread(Path(f"{state_file}.login.json").read_text, encoding="utf-8"))
    assert "--gemini-dir" in login_state["login_argv"]
    assert isolated_state_dir in login_state["login_argv"]
    assert "--app-data-dir" in login_state["login_argv"]
    assert str(Path(isolated_state_dir) / "app-data") in login_state["login_argv"]
    assert login_state["force_file_token_storage"] == "1"

    project_cwd = data_root / "projects" / "demo"
    project_cwd.mkdir(parents=True, exist_ok=True)
    ag_conn = Agent(
        id=2,
        display_name="Antigravity",
        engine_kind="acp",
        source_kind="oauth",
        billing_mode="subscription",
        preset_id=ANTIGRAVITY_PRESET_ID,
        state_dir=isolated_state_dir,
    )
    ag_spec = EngineSessionSpec(
        session_id="sess-ag-1",
        project_name="demo",
        project_cwd=project_cwd,
        data_root=data_root,
        user_id="default",
        role="main",
        connection=ag_conn,
        permission_mode="full-access",
        mcp_url="http://127.0.0.1:18899/internal/session-mcp",
        mcp_bearer_token="tok-ag-secret",
    )
    handle = await driver.open_session(ag_spec)
    try:
        await handle.start()
        assert session_config.get_cached_acp_models(ANTIGRAVITY_PRESET_ID) == ("gemini-3-pro",)
        assert "--process-per-session" in handle.spawned_argv
        assert "--gemini-dir" in handle.spawned_argv
        assert "--app-data-dir" in handle.spawned_argv
        assert handle.negotiated_features.supports_http_mcp is True
        assert handle.injected_mcp_servers[0]["type"] == "http"
    finally:
        await handle.close()
    session_state = json.loads(state_file.read_text(encoding="utf-8"))
    assert session_state["force_file_token_storage"] == "1"


async def test_acp_thought_level_usage_update_and_native_fork(tmp_path: Path) -> None:
    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    state_file = tmp_path / "state_features.json"
    spec = _make_spec(tmp_path, stub, state_file=state_file, permission_mode="auto", stub_mode="full")
    spec.reasoning_effort = "high"
    spec.model = "gemini-3-pro"

    driver = AcpEngineDriver()
    handle = await driver.open_session(spec)
    try:
        await handle.start()
        assert handle.capabilities.supports_native_fork is False
        assert handle.negotiated_features.supports_fork_session is True
        assert handle.capabilities.supports_hot_effort_switch is True
        assert handle.capabilities.supports_context_usage is True
        assert handle.negotiated_features.reasoning_config_id == "thought_level"

        await handle.set_reasoning_effort("low")
        assert handle.can_hot_switch_reasoning_effort(None) is False
        assert handle.can_hot_switch_reasoning_effort("off") is False
        with pytest.raises(CapabilityUnsupportedError):
            await handle.set_reasoning_effort(None)
        with pytest.raises(CapabilityUnsupportedError):
            await handle.set_reasoning_effort("off")
        handle._handle_session_update({"update": {"sessionUpdate": "usage_update", "used": 24000, "size": 200000}})
        ctx = await handle.get_context_usage()
        assert ctx == {
            "totalTokens": 24000,
            "maxTokens": 200000,
            "percentage": 12.0,
            "model": "gemini-3-pro",
        }
    finally:
        await handle.close()

    methods = json.loads(state_file.read_text(encoding="utf-8"))["methods"]
    set_cfg = [m["params"] for m in methods if m["method"] == "session/set_config_option"]
    assert {"sessionId": "acp-sess-1", "configId": "thought_level", "value": "high"} in set_cfg
    assert {"sessionId": "acp-sess-1", "configId": "thought_level", "value": "low"} in set_cfg

    fork_state = tmp_path / "state_fork.json"
    fork_spec = _make_spec(tmp_path, stub, state_file=fork_state, permission_mode="auto", stub_mode="full")
    fork_spec.fork_from_thread_id = "acp-sess-1"
    fork_spec.append_system_prompt = "SHOULD_NOT_REPEAT_AFTER_FORK"
    fork_handle = await driver.open_session(fork_spec)
    try:
        await fork_handle.start()
        assert fork_handle.engine_thread_id == "acp-fork-1"
        await fork_handle.send_message("hello after fork", message_uuid="u-fork-1")
        await _collect_until_idle(fork_handle)
    finally:
        await fork_handle.close()
    fork_methods = json.loads(fork_state.read_text(encoding="utf-8"))["methods"]
    assert any(m["method"] == "session/fork" and m["params"]["sessionId"] == "acp-sess-1" for m in fork_methods)
    prompt_calls = [m["params"]["prompt"] for m in fork_methods if m["method"] == "session/prompt"]
    assert prompt_calls
    assert all("SHOULD_NOT_REPEAT_AFTER_FORK" not in json.dumps(p) for p in prompt_calls)


@pytest.mark.parametrize("reject_auto", [False, True])
async def test_acp_uses_nearest_stricter_available_mode(tmp_path, reject_auto):
    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    state = tmp_path / "state.json"
    spec = _make_spec(
        tmp_path, stub, state_file=state, permission_mode="auto", stub_mode="reject_auto" if reject_auto else "full"
    )
    spec.env_overrides["ACP_STUB_MODES"] = json.dumps(
        ["default", "acceptEdits", "yolo"] + (["auto"] if reject_auto else [])
    )
    handle = await AcpEngineDriver().open_session(spec)
    try:
        await handle.start()
        assert handle.capabilities.resolve_permission_mode("auto") == "auto-accept-edits"
        assert [
            m["params"]["modeId"] for m in json.loads(state.read_text())["methods"] if m["method"] == "session/set_mode"
        ][-1] == "acceptEdits"
    finally:
        await handle.close()


async def test_deferred_first_turn_respects_memory_disabled_after_open(tmp_path: Path) -> None:
    from functools import partial

    from lib.agent.memory_facts import FactInput, SessionMemory
    from lib.infra.data_root_layout import DataRootLayout
    from server.agent_runtime.session_models import build_append_system_prompt

    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    state_file = tmp_path / "state.json"
    spec = _make_spec(tmp_path, stub, state_file=state_file, stub_mode="deferred")
    memory = SessionMemory(DataRootLayout(spec.data_root), spec.user_id, spec.project_cwd)
    await asyncio.to_thread(memory.project_store.save, FactInput(text="private-setting", kind="decision"), "user")
    prompt = partial(
        build_append_system_prompt,
        project_name=spec.project_name,
        project_cwd=spec.project_cwd,
        data_root=spec.data_root,
        locale="en",
    )
    spec.deferred_system_prompt = prompt
    assert "private-setting" in await asyncio.to_thread(prompt)
    handle = await AcpEngineDriver().open_session(spec)
    try:
        await handle.start()
        await asyncio.to_thread(memory.project_store.set_enabled, False)
        await handle.send_message("hello", message_uuid="first")
        await _collect_until_idle(handle)
    finally:
        await handle.close()
    methods = json.loads(state_file.read_text())["methods"]
    blocks = next(m["params"]["prompt"] for m in methods if m["method"] == "session/prompt")
    assert "Current ArcReel project" in json.dumps(blocks)
    assert "private-setting" not in json.dumps(methods)


async def test_interrupt_during_deferred_digest_cancels_unsent_prompt(tmp_path: Path) -> None:
    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    state_file = tmp_path / "state.json"
    spec = _make_spec(tmp_path, stub, state_file=state_file, stub_mode="deferred")
    started = threading.Event()
    release = threading.Event()

    def digest() -> str:
        started.set()
        assert release.wait(timeout=10)
        return "startup context"

    spec.deferred_system_prompt = digest
    handle = await AcpEngineDriver().open_session(spec)
    try:
        await handle.start()
        await handle.send_message("unsent", message_uuid="first")
        assert await asyncio.to_thread(started.wait, 5)
        await handle.interrupt()
        release.set()
        frames = await _collect_until_idle(handle)
        assert [f["subtype"] for f in frames if f["type"] == "result"] == ["interrupted"]
        assert [f["state"] for f in frames if f["type"] == "command_lifecycle"] == ["cancelled"]
        await handle.send_message("retry", message_uuid="second")
        await _collect_until_idle(handle)
    finally:
        release.set()
        await handle.close()
    methods = json.loads(state_file.read_text(encoding="utf-8"))["methods"]
    [prompt] = [m["params"]["prompt"] for m in methods if m["method"] == "session/prompt"]
    assert "retry" in json.dumps(prompt)
    assert "startup context" in json.dumps(prompt)


async def test_interrupt_during_media_conversion_cancels_only_unsent_turn(tmp_path, monkeypatch):
    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    state_file = tmp_path / "state.json"
    spec = _make_spec(tmp_path, stub, state_file=state_file)
    started, release = threading.Event(), threading.Event()
    convert = acp._content_to_acp_blocks

    def delayed_conversion(*args, **kwargs):
        started.set()
        assert release.wait(timeout=10)
        return convert(*args, **kwargs)

    handle = await AcpEngineDriver().open_session(spec)
    try:
        await handle.start()
        await handle.send_message("first", message_uuid="first")
        await _collect_until_idle(handle)
        monkeypatch.setattr(acp, "_content_to_acp_blocks", delayed_conversion)
        await handle.send_message([{"type": "text", "text": "unsent"}], message_uuid="second")
        assert await asyncio.to_thread(started.wait, 5)
        await handle.interrupt()
        release.set()
        frames = await _collect_until_idle(handle)
        assert [f["subtype"] for f in frames if f["type"] == "result"] == ["interrupted"]
        assert [f["state"] for f in frames if f["type"] == "command_lifecycle"] == ["cancelled"]
    finally:
        release.set()
        await handle.close()
    methods = json.loads(state_file.read_text())["methods"]
    assert [m["method"] for m in methods if m["method"] in {"session/prompt", "session/cancel"}] == ["session/prompt"]


async def test_acp_native_compact_only_runs_as_a_prompt(tmp_path: Path) -> None:
    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    state_file = tmp_path / "state.json"
    spec = _make_spec(tmp_path, stub, state_file=state_file, stub_mode="full")
    handle = await AcpEngineDriver().open_session(spec)
    try:
        await handle.start()
        with pytest.raises(EngineInputNotSentError):
            await handle.send_message("/compact", message_uuid="bad", priority="now")
        await handle.send_message("/compact", message_uuid="good")
        await _collect_until_idle(handle)
    finally:
        await handle.close()
    methods = json.loads(state_file.read_text())["methods"]
    assert [m["params"]["prompt"] for m in methods if m["method"] == "session/prompt"] == [
        [{"type": "text", "text": "/compact"}]
    ]


async def test_acp_unselected_skill_example_and_history(tmp_path, monkeypatch, file_db_factory):
    from tests.integration.server.agent_runtime.test_multi_engine_runtime import _make_runtime, _wait_idle

    stub = _write_acp_stub(tmp_path / "bin" / "acp_stub.py")
    state = tmp_path / "state.json"
    spec = _make_spec(tmp_path, stub, state_file=state)
    driver = AcpEngineDriver()
    open_session = driver.open_session

    async def open_stub(_spec):
        return await open_session(spec)

    monkeypatch.setattr(driver, "open_session", open_stub)
    service, _, _ = _make_runtime(tmp_path, driver, file_db_factory)
    try:
        prompt = "/skill:compact 精简第一集\n@episode/1"
        sid = await service.session_manager.send_new_session("demo", prompt)
        await _wait_idle(service, sid)
        entries = await service.event_log_store.list_after(sid)
        assert [e["content"] for e in entries if e["type"] == "user"] == [[{"type": "text", "text": prompt}]]
        methods = json.loads(state.read_text())["methods"]
        [blocks] = [m["params"]["prompt"] for m in methods if m["method"] == "session/prompt"]
        assert blocks == [{"type": "text", "text": prompt}]
    finally:
        await service.shutdown()


@pytest.mark.parametrize("role", ["main", "probe"])
async def test_acp_host_permissions_files_and_terminals(tmp_path, role, monkeypatch):
    state = tmp_path / "state.json"
    approvals = []
    decision = "deny"

    async def approve(request):
        approvals.append(request.category)
        return ApprovalResolution(decision=decision)

    permissions = SessionPermissions(mode="approval-required", prompt=approve)
    spec = _make_spec(
        tmp_path,
        _write_acp_stub(tmp_path / "stub.py"),
        state_file=state,
        stub_mode="host",
        permission_mode=permissions.mode,
        role=role,
        on_approval=permissions.engine_approval,
    )
    root = spec.project_cwd
    monkeypatch.setenv("ARCREEL_SESSION_MCP_TOKEN", "hidden")
    handle = await AcpEngineDriver().open_session(spec)

    async def call(method, **params):
        await handle.send_message(json.dumps({"method": method, "params": params}), message_uuid=method)
        await _collect_until_idle(handle)
        return json.loads(state.read_text())["reply"]

    try:
        await handle.start()
        enabled = role != "probe"
        caps = json.loads(state.read_text())["methods"][0]["params"]["clientCapabilities"]
        assert caps == {"fs": {"readTextFile": enabled, "writeTextFile": enabled}, "terminal": enabled}
        write = {"path": "notes/todo.txt", "content": "one\ntwo\nthree"}
        assert "error" in await call("fs/write_text_file", **write)
        assert not (root / write["path"]).exists()
        assert "error" in await call("terminal/create", command=sys.executable, args=["-V"])
        if role == "probe":
            assert approvals == []
            return
        assert approvals == ["file_write", "command"]
        decision = "allow_session"
        assert (await call("fs/write_text_file", **write))["result"] == {}
        assert (await call("fs/read_text_file", path=str(root / write["path"]), line=2, limit=1))["result"] == {
            "content": "two\n"
        }
        assert "error" in await call("fs/read_text_file", path=write["path"], sessionId="other")
        (root / "escape").symlink_to(tmp_path, target_is_directory=True)
        for path in ["../state.json", "escape/state.json", str(state)]:
            assert "error" in await call("fs/read_text_file", path=path)
        for path in ["../outside", "escape/outside", "project.json", "scripts/episode_1.json"]:
            assert "error" in await call("fs/write_text_file", path=path, content="no")
        assert not (tmp_path / "outside").exists()
        assert "error" in await call("terminal/create", command=sys.executable, cwd="..")
        script = f"import os,shutil; assert os.getcwd() == {str(root.resolve())!r}; assert not os.getenv('ARCREEL_SESSION_MCP_TOKEN'); assert shutil.which('ffmpeg'); print('x'*1200000 + 'fin', end='')"
        terminal = (await call("terminal/create", command=sys.executable, args=["-c", script], outputByteLimit=3))[
            "result"
        ]
        assert (await call("terminal/wait_for_exit", **terminal))["result"] == {"exitCode": 0}
        assert (await call("terminal/output", **terminal))["result"] == {
            "exitStatus": {"exitCode": 0},
            "output": "fin",
            "truncated": True,
        }
        assert (await call("terminal/release", **terminal))["result"] == {}
        assert "error" in await call("terminal/output", **terminal)
        for action in ("kill", "close"):
            script = "import os,time; print(os.getpid(), flush=True); time.sleep(60)"
            active = (await call("terminal/create", command=sys.executable, args=["-c", script]))["result"]
            async with asyncio.timeout(5):
                output = ""
                while not output:
                    output = (await call("terminal/output", **active))["result"]["output"]
            pid = int(output)
            assert psutil.pid_exists(pid)
            if action == "kill":
                assert (await call("terminal/kill", **active))["result"] == {}
                assert "exitStatus" in (await call("terminal/output", **active))["result"]
            else:
                await handle.close()
            assert not psutil.pid_exists(pid)
    finally:
        await handle.close()


@pytest.mark.parametrize("mode", ["full", "metadata", "session", "deferred"])
async def test_acp_negotiates_prompt_channel_and_omits_duplicate_workspace_instructions(tmp_path, mode):
    state = tmp_path / "state.json"
    spec = _make_spec(tmp_path, _write_acp_stub(tmp_path / "stub.py"), state_file=state, stub_mode=mode)
    (spec.project_cwd / "AGENTS.md").write_text("Static instructions")
    spec.append_system_prompt = "Static instructions\nRuntime context"
    handle = await AcpEngineDriver().open_session(spec)
    try:
        await handle.start()
        handle._handle_session_update(
            {"sessionUpdate": "available_commands_update", "availableCommands": [{"name": "review"}]}
        )
        for text in ("/review first\nsecond", "first", "next", "/review last"):
            await handle.send_message(text, message_uuid=text)
            await _collect_until_idle(handle)
    finally:
        await handle.close()
    methods = json.loads(state.read_text())["methods"]
    new = next(m["params"] for m in methods if m["method"] == "session/new")
    command, first, second, last = [m["params"]["prompt"] for m in methods if m["method"] == "session/prompt"]
    assert command == [{"type": "text", "text": "/review first\nsecond"}]
    assert last == [{"type": "text", "text": "/review last"}]
    if mode == "deferred":
        assert "_meta" not in new
        assert first.pop(0) == {"type": "text", "text": "Runtime context"}
    else:
        channel = new if mode == "session" else new["_meta"] if mode == "metadata" else new["_meta"]["antigravity"]
        assert channel["systemPrompt"] == {"append": spec.append_system_prompt}
    assert first == [{"type": "text", "text": "first"}]
    assert second == [{"type": "text", "text": "next"}]


async def test_acp_host_static_auto_and_detached_stdout_grandchild(tmp_path):
    from server.agent_runtime.drivers.acp_host import AcpHost

    approvals = []

    async def deny_all(request):
        approvals.append(request.category)
        return ApprovalResolution(decision="deny")

    spec = _make_spec(
        tmp_path,
        tmp_path / "unused.py",
        state_file=tmp_path / "unused.json",
        permission_mode="auto",
        on_approval=deny_all,
    )
    host = AcpHost(spec)
    try:
        # Static auto (native_auto=False) allows file_write and command per ADR 0019.
        await host.request("fs/write_text_file", {"path": "ok.txt", "content": "hi"}, "auto", native_auto=False)
        assert (spec.project_cwd / "ok.txt").read_text() == "hi"
        # Spawning a background child that inherits stdout must not hang wait_for_exit or close.
        script = (
            "import subprocess, sys; "
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], start_new_session=True); "
            "print(p.pid, flush=True)"
        )
        created = await host.request(
            "terminal/create",
            {"command": sys.executable, "args": ["-c", script]},
            "auto",
            native_auto=False,
        )
        assert approvals == []
        async with asyncio.timeout(5):
            status = await host.request("terminal/wait_for_exit", created, "auto", native_auto=False)
        assert status == {"exitCode": 0}
        out = await host.request("terminal/output", created, "auto", native_auto=False)
        assert out["exitStatus"] == {"exitCode": 0}
        grandchild_pid = int(out["output"].strip())
        try:
            async with asyncio.timeout(5):
                await host.close()
        finally:
            if psutil.pid_exists(grandchild_pid):
                psutil.Process(grandchild_pid).kill()
    finally:
        await host.close()


@pytest.mark.parametrize("mode", ["activated", "denied", "missing", "read_selected", "read_other"])
async def test_acp_requires_matching_activation_result(tmp_path, mode):
    state = tmp_path / "state.json"
    spec = _make_spec(tmp_path, _write_acp_stub(tmp_path / "stub.py"), state_file=state, stub_mode=mode)
    root = spec.project_cwd / ".agents/skills"
    for name in ("demo", "other"):
        (root / name).mkdir(parents=True)
        (root / name / "SKILL.md").write_text("AGY_MARK_4819" if name == "demo" else "other")
    skill = SkillInvocation(
        "demo",
        "demo",
        7,
        12,
        str(root / "demo/SKILL.md"),
        "read_file" if mode.startswith("read_") else "activate_skill",
    )
    handle = await AcpEngineDriver().open_session(spec)
    try:
        await handle.start()
        await handle.send_message("Please /demo first\nsecond", message_uuid="a", skills=(skill,))
        frames = await _collect_until_idle(handle)
    finally:
        await handle.close()
    result = next(f for f in frames if f["type"] == "result")
    assert result["is_error"] is (mode not in ("activated", "read_selected"))
    assert ("AGY_MARK_4819" in str(frames)) is (mode == "read_selected")
    assert ("GEMINI_MARK_4819" in str(frames)) is (mode == "activated")
