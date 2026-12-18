import asyncio
import os
import shlex

import pytest

from lib.agent import cli_lifecycle
from server.agent_runtime.cli_manager import CliLifecycleManager
from server.agent_runtime.process_env import build_claude_cli_env, build_third_party_mcp_env


@pytest.mark.skipif(os.name == "nt", reason="POSIX env shebang")
async def test_login_shell_node_available_to_claude_version_probe(tmp_path, monkeypatch):
    service = tmp_path / "service"
    login = tmp_path / "login"
    service.mkdir()
    login.mkdir()
    cli = login / "claude"
    cli.write_text("#!/usr/bin/env node\n")
    node = login / "node"
    node.write_text("#!/bin/sh\necho 'fixture version'\n")
    cli.chmod(0o755)
    node.chmod(0o755)
    shell = tmp_path / "login-shell"
    login_path = os.pathsep.join(map(str, [login, service, login]))
    shell.write_text(f"#!/bin/sh\nprintf '%s' {shlex.quote(login_path)}\n")
    shell.chmod(0o755)
    try:
        with monkeypatch.context() as host:
            host.setenv("SHELL", str(shell))
            host.setenv("PATH", str(service))
            host.delenv("ARCREEL_CLAUDE_CLI_PATH", raising=False)
            await asyncio.to_thread(cli_lifecycle.get_login_shell_path, force_refresh=True)

            status = await CliLifecycleManager(data_root=tmp_path / "data").get_engine_status("claude_code")
            assert status.resolved_path == str(cli)
            assert status.version == "fixture version"
            assert build_claude_cli_env()["PATH"].split(os.pathsep) == [str(service), str(login)]
            assert build_third_party_mcp_env()["PATH"] == str(service)
    finally:
        await asyncio.to_thread(cli_lifecycle.get_login_shell_path, force_refresh=True)
