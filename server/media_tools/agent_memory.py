"""Host-neutral dual-scope LLM Wiki memory tools (project-scoped & user-scoped).

Shared by both the embedded loopback session MCP server and external ``/mcp`` with zero
external LLM or embedding API key dependencies. Project memory deletions move files into the
project trash (30-day recoverable); user memory is shared across projects for the authenticated
user. Search automatically reconciles/rebuilds the SQLite/PostgreSQL-compatible index from disk.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from lib.agent.agent_memory_search import (
    search_scope_with_factory,
    sync_project_memory_search_best_effort,
    sync_user_memory_search_best_effort,
)
from lib.agent.agent_memory_store import (
    AgentMemoryStore,
    extract_wiki_links,
    parse_memory_frontmatter,
)
from lib.i18n import DEFAULT_LOCALE
from lib.i18n import _ as translate
from lib.infra.api_errors import ApiError, BadRequestError, NotFoundError
from lib.infra.async_thread import run_sync_transaction
from lib.project.project_change_hints import project_change_source
from server.media_tools.context import tool_error, tool_problem
from server.tool_runtime import CallerContext, ProjectScope, Services, ToolOutcome, ToolRequest


class ListMemoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    include_index: bool = Field(
        default=True,
        description="是否在结果中附带截断后的主索引内容（index.md 优先，兼容 MEMORY.md），默认 true",
    )


class SearchMemoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    query: str = Field(min_length=1, description="检索关键词或短语（支持中英文与 [[wiki-link]] 目标名）")
    limit: int = Field(default=10, ge=1, le=50, description="最多返回条数（1~50，默认 10）")
    rebuild: bool = Field(
        default=False,
        description="为 true 时先清空该作用域检索索引并从磁盘 Markdown 全量重建，默认 false（按需增量同步）",
    )


class ReadMemoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    filename: str = Field(
        min_length=1,
        description="顶层 Markdown 记忆文件名，如 index.md、log.md、MEMORY.md 或 visual-style.md",
    )


class WriteMemoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    filename: str = Field(
        min_length=1,
        description="顶层 Markdown 记忆文件名（以字母/数字开头，.md 结尾），如 index.md、log.md 或 tone.md",
    )
    content: str = Field(description="UTF-8 Markdown 正文内容")
    mode: Literal["replace", "append"] = Field(
        default="replace",
        description="写入模式：replace 整页覆盖（默认），append 追加到文件末尾（适用于 log.md 等变更日志）",
    )


class DeleteMemoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    filename: str = Field(min_length=1, description="要删除的顶层 Markdown 记忆文件名")


def _problem(exc: ApiError) -> ToolOutcome[Any]:
    return tool_problem(translate(exc.key, DEFAULT_LOCALE, **exc.params), code=exc.key, params=exc.params or None)


async def _run_store_op(operation: str, write: bool, func: Callable[[], Any]) -> ToolOutcome[Any]:
    def guarded() -> Any:
        with project_change_source("worker"):
            return func()

    try:
        value = await (run_sync_transaction(guarded) if write else asyncio.to_thread(guarded))
    except ApiError as exc:
        return _problem(exc)
    except Exception as exc:
        return tool_error(operation, exc)
    return ToolOutcome(value=value)


def _list_store(
    store: AgentMemoryStore, *, include_index: bool, scope_level: Literal["project", "user"]
) -> dict[str, Any]:
    overview = store.overview()
    payload: dict[str, Any] = {
        "scope": scope_level,
        "index": overview["index"],
        "log": overview["log"],
        "files": overview["files"],
    }
    if include_index:
        index_name, index_preview = store.read_index_preview()
        payload["index_filename"] = index_name
        payload["index_preview"] = index_preview
    return payload


def _read_store_file(
    store: AgentMemoryStore, filename: str, *, scope_level: Literal["project", "user"]
) -> dict[str, Any]:
    raw = store.read(filename)
    text = raw.decode("utf-8", errors="replace")
    path = store.directory / filename
    st = path.stat()
    return {
        "scope": scope_level,
        "filename": filename,
        "content": text,
        "size": len(raw),
        "modified_at": datetime.fromtimestamp(st.st_mtime, UTC).isoformat(),
        "frontmatter": parse_memory_frontmatter(raw),
        "links": extract_wiki_links(text),
    }


def _write_store_file(
    store: AgentMemoryStore,
    filename: str,
    content: str,
    mode: Literal["replace", "append"],
    *,
    scope_level: Literal["project", "user"],
) -> dict[str, Any]:
    raw = content.encode("utf-8")
    if mode == "append":
        result_bytes = store.append(filename, raw)
    else:
        store.write(filename, raw)
        result_bytes = raw
    final_text = result_bytes.decode("utf-8", errors="replace")
    return {
        "scope": scope_level,
        "filename": filename,
        "mode": mode,
        "size": len(result_bytes),
        "frontmatter": parse_memory_frontmatter(result_bytes),
        "links": extract_wiki_links(final_text),
    }


def _project_dir_or_error(services: Services, project_name: str) -> Path:
    try:
        return services.projects.get_project_path(project_name)
    except ValueError as exc:
        raise BadRequestError("invalid_project_name", name=project_name) from exc
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=project_name) from exc


def _user_store(services: Services, caller: CallerContext) -> AgentMemoryStore:
    return AgentMemoryStore(services.projects.layout.user_memory_dir(caller.user_id))


async def list_project_memory(
    request: ToolRequest[ListMemoryRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    def op() -> dict[str, Any]:
        store = AgentMemoryStore.for_project(_project_dir_or_error(services, scope.project_name))
        return _list_store(store, include_index=request.value.include_index, scope_level="project")

    return await _run_store_op("list_project_memory", False, op)


async def search_project_memory(
    request: ToolRequest[SearchMemoryRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    try:
        project_dir = await asyncio.to_thread(_project_dir_or_error, services, scope.project_name)
    except ApiError as exc:
        return _problem(exc)
    except Exception as exc:
        return tool_error("search_project_memory", exc)

    store = AgentMemoryStore.for_project(project_dir)
    try:
        result = await search_scope_with_factory(
            scope_kind="project",
            scope_key=scope.project_name,
            directory=store.directory,
            query=request.value.query,
            limit=request.value.limit,
            rebuild=request.value.rebuild,
            session_factory=services.sessions,
        )
    except Exception as exc:
        return tool_error("search_project_memory", exc)
    return ToolOutcome(value={"scope": "project", **result.to_dict()})


async def read_project_memory(
    request: ToolRequest[ReadMemoryRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    def op() -> dict[str, Any]:
        store = AgentMemoryStore.for_project(_project_dir_or_error(services, scope.project_name))
        return _read_store_file(store, request.value.filename, scope_level="project")

    return await _run_store_op("read_project_memory", False, op)


async def write_project_memory(
    request: ToolRequest[WriteMemoryRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    project_dir_holder: list[Path] = []

    def op() -> dict[str, Any]:
        project_dir = _project_dir_or_error(services, scope.project_name)
        project_dir_holder.append(project_dir)
        store = AgentMemoryStore.for_project(project_dir)
        return _write_store_file(
            store,
            request.value.filename,
            request.value.content,
            request.value.mode,
            scope_level="project",
        )

    outcome = await _run_store_op("write_project_memory", True, op)
    if outcome.problem is None and project_dir_holder:
        await sync_project_memory_search_best_effort(
            scope.project_name, project_dir_holder[0], session_factory=services.sessions
        )
    return outcome


async def delete_project_memory(
    request: ToolRequest[DeleteMemoryRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    project_dir_holder: list[Path] = []

    def op() -> dict[str, Any]:
        project_dir = _project_dir_or_error(services, scope.project_name)
        project_dir_holder.append(project_dir)
        store = AgentMemoryStore.for_project(project_dir)
        store.delete(request.value.filename)
        return {
            "scope": "project",
            "filename": request.value.filename,
            "moved_to_trash": True,
        }

    outcome = await _run_store_op("delete_project_memory", True, op)
    if outcome.problem is None and project_dir_holder:
        await sync_project_memory_search_best_effort(
            scope.project_name, project_dir_holder[0], session_factory=services.sessions
        )
    return outcome


async def list_user_memory(
    request: ToolRequest[ListMemoryRequest],
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    def op() -> dict[str, Any]:
        store = _user_store(services, caller)
        return _list_store(store, include_index=request.value.include_index, scope_level="user")

    return await _run_store_op("list_user_memory", False, op)


async def search_user_memory(
    request: ToolRequest[SearchMemoryRequest],
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    store = await asyncio.to_thread(_user_store, services, caller)
    try:
        result = await search_scope_with_factory(
            scope_kind="user",
            scope_key=caller.user_id,
            directory=store.directory,
            query=request.value.query,
            limit=request.value.limit,
            rebuild=request.value.rebuild,
            session_factory=services.sessions,
        )
    except Exception as exc:
        return tool_error("search_user_memory", exc)
    return ToolOutcome(value={"scope": "user", **result.to_dict()})


async def read_user_memory(
    request: ToolRequest[ReadMemoryRequest],
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    def op() -> dict[str, Any]:
        store = _user_store(services, caller)
        return _read_store_file(store, request.value.filename, scope_level="user")

    return await _run_store_op("read_user_memory", False, op)


async def write_user_memory(
    request: ToolRequest[WriteMemoryRequest],
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    dir_holder: list[Path] = []

    def op() -> dict[str, Any]:
        store = _user_store(services, caller)
        dir_holder.append(store.directory)
        return _write_store_file(
            store,
            request.value.filename,
            request.value.content,
            request.value.mode,
            scope_level="user",
        )

    outcome = await _run_store_op("write_user_memory", True, op)
    if outcome.problem is None and dir_holder:
        await sync_user_memory_search_best_effort(caller.user_id, dir_holder[0], session_factory=services.sessions)
    return outcome


async def delete_user_memory(
    request: ToolRequest[DeleteMemoryRequest],
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    dir_holder: list[Path] = []

    def op() -> dict[str, Any]:
        store = _user_store(services, caller)
        dir_holder.append(store.directory)
        store.delete(request.value.filename)
        return {
            "scope": "user",
            "filename": request.value.filename,
            "moved_to_trash": False,
        }

    outcome = await _run_store_op("delete_user_memory", True, op)
    if outcome.problem is None and dir_holder:
        await sync_user_memory_search_best_effort(caller.user_id, dir_holder[0], session_factory=services.sessions)
    return outcome


__all__ = [
    "DeleteMemoryRequest",
    "ListMemoryRequest",
    "ReadMemoryRequest",
    "SearchMemoryRequest",
    "WriteMemoryRequest",
    "delete_project_memory",
    "delete_user_memory",
    "list_project_memory",
    "list_user_memory",
    "read_project_memory",
    "read_user_memory",
    "search_project_memory",
    "search_user_memory",
    "write_project_memory",
    "write_user_memory",
]
