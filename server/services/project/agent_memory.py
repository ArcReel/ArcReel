"""Memory operations shared by authenticated remote and project-bound session tools."""

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from lib.agent.memory_facts import FactInput, Kind, Scope, SessionMemory, pack_digest
from lib.infra.api_errors import ApiError, NotFoundError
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
    id: str | None = Field(default=None, min_length=1, description="更新同范围内的已有记忆")
    text: str = Field(min_length=1, max_length=500, description="一条独立、可复用的创作约定")
    why: str | None = Field(default=None, max_length=240, description="原因或适用背景")
    scope: Scope = Field(default="project", description="本项目约定用 project，跨项目偏好用 global")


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
    except NotFoundError as exc:
        return tool_problem("在指定范围内未找到该 ID 对应的有效记忆，请先用 memory_search 核对。", code=exc.key)
    except ApiError as exc:
        return tool_problem("记忆内容重复", code=exc.key)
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
    if caller.role != "main" or caller.parent_session_id:
        return tool_problem("子会话只能检索记忆", code="tool_not_found")

    def write(memory: SessionMemory) -> dict[str, Any]:
        fact, action = memory.store(data.scope).save_with_action(data, "agent", data.id)
        digest = pack_digest(memory.search())
        result: dict[str, Any] = {
            "fact": fact,
            "action": action,
            "total_active": digest.total_active,
            "in_digest_count": digest.in_digest_count,
            "overflow_count": digest.overflow_count,
        }
        if digest.overflow_count:
            result["hint"] = "部分记忆需用 memory_search 查找，可合并重复或过时的条目。"
        return result

    return await _run(scope, caller, services, write)


async def forget(
    request: ToolRequest[ForgetMemoryRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[Any]:
    if caller.role != "main" or caller.parent_session_id:
        return tool_problem("子会话只能检索记忆", code="tool_not_found")

    def archive(memory: SessionMemory) -> dict[str, str]:
        fact_id = request.value.id
        store = (
            memory.global_store if any(f.id == fact_id for f in memory.global_store.active()) else memory.project_store
        )
        store.archive(fact_id)
        return {"archived": fact_id}

    return await _run(scope, caller, services, archive)
