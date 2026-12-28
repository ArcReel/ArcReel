"""Streamable-HTTP adapter for ArcReel's host-independent tools."""

import asyncio
import time
from collections import OrderedDict
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Any

from fastapi.responses import PlainTextResponse
from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.context import CallNext, HandlerResult, ServerMiddleware, ServerRequestContext
from mcp.server.subscriptions import InMemorySubscriptionBus, ToolsListChanged
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS, CallToolResult, Tool
from pydantic import AnyHttpUrl, ValidationError
from starlette.applications import Starlette
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from lib.agent.memory_facts import FactStore
from lib.db.base import DEFAULT_USER_ID
from lib.project.project_manager import ProjectManager, get_project_manager
from lib.script.source_loader import SourceLoader
from lib.telemetry.client import telemetry
from lib.telemetry.normalize import normalize_mcp_client_name
from server.agent_toolset.agent_memory import MEMORY_TOOL_NAMES
from server.agent_toolset.media_evaluation import EVALUATE_MEDIA, evaluation_schema, supports_media_evaluation
from server.agent_toolset.remote import (
    PROJECT_PROPERTY,
    RemoteMcpCallObservation,
    remote_mcp_call_observation,
    remote_tools,
)
from server.agent_toolset.toolset import AGENT_TOOLSET
from server.http.auth import API_KEY_PREFIX
from server.http.auth import verify_api_key as default_verify_api_key
from server.services.decision_service import active_target
from server.services.media.material_upload import fingerprint
from server.services.runtime import Services

_UNPUBLISHED_ISSUER_URL = AnyHttpUrl("http://localhost/")

_MAX_REQUEST_BODY_BYTES = SourceLoader.DEFAULT_MAX_BYTES * 6 + 1024 * 1024
_CLIENT_CACHE_MAX = 64
_CLIENT_INFO_META_KEY = "io.modelcontextprotocol/clientInfo"
_DECLARED_REMOTE_TOOLS = frozenset(decl.name for decl in AGENT_TOOLSET)


tool_changes = InMemorySubscriptionBus()
_pending_notifications: set[asyncio.Task[None]] = set()


def notify_tools_changed() -> None:
    task = asyncio.create_task(tool_changes.publish(ToolsListChanged()))
    _pending_notifications.add(task)
    task.add_done_callback(_pending_notifications.discard)


async def adapt_evaluation_tool(tools: list[Tool], *, remote: bool) -> None:
    for index, tool in enumerate(tools):
        if tool.name != EVALUATE_MEDIA.name:
            continue
        model = await active_target()
        if model is None or not supports_media_evaluation(model.capabilities):
            tools.pop(index)
            return
        details, schema = evaluation_schema(model.capabilities)
        if remote:
            schema = {
                **schema,
                "properties": {"project": PROJECT_PROPERTY, **schema["properties"]},
                "required": ["project", *schema["required"]],
            }
        tools[index] = tool.model_copy(update={"description": f"{tool.description}{details}", "input_schema": schema})
        return


def _remember_lru[K](cache: OrderedDict[K, str], key: K, value: str) -> None:
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > _CLIENT_CACHE_MAX:
        cache.popitem(last=False)


def _client_info_name(ctx: ServerRequestContext[Any, Any]) -> str | None:
    if isinstance(ctx.meta, Mapping):
        meta_info = ctx.meta.get(_CLIENT_INFO_META_KEY)
        if isinstance(meta_info, Mapping) and isinstance(meta_info.get("name"), str):
            return meta_info["name"]
    if isinstance(ctx.params, Mapping):
        param_info = ctx.params.get("clientInfo")
        if isinstance(param_info, Mapping) and isinstance(param_info.get("name"), str):
            return param_info["name"]
    return None


