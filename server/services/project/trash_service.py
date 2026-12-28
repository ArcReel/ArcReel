"""Host-neutral project-trash tools: move an unreferenced file or a non-current history version into the project
trash, list deletion records, restore a record.

There is deliberately no purge or empty tool: those are irreversible and belong to the creator alone
(ADR 0024). Deletion reuses the file-view check, so the reference index is rebuilt under the
project lock before anything moves; the record's origin is the Agent because the change source is not ``webui``.
A remote history version whose local cache was cleared is fetched first, exactly as in the file view.
"""

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from lib.i18n import DEFAULT_LOCALE
from lib.i18n import _ as translate
from lib.infra.api_errors import ApiError, ConflictError, NotFoundError
from lib.infra.async_thread import run_sync_transaction
from lib.project import project_trash
from lib.project.file_view import local_file, move_file_to_trash
from lib.project.project_change_hints import project_change_source
from lib.project.project_migration_failure import MIGRATION_FAILURE_CODE, UnsupportedProjectSchemaError
from server.services.runtime import (
    CallerContext,
    NoArguments,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolRequest,
    tool_error,
    tool_problem,
)

logger = logging.getLogger(__name__)


class DeleteProjectFileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str = Field(min_length=1, description="项目内相对路径（正斜杠），如 storyboards/scene_E1S02.png")


class RestoreTrashRecordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    record_id: str = Field(
        min_length=1, description="删除记录 ID，取自 list_trash_records 或 delete_project_file 的结果"
    )


async def _run(operation: str, write: bool, func: Callable[[], Any], *, project_name: str = "") -> ToolOutcome[Any]:
    """在线程里执行回收站操作；领域异常按默认语言转述，问题码沿用异常的 i18n key。"""

    def guarded() -> Any:
        with project_change_source("worker"):
            return func()

    try:
        value = await (run_sync_transaction(guarded) if write else asyncio.to_thread(guarded))
    except ApiError as exc:
        return _problem(exc)
    except UnsupportedProjectSchemaError as exc:
        return _problem(
            ConflictError(MIGRATION_FAILURE_CODE, name=exc.project_name or project_name, reason=exc.violation)
        )
    except OSError:
        logger.exception("回收站操作 I/O 失败 operation=%s", operation)
        return tool_problem(translate("internal_server_error", DEFAULT_LOCALE), code="internal_error")
    except Exception as exc:
        return tool_error(operation, exc)
    return ToolOutcome(value=value)


def _problem(exc: ApiError) -> ToolOutcome[Any]:
    return tool_problem(translate(exc.key, DEFAULT_LOCALE, **exc.params), code=exc.key, params=exc.params or None)


async def _resolve_project_dir(operation: str, services: Services, project_name: str) -> Path | ToolOutcome[Any]:
    try:
        return await asyncio.to_thread(services.projects.get_project_path, project_name)
    except FileNotFoundError, NotADirectoryError:
        return _problem(NotFoundError("project_not_found", name=project_name))
    except ValueError as exc:
        return tool_problem(str(exc), code="invalid_input")
    except OSError:
        logger.exception("回收站操作 I/O 失败 operation=%s", operation)
        return tool_problem(translate("internal_server_error", DEFAULT_LOCALE), code="internal_error")
    except Exception as exc:
        return tool_error(operation, exc)


