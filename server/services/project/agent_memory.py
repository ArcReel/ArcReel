"""Memory operations shared by authenticated remote and project-bound session tools."""

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from lib.agent.memory_facts import FactInput, Kind, Scope, SessionMemory
from lib.infra.api_errors import ApiError
from lib.infra.async_thread import run_sync_transaction
from server.services.runtime import (
    CallerContext,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolRequest,
    tool_error,
    tool_problem,
)


class SearchMemoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(description="在内容和原因中查找，空字符串列出全部")
    scope: Scope | None = Field(default=None, description="仅查当前项目或全局，默认两者")
    kind: Kind | None = Field(default=None, description="按记忆类型过滤")
    limit: int = Field(default=10, ge=1, le=50, description="最多返回条数")


class SaveMemoryRequest(FactInput):
    scope: Scope = Field(description="本项目约定用 project，跨项目偏好用 global")


class ForgetMemoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, description="memory_search 返回的单条记忆 ID")


async def _run(
    scope: ProjectScope, caller: CallerContext, services: Services, action: Callable[[SessionMemory], Any]
) -> ToolOutcome[Any]:
    def guarded() -> ToolOutcome[Any]:
        memory = SessionMemory(
            services.projects.layout, caller.user_id, services.projects.get_project_path(scope.project_name)
        )
        if not memory.enabled():
            return tool_problem("记忆已关闭", code="tool_not_found")
        return ToolOutcome(value=action(memory))

    try:
        return await run_sync_transaction(guarded)
    except ApiError as exc:
        return tool_problem("未找到记忆或内容重复", code=exc.key)
    except Exception as exc:
        return tool_error("memory", exc)


async def search(
    request: ToolRequest[SearchMemoryRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[Any]:
    data = request.value
    return await _run(scope, caller, services, lambda m: m.search(data.query, data.scope, data.kind)[: data.limit])


async def save(
    request: ToolRequest[SaveMemoryRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[Any]:
    data = request.value
    return await _run(scope, caller, services, lambda m: m.store(data.scope).save(data, "agent"))


async def forget(
    request: ToolRequest[ForgetMemoryRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[Any]:
    def archive(memory: SessionMemory) -> dict[str, str]:
        fact_id = request.value.id
        store = (
            memory.global_store if any(f.id == fact_id for f in memory.global_store.active()) else memory.project_store
        )
        store.archive(fact_id)
        return {"archived": fact_id}

    return await _run(scope, caller, services, archive)
