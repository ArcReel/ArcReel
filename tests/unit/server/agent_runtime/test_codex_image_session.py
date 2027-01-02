from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from server.agent_runtime.driver import EngineSessionSpec
from server.agent_runtime.drivers import base, codex


@pytest.mark.parametrize("support", [True, False, None])
async def test_probe_image_support(monkeypatch, tmp_path: Path, support: bool | None):
    send = AsyncMock()

    @asynccontextmanager
    async def probe(*args):
        yield (
            send,
            AsyncMock(
                side_effect=[
                    {"account": {"type": "chatgpt"}},
                    {},
                    {} if support is None else {"imageGeneration": support},
                ]
            ),
            {},
        )

    monkeypatch.setattr(codex, "_codex_probe_session", probe)
    monkeypatch.setattr(
        codex, "resolve_cli_executable", lambda *args, **kwargs: SimpleNamespace(executable_path="codex")
    )
    monkeypatch.setattr(codex, "probe_cli_version", AsyncMock(return_value="1"))
    result = await codex.CodexDriver().probe_auth(state_dir=str(tmp_path))
    assert result.logged_in
    assert result.supports_image_generation is support
    assert send.await_args.args[0]["method"] == "modelProvider/capabilities/read"


async def test_image_session_isolated_with_structured_events(tmp_path: Path, monkeypatch):
    spec = EngineSessionSpec(
        "img",
        "project",
        tmp_path,
        tmp_path,
        "default",
        role="image_gen",
        mcp_url="http://example.org",
        mcp_bearer_token="secret",
        permission_mode="full-access",
    )
    assert spec.mcp_url is spec.mcp_bearer_token is None
    assert spec.max_turns == 1
    assert spec.permission_mode == "approval-required"
    handle = await codex.CodexDriver().open_session(spec)
    monkeypatch.setattr(codex, "_require_codex_cli_path", lambda *a, **kw: "codex")
    monkeypatch.setattr(codex, "_discover_configured_mcp_names", lambda *a: {"local"})
    spawn = AsyncMock(return_value=None)
    monkeypatch.setattr(base, "spawn_cli", spawn)
    monkeypatch.setattr(handle, "_write_json_line", AsyncMock())
    monkeypatch.setattr(handle, "_read_stdout", AsyncMock())
    rpc = AsyncMock(
        side_effect=[
            {},
            {"config": {"mcp_servers": {"extra": {}}}},
            {"thread": {"id": "test"}, "approvalsReviewer": "user"},
        ]
    )
    monkeypatch.setattr(handle, "_rpc_call", rpc)
    try:
        await handle.start()
        assert spawn.await_args.kwargs["limit"] == 64 * 1024 * 1024
        assert {
            "features.shell_tool=false",
            'web_search="disabled"',
            "features.multi_agent=false",
            "features.image_generation=true",
            "features.omit_app_server_notification_media=false",
        } <= set(spawn.await_args.args)
        assert any("local" in arg and "enabled=false" in arg for arg in spawn.await_args.args)
        method, params = rpc.await_args.args
        assert method == "thread/start"
        assert params["ephemeral"]
        assert params["config"]["mcp_servers"]["extra"] == {"enabled": False}
        assert handle.policy_mapping.sandbox_policy == {"type": "readOnly", "networkAccess": False}
        assert not any(params["approvalPolicy"]["granular"].values())
        handle._handle_notification(
            {
                "method": "item/completed",
                "params": {
                    "item": {
                        "type": "imageGeneration",
                        "id": "img",
                        "status": "completed",
                        "result": "data",
                        "savedPath": "a.png",
                        "inputImages": [{"sha256": "abc"}],
                        "revisedPrompt": "test",
                    }
                },
            }
        )
        handle._handle_notification(
            {
                "method": "turn/completed",
                "params": {"turn": {"status": "failed", "error": {"codexErrorInfo": "usageLimitExceeded"}}},
            }
        )
        events = handle.events()
        item = await anext(events)
        assert item["timestamp"]
        assert item | {"timestamp": None} == {
            "type": "image_generation",
            "id": "img",
            "status": "completed",
            "result": "data",
            "saved_path": "a.png",
            "input_images": [{"sha256": "abc"}],
            "revised_prompt": "test",
            "timestamp": None,
        }
        result = await anext(events)
        assert result["is_error"]
        assert result["error_code"] == result["error_info"] == "usageLimitExceeded"
    finally:
        await handle.close()