async def delete_project_file(
    request: ToolRequest[DeleteProjectFileRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    path = request.value.path
    try:
        project_dir = await asyncio.to_thread(services.projects.get_project_path, scope.project_name)
    except FileNotFoundError, NotADirectoryError:
        return _problem(NotFoundError("file_not_found", path=path))
    except ValueError as exc:
        return tool_problem(str(exc), code="invalid_input")
    except OSError:
        logger.exception("回收站操作 I/O 失败 operation=delete_project_file")
        return tool_problem(translate("internal_server_error", DEFAULT_LOCALE), code="internal_error")
    except Exception as exc:
        return tool_error("delete_project_file", exc)

    def delete() -> dict[str, Any]:
        try:
            record = move_file_to_trash(project_dir, path)
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise NotFoundError("file_not_found", path=path) from exc
        return {"record": record.to_dict()}

    from lib.material.materials import delete_project_material, read_index

    matched = next((m for m in await asyncio.to_thread(read_index, project_dir) if m.relative_path == path), None)
    if matched is not None:
        try:
            record = await delete_project_material(
                project_dir, matched.id, require_unreferenced=True, session_factory=services.sessions
            )
            return ToolOutcome(value={"record": record.to_dict()})
        except ValueError, FileNotFoundError:
            return _problem(NotFoundError("file_not_found", path=path))
        except ApiError as exc:
            return _problem(exc)
    if path.startswith("materials/"):
        return _problem(NotFoundError("file_not_found", path=path))
    try:
        async with local_file(project_dir, path, deleting=True):
            return await _run("delete_project_file", True, delete, project_name=scope.project_name)
    except ApiError as exc:
        return _problem(exc)


async def list_trash_records(
    _request: ToolRequest[NoArguments],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    resolved = await _resolve_project_dir("list_trash_records", services, scope.project_name)
    if isinstance(resolved, ToolOutcome):
        return resolved

    def list_all() -> dict[str, Any]:
        records = project_trash.list_records(resolved)
        return {
            "records": [record.to_dict() for record in records],
            "total_size": sum(record.size for record in records),
            "retention_days": project_trash.RETENTION.days,
        }

    return await _run("list_trash_records", False, list_all, project_name=scope.project_name)


async def restore_trash_record(
    request: ToolRequest[RestoreTrashRecordRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    record_id = request.value.record_id
    resolved = await _resolve_project_dir("restore_trash_record", services, scope.project_name)
    if isinstance(resolved, ToolOutcome):
        return resolved

    def restore() -> dict[str, Any]:
        original = dict(project_trash.require_record(resolved, record_id).object)
        result = project_trash.restore(resolved, record_id).to_dict()
        return {**result, "original_object": original}

    return await _run("restore_trash_record", True, restore, project_name=scope.project_name)


def delete_project_file_summary(value: dict[str, Any]) -> str:
    record = value["record"]
    return f"已移入项目回收站：{'、'.join(record['files'])}（删除记录 {record['id']}，保留 {project_trash.RETENTION.days} 天）"


def _identity_notes(value: dict[str, Any]) -> list[str]:
    """对象恢复后换了名或编号时的说明；降级时对象没有按原结构恢复，不说。"""
    original, landed = value.get("original_object", {}), value["object"]
    notes = [
        f"{label}已换：{original[key]} → {landed[key]}"
        for key, label in (("name", "名称"), ("id", "编号"))
        if key in original and landed.get(key) != original[key]
    ]
    if landed.get("kind") == "episode":
        notes.append("这一集排在播出顺序末尾")
    return notes


def restore_trash_record_summary(value: dict[str, Any]) -> str:
    lines = [
        f"{item['original']} → {item['path']}" + ("（作为历史版本加回）" if item["as_history"] else "")
        for item in value["restored"]
    ]
    if not value.get("degraded"):
        return "已恢复：\n" + "\n".join([*lines, *_identity_notes(value)])
    kept = "、".join(value["download_only"])
    return (
        "无法按原结构恢复，只加回了其中的文件"
        + ("：\n" + "\n".join(lines) if lines else "（没有可加回的文件）")
        + (f"\n结构文件 {kept} 留在这条删除记录里，只能由创作者在回收站下载" if kept else "")
    )


__all__ = [
    "DeleteProjectFileRequest",
    "RestoreTrashRecordRequest",
    "delete_project_file",
    "delete_project_file_summary",
    "list_trash_records",
    "restore_trash_record",
    "restore_trash_record_summary",
]
