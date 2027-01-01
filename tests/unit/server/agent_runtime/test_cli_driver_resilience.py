"""CLI transport regressions with in-memory subprocesses."""

import asyncio
import json
import sys

import pytest

from server.agent_runtime.driver import EngineConnectionError, EngineSessionSpec
from server.agent_runtime.drivers import AcpEngineDriver, ClaudeCodeDriver, PiDriver
from server.agent_runtime.drivers.acp_host import AcpHost
from tests.unit.server.agent_runtime.cli_process_support import CliProcess, oauth_cli_process, stub_cli_spawn


@pytest.fixture
async def cli(monkeypatch):
    proc = CliProcess(())

    async def spawn(*args, **kwargs):
        return proc

    stub_cli_spawn(monkeypatch, spawn)
    return proc


@pytest.fixture
def spec(tmp_path):
    return EngineSessionSpec("s", "demo", tmp_path, tmp_path, "default", role="probe", explicit_cli_path=sys.executable)


@pytest.mark.parametrize("driver", [ClaudeCodeDriver, PiDriver])
async def test_clean_exit_during_start_releases_pending_request(cli, spec, driver):
    cli.stdin.write.side_effect = lambda raw: cli.exit(0)
    handle = await driver().open_session(spec)
    async with asyncio.timeout(3):
        with pytest.raises(EngineConnectionError, match="closed stdout"):
            await handle.start()


async def test_pi_probe_version_on_stderr_with_blank_stdout(cli):
    cli.stdout.feed_data(b" \n")
    cli.stderr.feed_data(b"\n0.79.0\nmore\n")
    cli.exit(0)
    probe = await PiDriver(default_cli_path=sys.executable).probe_auth()
    assert probe.cli_version == "0.79.0"


async def test_claude_login_reports_failed_verification_after_successful_exit(monkeypatch):
    async def spawn(_cli, *args, **kwargs):
        if args == ("auth", "status", "--json"):
            proc = CliProcess(args)
            proc.emit(loggedIn=False)
            proc.exit(0)
            return proc
        return oauth_cli_process(args)

    stub_cli_spawn(monkeypatch, spawn)
    login = await ClaudeCodeDriver(default_cli_path=sys.executable).start_oauth_login()
    assert login.status == "failed"
    assert login.error is not None
    assert "verification failed" in login.error


@pytest.mark.parametrize(
    ("session_result", "valid"), [(None, False), ({}, False), ({"sessionId": " "}, False), ({"sessionId": "s"}, True)]
)
async def test_acp_probe_requires_a_valid_session_id(cli, session_result, valid):
    def receive(raw):
        msg = json.loads(raw)
        if msg["method"] == "initialize":
            cli.emit(id=msg["id"], result={})
        else:
            assert msg["method"] == "session/new"
            cli.emit(id=msg["id"], result=session_result)
            cli.exit(0)

    cli.stdin.write.side_effect = receive
    probe = await AcpEngineDriver().probe_auth(cli_path=sys.executable, cli_args=[])
    assert probe.cli_installed
    assert probe.logged_in is valid


@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("fs/read_text_file", {"path": "notes", "line": True}),
        ("fs/read_text_file", {"path": "notes", "limit": False}),
        ("terminal/create", {"command": "ignored", "outputByteLimit": False}),
    ],
)
async def test_acp_host_rejects_boolean_ranges_before_approval(spec, method, params):
    host = AcpHost(spec)
    with pytest.raises(ValueError, match="Invalid"):
        await host.request(method, params, "approval-required")


async def test_pi_malformed_usage_preserves_valid_counts_and_later_frames(cli, spec):
    def receive(raw):
        msg = json.loads(raw)
        cli.emit(type="response", id=msg["id"], success=True)

    cli.stdin.write.side_effect = receive
    handle = await PiDriver().open_session(spec)
    try:
        await handle.start()
        cli.emit(
            type="message_update", assistantMessageEvent={"type": "thinking_delta", "contentIndex": 1, "delta": "x"}
        )
        cli.emit(
            type="message_end",
            message={"role": "assistant", "usage": {"input": "unknown", "cacheRead": [], "output": "7"}},
        )
        cli.emit(type="agent_end")
        cli.exit(0)
        frames = [frame async for frame in handle.events()]
        start, delta, assistant, result, idle = frames
        assert start["event"]["message"]["id"] == assistant["message_id"]
        assert delta["event"]["index"] == 1
        assert delta["event"]["delta"] == {"type": "thinking_delta", "thinking": "x"}
        assert assistant["usage"]["output_tokens"] == 7
        assert assistant["usage"]["input_tokens"] == 0
        assert result["subtype"] == "success"
        assert idle["state"] == "idle"
    finally:
        await handle.close()


