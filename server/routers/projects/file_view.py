"""文件视图：按目录懒加载项目文件并标出角色，预览与下载任意单个文件（鉴权，含文本与 JSON）。

与匿名媒体端点（``files.public_router``）分开：那边的白名单不变，这里挂在受保护的 router 上。
基础设施文件、符号链接与非法路径一律与文件不存在同形返回 404。缓存已清理的远端内容版本照常列出，
预览、下载与删除前从对象存储取回（见 :mod:`lib.project.file_view`）。
"""

import asyncio
from collections.abc import AsyncIterable
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import quote

from fastapi import APIRouter, Query
from fastapi.responses import StreamingResponse

from lib.infra.api_errors import BadRequestError, NotFoundError
from lib.infra.async_thread import run_sync_transaction
from lib.project.file_view import iter_file_chunks, list_file_view, local_file, move_file_to_trash, open_project_file
from lib.project.project_change_hints import project_change_source
from lib.project.project_manager import get_project_manager
from server.routers.projects._file_responses import guess_media_type

router = APIRouter(prefix="/projects/{project_name}/file-view")

_TEXT_SUFFIXES = frozenset({".txt", ".md", ".json", ".py", ".yaml", ".yml", ".srt", ".log", ".csv"})


def resolve_project_dir(project_name: str) -> Path:
    try:
        return get_project_manager().get_project_path(project_name)
    except ValueError as exc:
        raise BadRequestError("invalid_project_name", name=project_name) from exc
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=project_name) from exc


@router.get("")
async def list_file_view_directory(project_name: str, path: str = Query("")):
    """列出 ``path`` 目录（缺省为项目根）的直接子项。"""

    project_dir = await asyncio.to_thread(resolve_project_dir, project_name)
    try:
        entries = await list_file_view(project_dir, path)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise NotFoundError("file_not_found", path=path) from exc
    return {"path": path, "entries": [entry.to_dict() for entry in entries]}


@router.delete("")
async def delete_file_view_entry(project_name: str, path: str = Query(...)):
    """把一个未引用文件移进项目回收站；其余角色在服务端一律拒绝。"""

    project_dir = await asyncio.to_thread(resolve_project_dir, project_name)

    def _sync() -> dict[str, object]:
        try:
            with project_change_source("webui"):
                record = move_file_to_trash(project_dir, path)
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise NotFoundError("file_not_found", path=path) from exc
        return {"record": record.to_dict()}

    async with local_file(project_dir, path, deleting=True):
        return await run_sync_transaction(_sync)


@router.get("/content")
async def read_file_view_content(project_name: str, path: str = Query(...), download: bool = Query(False)):
    """预览或下载单个文件。"""

    name = Path(path).name
    project_dir = await asyncio.to_thread(resolve_project_dir, project_name)

    def _sync() -> tuple[BinaryIO, int, str]:
        handle, info = open_project_file(project_dir, path)
        return handle, info.st_size, content_media_type(name)

    try:
        async with local_file(project_dir, path):
            handle, size, media_type = await asyncio.to_thread(_sync)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise NotFoundError("file_not_found", path=path) from exc
    return stream_file(handle, size, name, media_type, download=download)


def content_media_type(name: str) -> str:
    """文本类文件按 UTF-8 文本返回，便于预览；其余按扩展名推断（首次调用读系统 mime 表，放进工作线程）。"""
    return "text/plain; charset=utf-8" if Path(name).suffix.lower() in _TEXT_SUFFIXES else guess_media_type(name)


def _stream_headers(size: int | None, name: str, *, download: bool) -> dict[str, str]:
    disposition = "attachment" if download else "inline"
    headers = {
        "Content-Disposition": f"{disposition}; filename*=utf-8''{quote(name)}",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox",
    }
    if size is not None:
        headers["Content-Length"] = str(size)
    return headers


def stream_file(handle: BinaryIO, size: int, name: str, media_type: str, *, download: bool) -> StreamingResponse:
    """把已打开的文件流式返回；项目回收站的下载共用。"""
    return StreamingResponse(
        iter_file_chunks(handle), media_type=media_type, headers=_stream_headers(size, name, download=download)
    )


class _ClosingStreamingResponse(StreamingResponse):
    """在响应结束、异常或客户端中途断开取消任务时确定性调用 ``body_iterator.aclose()``。"""

    async def stream_response(self, send: Any) -> None:
        try:
            await super().stream_response(send)
        finally:
            aclose = getattr(self.body_iterator, "aclose", None)
            if callable(aclose):
                await aclose()


def stream_chunks(
    chunks: AsyncIterable[bytes], size: int | None, name: str, media_type: str, *, download: bool
) -> StreamingResponse:
    """把异步字节块流式返回；供远端对象下载避免整文件缓冲入内存。"""
    return _ClosingStreamingResponse(
        chunks, media_type=media_type, headers=_stream_headers(size, name, download=download)
    )
