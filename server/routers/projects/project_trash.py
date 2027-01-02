"""项目回收站：列出删除记录、恢复、下载记录里的文件、彻底删除与清空。彻底删除与清空只开放给创作者：不给 Agent 工具，服务端也拒绝内嵌 Agent 的令牌。"""

import asyncio
import logging
from pathlib import Path

from fastapi import APIRouter, Depends, Query

from lib.infra.api_errors import NotFoundError
from lib.infra.async_thread import run_sync_transaction
from lib.material.formal_objects import reconcile_and_collect, reconcile_project_references
from lib.material.work_files import open_archived_file_stream
from lib.project import project_trash
from lib.project.project_change_hints import project_change_source
from server.http.auth import reject_embedded_agent
from server.routers.projects.file_view import content_media_type, resolve_project_dir, stream_chunks, stream_file

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/projects/{project_name}/trash")


async def _collect_released_objects(project_name: str) -> None:
    """彻底删除的记录不再持有正式对象：重算项目的引用，回收失去全部引用的对象。

    失败只记日志：记录已删除，引用多留只会让对象晚些回收，维护循环会再重算一次。
    """
    try:
        await reconcile_and_collect(project_name, await asyncio.to_thread(resolve_project_dir, project_name))
    except Exception:
        logger.warning("回收站清除后回收正式对象失败 project=%s", project_name, exc_info=True)


@router.get("")
async def list_trash(project_name: str):
    def _sync() -> dict[str, object]:
        records = project_trash.list_records(resolve_project_dir(project_name))
        return {
            "records": [record.to_dict() for record in records],
            "total_size": sum(record.size for record in records),
            "retention_days": project_trash.RETENTION.days,
        }

    return await asyncio.to_thread(_sync)


@router.post("/{record_id}/restore")
async def restore_trash_record(project_name: str, record_id: str):
    def _sync() -> tuple[Path, dict[str, object]]:
        with project_change_source("webui"):
            project_dir = resolve_project_dir(project_name)
            return project_dir, project_trash.restore(project_dir, record_id).to_dict()

    project_dir, result = await run_sync_transaction(_sync)
    try:
        await reconcile_project_references(project_name, project_dir)
    except Exception:
        logger.warning("回收站恢复后重算正式对象引用失败 project=%s", project_name, exc_info=True)
    return result


@router.get("/{record_id}/files")
async def download_trash_record_file(project_name: str, record_id: str, path: str = Query(...)):
    """下载记录里的一个被删文件：降级恢复后只能下载的结构文件从这里取回。"""
    name = Path(path).name

    def _sync():
        directory = resolve_project_dir(project_name)
        media_type = content_media_type(name)
        try:
            handle, info = project_trash.open_record_file(directory, record_id, path)
        except NotFoundError:
            remote = project_trash.archived_remote_file(directory, record_id, path)
            if remote is None:
                raise
            return None, 0, remote, media_type
        return handle, info.st_size, None, media_type

    handle, size, remote, media_type = await asyncio.to_thread(_sync)
    if remote is not None:
        remote_size, chunks = await open_archived_file_stream(remote)
        return stream_chunks(chunks, remote_size, name, media_type, download=True)
    assert handle is not None
    return stream_file(handle, size, name, media_type, download=True)


@router.delete("/{record_id}", dependencies=[Depends(reject_embedded_agent)])
async def purge_trash_record(project_name: str, record_id: str):
    def _sync() -> None:
        with project_change_source("webui"):
            project_trash.purge(resolve_project_dir(project_name), record_id)

    await run_sync_transaction(_sync)
    await _collect_released_objects(project_name)
    return {"success": True}


@router.delete("", dependencies=[Depends(reject_embedded_agent)])
async def empty_trash(project_name: str):
    def _sync() -> int:
        with project_change_source("webui"):
            return project_trash.empty(resolve_project_dir(project_name))

    purged = await run_sync_transaction(_sync)
    await _collect_released_objects(project_name)
    return {"purged": purged}
