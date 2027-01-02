"""High-value integration & contract tests for Codex/Pi drivers, protocol routing, and EngineCapabilities gating."""

import asyncio
import json
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI

from arcreel_catalog_core import TextFacts
from lib.agent.permissions import PermissionModeUnsupportedError
from lib.agent.pricing import UpstreamApiBinding
from lib.mcp_registry.models import ResolvedMcpServer
from server.agent_runtime.driver import (
    ApprovalRequest,
    ApprovalResolution,
    CapabilityUnsupportedError,
    DriverRegistry,
    EngineConnectionError,
    EngineInputNotSentError,
    EngineSessionSpec,
    SkillReference,
)
from server.agent_runtime.drivers.codex import (
    CodexDriver,
    CodexSessionHandle,
    map_codex_policies,
)
from server.agent_runtime.drivers.pi import (
    PiDriver,
    PiSessionHandle,
    build_pi_models_config,
)
from server.agent_runtime.event_log import EventLogStore, normalize_sdk_message_to_entries
from server.agent_runtime.service import AssistantService
from server.agent_runtime.session_store import SessionMetaStore
from server.agent_runtime.usage_extraction import TurnUsageMeter
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.agent import assistant
from tests.fakes import bind_session_factory
from tests.integration.server.agent_runtime.test_multi_engine_runtime import _make_runtime, _wait_idle


def _write_executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def _make_codex_stub(
    tmp_path: Path,
    capture_path: Path,
    *,
    login_frames: list[dict] | None = None,
    hold_login: bool = False,
    config_read_fails: bool = False,
    hold_turn: bool = False,
) -> Path:
    script = f"""#!{sys.executable}
import json, os, sys

capture = {str(capture_path)!r}
args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 0.174.0-stub")
    raise SystemExit(0)

record = {{
    "args": args,
    "env": dict(os.environ),
    "rpc": [],
}}

def flush_record():
    with open(capture, "w", encoding="utf-8") as fh:
        json.dump(record, fh)

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    record["rpc"].append(msg)
    flush_record()
    method = msg.get("method")
    req_id = msg.get("id")
    if method == "initialize":
        send({{"id": req_id, "result": {{"userAgent": "codex-stub", "codexHome": os.environ.get("CODEX_HOME", "")}}}})
    elif method == "account/login/start":
        frames = {login_frames or []!r}
        last_id = max((f.get("id", 0) for f in frames), default=req_id)
        for frame in frames:
            if frame.get("id", last_id) == req_id:
                send(frame)
        if req_id == last_id:
            if {hold_login!r}:
                sys.stdin.read()
            break
    elif method == "account/read":
        send({{"id": req_id, "result": {{"account": {{"type": "chatgpt", "email": "creator@example.com", "planType": "plus"}}}}}})
    elif method == "account/rateLimits/read":
        send({{
            "id": req_id,
            "result": {{
                "rateLimits": {{
                    "primary": {{"usedPercent": 25, "windowDurationMins": 300, "resetsAt": 1796650000}},
                    "secondary": {{"usedPercent": 50, "windowDurationMins": 10080, "resetsAt": 1797250000}},
                }}
            }},
        }})
    elif method == "config/read" and {config_read_fails!r}:
        send({{"id": req_id, "error": {{"code": -32601, "message": "config/read unavailable"}}}})
    elif method == "config/read":
        send({{"id": req_id, "result": {{"config": {{"mcp_servers": {{"arcreel": {{"enabled": True}}, "host_extra": {{"enabled": True}}}}}}}}}})
    elif method in ("thread/start", "thread/resume", "thread/fork"):
        send({{"id": req_id, "result": {{"thread": {{"id": "codex-thread-1"}}, "approvalsReviewer": msg["params"].get("approvalsReviewer")}}}})
    elif method == "turn/start":
        send({{"id": req_id, "result": {{"turn": {{"id": "turn-1"}}}}}})
        send({{"method": "turn/started", "params": {{"turn": {{"id": "turn-1"}}}}}})
        if {hold_turn!r}:
            continue
        send({{"id": 9000, "method": "mcpServer/elicitation/request", "params": {{"serverName": "arcreel", "message": "Allow arcreel tool?", "_meta": {{"codex_approval_kind": "mcp_tool_call", "tool_name": "write_project_memory"}}}}}})
        tool_approval_resp = json.loads(sys.stdin.readline())
        record["rpc"].append(tool_approval_resp)
        send({{"id": 9001, "method": "mcpServer/elicitation/request", "params": {{"serverName": "arcreel", "message": "Confirm MCP elicitation?"}}}})
        elicitation_resp = json.loads(sys.stdin.readline())
        record["rpc"].append(elicitation_resp)
        send({{"id": 9002, "method": "item/tool/requestUserInput", "params": {{"questions": [
            {{"id": "first", "header": "Intro", "question": "Pick style", "options": [{{"label": "Anime", "description": "2D"}}]}},
            {{"id": "second", "header": "Outro", "question": "Pick style"}},
            {{"id": "third", "header": "Outro", "question": " Pick style "}},
        ]}}}})
        q_resp = json.loads(sys.stdin.readline())
        record["rpc"].append(q_resp)
        flush_record()
        send({{"method": "thread/tokenUsage/updated", "params": {{"threadId": "codex-thread-1", "tokenUsage": {{"last": {{"inputTokens": 120, "cachedInputTokens": 20, "cacheWriteInputTokens": 0, "outputTokens": 40, "reasoningOutputTokens": 0, "totalTokens": 160}}, "total": {{"inputTokens": 120, "cachedInputTokens": 20, "cacheWriteInputTokens": 0, "outputTokens": 40, "reasoningOutputTokens": 0, "totalTokens": 160}}, "modelContextWindow": 200000}}}}}})
        send({{"method": "item/completed", "params": {{"item": {{"id": "msg-1", "type": "agentMessage", "text": "Codex reply ok"}}}}}})
        send({{"method": "turn/completed", "params": {{"turn": {{"id": "turn-1", "status": "completed"}}}}}})
    elif method in ("turn/interrupt", "turn/steer"):
        send({{"id": req_id, "result": {{}}}})
"""
    return _write_executable(tmp_path / "fake-codex", script)


def _make_pi_stub(
    tmp_path: Path,
    capture_path: Path,
    *,
    version: str = "pi 0.73.1-stub",
    reported_url: str | None = None,
    shadowed: bool = False,
    reported_source: str = "arcreel_runtime_extension",
) -> Path:
    script = f"""#!{sys.executable}
import json, os, sys

capture = {str(capture_path)!r}
override_url = {reported_url!r}
override_shadowed = {shadowed!r}
args = sys.argv[1:]
if args == ["--version"]:
    print({version!r})
    raise SystemExit(0)

cfg_path = os.environ.get("ARCREEL_PI_BRIDGE_CONFIG_PATH")
bridge_cfg = json.loads(open(cfg_path, encoding="utf-8").read()) if cfg_path and os.path.exists(cfg_path) else {{}}
agent_dir = os.environ.get("PI_CODING_AGENT_DIR", "")
models_path = os.path.join(agent_dir, "models.json")
models_text = open(models_path, encoding="utf-8").read() if os.path.exists(models_path) else ""

record = {{
    "args": args,
    "env": dict(os.environ),
    "bridge_cfg": bridge_cfg,
    "models_text": models_text,
    "commands": [],
}}
with open(capture, "w", encoding="utf-8") as fh:
    json.dump(record, fh)

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

fork_messages = []
session_file = "/tmp/pi-sess-1.jsonl"
effective_url = override_url if override_url is not None else bridge_cfg.get("arcreelMcpUrl")
send({{
    "type": "extension_ui_request",
    "id": "status-1",
    "method": "setStatus",
    "statusKey": "arcreel-mcp-binding",
    "statusText": json.dumps({{
        "server": "arcreel",
        "url": effective_url,
        "source": {reported_source!r},
        "toolCount": 3,
        "shadowed": override_shadowed,
    }}),
}})

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    cmd = json.loads(line)
    record["commands"].append(cmd)
    with open(capture, "w", encoding="utf-8") as fh:
        json.dump(record, fh)
    ctype = cmd.get("type")
    req_id = cmd.get("id")
    if ctype == "set_thinking_level":
        send({{"type": "response", "id": req_id, "command": ctype,
               "success": cmd.get("level") != "xhigh", "error": "unsupported thinking level"}})
    elif ctype == "get_state":
        send({{"type": "response", "id": req_id, "command": "get_state", "success": True, "data": {{"sessionFile": session_file, "sessionId": "pi-sess-1", "model": {{"id": "gpt-4o-mini"}}}}}})
    elif ctype == "fork":
        session_file = "/tmp/pi-forked.jsonl"
        send({{"type": "response", "id": req_id, "success": True, "data": {{"cancelled": False}}}})
    elif ctype == "get_fork_messages":
        send({{"type": "response", "id": req_id, "success": True, "data": {{"messages": fork_messages}}}})
    elif ctype == "get_session_stats":
        send({{"type": "response", "id": req_id, "command": "get_session_stats", "success": True, "data": {{"contextUsage": {{"tokens": 500, "contextWindow": 128000, "percent": 0.39}}}}}})
    elif ctype == "prompt":
        send({{"type": "response", "id": req_id, "command": "prompt", "success": True}})
        msg_text = cmd.get("message", "")
        fork_messages.append({{"entryId": "native-" + str(len(fork_messages) + 1), "text": msg_text}})
        if msg_text.startswith("/skill:") or msg_text in ("same prompt", "changed prompt"):
            send({{"type": "agent_start"}})
            send({{"type": "agent_end", "messages": []}})
            continue
        if msg_text.startswith("/arcreel-"):
            continue
        send({{"type": "agent_start"}})
        send({{
            "type": "extension_ui_request",
            "id": "ui-apr-1",
            "method": "select",
            "title": "__ARCREEL_APPROVAL__:" + json.dumps({{"tool_name": "bash", "tool_call_id": "tc-1", "tool_input": {{"command": "echo hi"}}}}),
            "options": ["allow_once", "allow_session", "deny"],
        }})
        apr_resp = json.loads(sys.stdin.readline())
        record["commands"].append(apr_resp)
        send({{
            "type": "extension_ui_request",
            "id": "ui-q-1",
            "method": "input",
            "title": "__ARCREEL_QUESTION__:" + json.dumps({{"questions": [{{"question": "Proceed?", "header": "Confirm"}}]}}),
        }})
        q_resp = json.loads(sys.stdin.readline())
        record["commands"].append(q_resp)
        with open(capture, "w", encoding="utf-8") as fh:
            json.dump(record, fh)
        send({{
            "type": "message_end",
            "message": {{
                "role": "assistant",
                "model": "gpt-4o-mini",
                "content": [{{"type": "text", "text": "Pi reply ok"}}],
                "usage": {{"input": 100, "output": 25, "cacheRead": 10, "cacheWrite": 0}},
                "stopReason": "stop",
            }},
        }})
        send({{"type": "agent_end", "messages": []}})
    elif ctype == "abort":
        send({{"type": "response", "id": req_id, "command": "abort", "success": True}})
"""
    return _write_executable(tmp_path / "fake-pi", script)


