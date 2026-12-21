"""Agent 记忆的两根对称 REST 路由：用户记忆与项目记忆。"""

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from lib.agent.agent_memory_store import AgentMemoryStore
from lib.agent.memory_facts import FactInput, FactStore, pack_digest
from lib.agent.memory_search import search_facts
from lib.infra.api_errors import BadRequestError, ConflictError, NotFoundError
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


def _clear(store: AgentMemoryStore) -> None:
    FactStore(store.directory, store.project_dir).clear()


def _text_response(content: bytes) -> Response:
    return Response(content=content, media_type=_TEXT_MEDIA_TYPE)


@user_router.get("")
async def list_user_memory(user: CurrentUser):
    """列出当前用户的记忆目录内容。"""
    return await _run(lambda: _user_store(user), lambda store: store.overview())


@user_router.get("/files/{filename}")
async def read_user_memory_file(filename: str, user: CurrentUser):
    """读取当前用户的单个记忆文件。"""
    return _text_response(await _run(lambda: _user_store(user), lambda store: store.read(filename)))


@user_router.put("/files/{filename}")
@user_router.delete("/files/{filename}")
@project_router.put("/files/{filename}")
@project_router.delete("/files/{filename}")
async def legacy_memory_read_only(filename: str, user: CurrentUser):
    raise ConflictError("memory_legacy_read_only")


@user_router.post("/clear")
async def clear_user_memory(user: CurrentUser):
    """清空当前用户的记忆事实和旧文件。"""
    await _run(lambda: _user_store(user), _clear)
    return {"cleared": True}


@project_router.get("")
async def list_project_memory(project_name: str):
    """列出项目的记忆目录内容。"""
    return await _run(lambda: _project_store(project_name), lambda store: store.overview())


@project_router.get("/files/{filename}")
async def read_project_memory_file(project_name: str, filename: str):
    """读取项目的单个记忆文件。"""
    return _text_response(await _run(lambda: _project_store(project_name), lambda store: store.read(filename)))


@project_router.post("/clear")
async def clear_project_memory(project_name: str):
    """清空项目记忆事实，将旧文件移入项目回收站。"""
    await _run(lambda: _project_store(project_name), _clear)
    return {"cleared": True}


class MemorySettings(BaseModel):
    enabled: bool = Field(strict=True)


def _fact_store(request: Request, user: CurrentUserInfo) -> FactStore:
    project = request.path_params.get("project_name")
    store = _project_store(project) if project else _user_store(user)
    return FactStore(store.directory, store.project_dir)


def _overview(store: FactStore, user: CurrentUserInfo, q: str = "") -> dict[str, Any]:
    enabled = store.enabled()
    shared = FactStore(_user_store(user).directory) if store.project_name else store
    global_enabled = shared.enabled() if store.project_name else enabled
    visible = enabled and global_enabled
    facts = store.facts(include_archived=True) if visible else []
    active = [fact for fact in facts if fact.status == "active"]
    archived = [fact for fact in facts if fact.status == "archived"]
    context = active + shared.active() if visible and store.project_name else active
    return {
        "enabled": enabled,
        "global_enabled": global_enabled,
        "total_active": len(active),
        "archived_count": len(archived),
        "overflow_count": pack_digest(search_facts(context)).overflow_count,
        "facts": search_facts(active, q),
        "archived_facts": search_facts(archived, q),
    }


@user_router.get("/facts")
@project_router.get("/facts")
async def list_facts(request: Request, user: CurrentUser, q: str = ""):
    return await run_sync_transaction(lambda: _overview(_fact_store(request, user), user, q))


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


@user_router.post("/facts/{fact_id}/restore")
@project_router.post("/facts/{fact_id}/restore")
async def restore_fact(request: Request, user: CurrentUser, fact_id: str):
    return await run_sync_transaction(lambda: _fact_store(request, user).change(fact_id, "restore"))


@user_router.post("/facts/{fact_id}/undo")
@project_router.post("/facts/{fact_id}/undo")
async def undo_fact(request: Request, user: CurrentUser, fact_id: str):
    return await run_sync_transaction(lambda: _fact_store(request, user).change(fact_id, "undo"))
