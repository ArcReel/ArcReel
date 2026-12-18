"""Agent 记忆的两根对称 REST 路由：用户记忆与项目记忆（含全文检索与索引重建）。"""

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from lib.agent.agent_memory_search import (
    search_scope_with_factory,
    sync_project_memory_search_best_effort,
    sync_scope_with_factory,
    sync_user_memory_search_best_effort,
)
from lib.agent.agent_memory_store import AgentMemoryStore
from lib.agent.memory_facts import FactInput, FactStore, ranked
from lib.infra.api_errors import BadRequestError, NotFoundError
from lib.infra.async_thread import run_sync_transaction
from lib.project.project_manager import get_project_manager
from server.http.auth import CurrentUser, CurrentUserInfo

user_router = APIRouter(prefix="/agent/memory")
project_router = APIRouter(prefix="/projects/{project_name}/agent-memory")

_TEXT_MEDIA_TYPE = "text/plain; charset=utf-8"


def _user_store(user: CurrentUserInfo) -> AgentMemoryStore:
    return AgentMemoryStore(get_project_manager().layout.user_memory_dir(user.id))


def _project_store(project_name: str) -> AgentMemoryStore:
    manager = get_project_manager()
    try:
        project_dir = manager.get_project_path(project_name)
    except ValueError as exc:
        raise BadRequestError("invalid_project_name", name=project_name) from exc
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=project_name) from exc
    return AgentMemoryStore.for_project(project_dir)


async def _run(build_store: Callable[[], AgentMemoryStore], action: Callable[[AgentMemoryStore], Any]) -> Any:
    """在线程里完成建 store 与磁盘操作：项目目录解析与记忆读写都是阻塞 I/O。"""
    return await run_sync_transaction(lambda: action(build_store()))


def _clear(store: AgentMemoryStore) -> AgentMemoryStore:
    FactStore(store.directory, store.project_dir).clear()
    return store


def _text_response(content: bytes) -> Response:
    return Response(content=content, media_type=_TEXT_MEDIA_TYPE)


@user_router.get("")
async def list_user_memory(user: CurrentUser):
    """列出当前用户的记忆目录内容。"""
    return await _run(lambda: _user_store(user), lambda store: store.overview())


@user_router.get("/search")
async def search_user_memory(
    user: CurrentUser,
    q: str = Query(default=""),
    limit: int = Query(default=20, ge=1, le=100),
    rebuild: bool = Query(default=False),
):
    """检索当前用户的记忆 Wiki（自动与磁盘 Markdown 同步，兼容 SQLite 与 PostgreSQL）。"""
    store = await asyncio.to_thread(_user_store, user)
    result = await search_scope_with_factory(
        scope_kind="user",
        scope_key=user.id,
        directory=store.directory,
        query=q,
        limit=limit,
        rebuild=rebuild,
    )
    return result.to_dict()


@user_router.post("/rebuild-index")
async def rebuild_user_memory_index(user: CurrentUser):
    """从磁盘 Markdown 全量重建当前用户的记忆检索索引。"""
    store = await asyncio.to_thread(_user_store, user)
    indexed_files = await sync_scope_with_factory(
        scope_kind="user",
        scope_key=user.id,
        directory=store.directory,
        force_rebuild=True,
    )
    return {"rebuilt": True, "indexed_files": indexed_files}


@user_router.get("/files/{filename}")
async def read_user_memory_file(filename: str, user: CurrentUser):
    """读取当前用户的单个记忆文件。"""
    return _text_response(await _run(lambda: _user_store(user), lambda store: store.read(filename)))


@user_router.put("/files/{filename}")
async def write_user_memory_file(filename: str, request: Request, user: CurrentUser):
    """幂等写入当前用户的单个记忆文件并同步检索索引。"""
    content = await request.body()
    directory = await _run(
        lambda: _user_store(user),
        lambda store: (store.write(filename, content), store.directory)[1],
    )
    await sync_user_memory_search_best_effort(user.id, directory)
    return {"name": filename}


@user_router.delete("/files/{filename}")
async def delete_user_memory_file(filename: str, user: CurrentUser):
    """删除当前用户的单个记忆文件并同步检索索引。"""
    directory = await _run(
        lambda: _user_store(user),
        lambda store: (store.delete(filename), store.directory)[1],
    )
    await sync_user_memory_search_best_effort(user.id, directory)
    return {"name": filename}


@user_router.post("/clear")
async def clear_user_memory(user: CurrentUser):
    """清空当前用户的记忆事实和旧文件并同步检索索引。"""
    store = await _run(lambda: _user_store(user), _clear)
    await sync_user_memory_search_best_effort(user.id, store.directory)
    return {"cleared": True}


