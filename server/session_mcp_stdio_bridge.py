"""Ultra-thin stdio-to-HTTP bridge for external engines that only support stdio MCP.

Reads ``ARCREEL_SESSION_MCP_URL`` (must be loopback) and ``ARCREEL_SESSION_MCP_TOKEN`` from
process environment (never via CLI argv so process listings cannot leak credentials) and proxies
stdio MCP requests to the session-scoped loopback Streamable HTTP endpoint using
``Authorization: Bearer <token>``.
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import os
import sys
from collections.abc import Sequence
from urllib.parse import urlparse

import httpx2
from mcp import Client, types
from mcp.client.streamable_http import streamable_http_client
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server

ENV_SESSION_MCP_URL = "ARCREEL_SESSION_MCP_URL"
ENV_SESSION_MCP_TOKEN = "ARCREEL_SESSION_MCP_TOKEN"


def is_loopback_client_host(host: str | None) -> bool:
    if not host:
        return False
    cleaned = host.strip().lower()
    if cleaned in {"localhost"}:
        return True
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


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


def build_stdio_bridge_server(remote_session: Client) -> Server:
    """Build a thin MCP ``Server`` that proxies ``list_tools`` and ``call_tool`` to ``remote_session``."""

    async def list_tools(
        _ctx: ServerRequestContext, params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        return await remote_session.list_tools(cursor=params.cursor if params else None)

    async def call_tool(ctx: ServerRequestContext, params: types.CallToolRequestParams) -> types.CallToolResult:
        return await remote_session.call_tool(params.name, params.arguments, meta=ctx.meta)

    return Server("arcreel-stdio-bridge", version="1.0.0", on_list_tools=list_tools, on_call_tool=call_tool)


async def run_stdio_bridge(*, url: str, bearer_token: str) -> None:
    """Connect to the loopback Streamable HTTP MCP server and serve MCP over stdio."""
    validated_url = validate_loopback_mcp_url(url)
    if not bearer_token.strip():
        raise ValueError("session MCP bearer token must be non-empty")

    headers = {"Authorization": f"Bearer {bearer_token.strip()}"}
    ssl_context = await asyncio.to_thread(httpx2.create_ssl_context, trust_env=False)
    async with (
        httpx2.AsyncClient(
            headers=headers,
            timeout=httpx2.Timeout(60.0, read=None),
            trust_env=False,
            verify=ssl_context,
        ) as client,
        Client(streamable_http_client(validated_url, http_client=client)) as remote_session,
    ):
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
