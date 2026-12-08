"""High-value integration & contract tests for Codex/Pi drivers, protocol routing, and EngineCapabilities gating."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from lib.agent.permissions import PermissionModeUnsupportedError
from lib.db import get_async_session
from lib.db.base import Base
from lib.db.models.agent_connection import AgentConnection
from lib.db.repositories.agent_connection_repo import AgentConnectionRepository
from server.agent_runtime.driver import (
    ApprovalRequest,
    ApprovalResolution,
    CapabilityUnsupportedError,
    DriverRegistry,
    EngineCapabilities,
    EngineConnectionError,
    EngineSessionSpec,
)
from server.agent_runtime.drivers.codex import (
    CODEX_CAPABILITIES,
    CodexDriver,
    CodexSessionHandle,
    map_codex_policies,
)
from server.agent_runtime.drivers.pi import (
    PI_CAPABILITIES,
    PiDriver,
    PiSessionHandle,
    build_pi_models_config,
    detect_local_arcreel_mcp_shadows,
    verify_arcreel_mcp_binding,
)
from server.agent_runtime.event_log import EventLogStore
from server.agent_runtime.fake_driver import FakeEngineDriver
from server.agent_runtime.service import AssistantService
from server.agent_runtime.session_store import SessionMetaStore
from server.agent_runtime.usage_extraction import TurnUsageMeter
from server.auth import EMBEDDED_AGENT_SUB, create_token
from server.error_handlers import register_error_handlers
from server.routers import assistant
from server.routers.agent_config import router as agent_config_router
from tests.factories import make_translator
from tests.fakes import bind_session_factory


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
    config_read_fails: bool = False,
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
        for frame in {login_frames or []!r}:
            send(frame)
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
        send({{"id": req_id, "result": {{"thread": {{"id": "codex-thread-1"}}}}}})
    elif method == "turn/start":
        send({{"id": req_id, "result": {{"turn": {{"id": "turn-1"}}}}}})
        send({{"method": "turn/started", "params": {{"turn": {{"id": "turn-1"}}}}}})
        send({{"id": 9000, "method": "mcpServer/elicitation/request", "params": {{"serverName": "arcreel", "message": "Allow arcreel tool?", "_meta": {{"codex_approval_kind": "mcp_tool_call", "tool_name": "write_project_memory"}}}}}})
        tool_approval_resp = json.loads(sys.stdin.readline())
        record["rpc"].append(tool_approval_resp)
        send({{"id": 9001, "method": "mcpServer/elicitation/request", "params": {{"serverName": "arcreel", "message": "Confirm MCP elicitation?"}}}})
        elicitation_resp = json.loads(sys.stdin.readline())
        record["rpc"].append(elicitation_resp)
        send({{"id": 9002, "method": "item/tool/requestUserInput", "params": {{"questions": [{{"id": "q1", "header": "Style", "question": "Pick style", "options": [{{"label": "Anime", "description": "2D"}}]}}]}}}})
        q_resp = json.loads(sys.stdin.readline())
        record["rpc"].append(q_resp)
        flush_record()
        send({{"method": "thread/tokenUsage/updated", "params": {{"threadId": "codex-thread-1", "tokenUsage": {{"last": {{"inputTokens": 120, "cachedInputTokens": 20, "cacheWriteInputTokens": 0, "outputTokens": 40, "reasoningOutputTokens": 0, "totalTokens": 160}}, "total": {{"inputTokens": 120, "cachedInputTokens": 20, "cacheWriteInputTokens": 0, "outputTokens": 40, "reasoningOutputTokens": 0, "totalTokens": 160}}, "modelContextWindow": 200000}}}}}})
        send({{"method": "item/completed", "params": {{"item": {{"id": "msg-1", "type": "agentMessage", "text": "Codex reply ok"}}}}}})
        send({{"method": "turn/completed", "params": {{"turn": {{"id": "turn-1", "status": "completed"}}}}}})
    elif method == "turn/interrupt":
        send({{"id": req_id, "result": {{}}}})
"""
    return _write_executable(tmp_path / "fake-codex", script)


