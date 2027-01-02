"""Session-scoped loopback Streamable HTTP MCP server for embedded agent engines.

Replaces the legacy in-process Python SDK MCP transport with a loopback-only Streamable HTTP
endpoint authenticated via revocable ``Authorization: Bearer arcreel-sess-...`` headers (never
putting tokens in the URL path). Each token binds ``(session_id, project_name, data_root,
user_id, role, parent_session_id, parent_tool_call_id)`` on the server side so embedded tool
calls never pass ``project``, unscoped tool admission is enforced centrally, and child sessions physically cannot invoke
``delegate_task``.
"""

import asyncio
import contextlib
import contextvars
import hashlib
import json
import logging
import secrets
import socket
import threading
import time
import uuid
from collections.abc import AsyncGenerator, Callable, Generator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, Literal

import uvicorn
from mcp import types
from mcp.server import Server, ServerRequestContext
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.subscriptions import ListenHandler
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from lib.agent.memory_facts import SessionMemory
from lib.db.base import DEFAULT_USER_ID
from lib.i18n import DEFAULT_LOCALE
from lib.infra.data_root_layout import DataRootLayout
from lib.project.project_manager import ProjectManager, get_project_manager
from lib.project.project_migration_failure import load_migration_verdict
from lib.script.script_skeleton import SKELETONS, resolve_declared_kind
from lib.script.source_loader import SourceLoader
from lib.telemetry.client import telemetry
from lib.telemetry.normalize import normalize_mcp_client_name
from server.agent_runtime.authorization import ORCHESTRATION_RISKS, SessionPermissions
from server.agent_runtime.delegation import (
    DELEGATE_TASK_TOOL_NAME,
    DelegatedTaskOrchestrator,
    DelegateTaskRequest,
    delegate_task_summary,
)
from server.agent_runtime.session_models import load_project_modes
from server.agent_toolset.agent_memory import MEMORY_TOOL_NAMES
from server.agent_toolset.declaration import (
    AgentToolDeclaration,
    ToolDeclaration,
    UnscopedToolDeclaration,
    invalid_request_problem,
    invoke_declaration,
    invoke_unscoped_declaration,
    request_json_schema,
    validation_error_detail,
)
from server.agent_toolset.envelope import encode_outcome, json_value
from server.agent_toolset.toolset import (
    AGENT_TOOLSET,
    READ_ONLY_TOOL_IDS,
    SESSION_ALLOWED_TOOL_IDS,
    SESSION_DENIED_TOOL_IDS,
    is_session_allowed,
    tool_risk,
)
from server.mcp.remote_mcp import adapt_evaluation_tool, tool_changes
from server.mcp.session_mcp_stdio_bridge import is_loopback_client_host
from server.mcp.tool_metadata import risk_description, tool_annotations, tool_description
from server.mcp.tool_result import mcp_call_result
from server.services.episodes.script_editing import SHOT_INPUT_BY_KIND, PatchEpisodeScriptRequest
from server.services.runtime import CallerContext, ProjectScope, Services, ToolOutcome, ToolProblem

logger = logging.getLogger(__name__)

SESSION_MCP_PATH = "/mcp"
SESSION_TOKEN_PREFIX = "arcreel-sess-"
_MAX_REQUEST_BODY_BYTES = SourceLoader.DEFAULT_MAX_BYTES * 6 + 1024 * 1024


class _CapabilitiesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    search: str | None = None


class _TaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str = Field(min_length=1)


_ORCHESTRATION_TOOLS = {
    DELEGATE_TASK_TOOL_NAME: (
        DelegateTaskRequest,
        "单层委派，默认继承父会话。用 orchestrator_capabilities 选目标。async 完成后唤醒，wait 等待摘要。",
    ),
    "orchestrator_capabilities": (
        _CapabilitiesRequest,
        "列出可委派的 Agent、供应商、模型与权限档位。用 search 缩小范围。",
    ),
    "task_status": (_TaskRequest, "查看本会话的委派任务。异步完成后自动唤醒，无需轮询。"),
    "task_cancel": (_TaskRequest, "停止本会话的委派任务。重复取消返回终态。"),
}


