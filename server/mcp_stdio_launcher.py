"""Env-sanitizing stdio launcher for user-configured third-party MCP servers.

Strips ``ARCREEL_API_TOKEN``, internal ``ARCREEL_*`` tokens, host DB/auth secrets, and all
media provider secrets before exec'ing the target stdio MCP server command.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import platform
import shutil
import subprocess
import sys

from server.agent_runtime.process_env import build_third_party_mcp_env


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="server.mcp_stdio_launcher")
    parser.add_argument("--payload-env", required=True)
    args = parser.parse_args(argv)
    try:
        payload = json.loads(base64.urlsafe_b64decode(os.environ[args.payload_env]))
        cmd = [payload["command"], *payload["args"]]
        clean_env = build_third_party_mcp_env(payload["env"], host_env=os.environ)
        target_cwd = payload["cwd"]
    except (KeyError, TypeError, ValueError):
        sys.stderr.write("server.mcp_stdio_launcher: invalid launch configuration\n")
        return 2
    if target_cwd:
        os.chdir(target_cwd)
        clean_env["PWD"] = target_cwd

    if platform.system() != "Windows":
        os.execvpe(cmd[0], cmd, clean_env)
    if not os.path.isabs(cmd[0]):
        executable = shutil.which(cmd[0], path=clean_env.get("PATH", os.defpath))
        if executable is None:
            sys.stderr.write("server.mcp_stdio_launcher: configured executable not found\n")
            return 127
        cmd[0] = os.path.abspath(executable)
    completed = subprocess.run(cmd, env=clean_env, check=False)
    return int(completed.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
