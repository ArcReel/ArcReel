"""Real subprocess smoke tests for session MCP stdio bridge."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from lib.project.project_manager import ProjectManager
from server.agent_runtime.drivers import acp
from server.agent_toolset.toolset import SESSION_ALLOWED_TOOL_IDS
from server.mcp.session_mcp import (
    SessionMCPHost,
    SessionMCPLoopbackServer,
    SessionMCPTokenRegistry,
)
from server.mcp.session_mcp_stdio_bridge import ENV_SESSION_MCP_TOKEN, ENV_SESSION_MCP_URL
from server.services.runtime import Services
from tests.fakes import FakeConfigResolver


def test_session_mcp_stdio_bridge_real_subprocess_imports_cleanly() -> None:
    env = {k: v for k, v in os.environ.items() if k not in {ENV_SESSION_MCP_URL, ENV_SESSION_MCP_TOKEN}}

    completed = subprocess.run(
        [sys.executable, *acp.ISOLATED_SESSION_MCP_BRIDGE_ARGS],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )

    assert completed.returncode == 2
    assert "ModuleNotFoundError" not in completed.stderr
    assert "ImportError" not in completed.stderr
    assert ENV_SESSION_MCP_URL in completed.stderr


@pytest.mark.local_port
async def test_session_mcp_stdio_bridge_real_subprocess_handshake(
    tmp_path: Path,
) -> None:
    pm = ProjectManager(tmp_path)
    pm.create_project("smoke", content_mode="drama")
    pm.create_project_metadata("smoke", "Smoke", "", "drama")

    registry = SessionMCPTokenRegistry()
    issued = registry.issue(
        session_id="sess-smoke",
        project_name="smoke",
        data_root=pm.data_root,
        role="general",
    )
    host = SessionMCPHost(
        registry=registry,
        services_factory=lambda _grant: Services(
            projects=pm,
            capabilities=FakeConfigResolver(),
        ),
    )
    loopback = SessionMCPLoopbackServer(host, bind_host="127.0.0.1", bind_port=0)

    async with loopback.run():
        server_params = StdioServerParameters(
            command=sys.executable,
            args=list(acp.ISOLATED_SESSION_MCP_BRIDGE_ARGS),
            env={
                **os.environ,
                ENV_SESSION_MCP_URL: loopback.url,
                ENV_SESSION_MCP_TOKEN: issued.token,
            },
        )
        async with (
            stdio_client(server_params) as (proc_read, proc_write),
            ClientSession(proc_read, proc_write) as proc_client,
        ):
            await proc_client.initialize()
            tools_result = await proc_client.list_tools()

    tool_names = {tool.name for tool in tools_result.tools}
    assert tool_names == set(SESSION_ALLOWED_TOOL_IDS) - {
        "evaluate_media",
        "memory_save",
        "memory_forget",
        "retry_project_migration",
    }