SessionRole = Literal["main", "general"]


@dataclass(frozen=True, slots=True)
class SessionMCPTokenGrant:
    """Server-side identity & capability scope bound to one revocable session bearer token."""

    token_hash: str
    session_id: str
    project_name: str
    data_root: Path
    user_id: str
    role: SessionRole
    permissions: SessionPermissions
    parent_session_id: str | None = None
    parent_tool_call_id: str | None = None
    created_at: float = 0.0
    locale: str = DEFAULT_LOCALE
    engine_kind: str = "unknown"

    @property
    def allow_delegate(self) -> bool:
        return self.role == "main" and self.parent_session_id is None


@dataclass(frozen=True, slots=True)
class IssuedSessionToken:
    token: str
    grant: SessionMCPTokenGrant


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class SessionMCPTokenRegistry:
    """In-memory revocable bearer token registry storing only SHA-256 digests."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._by_hash: dict[str, SessionMCPTokenGrant] = {}
        self._hashes_by_session: dict[str, set[str]] = {}

    def issue(
        self,
        *,
        session_id: str,
        project_name: str,
        data_root: Path,
        user_id: str = DEFAULT_USER_ID,
        role: SessionRole = "main",
        locale: str = DEFAULT_LOCALE,
        parent_session_id: str | None = None,
        parent_tool_call_id: str | None = None,
        permissions: SessionPermissions | None = None,
        engine_kind: str = "unknown",
    ) -> IssuedSessionToken:
        if not session_id.strip():
            raise ValueError("session_id must be non-empty")
        if not project_name.strip():
            raise ValueError("project_name must be non-empty")
        if str(role) not in ("main", "general"):
            raise ValueError("invalid session role")
        if role == "main" and parent_session_id is not None:
            raise ValueError("child session cannot be issued role='main'")
        token = f"{SESSION_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
        digest = _hash_token(token)
        grant = SessionMCPTokenGrant(
            token_hash=digest,
            permissions=permissions or SessionPermissions(),
            session_id=session_id,
            project_name=project_name,
            data_root=Path(data_root),
            user_id=user_id,
            role=role,
            parent_session_id=parent_session_id,
            parent_tool_call_id=parent_tool_call_id,
            created_at=time.monotonic(),
            locale=locale,
            engine_kind=engine_kind,
        )
        with self._lock:
            if grant.permissions.parent:
                grant.permissions.parent.children.add(session_id)
            self._by_hash[digest] = grant
            self._hashes_by_session.setdefault(session_id, set()).add(digest)
        return IssuedSessionToken(token=token, grant=grant)

    def resolve(self, token: str) -> SessionMCPTokenGrant | None:
        if not token.startswith(SESSION_TOKEN_PREFIX):
            return None
        digest = _hash_token(token)
        with self._lock:
            return self._by_hash.get(digest)

    def revoke(self, token: str) -> bool:
        if not token:
            return False
        digest = _hash_token(token)
        with self._lock:
            grant = self._by_hash.pop(digest, None)
            if grant is None:
                return False
            grant.permissions.close(grant.session_id)
            hashes = self._hashes_by_session.get(grant.session_id)
            if hashes is not None:
                hashes.discard(digest)
                if not hashes:
                    self._hashes_by_session.pop(grant.session_id, None)
            return True

    def revoke_session(self, session_id: str) -> int:
        with self._lock:
            hashes = self._hashes_by_session.pop(session_id, None)
            if not hashes:
                return 0
            removed = 0
            for digest in hashes:
                if grant := self._by_hash.pop(digest, None):
                    grant.permissions.close(grant.session_id)
                    removed += 1
            return removed

    def revoke_all(self) -> int:
        with self._lock:
            count = len(self._by_hash)
            for grant in self._by_hash.values():
                grant.permissions.close(grant.session_id)
            self._by_hash.clear()
            self._hashes_by_session.clear()
            return count


_CURRENT_SESSION_GRANT: contextvars.ContextVar[SessionMCPTokenGrant | None] = contextvars.ContextVar(
    "arcreel_session_mcp_grant", default=None
)


def is_loopback_host_header(host_header: str | None) -> bool:
    """Validate ``Host`` header against loopback hostnames/IPs to block DNS rebinding."""
    if not host_header:
        return False
    raw = host_header.strip()
    if raw.startswith("["):
        end = raw.find("]")
        if end == -1:
            return False
        host = raw[1:end]
        rest = raw[end + 1 :]
        if rest and not (rest.startswith(":") and rest[1:].isdigit()):
            return False
    else:
        host, sep, port = raw.partition(":")
        if sep and not port.isdigit():
            return False
    return is_loopback_client_host(host)


def _extract_bearer_token(headers: Headers) -> str | None:
    auth = headers.get("authorization")
    if not auth:
        return None
    scheme, _, credential = auth.strip().partition(" ")
    if scheme.lower() != "bearer" or not credential.strip():
        return None
    return credential.strip()


def _compact_input_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Compact Pydantic tool schemas for discovery, keeping field guidance and validation constraints."""
    definitions = schema.pop("$defs", {})
    used: dict[str, Any] = {}

    def compact(node: dict[str, Any]) -> None:
        # Each discriminated operation already declares its own op. Inline the variants once.
        if node.pop("discriminator", None):
            node["oneOf"] = [
                definitions[variant["$ref"].removeprefix("#/$defs/")] if variant.keys() == {"$ref"} else variant
                for variant in node["oneOf"]
            ]
        if "$ref" in node:
            name = node["$ref"].removeprefix("#/$defs/")
            if name not in used:
                used[name] = definitions[name]
                compact(used[name])
        if node.get("default") is None:
            node.pop("default", None)
        if "const" in node or "enum" in node:
            node.pop("type", None)
        match node.get("anyOf"):
            case [{"type": str() as kind, **constraints}, {"type": "null"}] if not (
                "enum" in constraints or "const" in constraints
            ):
                del node["anyOf"]
                node.update(constraints, type=[kind, "null"])
        for field in node.get("properties", {}).values():
            compact(field)
        for key in ("items", "additionalProperties"):
            if isinstance(node.get(key), dict):
                compact(node[key])
        for key in ("anyOf", "oneOf", "allOf", "prefixItems"):
            for variant in node.get(key, []):
                compact(variant)

    compact(schema)
    if used:
        schema["$defs"] = used
    return schema