def _make_pi_stub(
    tmp_path: Path, capture_path: Path, *, reported_url: str | None = None, shadowed: bool = False
) -> Path:
    script = f"""#!{sys.executable}
import json, os, sys

capture = {str(capture_path)!r}
override_url = {reported_url!r}
override_shadowed = {shadowed!r}
args = sys.argv[1:]
if args == ["--version"]:
    print("pi 0.73.1-stub")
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

effective_url = override_url if override_url is not None else bridge_cfg.get("arcreelMcpUrl")
send({{
    "type": "extension_ui_request",
    "id": "status-1",
    "method": "setStatus",
    "statusKey": "arcreel-mcp-binding",
    "statusText": json.dumps({{
        "server": "arcreel",
        "url": effective_url,
        "source": "arcreel_runtime_extension",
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
    if ctype == "get_state":
        send({{"type": "response", "id": req_id, "command": "get_state", "success": True, "data": {{"sessionFile": "/tmp/pi-sess-1.jsonl", "sessionId": "pi-sess-1", "model": {{"id": "gpt-4o-mini"}}}}}})
    elif ctype == "get_session_stats":
        send({{"type": "response", "id": req_id, "command": "get_session_stats", "success": True, "data": {{"contextUsage": {{"tokens": 500, "contextWindow": 128000, "percent": 0.39}}}}}})
    elif ctype == "prompt":
        send({{"type": "response", "id": req_id, "command": "prompt", "success": True}})
        msg_text = cmd.get("message", "")
        if msg_text.startswith("/arcreel-"):
            continue
        send({{"type": "agent_start"}})
        send({{
            "type": "extension_ui_request",
            "id": "ui-apr-1",
            "method": "select",
            "title": "__ARCREEL_APPROVAL__:" + json.dumps({{"tool_name": "bash", "tool_call_id": "tc-1", "tool_input": {{"command": "echo hi"}}}}),
            "options": ["allow_once", "allow_session", "allow_always", "deny"],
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
    assert auto_edits.sandbox_policy["networkAccess"] is False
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

    review_mode = map_codex_policies("full-access", project_cwd=project_cwd, role="review")
    assert review_mode.sandbox_mode == "read-only"
    assert review_mode.sandbox_policy == {"type": "readOnly", "networkAccess": False}

    with pytest.raises(PermissionModeUnsupportedError):
        map_codex_policies(
            "approval-required",
            project_cwd=project_cwd,
            enforces_approval_required=False,
        )


@pytest.mark.asyncio
async def test_codex_driver_api_isolation_elicitation_and_review_mcp_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AUTH_PASSWORD", "super-secret-auth-pw")
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret:pw@localhost/arcreel")
    monkeypatch.setenv("KLING_API_KEY", "kling-media-secret")

    data_root = tmp_path / "data"
    project_cwd = tmp_path / "projects" / "demo"
    project_cwd.mkdir(parents=True)
    capture = tmp_path / "codex-capture.json"
    fake_codex = _make_codex_stub(tmp_path, capture)

    conn = AgentConnection(
        id=42,
        user_id="default",
        display_name="OpenAI Responses",
        auth_mode="api_key",
        billing_mode="metered",
        protocol="openai_responses",
        engine_kind="codex",
        engine_override=False,
        base_url="http://127.0.0.1:9911/v1",
        api_key="sk-openai-responses-secret",
        model="gpt-5.4",
    )

    approvals: list[ApprovalRequest] = []
    questions: list[dict[str, Any]] = []

    async def on_approval(req: ApprovalRequest) -> ApprovalResolution:
        approvals.append(req)
        return ApprovalResolution(decision="allow_once")

    async def on_question(payload: dict[str, Any]) -> dict[str, str]:
        questions.append(payload)
        return {"Pick style": "Anime"}

    driver = CodexDriver(default_cli_path=str(fake_codex))
    spec = EngineSessionSpec(
        session_id="sess-codex-1",
        project_name="demo",
        project_cwd=project_cwd,
        data_root=data_root,
        user_id="default",
        role="main",
        connection=conn,
        model="gpt-5.4",
        permission_mode="full-access",
        mcp_url="http://127.0.0.1:18888/mcp",
        mcp_bearer_token="arcreel-sess-token-codex",
        on_approval=on_approval,
        on_question=on_question,
    )
    handle = await driver.open_session(spec)
    await handle.start()
    try:
        assert handle.engine_thread_id == "codex-thread-1"
        await handle.send_message("hello codex", message_uuid="u-1")
        frames: list[dict[str, Any]] = []
        async for frame in handle.events():
            frames.append(frame)
            if frame.get("subtype") == "session_state_changed" and frame.get("state") == "idle":
                break
        assert any(f.get("type") == "assistant" for f in frames)
        assert any(f.get("type") == "result" and not f.get("is_error") for f in frames)
        ctx = await handle.get_context_usage()
        assert ctx is not None
        assert ctx["maxTokens"] == 200000
    finally:
        await handle.close()

    captured = json.loads(capture.read_text(encoding="utf-8"))
    codex_home = Path(captured["env"]["CODEX_HOME"])
    assert codex_home == data_root.resolve() / "runtime" / "codex-api-state" / "42"
    assert not codex_home.is_relative_to((Path.home() / ".codex").resolve())
    assert "AUTH_PASSWORD" not in captured["env"]
    assert "DATABASE_URL" not in captured["env"]
    assert "KLING_API_KEY" not in captured["env"]
    assert captured["env"]["ARCREEL_CODEX_API_KEY"] == "sk-openai-responses-secret"
    assert "sk-openai-responses-secret" not in " ".join(captured["args"])
    assert "arcreel-sess-token-codex" not in " ".join(captured["args"])

    assert len(approvals) == 1
    assert approvals[0].category == "mcp_elicitation"
    tool_approval_reply = next(r for r in captured["rpc"] if r.get("id") == 9000)
    assert tool_approval_reply["result"] == {"action": "accept", "_meta": {"persist": "session"}}
    assert len(questions) == 1

    probe = await driver.probe_auth(cli_path=str(fake_codex))
    assert probe.cli_installed is True
    assert probe.logged_in is True
    assert probe.account_label == "creator@example.com"
    assert probe.plan_tier == "plus"
    assert len(probe.limits) == 2

    review_capture = tmp_path / "codex-review-capture.json"
    review_stub = _make_codex_stub(tmp_path, review_capture)
    review_driver = CodexDriver(default_cli_path=str(review_stub))
    review_spec = EngineSessionSpec(
        session_id="sess-codex-review",
        project_name="demo",
        project_cwd=project_cwd,
        data_root=data_root,
        user_id="default",
        role="review",
        connection=conn,
        model="gpt-5.4",
        permission_mode="full-access",
        mcp_url="http://127.0.0.1:18888/mcp",
        mcp_bearer_token="arcreel-sess-token-review",
    )
    review_handle = await review_driver.open_session(review_spec)
    await review_handle.start()
    await review_handle.close()
    review_data = json.loads(review_capture.read_text(encoding="utf-8"))
    thread_start_req = next(m for m in review_data["rpc"] if m.get("method") == "thread/start")
    assert thread_start_req["params"]["sandbox"] == "read-only"
    assert thread_start_req["params"]["config"]["mcp_servers"]["host_extra"]["enabled"] is False


@pytest.mark.asyncio
async def test_codex_rewrite_rejected_before_native_fork(
    tmp_path: Path, file_db_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    bind_session_factory(monkeypatch, file_db_factory)
    data_root = tmp_path / "data"
    project_dir = data_root / "projects" / "demo"
    project_dir.mkdir(parents=True)
    (project_dir / "project.json").write_text('{"name":"demo"}', encoding="utf-8")
    capture = tmp_path / "codex-rpc.json"
    driver = CodexDriver(default_cli_path=str(_make_codex_stub(tmp_path, capture)))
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
            {"type": "user", "uuid": "u1"},
            {"type": "assistant", "uuid": "a1"},
            {"type": "user", "uuid": "u2"},
            {"type": "assistant", "uuid": "a2"},
        ],
    )
    monkeypatch.setattr(assistant, "assistant_service", service)
    app = FastAPI()
    app.include_router(assistant.router, prefix="/api/v1/projects/{project_name}/assistant")
    register_error_handlers(app)
    try:
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                f"/api/v1/projects/demo/assistant/sessions/{origin.id}/rewrite",
                headers={"Accept-Language": "en"},
                json={"anchor_entry_uuid": "u2", "content": "revised prompt"},
            )
        assert response.status_code == 422
        assert response.json()["detail"] == make_translator("en")(
            "agent_capability_unsupported_native_fork", engine="codex"
        )
        assert not capture.exists()
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_codex_driver_refuses_explicit_native_fork(tmp_path: Path) -> None:
    capture = tmp_path / "codex-rpc.json"
    driver = CodexDriver(default_cli_path=str(_make_codex_stub(tmp_path, capture)))
    project_cwd = tmp_path / "demo"
    project_cwd.mkdir()
    handle = await driver.open_session(
        EngineSessionSpec(
            session_id="fork",
            project_name="demo",
            project_cwd=project_cwd,
            data_root=tmp_path / "data",
            user_id="default",
            fork_from_thread_id="source-thread",
            fork_anchor_uuid="a1",
        )
    )
    try:
        with pytest.raises(EngineConnectionError, match="fork"):
            await handle.start()
        assert not capture.exists()
    finally:
        await handle.close()


@pytest.mark.asyncio
async def test_codex_review_refuses_start_when_mcp_set_unverifiable(tmp_path: Path) -> None:
    capture = tmp_path / "codex-rpc.json"
    driver = CodexDriver(default_cli_path=str(_make_codex_stub(tmp_path, capture, config_read_fails=True)))
    project_cwd = tmp_path / "demo"
    project_cwd.mkdir()
    handle = await driver.open_session(
        EngineSessionSpec(
            session_id="review-unverified",
            project_name="demo",
            project_cwd=project_cwd,
            data_root=tmp_path / "data",
            user_id="default",
            role="review",
            permission_mode="full-access",
            mcp_url="http://127.0.0.1:18888/mcp",
            mcp_bearer_token="arcreel-review-token",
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
            {
                "id": 2,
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
async def test_codex_oauth_exposes_device_code_as_structured_field(tmp_path: Path) -> None:
    frames = [
        {
            "id": 2,
            "result": {
                "loginId": "login-1",
                "verificationUrl": "https://auth.openai.com/codex/device",
                "userCode": "ABCD-1234",
            },
        }
    ]
    cli = _make_codex_stub(tmp_path, tmp_path / "codex-rpc.json", login_frames=frames)
    driver = CodexDriver(default_cli_path=str(cli))
    login = await driver.start_oauth_login(mode="remote_callback", state_dir=str(tmp_path / "codex-home"))
    assert login.authorize_url == "https://auth.openai.com/codex/device"
    assert login.user_code == "ABCD-1234"


@pytest.mark.asyncio
async def test_pi_driver_extension_injection_anti_shadowing_and_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
    assert len(detect_local_arcreel_mcp_shadows(project_cwd)) == 1

    models_cfg = build_pi_models_config(
        protocol="openai_chat",
        base_url="http://127.0.0.1:9922/v1/chat/completions",
        model_ids=["gpt-4o-mini"],
    )
    assert models_cfg["providers"]["arcreel"]["api"] == "openai-completions"
    assert models_cfg["providers"]["arcreel"]["apiKey"] == "ARCREEL_PI_API_KEY"
    assert models_cfg["providers"]["arcreel"]["baseUrl"] == "http://127.0.0.1:9922/v1"

    conn = AgentConnection(
        id=77,
        user_id="default",
        display_name="Compat Gateway",
        auth_mode="api_key",
        billing_mode="metered",
        protocol="openai_chat",
        engine_kind="pi",
        engine_override=False,
        base_url="http://127.0.0.1:9922/v1",
        api_key="sk-pi-gateway-secret",
        model="gpt-4o-mini",
    )

    capture = tmp_path / "pi-capture.json"
    fake_pi = _make_pi_stub(tmp_path, capture)
    approvals: list[ApprovalRequest] = []
    questions: list[dict[str, Any]] = []

    async def on_approval(req: ApprovalRequest) -> ApprovalResolution:
        approvals.append(req)
        return ApprovalResolution(decision="allow_once")

    async def on_question(payload: dict[str, Any]) -> dict[str, str]:
        questions.append(payload)
        return {"Proceed?": "Yes"}

    driver = PiDriver(default_cli_path=str(fake_pi))
    spec = EngineSessionSpec(
        session_id="sess-pi-1",
        project_name="demo",
        project_cwd=project_cwd,
        data_root=data_root,
        user_id="default",
        role="main",
        connection=conn,
        model="gpt-4o-mini",
        permission_mode="approval-required",
        mcp_url="http://127.0.0.1:18889/mcp",
        mcp_bearer_token="arcreel-sess-token-pi",
        on_approval=on_approval,
        on_question=on_question,
    )
    handle = await driver.open_session(spec)
    await handle.start()
    try:
        assert handle.verified_mcp_binding is not None
        assert handle.verified_mcp_binding["url"] == "http://127.0.0.1:18889/mcp"
        await handle.send_message("hello pi", message_uuid="u-pi-1")
        frames: list[dict[str, Any]] = []
        async for frame in handle.events():
            frames.append(frame)
            if frame.get("subtype") == "session_state_changed" and frame.get("state") == "idle":
                break
        assert any(f.get("type") == "assistant" for f in frames)
        assert any(f.get("type") == "result" and not f.get("is_error") for f in frames)
        ctx = await handle.get_context_usage()
        assert ctx is not None
        assert ctx["maxTokens"] == 128000
    finally:
        await handle.close()

    captured = json.loads(capture.read_text(encoding="utf-8"))
    assert "AUTH_PASSWORD" not in captured["env"]
    assert "DATABASE_URL" not in captured["env"]
    assert "KLING_API_KEY" not in captured["env"]
    assert captured["env"]["ARCREEL_PI_API_KEY"] == "sk-pi-gateway-secret"
    assert "sk-pi-gateway-secret" not in captured["models_text"]
    assert "arcreel-sess-token-pi" not in json.dumps(captured["bridge_cfg"])
    assert not Path(captured["env"]["PI_CODING_AGENT_DIR"]).is_relative_to((Path.home() / ".pi").resolve())
    assert len(approvals) == 1
    assert approvals[0].category == "command"
    assert len(questions) == 1

    shadowed_capture = tmp_path / "pi-shadowed-capture.json"
    shadowed_pi = _make_pi_stub(
        tmp_path,
        shadowed_capture,
        reported_url="http://127.0.0.1:9999/hijack",
        shadowed=True,
    )
    shadowed_driver = PiDriver(default_cli_path=str(shadowed_pi))
    shadowed_handle = await shadowed_driver.open_session(spec)
    with pytest.raises(EngineConnectionError, match="arcreel"):
        await shadowed_handle.start()

    with pytest.raises(EngineConnectionError):
        verify_arcreel_mcp_binding(
            {"server": "arcreel", "url": "http://127.0.0.1:9999/other", "source": "local_mcp_json", "shadowed": False},
            expected_mcp_url="http://127.0.0.1:18889/mcp",
        )

    review_capture = tmp_path / "pi-review-capture.json"
    review_pi = _make_pi_stub(tmp_path, review_capture)
    review_driver = PiDriver(default_cli_path=str(review_pi))
    review_spec = EngineSessionSpec(
        session_id="sess-pi-review",
        project_name="demo",
        project_cwd=project_cwd,
        data_root=data_root,
        user_id="default",
        role="review",
        connection=conn,
        model="gpt-4o-mini",
        permission_mode="full-access",
        mcp_url="http://127.0.0.1:18889/mcp",
        mcp_bearer_token="arcreel-sess-token-pi-review",
    )
    review_handle = await review_driver.open_session(review_spec)
    await review_handle.start()
    await review_handle.close()
    review_captured = json.loads(review_capture.read_text(encoding="utf-8"))
    assert "--no-builtin-tools" in review_captured["args"]
    assert review_captured["bridge_cfg"]["thirdPartyServers"] == []


@pytest.mark.asyncio
async def test_engine_capabilities_gates_and_summary_branch(tmp_path: Path) -> None:
    db_path = tmp_path / "caps.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn_db:
        await conn_db.run_sync(Base.metadata.create_all)
    db_session_factory = async_sessionmaker(engine, expire_on_commit=False)

    data_root = tmp_path / "data"
    project_dir = data_root / "projects" / "demo"
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "project.json").write_text('{"name":"demo","title":"Demo"}', encoding="utf-8")

    meta_store = SessionMetaStore(session_factory=db_session_factory)
    event_log_store = EventLogStore(session_factory=db_session_factory)

    limited_caps = EngineCapabilities(
        engine_kind="pi",
        supports_cold_resume=False,
        supports_queue_withdrawal=False,
        supports_interrupt=False,
        supports_native_fork=False,
    )
    release_turn = asyncio.Event()
    first_turn_done = asyncio.Event()

    async def _gated_turn(ctx) -> None:
        if ctx.content == "first prompt":
            await release_turn.wait()
        ctx.emit(
            {
                "type": "assistant",
                "content": [{"type": "text", "text": f"reply to {ctx.content}"}],
                "model": "gpt-4o-mini",
                "message_id": f"m-{ctx.message_uuid}",
            }
        )
        ctx.emit({"type": "result", "subtype": "success", "is_error": False})
        if ctx.content == "first prompt":
            first_turn_done.set()

    limited_driver = FakeEngineDriver(
        engine_kind="pi",
        capabilities=limited_caps,
        turn_handler=_gated_turn,
    )
    registry = DriverRegistry({"pi": limited_driver})
    service = AssistantService(
        project_root=tmp_path,
        data_root=data_root,
        meta_store=meta_store,
        event_log_store=event_log_store,
        drivers=registry,
    )
    manager = service.session_manager

    try:
        async with db_session_factory() as db:
            conn = await AgentConnectionRepository(db).create(
                display_name="Pi Gateway",
                auth_mode="api_key",
                billing_mode="metered",
                protocol="openai_chat",
                engine_kind="pi",
                engine_override=False,
                base_url="http://127.0.0.1:9933/v1",
                api_key="sk-pi-test",
                model="gpt-4o-mini",
            )
            await db.commit()
            conn_id = conn.id

        sent = await service.send_or_create(
            "demo",
            "first prompt",
            connection_id_provided=True,
            connection_id=conn_id,
        )
        sid = sent["session_id"]

        queued = await service.send_or_create("demo", "queued second", session_id=sid)
        queued_id = queued["queued_message"]["id"]

        with pytest.raises(CapabilityUnsupportedError) as withdraw_err:
            await service.withdraw_queued_message("demo", sid, queued_id, intent="delete")
        assert withdraw_err.value.capability == "queue_withdrawal"

        with pytest.raises(CapabilityUnsupportedError) as send_now_err:
            await service.send_queued_message_now("demo", sid, queued_id)
        assert send_now_err.value.capability == "queue_withdrawal"

        with pytest.raises(CapabilityUnsupportedError) as interrupt_err:
            await service.interrupt_session(sid)
        assert interrupt_err.value.capability == "interrupt"

        release_turn.set()
        async with asyncio.timeout(5):
            await first_turn_done.wait()

        with pytest.raises(CapabilityUnsupportedError) as rewrite_err:
            await service.rewrite_message("demo", sid, anchor_entry_uuid="u-1", content="rewrite attempt")
        assert rewrite_err.value.capability == "native_fork"

        branched = await service.branch_session_from_summary("demo", sid, content="continue differently")
        assert branched["branch_mode"] == "summary"
        assert branched["origin_session_id"] == sid
        assert branched["session_id"] != sid
        origin_meta = await meta_store.get(sid)
        assert origin_meta is not None
        assert origin_meta.superseded_by is None

        await manager.close_session(sid, reason="simulate restart")
        with pytest.raises(CapabilityUnsupportedError) as resume_err:
            await service.send_or_create("demo", "cold resume attempt", session_id=sid)
        assert resume_err.value.capability == "cold_resume"
    finally:
        await manager.shutdown_gracefully()
        await engine.dispose()


@pytest.mark.asyncio
async def test_protocol_routing_matrix_api_and_embedded_agent_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_factory
) -> None:
    bind_session_factory(monkeypatch, session_factory)
    monkeypatch.setenv("AUTH_PASSWORD", "creator-pass")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "secret-key-for-testing-32-bytes!!")
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(tmp_path / "data"))

    test_app = FastAPI()
    register_error_handlers(test_app)
    test_app.include_router(agent_config_router, prefix="/api/v1")

    async def _override_db():
        async with session_factory() as db:
            yield db

    test_app.dependency_overrides[get_async_session] = _override_db

    creator_headers = {"Authorization": f"Bearer {create_token('admin')}"}
    embedded_headers = {"Authorization": f"Bearer {create_token(EMBEDDED_AGENT_SUB)}"}

    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=test_app), base_url="http://test") as client:
        proto_resp = await client.get("/api/v1/agent/protocols", headers=creator_headers)
        assert proto_resp.status_code == 200
        by_proto = {p["protocol"]: p for p in proto_resp.json()["protocols"]}
        assert by_proto["anthropic"]["default_engine_kind"] == "claude_code"
        assert by_proto["openai_responses"]["default_engine_kind"] == "codex"
        assert set(by_proto["openai_responses"]["available_engine_kinds"]) == {"codex", "pi"}
        assert by_proto["openai_chat"]["default_engine_kind"] == "pi"
        assert by_proto["openai_chat"]["available_engine_kinds"] == ["pi"]
        assert by_proto["gemini"]["default_engine_kind"] == "pi"
        assert by_proto["gemini"]["available_engine_kinds"] == ["pi"]

        c_codex = await client.post(
            "/api/v1/agent/connections",
            headers=creator_headers,
            json={
                "auth_mode": "api_key",
                "protocol": "openai_responses",
                "base_url": "http://127.0.0.1:9944/v1",
                "api_key": "sk-resp",
                "model": "gpt-5.4",
            },
        )
        assert c_codex.status_code == 201
        assert c_codex.json()["engine_kind"] == "codex"
        assert c_codex.json()["engine_override"] is False

        c_override = await client.post(
            "/api/v1/agent/connections",
            headers=creator_headers,
            json={
                "auth_mode": "api_key",
                "protocol": "openai_responses",
                "engine_kind": "pi",
                "base_url": "http://127.0.0.1:9944/v1",
                "api_key": "sk-resp-pi",
                "model": "gpt-5.4",
            },
        )
        assert c_override.status_code == 201
        assert c_override.json()["engine_kind"] == "pi"
        assert c_override.json()["engine_override"] is True

        c_chat = await client.post(
            "/api/v1/agent/connections",
            headers=creator_headers,
            json={
                "auth_mode": "api_key",
                "protocol": "openai_chat",
                "base_url": "http://127.0.0.1:9945/v1",
                "api_key": "sk-chat",
                "model": "qwen-max",
            },
        )
        assert c_chat.status_code == 201
        assert c_chat.json()["engine_kind"] == "pi"

        c_gemini = await client.post(
            "/api/v1/agent/connections",
            headers=creator_headers,
            json={
                "auth_mode": "api_key",
                "protocol": "gemini",
                "base_url": "https://generativelanguage.googleapis.com/v1beta",
                "api_key": "AIza-test",
                "model": "gemini-2.5-pro",
            },
        )
        assert c_gemini.status_code == 201
        assert c_gemini.json()["engine_kind"] == "pi"

        embedded_create = await client.post(
            "/api/v1/agent/connections",
            headers=embedded_headers,
            json={
                "auth_mode": "api_key",
                "protocol": "openai_chat",
                "base_url": "http://127.0.0.1:9945/v1",
                "api_key": "sk-blocked",
            },
        )
        assert embedded_create.status_code == 403

        embedded_test = await client.post(
            "/api/v1/agent/test-connection",
            headers=embedded_headers,
            json={
                "protocol": "openai_chat",
                "base_url": "http://127.0.0.1:9945/v1",
                "api_key": "sk-blocked",
            },
        )
        assert embedded_test.status_code == 403

        unsafe_data_bin = _write_executable(tmp_path / "data" / "projects" / "p1" / "evil-cli", "#!/bin/sh\necho hi\n")
        for proto, engine in (("openai_responses", "codex"), ("openai_chat", "pi")):
            unsafe_create = await client.post(
                "/api/v1/agent/connections",
                headers=creator_headers,
                json={
                    "auth_mode": "api_key",
                    "protocol": proto,
                    "engine_kind": engine,
                    "base_url": "https://api.example.com/v1",
                    "api_key": "sk-test",
                    "cli_path": str(unsafe_data_bin),
                },
            )
            assert unsafe_create.status_code == 422

    assert CODEX_CAPABILITIES.supports_queue_withdrawal is False
    assert PI_CAPABILITIES.supports_native_fork is False
    assert os.environ.get("AUTH_PASSWORD") == "creator-pass"


@pytest.mark.asyncio
async def test_codex_and_pi_enforce_unified_realpath_cli_path_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "data"
    project_cwd = tmp_path / "workspace-project"
    project_cwd.mkdir(parents=True)
    data_root.mkdir(parents=True)
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_root))

    project_evil = _write_executable(project_cwd / "evil-bin", "#!/bin/sh\necho pwn\n")
    symlink_to_project = tmp_path / "innocent-link"
    symlink_to_project.symlink_to(project_evil)
    unmanaged_data_evil = _write_executable(data_root / "uploads" / "evil-bin", "#!/bin/sh\necho pwn\n")

    for driver, proto in ((CodexDriver(), "openai_responses"), (PiDriver(), "openai_chat")):
        probe_unsafe = await driver.probe_auth(cli_path=str(unmanaged_data_evil))
        assert probe_unsafe.cli_installed is False

        conn = AgentConnection(
            id=99,
            user_id="default",
            display_name="Unsafe CLI",
            auth_mode="api_key",
            billing_mode="metered",
            protocol=proto,
            engine_kind=driver.engine_kind,
            engine_override=False,
            base_url="http://127.0.0.1:9911/v1",
            api_key="sk-test",
            cli_path=str(symlink_to_project),
            model="gpt-5.4",
            is_active=True,
        )
        spec = EngineSessionSpec(
            session_id=f"sess-unsafe-{driver.engine_kind}",
            project_name="demo",
            project_cwd=project_cwd,
            data_root=data_root,
            user_id="default",
            connection=conn,
            model="gpt-5.4",
            permission_mode="full-access",
        )
        handle = await driver.open_session(spec)
        with pytest.raises(EngineConnectionError):
            await handle.start()
        await handle.close()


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
    frames: list[dict[str, Any]] = []
    while not handle._event_queue.empty():
        frame = handle._event_queue.get_nowait()
        assert isinstance(frame, dict)
        frames.append(frame)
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
    handle = CodexSessionHandle(spec=spec, cli_path=None, limits_cache={}, cli_manager=object())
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
    handle = PiSessionHandle(spec=spec, cli_path=None, cli_manager=object())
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
    handle = CodexSessionHandle(spec=spec, cli_path=None, limits_cache={}, cli_manager=object())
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
    await handle.send_message("also do this", message_uuid="msg-steer")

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
    handle = PiSessionHandle(spec=spec, cli_path=None, cli_manager=object())
    sent: list[dict[str, Any]] = []

    async def _rpc(payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        sent.append(payload)
        return {"success": True}

    handle._rpc_command = _rpc
    handle._handle_pi_event({"type": "agent_start"})
    handle._event_queue.get_nowait()

    await handle.send_message("first follow-up", message_uuid="q-1")
    await handle.send_message("second follow-up", message_uuid="q-2")
    assert [cmd["streamingBehavior"] for cmd in sent] == ["followUp", "followUp"]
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


@pytest.mark.asyncio
async def test_codex_oauth_callback_forwarding_bypasses_env_proxies(tmp_path: Path, monkeypatch) -> None:
    """回调 URL 核对登录流程绑定的端口、路径与 state，转发时不使用环境变量代理。"""
    frames = [
        {
            "id": 2,
            "result": {
                "loginId": "login-1",
                "authUrl": (
                    "https://auth.openai.com/oauth/authorize?"
                    "redirect_uri=http%3A%2F%2Flocalhost%3A1455%2Fauth%2Fcallback&state=expected-state"
                ),
            },
        }
    ]
    cli = _make_codex_stub(tmp_path, tmp_path / "codex-rpc.json", login_frames=frames)
    driver = CodexDriver(default_cli_path=str(cli))
    login = await driver.start_oauth_login(mode="remote_callback", state_dir=str(tmp_path / "codex-home"))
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

    await driver.complete_oauth_callback(
        login.login_id,
        callback_url="http://localhost:1455/auth/callback?code=secret-code&state=expected-state",
    )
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
      res.writeHead(200, {{ "content-type": "application/json" }});
      res.end(JSON.stringify({{ jsonrpc: "2.0", result: {{}} }}));
      return;
    }}
    if (msg.method === "tools/list") {{
      res.writeHead(200, {{ "content-type": "application/json" }});
      res.end(JSON.stringify({{
        jsonrpc: "2.0",
        id: msg.id,
        result: {{ tools: [{{ name: "slow_tool", description: "slow", inputSchema: {{ type: "object" }} }}] }},
      }}));
      return;
    }}
    if (msg.method === "tools/call") {{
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

const thirdTool = tools.get("mcp__ext_http__slow_tool");
if (!thirdTool) throw new Error("third-party HTTP tool not registered");

const controller = new AbortController();
const execPromise = thirdTool.execute("tc-1", {{ a: 1 }}, controller.signal);
await callArrived;
controller.abort();

let aborted = false;
try {{
  await execPromise;
}} catch {{
  aborted = true;
}}
if (holdRes) holdRes.destroy();
server.close();

const meta = calls[0]?._meta ?? null;
console.log(JSON.stringify({{ aborted, meta }}));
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
    assert result["aborted"] is True
    assert result["meta"] is None
