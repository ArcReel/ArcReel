import asyncio
import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from lib.agent import cli_lifecycle
from lib.infra.app_data_dir import bind_app_data_dir
from lib.infra.ffmpeg import ffmpeg_executable
from server.agent_runtime.cli_manager import CliLifecycleManager
from server.agent_runtime.process_env import build_agent_cli_env, build_third_party_mcp_env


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
            assert build_agent_cli_env()["PATH"].split(os.pathsep)[:2] == [str(service), str(login)]
            assert build_third_party_mcp_env()["PATH"] == str(service)
    finally:
        await asyncio.to_thread(cli_lifecycle.get_login_shell_path, force_refresh=True)


def test_agent_runs_bundled_ffmpeg_without_system_install(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(cli_lifecycle, "get_login_shell_path", lambda: "")
    with bind_app_data_dir(tmp_path):
        env = build_agent_cli_env()
        command = shutil.which("ffmpeg", path=env["PATH"])
        assert command is not None
        shim = Path(command)
        assert shim.is_relative_to(tmp_path)
        assert build_agent_cli_env()["PATH"] == env["PATH"]
        result = subprocess.run(
            [command if os.name == "nt" else "ffmpeg", "-version"], env=env, capture_output=True, check=True
        )
        assert result.stdout.startswith(b"ffmpeg version")
        system = tmp_path / shim.name
        shutil.copy2(ffmpeg_executable(), system)
        assert shutil.which("ffmpeg", path=build_agent_cli_env()["PATH"]) == str(system)
        system.unlink()
        monkeypatch.setattr(
            "server.agent_runtime.process_env.ensure_agent_ffmpeg",
            lambda _dir: (_ for _ in ()).throw(PermissionError("locked")),
        )
        assert shutil.which("ffmpeg", path=build_agent_cli_env()["PATH"]) == str(shim)