@cache
def patch_episode_script_input_schema(kind: str) -> dict[str, Any]:
    """Narrow the advertised shot union without changing the shared request validator."""
    schema = request_json_schema(PatchEpisodeScriptRequest)
    definitions = schema["$defs"]
    shot_name = SHOT_INPUT_BY_KIND[kind].__name__
    shot_ref = {"$ref": f"#/$defs/{shot_name}"}
    operations = schema["properties"]["operations"]["items"]["discriminator"]["mapping"]

    def properties(op: str) -> dict[str, Any]:
        return definitions[operations[op].removeprefix("#/$defs/")]["properties"]

    for op, field in (("append", "items"), ("replace", "items"), ("split", "parts")):
        properties(op)[field]["items"] = shot_ref
    item = properties("insert")["item"]
    del item["anyOf"]
    item.update(shot_ref)

    update_node = definitions[operations["update"].removeprefix("#/$defs/")]
    update = update_node["properties"]
    update["id"]["description"] = f"要修改的条目 {SKELETONS[kind].id_field}"
    update["fields"]["description"] = "只传要修改的字段。模型填供应商/模型，null 恢复继承。"
    update_node["anyOf"] = [{"required": ["fields"]}, {"required": ["replacements"]}]
    shot = definitions[shot_name]["properties"]
    fields = definitions["ShotFields"]
    fields["properties"] = {key: value for key, value in fields["properties"].items() if key in shot}
    fields["minProperties"] = 1
    string_fields = [
        key
        for key, prop in shot.items()
        if prop.get("type") == "string"
        or any(isinstance(branch, dict) and branch.get("type") == "string" for branch in prop.get("anyOf", ()))
    ]
    if "replacements" in update and string_fields:
        for branch in update["replacements"].get("anyOf", ()):
            if isinstance(branch, dict) and branch.get("type") == "object":
                branch["propertyNames"] = {"enum": string_fields}
                branch["minProperties"] = 1
    return _compact_input_schema(schema)


