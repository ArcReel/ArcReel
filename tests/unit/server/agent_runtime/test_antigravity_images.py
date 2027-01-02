import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from lib.db.models.agent import Agent
from server.agent_runtime.driver import EngineSessionSpec
from server.agent_runtime.drivers import acp


@pytest.fixture
def agent(tmp_path):
    return Agent(
        id=8,
        engine_kind="acp",
        source_kind="oauth",
        billing_mode="subscription",
        user_id="test",
        preset_id="antigravity",
        state_dir=str(tmp_path),
    )


@pytest.mark.parametrize("isolated", [True, False])
async def test_antigravity_auth_and_sandbox(tmp_path, monkeypatch, agent, isolated):
    if not isolated:
        agent.state_dir = " "
    monkeypatch.setattr(acp, "resolve_cli_executable", lambda *a, **kw: SimpleNamespace(executable_path="agy"))
    inherited = {
        "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "0",
        "AGY_ACP_FORCE_FILE_STORAGE": "1",
        "GEMINI_HOME": "/other",
        "ANTIGRAVITY_APP_DATA_DIR": "/other",
        "ANTIGRAVITY_CSRF_TOKEN": "other",
        "PATH": "/bin",
    }
    monkeypatch.setattr(acp, "build_agent_cli_env", inherited.copy)
    monkeypatch.setattr(acp, "probe_cli_version", AsyncMock(return_value="1.6.7"))
    proc = Mock(stdin=Mock(drain=AsyncMock()), stdout=asyncio.StreamReader())
    proc.stdout.feed_data(b'{"id":1,"result":{}}\n{"id":2,"result":{"sessionId":"probe"}}\n')
    spawn = AsyncMock(return_value=proc)
    monkeypatch.setattr(acp, "spawn_cli", spawn)
    monkeypatch.setattr(acp, "terminate_subprocess", AsyncMock())
    probe = await acp.AcpEngineDriver().probe_auth(state_dir=agent.state_dir, fast_probe=False)
    assert probe.logged_in
    assert probe.supports_image_generation

    spec = EngineSessionSpec("image", "demo", tmp_path, tmp_path, "test", role="image_gen", connection=agent)
    handle = acp.AcpSessionHandle(spec=spec)
    attach = AsyncMock()
    rpc = AsyncMock(
        side_effect=[
            {"agentCapabilities": {"permissions": True}},
            {"sessionId": "image", "modes": {"availableModes": [{"id": "default"}, {"id": "bypass"}]}},
            {},
        ]
    )
    monkeypatch.setattr(handle, "_spawn_and_attach", attach)
    monkeypatch.setattr(handle, "_send_rpc", rpc)
    await handle.start()
    assert handle.spawned_argv[:5] == ("agy", "acp", "--stdio", "--process-per-session", "--sandbox")
    assert handle._host is None
    assert rpc.await_args_list[0].args[1]["clientCapabilities"] == {
        "fs": {"readTextFile": False, "writeTextFile": False},
        "terminal": False,
    }
    assert rpc.await_args_list[1].args[1]["mcpServers"] == []
    assert rpc.await_args.args == ("session/set_mode", {"sessionId": "image", "modeId": "default"})
    response = await handle._handle_permission_request(
        {"options": [{"kind": "allow_once", "optionId": "yes"}, {"kind": "reject_once", "optionId": "no"}]}
    )
    assert response["outcome"]["optionId"] == "no"
    for env in (spawn.await_args.kwargs["env"], attach.await_args.args[2]):
        if isolated:
            assert env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"
        else:
            assert env.keys() & inherited.keys() == {"PATH"}
    await handle.close(interrupt_first=True)