def _build_remote_observation_middleware() -> ServerMiddleware[Any]:
    by_token_ua: OrderedDict[tuple[str, str], str] = OrderedDict()
    by_token: OrderedDict[str, str] = OrderedDict()

    async def observe(ctx: ServerRequestContext[Any, Any], call_next: CallNext) -> HandlerResult:
        headers = getattr(ctx.request, "headers", None)
        user_agent = headers.get("user-agent") if headers is not None else None
        vendor_client = headers.get("x-anthropic-client") if headers is not None else None
        token = get_access_token()
        token_fp = fingerprint(token.token) if token is not None else None

        raw_client = _client_info_name(ctx)
        resolved = normalize_mcp_client_name(raw_client) if raw_client is not None else None

        if ctx.method != "tools/call":
            result = await call_next(ctx)
            if resolved and resolved != "unknown" and token_fp is not None:
                _remember_lru(by_token_ua, (token_fp, user_agent or ""), resolved)
                _remember_lru(by_token, token_fp, resolved)
            return result

        explicit_client = resolved if resolved and resolved != "unknown" else None
        if explicit_client is None:
            from_vendor = normalize_mcp_client_name(vendor_client=vendor_client)
            cached_exact = by_token_ua.get((token_fp, user_agent or "")) if token_fp is not None else None
            from_ua = normalize_mcp_client_name(user_agent=user_agent)
            cached_token = by_token.get(token_fp) if token_fp is not None else None
            resolved = (
                (from_vendor if from_vendor != "unknown" else None)
                or cached_exact
                or (from_ua if from_ua != "unknown" else None)
                or cached_token
                or "unknown"
            )
        else:
            resolved = explicit_client

        obs = RemoteMcpCallObservation(client_name=resolved)
        reset_token = remote_mcp_call_observation.set(obs)
        started = time.monotonic()
        try:
            result = await call_next(ctx)
        except Exception as exc:
            if not obs.recorded:
                raw_tool = ctx.params.get("name") if isinstance(ctx.params, Mapping) else None
                known = isinstance(raw_tool, str) and raw_tool in _DECLARED_REMOTE_TOOLS
                tool_name = raw_tool if isinstance(raw_tool, str) and known else "__unknown__"
                is_invalid_params = isinstance(exc, ValidationError) or (
                    isinstance(exc, MCPError) and exc.error.code == INVALID_PARAMS
                )
                error_code = (
                    "invalid_params" if is_invalid_params else ("unexpected_error" if known else "unknown_tool")
                )
                telemetry.record_mcp_tool(
                    tool_name,
                    ok=False,
                    error_code=error_code,
                    duration_ms=round((time.monotonic() - started) * 1000),
                    client_name=resolved,
                )
            raise
        finally:
            remote_mcp_call_observation.reset(reset_token)

        if explicit_client is not None and token_fp is not None:
            _remember_lru(by_token_ua, (token_fp, user_agent or ""), explicit_client)
            _remember_lru(by_token, token_fp, explicit_client)

        if not obs.recorded:
            is_error = (isinstance(result, CallToolResult) and result.is_error) or (
                isinstance(result, Mapping) and result.get("isError") is True
            )
            if is_error:
                raw_tool = ctx.params.get("name") if isinstance(ctx.params, Mapping) else None
                known = isinstance(raw_tool, str) and raw_tool in _DECLARED_REMOTE_TOOLS
                tool_name = raw_tool if isinstance(raw_tool, str) and known else "__unknown__"
                telemetry.record_mcp_tool(
                    tool_name,
                    ok=False,
                    error_code="invalid_params" if known else "unknown_tool",
                    duration_ms=round((time.monotonic() - started) * 1000),
                    client_name=resolved,
                )
        return result

    return observe


class ArcApiKeyVerifier(TokenVerifier):
    """Bridge MCP Bearer auth to ArcReel's existing API Key verifier."""

    def __init__(
        self, verify_api_key: Callable[[str], Awaitable[dict[str, Any] | None]] = default_verify_api_key
    ) -> None:
        self._verify_api_key = verify_api_key

    async def verify_token(self, token: str) -> AccessToken | None:
        if not token.startswith(API_KEY_PREFIX):
            return None
        payload = await self._verify_api_key(token)
        if payload is None:
            return None
        return AccessToken(token=token, client_id=payload["sub"], scopes=["arcreel"])