def _declaration_to_mcp_tool(declaration: AgentToolDeclaration) -> types.Tool:
    return types.Tool(
        name=declaration.name,
        description=tool_description(declaration, host="session"),
        annotations=tool_annotations(declaration.risk),
        input_schema=(
            declaration.input_schema
            if declaration.request_model is PatchEpisodeScriptRequest
            else _compact_input_schema(declaration.input_schema)
        ),
        output_schema=(
            declaration.output_model.model_json_schema(mode="serialization")
            if isinstance(declaration, ToolDeclaration) and declaration.output_model
            else None
        ),
    )


def _orchestration_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name=name,
            description=risk_description(ORCHESTRATION_RISKS[name], description),
            annotations=tool_annotations(ORCHESTRATION_RISKS[name]),
            input_schema=_compact_input_schema(request_json_schema(model)),
        )
        for name, (model, description) in _ORCHESTRATION_TOOLS.items()
    ]


def _problem_call_result(problem: ToolProblem) -> types.CallToolResult:
    structured = {"problem": problem.model_dump(mode="json")}
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(structured, ensure_ascii=False))],
        structured_content=structured,
        is_error=True,
    )


ENGINE_TOOL_USE_ID_META_KEYS: tuple[str, ...] = (
    "claudecode/toolUseId",
    "arcreel/toolUseId",
    "codex/toolUseId",
    "openai/toolUseId",
    "callId",
)


def _engine_tool_use_id(meta: types.RequestParamsMeta | None) -> str | None:
    for key in ENGINE_TOOL_USE_ID_META_KEYS:
        raw = (meta or {}).get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return None


def _delegate_outcome_result(outcome: ToolOutcome[Any]) -> types.CallToolResult:
    if outcome.problem is not None:
        return _problem_call_result(outcome.problem)
    assert outcome.value is not None
    if isinstance(outcome.value, dict):
        structured = {"orchestrator_capabilities": outcome.value}
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(structured, ensure_ascii=False))],
            structured_content=structured,
        )
    structured = {"delegated_task": json_value(outcome.value)}
    summary = delegate_task_summary(outcome.value)
    return types.CallToolResult(
        content=[
            types.TextContent(type="text", text=summary),
            types.TextContent(type="text", text=json.dumps(structured, ensure_ascii=False)),
        ],
        structured_content=structured,
        is_error=False,
    )


def _services_for_grant(
    grant: SessionMCPTokenGrant,
    services_factory: Callable[[SessionMCPTokenGrant], Services] | None,
) -> Services:
    if services_factory is not None:
        return services_factory(grant)
    projects = get_project_manager()
    if projects.data_root.resolve() != grant.data_root.resolve():
        projects = ProjectManager(grant.data_root)
    return Services.defaults(projects)


