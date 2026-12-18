"""已删除项目留在数据库里的记录。

任务、批次、调用记录、助手会话、供应商素材关联与正式对象引用只按项目名关联项目。项目删除后这些行改挂到墓碑名上：费用统计仍按
已删除项目保留，同名新建或导入的项目查不到它们，活动任务的去重也不会把新请求并到旧任务上。
墓碑名带 ``#``，项目名只允许字母、数字与中划线，墓碑名不会与任何项目同名。已删除项目恢复时，记录从墓碑名
改回恢复后的项目名。
"""

import re
from datetime import UTC, datetime

from sqlalchemy import case, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from lib.db.base import utc_now
from lib.db.models.agent_memory_search import AgentMemorySearchDoc
from lib.db.models.api_call import ApiCall
from lib.db.models.asset_library import ProviderAssetLink
from lib.db.models.mcp_server import McpServer
from lib.db.models.object_storage import FormalObjectRef
from lib.db.models.session import AgentSession
from lib.db.models.task import GenerationBatch, Task

_DELETED_MARKER = "#deleted-"
_PROJECT_KEYED_MODELS = (Task, GenerationBatch, ApiCall, AgentSession, ProviderAssetLink)
_DELETED_NAME_RE = re.compile(r"^([A-Za-z0-9-]+)#deleted-(\d{8}T\d{6}Z)$")


def _deleted_project_name(project_name: str, deleted_at: datetime) -> str:
    """项目在 ``deleted_at``（UTC）删除后，其记录改挂的墓碑名，如 ``demo#deleted-20261002T034309Z``。

    前端用量页按这个形式解析出原名与删除日期，改格式时同步 ``frontend/src/components/studio/system-settings/usage/usage-record-format.ts``。
    """
    return f"{project_name}{_DELETED_MARKER}{deleted_at:%Y%m%dT%H%M%SZ}"


def is_deleted_project_name(project_name: str) -> bool:
    """``project_name`` 是否为已删除项目的墓碑名。墓碑名不是合法项目名，按它解析不出项目目录。"""
    return _DELETED_MARKER in project_name


def parse_deleted_project_name(tombstone: str) -> tuple[str, datetime] | None:
    """墓碑名拆回原项目名与删除时间（UTC）；不是墓碑名时为 ``None``。"""
    match = _DELETED_NAME_RE.fullmatch(tombstone)
    if match is None:
        return None
    return match[1], datetime.strptime(match[2], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)


async def _move_project_mcp(session: AsyncSession, source: str, target: str) -> None:
    await session.execute(
        update(McpServer).where(McpServer.scope == "project", McpServer.scope_id == source).values(scope_id=target)
    )


async def _clear_project_memory_index(session: AsyncSession, project_name: str) -> None:
    await session.execute(
        delete(AgentMemorySearchDoc).where(
            AgentMemorySearchDoc.scope_kind == "project", AgentMemorySearchDoc.scope_key == project_name
        )
    )


async def purge_retired_project_records(session: AsyncSession, tombstone: str) -> None:
    await _clear_project_memory_index(session, tombstone)
    await session.execute(delete(McpServer).where(McpServer.scope == "project", McpServer.scope_id == tombstone))


async def retire_project_records(session: AsyncSession, project_name: str) -> tuple[str, list[str]]:
    """在 ``session`` 的事务里取消项目排队中的任务，并把项目的全部记录改挂到墓碑名，返回墓碑名与执行中任务的 id。

    不提交：调用方提交事务，取消与改名一起生效，读侧看不到只做了一半的记录。执行中的任务不可取消，
    照常跑完，结算落在墓碑名下；调用方据返回的 id 作废它们对项目的认领，让它们放弃落盘。不按用户
    区分：项目目录本身不分用户。
    """
    now = utc_now()
    tombstone = _deleted_project_name(project_name, now)
    queued = Task.status == "queued"
    retired_tasks = await session.execute(
        update(Task)
        .where(Task.project_name == project_name)
        .values(
            project_name=tombstone,
            status=case((queued, "cancelled"), else_=Task.status),
            cancelled_by=case((queued, "user"), else_=Task.cancelled_by),
            finished_at=case((queued, now), else_=Task.finished_at),
            updated_at=case((queued, now), else_=Task.updated_at),
        )
        .returning(Task.task_id, Task.status)
    )
    running_task_ids = [task_id for task_id, status in retired_tasks if status == "running"]
    for model in _PROJECT_KEYED_MODELS:
        if model is Task:
            continue
        stmt = update(model).where(model.project_name == project_name)

        await session.execute(stmt.values(project_name=tombstone))
    await session.execute(
        update(FormalObjectRef)
        .where(
            FormalObjectRef.holder_kind == "project",
            FormalObjectRef.holder_id == project_name,
            FormalObjectRef.state != "pending",
        )
        .values(holder_kind="deleted_project", holder_id=tombstone)
    )
    await _move_project_mcp(session, project_name, tombstone)
    await _clear_project_memory_index(session, project_name)
    return tombstone, running_task_ids


async def restore_project_records(session: AsyncSession, tombstone: str, project_name: str) -> None:
    """把挂在墓碑名 ``tombstone`` 下的全部记录改回 ``project_name``。不提交；删除时取消的任务保持已取消。"""
    await session.execute(
        update(FormalObjectRef)
        .where(FormalObjectRef.holder_kind == "deleted_project", FormalObjectRef.holder_id == tombstone)
        .values(holder_kind="project", holder_id=project_name)
    )
    await _move_project_mcp(session, tombstone, project_name)
    free_tasks = (
        await session.scalars(
            select(Task).where(
                Task.project_name == tombstone,
                Task.task_type.in_(("free_image", "free_video")),
            )
        )
    ).all()
    for task_row in free_tasks:
        task_row.project_name = project_name
        if isinstance(task_row.payload_json, dict) and isinstance(task_row.payload_json.get("spec"), dict):
            spec = dict(task_row.payload_json["spec"])
            if spec.get("scope_kind") == "project":
                spec["project_name"] = project_name
                task_row.payload_json = {**task_row.payload_json, "spec": spec}
        if isinstance(task_row.execution_checkpoint_json, dict) and isinstance(
            task_row.execution_checkpoint_json.get("spec"), dict
        ):
            spec = dict(task_row.execution_checkpoint_json["spec"])
            if spec.get("scope_kind") == "project":
                spec["project_name"] = project_name
                updated_cp = {**task_row.execution_checkpoint_json, "spec": spec}
                if "project_name" in updated_cp:
                    updated_cp["project_name"] = project_name
                task_row.execution_checkpoint_json = updated_cp
    if free_tasks:
        await session.flush()
    for model in _PROJECT_KEYED_MODELS:
        await session.execute(update(model).where(model.project_name == tombstone).values(project_name=project_name))


async def retired_agent_session_ids(session: AsyncSession, tombstone: str) -> list[str]:
    """挂在墓碑名 ``tombstone`` 下的助手会话的 SDK 会话 id。"""
    rows = await session.scalars(select(AgentSession.sdk_session_id).where(AgentSession.project_name == tombstone))
    return list(rows)


__all__ = [
    "is_deleted_project_name",
    "parse_deleted_project_name",
    "purge_retired_project_records",
    "restore_project_records",
    "retire_project_records",
    "retired_agent_session_ids",
]