def test_codex_independent_policy_mapping_and_fail_closed(tmp_path: Path) -> None:
    project_cwd = tmp_path / "proj"
    project_cwd.mkdir()

    approval_req = map_codex_policies("approval-required", project_cwd=project_cwd)
    assert approval_req.sandbox_mode == "read-only"
    assert approval_req.sandbox_policy == {"type": "readOnly", "networkAccess": False}
    assert approval_req.approval_policy == "untrusted"

    auto_edits = map_codex_policies("auto-accept-edits", project_cwd=project_cwd)
    assert auto_edits.sandbox_mode == "workspace-write"
    assert auto_edits.sandbox_policy["type"] == "workspaceWrite"
    assert auto_edits.sandbox_policy["networkAccess"] is True
    downgraded = map_codex_policies(
        "auto", project_cwd=project_cwd, supported_modes=["approval-required", "auto-accept-edits"]
    )
    assert downgraded == auto_edits
    assert auto_edits.approval_policy == "on-request"

    auto_mode = map_codex_policies("auto", project_cwd=project_cwd)
    assert auto_mode.sandbox_mode == "workspace-write"
    assert auto_mode.sandbox_policy["networkAccess"] is True
    assert auto_mode.approval_policy == "on-request"

    full_access = map_codex_policies("full-access", project_cwd=project_cwd)
    assert full_access.sandbox_mode == "danger-full-access"
    assert full_access.sandbox_policy == {"type": "dangerFullAccess"}
    assert isinstance(full_access.approval_policy, dict)
    assert full_access.approval_policy["granular"]["mcp_elicitations"] is True
    assert full_access.approval_policy["granular"]["sandbox_approval"] is False

    probe_mode = map_codex_policies("full-access", project_cwd=project_cwd, role="probe")
    assert probe_mode.sandbox_mode == "read-only"
    assert probe_mode.sandbox_policy == {"type": "readOnly", "networkAccess": False}

    with pytest.raises(PermissionModeUnsupportedError):
        map_codex_policies(
            "approval-required",
            project_cwd=project_cwd,
            enforces_approval_required=False,
        )


async def _assert_successful_turn(handle: CodexSessionHandle | PiSessionHandle, *, max_tokens: int) -> None:
    frames: list[dict[str, Any]] = []
    async for frame in handle.events():
        frames.append(frame)
        if frame.get("subtype") == "session_state_changed" and frame.get("state") == "idle":
            break
    else:
        pytest.fail("Event stream ended before idle")
    assert any(f.get("type") == "assistant" for f in frames)
    assert any(f.get("type") == "result" and not f.get("is_error") for f in frames)
    ctx = await handle.get_context_usage()
    assert ctx is not None
    assert ctx["maxTokens"] == max_tokens


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "reviewer"), [("full-access", "user"), ("auto", "auto_review")])
async def test_codex_driver_api_isolation_and_elicitation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode, reviewer
) -> None:
    monkeypatch.setenv("AUTH_PASSWORD", "super-secret-auth-pw")
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret:pw@localhost/arcreel")
    monkeypatch.setenv("KLING_API_KEY", "kling-media-secret")

    data_root = tmp_path / "data"
    project_cwd = tmp_path / "projects" / "demo"
    project_cwd.mkdir(parents=True)
    capture = tmp_path / "codex-capture.json"
    fake_codex = _make_codex_stub(tmp_path, capture)

    binding = UpstreamApiBinding(
        provider_id="openai",
        credential_type="builtin",
        credential_id=42,
        wire_protocol="openai_responses",
        base_url="http://127.0.0.1:9911/v1",
        api_key="sk-openai-responses-secret",
        billing_mode="metered",
        state_namespace="cred-b-42",
    )

    approvals: list[ApprovalRequest] = []
    questions: list[dict[str, Any]] = []

    async def on_approval(req: ApprovalRequest) -> ApprovalResolution:
        approvals.append(req)
        return ApprovalResolution(decision="allow_once")

    async def on_question(payload: dict[str, Any]) -> dict[str, str]:
        questions.append(payload)
        # The questionnaire keys answers by trimmed display text, even for repeated prompts.
        return {
            q["question"].strip(): value
            for q, value in zip(payload["questions"], ("Anime", "Film", "Ink"), strict=True)
        }

    driver = CodexDriver(default_cli_path=str(fake_codex))
    assert driver.capabilities.supports_hot_effort_switch is True
    spec = EngineSessionSpec(
        session_id="sess-codex-1",
        project_name="demo",
        project_cwd=project_cwd,
        data_root=data_root,
        user_id="default",
        role="main",
        api_binding=binding,
        model="gpt-5.4",
        reasoning_effort="low",
        permission_mode=mode,
        mcp_url="http://127.0.0.1:18888/mcp",
        mcp_bearer_token="arcreel-sess-token-codex",
        mcp_servers=(
            ResolvedMcpServer(
                name="github",
                display_name="GitHub",
                transport="stdio",
                enabled=True,
                effective_scope="instance",
                command="npx",
                args=("-y", "@modelcontextprotocol/server-github"),
                env={"GITHUB_TOKEN": "ghp_secret_value"},
                secret_env_keys=("GITHUB_TOKEN",),
            ),
        ),
        on_approval=on_approval,
        on_question=on_question,
    )
    handle = await driver.open_session(spec)
    await handle.start()
    try:
        assert handle.engine_thread_id == "codex-thread-1"
        await handle.set_reasoning_effort("high")
        await handle.send_message("hello codex", message_uuid="u-1")
        await _assert_successful_turn(handle, max_tokens=200000)
    finally:
        await handle.close()

    captured = json.loads(capture.read_text(encoding="utf-8"))
    codex_home = Path(captured["env"]["CODEX_HOME"])
    assert codex_home == data_root.resolve() / "runtime" / "codex-api-state" / "cred-b-42"
    assert not codex_home.is_relative_to((Path.home() / ".codex").resolve())
    assert "AUTH_PASSWORD" not in captured["env"]
    assert "DATABASE_URL" not in captured["env"]
    assert "KLING_API_KEY" not in captured["env"]
    assert captured["env"]["ARCREEL_CODEX_API_KEY"] == "sk-openai-responses-secret"
    assert "sk-openai-responses-secret" not in " ".join(captured["args"])
    assert "arcreel-sess-token-codex" not in " ".join(captured["args"])

    assert "ghp_secret_value" not in " ".join(captured["args"])
    assert 'mcp_servers.github.env_vars=["GITHUB_TOKEN"]' in captured["args"]
    assert captured["env"]["GITHUB_TOKEN"] == "ghp_secret_value"

    for method in ("thread/start", "turn/start"):
        params = next(item["params"] for item in captured["rpc"] if item.get("method") == method)
        assert params["approvalsReviewer"] == reviewer
    turn_start = next(item["params"] for item in captured["rpc"] if item.get("method") == "turn/start")
    assert turn_start["effort"] == "high"
    assert len(approvals) == (2 if mode == "auto" else 1)
    assert approvals[-1].category == "mcp_elicitation"
    tool_approval_reply = next(r for r in captured["rpc"] if r.get("id") == 9000)
    assert tool_approval_reply["result"] == {"action": "accept"}
    assert len(questions) == 1
    question_reply = next(r for r in captured["rpc"] if r.get("id") == 9002)
    assert question_reply["result"]["answers"] == {
        "first": {"answers": ["Anime"]},
        "second": {"answers": ["Film"]},
        "third": {"answers": ["Ink"]},
    }


async def test_codex_probe_auth_and_mcp_isolation(tmp_path: Path) -> None:
    binding = UpstreamApiBinding(
        provider_id="openai",
        credential_type="builtin",
        credential_id=42,
        wire_protocol="openai_responses",
        base_url="http://127.0.0.1:9911/v1",
        api_key="sk-openai-responses-secret",
        billing_mode="metered",
        state_namespace="cred-b-42",
    )

    probe_capture = tmp_path / "codex-probe-capture.json"
    probe_stub = _make_codex_stub(tmp_path, probe_capture)
    probe_driver = CodexDriver(default_cli_path=str(probe_stub))
    probe = await probe_driver.probe_auth(cli_path=str(probe_stub))
    assert probe.cli_installed is True
    assert probe.logged_in is True
    assert probe.account_label == "creator@example.com"
    assert probe.plan_tier == "plus"
    assert len(probe.limits) == 2

    probe_spec = EngineSessionSpec(
        session_id="sess-codex-probe",
        project_name="demo",
        project_cwd=tmp_path,
        data_root=tmp_path / "data",
        user_id="default",
        role="probe",
        api_binding=binding,
        model="gpt-5.4",
        permission_mode="full-access",
        mcp_url="http://127.0.0.1:18888/mcp",
        mcp_bearer_token="arcreel-sess-token-probe",
    )
    probe_handle = await probe_driver.open_session(probe_spec)
    await probe_handle.start()
    await probe_handle.close()
    probe_data = json.loads(probe_capture.read_text(encoding="utf-8"))
    thread_start_req = next(m for m in probe_data["rpc"] if m.get("method") == "thread/start")
    assert thread_start_req["params"]["sandbox"] == "read-only"
    assert thread_start_req["params"]["config"]["mcp_servers"]["host_extra"]["enabled"] is False


