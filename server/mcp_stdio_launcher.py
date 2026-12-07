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
import subprocess
import sys

from server.agent_runtime.process_env import build_third_party_mcp_env


def _decode_env_payload(raw: str | None) -> dict[str, str]:
    if not raw or not raw.strip():
        return {}
    decoded = base64.urlsafe_b64decode(raw.strip().encode("ascii")).decode("utf-8")
    data = json.loads(decoded)
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items() if isinstance(k, str)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="server.mcp_stdio_launcher")
    parser.add_argument("--payload-env", default="", help="Env var holding base64 JSON env map for this MCP server")
    parser.add_argument("--cwd", default="", help="Optional working directory for the MCP server")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)

    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        sys.stderr.write("server.mcp_stdio_launcher: missing target command\n")
        return 2

    configured_env = _decode_env_payload(os.environ.get(args.payload_env)) if args.payload_env else {}
    clean_env = build_third_party_mcp_env(configured_env, host_env=os.environ)

    target_cwd = args.cwd.strip() or None
    if target_cwd:
        os.chdir(target_cwd)
        clean_env["PWD"] = target_cwd

    if platform.system() != "Windows":
        os.execvpe(cmd[0], cmd, clean_env)
    completed = subprocess.run(cmd, env=clean_env, check=False)
    return int(completed.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