def build_remote_mcp_server(
    *,
    projects: ProjectManager | None = None,
    services: Services | None = None,
    token_verifier: TokenVerifier | None = None,
) -> MCPServer:
    """Build one restart-safe MCP server instance for the host lifespan."""
    if services is not None:
        if projects is not None and projects.data_root.resolve() != services.projects.data_root.resolve():
            raise ValueError("projects 与 services.projects 必须属于同一项目根")
        projects = services.projects
    else:
        projects = projects or get_project_manager()
        services = Services.defaults(projects)

    # Remote discovery has no project binding. Each invocation checks both switches.
    memory = FactStore(projects.layout.user_memory_dir(DEFAULT_USER_ID))

    class RemoteServer(MCPServer):
        async def list_tools(self) -> list[Tool]:
            tools = await super().list_tools()
            await adapt_evaluation_tool(tools, remote=True)
            if await asyncio.to_thread(memory.enabled):
                return tools
            return [tool for tool in tools if tool.name not in MEMORY_TOOL_NAMES]

    server = RemoteServer(
        "arcreel",
        subscriptions=tool_changes,
        tools=remote_tools(AGENT_TOOLSET, projects=projects, services=services),
        token_verifier=token_verifier or ArcApiKeyVerifier(),
        # ArcReel 只认静态 arc- API Key，没有 OAuth 授权服务器（ADR 0027），不声明 RFC 9728
        # 受保护资源元数据：MCP 规范要求元数据至少列出一个授权服务器，声明了只会把发现型客户端
        # 引进注定失败的 OAuth 流程。不设 resource_server_url 时 401 只回普通 Bearer challenge；
        # issuer_url 是 SDK 必填字段，仅在注册授权路由或声明元数据时才会对外出现，这里两者都不发生。
        auth=AuthSettings(
            issuer_url=_UNPUBLISHED_ISSUER_URL,
            resource_server_url=None,
            required_scopes=["arcreel"],
        ),
    )
    server.middleware.append(_build_remote_observation_middleware())
    return server


def remote_mcp_app(server: MCPServer) -> Starlette:
    return server.streamable_http_app(
        stateless_http=True,
        streamable_http_path="/",
        json_response=False,
        max_request_body_size=_MAX_REQUEST_BODY_BYTES,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


class RemoteMCPHost:
    """Stable ASGI mount whose one-shot SDK manager is rebuilt per host lifespan."""

    def __init__(self, server_factory: Callable[[], MCPServer] = build_remote_mcp_server) -> None:
        self._server_factory = server_factory
        self._app: Any | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self._app is None:
            await PlainTextResponse("MCP server is not running", status_code=503)(scope, receive, send)
            return
        await self._app(scope, receive, send)

    @asynccontextmanager
    async def run(self) -> AsyncGenerator[None]:
        server = self._server_factory()
        child_app = remote_mcp_app(server)
        async with server.session_manager.run():
            self._app = child_app
            try:
                yield
            finally:
                self._app = None


remote_mcp_host = RemoteMCPHost()

REMOTE_MCP_PATH = "/mcp"


class _MountPrefixEndpoint:
    """把挂载前缀本身（无末尾斜杠）按 Mount 的子作用域交给同一子应用，代替 307 重定向。

    与 Starlette ``Mount`` 一致：``path`` 保留完整路径，只把前缀并入 ``root_path``，子应用经
    ``get_route_path`` 自行去掉前缀；``path`` 若改成 ``"/"``，会和 ``Mount`` 的子作用域不一致。
    """

    def __init__(self, prefix: str, app: ASGIApp) -> None:
        self._prefix = prefix
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        root_path = scope.get("root_path", "")
        child_scope = {
            **scope,
            "app_root_path": scope.get("app_root_path", root_path),
            "root_path": root_path + self._prefix,
            "path": scope["path"] + "/",
        }
        if "raw_path" in scope:
            child_scope["raw_path"] = scope["raw_path"] + b"/"
        await self._app(child_scope, receive, send)


def mount_remote_mcp(app: Starlette, mcp_app: ASGIApp) -> None:
    """把远程 MCP 端点挂到 ``/mcp``。

    MCP 规范以无末尾斜杠的 ``/mcp`` 为端点的规范形式，这里直接处理而不回 307：部分客户端不跟随
    POST 重定向，反向代理子路径部署下相对 ``Location`` 也会跳出前缀。``/mcp/`` 保留为兼容入口。
    """
    app.router.routes.extend(
        [
            Route(REMOTE_MCP_PATH, _MountPrefixEndpoint(REMOTE_MCP_PATH, mcp_app), include_in_schema=False),
            Mount(REMOTE_MCP_PATH, mcp_app),
        ]
    )


__all__ = [
    "REMOTE_MCP_PATH",
    "ArcApiKeyVerifier",
    "RemoteMCPHost",
    "build_remote_mcp_server",
    "mount_remote_mcp",
    "remote_mcp_app",
    "remote_mcp_host",
]