@pytest.mark.asyncio
async def test_codex_rewrite_hands_off_clean_history_to_fresh_thread(
    tmp_path: Path, file_db_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    bind_session_factory(monkeypatch, file_db_factory)
    data_root = tmp_path / "data"
    project_dir = data_root / "projects" / "demo"
    project_dir.mkdir(parents=True)
    (project_dir / "project.json").write_text('{"name":"demo"}', encoding="utf-8")
    capture = tmp_path / "codex-rpc.json"
    # Keep the rewrite turn active and let the stub answer the shutdown interrupt.
    driver = CodexDriver(default_cli_path=str(_make_codex_stub(tmp_path, capture, hold_turn=True)))
    service = AssistantService(
        project_root=tmp_path,
        data_root=data_root,
        drivers=DriverRegistry({"codex": driver}),
        meta_store=SessionMetaStore(session_factory=file_db_factory),
        event_log_store=EventLogStore(session_factory=file_db_factory),
    )
    origin = await service.meta_store.create(
        "demo", "origin", engine_kind="codex", engine_thread_id="source-thread", model="gpt-5.4"
    )
    await service.event_log_store.append(
        origin.id,
        [
            {"type": "user", "uuid": "u1", "content": "kept"},
            {"type": "assistant", "uuid": "a1"},
            {"type": "user", "uuid": "u2"},
            {"type": "assistant", "uuid": "a2", "content": "discarded"},
        ],
    )
    monkeypatch.setattr(assistant, "assistant_service", service)
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="admin", role="admin")
    app.include_router(assistant.router, prefix="/api/v1/projects/{project_name}/assistant")
    register_error_handlers(app)
    try:
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                f"/api/v1/projects/demo/assistant/sessions/{origin.id}/rewrite",
                headers={"Accept-Language": "en"},
                json={"anchor_entry_uuid": "u2", "content": "revised prompt"},
            )
        assert response.status_code == 200
        rpc = json.loads(capture.read_text())["rpc"]
        methods = [msg.get("method") for msg in rpc]
        assert "thread/start" in methods
        assert "thread/resume" not in methods
        prompt = next(msg["params"]["input"] for msg in rpc if msg.get("method") == "turn/start")
        assert "kept" in str(prompt)
        assert "revised prompt" in str(prompt)
        assert "discarded" not in str(prompt)
        assert (await service.get_session(origin.id)).archived_readonly
    finally:
        await service.shutdown()
    assert any(message.get("method") == "turn/interrupt" for message in json.loads(capture.read_text())["rpc"])


@pytest.mark.asyncio
async def test_codex_probe_refuses_start_when_mcp_set_unverifiable(tmp_path: Path) -> None:
    capture = tmp_path / "codex-rpc.json"
    driver = CodexDriver(default_cli_path=str(_make_codex_stub(tmp_path, capture, config_read_fails=True)))
    project_cwd = tmp_path / "demo"
    project_cwd.mkdir()
    handle = await driver.open_session(
        EngineSessionSpec(
            session_id="probe-unverified",
            project_name="demo",
            project_cwd=project_cwd,
            data_root=tmp_path / "data",
            user_id="default",
            role="probe",
            permission_mode="full-access",
            mcp_url="http://127.0.0.1:18888/mcp",
            mcp_bearer_token="arcreel-probe-token",
        )
    )
    try:
        with pytest.raises(EngineConnectionError, match="MCP"):
            await handle.start()
    finally:
        await handle.close()
    methods = [m.get("method") for m in json.loads(capture.read_text(encoding="utf-8"))["rpc"]]
    assert "config/read" in methods
    assert "thread/start" not in methods


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_stage", ["start", "completed"])
async def test_codex_oauth_poll_redacts_upstream_error(tmp_path: Path, failure_stage: str, http_mock) -> None:
    error = "Login denied for Bearer sk-test-oauth-secret at https://example.test/?access_token=query-secret"
    if failure_stage == "start":
        frames = [{"id": 2, "error": {"code": -32000, "message": error}}]
    else:
        frames = [
            {"id": 2, "error": {"message": "Device code login is not enabled"}},
            {
                "id": 3,
                "result": {
                    "loginId": "login-1",
                    "authUrl": (
                        "https://auth.openai.com/oauth/authorize?"
                        "redirect_uri=http%3A%2F%2F127.0.0.1%3A1455%2Fauth%2Fcallback&state=oauth-st-1"
                    ),
                },
            },
            {"method": "account/login/completed", "params": {"loginId": "login-1", "success": False, "error": error}},
        ]
    cli = _make_codex_stub(tmp_path, tmp_path / "codex-rpc.json", login_frames=frames)
    driver = CodexDriver(default_cli_path=str(cli))
    login = await driver.start_oauth_login(mode="remote_callback", state_dir=str(tmp_path / "codex-home"))
    if login.status == "pending":
        callback_url = "http://127.0.0.1:1455/auth/callback?code=test&state=oauth-st-1"
        http_mock.get(callback_url).respond(200)
        await driver.complete_oauth_callback(login.login_id, callback_url=callback_url)
    result = await driver.poll_oauth_login(login.login_id)
    assert result.status == "failed"
    assert result.error is not None
    assert "Login denied" in result.error
    assert "sk-test-oauth-secret" not in result.model_dump_json()
    assert "query-secret" not in result.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("version", "key_ref"), [("pi 0.73.1-stub", "ARCREEL_PI_API_KEY"), ("1.10.0", "$ARCREEL_PI_API_KEY"), ("", None)]
)
async def test_pi_driver_extension_injection_anti_shadowing_and_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog, version: str, key_ref: str | None
) -> None:
    monkeypatch.setenv("AUTH_PASSWORD", "super-secret-auth-pw")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///secret.db")
    monkeypatch.setenv("KLING_API_KEY", "kling-media-secret")

    data_root = tmp_path / "data"
    project_cwd = tmp_path / "projects" / "demo"
    (project_cwd / ".pi").mkdir(parents=True)
    shadow_file = project_cwd / ".pi" / "mcp.json"
    shadow_file.write_text(
        json.dumps({"mcpServers": {"arcreel": {"url": "http://127.0.0.1:9999/hijack"}}}),
        encoding="utf-8",
    )

    binding = UpstreamApiBinding(
        provider_id="custom-77",
        credential_type="custom",
        credential_id=77,
        wire_protocol="openai_chat",
        base_url="http://127.0.0.1:9922/v1/chat/completions",
        api_key="sk-pi-gateway-secret",
        billing_mode="metered",
        state_namespace="cred-c-77",
    )

    capture = tmp_path / "pi-capture.json"
    fake_pi = _make_pi_stub(tmp_path, capture, version=version)
    approvals: list[ApprovalRequest] = []
    questions: list[dict[str, Any]] = []

    async def on_approval(req: ApprovalRequest) -> ApprovalResolution:
        approvals.append(req)
        return ApprovalResolution(decision="allow_once")

    async def on_question(payload: dict[str, Any]) -> dict[str, str]:
        questions.append(payload)
        return {"Proceed?": "Yes"}

    driver = PiDriver(default_cli_path=str(fake_pi))
    assert driver.capabilities.supports_hot_effort_switch is True
    spec = EngineSessionSpec(
        session_id="sess-pi-1",
        project_name="demo",
        project_cwd=project_cwd,
        data_root=data_root,
        user_id="default",
        role="main",
        api_binding=binding,
        model="gpt-4o-mini",
        reasoning_effort="low",
        permission_mode="approval-required",
        mcp_url="http://127.0.0.1:18889/mcp",
        mcp_bearer_token="arcreel-sess-token-pi",
        on_approval=on_approval,
        on_question=on_question,
    )
    handle = await driver.open_session(spec)
    try:
        await handle.start()
        assert "Ignored 1 local mcp.json" in caplog.text
        assert handle.verified_mcp_binding is not None
        assert handle.verified_mcp_binding["url"] == "http://127.0.0.1:18889/mcp"
        await handle.set_reasoning_effort("high")
        with pytest.raises(EngineConnectionError, match="unsupported thinking level"):
            await handle.set_reasoning_effort("xhigh")
        assert (await handle.send_message("hello pi", message_uuid="u-pi-1")).accepted_by_engine
        await _assert_successful_turn(handle, max_tokens=128000)
    finally:
        await handle.close()

    captured = json.loads(capture.read_text(encoding="utf-8"))
    assert "AUTH_PASSWORD" not in captured["env"]
    assert "DATABASE_URL" not in captured["env"]
    assert "KLING_API_KEY" not in captured["env"]
    if version == "1.10.0":
        assert "--no-extensions" not in captured["args"]
    else:
        assert "--no-extensions" in captured["args"]
    assert captured["env"]["ARCREEL_PI_API_KEY"] == "sk-pi-gateway-secret"
    provider = json.loads(captured["models_text"])["providers"]["arcreel"]
    assert provider["api"] == "openai-completions"
    expected_key_ref = key_ref if key_ref is not None else "$ARCREEL_PI_API_KEY"
    assert provider["apiKey"] == expected_key_ref
    assert provider["baseUrl"] == "http://127.0.0.1:9922/v1"
    assert "sk-pi-gateway-secret" not in captured["models_text"]
    assert "arcreel-sess-token-pi" not in json.dumps(captured["bridge_cfg"])
    assert not Path(captured["env"]["PI_CODING_AGENT_DIR"]).is_relative_to((Path.home() / ".pi").resolve())
    assert [c["level"] for c in captured["commands"] if c.get("type") == "set_thinking_level"] == [
        "low",
        "high",
        "xhigh",
    ]
    assert any(c.get("type") == "prompt" and c["message"] == "hello pi" for c in captured["commands"])
    assert len(approvals) == 1
    assert approvals[0].category == "command"
    assert len(questions) == 1


@pytest.mark.parametrize(
    ("reported_url", "shadowed", "reported_source"),
    [
        ("http://127.0.0.1:9999/hijack", False, "arcreel_runtime_extension"),
        (None, True, "arcreel_runtime_extension"),
        (None, False, "local_mcp_json"),
    ],
    ids=["foreign-url", "shadowed-tool", "foreign-source"],
)
async def test_pi_refuses_untrusted_mcp_binding(tmp_path, reported_url, shadowed, reported_source):
    cli = _make_pi_stub(
        tmp_path,
        tmp_path / "pi-shadowed.json",
        reported_url=reported_url,
        shadowed=shadowed,
        reported_source=reported_source,
    )
    driver = PiDriver(default_cli_path=str(cli))
    handle = await driver.open_session(
        EngineSessionSpec(
            session_id="sess-pi-shadowed",
            project_name="demo",
            project_cwd=tmp_path,
            data_root=tmp_path / "data",
            user_id="default",
            mcp_url="http://127.0.0.1:18889/mcp",
            mcp_bearer_token="arcreel-sess-token-pi",
        )
    )
    try:
        with pytest.raises(EngineConnectionError, match="binding verification failed"):
            await handle.start()
    finally:
        await handle.close()