@project_router.get("")
async def list_project_memory(project_name: str):
    """列出项目的记忆目录内容。"""
    return await _run(lambda: _project_store(project_name), lambda store: store.overview())


@project_router.get("/search")
async def search_project_memory(
    project_name: str,
    q: str = Query(default=""),
    limit: int = Query(default=20, ge=1, le=100),
    rebuild: bool = Query(default=False),
):
    """检索项目的记忆 Wiki（自动与磁盘 Markdown 同步，兼容 SQLite 与 PostgreSQL）。"""
    store = await asyncio.to_thread(_project_store, project_name)
    result = await search_scope_with_factory(
        scope_kind="project",
        scope_key=project_name,
        directory=store.directory,
        query=q,
        limit=limit,
        rebuild=rebuild,
    )
    return result.to_dict()


@project_router.post("/rebuild-index")
async def rebuild_project_memory_index(project_name: str):
    """从磁盘 Markdown 全量重建项目的记忆检索索引。"""
    store = await asyncio.to_thread(_project_store, project_name)
    indexed_files = await sync_scope_with_factory(
        scope_kind="project",
        scope_key=project_name,
        directory=store.directory,
        force_rebuild=True,
    )
    return {"rebuilt": True, "indexed_files": indexed_files}


@project_router.get("/files/{filename}")
async def read_project_memory_file(project_name: str, filename: str):
    """读取项目的单个记忆文件。"""
    return _text_response(await _run(lambda: _project_store(project_name), lambda store: store.read(filename)))


@project_router.put("/files/{filename}")
async def write_project_memory_file(project_name: str, filename: str, request: Request):
    """幂等写入项目的单个记忆文件并同步检索索引。"""
    content = await request.body()
    project_dir = await _run(
        lambda: _project_store(project_name),
        lambda store: (store.write(filename, content), store.project_dir)[1],
    )
    if project_dir is not None:
        await sync_project_memory_search_best_effort(project_name, project_dir)
    return {"name": filename}


@project_router.delete("/files/{filename}")
async def delete_project_memory_file(project_name: str, filename: str):
    """删除项目的单个记忆文件（移入项目回收站）并同步检索索引。"""
    project_dir = await _run(
        lambda: _project_store(project_name),
        lambda store: (store.delete(filename), store.project_dir)[1],
    )
    if project_dir is not None:
        await sync_project_memory_search_best_effort(project_name, project_dir)
    return {"name": filename}


@project_router.post("/clear")
async def clear_project_memory(project_name: str):
    """清空项目记忆事实，将旧文件移入项目回收站并同步检索索引。"""
    store = await _run(lambda: _project_store(project_name), _clear)
    if store.project_dir is not None:
        await sync_project_memory_search_best_effort(project_name, store.project_dir)
    return {"cleared": True}


class MemorySettings(BaseModel):
    enabled: bool = Field(strict=True)


def _fact_store(request: Request, user: CurrentUserInfo) -> FactStore:
    project = request.path_params.get("project_name")
    store = _project_store(project) if project else _user_store(user)
    return FactStore(store.directory, store.project_dir)


def _overview(store: FactStore, user: CurrentUserInfo) -> dict[str, Any]:
    enabled = store.enabled()
    global_enabled = FactStore(_user_store(user).directory).enabled() if store.project_name else enabled
    return {
        "enabled": enabled,
        "global_enabled": global_enabled,
        "facts": ranked(store.active()) if enabled and global_enabled else [],
    }


@user_router.get("/facts")
@project_router.get("/facts")
async def list_facts(request: Request, user: CurrentUser):
    return await run_sync_transaction(lambda: _overview(_fact_store(request, user), user))


@user_router.put("/settings")
@project_router.put("/settings")
async def set_memory(request: Request, user: CurrentUser, data: MemorySettings):
    def change():
        store = _fact_store(request, user)
        store.set_enabled(data.enabled)
        return _overview(store, user)

    return await run_sync_transaction(change)


@user_router.post("/facts")
@project_router.post("/facts")
async def add_fact(request: Request, user: CurrentUser, data: FactInput):
    return await run_sync_transaction(lambda: _fact_store(request, user).save(data, "user", allow_overwrite=False))


@user_router.put("/facts/{fact_id}")
@project_router.put("/facts/{fact_id}")
async def edit_fact(request: Request, user: CurrentUser, data: FactInput, fact_id: str):
    return await run_sync_transaction(lambda: _fact_store(request, user).save(data, "user", fact_id))


@user_router.delete("/facts/{fact_id}")
@project_router.delete("/facts/{fact_id}")
async def delete_fact(request: Request, user: CurrentUser, fact_id: str):
    await run_sync_transaction(lambda: _fact_store(request, user).archive(fact_id))
    return {"archived": fact_id}
