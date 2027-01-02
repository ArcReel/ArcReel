"""Agent 工具的宿主无关声明与统一调用入口。

一条声明给出一个工具在两宿主之间共用的全部契约：名字、中文完整描述、请求模型（schema 由它派生，
参数说明写在字段 description 上）、风险类别、迁移阻断策略、长任务标记、domain key、handler 与可选摘要。
两个 adapter 都经 :func:`invoke_declaration`（无 scope 声明经 :func:`invoke_unscoped_declaration`）
调用 handler，请求校验与迁移阻断因此只有一处实现。

声明分两种：作用于某个既有项目的 :class:`ToolDeclaration`，以及不作用于既有项目的
:class:`UnscopedToolDeclaration`（列出、创建项目）。adapter 按声明类型分派。
"""

import base64
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from typing import Any, Literal

from pydantic import BaseModel, ValidationError
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaValue
from pydantic_core import core_schema

from lib.project.focus import AgentSource, McpSource
from lib.project.project_change_hints import change_origin
from lib.telemetry.normalize import normalize_mcp_error_detail
from server.services.runtime import (
    CallerContext,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolProblem,
    ToolRequest,
    migration_gate,
)


class ToolRisk(StrEnum):
    """按风险从低到高排列。工具列表声明可执行的最高风险。"""

    READ_ONLY = "read_only"
    EDIT = "edit"
    GENERATE = "generate"
    DESTRUCTIVE = "destructive"

    @classmethod
    def highest(cls, risks: Iterable[ToolRisk]) -> ToolRisk:
        """按声明顺序取整批最高风险，不能用字符串字典序。"""
        return max(risks, key=tuple(cls).index)


@dataclass(frozen=True, slots=True)
class Blocked:
    """项目迁移裁决为失败时在入口拒绝，不调用 handler。"""


@dataclass(frozen=True, slots=True)
class Exempt:
    """迁移失败时照常放行；``reason`` 写明该入口为什么不必阻断。"""

    reason: str

    def __post_init__(self) -> None:
        if not self.reason.strip():
            raise ValueError("豁免迁移阻断必须写明理由")


@dataclass(frozen=True, slots=True)
class ReadCheck:
    """只读工具自行报告迁移状态：入口放行，由 handler 在结果中返回迁移 problem。"""


BLOCKED = Blocked()
READ_CHECK = ReadCheck()

type MigrationPolicy = Blocked | Exempt | ReadCheck

type ScopedHandler[RequestT, ResultT] = Callable[
    [ToolRequest[RequestT], ProjectScope, CallerContext, Services], Awaitable[ToolOutcome[ResultT]]
]

type UnscopedHandler[RequestT, ResultT] = Callable[
    [ToolRequest[RequestT], CallerContext, Services], Awaitable[ToolOutcome[ResultT]]
]


class _UntitledJsonSchema(GenerateJsonSchema):
    """省去 pydantic 按类名、字段名自动生成的 title；参数语义只由字段 description 表达。"""

    def field_title_should_be_set(self, schema: Any) -> bool:
        del schema
        return False

    def model_schema(self, schema: core_schema.ModelSchema) -> JsonSchemaValue:
        json_schema = super().model_schema(schema)
        json_schema.pop("title", None)
        return json_schema


def request_json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """由请求模型派生工具的参数 schema（顶层恒含 ``type`` 与 ``properties``）。

    工具用途只写在声明的 description 上，请求模型的 docstring 不进入 schema。
    """
    schema = model.model_json_schema(schema_generator=_UntitledJsonSchema)
    schema.pop("description", None)
    schema.setdefault("properties", {})
    return schema


@dataclass(frozen=True, slots=True)
class _ToolMedia:
    data: bytes
    mime_type: str

    @property
    def base64_data(self) -> str:
        return base64.b64encode(self.data).decode("ascii")


@dataclass(frozen=True, slots=True)
class ToolImage(_ToolMedia):
    pass


@dataclass(frozen=True, slots=True)
class ToolAudio(_ToolMedia):
    pass


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolDeclaration[RequestT: BaseModel, ResultT]:
    """作用于某个既有项目的 Agent 工具。

    risk 是工具列表和只读隔离使用的风险上限。仅当参数影响实际风险时，
    声明 request_risk，用校验后的参数判断整次调用。两宿主共用以下结果编码钩子：

    - ``summary``：人类可读的摘要文本，返回空值时不出摘要块；
    - ``projection``：结构化结果，缺省为 ``{domain_key: 值的 JSON 投影}``；
    - ``is_error``：值本身表示失败时（如批次全部被阻断）返回 True，缺省恒为 False；
    - ``error_code``：从失败值中提取错误码，缺省为 ``tool_error``；
    - ``images`` 与 ``audio``：随结果交给 Agent 的媒体，排在文本块之后。
    """

    name: str
    description: str
    request_model: type[RequestT]
    migration: MigrationPolicy
    domain_key: str
    handler: ScopedHandler[RequestT, ResultT]
    risk: ToolRisk
    output_model: type[BaseModel] | None = None
    session_policy: Literal["allow", "deny", "migration_failure"] = "allow"
    long_task: bool = False
    request_risk: Callable[[RequestT], ToolRisk] | None = None
    summary: Callable[[ResultT], str | None] | None = None
    projection: Callable[[ResultT], dict[str, Any]] | None = None
    is_error: Callable[[ResultT], bool] | None = None
    error_code: Callable[[ResultT], str | None] | None = None
    images: Callable[[ResultT], Sequence[ToolImage]] | None = None
    audio: Callable[[ResultT], Sequence[ToolAudio]] | None = None
    request_error: Callable[[ValidationError], ToolProblem] | None = None

    @property
    def input_schema(self) -> dict[str, Any]:
        return request_json_schema(self.request_model)