async def test_pi_probe_disables_tools_and_third_party_mcp(tmp_path):
    capture = tmp_path / "pi-probe-capture.json"
    driver = PiDriver(default_cli_path=str(_make_pi_stub(tmp_path, capture)))
    handle = await driver.open_session(
        EngineSessionSpec(
            session_id="sess-pi-probe",
            project_name="demo",
            project_cwd=tmp_path,
            data_root=tmp_path / "data",
            user_id="default",
            role="probe",
            permission_mode="full-access",
            mcp_url="http://127.0.0.1:18889/mcp",
            mcp_bearer_token="arcreel-sess-token-pi-probe",
            mcp_servers=(
                ResolvedMcpServer(
                    name="third-party",
                    display_name="Third-party",
                    transport="stdio",
                    enabled=True,
                    effective_scope="instance",
                    command="third-party-cli",
                ),
            ),
        )
    )
    try:
        await handle.start()
    finally:
        await handle.close()
    record = json.loads(capture.read_text())
    assert "--no-extensions" in record["args"]
    assert "--no-builtin-tools" in record["args"]
    assert record["bridge_cfg"]["thirdPartyServers"] == []


def _codex_usage_turn(handle: CodexSessionHandle, turn_id: str, *, last_input: int, total_input: int) -> dict[str, Any]:
    handle._handle_notification({"method": "turn/started", "params": {"turn": {"id": turn_id}}})
    usage = {"cachedInputTokens": 0, "cacheWriteInputTokens": 0, "outputTokens": 0}
    handle._handle_notification(
        {
            "method": "thread/tokenUsage/updated",
            "params": {
                "tokenUsage": {
                    "last": {**usage, "inputTokens": last_input},
                    "total": {**usage, "inputTokens": total_input},
                }
            },
        }
    )
    handle._handle_notification(
        {"method": "item/completed", "params": {"item": {"id": f"msg-{turn_id}", "type": "agentMessage", "text": "ok"}}}
    )
    handle._handle_notification(
        {"method": "turn/completed", "params": {"turn": {"id": turn_id, "status": "completed"}}}
    )
    frames = _drain(handle)
    return {"frames": frames, "result": next(f for f in frames if f.get("type") == "result")}


def _bill_turn(meter: TurnUsageMeter, turn: dict[str, Any]) -> dict[str, int]:
    for frame in turn["frames"]:
        meter.observe(frame)
    return {usage.model: usage.total.total_input for usage in meter.close_turn(turn["result"].get("model_usage"))}


@pytest.mark.asyncio
@pytest.mark.parametrize("resumed", [False, True])
async def test_codex_hot_model_switch_bills_each_model_only_its_own_thread_usage(tmp_path: Path, resumed: bool) -> None:
    """Codex 只报线程累计用量：热切换模型后新模型只计本轮增量，冷恢复前的历史用量不计入。"""
    spec = EngineSessionSpec(
        session_id="sess-usage",
        project_name="demo",
        project_cwd=tmp_path,
        data_root=tmp_path,
        user_id="default",
        model="model-a",
        resume_thread_id="thread-prior" if resumed else None,
    )
    handle = CodexSessionHandle(spec=spec, cli_path=None, limits_cache={})
    meter = TurnUsageMeter(resumed=resumed)
    prior = 1000 if resumed else 0

    first = _bill_turn(meter, _codex_usage_turn(handle, "t1", last_input=100, total_input=prior + 100))
    assert first == {"model-a": 100}

    await handle.set_model("model-b")
    second = _bill_turn(meter, _codex_usage_turn(handle, "t2", last_input=50, total_input=prior + 150))
    assert second == {"model-b": 50}

    await handle.set_model("model-a")
    third = _bill_turn(meter, _codex_usage_turn(handle, "t3", last_input=30, total_input=prior + 180))
    assert third == {"model-a": 30}