def build_session_mcp_server(
    *,
    declarations: Iterable[AgentToolDeclaration] = AGENT_TOOLSET,
    services_factory: Callable[[SessionMCPTokenGrant], Services] | None = None,
    orchestrator: DelegatedTaskOrchestrator | None = None,
) -> Server:
    """Build the low-level MCP ``Server`` whose tools & scope resolve dynamically per bearer token."""
    declared = {d.name: d for d in declarations}
    session_allowed = {name: d for name, d in declared.items() if is_session_allowed(d)}
    main_tools = [_declaration_to_mcp_tool(d) for d in session_allowed.values()]
    general_tools = list(main_tools)
    if orchestrator is not None:
        main_tools.extend(_orchestration_tools())

    migration_tools = {name for name, d in session_allowed.items() if d.session_policy == "migration_failure"}

    async def migration_failed(grant: SessionMCPTokenGrant) -> bool:
        project = DataRootLayout(grant.data_root).projects_dir / grant.project_name
        return await asyncio.to_thread(load_migration_verdict, project) is not None

    async def memory_tools(grant: SessionMCPTokenGrant) -> frozenset[str]:
        layout = DataRootLayout(grant.data_root)
        memory = SessionMemory(layout, grant.user_id, layout.projects_dir / grant.project_name)
        if not await asyncio.to_thread(memory.enabled):
            return frozenset()
        return MEMORY_TOOL_NAMES if grant.allow_delegate else frozenset({"memory_search"})

    async def list_tools(
        _ctx: ServerRequestContext, _params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        grant = _CURRENT_SESSION_GRANT.get()
        if grant is None:
            return types.ListToolsResult(tools=[])
        tools = main_tools if grant.allow_delegate else general_tools
        hidden = MEMORY_TOOL_NAMES - await memory_tools(grant)
        if migration_tools and not await migration_failed(grant):
            hidden = hidden.union(migration_tools)
        tools = [tool for tool in tools if tool.name not in hidden]
        if "patch_episode_script" in session_allowed:
            project = DataRootLayout(grant.data_root).projects_dir / grant.project_name
            modes = await asyncio.to_thread(load_project_modes, project)
            if modes is not None:
                schema = patch_episode_script_input_schema(resolve_declared_kind(*modes))
                tools = [
                    tool.model_copy(update={"input_schema": schema}) if tool.name == "patch_episode_script" else tool
                    for tool in tools
                ]
        await adapt_evaluation_tool(tools, remote=False)
        return types.ListToolsResult(tools=tools)

    async def call_tool(ctx: ServerRequestContext, params: types.CallToolRequestParams) -> types.CallToolResult:
        started = time.monotonic()
        exec_started = started
        tool_name = params.name
        arguments = params.arguments or {}
        grant = _CURRENT_SESSION_GRANT.get()
        recorded_name = tool_name if (tool_name in declared or tool_name in _ORCHESTRATION_TOOLS) else "__unknown__"
        client_name = normalize_mcp_client_name(grant.engine_kind) if grant is not None else "unknown"

        def finish(
            result: types.CallToolResult,
            *,
            error_code: str | None,
            error_detail: str | None = None,
            duration_ms: int | None = None,
        ) -> types.CallToolResult:
            if duration_ms is None:
                duration_ms = round((time.monotonic() - exec_started) * 1000)
            telemetry.record_mcp_tool(
                recorded_name,
                ok=not result.is_error,
                error_code=error_code,
                error_detail=error_detail,
                duration_ms=duration_ms,
                source="session_mcp",
                client_name=client_name,
            )
            return result

        try:
            if grant is None:
                return finish(
                    _problem_call_result(ToolProblem("unauthorized", "缺少有效的会话级 MCP 令牌")),
                    error_code="unauthorized",
                )

            if (tool_name in MEMORY_TOOL_NAMES and tool_name not in await memory_tools(grant)) or (
                tool_name in migration_tools and not await migration_failed(grant)
            ):
                return finish(
                    _problem_call_result(ToolProblem("tool_not_found", "工具不存在")),
                    error_code="tool_not_found",
                )

            tool_call_id = _engine_tool_use_id(ctx.meta) or f"call-{uuid.uuid4().hex[:16]}"
            caller = CallerContext(
                user_id=grant.user_id,
                source="session_mcp",
                session_id=grant.session_id,
                tool_call_id=tool_call_id,
                input_command=grant.permissions.active_input_command,
                role=grant.role,
                parent_session_id=grant.parent_session_id,
                parent_tool_call_id=grant.parent_tool_call_id,
            )
            scope = ProjectScope(project_name=grant.project_name, data_root=grant.data_root)

            if tool_name in _ORCHESTRATION_TOOLS:
                if not grant.allow_delegate:
                    return finish(
                        _problem_call_result(
                            ToolProblem(
                                "nested_delegation_forbidden",
                                "仅主会话可调用委派工具",
                                action="complete_current_task",
                            )
                        ),
                        error_code="nested_delegation_forbidden",
                    )
                if orchestrator is None:
                    return finish(
                        _problem_call_result(
                            ToolProblem("delegated_runner_unavailable", "当前运行时未启用托管子会话编排")
                        ),
                        error_code="delegated_runner_unavailable",
                    )
                request_model = _ORCHESTRATION_TOOLS[tool_name][0]
                try:
                    parsed = request_model.model_validate(arguments)
                except ValidationError as exc:
                    problem = invalid_request_problem(exc)
                    return finish(
                        _problem_call_result(problem),
                        error_code=problem.code,
                        error_detail=validation_error_detail(request_model, problem),
                    )
                if denial := await grant.permissions.authorize(
                    grant.session_id, tool_call_id, tool_name, arguments, ORCHESTRATION_RISKS[tool_name]
                ):
                    return finish(
                        _problem_call_result(ToolProblem("permission_denied", denial)),
                        error_code="permission_denied",
                        duration_ms=0,
                    )
                exec_started = time.monotonic()
                if isinstance(parsed, DelegateTaskRequest):
                    outcome = await orchestrator.delegate(
                        parsed,
                        scope=scope,
                        caller=caller,
                        parent_permissions=grant.permissions,
                        locale=grant.locale,
                    )
                elif isinstance(parsed, _CapabilitiesRequest):
                    outcome = await orchestrator.capabilities(grant.session_id, grant.permissions.mode, parsed.search)
                elif tool_name == "task_cancel":
                    outcome = await orchestrator.task_cancel(grant.session_id, parsed.task_id)
                else:
                    outcome = await orchestrator.task_status(grant.session_id, parsed.task_id)
                result = _delegate_outcome_result(outcome)
                error_code = (
                    outcome.problem.code if outcome.problem is not None else ("tool_error" if result.is_error else None)
                )
                return finish(result, error_code=error_code)

            if tool_name in SESSION_DENIED_TOOL_IDS or (tool_name in declared and tool_name not in session_allowed):
                return finish(
                    _problem_call_result(
                        ToolProblem(
                            "tool_not_allowed_in_session",
                            f"工具 '{tool_name}' 在已绑定项目的会话级 MCP 中不可调用",
                        )
                    ),
                    error_code="tool_not_allowed_in_session",
                )

            declaration = session_allowed.get(tool_name)
            if declaration is None:
                return finish(
                    _problem_call_result(ToolProblem("tool_not_found", f"工具 '{tool_name}' 不存在")),
                    error_code="tool_not_found",
                )

            risk = tool_risk(tool_name, arguments) or declaration.risk
            if denial := await grant.permissions.authorize(grant.session_id, tool_call_id, tool_name, arguments, risk):
                return finish(
                    _problem_call_result(ToolProblem("permission_denied", denial)),
                    error_code="permission_denied",
                    duration_ms=0,
                )
            exec_started = time.monotonic()
            services = await asyncio.to_thread(_services_for_grant, grant, services_factory)
            if isinstance(declaration, UnscopedToolDeclaration):
                outcome = await invoke_unscoped_declaration(declaration, arguments, caller, services)
            else:
                outcome = await invoke_declaration(declaration, arguments, scope, caller, services)
            envelope = encode_outcome(declaration, outcome)
            result = mcp_call_result(envelope)
            return finish(result, error_code=envelope.error_code, error_detail=envelope.error_detail)
        except Exception:
            telemetry.record_mcp_tool(
                recorded_name,
                ok=False,
                error_code="unexpected_error",
                duration_ms=round((time.monotonic() - exec_started) * 1000),
                source="session_mcp",
                client_name=client_name,
            )
            raise

    return Server(
        "arcreel",
        version="1.0.0",
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        on_subscriptions_listen=ListenHandler(tool_changes),
    )


class _LoopbackAndBearerAuthMiddleware:
    """Enforce loopback-only client + Host header + revocable ``Authorization: Bearer`` auth."""

    def __init__(self, app: ASGIApp, *, registry: SessionMCPTokenRegistry) -> None:
        self._app = app
        self._registry = registry

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        client = scope.get("client")
        client_host = client[0] if isinstance(client, tuple | list) and client else None
        if not is_loopback_client_host(client_host):
            await PlainTextResponse("Loopback access only", status_code=403)(scope, receive, send)
            return

        headers = Headers(scope=scope)
        if headers.get("x-forwarded-for") or headers.get("forwarded"):
            await PlainTextResponse("Forwarded requests are forbidden on loopback MCP", status_code=403)(
                scope, receive, send
            )
            return

        if not is_loopback_host_header(headers.get("host")):
            await PlainTextResponse("Invalid Host header for loopback MCP", status_code=403)(scope, receive, send)
            return

        token = _extract_bearer_token(headers)
        grant = self._registry.resolve(token) if token is not None else None
        if grant is None:
            await JSONResponse(
                {
                    "error": "invalid_token",
                    "error_description": "Missing, invalid, or revoked session MCP bearer token",
                },
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="arcreel-session-mcp"'},
            )(scope, receive, send)
            return

        ctx_token = _CURRENT_SESSION_GRANT.set(grant)
        try:
            await self._app(scope, receive, send)
        finally:
            _CURRENT_SESSION_GRANT.reset(ctx_token)


class _SessionMCPPrefixApp:
    """Route ``/mcp`` and ``/mcp/`` directly to the Streamable HTTP manager without 307 redirects."""

    def __init__(self, manager: StreamableHTTPSessionManager) -> None:
        self._manager = manager

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self._manager.handle_request(scope, receive, send)


class SessionMCPHost:
    """ASGI host for the session-scoped loopback Streamable HTTP MCP endpoint."""

    def __init__(
        self,
        *,
        registry: SessionMCPTokenRegistry | None = None,
        services_factory: Callable[[SessionMCPTokenGrant], Services] | None = None,
        orchestrator: DelegatedTaskOrchestrator | None = None,
        declarations: Iterable[AgentToolDeclaration] = AGENT_TOOLSET,
    ) -> None:
        self.registry = registry or SessionMCPTokenRegistry()
        self._services_factory = services_factory
        self._orchestrator = orchestrator
        self._declarations = tuple(declarations)
        self._asgi_app: ASGIApp | None = None

    def set_orchestrator(self, orchestrator: DelegatedTaskOrchestrator | None) -> None:
        self._orchestrator = orchestrator

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self._asgi_app is None:
            await PlainTextResponse("Session MCP server is not running", status_code=503)(scope, receive, send)
            return
        await self._asgi_app(scope, receive, send)

    @asynccontextmanager
    async def run(self) -> AsyncGenerator[None]:
        mcp_server = build_session_mcp_server(
            declarations=self._declarations,
            services_factory=self._services_factory,
            orchestrator=self._orchestrator,
        )
        manager = StreamableHTTPSessionManager(
            app=mcp_server,
            json_response=False,
            stateless=True,
            max_request_body_size=_MAX_REQUEST_BODY_BYTES,
            security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        endpoint = _SessionMCPPrefixApp(manager)
        router_app = Starlette(
            routes=[
                Route(SESSION_MCP_PATH, endpoint=endpoint, methods=["GET", "POST", "DELETE"]),
                Mount(SESSION_MCP_PATH, app=endpoint),
            ]
        )
        protected_app = _LoopbackAndBearerAuthMiddleware(router_app, registry=self.registry)
        async with manager.run():
            self._asgi_app = protected_app
            try:
                yield
            finally:
                self._asgi_app = None


class _NoSignalUvicornServer(uvicorn.Server):
    """Uvicorn server variant that leaves process signal handling to the main ArcReel app.

    ``uvicorn.Server.serve`` installs its handlers through ``capture_signals``; capturing them here would
    take SIGTERM away from the main app's graceful shutdown until this listener drained its own requests.
    """

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


class SessionMCPLoopbackServer:
    """Dedicated loopback-only HTTP listener (default ``127.0.0.1``) serving :class:`SessionMCPHost`."""

    def __init__(
        self,
        host: SessionMCPHost,
        *,
        bind_host: str = "127.0.0.1",
        bind_port: int = 0,
    ) -> None:
        if not is_loopback_client_host(bind_host):
            raise ValueError(f"SessionMCPLoopbackServer refuses non-loopback bind host: {bind_host!r}")
        self.host = host
        self._bind_host = bind_host.strip().strip("[]")
        self._bind_port = bind_port
        self._bound_port: int | None = None
        self._server: _NoSignalUvicornServer | None = None

    @property
    def port(self) -> int:
        if self._bound_port is None:
            raise RuntimeError("SessionMCPLoopbackServer is not started")
        return self._bound_port

    @property
    def url(self) -> str:
        host = f"[{self._bind_host}]" if ":" in self._bind_host else self._bind_host
        return f"http://{host}:{self.port}{SESSION_MCP_PATH}"

    @property
    def running(self) -> bool:
        return self._bound_port is not None and self._server is not None

    @asynccontextmanager
    async def run(self) -> AsyncGenerator[SessionMCPLoopbackServer]:
        family = socket.AF_INET6 if ":" in self._bind_host else socket.AF_INET
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((self._bind_host, self._bind_port))
            sock.listen(128)
            sock.setblocking(False)
            self._bound_port = int(sock.getsockname()[1])
            try:
                async with self.host.run(), self._serve(sock):
                    yield self
            finally:
                self._server = None
                self._bound_port = None

    @asynccontextmanager
    async def _serve(self, sock: socket.socket) -> AsyncGenerator[None]:
        config = uvicorn.Config(
            app=self.host,
            host=self._bind_host,
            port=self.port,
            log_config=None,
            access_log=False,
            proxy_headers=False,
            lifespan="off",
        )
        server = _NoSignalUvicornServer(config)
        self._server = server
        serve_task = asyncio.create_task(server.serve(sockets=[sock]), name="session-mcp-loopback")
        try:
            while not server.started:
                if serve_task.done():
                    await serve_task
                    raise RuntimeError("SessionMCPLoopbackServer exited before startup completed")
                await asyncio.sleep(0.01)
            logger.info("会话级回环 MCP 已监听 %s", self.url)
            yield
        finally:
            server.should_exit = True
            try:
                async with asyncio.timeout(5.0):
                    await serve_task
            except Exception:
                logger.debug("session MCP loopback task exited with error on shutdown", exc_info=True)


session_mcp_registry = SessionMCPTokenRegistry()
session_mcp_host = SessionMCPHost(registry=session_mcp_registry)


__all__ = [
    "READ_ONLY_TOOL_IDS",
    "SESSION_ALLOWED_TOOL_IDS",
    "SESSION_DENIED_TOOL_IDS",
    "SESSION_MCP_PATH",
    "SESSION_TOKEN_PREFIX",
    "IssuedSessionToken",
    "SessionMCPHost",
    "SessionMCPLoopbackServer",
    "SessionMCPTokenGrant",
    "SessionMCPTokenRegistry",
    "SessionRole",
    "build_session_mcp_server",
    "is_loopback_client_host",
    "is_loopback_host_header",
    "session_mcp_host",
    "session_mcp_registry",
]
