"""Real subprocess smoke tests for MCP stdio launcher and session MCP stdio bridge.

Exercises the exact isolated argv tuples used by the ACP, Claude Code, Codex, and Pi
drivers so moving MCP modules under ``server.mcp`` cannot silently break string-based
``python -I -c`` subprocess launches at runtime.
"""

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from lib.project.project_manager import ProjectManager
from server.agent_runtime.drivers import acp, claude_code, codex, pi
from server.agent_toolset.toolset import REVIEW_ROLE_TOOL_IDS
from server.mcp.session_mcp import (
    SessionMCPHost,
    SessionMCPLoopbackServer,
    SessionMCPTokenRegistry,
)
from server.mcp.session_mcp_stdio_bridge import ENV_SESSION_MCP_TOKEN, ENV_SESSION_MCP_URL
from server.services.project.workflow_planner import WorkflowPlanner
from server.services.runtime import Services
from tests.fakes import FakeConfigResolver


@pytest.mark.parametrize(
    ("driver_name", "launcher_args"),
    [
        ("acp", acp.ISOLATED_MCP_STDIO_LAUNCHER_ARGS),
        ("claude_code", claude_code.ISOLATED_MCP_STDIO_LAUNCHER_ARGS),
        ("codex", codex.ISOLATED_MCP_STDIO_LAUNCHER_ARGS),
        ("pi", pi.ISOLATED_MCP_STDIO_LAUNCHER_ARGS),
    ],
)
def test_mcp_stdio_launcher_real_subprocess_startup_and_env_isolation(
    tmp_path: Path,
    driver_name: str,
    launcher_args: tuple[str, ...],
) -> None:
    payload_var = f"ARCREEL_MCP_STDIO_PAYLOAD_SMOKE_{driver_name.upper()}"
    probe_code = (
        "import json, os; "
        "print(json.dumps({"
        "'cwd': os.getcwd(), "
        "'custom': os.environ.get('THIRD_PARTY_CUSTOM_VAR'), "
        "'has_api_token': 'ARCREEL_API_TOKEN' in os.environ, "
        "'has_openai_key': 'OPENAI_API_KEY' in os.environ"
        "}))"
    )
    payload = {
        "command": sys.executable,
        "args": ["-c", probe_code],
        "cwd": str(tmp_path),
        "env": {"THIRD_PARTY_CUSTOM_VAR": "visible-to-mcp"},
    }
    env = {
        **os.environ,
        payload_var: base64.urlsafe_b64encode(json.dumps(payload).encode()).decode("ascii"),
        "ARCREEL_API_TOKEN": "secret-arcreel-token",
        "OPENAI_API_KEY": "secret-openai-key",
    }

    completed = subprocess.run(
        [sys.executable, *launcher_args, "--payload-env", payload_var],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "ModuleNotFoundError" not in completed.stderr
    assert "ImportError" not in completed.stderr
    observed = json.loads(completed.stdout.strip())
    assert Path(observed["cwd"]).resolve() == tmp_path.resolve()
    assert observed["custom"] == "visible-to-mcp"
    assert observed["has_api_token"] is False
    assert observed["has_openai_key"] is False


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
        role="review",
    )
    host = SessionMCPHost(
        registry=registry,
        services_factory=lambda _grant: Services(
            projects=pm,
            workflow_planner=WorkflowPlanner(pm),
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
    assert tool_names == set(REVIEW_ROLE_TOOL_IDS)
