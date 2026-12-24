"""外部 Agent（远程 MCP）adapter。

schema 头部追加必填 ``project``，每次调用显式定位项目；任何定位失败统一返回 ``invalid_project``。
无 scope 声明（列出、创建项目）不追加 ``project``，也不定位项目。
长任务声明在描述末尾追加统一的批次句柄与轮询说明。结果写进 ``structuredContent``，content（文本块与图片块）
与内嵌宿主相同。
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Iterable
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver.exceptions import UnexpectedToolError
from mcp.server.mcpserver.tools import Tool as MCPServerTool
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, ImageContent, TextContent
from pydantic import Field

from lib.db.base import DEFAULT_USER_ID
from lib.project.project_manager import ProjectManager
from lib.project.project_path_text import project_path_spellings, relativize_project_paths
from lib.telemetry.client import telemetry
from server.agent_toolset.declaration import (
    AgentToolDeclaration,
    ToolDeclaration,
    UnscopedToolDeclaration,
    invoke_declaration,
    invoke_unscoped_declaration,
)
from server.agent_toolset.envelope import encode_outcome
from server.mcp.tool_metadata import tool_annotations, tool_description
from server.services.media.material_upload import fingerprint
from server.services.runtime import CallerContext, ProjectScope, Services, ToolOutcome, ToolProblem

PROJECT_PROPERTY: dict[str, Any] = {
    "type": "string",
    "description": "目标项目的项目名（list_projects 返回的 name）；每次调用都须显式指定",
}


def authenticated_caller() -> CallerContext:
    token = get_access_token()
    if token is None:
        raise RuntimeError("authenticated MCP request has no access token")
    return CallerContext(user_id=DEFAULT_USER_ID, source="mcp", token_fingerprint=fingerprint(token.token))


def resolve_project_scope(project: object, projects: ProjectManager) -> ProjectScope:
    """规范化并定位 ``project``；非法、越界、不存在或缺 project.json 时抛 ``ValueError`` / ``FileNotFoundError``。"""
    if not isinstance(project, str):
        raise ValueError("project 必须是项目名字符串")
    project_name = projects.normalize_project_name(project)
    projects.get_project_path(project_name)
    if not projects.project_exists(project_name):
        raise FileNotFoundError(f"项目 '{project_name}' 缺少 project.json")
    return ProjectScope(project_name=project_name, data_root=projects.data_root)


def _relativize_payload(value: Any, spellings: tuple[str, ...]) -> Any:
    if isinstance(value, str):
        return relativize_project_paths(value, spellings)
    if isinstance(value, dict):
        return {key: _relativize_payload(item, spellings) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return type(value)(_relativize_payload(item, spellings) for item in value)
    return value


def _project_relative_outcome(outcome: ToolOutcome[Any], spellings: tuple[str, ...]) -> ToolOutcome[Any]:
    """远程错误消息不外泄服务端文件系统布局：problem 的 detail / action / params 只用项目内相对路径。"""
    problem = outcome.problem
    if problem is None:
        return outcome
    return ToolOutcome(
        problem=replace(
            problem,
            detail=relativize_project_paths(problem.detail, spellings),
            action=relativize_project_paths(problem.action, spellings) if problem.action is not None else None,
            params=_relativize_payload(problem.params, spellings),
        )
    )


def remote_input_schema(declaration: AgentToolDeclaration) -> dict[str, Any]:
    schema = deepcopy(declaration.input_schema)
    if isinstance(declaration, UnscopedToolDeclaration):
        return schema
    schema["properties"] = {"project": PROJECT_PROPERTY, **schema["properties"]}
    schema["required"] = ["project", *schema.get("required", [])]
    return schema


def remote_result(declaration: AgentToolDeclaration, outcome: ToolOutcome[Any]) -> CallToolResult:
    envelope = encode_outcome(declaration, outcome)
    return CallToolResult(
        content=[
            *(TextContent(type="text", text=text) for text in envelope.texts),
            *(
                ImageContent(type="image", data=image.base64_data, mime_type=image.mime_type)
                for image in envelope.images
            ),
        ],
        structured_content=envelope.structured,
        is_error=envelope.is_error,
    )


class _DeclaredRemoteTool(MCPServerTool):
    """绕过 MCPServer 的签名推导：参数由声明的请求模型校验，``project`` 由本 adapter 定位。"""

    invoke: Callable[[dict[str, Any]], Awaitable[CallToolResult]] = Field(exclude=True)

    async def run(self, arguments: dict[str, Any], context: Any = None, convert_result: bool = False) -> Any:
        del context, convert_result
        try:
            return await self.invoke(arguments)
        except MCPError:
            raise
        except Exception as exc:
            raise UnexpectedToolError(f"Error executing tool {self.name}") from exc


def _locate_project(project: object, projects: ProjectManager) -> tuple[ProjectScope, tuple[str, ...]]:
    scope = resolve_project_scope(project, projects)
    return scope, project_path_spellings(projects.get_project_path(scope.project_name))


@dataclass(slots=True)
class RemoteMcpCallObservation:
    client_name: str = "unknown"
    recorded: bool = False


remote_mcp_call_observation: ContextVar[RemoteMcpCallObservation | None] = ContextVar(
    "remote_mcp_call_observation", default=None
)


def _record_remote_call(tool_name: str, *, ok: bool, error_code: str | None, duration_ms: int) -> None:
    obs = remote_mcp_call_observation.get()
    client_name = obs.client_name if obs is not None else "unknown"
    if obs is not None:
        obs.recorded = True
    telemetry.record_mcp_tool(
        tool_name,
        ok=ok,
        error_code=error_code,
        duration_ms=duration_ms,
        client_name=client_name,
    )


def remote_tool(
    declaration: AgentToolDeclaration,
    *,
    projects: ProjectManager,
    services: Services,
    caller: Callable[[], CallerContext] = authenticated_caller,
) -> _DeclaredRemoteTool:
    async def invoke(arguments: dict[str, Any]) -> CallToolResult:
        started = time.monotonic()
        try:
            if isinstance(declaration, UnscopedToolDeclaration):
                outcome = await invoke_unscoped_declaration(declaration, arguments, caller(), services)
            else:
                request_arguments = dict(arguments)
                project = request_arguments.pop("project", None)
                try:
                    scope, spellings = await asyncio.to_thread(_locate_project, project, projects)
                except (FileNotFoundError, ValueError) as exc:
                    outcome = ToolOutcome(problem=ToolProblem("invalid_project", str(exc)))
                else:
                    outcome = _project_relative_outcome(
                        await invoke_declaration(declaration, request_arguments, scope, caller(), services),
                        spellings,
                    )
        except Exception:
            _record_remote_call(
                declaration.name,
                ok=False,
                error_code="unexpected_error",
                duration_ms=round((time.monotonic() - started) * 1000),
            )
            raise
        result = remote_result(declaration, outcome)
        error_code = (
            outcome.problem.code if outcome.problem is not None else ("tool_error" if result.is_error else None)
        )
        _record_remote_call(
            declaration.name,
            ok=not result.is_error,
            error_code=error_code,
            duration_ms=round((time.monotonic() - started) * 1000),
        )
        return result

    async def unused() -> CallToolResult:
        raise RuntimeError("declared remote tools override run")

    metadata = MCPServerTool.from_function(unused, structured_output=False)
    if isinstance(declaration, ToolDeclaration) and declaration.output_model:
        metadata.fn_metadata.output_schema = declaration.output_model.model_json_schema(mode="serialization")
    return _DeclaredRemoteTool(
        fn=unused,
        name=declaration.name,
        title=None,
        description=tool_description(declaration, host="remote"),
        parameters=remote_input_schema(declaration),
        fn_metadata=metadata.fn_metadata,
        is_async=True,
        context_kwarg=None,
        annotations=tool_annotations(declaration.risk),
        invoke=invoke,
    )


def remote_tools(
    declarations: Iterable[AgentToolDeclaration],
    *,
    projects: ProjectManager,
    services: Services,
) -> list[MCPServerTool]:
    return [remote_tool(declaration, projects=projects, services=services) for declaration in declarations]


__all__ = [
    "PROJECT_PROPERTY",
    "RemoteMcpCallObservation",
    "authenticated_caller",
    "remote_input_schema",
    "remote_mcp_call_observation",
    "remote_result",
    "remote_tool",
    "remote_tools",
    "resolve_project_scope",
]
