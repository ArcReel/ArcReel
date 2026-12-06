"""Ultra-thin stdio-to-HTTP bridge for external engines that only support stdio MCP.

Reads ``ARCREEL_SESSION_MCP_URL`` (must be loopback) and ``ARCREEL_SESSION_MCP_TOKEN`` from
process environment (never via CLI argv so process listings cannot leak credentials) and proxies
stdio MCP requests to the session-scoped loopback Streamable HTTP endpoint using
``Authorization: Bearer <token>``.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlparse

import httpx
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from mcp.server import Server
from mcp.server.stdio import stdio_server

from server.session_mcp import is_loopback_client_host

ENV_SESSION_MCP_URL = "ARCREEL_SESSION_MCP_URL"
ENV_SESSION_MCP_TOKEN = "ARCREEL_SESSION_MCP_TOKEN"


def validate_loopback_mcp_url(url: str) -> str:
    """Validate that the target MCP URL is HTTP on a loopback address with no embedded credentials."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"unsupported session MCP scheme: {parsed.scheme!r}")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("session MCP URL must not contain credentials, query params, or fragments")
    if not is_loopback_client_host(parsed.hostname):
        raise ValueError(f"session MCP stdio bridge refuses non-loopback target host: {parsed.hostname!r}")
    return url.strip()


def build_stdio_bridge_server(remote_session: ClientSession) -> Server:
    """Build a thin MCP ``Server`` that proxies ``list_tools`` and ``call_tool`` to ``remote_session``."""
    server = Server("arcreel-stdio-bridge", version="1.0.0")

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        listed = await remote_session.list_tools()
        return list(listed.tools)

    @server.call_tool(validate_input=False)
    async def call_tool(tool_name: str, arguments: dict[str, Any]) -> types.CallToolResult:
        return await remote_session.call_tool(tool_name, arguments)

    return server


async def run_stdio_bridge(
    *,
    url: str,
    bearer_token: str,
    http_client: httpx.AsyncClient | None = None,
) -> None:
    """Connect to the loopback Streamable HTTP MCP server and serve MCP over stdio."""
    validated_url = validate_loopback_mcp_url(url)
    if not bearer_token.strip():
        raise ValueError("session MCP bearer token must be non-empty")

    headers = {"Authorization": f"Bearer {bearer_token.strip()}"}
    if http_client is not None:
        async with (
            streamable_http_client(validated_url, http_client=http_client) as (http_read, http_write, _),
            ClientSession(http_read, http_write) as remote_session,
        ):
            await remote_session.initialize()
            bridge = build_stdio_bridge_server(remote_session)
            async with stdio_server() as (stdio_read, stdio_write):
                await bridge.run(stdio_read, stdio_write, bridge.create_initialization_options())
        return

    async with (
        httpx.AsyncClient(headers=headers, timeout=httpx.Timeout(60.0, read=None)) as client,
        streamable_http_client(validated_url, http_client=client) as (http_read, http_write, _),
        ClientSession(http_read, http_write) as remote_session,
    ):
        await remote_session.initialize()
        bridge = build_stdio_bridge_server(remote_session)
        async with stdio_server() as (stdio_read, stdio_write):
            await bridge.run(stdio_read, stdio_write, bridge.create_initialization_options())


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ArcReel loopback session MCP stdio-to-HTTP bridge")
    parser.add_argument("--url", default=None, help="Loopback session MCP URL (defaults to ARCREEL_SESSION_MCP_URL)")
    args = parser.parse_args(argv)

    url = args.url or os.environ.get(ENV_SESSION_MCP_URL, "")
    token = os.environ.get(ENV_SESSION_MCP_TOKEN, "")
    if not url or not token:
        print(
            f"Missing {ENV_SESSION_MCP_URL} or {ENV_SESSION_MCP_TOKEN} environment variable",
            file=sys.stderr,
        )
        return 2
    asyncio.run(run_stdio_bridge(url=url, bearer_token=token))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