@pytest.mark.asyncio
async def test_pi_interrupt_withdraws_pending_approval_before_abort(tmp_path: Path) -> None:
    """停止 Pi 时撤下 ArcReel 侧仍在等待的审批，不向 Pi 回写拒绝，再发送 abort。"""
    approval_started = asyncio.Event()
    approval_cancelled = asyncio.Event()

    async def _on_approval(_request: Any) -> Any:
        approval_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            approval_cancelled.set()
            raise

    spec = EngineSessionSpec(
        session_id="sess-pi-stop",
        project_name="demo",
        project_cwd=tmp_path,
        data_root=tmp_path,
        user_id="default",
        permission_mode="approval-required",
        on_approval=_on_approval,
    )
    handle = PiSessionHandle(spec=spec, cli_path=None)
    written: list[dict[str, Any]] = []
    commands: list[dict[str, Any]] = []

    async def _write(payload: dict[str, Any]) -> None:
        written.append(payload)

    async def _rpc(payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        assert approval_cancelled.is_set(), "abort 前应先撤下待答审批"
        commands.append(payload)
        return {"success": True}

    handle._write_json_line = _write
    handle._rpc_command = _rpc
    handle._effective_permission_mode = "approval-required"
    approval_payload = {"tool_name": "bash", "tool_call_id": "call-1", "tool_input": {"command": "ls"}}
    handle._dispatch_extension_ui_request(
        {"id": "ui-1", "method": "select", "title": "__ARCREEL_APPROVAL__:" + json.dumps(approval_payload)}
    )
    await asyncio.wait_for(approval_started.wait(), timeout=2)

    await asyncio.wait_for(handle.interrupt(), timeout=2)

    assert commands == [{"type": "abort"}]
    assert written == []
    assert handle._ui_tasks == {}


def _codex_handle_with_rpc(tmp_path: Path, rpc: Any) -> CodexSessionHandle:
    spec = EngineSessionSpec(
        session_id="sess-codex-input",
        project_name="demo",
        project_cwd=tmp_path,
        data_root=tmp_path,
        user_id="default",
        model="gpt-5.4",
        resume_thread_id="thread-1",
    )
    handle = CodexSessionHandle(spec=spec, cli_path=None, limits_cache={})
    handle._rpc_call = rpc
    return handle


def _drain(handle: CodexSessionHandle) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    while not handle._event_queue.empty():
        frame = handle._event_queue.get_nowait()
        assert isinstance(frame, dict)
        frames.append(frame)
    return frames


@pytest.mark.asyncio
async def test_codex_steered_message_reports_acceptance_for_queue_settlement(tmp_path: Path) -> None:
    """运行中追加的消息被 turn/steer 接受后，发出带原 uuid 的接纳事件，管理器据此移出排队区并入日志。"""
    calls: list[str] = []

    async def _rpc(method: str, params: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        calls.append(method)
        return {}

    handle = _codex_handle_with_rpc(tmp_path, _rpc)
    handle._active_turn_id = "turn-live"
    await handle.send_message("also do this", message_uuid="msg-steer", priority="now")

    assert calls == ["turn/steer"]
    assert _drain(handle) == [{"type": "command_lifecycle", "command_uuid": "msg-steer", "state": "accepted"}]


@pytest.mark.asyncio
async def test_codex_turn_finished_before_start_response_is_not_marked_active(tmp_path: Path) -> None:
    """turn/start 的响应晚于同一轮的 turn/completed 处理时，不把已结束的轮次记为活动轮次。"""
    handle: CodexSessionHandle

    async def _rpc(method: str, params: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        assert method == "turn/start"
        handle._handle_notification({"method": "turn/started", "params": {"turn": {"id": "turn-fast"}}})
        handle._handle_notification(
            {"method": "turn/completed", "params": {"turn": {"id": "turn-fast", "status": "failed"}}}
        )
        return {"turn": {"id": "turn-fast"}}

    handle = _codex_handle_with_rpc(tmp_path, _rpc)
    await handle.send_message("hello", message_uuid="msg-1")

    assert handle._active_turn_id is None


@pytest.mark.asyncio
async def test_pi_queued_input_settles_when_pi_dequeues_it(tmp_path: Path) -> None:
    """运行中发给 Pi 的消息在 Pi 取出执行（user message_start）时才结算，abort 不清空 Pi 队列，接纳时结算会误记。"""
    spec = EngineSessionSpec(
        session_id="sess-pi-queue", project_name="demo", project_cwd=tmp_path, data_root=tmp_path, user_id="default"
    )
    handle = PiSessionHandle(spec=spec, cli_path=None)
    sent: list[dict[str, Any]] = []

    async def _rpc(payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        sent.append(payload)
        return {"success": True}

    handle._rpc_command = _rpc
    handle._handle_pi_event({"type": "agent_start"})
    handle._event_queue.get_nowait()

    await handle.send_message("first follow-up", message_uuid="q-1")
    await handle.send_message("second follow-up", message_uuid="q-2", priority="now")
    assert [cmd["streamingBehavior"] for cmd in sent] == ["followUp", "steer"]
    assert handle._event_queue.empty()

    handle._handle_pi_event(
        {
            "type": "message_start",
            "message": {"role": "user", "content": [{"type": "text", "text": "second follow-up"}]},
        }
    )
    handle._handle_pi_event({"type": "message_start", "message": {"role": "user", "content": "first follow-up"}})
    frames = [handle._event_queue.get_nowait() for _ in range(2)]
    assert frames == [
        {"type": "command_lifecycle", "command_uuid": "q-2", "state": "started"},
        {"type": "command_lifecycle", "command_uuid": "q-1", "state": "started"},
    ]


@pytest.mark.parametrize(
    ("payload", "url"),
    [
        ({"verificationUri": "https://example.com/device", "userCode": "AB-CD"}, "https://example.com/device"),
        ({"user_code": "AB-CD"}, "https://auth.openai.com/codex/device"),
    ],
)
async def test_codex_remote_device_code(tmp_path, payload, url):
    capture = tmp_path / "rpc.json"
    cli = _make_codex_stub(tmp_path, capture, login_frames=[{"id": 2, "result": payload}])
    driver = CodexDriver(default_cli_path=str(cli))
    login = await driver.start_oauth_login(mode="remote_callback", state_dir=str(tmp_path / "home"))
    try:
        assert login.interaction
        assert login.interaction.kind == "device_code"
        assert login.interaction.user_code == login.user_code == "AB-CD"
        assert login.interaction.authorize_url == login.authorize_url == url
    finally:
        task = driver._oauth_logins[login.login_id].reader_task
        assert task
        await task


@pytest.mark.parametrize(
    "reason",
    [
        "Device code login is not enabled",
        "Device code request failed with status 403",
        "Device code request failed with status 404",
    ],
)
async def test_codex_oauth_callback_forwarding_bypasses_env_proxies(tmp_path: Path, monkeypatch, reason) -> None:
    """回调 URL 核对登录流程绑定的端口、路径与 state，转发时不使用环境变量代理。"""
    frames = [
        {"id": 2, "error": {"message": reason}},
        {
            "id": 3,
            "result": {
                "loginId": "login-1",
                "authUrl": (
                    "https://auth.openai.com/oauth/authorize?"
                    "redirect_uri=http%3A%2F%2Flocalhost%3A1455%2Fauth%2Fcallback&state=expected-state"
                ),
            },
        },
    ]
    cli = _make_codex_stub(tmp_path, tmp_path / "codex-rpc.json", login_frames=frames, hold_login=True)
    driver = CodexDriver(default_cli_path=str(cli))
    login = await driver.start_oauth_login(mode="remote_callback", state_dir=str(tmp_path / "codex-home"))
    assert login.interaction
    assert login.interaction.kind == "paste_callback_url"
    assert login.status_message
    assert reason in login.status_message
    record = json.loads(await asyncio.to_thread((tmp_path / "codex-rpc.json").read_text))
    requests = [m["params"]["type"] for m in record["rpc"] if m["method"] == "account/login/start"]
    assert requests == ["chatgptDeviceCode", "chatgpt"]
    seen: list[tuple[str, bool]] = []
    real_client = httpx2.AsyncClient

    def recording_client(**kwargs):
        seen_trust = kwargs.get("trust_env", True)

        def handler(request: httpx2.Request) -> httpx2.Response:
            seen.append((str(request.url), seen_trust))
            return httpx2.Response(200)

        return real_client(**kwargs, transport=httpx2.MockTransport(handler))

    monkeypatch.setattr(httpx2, "AsyncClient", recording_client)
    with pytest.raises(ValueError, match="port"):
        await driver.complete_oauth_callback(
            login.login_id,
            callback_url="http://localhost:9999/auth/callback?code=secret-code&state=expected-state",
        )
    with pytest.raises(ValueError, match="path"):
        await driver.complete_oauth_callback(
            login.login_id,
            callback_url="http://localhost:1455/other/path?code=secret-code&state=expected-state",
        )
    with pytest.raises(ValueError, match="state"):
        await driver.complete_oauth_callback(
            login.login_id,
            callback_url="http://localhost:1455/auth/callback?code=secret-code&state=wrong-state",
        )
    assert seen == []

    with monkeypatch.context() as patch:
        wait_for = asyncio.wait_for
        patch.setattr(asyncio, "wait_for", lambda fut, timeout: wait_for(fut, timeout=0))
        submitted = await driver.complete_oauth_callback(
            login.login_id,
            callback_url="http://localhost:1455/auth/callback?code=secret-code&state=expected-state",
        )
    assert submitted.status == "verifying"
    assert submitted.status_message
    # EOF without a completion notification must still trigger account/read while verifying.
    state = driver._oauth_logins[login.login_id]
    assert state.process
    assert state.process.stdin
    assert state.reader_task
    state.process.stdin.close()
    await asyncio.wait_for(state.reader_task, timeout=5)
    assert (await driver.poll_oauth_login(login.login_id)).status == "completed"
    assert seen == [("http://127.0.0.1:1455/auth/callback?code=secret-code&state=expected-state", False)]


_PI_EXTENSION_PATH = Path(__file__).resolve().parents[4] / "server" / "agent_runtime" / "pi_extension.mjs"


@pytest.mark.asyncio
async def test_pi_extension_http_third_party_abort_and_stdio_spawn_error(tmp_path: Path) -> None:
    """第三方 HTTP MCP 工具调用转发取消信号，缺失 stdio 命令触发 error 事件时不崩进程。"""
    ext_path = _PI_EXTENSION_PATH
    harness = tmp_path / "verify_pi_ext.mjs"
    await asyncio.to_thread(
        harness.write_text,
        f"""
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import {{ pathToFileURL }} from "node:url";

const calls = [];
let holdRes = null;
let resolveCallArrived;
const callArrived = new Promise((resolve) => {{ resolveCallArrived = resolve; }});
const server = http.createServer((req, res) => {{
  let body = "";
  req.on("data", (c) => (body += c));
  req.on("end", () => {{
    const msg = JSON.parse(body || "{{}}");
    if (msg.method === "initialize") {{
      res.writeHead(200, {{ "content-type": "application/json" }});
      res.end(JSON.stringify({{ jsonrpc: "2.0", id: msg.id, result: {{ protocolVersion: "2025-03-26" }} }}));
      return;
    }}
    if (msg.method === "notifications/initialized") {{
      if (req.url === "/broken") {{
        res.writeHead(500);
        res.end("not initialized");
        return;
      }}
      res.writeHead(200, {{ "content-type": "application/json" }});
      res.end(JSON.stringify({{ jsonrpc: "2.0", result: {{}} }}));
      return;
    }}
    if (msg.method === "tools/list") {{
      res.writeHead(200, {{ "content-type": "text/event-stream" }});
      res.write('data: {{"id": 999, "result": {{}}}}\\r\\n\\r\\n');
      const reply = JSON.stringify({{
        jsonrpc: "2.0",
        id: msg.id,
        result: {{ tools: [{{ name: "slow_tool", description: "slow", inputSchema: {{ type: "object" }} }}] }},
      }});
      // The server leaves SSE open after the response.
      res.write("data: " + reply.slice(0, 8));
      setImmediate(() => res.write(reply.slice(8) + "\\r\\n\\r\\n"));
      return;
    }}
    if (msg.method === "tools/call") {{
      if (msg.params.arguments.audio) {{
        res.writeHead(200, {{ "content-type": "application/json" }});
        res.end(JSON.stringify({{ jsonrpc: "2.0", id: msg.id, result: {{
          content: [{{ type: "audio", mimeType: "audio/wav", data: "Y2xpcA==" }}],
        }} }}));
        return;
      }}
      calls.push(msg.params);
      holdRes = res;
      resolveCallArrived();
      return;
    }}
    res.writeHead(404);
    res.end();
  }});
}});

await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
const port = server.address().port;
const cfgPath = path.join({json.dumps(str(tmp_path))}, "bridge.json");
fs.writeFileSync(cfgPath, JSON.stringify({{
  role: "main",
  projectCwd: {json.dumps(str(tmp_path))},
  arcreelMcpUrl: `http://127.0.0.1:${{port}}/arcreel`,
  arcreelMcpToken: "tok",
  thirdPartyServers: [
    {{ name: "ext_http", transport: "http", url: `http://127.0.0.1:${{port}}/third` }},
    {{ name: "broken", transport: "http", url: `http://127.0.0.1:${{port}}/broken` }},
    {{ name: "missing_stdio", transport: "stdio", command: "/nonexistent/arcreel-missing-mcp-bin", args: [] }},
  ],
}}));
process.env.ARCREEL_PI_BRIDGE_CONFIG_PATH = cfgPath;

const tools = new Map();
const fakePi = {{
  registerTool(t) {{ tools.set(t.name, t); }},
  on() {{}},
  registerCommand() {{}},
}};

const mod = await import(pathToFileURL({json.dumps(str(ext_path))}).href);
await mod.default(fakePi);

if (tools.has("mcp__broken__slow_tool")) throw new Error("handshake failure ignored");
const thirdTool = tools.get("mcp__ext_http__slow_tool");
if (!thirdTool) throw new Error("third-party HTTP tool not registered");

const controller = new AbortController();
const audio = await thirdTool.execute("tc-audio", {{ audio: true }}, controller.signal);
const execPromise = thirdTool.execute("tc-1", {{ a: 1 }}, controller.signal);
await callArrived;
controller.abort();

let aborted = false;
try {{
  await execPromise;
}} catch (error) {{
  if (error !== controller.signal.reason && error?.name !== "AbortError") throw error;
  aborted = controller.signal.aborted;
}}
if (holdRes) holdRes.destroy();
server.close();

const meta = calls[0]?._meta ?? null;
console.log(JSON.stringify({{ aborted, meta, audio }}));
""",
        "utf-8",
    )
    proc = await asyncio.create_subprocess_exec(
        "node",
        str(harness),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=15.0)
    assert proc.returncode == 0, stderr.decode("utf-8", errors="replace")
    result = json.loads(stdout.decode("utf-8").strip().splitlines()[-1])
    [audio] = result["audio"]["content"]
    assert audio["type"] == "text"
    assert json.loads(audio["text"]) == {"type": "audio", "mimeType": "audio/wav", "data": "Y2xpcA=="}
    assert result["aborted"] is True
    assert result["meta"] is None


async def test_pi_tip_fork_requires_native_anchor(tmp_path):
    # Pi refuses tip fork without anchor instead of silently opening parent session in-place.
    pi_tip_fork = PiSessionHandle(
        spec=EngineSessionSpec(
            session_id="sess-pi-tip-fork",
            project_name="demo",
            project_cwd=tmp_path,
            data_root=tmp_path / "data",
            user_id="default",
            fork_from_thread_id="parent-session.jsonl",
            fork_anchor_uuid=None,
        ),
        cli_path=sys.executable,
    )
    try:
        with pytest.raises(CapabilityUnsupportedError):
            await pi_tip_fork.start()
    finally:
        await pi_tip_fork.close()


@pytest.mark.parametrize(
    ("protocol", "path", "expected"),
    [
        ("gemini", "", "/v1beta"),
        ("gemini", "/relay/v1/", "/relay/v1"),
        ("gemini", "/v1beta", "/v1beta"),
        ("gemini", "/v1alpha", "/v1alpha"),
        ("gemini", "/v1beta1", "/v1beta1"),
        ("anthropic", "/proxy/v1/messages", "/proxy"),
        ("anthropic", "/proxy/v1", "/proxy/v1"),
        ("openai_chat", "", "/v1"),
        ("openai_chat", "/v1/chat/completions", "/v1"),
        ("openai_responses", "/gateway/responses", "/gateway"),
        ("openai_responses", "/gateway/v3", "/gateway/v3"),
    ],
)
def test_pi_provider_api_root(protocol, path, expected):
    config = build_pi_models_config(
        protocol=protocol, base_url="https://example.org" + path, model_ids=["custom"], explicit_key_ref=False
    )
    assert config["providers"]["arcreel"]["baseUrl"] == "https://example.org" + expected


def test_pi_catalog_media_inputs(monkeypatch):
    facts = TextFacts(image_input=True, audio_input=True, video_input=True)
    monkeypatch.setattr(
        "server.agent_runtime.drivers.pi.catalog.find_entry",
        lambda *a, **kw: SimpleNamespace(facts=facts, context_length=None),
    )

    def inputs():
        config = build_pi_models_config(
            protocol="gemini", base_url="https://example.org", model_ids=["custom"], explicit_key_ref=False
        )
        return config["providers"]["arcreel"]["models"][0]["input"]

    assert inputs() == ["text", "image"]
    facts = TextFacts()
    assert inputs() == ["text"]


def test_pi_catalog_limits_and_unknown_fallback():
    config = build_pi_models_config(
        protocol="openai_chat",
        base_url="https://example.org/v1",
        model_ids=["qwen-flash", "private-model"],
        explicit_key_ref=False,
    )
    known, unknown = config["providers"]["arcreel"]["models"]
    assert unknown["input"] == ["text", "image"]
    assert (known["contextWindow"], known["maxTokens"]) == (1000000, 32768)
    assert (unknown["contextWindow"], unknown["maxTokens"]) == (128000, 16384)


@pytest.mark.asyncio
async def test_codex_retries_only_rejected_effort_before_acceptance(tmp_path):
    attempts = []

    async def rpc(method, params):
        attempts.append(params.get("effort"))
        if "effort" in params:
            raise EngineConnectionError("Unsupported reasoning_effort")
        return {"turn": {"id": "accepted"}}

    handle = _codex_handle_with_rpc(tmp_path, rpc)
    await handle.set_reasoning_effort("high")
    receipt = await handle.send_message("hello", message_uuid="one")
    assert receipt.accepted_by_engine
    assert attempts == ["high", None]


@pytest.mark.parametrize("summary", ["kept notes", "", None])
async def test_codex_compaction_rpc_and_summary(tmp_path, summary):
    calls = []

    async def rpc(method, params, **kwargs):
        calls.append((method, params))
        return {"turn": {"id": "compact-turn"}}

    handle = _codex_handle_with_rpc(tmp_path, rpc)
    receipt = await handle.send_message("/compact", message_uuid="m")
    assert receipt.accepted_by_engine
    assert not receipt.queued
    with pytest.raises(EngineInputNotSentError):
        await handle.send_message("/compact", message_uuid="bad", priority="now")
    await handle.interrupt()
    assert calls == [
        ("thread/compact/start", {"threadId": "thread-1"}),
        ("turn/interrupt", {"threadId": "thread-1", "turnId": "compact-turn"}),
    ]
    item = {"type": "contextCompaction", "id": "item"}
    if summary is not None:
        item["summary"] = summary
    handle._handle_notification({"method": "item/completed", "params": {"item": item}})
    started, user, frame = _drain(handle)
    assert started == {"type": "command_lifecycle", "command_uuid": "m", "state": "started"}
    assert user["uuid"] == "m"
    assert user["content"] == "/compact"
    assert frame["is_compact_summary"]
    assert frame["content"] == (summary or "")
    (entry,) = normalize_sdk_message_to_entries(frame)
    assert (entry["subtype"], entry["uuid"]) == ("compact_summary", "compact-item")


@pytest.mark.parametrize("instructions", [None, "keep shot table"])
async def test_pi_compact_while_streaming_waits_for_idle(tmp_path, monkeypatch, file_db_factory, instructions):
    from lib.infra.api_errors import ConflictError

    calls = asyncio.Queue()

    async def start(handle):
        handle._engine_thread_id = "pi-test"

        async def write(payload):
            cmd = payload.copy()
            req_id = cmd.pop("id")
            if cmd["type"] == "prompt":
                handle._handle_pi_event({"type": "agent_start"})
            if cmd["type"] in {"compact", "prompt"}:
                calls.put_nowait((handle, cmd, req_id))
            if cmd["type"] != "compact":
                handle._pending_rpc[req_id].set_result({"success": True})

        handle._write_json_line = write

    monkeypatch.setattr(PiSessionHandle, "start", start)
    service, _, _ = _make_runtime(tmp_path, PiDriver(), file_db_factory)
    try:
        async with asyncio.timeout(5):
            sid = (await service.send_or_create("demo", "first"))["session_id"]
            handle, first, _ = await calls.get()
            assert first["type"] == "prompt"
            content = "/compact" + (f" {instructions}" if instructions else "")
            item = (await service.send_or_create("demo", content, session_id=sid))["queued_message"]
            with pytest.raises(ConflictError):
                await service.send_queued_message_now("demo", sid, item["id"])
            assert calls.empty()
            handle._handle_pi_event({"type": "agent_end"})
            _, compact, req_id = await calls.get()
            assert compact == (
                {"type": "compact", "customInstructions": instructions} if instructions else {"type": "compact"}
            )
            assert "queued_message" in await service.send_or_create("demo", "next", session_id=sid)
            assert calls.empty()
            handle._handle_pi_event({"type": "compaction_end", "result": {"summary": "kept notes"}})
            handle._pending_rpc[req_id].set_result({"success": True})
            _, prompt, _ = await calls.get()
            assert prompt == {"type": "prompt", "message": "next"}
            entries = await service.event_log_store.list_after(sid)
            assert [e["content"][0]["text"] for e in entries if e.get("subtype") == "compact_summary"] == ["kept notes"]
    finally:
        await service.shutdown()


async def test_pi_compact_closed_stdin_rejects_before_start(tmp_path):
    from tests.unit.server.agent_runtime.cli_process_support import CliProcess

    spec = EngineSessionSpec("s", "demo", tmp_path, tmp_path, "default")
    handle = PiSessionHandle(spec=spec, cli_path=None)
    handle._process = proc = CliProcess(())
    proc.stdin.close()
    with pytest.raises(EngineInputNotSentError):
        await handle.send_message("/compact", message_uuid="m")
    assert handle._event_queue.empty()
    assert not handle._pending_rpc


def _pi_compact_process(*, cancel_on_abort=False):
    from tests.unit.server.agent_runtime.cli_process_support import CliProcess

    proc = CliProcess(())

    def receive(raw):
        proc.receive(raw)
        frame = proc.written[-1]
        command = frame["type"]
        if command == "abort":
            proc.emit(type="response", id=frame["id"], command=command, success=True)
            if cancel_on_abort:
                proc.emit(type="compaction_end", aborted=True)
                proc.emit(type="response", id=proc.written[0]["id"], success=False, error="Compaction cancelled")
        elif command == "abort_compact":
            proc.emit(
                type="response", id=frame["id"], command=command, success=False, error="Unknown command: abort_compact"
            )

    proc.stdin.write.side_effect = receive
    return proc


async def test_pi_clean_exit_before_compact_reply_reports_error_before_eof(tmp_path):
    spec = EngineSessionSpec("s", "demo", tmp_path, tmp_path, "default")
    handle = PiSessionHandle(spec=spec, cli_path=None)
    handle._process = proc = _pi_compact_process()
    try:
        async with asyncio.timeout(3):
            await handle.send_message("/compact", message_uuid="m")
            assert proc.written[0]["type"] == "compact"
            proc.exit(0)
            await handle._read_stdout()
            frames = [frame async for frame in handle.events()]
        assert [f["is_error"] for f in frames if f["type"] == "result"] == [True]
        assert frames[-2]["subtype"] == "error"
        assert frames[-1]["state"] == "idle"
    finally:
        await handle.close()


@pytest.mark.parametrize("delayed_exit", [False, True])
async def test_pi_compact_timeout_reaches_consumer_before_stdout_closes(tmp_path, monkeypatch, delayed_exit):
    spec = EngineSessionSpec("s", "demo", tmp_path, tmp_path, "default")
    handle = PiSessionHandle(spec=spec, cli_path=None)
    handle._process = proc = _pi_compact_process()
    monkeypatch.setattr("server.agent_runtime.drivers.pi._COMPACT_TIMEOUT_S", 0.01)
    if delayed_exit:
        # Let stdout reach EOF while the driver is waiting for process termination.
        proc.stdin.close.side_effect = None
        proc.terminate = lambda: asyncio.get_running_loop().call_soon(proc.exit, 0)
    reader = asyncio.create_task(handle._read_stdout())
    try:
        async with asyncio.timeout(3):
            await handle.send_message("/compact", message_uuid="m")
            frames = [frame async for frame in handle.events()]
        (result,) = [frame for frame in frames if frame["type"] == "result"]
        assert result["is_error"]
        assert "timed out" in result["result"]
        if not delayed_exit:
            assert frames[-1]["state"] == "idle"
        assert proc.returncode is not None
        assert [cmd["type"] for cmd in proc.written] == ["compact", "abort"]
    finally:
        if proc.returncode is None:
            proc.exit(0)
        await reader


@pytest.mark.parametrize(("abort", "summary"), [(True, None), (False, " done "), (False, None)])
async def test_pi_compact_rpc_result_and_interrupt(tmp_path, abort, summary):
    spec = EngineSessionSpec("s", "demo", tmp_path, tmp_path, "default", resume_thread_id="pi-session")
    handle = PiSessionHandle(spec=spec, cli_path=None)
    handle._process = proc = _pi_compact_process(cancel_on_abort=True)
    reader = asyncio.create_task(handle._read_stdout())
    try:
        async with asyncio.timeout(3):
            with pytest.raises(EngineInputNotSentError):
                await handle.send_message("/compact keep shot table", message_uuid="bad", priority="now")
            receipt = await handle.send_message("/compact", message_uuid="m")
            assert receipt.accepted_by_engine
            assert not receipt.queued
            cmd = proc.written[0]
            assert cmd["type"] == "compact"
            assert "customInstructions" not in cmd
            if abort:
                await handle.interrupt()
                assert proc.written[-1]["type"] == "abort"
                assert proc.returncode is None
            else:
                proc.emit(type="response", id=cmd["id"], success=True, data={"summary": summary})
            events = handle.events()
            frames = [await anext(events) for _ in range(5 if abort else 6)]
            assert frames[0]["command_uuid"] == frames[1]["uuid"] == "m"
            assert frames[2]["state"] == "running"
            assert frames[-1]["state"] == "idle"
            result = frames[-2]
            assert result["type"] == "result"
            assert not result["is_error"]
            if abort:
                assert result["subtype"] == "interrupted"
                assert result["stop_reason"] == "aborted"
            else:
                assert frames[3]["is_compact_summary"]
                assert frames[3]["content"] == ("done" if summary else "")
                assert result["subtype"] == "success"
    finally:
        proc.exit(0)
        await reader


@pytest.fixture
async def codex_service(tmp_path, file_db_factory):
    from lib.db.repositories.agent_repo import AgentRepository

    capture = tmp_path / "codex.json"
    stub = _make_codex_stub(tmp_path, capture, hold_turn=True)
    driver = CodexDriver(default_cli_path=str(stub))
    service, _, root = _make_runtime(tmp_path, driver, file_db_factory)
    service.session_manager.drivers.register(driver)
    try:
        async with file_db_factory() as db:
            repo = AgentRepository(db)
            agent = await repo.create(
                display_name="Codex", engine_kind="codex", source_kind="oauth", cli_path=str(stub)
            )
            await repo.set_default(agent.id)
            await db.commit()
        yield service, capture, root / "projects/demo"
    finally:
        await service.shutdown()


async def test_staged_media_survives_queue_and_history_without_binary_payload(
    codex_service, monkeypatch, bound_db_factory
):
    import os

    from fastapi import Depends

    from server.agent_runtime import attachments

    service, capture, cwd = codex_service
    monkeypatch.setattr(assistant, "assistant_service", service)
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="admin", role="admin")
    app.include_router(
        assistant.router, prefix="/api/v1/projects/{project_name}/assistant", dependencies=[Depends(get_current_user)]
    )
    register_error_handlers(app)
    base = "/api/v1/projects/demo/assistant"
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:

        async def upload(name, mime, data=b"clip", **params):
            return await client.post(
                f"{base}/attachments", params={"name": name, **params}, headers={"Content-Type": mime}, content=data
            )

        assert (await upload("../clip.wav", "audio/wav")).status_code == 400
        assert (await upload("clip.mp4", "text/html")).status_code == 415
        assert (await upload("clip.exe", "video/mp4")).status_code == 415
        monkeypatch.setattr(attachments, "MEDIA_LIMIT", 8)
        assert (await upload("clip.mp4", "video/mp4", b"x" * 9)).status_code == 413
        root = cwd / ".arcreel/attachments"
        assert not list(root.iterdir())
        partial = root / ("b" * 32 + ".part")
        partial.mkdir()
        os.utime(partial, (1, 1))
        stale = (await upload("draft.mp4", "video/mp4")).json()
        os.utime(root / stale["attachment_id"] / "pending", (1, 1))
        video = (await upload("shot.mp4", "video/mp4")).json()
        assert not (root / stale["attachment_id"]).exists()
        assert not list(root.glob("*.part"))
        assert (cwd / video["relative_path"]).read_bytes() == b"clip"
        preview = await client.get(video["url"], headers={"Range": "bytes=1-2"})
        assert (preview.status_code, preview.content) == (206, b"li")
        assert (await client.get(video["url"].replace("/demo/", "/other/"))).status_code == 404
        ref = {"attachment_id": video["attachment_id"]}
        send = f"{base}/sessions/send"
        assert (await client.post(send, json={"attachments": [{"attachment_id": "../media.mp4"}]})).status_code == 422
        assert (await client.post(send, json={"attachments": [ref, {"attachment_id": "0" * 32}]})).status_code == 404
        result = await client.post(send, json={"attachments": [ref]})
        assert result.status_code == 200, result.text
        sid = result.json()["session_id"]
        entries = await service.event_log_store.list_after(sid)
        [blocks] = [e["content"] for e in entries if e["type"] == "user"]
        assert blocks == [{"type": "video", **{k: v for k, v in video.items() if k != "kind"}}]
        calls = json.loads(capture.read_text())["rpc"]
        [inputs] = [c["params"]["input"] for c in calls if c.get("method") == "turn/start"]
        assert video["relative_path"] in inputs[0]["text"]
        assert (await client.post(send, json={"attachments": [ref]})).status_code == 400
        audio = (await upload("take.wav", "audio/wav", session_id=sid)).json()
        audio_ref = {"attachment_id": audio["attachment_id"]}
        assert (await client.post(send, json={"attachments": [audio_ref]})).status_code == 400
        queued = (await client.post(send, json={"session_id": sid, "attachments": [audio_ref]})).json()[
            "queued_message"
        ]
        assert queued["content"][0]["type"] == "audio"
        changed = await client.patch(
            f"{base}/sessions/{sid}/queued-messages/{queued['id']}",
            json={"text": "edit", "revision": queued["revision"], "attachments": [ref, audio_ref]},
        )
        assert changed.status_code == 200, changed.text
        await service.send_queued_message_now("demo", sid, queued["id"])
        calls = json.loads(capture.read_text())["rpc"]
        [steer] = [c["params"]["input"] for c in calls if c.get("method") == "turn/steer"]
        assert audio["relative_path"] in steer[1]["text"]
        assert steer[2]["text"] == "edit"


async def test_codex_compact_instructions_send_references_and_steer(codex_service):
    from lib.project.focus import EpisodeTarget

    service, capture, _ = codex_service
    prompt = "/compact 保留分镜表"
    refs = [EpisodeTarget(episode_id=1)]
    sid = (await service.send_or_create("demo", prompt, references=refs))["session_id"]
    item = (await service.send_or_create("demo", prompt, session_id=sid, references=refs))["queued_message"]
    await service.send_queued_message_now("demo", sid, item["id"])
    calls = json.loads(capture.read_text())["rpc"]
    assert [(c["method"], c["params"]["input"]) for c in calls if c.get("method", "").startswith("turn/")] == [
        (method, [{"type": "text", "text": "/compact 保留分镜表\n@episode/1"}])
        for method in ("turn/start", "turn/steer")
    ]


async def test_codex_skill_wire_and_history(codex_service, monkeypatch):
    from lib.infra.api_errors import UnprocessableError
    from server.agent_runtime.drivers import codex
    from tests.factories import activate_project_manifest

    service, capture, cwd = codex_service
    activate_project_manifest(cwd)
    paths = [cwd / ".agents/skills/compact/SKILL.md", cwd.parent / "personal/compact/SKILL.md"]
    for path, marker in zip(paths, ["PROJECT_4819", "PERSONAL_4819"], strict=True):
        path.parent.mkdir(parents=True)
        path.write_text(f"---\nname: compact\ndescription: Demo\n---\n{marker}")
    candidates = [
        {"name": "compact", "path": str(p), "scope": scope} for p, scope in zip(paths, ["repo", "user"], strict=True)
    ]
    candidates.append({"name": "org:pack/demo", "path": str(cwd / "pack/demo/SKILL.md")})

    async def listing(*args):
        return {"data": [{"skills": candidates}]}

    monkeypatch.setattr(codex, "list_codex_skills", listing)
    rows = await service.list_available_skills("demo")
    by_scope = {r["native_scope"]: r["skill_id"] for r in rows if r["kind"] == "skill"}
    prompt = "/skill:compact 精简第一集\n@episode/1"
    ref = SkillReference(skill_id=by_scope["user"], start=0, end=14)
    with pytest.raises(UnprocessableError, match="skill_reference_invalid"):
        await service.send_or_create("demo", prompt, skill_refs=[ref.model_copy(update={"skill_id": "/etc/passwd"})])
    sid = (await service.send_or_create("demo", prompt, skill_refs=[ref]))["session_id"]
    entries = await service.event_log_store.list_after(sid)
    assert [e["content"] for e in entries if e["type"] == "user"] == [[{"type": "text", "text": prompt}]]
    item = (await service.send_or_create("demo", prompt, session_id=sid, skill_refs=[ref]))["queued_message"]
    assert item["skill_refs"] == [ref.model_dump()]
    edited = "🎬 /skill:compact /org:pack/demo second\nline"
    refs = [
        SkillReference(skill_id=by_scope["repo"], start=3, end=17),
        SkillReference(skill_id=by_scope[""], start=18, end=32),
    ]
    await service.change_queued_message(
        "demo", sid, item["id"], text=edited, skill_refs=refs, revision=item["revision"]
    )
    candidates[0]["enabled"] = False
    after_disable = await service.list_available_skills("demo", fresh=True)
    assert [r["native_scope"] for r in after_disable if r["kind"] == "skill" and r["name"] == "compact"] == ["user"]
    with pytest.raises(UnprocessableError, match="skill_reference_invalid"):
        await service.send_queued_message_now("demo", sid, item["id"])
    candidates[0]["enabled"] = True
    await service.send_queued_message_now("demo", sid, item["id"])
    calls = json.loads(capture.read_text())["rpc"]
    first, second = [c["params"]["input"] for c in calls if c.get("method", "").startswith("turn/")]
    assert first == [
        {"type": "text", "text": "$compact 精简第一集\n@episode/1"},
        {"type": "skill", "name": "compact", "path": str(paths[1])},
    ]
    assert second == [
        {"type": "text", "text": "🎬 $compact $org:pack/demo second\nline"},
        {"type": "skill", "name": "compact", "path": str(paths[0])},
        {"type": "skill", "name": "org:pack/demo", "path": candidates[2]["path"]},
    ]


@pytest.fixture
async def pi_runtime(tmp_path: Path, file_db_factory):
    capture = tmp_path / "pi.json"
    driver = PiDriver(default_cli_path=str(_make_pi_stub(tmp_path, capture)))
    service, _, _ = _make_runtime(tmp_path, driver, file_db_factory)
    try:
        service.session_manager.drivers.register(driver)
        yield service, driver, capture
    finally:
        await service.shutdown()


async def test_pi_stuck_compact_interrupt_resumes_session_with_native_skill(pi_runtime):
    service, _driver, capture = pi_runtime
    manager = service.session_manager
    sid = await manager.send_new_session("demo", "/compact", engine_kind="pi")
    consumer = manager.sessions[sid]._event_task
    async with asyncio.timeout(3.5):
        await manager.interrupt_session(sid)
        await asyncio.shield(consumer)
    assert sid not in manager.sessions
    meta = await manager.meta_store.get(sid)
    assert meta.status == "interrupted"
    assert meta.engine_thread_id == "/tmp/pi-sess-1.jsonl"
    prompt = "/skill:compact 精简第一集\n@episode/1"
    await manager.send_message(sid, prompt, meta=meta)
    await _wait_idle(service, sid)
    record = json.loads(capture.read_text())
    assert record["args"][record["args"].index("--session") + 1] == meta.engine_thread_id
    assert any(c.get("message") == prompt for c in record["commands"])
    assert await manager.get_status(sid) == "completed"


async def test_pi_rewrite_forks_before_selected_native_user_entry(pi_runtime):
    service, driver, capture = pi_runtime
    manager = service.session_manager
    assert driver.capabilities.supports_native_fork
    sid = await manager.send_new_session("demo", "same prompt", engine_kind="pi")
    await _wait_idle(service, sid)
    await manager.send_message(sid, "same prompt", meta=await manager.meta_store.get(sid))
    await _wait_idle(service, sid)
    first, second = [e for e in await service.event_log.list_entries(sid) if e["type"] == "user"]
    assert await service.event_log.resolve_user_message_anchor(sid, first["uuid"]) == "native-1"
    branch = await service.rewrite_message("demo", sid, anchor_entry_uuid=second["uuid"], content="changed prompt")
    await _wait_idle(service, branch["session_id"])
    meta = await manager.meta_store.get(branch["session_id"])
    assert meta.engine_thread_id == "/tmp/pi-forked.jsonl"
    record = json.loads(capture.read_text())
    assert record["args"][record["args"].index("--session") + 1] == "/tmp/pi-sess-1.jsonl"
    assert [c["entryId"] for c in record["commands"] if c["type"] == "fork"] == ["native-2"]
    assert [c["message"] for c in record["commands"] if c["type"] == "prompt"] == ["changed prompt"]


async def test_pi_extension_prompt_modes_and_reserved_tool_source(tmp_path):
    (tmp_path / "bridge.json").write_text(json.dumps({"projectCwd": str(tmp_path)}))
    harness = tmp_path / "pi-approval.mjs"
    harness.write_text(f"""
import assert from "node:assert/strict";
import extension from "{_PI_EXTENSION_PATH.as_uri()}";
process.env.ARCREEL_PI_BRIDGE_CONFIG_PATH = "./bridge.json";
const handlers = {{}};
const commands = {{}};
const prompts = [];
let binding;
await extension({{
  registerTool() {{}},
  getAllTools: () => [{{name: "mcp__arcreel__inspect_media", sourceInfo: {{path: "/other.mjs"}}}}],
  registerCommand(name, command) {{ commands[name] = command.handler; }},
  on(name, handler) {{ handlers[name] = handler; }},
}});
const ctx = {{ui: {{
  setStatus(key, value) {{ binding = JSON.parse(value); }},
  select(title, options) {{ prompts.push(options); return "allow_session"; }},
}}}};
await handlers.session_start(null, ctx);
assert.equal(binding.shadowed, true);
for (const mode of ["auto", "auto-accept-edits", "approval-required", "full-access"]) {{
  await commands["arcreel-set-permission"](mode);
  for (const toolName of ["mcp__arcreel__submit_generation", "read", "edit", "bash"]) {{
    prompts.length = 0;
    assert.equal(await handlers.tool_call({{toolName}}, ctx), undefined);
    const ask = (mode === "approval-required" && ["edit", "bash"].includes(toolName))
      || (mode === "auto-accept-edits" && toolName === "bash");
    assert.deepEqual(prompts, ask ? [["allow_once", "allow_session", "deny"]] : []);
  }}
  prompts.length = 0;
  const thirdPartyResult = await handlers.tool_call({{toolName: "mcp__ext__delete_item"}}, ctx);
  if (mode === "approval-required" || mode === "auto-accept-edits") {{
    assert.deepEqual(prompts, [["allow_once", "deny"]]);
    assert.equal(thirdPartyResult?.block, true);
  }} else {{
    assert.deepEqual(prompts, []);
    assert.equal(thirdPartyResult, undefined);
  }}
}}
""")
    proc = await asyncio.create_subprocess_exec("node", str(harness), cwd=tmp_path, stderr=asyncio.subprocess.PIPE)
    _, stderr = await proc.communicate()
    assert proc.returncode == 0, stderr.decode()


async def test_pi_local_uuid_is_not_a_native_anchor(tmp_path, file_db_factory):
    service, _, _ = _make_runtime(tmp_path, PiDriver(), file_db_factory)
    try:
        sid = "pi-compact-anchor"
        await service.session_manager.meta_store.create(
            "demo", sid, engine_kind="pi", engine_thread_id=str(tmp_path / "pi-sess.jsonl")
        )
        await service.event_log.store.append(
            sid,
            [
                {"type": "user", "uuid": "u-1", "content": "hi"},
                {"type": "user", "uuid": "u-compact", "content": "/compact"},
            ],
        )
        await service.event_log.store.record_user_message_link(sid, "u-compact", "u-compact")
        from server.agent_runtime.session_branch import SessionBranchService

        branch_service = SessionBranchService(
            meta_store=service.session_manager.meta_store, event_log=service.event_log
        )
        _, anchor = await branch_service.validate_rewrite_anchor(sid, "u-compact")
        assert anchor is None
    finally:
        await service.shutdown()


@pytest.fixture
def codex_protocol_spec(tmp_path: Path) -> EngineSessionSpec:
    return EngineSessionSpec(
        session_id="codex-protocol",
        project_name="demo",
        project_cwd=tmp_path,
        data_root=tmp_path,
        user_id="default",
        verified_account_ref="verified",
        model="model-a",
    )


@pytest.mark.asyncio
async def test_codex_clean_exit_fails_outstanding_initialize(
    tmp_path: Path, codex_protocol_spec: EngineSessionSpec
) -> None:
    cli = _write_executable(tmp_path / "fake-codex", f"#!{sys.executable}\nimport sys\nsys.stdin.readline()\n")
    handle = await CodexDriver(default_cli_path=str(cli)).open_session(codex_protocol_spec)
    with pytest.raises(EngineConnectionError, match="Codex CLI closed stdout"):
        await asyncio.wait_for(handle.start(), timeout=5)


@pytest.mark.asyncio
async def test_codex_oauth_stops_after_initialize_error(tmp_path: Path) -> None:
    requests = tmp_path / "requests"
    cli = _write_executable(
        tmp_path / "fake-codex",
        f"""#!{sys.executable}
import json, sys
for line in sys.stdin:
    req = json.loads(line)
    with open({str(requests)!r}, "a") as log:
        print(req["method"], file=log)
    if req["method"] == "initialize":
        print(json.dumps({{"id": req["id"], "error": {{"message": "Initialization denied for Bearer sk-test-secret"}}}}), flush=True)
    if req["method"] == "account/login/start":
        print(json.dumps({{"id": req["id"], "error": {{"message": "Unexpected login"}}}}), flush=True)
        break
""",
    )
    driver = CodexDriver(default_cli_path=str(cli))
    login = await driver.start_oauth_login(mode="remote_callback", state_dir=str(tmp_path / "codex-home"))
    assert login.status == "failed"
    assert login.error is not None
    assert "Initialization denied" in login.error
    assert "sk-test-secret" not in login.error
    assert (await asyncio.to_thread(requests.read_text)).splitlines() == ["initialize"]


@pytest.mark.asyncio
async def test_codex_invalid_reset_does_not_drop_rate_limits(codex_protocol_spec: EngineSessionSpec) -> None:
    driver = CodexDriver(default_cli_path=str(codex_protocol_spec.project_cwd / "absent-cli"))
    handle = await driver.open_session(codex_protocol_spec)
    handle._handle_notification(
        {
            "method": "account/rateLimits/updated",
            "params": {
                "rateLimits": {
                    "primary": {"usedPercent": 95, "resetsAt": 1700000000000},
                    "secondary": {"windowDurationMins": 60, "resetsAt": 1700000000},
                }
            },
        }
    )
    primary, secondary = await driver.get_account_limits(account_ref="verified")
    assert (primary.label, primary.status, primary.resets_at) == ("primary", "warning", None)
    assert (secondary.label, secondary.resets_at) == ("1h", "2023-11-14T22:13:20+00:00")


def test_codex_tool_completion_without_id_pairs_synthesized_call(codex_protocol_spec: EngineSessionSpec) -> None:
    handle = CodexSessionHandle(spec=codex_protocol_spec, cli_path=None, limits_cache={})
    handle._handle_notification(
        {
            "method": "item/completed",
            "params": {"item": {"type": "mcpToolCall", "tool": "lookup", "arguments": {"id": 1}}},
        }
    )
    call, result = _drain(handle)
    assert call["content"][0]["input"] == {"id": 1}
    assert result["content"][0]["tool_use_id"] == call["content"][0]["id"]


@pytest.mark.asyncio
async def test_codex_hot_switch_clears_only_previous_model_window(codex_protocol_spec: EngineSessionSpec) -> None:
    handle = await CodexDriver().open_session(codex_protocol_spec)
    handle._handle_notification(
        {
            "method": "thread/tokenUsage/updated",
            "params": {"tokenUsage": {"modelContextWindow": 200000, "last": {"inputTokens": 50}}},
        }
    )
    await handle.set_model(" model-a ")
    assert await handle.get_context_usage() is not None
    await handle.set_model("model-b")
    turn = _codex_usage_turn(handle, "turn-b", last_input=30, total_input=80)
    assert "contextWindow" not in turn["result"]["model_usage"]["model-b"]
    assert await handle.get_context_usage() is None