@dataclass(frozen=True, slots=True, kw_only=True)
class UnscopedToolDeclaration[RequestT: BaseModel, ResultT]:
    """不作用于某个既有项目的 Agent 工具。

    handler 不接 ``ProjectScope``：内嵌宿主不注入会话项目，远程宿主的 schema 不追加 ``project``。
    没有目标项目也就没有迁移裁决可查，因此不带迁移阻断策略。
    """

    name: str
    description: str
    request_model: type[RequestT]
    domain_key: str
    handler: UnscopedHandler[RequestT, ResultT]
    risk: ToolRisk
    request_risk: Callable[[RequestT], ToolRisk] | None = None
    session_policy: Literal["allow", "deny"] = "deny"
    summary: Callable[[ResultT], str] | None = None

    @property
    def input_schema(self) -> dict[str, Any]:
        return request_json_schema(self.request_model)


type AgentToolDeclaration = ToolDeclaration[Any, Any] | UnscopedToolDeclaration[Any, Any]


def invalid_request_problem(exc: ValidationError) -> ToolProblem:
    errors = [
        {"loc": list(error["loc"]), "msg": error["msg"], "type": error["type"]}
        for error in exc.errors(include_url=False, include_context=False, include_input=False)
    ]
    detail = "; ".join(
        f"{'.'.join(str(part) for part in error['loc']) or '<root>'}: {error['msg']}" for error in errors
    )
    return ToolProblem("invalid_request", detail, params={"errors": errors})


@lru_cache(maxsize=128)
def _declared_schema_fields(model: type[BaseModel]) -> frozenset[str]:
    fields: set[str] = set()

    def visit(node: object) -> None:
        if isinstance(node, Mapping):
            if isinstance(properties := node.get("properties"), Mapping):
                fields.update(properties)
            for child in node.values():
                visit(child)
        elif isinstance(node, list):
            for child in node:
                visit(child)

    visit(model.model_json_schema())
    return frozenset(fields)


def validation_error_detail(request_model: type[BaseModel], problem: ToolProblem) -> str | None:
    if problem.code != "invalid_request" or not isinstance(problem.params, Mapping):
        return None
    errors = problem.params.get("errors")
    if not isinstance(errors, list) or not errors or not all(isinstance(error, Mapping) for error in errors):
        return None
    first = errors[0]
    err_type = first.get("type")
    loc = first.get("loc")
    if not isinstance(err_type, str) or not isinstance(loc, (list, tuple)):
        return None
    declared_fields = _declared_schema_fields(request_model)
    parts = [part for part in loc if isinstance(part, str) and part in declared_fields]
    if len(parts) > 3:
        parts = [parts[0], parts[-1]]
    field_path = ".".join(parts) or "root"
    return normalize_mcp_error_detail(f"{field_path}:{err_type}")


def _validated_request[RequestT: BaseModel](
    request_model: type[RequestT],
    arguments: Mapping[str, Any],
    request_error: Callable[[ValidationError], ToolProblem] = invalid_request_problem,
) -> RequestT | ToolProblem:
    try:
        return request_model.model_validate(dict(arguments))
    except ValidationError as exc:
        return request_error(exc)


def _caller_origin(caller: CallerContext):
    if caller.is_arcreel_agent and caller.session_id:
        return change_origin(AgentSource(session_id=caller.session_id))
    if caller.source == "mcp":
        return change_origin(McpSource())
    return nullcontext()


async def invoke_declaration(
    declaration: ToolDeclaration[Any, Any],
    arguments: Mapping[str, Any],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[Any]:
    """按声明校验请求、执行迁移阻断策略并调用 handler；两宿主共用这一个入口。"""
    request = _validated_request(
        declaration.request_model, arguments, declaration.request_error or invalid_request_problem
    )
    if isinstance(request, ToolProblem):
        return ToolOutcome(problem=request)
    if isinstance(declaration.migration, Blocked) and (problem := await migration_gate(scope, services)) is not None:
        return ToolOutcome(problem=problem)
    with _caller_origin(caller):
        return await declaration.handler(ToolRequest(request), scope, caller, services)


async def invoke_unscoped_declaration(
    declaration: UnscopedToolDeclaration[Any, Any],
    arguments: Mapping[str, Any],
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[Any]:
    """按无 scope 声明校验请求并调用 handler；两宿主共用这一个入口。"""
    request = _validated_request(declaration.request_model, arguments)
    if isinstance(request, ToolProblem):
        return ToolOutcome(problem=request)
    with _caller_origin(caller):
        return await declaration.handler(ToolRequest(request), caller, services)


__all__ = [
    "BLOCKED",
    "READ_CHECK",
    "AgentToolDeclaration",
    "Blocked",
    "Exempt",
    "MigrationPolicy",
    "ReadCheck",
    "ScopedHandler",
    "ToolAudio",
    "ToolDeclaration",
    "ToolImage",
    "ToolRisk",
    "UnscopedHandler",
    "UnscopedToolDeclaration",
    "invalid_request_problem",
    "invoke_declaration",
    "invoke_unscoped_declaration",
    "request_json_schema",
    "validation_error_detail",
]