async def test_claude_skips_integer_decode_error_and_delivers_next_frame(cli, spec):
    handle = await ClaudeCodeDriver().open_session(spec)
    try:
        cli.stdout.feed_data(b'{"n":' + b"9" * 5000 + b"}\n")
        await handle.start()
        cli.emit(type="result", result="ok")
        cli.exit(0)
        assert [frame["result"] async for frame in handle.events()] == ["ok"]
    finally:
        await handle.close()


@pytest.mark.parametrize(
    ("field", "value"), [("used", json.loads("1e400")), ("size", json.loads("1e400")), ("used", 10**400)]
)
async def test_acp_invalid_context_usage(spec, field, value):
    handle = await AcpEngineDriver().open_session(spec)
    update = {"sessionUpdate": "usage_update", "used": 1, "size": 2, field: value}
    handle._handle_session_update({"update": update})
    ctx = await handle.get_context_usage()
    if field == "used":
        assert ctx is None
    else:
        assert ctx is not None
        assert ctx["totalTokens"] == 1
        assert ctx["maxTokens"] is None


@pytest.mark.parametrize(
    ("session_model", "requested_model", "expected_model", "stream_text", "output_tokens", "billed_output"),
    [
        ({"models": {"availableModels": [{"modelId": "selected"}]}}, "selected", "selected", True, 1, 1),
        ({"models": {"currentModelId": "old", "availableModels": [{"modelId": "old"}]}}, "missing", "old", True, 1, 1),
        ({"configOptions": [{"id": "model", "currentValue": "configured"}]}, "missing", "configured", False, 1, 1),
        ({"models": {"availableModels": [{"modelId": "unknown"}]}}, "missing", "acp", True, json.loads("1e400"), 0),
    ],
)
async def test_acp_turn_keeps_output_after_thought_and_bills_active_model(
    cli, spec, session_model, requested_model, expected_model, stream_text, output_tokens, billed_output
):
    spec.model = requested_model

    def receive(raw):
        msg = json.loads(raw)
        method = msg["method"]
        if method == "session/new":
            result = {"sessionId": "s", **session_model}
        elif method == "session/set_model" and msg["params"]["modelId"] != "selected":
            cli.emit(id=msg["id"], error={"code": -32602, "message": "unavailable"})
            return
        elif method == "session/prompt":
            cli.emit(
                method="session/update",
                params={"update": {"sessionUpdate": "agent_thought_chunk", "content": {"text": "plan"}}},
            )
            if stream_text:
                cli.emit(
                    method="session/update",
                    params={"update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "answer"}}},
                )
            result = {
                "output": "fallback" if stream_text else "answer",
                "usage": {"inputTokens": 3, "outputTokens": output_tokens},
            }
        else:
            result = {}
        cli.emit(id=msg["id"], result=result)

    cli.stdin.write.side_effect = receive
    handle = await AcpEngineDriver().open_session(spec)
    try:
        await handle.start()
        await handle.send_message("hello", message_uuid="m")
        async with asyncio.timeout(3):
            frames = []
            async for frame in handle.events():
                frames.append(frame)
                if frame.get("state") == "idle":
                    break
            else:
                pytest.fail("ACP event stream ended before idle")
        assistant = next(frame for frame in frames if frame["type"] == "assistant")
        assert assistant["content"] == [{"type": "thinking", "thinking": "plan"}, {"type": "text", "text": "answer"}]
        assert assistant["model"] == expected_model
        result = next(frame for frame in frames if frame["type"] == "result")
        assert result["result"] == "answer"
        usage = result["model_usage"][expected_model]
        assert usage["inputTokens"] == 3
        assert usage["outputTokens"] == billed_output
    finally:
        await handle.close()
