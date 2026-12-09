"""Host-independent service execution primitives, problem builders, and shared request field types.

Pure contract definitions shared across ``server/services/``, ``server/routers/``,
``server/agent_toolset/``, ``server/mcp/``, and ``server/agent_runtime/``.
"""

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field, is_dataclass, replace
from pathlib import Path
from typing import Annotated, Any, Final, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from lib.backends.text_backends.base import TextOutputTruncatedError
from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError
from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import ConfigResolver, NoAvailableProviderError
from lib.db import async_session_factory
from lib.db.engine import AsyncSessionFactory
from lib.generation.asset_admission import AssetResourceBusy
from lib.generation.generation_queue import GenerationQueue, get_generation_queue
from lib.generation.generation_queue_client import BatchTaskResult
from lib.generation.generation_result import GenerationAction, migration_problem
from lib.generation.video_request_facts import VideoRequestFactsFailure
from lib.i18n import _ as translate
from lib.infra.logging_utils import redact_diagnostic_text
from lib.infra.schema_guards import is_str
from lib.project.project_manager import ProjectManager, get_project_manager
from lib.project.project_migration_failure import MigrationFailureRecord
from lib.project.project_migration_guard import project_migration_failure
from server.services.admission.video_batch_admission import generation_action_for
from server.services.project.workflow_planner import DEFAULT_WORKFLOW_CONFIG, WorkflowPlanner
from server.services.tasks.worker_runtime import ArtifactDownloadRetrier, get_active_generation_worker

PositiveEpisode = Annotated[int, Field(strict=True, ge=1)]
logger = logging.getLogger(__name__)
EPISODE_ID_DESCRIPTION = (
    "集 ID：一集的内部标识，取自项目详情 episodes[].episode 或制作计划的 episode_id，不是播出顺序中的第几集"
)


@dataclass(frozen=True, slots=True)
class ToolRequest[RequestT]:
    value: RequestT


@dataclass(frozen=True, slots=True)
class ProjectScope:
    project_name: str
    data_root: Path


type BatchWaiter = Callable[..., Awaitable[tuple[list[BatchTaskResult], list[BatchTaskResult]]]]


@dataclass(frozen=True, slots=True)
class CallerContext:
    """调用方身份与宿主。

    所有生产入口（会话级回环 ``session_mcp``、外部 ``mcp`` 与 Web ``webui``）均非阻塞提交并立即返回
    持久化批次句柄（其中 ``session_mcp`` 附带会话归属用于服务端完成唤醒）。调用方是否阻塞等待、
    是否归属 ArcReel Agent 统一经本类谓词判断，不在工具层散落 ``caller.source`` 字面量比较。
    """

    user_id: str
    source: Literal["session_mcp", "mcp", "webui"]
    batch_waiter: BatchWaiter | None = None
    session_id: str | None = None
    tool_call_id: str | None = None
    role: Literal["main", "general", "review"] = "main"
    parent_session_id: str | None = None
    parent_tool_call_id: str | None = None

    @property
    def blocks_for_completion(self) -> bool:
        """是否同步等待批次终态；生产入口均不注入等待器，一律即返批次句柄。"""
        return self.batch_waiter is not None

    @property
    def is_arcreel_agent(self) -> bool:
        """是否来自 ArcReel 内嵌多引擎会话的回环 MCP 调用。"""
        return self.source == "session_mcp"

    def waiting_with(self, **options: Any) -> CallerContext:
        """给等待器绑定额外选项（如 ``on_enqueued`` / ``stop_on_failure``）；没有等待器时原样返回。"""
        if self.batch_waiter is None:
            return self
        return replace(self, batch_waiter=functools.partial(self.batch_waiter, **options))


@dataclass(frozen=True, slots=True)
class Services:
    projects: ProjectManager
    workflow_planner: WorkflowPlanner
    capabilities: ConfigResolver
    queue: GenerationQueue = field(default_factory=get_generation_queue)
    sessions: AsyncSessionFactory = field(default_factory=lambda: async_session_factory)
    generation_worker: Callable[[], ArtifactDownloadRetrier | None] = field(default=get_active_generation_worker)

    @classmethod
    def defaults(cls, projects: ProjectManager) -> Services:
        """生产缺省协作者：该项目管理器的工作流规划器、读数据库的配置解析器、绑定该项目目录的生成队列与会话工厂。"""
        return cls(
            projects=projects,
            workflow_planner=WorkflowPlanner(projects),
            capabilities=DEFAULT_WORKFLOW_CONFIG,
            queue=get_generation_queue()
            if projects is get_project_manager()
            else GenerationQueue(project_manager=projects),
        )


@dataclass(frozen=True, slots=True)
class ToolProblem:
    code: str
    detail: str
    action: str | None = None
    params: dict[str, Any] | None = None

    def model_dump(self, *, mode: str = "python") -> dict[str, Any]:
        del mode
        payload: dict[str, Any] = {"code": self.code, "detail": self.detail}
        if self.action is not None:
            payload["action"] = self.action
        if self.params is not None:
            payload["params"] = self.params
        return payload


class ToolOutcome[ResultT]:
    __slots__ = ("_problem", "_value")

    def __init__(self, value: ResultT | None = None, problem: ToolProblem | None = None) -> None:
        self._value: Final[ResultT | None] = value
        self._problem: Final[ToolProblem | None] = problem

    @property
    def value(self) -> ResultT | None:
        return self._value

    @property
    def problem(self) -> ToolProblem | None:
        return self._problem

    def __repr__(self) -> str:
        return f"ToolOutcome(value={self._value!r}, problem={self._problem!r})"

    def __eq__(self, other: object) -> bool:
        if type(other) is not ToolOutcome:
            return NotImplemented
        return self._value == other._value and self._problem == other._problem

    def __hash__(self) -> int:
        return hash((self._value, self._problem))


class NoArguments(BaseModel):
    """不带参数的工具请求。"""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ToolMessage(BaseModel):
    message: str


def json_value(value: Any) -> Any:
    """把 typed 领域值投影成 JSON 安全值。"""
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return model_dump(mode="json")
    if is_dataclass(value) and not isinstance(value, type):
        return {key: json_value(item) for key, item in asdict(value).items()}
    if isinstance(value, dict):
        return {key: json_value(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [json_value(item) for item in value]
    return value


def tool_problem(
    detail: str,
    *,
    code: str = "invalid_request",
    action: str | None = None,
    params: dict[str, Any] | None = None,
) -> ToolOutcome[Any]:
    return ToolOutcome(problem=ToolProblem(code, detail, action=action, params=params))


def tool_error(name: str, exc: BaseException, log: list[str] | None = None) -> ToolOutcome[Any]:
    """Return a typed handler failure for host adapters to encode."""
    if isinstance(exc, AssetResourceBusy):
        return tool_problem(translate(exc.key), code=exc.key)
    msg = redact_diagnostic_text(f"{name} 失败: {exc}")
    text = "\n".join([msg, *(redact_diagnostic_text(line) for line in log)]) if log else msg
    return ToolOutcome(problem=ToolProblem("internal_error", text))


def unexpected_problem(name: str, exc: BaseException) -> ToolProblem:
    logger.warning(
        "unexpected tool error in %s: %s",
        name,
        redact_diagnostic_text(str(exc)),
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    return ToolProblem("internal_error", f"{name} 失败：发生内部错误，请查看服务端日志。")


def migration_tool_problem(failure: MigrationFailureRecord) -> ToolProblem:
    payload = migration_problem(failure).model_dump(mode="json")
    return ToolProblem(
        code=str(payload["code"]),
        detail=str(payload["detail"]),
        action=str(payload["action"]),
        params=payload.get("params"),
    )


async def migration_gate(scope: ProjectScope, services: Services) -> ToolProblem | None:
    failure = await asyncio.to_thread(project_migration_failure, scope.project_name, services.projects)
    return migration_tool_problem(failure) if failure is not None else None


def truncation_problem(exc: TextOutputTruncatedError) -> ToolProblem:
    """文本模型输出被截断：各文本任务同一个问题码，出路是登记最大输出长度（自定义模型）或换一个文本模型。"""
    return ToolProblem(
        "text_output_truncated",
        str(exc),
        action=GenerationAction.CONFIGURE_PROVIDER,
        params={"provider_id": exc.provider_id or exc.provider, "model": exc.model, "custom_model": exc.custom_model},
    )


def no_available_provider_problem(exc: NoAvailableProviderError) -> ToolProblem:
    return ToolProblem(
        f"{exc.media_type}_default_model_not_set",
        str(exc),
        action=GenerationAction.CONFIGURE_DEFAULT_MODEL,
        params={"media_type": exc.media_type},
    )


def unsupported_reasoning_effort_problem(exc: UnsupportedReasoningEffortError) -> ToolProblem:
    return ToolProblem(exc.code, str(exc), action=GenerationAction.CONFIGURE_DEFAULT_MODEL, params=dict(exc.params))


def model_not_in_catalog_problem(exc: ModelNotInCatalogError) -> ToolProblem:
    """引用的内置模型已不在供应商清单中：沿用任务失败的稳定码与参数，出路是重新选择模型（去配置供应商）。"""
    return ToolProblem(
        exc.code,
        str(exc),
        action=GenerationAction.CONFIGURE_PROVIDER,
        params=dict(exc.params),
    )


def video_facts_problem(failure: VideoRequestFactsFailure, detail: str) -> ToolProblem:
    """视频请求事实解析不出：问题码与参数原样透出，修复指引与批量准入同一映射（多为配置供应商）。"""
    return ToolProblem(
        failure.code,
        detail,
        action=generation_action_for(failure.action),
        params=failure.parameters(),
    )


def validate_script_filename(value: str) -> str:
    """Reject any agent-provided ``script`` arg that is not a bare basename."""
    if not is_str(value) or not value:
        raise ValueError("script 文件名不能为空")
    if "/" in value or "\\" in value or value in (".", ".."):
        raise ValueError(f"script 必须是纯文件名，禁止路径分隔符: {value!r}")
    return value


ScriptFilename = Annotated[str, AfterValidator(validate_script_filename)]
"""剧本纯文件名；带路径分隔符或为空时请求校验失败。"""

RequestedIds = Annotated[list[str], Field(min_length=1)]
"""显式点名的目标 ID；空数组无效——省略参数才表示只补缺失项。"""


__all__ = [
    "EPISODE_ID_DESCRIPTION",
    "BatchWaiter",
    "CallerContext",
    "NoArguments",
    "PositiveEpisode",
    "ProjectScope",
    "RequestedIds",
    "ScriptFilename",
    "Services",
    "ToolMessage",
    "ToolOutcome",
    "ToolProblem",
    "ToolRequest",
    "json_value",
    "migration_gate",
    "migration_tool_problem",
    "model_not_in_catalog_problem",
    "no_available_provider_problem",
    "tool_error",
    "tool_problem",
    "truncation_problem",
    "unexpected_problem",
    "unsupported_reasoning_effort_problem",
    "validate_script_filename",
    "video_facts_problem",
]
