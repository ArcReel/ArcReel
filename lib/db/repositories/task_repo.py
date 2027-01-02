"""Async repository for generation task queue."""

import logging
import sqlite3
import uuid
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

from sqlalchemy import ColumnElement, String, case, cast, column, func, literal, select, update, values
from sqlalchemy import delete as sa_delete
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from lib.backends.providers import CallStatus
from lib.db.base import DEFAULT_USER_ID, as_utc, dt_to_iso, utc_now
from lib.db.models.api_call import ApiCall
from lib.db.models.task import BatchTask, GenerationBatch, Task, WorkerLease
from lib.db.models.wakeup_delivery import AgentWakeupDelivery
from lib.db.repositories.base import BaseRepository, rowcount
from lib.episode.episode_ids import parse_episode_resource_id
from lib.generation.spec import GenerationSpec
from lib.generation.task_failure import bound_reason, collapse_cascade_reason, encode_failure, parse_failure
from lib.generation.task_terminal_events import TERMINAL_TASK_STATUSES
from lib.infra.async_thread import EventLoopBridge, run_sync_transaction, settle_transaction
from lib.infra.error_params import FAILURE_MESSAGE_LIMIT

logger = logging.getLogger(__name__)

type TaskCommitGuard = Callable[[str], AbstractContextManager[None]]

ACTIVE_TASK_STATUSES = ("queued", "running")
ACTIVE_TASK_SNAPSHOT_LIMIT = 5000
_PRIVATE_TASK_FIELDS = ("_request_identity", "_origin_window_id")
_SQL_IN_CHUNK = 500
_FORMAL_TASK_TYPES = frozenset(
    {
        "storyboard",
        "grid",
        "character",
        "character_derivative",
        "character_view",
        "character_view_pack",
        "scene_derivative",
        "scene",
        "prop",
        "product",
        "video",
        "reference_video",
    }
)


class ChunkIntegrityConflict(Exception):
    """Chunked batch insert hit an IntegrityError; caller should fall back to single-task enqueue."""


@dataclass(frozen=True, slots=True)
class BatchEnqueueItem:
    index: int
    task_type: str
    media_type: str
    resource_id: str
    payload: dict[str, Any]
    script_file: str | None
    resource_type: str | None
    source: str
    dependency_resource_id: str | None
    dependency_task_id: str | None
    dependency_group: str | None
    dependency_index: int | None
    provider_id: str | None
    unit_ids: tuple[str, ...]
    dedupe_matches: Callable[[dict[str, Any]], bool]


@dataclass(frozen=True, slots=True)
class BatchEnqueueOutcome:
    index: int
    receipt: dict[str, Any] | None = None
    conflict_task_id: str | None = None
    conflict_payload: dict[str, Any] | None = None
    dependency_failed_resource_id: str | None = None


class DuplicateClientRequestBatch(Exception):
    """Concurrent formal batch insert collided with an existing client_request_id."""

    def __init__(self, batch_id: str) -> None:
        self.batch_id = batch_id
        super().__init__(batch_id)


def _active_dedupe_clauses(
    *,
    project_name: str,
    user_id: str,
    task_type: str,
    script_file: str | None,
    resource_type: str | None,
) -> list[ColumnElement[bool]]:
    """``idx_tasks_dedupe_active`` 去重键中与 ``resource_id`` 无关的那部分匹配条件。

    ``enqueue`` 的 ``IntegrityError`` 回查与 :meth:`TaskRepository.get_active_tasks_for_resources`
    共用这一份，去重口径只有一处定义。``script_file`` / ``resource_type`` 以空串归一，与索引
    表达式里的 ``COALESCE`` 对齐。
    """
    return [
        Task.project_name == project_name,
        Task.user_id == user_id,
        Task.task_type == task_type,
        func.coalesce(Task.script_file, "") == (script_file or ""),
        func.coalesce(Task.resource_type, "") == (resource_type or ""),
        Task.status.in_(ACTIVE_TASK_STATUSES),
    ]


def _encode_bounded_cascade_failure(*, dependency_task_id: str, reason: str) -> str:
    reason = collapse_cascade_reason(reason)
    encoded = encode_failure("cascade_blocked_dependency", dependency_task_id=dependency_task_id, reason=reason)
    if len(encoded) <= FAILURE_MESSAGE_LIMIT:
        return encoded

    overhead = len(encode_failure("cascade_blocked_dependency", dependency_task_id=dependency_task_id, reason=""))
    budget = max(FAILURE_MESSAGE_LIMIT - overhead, 0)
    for _ in range(5):
        reason = bound_reason(reason, budget)
        encoded = encode_failure("cascade_blocked_dependency", dependency_task_id=dependency_task_id, reason=reason)
        overflow = len(encoded) - FAILURE_MESSAGE_LIMIT
        if overflow <= 0 or budget <= 0:
            break
        budget = max(budget - overflow, 0)
    return encoded


def _as_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def _task_to_dict(row: Task) -> dict[str, Any]:
    return {
        "task_id": row.task_id,
        "batch_id": row.batch_id,
        "scope_kind": row.scope_kind,
        "candidate_group_id": row.candidate_group_id,
        "candidate_index": row.candidate_index,
        "client_request_id": row.client_request_id,
        "project_name": row.project_name,
        "task_type": row.task_type,
        "media_type": row.media_type,
        "resource_id": row.resource_id,
        "resource_type": row.resource_type,
        "script_file": row.script_file,
        "payload": {k: v for k, v in _as_dict(row.payload_json).items() if k not in _PRIVATE_TASK_FIELDS},
        "status": row.status,
        "result": _as_dict(row.result_json),
        "error_message": row.error_message,
        "source": row.source,
        "dependency_task_id": row.dependency_task_id,
        "dependency_group": row.dependency_group,
        "dependency_index": row.dependency_index,
        "cancelled_by": row.cancelled_by,
        "provider_id": row.provider_id,
        "provider_job_id": row.provider_job_id,
        "provider_endpoint": row.provider_endpoint,
        "submitted_base_url": row.submitted_base_url,
        "execution_checkpoint_json": row.execution_checkpoint_json,
        "queued_at": dt_to_iso(row.queued_at),
        "started_at": dt_to_iso(row.started_at),
        "finished_at": dt_to_iso(row.finished_at),
        "updated_at": as_utc(row.updated_at).isoformat(timespec="microseconds"),
        "user_id": row.user_id,
    }


def _receipt(tasks: Sequence[Task], deduped: bool) -> dict[str, Any]:
    first = tasks[0]
    return {
        "batch_id": first.batch_id,
        "task_id": first.task_id,
        "status": first.status,
        "existing_task_id": first.task_id if deduped else None,
        "candidate_group_id": first.candidate_group_id,
        "deduped": deduped,
        "tasks": [{"task_id": t.task_id, "status": t.status, "candidate_index": t.candidate_index} for t in tasks],
    }


class TaskNotCancellableError(Exception):
    """任务已开始执行，不可取消：取消只对 queued 开放，执行中的任务照常跑完。"""

    def __init__(self, task_id: str) -> None:
        super().__init__(f"任务 '{task_id}' 正在执行，不可取消")
        self.task_id = task_id


def _task_episode(task: Task) -> int | None:
    payload = _as_dict(task.payload_json)
    episode = payload.get("episode")
    if type(episode) is int and episode >= 1:
        return episode
    return parse_episode_resource_id(task.resource_id or "")


class TaskRepository(BaseRepository):
    def __init__(self, session: AsyncSession):
        super().__init__(session)
        self.submitted_batch_id: str | None = None
        self.terminal_tasks: list[dict[str, Any]] = []
        self.terminal_events: list[dict[str, Any]] = []
        self.finished_renders: list[tuple[str, str, dict[str, Any]]] = []

    def _record_terminal_event(self, task: Task, status: str) -> None:
        """非终态调用是空操作：状态守卫兜住未来新增的非终态调用点，避免发出无对应动作的事件。"""
        if status in TERMINAL_TASK_STATUSES:
            project_name, task_id = task.project_name, task.task_id
            event: dict[str, Any] = {
                "task_id": task_id,
                "project_name": project_name,
                "status": status,
                "task_type": task.task_type,
            }
            if task.scope_kind == "global":
                event.update(scope_kind="global", user_id=task.user_id)
            if task.media_type == "render" and project_name:
                self.finished_renders.append((project_name, task_id, _as_dict(task.payload_json)))
            if (episode := _task_episode(task)) is not None:
                event["episode"] = episode
            self.terminal_events.append(event)
            self.terminal_tasks.append(
                {
                    "task_id": task_id,
                    "project_name": project_name,
                    "resource_id": task.resource_id,
                    "candidate_group_id": task.candidate_group_id,
                    "task_type": task.task_type,
                    "media_type": task.media_type,
                    "source": task.source,
                    "status": status,
                    "provider_id": task.provider_id,
                    "has_provider_job": bool(task.provider_job_id),
                    "submitted_base_url": task.submitted_base_url,
                    "payload_json": task.payload_json,
                    "execution_checkpoint_json": task.execution_checkpoint_json,
                    "result_json": task.result_json,
                    "error_message": task.error_message,
                    "queued_at": task.queued_at,
                    "started_at": task.started_at,
                    "finished_at": task.finished_at,
                }
            )

    async def _record_terminal_events(self, task_ids: list[str], status: str) -> None:
        await self.session.flush()
        for start in range(0, len(task_ids), _SQL_IN_CHUNK):
            chunk = task_ids[start : start + _SQL_IN_CHUNK]
            rows = await self.session.execute(
                select(Task).where(Task.task_id.in_(chunk)).execution_options(populate_existing=True)
            )
            for task in rows.scalars():
                self._record_terminal_event(task, status)

    async def candidate_failures(self, project: str, groups: set[str]) -> dict[str, int]:
        rows = await self.session.execute(
            select(Task.candidate_group_id, func.count())
            .where(
                Task.project_name == project,
                Task.candidate_group_id.in_(groups),
                Task.status.in_(("failed", "cancelled")),
            )
            .group_by(Task.candidate_group_id)
        )
        return {group: count for group, count in rows if group}

    async def _find_batch(self, *, project_name: str | None, batch_id: str, user_id: str) -> GenerationBatch | None:
        result = await self.session.execute(
            select(GenerationBatch).where(
                GenerationBatch.batch_id == batch_id,
                GenerationBatch.project_name == project_name,
                GenerationBatch.user_id == user_id,
            )
        )
        return result.scalar_one_or_none()

    async def load_batch_unit_bounds(
        self,
        *,
        project_name: str,
        batch_id: str,
        user_id: str,
    ) -> tuple[frozenset[str], frozenset[str]] | None:
        """Load and parse a batch's requested/blocked unit sets once for whole-batch validation."""
        batch = await self._find_batch(project_name=project_name, batch_id=batch_id, user_id=user_id)
        if batch is None:
            return None
        requested = _as_dict(batch.requested_json)
        requested_ids = frozenset(
            str(uid)
            for item in requested.get("requested", [])
            if isinstance(item, dict) and isinstance((uid := item.get("unit_id")), str)
        )
        blocked_ids = frozenset(
            str(uid)
            for item in _as_list(batch.blocked_json)
            if isinstance(item, dict)
            and isinstance(item.get("item"), dict)
            and isinstance((uid := item["item"].get("unit_id")), str)
        )
        return requested_ids, blocked_ids

    async def _require_batch_units(
        self,
        *,
        project_name: str,
        batch_id: str,
        unit_ids: tuple[str, ...],
        user_id: str,
    ) -> None:
        bounds = await self.load_batch_unit_bounds(project_name=project_name, batch_id=batch_id, user_id=user_id)
        if bounds is None:
            raise ValueError(f"batch '{batch_id}' does not own unit '{unit_ids[0]}' in project '{project_name}'")
        requested_ids, blocked_ids = bounds
        invalid = next(
            (unit_id for unit_id in unit_ids if unit_id not in requested_ids or unit_id in blocked_ids), None
        )
        if invalid is not None:
            raise ValueError(f"batch '{batch_id}' does not own unit '{invalid}' in project '{project_name}'")

    async def _try_sqlite_writer(self) -> bool:
        # 只尝试一次。编辑或删除不能等在途入队提交，归还连接前恢复原先的等待配置。
        connection = await self.session.connection()
        timeout = (await connection.exec_driver_sql("PRAGMA busy_timeout")).scalar_one()
        try:
            await connection.exec_driver_sql("PRAGMA busy_timeout=0")
            await connection.exec_driver_sql("BEGIN IMMEDIATE")
        except OperationalError as exc:
            if getattr(exc.orig, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY:
                return False
            raise
        finally:
            await connection.exec_driver_sql(f"PRAGMA busy_timeout={timeout}")
        return True

    async def try_lock_render_enqueue(self, task_id: str, *, after_flush: bool) -> bool:
        """在发布引用前和缺行核查前，分别取得同一把事务锁。"""
        if self.session.get_bind().dialect.name == "sqlite":
            # INSERT 成功后本事务已独占写锁。核查从新会话开始，取消也须等连接配置复原。
            return after_flush or await settle_transaction(self._try_sqlite_writer())
        # PG 客户端断线后 COMMIT 仍可能在服务端进行。
        key = int.from_bytes(uuid.UUID(hex=task_id).bytes[:8], signed=True)
        return bool(await self.session.scalar(select(func.pg_try_advisory_xact_lock(key))))

    async def free_receipt(
        self, project_name: str | None, user_id: str, client_request_id: str | None
    ) -> dict[str, Any] | None:
        if client_request_id is None:
            return None
        batch = await self.session.scalar(
            select(GenerationBatch).where(
                GenerationBatch.scope_kind == ("project" if project_name else "global"),
                GenerationBatch.project_name == project_name,
                GenerationBatch.user_id == user_id,
                GenerationBatch.client_request_id == client_request_id,
            )
        )
        if batch is None:
            return None
        if batch.operation not in ("free_image", "free_video"):
            raise ValueError("client_request_id already used for formal generation")
        tasks = (
            await self.session.scalars(
                select(Task).where(Task.batch_id == batch.batch_id).order_by(Task.candidate_index)
            )
        ).all()
        return _receipt(tasks, True)

    async def submit_free(
        self,
        spec: GenerationSpec,
        user_id: str,
        client_request_id: str | None,
        *,
        source: str = "webui",
        origin_session_id: str | None = None,
        origin_tool_call_id: str | None = None,
        origin_input_command: str | None = None,
    ) -> dict[str, Any]:
        if existing := await self.free_receipt(spec.project_name, user_id, client_request_id):
            return existing
        now = utc_now()
        group = "cg_" + uuid.uuid4().hex[:16]
        batch_id = uuid.uuid4().hex
        common = {
            "batch_id": batch_id,
            "project_name": spec.project_name,
            "user_id": user_id,
            "scope_kind": spec.scope_kind,
            "client_request_id": client_request_id,
            "source": source,
        }
        self.session.add(
            GenerationBatch(
                **common,
                operation=spec.task_type,
                origin_session_id=origin_session_id,
                origin_tool_call_id=origin_tool_call_id,
                origin_input_command=origin_input_command,
                created_at=now,
                submission_state="submitted",
                requested_json={"selection": "explicit", "requested": [{"unit_id": group}]},
                blocked_json=[],
            )
        )
        try:
            await self.session.flush()
        except IntegrityError:
            await self.session.rollback()
            if existing := await self.free_receipt(spec.project_name, user_id, client_request_id):
                return existing
            raise
        tasks = [
            Task(
                **common,
                task_id=uuid.uuid4().hex,
                task_type=spec.task_type,
                media_type=spec.media_type,
                provider_id=spec.provider_id,
                candidate_group_id=group,
                candidate_index=i,
                resource_id=group,
                status="queued",
                payload_json={"spec": spec.model_dump(mode="json")},
                queued_at=now,
                updated_at=now,
            )
            for i in range(spec.count)
        ]
        self.session.add_all(tasks)
        await self.session.flush()
        self.session.add_all(
            BatchTask(batch_id=batch_id, task_id=t.task_id, unit_id=group, candidate_index=i)
            for i, t in enumerate(tasks)
        )
        if spec.project_name:
            await self._add_wakeup(
                batch_id, spec.task_type, spec.project_name, user_id, origin_session_id, origin_tool_call_id
            )
        receipt = _receipt(tasks, False)
        await self.session.commit()
        self.submitted_batch_id = batch_id
        return receipt

    async def enqueue(
        self,
        *,
        project_name: str,
        task_type: str,
        media_type: str,
        resource_id: str,
        payload: dict[str, Any] | None = None,
        script_file: str | None = None,
        resource_type: str | None = None,
        source: str = "webui",
        dependency_task_id: str | None = None,
        dependency_group: str | None = None,
        dependency_index: int | None = None,
        user_id: str = DEFAULT_USER_ID,
        provider_id: str | None = None,
        batch_id: str | None = None,
        batch_unit_id: str | None = None,
        batch_unit_ids: tuple[str, ...] = (),
        commit_guard: TaskCommitGuard | None = None,
        new_task_guard: Callable[[AsyncSession, str], Awaitable[None]] | None = None,
        count: int = 1,
        dedupe_guard: Callable[[dict[str, Any], str], None] | None = None,
    ) -> dict[str, Any]:
        unit_ids = tuple(dict.fromkeys((*(batch_unit_ids or ()), *((batch_unit_id,) if batch_unit_id else ()))))
        if unit_ids and batch_id is None:
            raise ValueError("batch_id and at least one batch unit id must be provided together")
        if batch_id is not None:
            if not unit_ids:
                raise ValueError("batch_id and at least one batch unit id must be provided together")
            await self._require_batch_units(
                project_name=project_name,
                batch_id=batch_id,
                unit_ids=unit_ids,
                user_id=user_id,
            )
        now = utc_now()

        # Lock the whole slot, including when candidate zero has already finished.
        if media_type in ("image", "video"):
            slot = (
                *_active_dedupe_clauses(
                    project_name=project_name,
                    user_id=user_id,
                    task_type=task_type,
                    script_file=script_file,
                    resource_type=resource_type,
                ),
                Task.resource_id == resource_id,
            )
            if self.session.get_bind().dialect.name == "postgresql":
                key = repr((project_name, user_id, task_type, script_file or "", resource_type or "", resource_id))
                await self.session.execute(select(func.pg_advisory_xact_lock(func.hashtext(key))))
            else:
                await self.session.execute(update(Task).where(literal(False)).values(status="queued"))
            active = await self.session.scalar(select(Task).where(*slot).limit(1).with_for_update())
            if active and (active.candidate_group_id or count > 1):
                if dedupe_guard:
                    dedupe_guard(_as_dict(active.payload_json), active.task_id)
                if not active.candidate_group_id:
                    raise ValueError("candidate count conflict")
                candidates = (
                    await self.session.scalars(
                        select(Task)
                        .where(Task.candidate_group_id == active.candidate_group_id)
                        .order_by(Task.candidate_index)
                    )
                ).all()
                receipt = _receipt(candidates, True)
                if batch_id and batch_id != active.batch_id:
                    self.session.add_all(
                        BatchTask(
                            batch_id=batch_id,
                            task_id=t.task_id,
                            unit_id=unit_ids[0],
                            additional_unit_ids=list(unit_ids[1:]),
                            candidate_index=t.candidate_index,
                            deduped=True,
                        )
                        for t in candidates
                    )
                    await self.session.flush()
                    await self.session.commit()
                return receipt
            if count > 1 and batch_id is None:
                batch_id = uuid.uuid4().hex
                self.submitted_batch_id = batch_id
                unit_ids = (resource_id,)
                self.session.add(
                    GenerationBatch(
                        batch_id=batch_id,
                        project_name=project_name,
                        user_id=user_id,
                        source=source,
                        operation=task_type,
                        created_at=now,
                        submission_state="submitted",
                        requested_json={"selection": "explicit", "requested": [{"unit_id": resource_id}]},
                        blocked_json=[],
                    )
                )
                await self.session.flush()

        formal = task_type in _FORMAL_TASK_TYPES
        group = "cg_" + uuid.uuid4().hex[:16] if count > 1 or (formal and batch_id) else None
        task_id = uuid.uuid4().hex
        task = Task(
            candidate_group_id=group,
            candidate_index=0 if group else None,
            pick_state="waiting" if count >= 2 else None,
            task_id=task_id,
            batch_id=batch_id,
            project_name=project_name,
            task_type=task_type,
            media_type=media_type,
            resource_id=resource_id,
            script_file=script_file,
            resource_type=resource_type,
            payload_json=payload or {},
            status="queued",
            source=source,
            dependency_task_id=dependency_task_id,
            dependency_group=dependency_group,
            dependency_index=dependency_index,
            provider_id=provider_id,
            queued_at=now,
            updated_at=now,
            user_id=user_id,
        )
        self.session.add(task)
        deduped = False
        existing_task_id: str | None = None
        existing_payload: dict[str, Any] | None = None
        try:
            await self.session.flush()
        except IntegrityError:
            await self.session.rollback()
            lookup = (
                select(Task)
                .where(
                    *_active_dedupe_clauses(
                        project_name=project_name,
                        user_id=user_id,
                        task_type=task_type,
                        script_file=script_file,
                        resource_type=resource_type,
                    ),
                    Task.resource_id == resource_id,
                )
                .order_by(Task.queued_at.desc())
                .limit(1)
            )
            if batch_id is not None:
                # 选中在途任务后，终态写入须等成员提交，否则终态通知查不到复用它的批次。
                if self.session.get_bind().dialect.name == "sqlite":
                    connection = await self.session.connection()
                    await connection.exec_driver_sql("BEGIN IMMEDIATE")
                else:
                    lookup = lookup.with_for_update(read=True)
            existing = (await self.session.execute(lookup)).scalar_one_or_none()
            if existing:
                task_id = existing.task_id
                deduped = True
                existing_task_id = existing.task_id
                loaded_payload: dict[str, Any] = _as_dict(existing.payload_json)
                existing_payload = loaded_payload
                if dedupe_guard is not None:
                    dedupe_guard(loaded_payload, existing.task_id)
                status = existing.status
            else:
                raise
        else:
            if new_task_guard is not None:
                await new_task_guard(self.session, task_id)
            if dependency_task_id:
                # SQLite 已在 flush 时取得写锁。PG 持有上游行的共享锁至提交，避免与终态级联互相漏读。
                parent = (
                    await self.session.execute(
                        select(Task.status, Task.error_message)
                        .where(
                            Task.task_id == dependency_task_id,
                            Task.project_name == project_name,
                            Task.user_id == user_id,
                        )
                        .with_for_update(read=True)
                    )
                ).one_or_none()
                if parent and parent.status in ("failed", "cancelled"):
                    task.status = parent.status
                    task.finished_at = task.updated_at = utc_now()
                    if parent.status == "failed":
                        task.error_message = _encode_bounded_cascade_failure(
                            dependency_task_id=dependency_task_id, reason=parent.error_message or ""
                        )
                    else:
                        task.cancelled_by = "cascade"
            status = task.status

        receipt = None
        ids = [task_id]
        candidates = [task]
        if group and not deduped:
            for index in range(1, count):
                values = {
                    col.name: getattr(task, col.name)
                    for col in Task.__table__.columns
                    if col.name
                    not in ("task_id", "candidate_index", "pick_state", "execution_checkpoint_json", "result_json")
                }
                ids.append(uuid.uuid4().hex)
                candidates.append(Task(**values, task_id=ids[-1], candidate_index=index))
            self.session.add_all(candidates[1:])
            await self.session.flush()
            receipt = _receipt(candidates, False)
        if not deduped and status in TERMINAL_TASK_STATUSES:
            for candidate in candidates:
                self._record_terminal_event(candidate, status)
        if batch_id is not None:
            self.session.add_all(
                BatchTask(
                    batch_id=batch_id,
                    task_id=tid,
                    unit_id=unit_ids[0],
                    additional_unit_ids=list(unit_ids[1:]),
                    candidate_index=i,
                    deduped=deduped,
                )
                for i, tid in enumerate(ids)
            )
            await self.session.flush()

        if commit_guard is None:
            await self.session.commit()
        else:
            # 任务和成员都已 flush。工作线程内核验并持锁至提交完成，事件循环只执行本事务的 commit。
            bridge = EventLoopBridge.capture()

            def guarded_commit() -> None:
                with commit_guard(resource_id):
                    bridge.run(self.session.commit())

            await run_sync_transaction(guarded_commit)

        return receipt or {
            "task_id": task_id,
            "status": status,
            "deduped": deduped,
            "existing_task_id": existing_task_id,
            "_existing_payload": existing_payload,
        }

    async def enqueue_batch_chunk(
        self,
        *,
        project_name: str,
        user_id: str,
        batch_id: str | None,
        items: Sequence[BatchEnqueueItem],
        dependency_task_ids: Mapping[str, str],
        failed_resource_ids: Collection[str] = (),
        any_enqueued_before: bool = False,
        abort_on_first_candidate_conflict: bool = False,
    ) -> list[BatchEnqueueOutcome]:
        """Insert a chunk of single-candidate tasks in one transaction with batched dedupe & conflict checks.

        Preconditions enforced by the caller:
        - Every item has ``count == 1``, no ``commit_guard``, no ``new_task_guard``.
        - Items within the chunk have distinct dedupe keys ``(task_type, script_file, resource_type, resource_id)``.
        - If ``batch_id`` is not None, all ``unit_ids`` have already been validated against batch bounds.
        Raises :class:`ChunkIntegrityConflict` on ``IntegrityError`` after rolling back so the caller
        can fall back cleanly to single-task enqueue.
        """
        if not items:
            return []

        dialect_name = self.session.get_bind().dialect.name
        is_pg = dialect_name == "postgresql"

        # 1. Acquire DB-level write / advisory locks for the chunk.
        if is_pg:
            slot_keys = sorted(
                {
                    repr(
                        (
                            project_name,
                            user_id,
                            item.task_type,
                            item.script_file or "",
                            item.resource_type or "",
                            item.resource_id,
                        )
                    )
                    for item in items
                    if item.media_type in ("image", "video")
                }
            )
            if slot_keys:
                key_values = values(column("k", String), name="slot_keys").data([(k,) for k in slot_keys])
                lock_id_expr = func.hashtext(key_values.c.k)
                ordered_locks = select(lock_id_expr.label("lock_id")).distinct().order_by(lock_id_expr).subquery()
                await self.session.execute(select(func.pg_advisory_xact_lock(ordered_locks.c.lock_id)))
        else:
            # Acquires SQLite RESERVED write lock for the whole chunk transaction so dedupe
            # checks and BatchTask membership inserts serialize cleanly with terminal updates.
            await self.session.execute(update(Task).where(literal(False)).values(status="queued"))

        # 2. Batched cross-type conflict check for storyboard <-> image_edit(resource_type="storyboard").
        cross_conflicts: dict[int, tuple[str, dict[str, Any]]] = {}
        cross_groups: dict[tuple[str, str, str | None], list[BatchEnqueueItem]] = {}
        for item in items:
            if item.script_file and (
                item.task_type == "storyboard"
                or (item.task_type == "image_edit" and item.resource_type == "storyboard")
            ):
                editing = item.task_type == "image_edit"
                other_key = (
                    "storyboard" if editing else "image_edit",
                    item.script_file,
                    None if editing else "storyboard",
                )
                cross_groups.setdefault(other_key, []).append(item)
        for (other_task_type, script_file, other_resource_type), group_items in cross_groups.items():
            rids = list(dict.fromkeys(item.resource_id for item in group_items))
            found: dict[str, tuple[str, dict[str, Any]]] = {}
            for start in range(0, len(rids), _SQL_IN_CHUNK):
                chunk_rids = rids[start : start + _SQL_IN_CHUNK]
                rows = (
                    await self.session.execute(
                        select(Task.resource_id, Task.task_id, Task.payload_json)
                        .where(
                            *_active_dedupe_clauses(
                                project_name=project_name,
                                user_id=user_id,
                                task_type=other_task_type,
                                script_file=script_file,
                                resource_type=other_resource_type,
                            ),
                            Task.resource_id.in_(chunk_rids),
                        )
                        .order_by(Task.queued_at, Task.task_id)
                    )
                ).all()
                for rid, tid, payload_json in rows:
                    found.setdefault(rid, (tid, _as_dict(payload_json)))
            for item in group_items:
                if hit := found.get(item.resource_id):
                    cross_conflicts[item.index] = hit

        # 3. Batched active-slot lookup for dedupe / request conflict detection.
        active_by_key: dict[tuple[str, str, str, str], Task] = {}
        lookup_groups: dict[tuple[str, str | None, str | None], list[str]] = {}
        for item in items:
            if item.index in cross_conflicts:
                continue
            lookup_groups.setdefault((item.task_type, item.script_file, item.resource_type), []).append(
                item.resource_id
            )
        for (t_type, s_file, r_type), rids in lookup_groups.items():
            unique_rids = list(dict.fromkeys(rids))
            for start in range(0, len(unique_rids), _SQL_IN_CHUNK):
                chunk_rids = unique_rids[start : start + _SQL_IN_CHUNK]
                stmt = (
                    select(Task)
                    .where(
                        *_active_dedupe_clauses(
                            project_name=project_name,
                            user_id=user_id,
                            task_type=t_type,
                            script_file=s_file,
                            resource_type=r_type,
                        ),
                        Task.resource_id.in_(chunk_rids),
                    )
                    .order_by(Task.queued_at.desc())
                )
                if is_pg:
                    stmt = stmt.with_for_update()
                for active_row in (await self.session.scalars(stmt)).all():
                    key = (t_type, s_file or "", r_type or "", active_row.resource_id)
                    active_by_key.setdefault(key, active_row)

        # Fetch candidate groups for any matched active image/video tasks with candidate_group_id.
        cand_group_ids = list(
            dict.fromkeys(
                row.candidate_group_id
                for row in active_by_key.values()
                if row.candidate_group_id is not None and row.media_type in ("image", "video")
            )
        )
        candidates_by_group: dict[str, list[Task]] = {}
        for start in range(0, len(cand_group_ids), _SQL_IN_CHUNK):
            chunk_gids = cand_group_ids[start : start + _SQL_IN_CHUNK]
            c_rows = (
                await self.session.scalars(
                    select(Task)
                    .where(Task.candidate_group_id.in_(chunk_gids))
                    .order_by(Task.candidate_group_id, Task.candidate_index)
                )
            ).all()
            for crow in c_rows:
                if crow.candidate_group_id is not None:
                    candidates_by_group.setdefault(crow.candidate_group_id, []).append(crow)

        # 4. Batched lookup of external dependency task statuses.
        external_dep_ids = list(
            dict.fromkeys(
                dep_tid
                for item in items
                if (
                    dep_tid := item.dependency_task_id
                    or (dependency_task_ids.get(item.dependency_resource_id) if item.dependency_resource_id else None)
                )
                is not None
            )
        )
        task_statuses: dict[str, tuple[str, str | None]] = {}
        for start in range(0, len(external_dep_ids), _SQL_IN_CHUNK):
            chunk_deps = external_dep_ids[start : start + _SQL_IN_CHUNK]
            dep_stmt = select(Task.task_id, Task.status, Task.error_message).where(
                Task.task_id.in_(chunk_deps),
                Task.project_name == project_name,
                Task.user_id == user_id,
            )
            if is_pg:
                dep_stmt = dep_stmt.with_for_update(read=True)
            for dep_tid, dep_status, dep_err in (await self.session.execute(dep_stmt)).all():
                task_statuses[dep_tid] = (dep_status, dep_err)

        # 5. Assemble new Task and BatchTask rows in exact spec order.
        now = utc_now()
        chunk_task_ids: dict[str, str] = dict(dependency_task_ids)
        chunk_failed: set[str] = set(failed_resource_ids)
        new_tasks: list[Task] = []
        batch_tasks: list[BatchTask] = []
        terminal_new_tasks: list[tuple[Task, str]] = []
        outcomes: list[BatchEnqueueOutcome] = []
        enqueued_any = any_enqueued_before

        for item in items:
            if item.dependency_resource_id and item.dependency_resource_id in chunk_failed:
                outcomes.append(
                    BatchEnqueueOutcome(
                        index=item.index,
                        dependency_failed_resource_id=item.dependency_resource_id,
                    )
                )
                chunk_failed.add(item.resource_id)
                continue

            if conflict := cross_conflicts.get(item.index):
                conflict_tid, conflict_payload = conflict
                if not enqueued_any and (abort_on_first_candidate_conflict or conflict_payload.get("count", 1) > 1):
                    await self.session.rollback()
                    return [
                        BatchEnqueueOutcome(
                            index=item.index,
                            conflict_task_id=conflict_tid,
                            conflict_payload=conflict_payload,
                        )
                    ]
                outcomes.append(
                    BatchEnqueueOutcome(
                        index=item.index,
                        conflict_task_id=conflict_tid,
                        conflict_payload=conflict_payload,
                    )
                )
                chunk_failed.add(item.resource_id)
                continue

            dedupe_key = (item.task_type, item.script_file or "", item.resource_type or "", item.resource_id)
            active = active_by_key.get(dedupe_key)
            if active is not None:
                loaded_payload = _as_dict(active.payload_json)
                if not item.dedupe_matches(loaded_payload):
                    if not enqueued_any and (abort_on_first_candidate_conflict or loaded_payload.get("count", 1) > 1):
                        await self.session.rollback()
                        return [
                            BatchEnqueueOutcome(
                                index=item.index,
                                conflict_task_id=active.task_id,
                                conflict_payload=loaded_payload,
                            )
                        ]
                    outcomes.append(
                        BatchEnqueueOutcome(
                            index=item.index,
                            conflict_task_id=active.task_id,
                            conflict_payload=loaded_payload,
                        )
                    )
                    chunk_failed.add(item.resource_id)
                    continue

                receipt: dict[str, Any]
                if item.media_type in ("image", "video") and active.candidate_group_id:
                    candidates = candidates_by_group.get(active.candidate_group_id) or [active]
                    receipt = _receipt(candidates, True)
                    resolved_task_id = candidates[0].task_id
                    if batch_id and batch_id != active.batch_id:
                        batch_tasks.extend(
                            BatchTask(
                                batch_id=batch_id,
                                task_id=cand.task_id,
                                unit_id=item.unit_ids[0],
                                additional_unit_ids=list(item.unit_ids[1:]),
                                candidate_index=cand.candidate_index,
                                deduped=True,
                            )
                            for cand in candidates
                        )
                else:
                    receipt = {
                        "task_id": active.task_id,
                        "status": active.status,
                        "deduped": True,
                        "existing_task_id": active.task_id,
                    }
                    resolved_task_id = active.task_id
                    if batch_id is not None:
                        batch_tasks.append(
                            BatchTask(
                                batch_id=batch_id,
                                task_id=active.task_id,
                                unit_id=item.unit_ids[0],
                                additional_unit_ids=list(item.unit_ids[1:]),
                                candidate_index=0,
                                deduped=True,
                            )
                        )
                chunk_task_ids[item.resource_id] = resolved_task_id
                enqueued_any = True
                outcomes.append(BatchEnqueueOutcome(index=item.index, receipt=receipt))
                continue

            dep_tid = (
                chunk_task_ids.get(item.dependency_resource_id, item.dependency_task_id)
                if item.dependency_resource_id
                else item.dependency_task_id
            )
            group = "cg_" + uuid.uuid4().hex[:16] if (item.task_type in _FORMAL_TASK_TYPES and batch_id) else None
            task_id = uuid.uuid4().hex
            status = "queued"
            finished_at = None
            error_message = None
            cancelled_by = None
            if dep_tid and (parent := task_statuses.get(dep_tid)):
                parent_status, parent_err = parent
                if parent_status in ("failed", "cancelled"):
                    status = parent_status
                    finished_at = now
                    if parent_status == "failed":
                        error_message = _encode_bounded_cascade_failure(
                            dependency_task_id=dep_tid, reason=parent_err or ""
                        )
                    else:
                        cancelled_by = "cascade"

            task = Task(
                candidate_group_id=group,
                candidate_index=0 if group else None,
                pick_state=None,
                task_id=task_id,
                batch_id=batch_id,
                project_name=project_name,
                task_type=item.task_type,
                media_type=item.media_type,
                resource_id=item.resource_id,
                script_file=item.script_file,
                resource_type=item.resource_type,
                payload_json=item.payload,
                status=status,
                error_message=error_message,
                cancelled_by=cancelled_by,
                source=item.source,
                dependency_task_id=dep_tid,
                dependency_group=item.dependency_group,
                dependency_index=item.dependency_index,
                provider_id=item.provider_id,
                queued_at=now,
                finished_at=finished_at,
                updated_at=now,
                user_id=user_id,
            )
            new_tasks.append(task)
            chunk_task_ids[item.resource_id] = task_id
            task_statuses[task_id] = (status, error_message)
            if status in TERMINAL_TASK_STATUSES:
                terminal_new_tasks.append((task, status))
            if batch_id is not None:
                batch_tasks.append(
                    BatchTask(
                        batch_id=batch_id,
                        task_id=task_id,
                        unit_id=item.unit_ids[0],
                        additional_unit_ids=list(item.unit_ids[1:]),
                        candidate_index=0,
                        deduped=False,
                    )
                )
            receipt = (
                _receipt([task], False)
                if group
                else {
                    "task_id": task_id,
                    "status": status,
                    "deduped": False,
                    "existing_task_id": None,
                }
            )
            enqueued_any = True
            outcomes.append(BatchEnqueueOutcome(index=item.index, receipt=receipt))

        # 6. Bulk flush and commit (safe rollback + IntegrityError signal for single-task fallback).
        try:
            if new_tasks:
                self.session.add_all(new_tasks)
                await self.session.flush()
            if batch_tasks:
                self.session.add_all(batch_tasks)
                await self.session.flush()
            for task, term_status in terminal_new_tasks:
                self._record_terminal_event(task, term_status)
            if new_tasks or batch_tasks:
                await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            raise ChunkIntegrityConflict from exc

        return outcomes

    async def formal_request_batch(self, project_name: str, user_id: str, client_request_id: str) -> str | None:
        return await self.session.scalar(
            select(GenerationBatch.batch_id).where(
                GenerationBatch.project_name == project_name,
                GenerationBatch.user_id == user_id,
                GenerationBatch.scope_kind == "project",
                GenerationBatch.client_request_id == client_request_id,
                GenerationBatch.operation.not_in(("free_image", "free_video")),
            )
        )

    async def _add_wakeup(
        self,
        batch_id: str,
        operation: str,
        project_name: str,
        user_id: str,
        origin_session_id: str | None,
        origin_tool_call_id: str | None,
    ) -> None:
        if origin_session_id:
            await self.session.flush()
            self.session.add(
                AgentWakeupDelivery(
                    delivery_id=uuid.uuid4().hex,
                    origin_session_id=origin_session_id,
                    project_name=project_name,
                    user_id=user_id,
                    tool_call_id=origin_tool_call_id,
                    source_kind="generation_batch",
                    batch_id=batch_id,
                    operation=operation,
                    status="pending",
                    dispatch_attempt_count=0,
                )
            )

    async def create_batch(
        self,
        *,
        batch_id: str,
        project_name: str,
        operation: str,
        requested: dict[str, Any],
        blocked: list[dict[str, Any]],
        source: str,
        client_request_id: str | None = None,
        user_id: str,
        submission_state: str = "submitting",
        origin_session_id: str | None = None,
        origin_tool_call_id: str | None = None,
        origin_input_command: str | None = None,
    ) -> None:
        self.session.add(
            GenerationBatch(
                batch_id=batch_id,
                project_name=project_name,
                operation=operation,
                client_request_id=client_request_id,
                requested_json=requested,
                blocked_json=blocked,
                source=source,
                submission_state=submission_state,
                origin_session_id=origin_session_id,
                origin_tool_call_id=origin_tool_call_id,
                origin_input_command=origin_input_command,
                user_id=user_id,
                created_at=utc_now(),
            )
        )
        try:
            await self._add_wakeup(batch_id, operation, project_name, user_id, origin_session_id, origin_tool_call_id)
            await self.session.commit()
            if submission_state == "submitted":
                self.submitted_batch_id = batch_id
        except IntegrityError:
            await self.session.rollback()
            if client_request_id:
                existing = await self.formal_request_batch(project_name, user_id, client_request_id)
                if existing:
                    raise DuplicateClientRequestBatch(existing) from None
            raise

    async def mark_batch_submitted(
        self,
        *,
        project_name: str,
        batch_id: str,
        user_id: str,
    ) -> bool:
        result = await self.session.execute(
            update(GenerationBatch)
            .where(
                GenerationBatch.batch_id == batch_id,
                GenerationBatch.project_name == project_name,
                GenerationBatch.user_id == user_id,
            )
            .values(submission_state="submitted")
        )
        await self.session.commit()
        if rowcount(result) == 1:
            self.submitted_batch_id = batch_id
            return True
        return False

    async def list_batch_ids_for_tasks(self, task_ids: Collection[str]) -> list[str]:
        if not task_ids:
            return []
        result = await self.session.execute(
            select(BatchTask.batch_id).where(BatchTask.task_id.in_(tuple(task_ids))).distinct()
        )
        return [str(batch_id) for batch_id in result.scalars().all()]

    async def get_batch_wakeup_readiness(
        self,
        *,
        project_name: str | None,
        batch_id: str,
        user_id: str = DEFAULT_USER_ID,
    ) -> tuple[str, bool] | None:
        """Lightweight readiness check returning ``(submission_state, has_active_tasks)`` or ``None`` if missing."""
        has_active = (
            select(literal(1))
            .select_from(BatchTask)
            .join(Task, Task.task_id == BatchTask.task_id)
            .where(
                BatchTask.batch_id == batch_id,
                Task.project_name == project_name,
                Task.user_id == user_id,
                Task.status.in_(ACTIVE_TASK_STATUSES),
            )
            .exists()
        )
        result = await self.session.execute(
            select(GenerationBatch.submission_state, has_active).where(
                GenerationBatch.batch_id == batch_id,
                GenerationBatch.project_name == project_name,
                GenerationBatch.user_id == user_id,
            )
        )
        row = result.one_or_none()
        if row is None:
            return None
        return str(row[0]), bool(row[1])

    async def save_batch_snapshot(
        self,
        *,
        project_name: str,
        batch_id: str,
        requested: dict[str, Any],
        user_id: str,
    ) -> bool:
        result = await self.session.execute(
            update(GenerationBatch)
            .where(
                GenerationBatch.batch_id == batch_id,
                GenerationBatch.project_name == project_name,
                GenerationBatch.user_id == user_id,
            )
            .values(requested_json=requested)
        )
        await self.session.commit()
        return rowcount(result) == 1

    async def get_batch(
        self, *, project_name: str | None, batch_id: str, user_id: str = DEFAULT_USER_ID
    ) -> dict[str, Any] | None:
        batch = await self._find_batch(project_name=project_name, batch_id=batch_id, user_id=user_id)
        if batch is None:
            return None

        rows = await self.session.execute(
            select(BatchTask, Task)
            .join(Task, Task.task_id == BatchTask.task_id)
            .where(
                BatchTask.batch_id == batch_id,
                Task.project_name == batch.project_name,
                Task.user_id == batch.user_id,
            )
        )
        memberships = []
        for membership, task in rows.all():
            item = _task_to_dict(task)
            if isinstance(task.payload_json, dict) and (window_id := task.payload_json.get("_origin_window_id")):
                item["origin_window_id"] = window_id
            item.update(unit_id=membership.unit_id, deduped=membership.deduped)
            memberships.append(item)
            memberships.extend({**item, "unit_id": u} for u in membership.additional_unit_ids or [])

        task_types = {item["task_type"] for item in memberships}
        depth: dict[str, int] = {}
        if task_types:
            depth_rows = await self.session.execute(
                select(Task.task_type, func.count())
                .where(
                    Task.project_name == batch.project_name,
                    Task.user_id == batch.user_id,
                    Task.task_type.in_(task_types),
                    Task.status == "queued",
                )
                .group_by(Task.task_type)
            )
            depth = {str(task_type): int(count) for task_type, count in depth_rows.all()}
        return {
            "batch_id": batch.batch_id,
            "project_name": batch.project_name,
            "operation": batch.operation,
            "requested": batch.requested_json,
            "blocked": batch.blocked_json,
            "source": batch.source,
            "submission_state": batch.submission_state,
            "origin_session_id": batch.origin_session_id,
            "origin_tool_call_id": batch.origin_tool_call_id,
            "user_id": batch.user_id,
            "created_at": dt_to_iso(batch.created_at),
            "memberships": memberships,
            "queue_depth": depth,
        }

    async def discard_duplicate_batch(self, *, project_name: str, batch_id: str, user_id: str) -> None:
        # Only a local submitting batch that owns no work may be collapsed.
        result = await self.session.execute(
            sa_delete(GenerationBatch).where(
                GenerationBatch.batch_id == batch_id,
                GenerationBatch.user_id == user_id,
                GenerationBatch.project_name == project_name,
                GenerationBatch.origin_session_id.is_(None),
                GenerationBatch.submission_state == "submitting",
                ~select(Task.task_id).where(Task.batch_id == batch_id).exists(),
                ~select(BatchTask.task_id).where(BatchTask.batch_id == batch_id, BatchTask.deduped.is_(False)).exists(),
            )
        )
        if rowcount(result) != 1:
            raise ValueError("not a duplicate batch")
        await self.session.commit()

    async def delete_fresh_batch(self, *, project_name: str, batch_id: str, user_id: str) -> int:
        scope = (
            GenerationBatch.batch_id == batch_id,
            GenerationBatch.project_name == project_name,
            GenerationBatch.user_id == user_id,
        )
        if self.session.get_bind().dialect.name == "postgresql":
            await self.session.execute(select(GenerationBatch.batch_id).where(*scope).with_for_update())
        result = await self.session.execute(
            sa_delete(GenerationBatch).where(
                *scope,
                ~select(Task.task_id).where(Task.batch_id == GenerationBatch.batch_id).exists(),
                ~select(BatchTask.task_id).where(BatchTask.batch_id == GenerationBatch.batch_id).exists(),
            )
        )
        deleted = rowcount(result)
        if deleted == 1:
            await self.session.execute(sa_delete(AgentWakeupDelivery).where(AgentWakeupDelivery.batch_id == batch_id))
        await self.session.commit()
        return deleted

    async def get_active_tasks_for_resources(
        self,
        *,
        project_name: str,
        task_type: str,
        resource_ids: list[str],
        script_file: str | None = None,
        resource_type: str | None = None,
        user_id: str = DEFAULT_USER_ID,
    ) -> list[dict[str, Any]]:
        """查询命中 ``idx_tasks_dedupe_active`` 去重键、当前处于活动态的任务。

        match 条件与 :meth:`enqueue` 的 ``IntegrityError`` 分支共用
        :func:`_active_dedupe_clauses`，供调用方在真正入队前探测冲突并拒绝，而不是让
        ``enqueue`` 的原子去重悄悄回退到既有任务。结果按入队时间定序，调用方据此
        组织的文案不随实现漂移。
        """
        if not resource_ids:
            return []
        result = await self.session.execute(
            select(Task)
            .where(
                *_active_dedupe_clauses(
                    project_name=project_name,
                    user_id=user_id,
                    task_type=task_type,
                    script_file=script_file,
                    resource_type=resource_type,
                ),
                Task.resource_id.in_(resource_ids),
            )
            .order_by(Task.queued_at, Task.task_id)
        )
        return [_task_to_dict(t) for t in result.scalars().all()]

    async def retire_queued_text_tasks(self) -> None:
        queued = select(Task.task_id).where(Task.media_type == "text", Task.status == "queued")
        error = encode_failure("legacy_text_task_retired")
        for task_id in (await self.session.scalars(queued)).all():
            if await self._mark_failed_from_status(task_id=task_id, error_message=error, expected_status="queued"):
                await self._cascade_failed_queued(task_id=task_id, error_message=error)
        await self.session.commit()

    async def claim_next(
        self,
        media_type: str,
        *,
        pool_full_providers: frozenset[str] | None = None,
        owned_task_ids: frozenset[str] = frozenset(),
    ) -> dict[str, Any] | None:
        """领取下一个 queued 任务。

        ``pool_full_providers`` 为本 cycle 已知池满的 provider_id 集合（黑名单语义）：
        - ``None`` / 空集合 —— 不做 provider 过滤
        - 非空集合 —— 按排队时记录的 ``provider_id`` 排除这些 provider 的任务，所有任务类型
          同一口径。``provider_id IS NULL`` 的老数据和 ``provider_id`` 不在已知池集合里的任务
          （例如自定义 provider 被删除）都不会被排除，worker claim 后再校验容量。

        记录的 provider 可能已与项目现状不一致，按记录过滤不会让任务永久卡住：黑名单只含
        此刻占满的 provider，它们的在跑任务结束后就会空出槽位，任务届时照常被领取，由执行
        入口按现状核对 provider，不一致时改写记录并原位回队。

        ``owned_task_ids`` 排除仍由 Worker 持有的任务。回队已经提交、旧执行体尚未收到响应时，
        任务应等旧归属释放后才允许下一次认领。

        采用黑名单语义而非白名单（早期实现）的原因：白名单会把"已知但未在当前
        ``_pools`` 里的 provider"任务永久过滤掉（例如自定义 provider 被禁用 / 删除），
        导致静默堆积。黑名单只排除已知池满，未知 provider 任务正常 claim 走 worker
        二次解析（解析失败走 mark_failed 兜底，不会无声卡死）。
        """
        now = utc_now()

        dependency = aliased(Task)
        candidate = (
            select(Task.task_id)
            .outerjoin(dependency, dependency.task_id == Task.dependency_task_id)
            .where(
                Task.status == "queued",
                Task.media_type == media_type,
                Task.dependency_task_id.is_(None) | (dependency.status == "succeeded"),
            )
            .order_by(Task.queued_at)
            .limit(1)
        )
        if pool_full_providers:
            candidate = candidate.where(Task.provider_id.is_(None) | Task.provider_id.not_in(pool_full_providers))
        if owned_task_ids:
            candidate = candidate.where(Task.task_id.not_in(owned_task_ids))

        target_task_id = await self.session.scalar(candidate)
        if target_task_id is None:
            return None

        update_result = await self.session.execute(
            update(Task)
            .where(Task.task_id == target_task_id, Task.status == "queued")
            .values(
                status="running",
                started_at=now,
                updated_at=now,
            )
        )
        if rowcount(update_result) == 0:
            await self.session.rollback()
            return None
        await self.session.flush()

        result = await self.session.execute(select(Task).where(Task.task_id == target_task_id))
        running_task = result.scalar_one()
        task_data = _task_to_dict(running_task)
        # 执行器更新请求摘要时需保留窗口归属。两者均不进入公开任务载荷。
        if isinstance(running_task.payload_json, dict):
            for key in _PRIVATE_TASK_FIELDS:
                if key in running_task.payload_json:
                    task_data[key] = running_task.payload_json[key]
        await self.session.commit()
        return task_data

    async def mark_succeeded(
        self, task_id: str, result: dict[str, Any] | None = None, *, expected_project_name: str | None = None
    ) -> int:
        """任务仍在 running 且项目归属相符时写入成功，返回受影响行数。"""
        now = utc_now()

        statement = update(Task).where(Task.task_id == task_id, Task.status == "running")
        if expected_project_name is not None:
            statement = statement.where(Task.project_name == expected_project_name)
        if result and (
            result.get("material_id")
            or (
                result.get("version")
                and result.get("resource_id")
                and result.get("resource_type") not in (None, "audio", "render")
            )
        ):
            media = Task.media_type.in_(("image", "video")) & ~Task.task_type.startswith("render")
            statement = statement.values(
                eval_state=case((media, "queued"), else_=None), eval_changed_at=case((media, now), else_=None)
            )
        update_result = await self.session.execute(
            statement.values(
                status="succeeded",
                result_json=result or {},
                error_message=None,
                finished_at=now,
                updated_at=now,
            )
        )
        affected = rowcount(update_result)
        if affected == 0:
            return 0

        await self.session.flush()
        res = await self.session.execute(select(Task).where(Task.task_id == task_id))
        done_task = res.scalar_one()
        self._record_terminal_event(done_task, "succeeded")
        await self.session.commit()
        return affected

    async def mark_failed(self, task_id: str, error_message: str, *, expected_project_name: str | None = None) -> int:
        """SQL `WHERE status='running'` 守卫；返回受影响行数。

        rows=0 表示任务已不在 running（已由别的路径落终态），该写入不生效，调用方只记录。
        级联失败（依赖 task）走独立路径。
        """
        affected = await self._mark_failed_from_status(
            task_id=task_id,
            error_message=error_message,
            expected_status="running",
            expected_project_name=expected_project_name,
        )
        if affected == 0:
            return 0

        await self._cascade_failed_queued(task_id=task_id, error_message=error_message)
        await self.session.commit()
        return affected

    async def bulk_mark_failed(self, failures: Sequence[tuple[str, str]]) -> int:
        """Bulk-fail running tasks in one transaction with a single BFS dependent cascade."""
        if not failures:
            return 0

        deduped_errors: dict[str, str] = {}
        for task_id, error_message in failures:
            if task_id not in deduped_errors:
                deduped_errors[task_id] = error_message

        by_bounded_message: dict[str, list[str]] = {}
        for task_id, error_message in deduped_errors.items():
            bounded = bound_reason(error_message, FAILURE_MESSAGE_LIMIT)
            by_bounded_message.setdefault(bounded, []).append(task_id)

        now = utc_now()
        all_target_ids = list(deduped_errors.keys())
        max_existing: Any = None
        for start in range(0, len(all_target_ids), _SQL_IN_CHUNK):
            chunk = all_target_ids[start : start + _SQL_IN_CHUNK]
            chunk_max = await self.session.scalar(select(func.max(Task.updated_at)).where(Task.task_id.in_(chunk)))
            if chunk_max is not None:
                chunk_utc = as_utc(chunk_max)
                if max_existing is None or chunk_utc > max_existing:
                    max_existing = chunk_utc
        if max_existing is not None and max_existing >= now:
            now = max_existing + timedelta(microseconds=1)

        root_error_by_task: dict[str, str] = {}
        for bounded, group_ids in by_bounded_message.items():
            for start in range(0, len(group_ids), _SQL_IN_CHUNK):
                chunk = group_ids[start : start + _SQL_IN_CHUNK]
                res = await self.session.execute(
                    update(Task)
                    .where(Task.task_id.in_(chunk), Task.status == "running")
                    .values(
                        status="failed",
                        error_message=bounded,
                        finished_at=now,
                        updated_at=now,
                    )
                    .returning(Task.task_id)
                )
                for (tid,) in res.all():
                    root_error_by_task[tid] = deduped_errors[tid]

        if not root_error_by_task:
            return 0

        all_failed_ids: list[str] = list(root_error_by_task.keys())
        visited_failed: set[str] = set(all_failed_ids)
        frontier: dict[str, str] = dict(root_error_by_task)
        cascade_now = now
        while frontier:
            frontier_ids = list(frontier.keys())
            dependents: list[tuple[str, str]] = []
            max_dep_updated: Any = None
            for start in range(0, len(frontier_ids), _SQL_IN_CHUNK):
                chunk = frontier_ids[start : start + _SQL_IN_CHUNK]
                dep_rows = await self.session.execute(
                    select(Task.task_id, Task.dependency_task_id, Task.updated_at)
                    .where(Task.dependency_task_id.in_(chunk), Task.status == "queued")
                    .order_by(Task.queued_at.asc())
                )
                for dep_id, parent_id, dep_updated in dep_rows.all():
                    if parent_id is not None and dep_id not in visited_failed:
                        dependents.append((dep_id, parent_id))
                        dep_utc = as_utc(dep_updated)
                        if max_dep_updated is None or dep_utc > max_dep_updated:
                            max_dep_updated = dep_utc
            if not dependents:
                break

            cascade_now = max(utc_now(), cascade_now + timedelta(microseconds=1))
            if max_dep_updated is not None and max_dep_updated >= cascade_now:
                cascade_now = max_dep_updated + timedelta(microseconds=1)

            by_cascade_msg: dict[str, list[tuple[str, str]]] = {}
            for dep_id, parent_id in dependents:
                root_err = frontier[parent_id]
                msg = bound_reason(
                    _encode_bounded_cascade_failure(dependency_task_id=parent_id, reason=root_err),
                    FAILURE_MESSAGE_LIMIT,
                )
                by_cascade_msg.setdefault(msg, []).append((dep_id, root_err))

            next_frontier: dict[str, str] = {}
            for msg, pairs in by_cascade_msg.items():
                dep_ids = [dep_id for dep_id, _ in pairs]
                root_map = dict(pairs)
                for start in range(0, len(dep_ids), _SQL_IN_CHUNK):
                    chunk = dep_ids[start : start + _SQL_IN_CHUNK]
                    upd = await self.session.execute(
                        update(Task)
                        .where(Task.task_id.in_(chunk), Task.status == "queued")
                        .values(
                            status="failed",
                            error_message=msg,
                            finished_at=cascade_now,
                            updated_at=cascade_now,
                        )
                        .returning(Task.task_id)
                    )
                    for (cid,) in upd.all():
                        if cid not in visited_failed:
                            visited_failed.add(cid)
                            all_failed_ids.append(cid)
                            next_frontier[cid] = root_map[cid]
            frontier = next_frontier

        await self._record_terminal_events(all_failed_ids, "failed")
        await self.session.commit()
        return len(root_error_by_task)

    async def retry_artifact_download(self, task_id: str) -> dict[str, Any]:
        """把可恢复的下载失败任务原地翻回 running，并重开原 ApiCall 供 resume 结算。

        派发所需的 ``provider_id`` 一并作为资格条件：状态一旦翻成 running，本方法就已提交，
        派发侧再拒绝就没有回滚点，任务会永久停在 running 上无人接手。
        """
        stored_version = cast(Task.updated_at, String)
        result = await self.session.execute(
            self._scope_query(select(Task, stored_version.label("stored_version")).where(Task.task_id == task_id), Task)
        )
        row = result.one_or_none()
        if row is None:
            raise ValueError(f"task is not eligible for artifact download retry: {task_id}")
        task, version = row
        parsed = parse_failure(task.error_message or "")
        if (
            task.status != "failed"
            or parsed is None
            or parsed[0] != "artifact_download_failed"
            or not task.provider_job_id
            or not task.provider_id
        ):
            raise ValueError(f"task is not eligible for artifact download retry: {task_id}")
        call_row = await self.session.execute(
            select(ApiCall.id)
            .where(
                ApiCall.task_id == task_id,
                ApiCall.status.in_((CallStatus.FAILED, CallStatus.PENDING)),
            )
            .order_by(ApiCall.id.desc())
            .limit(1)
        )
        call_id = call_row.scalars().first()
        if call_id is None:
            raise ValueError(f"task has no settleable api call for artifact download retry: {task_id}")
        call_update = await self.session.execute(
            update(ApiCall)
            .where(ApiCall.id == call_id, ApiCall.status.in_((CallStatus.FAILED, CallStatus.PENDING)))
            .values(
                status=CallStatus.PENDING,
                finished_at=None,
                error_message=None,
                error_code=None,
                error_params=None,
            )
        )
        if rowcount(call_update) != 1:
            await self.session.rollback()
            raise ValueError(f"api call is not eligible for artifact download retry: {call_id}")
        now = utc_now()
        updated_at = max(now, as_utc(task.updated_at) + timedelta(microseconds=1))
        task_update = await self.session.execute(
            update(Task)
            .where(Task.task_id == task_id, Task.status == "failed", stored_version == version)
            .values(status="running", error_message=None, finished_at=None, started_at=now, updated_at=updated_at)
        )
        if rowcount(task_update) != 1:
            await self.session.rollback()
            raise ValueError(f"task is not eligible for artifact download retry: {task_id}")
        await self.session.commit()
        refreshed = await self.session.execute(select(Task).where(Task.task_id == task_id))
        return _task_to_dict(refreshed.scalar_one())

    async def _mark_failed_from_status(
        self,
        *,
        task_id: str,
        error_message: str,
        expected_status: Literal["running", "queued"],
        expected_project_name: str | None = None,
    ) -> int:
        """按预期前态把 task 标 failed 并记终态事件；返回受影响行数，不 commit。"""
        now = utc_now()
        statement = update(Task).where(Task.task_id == task_id, Task.status == expected_status)
        if expected_project_name is not None:
            statement = statement.where(Task.project_name == expected_project_name)
        update_result = await self.session.execute(
            statement.values(
                status="failed",
                error_message=bound_reason(error_message, FAILURE_MESSAGE_LIMIT),
                finished_at=now,
                updated_at=now,
            )
        )
        affected = rowcount(update_result)
        if affected == 0:
            return 0

        await self.session.flush()
        res = await self.session.execute(select(Task).where(Task.task_id == task_id))
        failed_task = res.scalar_one()
        self._record_terminal_event(failed_task, "failed")
        return affected

    async def _cascade_failed_queued(self, *, task_id: str, error_message: str) -> int:
        """按依赖链以分块 BFS 级联标失败。`error_message` 沿链条原样传递（根因，不随层数重新嵌套），
        每层只把自己的直接阻塞方 `task_id` 写入编码——避免深层依赖链把上一层的完整编码串
        再嵌套进新一层 JSON 造成的近指数增长与落库截断损坏。
        """
        visited: set[str] = {task_id}
        frontier: list[str] = [task_id]
        cascaded_ids: list[str] = []
        cascade_now = utc_now()

        while frontier:
            dependents: list[tuple[str, str]] = []
            max_dep_updated: Any = None
            for start in range(0, len(frontier), _SQL_IN_CHUNK):
                chunk = frontier[start : start + _SQL_IN_CHUNK]
                dep_rows = await self.session.execute(
                    select(Task.task_id, Task.dependency_task_id, Task.updated_at)
                    .where(Task.dependency_task_id.in_(chunk), Task.status == "queued")
                    .order_by(Task.queued_at.asc())
                )
                for dep_id, parent_id, dep_updated in dep_rows.all():
                    if parent_id is not None and dep_id not in visited:
                        dependents.append((dep_id, parent_id))
                        if dep_updated is not None:
                            dep_utc = as_utc(dep_updated)
                            if max_dep_updated is None or dep_utc > max_dep_updated:
                                max_dep_updated = dep_utc
            if not dependents:
                break

            cascade_now = max(utc_now(), cascade_now + timedelta(microseconds=1))
            if max_dep_updated is not None and max_dep_updated >= cascade_now:
                cascade_now = max_dep_updated + timedelta(microseconds=1)

            by_cascade_msg: dict[str, list[str]] = {}
            for dep_id, parent_id in dependents:
                msg = bound_reason(
                    _encode_bounded_cascade_failure(dependency_task_id=parent_id, reason=error_message),
                    FAILURE_MESSAGE_LIMIT,
                )
                by_cascade_msg.setdefault(msg, []).append(dep_id)

            next_frontier: list[str] = []
            for msg, dep_ids in by_cascade_msg.items():
                for start in range(0, len(dep_ids), _SQL_IN_CHUNK):
                    chunk = dep_ids[start : start + _SQL_IN_CHUNK]
                    upd = await self.session.execute(
                        update(Task)
                        .where(Task.task_id.in_(chunk), Task.status == "queued")
                        .values(
                            status="failed",
                            error_message=msg,
                            finished_at=cascade_now,
                            updated_at=cascade_now,
                        )
                        .returning(Task.task_id)
                    )
                    for (cid,) in upd.all():
                        if cid not in visited:
                            visited.add(cid)
                            cascaded_ids.append(cid)
                            next_frontier.append(cid)
            frontier = next_frontier

        if cascaded_ids:
            await self._record_terminal_events(cascaded_ids, "failed")
        return len(cascaded_ids)

    async def get_cancel_preview(self, task_id: str) -> dict[str, Any]:
        """预览取消某个排队中任务的影响范围：列出会被一并取消的排队中下游。

        取消只对 ``queued`` 开放；执行中的任务抛 ``TaskNotCancellableError``。终态任务照常
        返回摘要，由调用方决定是否继续。
        """
        result = await self.session.execute(self._scope_query(select(Task).where(Task.task_id == task_id), Task))
        task = result.scalar_one_or_none()
        if not task:
            raise ValueError(f"任务 '{task_id}' 不存在")
        if task.status == "running":
            raise TaskNotCancellableError(task_id)

        task_summary = {
            "task_id": task.task_id,
            "project_name": task.project_name,
            "task_type": task.task_type,
            "resource_id": task.resource_id,
            "status": task.status,
        }

        cascaded = await self._collect_queued_dependents(task_id)
        return {"task": task_summary, "cascaded": cascaded}

    async def _collect_queued_dependents(self, task_id: str) -> list[dict[str, Any]]:
        """以分块 BFS 收集依赖于 task_id 的所有 queued 任务摘要（防环）。"""
        visited: set[str] = {task_id}
        frontier: list[str] = [task_id]
        dependents: list[dict[str, Any]] = []

        while frontier:
            next_frontier: list[str] = []
            for start in range(0, len(frontier), _SQL_IN_CHUNK):
                chunk = frontier[start : start + _SQL_IN_CHUNK]
                result = await self.session.execute(
                    select(Task.task_id, Task.task_type, Task.resource_id, Task.project_name)
                    .where(
                        Task.dependency_task_id.in_(chunk),
                        Task.status == "queued",
                    )
                    .order_by(Task.queued_at.asc())
                )
                for row in result.all():
                    dep_id = row[0]
                    if dep_id not in visited:
                        visited.add(dep_id)
                        dependents.append(
                            {"task_id": dep_id, "task_type": row[1], "resource_id": row[2], "project_name": row[3]}
                        )
                        next_frontier.append(dep_id)
            frontier = next_frontier
        return dependents

    async def cancel_task(self, task_id: str) -> dict[str, Any]:
        """取消一个排队中的任务，并级联取消依赖它的排队中下游。

        - ``queued`` → ``cancelled('user')``，下游 ``cancelled('cascade')``（含 grandchildren）；
        - ``running`` → 抛 ``TaskNotCancellableError``，任务照常跑完；
        - 终态（succeeded/failed/cancelled）→ ``skipped_terminal``。

        读到 queued 后 UPDATE 前被 worker 认领的竞态同样按 running 拒绝。
        """
        result = await self.session.execute(self._scope_query(select(Task).where(Task.task_id == task_id), Task))
        task = result.scalar_one_or_none()
        if not task:
            raise ValueError(f"任务 '{task_id}' 不存在")

        cancelled: list[dict[str, Any]] = []
        skipped_terminal: list[dict[str, Any]] = []
        if task.status in TERMINAL_TASK_STATUSES:
            skipped_terminal.append(_task_to_dict(task))
            return {"cancelled": cancelled, "skipped_terminal": skipped_terminal}

        if await self._mark_cancelled(task.task_id, cancelled_by="user", cancelled=cancelled) is None:
            await self.session.rollback()
            await self.session.refresh(task)
            if task.status in TERMINAL_TASK_STATUSES:
                return {"cancelled": [], "skipped_terminal": [_task_to_dict(task)]}
            raise TaskNotCancellableError(task_id)

        await self.session.commit()
        return {"cancelled": cancelled, "skipped_terminal": skipped_terminal}

    async def cancel_batch_tasks(
        self,
        *,
        project_name: str | None,
        batch_id: str,
        user_id: str = DEFAULT_USER_ID,
    ) -> dict[str, list[str]] | None:
        """Bulk-cancel all queued members of a batch (and queued dependents) in one transaction."""
        batch = await self._find_batch(project_name=project_name, batch_id=batch_id, user_id=user_id)
        if batch is None:
            return None

        member_stmt = self._scope_query(
            select(Task.task_id, Task.status, Task.updated_at)
            .join(BatchTask, Task.task_id == BatchTask.task_id)
            .where(
                BatchTask.batch_id == batch_id,
                Task.project_name == batch.project_name,
                Task.user_id == batch.user_id,
            ),
            Task,
        )
        member_rows = (await self.session.execute(member_stmt)).all()
        initial: dict[str, str] = {}
        max_member_updated: Any = None
        for task_id, status, updated_at in member_rows:
            if task_id not in initial:
                initial[task_id] = status
            if updated_at is not None:
                upd_utc = as_utc(updated_at)
                if max_member_updated is None or upd_utc > max_member_updated:
                    max_member_updated = upd_utc

        active_ids = [tid for tid, status in initial.items() if status in ACTIVE_TASK_STATUSES]
        newly_cancelled_ids: list[str] = []
        visited_cancelled: set[str] = set()
        now = utc_now()
        if max_member_updated is not None and max_member_updated >= now:
            now = max_member_updated + timedelta(microseconds=1)

        if active_ids:
            for start in range(0, len(active_ids), _SQL_IN_CHUNK):
                chunk = active_ids[start : start + _SQL_IN_CHUNK]
                res = await self.session.execute(
                    update(Task)
                    .where(Task.task_id.in_(chunk), Task.status == "queued")
                    .values(
                        status="cancelled",
                        cancelled_by="user",
                        finished_at=now,
                        updated_at=now,
                    )
                    .returning(Task.task_id)
                )
                for (tid,) in res.all():
                    if tid not in visited_cancelled:
                        visited_cancelled.add(tid)
                        newly_cancelled_ids.append(tid)

            frontier = list(newly_cancelled_ids)
            cascade_now = now
            while frontier:
                dep_ids_to_cancel: list[str] = []
                max_dep_updated: Any = None
                for start in range(0, len(frontier), _SQL_IN_CHUNK):
                    chunk = frontier[start : start + _SQL_IN_CHUNK]
                    dep_rows = await self.session.execute(
                        select(Task.task_id, Task.updated_at).where(
                            Task.dependency_task_id.in_(chunk), Task.status == "queued"
                        )
                    )
                    for dep_id, dep_updated in dep_rows.all():
                        if dep_id not in visited_cancelled:
                            dep_ids_to_cancel.append(dep_id)
                            dep_utc = as_utc(dep_updated)
                            if max_dep_updated is None or dep_utc > max_dep_updated:
                                max_dep_updated = dep_utc
                if not dep_ids_to_cancel:
                    break
                cascade_now = max(utc_now(), cascade_now + timedelta(microseconds=1))
                if max_dep_updated is not None and max_dep_updated >= cascade_now:
                    cascade_now = max_dep_updated + timedelta(microseconds=1)
                next_frontier: list[str] = []
                for start in range(0, len(dep_ids_to_cancel), _SQL_IN_CHUNK):
                    chunk = dep_ids_to_cancel[start : start + _SQL_IN_CHUNK]
                    dep_res = await self.session.execute(
                        update(Task)
                        .where(Task.task_id.in_(chunk), Task.status == "queued")
                        .values(
                            status="cancelled",
                            cancelled_by="cascade",
                            finished_at=cascade_now,
                            updated_at=cascade_now,
                        )
                        .returning(Task.task_id)
                    )
                    for (cid,) in dep_res.all():
                        if cid not in visited_cancelled:
                            visited_cancelled.add(cid)
                            newly_cancelled_ids.append(cid)
                            next_frontier.append(cid)
                frontier = next_frontier

            if newly_cancelled_ids:
                await self._record_terminal_events(newly_cancelled_ids, "cancelled")

        remaining_ids = [tid for tid in active_ids if tid not in visited_cancelled]
        current_statuses: dict[str, str] = dict.fromkeys(visited_cancelled, "cancelled")
        for start in range(0, len(remaining_ids), _SQL_IN_CHUNK):
            chunk = remaining_ids[start : start + _SQL_IN_CHUNK]
            rows = await self.session.execute(select(Task.task_id, Task.status).where(Task.task_id.in_(chunk)))
            current_statuses.update(rows.all())

        if active_ids:
            await self.session.commit()

        cancelled: list[str] = []
        skipped_running: list[str] = []
        skipped_terminal: list[str] = []
        for task_id, previous in initial.items():
            if previous in TERMINAL_TASK_STATUSES:
                skipped_terminal.append(task_id)
            elif current_statuses.get(task_id) == "cancelled":
                cancelled.append(task_id)
            elif current_statuses.get(task_id) in ACTIVE_TASK_STATUSES:
                # UPDATE 时仍在运行的成员可能在回读前又被 worker 放回队列。
                skipped_running.append(task_id)
            else:
                skipped_terminal.append(task_id)

        return {
            "cancelled": cancelled,
            "skipped_running": skipped_running,
            "skipped_terminal": skipped_terminal,
        }

    async def _mark_cancelled(
        self,
        task_id: str,
        *,
        cancelled_by: str,
        cancelled: list[dict[str, Any]],
        from_statuses: tuple[str, ...] = ("queued",),
    ) -> dict[str, Any] | None:
        """把 ``from_statuses`` 内的任务落 cancelled 终态，再级联取消排队中的下游。

        用户取消只从 ``queued`` 转移；进程级打断经 ``finalize_interrupted`` 额外放行
        ``running``。下游依赖上游完成才会被认领，上游未完成时下游必然仍在排队，级联只需
        处理 ``queued``。UPDATE 影响 0 行时返回 None。
        """
        now = utc_now()
        stmt = (
            update(Task)
            .where(Task.task_id == task_id, Task.status.in_(from_statuses))
            .values(
                status="cancelled",
                cancelled_by=cancelled_by,
                finished_at=now,
                updated_at=now,
            )
        )
        result = await self.session.execute(stmt)
        if rowcount(result) == 0:
            return None

        await self.session.flush()
        res = await self.session.execute(
            select(Task).where(Task.task_id == task_id).execution_options(populate_existing=True)
        )
        cancelled_task = res.scalar_one()
        task_data = _task_to_dict(cancelled_task)
        self._record_terminal_event(cancelled_task, "cancelled")
        cancelled.append(task_data)

        visited: set[str] = {task_id}
        frontier: list[str] = [task_id]
        cascaded_ids: list[str] = []
        cascade_now = now
        while frontier:
            dep_ids_to_cancel: list[str] = []
            max_dep_updated: Any = None
            for start in range(0, len(frontier), _SQL_IN_CHUNK):
                chunk = frontier[start : start + _SQL_IN_CHUNK]
                dep_rows = await self.session.execute(
                    select(Task.task_id, Task.updated_at)
                    .where(Task.dependency_task_id.in_(chunk), Task.status == "queued")
                    .order_by(Task.queued_at.asc())
                )
                for dep_id, dep_updated in dep_rows.all():
                    if dep_id not in visited:
                        dep_ids_to_cancel.append(dep_id)
                        if dep_updated is not None:
                            dep_utc = as_utc(dep_updated)
                            if max_dep_updated is None or dep_utc > max_dep_updated:
                                max_dep_updated = dep_utc
            if not dep_ids_to_cancel:
                break

            cascade_now = max(utc_now(), cascade_now + timedelta(microseconds=1))
            if max_dep_updated is not None and max_dep_updated >= cascade_now:
                cascade_now = max_dep_updated + timedelta(microseconds=1)

            next_frontier: list[str] = []
            for start in range(0, len(dep_ids_to_cancel), _SQL_IN_CHUNK):
                chunk = dep_ids_to_cancel[start : start + _SQL_IN_CHUNK]
                dep_res = await self.session.execute(
                    update(Task)
                    .where(Task.task_id.in_(chunk), Task.status == "queued")
                    .values(
                        status="cancelled",
                        cancelled_by="cascade",
                        finished_at=cascade_now,
                        updated_at=cascade_now,
                    )
                    .returning(Task.task_id)
                )
                for (cid,) in dep_res.all():
                    if cid not in visited:
                        visited.add(cid)
                        cascaded_ids.append(cid)
                        next_frontier.append(cid)
            frontier = next_frontier

        if cascaded_ids:
            await self.session.flush()
            fetched: dict[str, Task] = {}
            for start in range(0, len(cascaded_ids), _SQL_IN_CHUNK):
                chunk = cascaded_ids[start : start + _SQL_IN_CHUNK]
                rows = await self.session.execute(
                    select(Task).where(Task.task_id.in_(chunk)).execution_options(populate_existing=True)
                )
                for dep_task in rows.scalars():
                    fetched[dep_task.task_id] = dep_task
            for cid in cascaded_ids:
                dep_task = fetched.get(cid)
                if dep_task is not None:
                    self._record_terminal_event(dep_task, "cancelled")
                    cancelled.append(_task_to_dict(dep_task))

        return task_data

    async def persist_provider_job_id(
        self,
        task_id: str,
        job_id: str,
        *,
        endpoint: str | None = None,
        base_url: str | None = None,
    ) -> None:
        """单独事务持久化 provider_job_id；不带 WHERE 状态守卫（worker 内调用，确定是 running）。

        端点信息按维度分列：``endpoint`` 是协议标识（只有自定义供应商有），落 ``provider_endpoint``；
        ``base_url`` 是本次实际请求的域名（两类供应商通用），落 ``submitted_base_url``。两者都与
        job_id 同一次 UPDATE 落地：域名必须与 job_id 同时可见，否则续跑拿到 job_id 却无从回放原
        域名；协议标识同批落地，这笔供应商任务的协议归属才可查。None 时不写对应列——保留既有值比
        清空更安全（清空等于丢掉协议归属 / 放弃回放）。

        失败抛异常，由 worker finally 兜底 mark_failed（ADR 0011 fail-fast：未持久化的
        submit 视为整笔失败，避免「幽灵任务」继续在 provider 端跑而 DB 已忘）。
        """
        now = utc_now()
        values: dict[str, Any] = {"provider_job_id": job_id, "updated_at": now}
        if endpoint is not None:
            values["provider_endpoint"] = endpoint
        if base_url is not None:
            values["submitted_base_url"] = base_url
        await self.session.execute(update(Task).where(Task.task_id == task_id).values(**values))
        await self.session.commit()

    async def update_running_request_identity(self, task_id: str, payload: dict[str, Any]) -> None:
        """图像与音频在提交前更新去重身份，视频随检查点写入。"""
        result = await self.session.execute(
            update(Task)
            .where(
                Task.task_id == task_id,
                Task.media_type.in_(("image", "audio")),
                Task.status == "running",
                Task.execution_checkpoint_json.is_(None),
                Task.provider_job_id.is_(None),
            )
            .values(payload_json=payload, updated_at=utc_now())
        )
        if rowcount(result) != 1:
            raise ValueError(f"request identity update rejected for task: {task_id}")
        await self.session.commit()

    async def persist_execution_checkpoint(
        self, task_id: str, checkpoint: dict[str, Any], provider_id: str, *, payload: dict[str, Any] | None = None
    ) -> None:
        """Persist the once-only pre-submit checkpoint and actual provider atomically.

        The guarded transition is deliberately narrower than ordinary task metadata updates: only a running
        video task with neither a checkpoint nor a provider job may cross the submit boundary. A
        zero-row update is an execution conflict and must abort before the provider call.
        """
        result = await self.session.execute(
            update(Task)
            .where(
                Task.task_id == task_id,
                Task.task_type.in_(("video", "reference_video", "free_video")),
                Task.status == "running",
                Task.execution_checkpoint_json.is_(None),
                Task.provider_job_id.is_(None),
            )
            .values(
                **({"payload_json": payload} if payload is not None else {}),
                execution_checkpoint_json=checkpoint,
                provider_id=provider_id,
                updated_at=utc_now(),
            )
        )
        if rowcount(result) != 1:
            await self.session.rollback()
            raise ValueError(f"execution checkpoint persistence guard rejected task: {task_id}")
        await self.session.commit()

    async def persist_execution_provider_id(self, task_id: str, provider_id: str) -> None:
        """改写 ``task.provider_id`` 这份排队记录，worker 的池满过滤与槽位归属都按它走。

        写入时机：认领时推算了 provider 的任务（没有记录的存量任务，或记录的 provider 已不支持该
        媒体类型）写回推算值；执行入口按项目现状解析出的 provider 与记录不一致时，回队前写入实际值，
        下一次认领即落到新 provider 的槽位。
        它不锁定 model，也不是执行身份。不带 WHERE 状态守卫，与 ``persist_provider_job_id`` 同理。
        """
        now = utc_now()
        await self.session.execute(
            update(Task).where(Task.task_id == task_id).values(provider_id=provider_id, updated_at=now)
        )
        await self.session.commit()

    async def list_orphan_tasks_on_start(self) -> list[dict[str, Any]]:
        """返回 running 状态任务用于重启自愈（ADR 0011）。"""
        result = await self.session.execute(
            select(Task).where(Task.status == "running").order_by(Task.updated_at.asc())
        )
        return [_task_to_dict(t) for t in result.scalars().all()]

    async def finalize_interrupted(self, task_id: str) -> int:
        """进程级打断的兜底：把被打断的 queued / running 任务落 cancelled，返回受影响行数。

        执行协程被进程级原因（事件循环拆除、关停超时等）打断时由 worker 调用，让任务不停在
        ``running``、不在每次重启时被重启自愈重新拉起。这不是用户取消：用户取消只对 queued
        开放，见 ``cancel_task``。本 task 落终态后级联取消排队中的下游。
        """
        data = await self._mark_cancelled(
            task_id,
            cancelled_by="interrupted",
            cancelled=[],
            from_statuses=("queued", "running"),
        )
        await self.session.commit()
        return 1 if data is not None else 0

    async def get_cancel_all_preview(self, project_name: str, *, exclude_media_types: Collection[str] = ()) -> int:
        """返回项目中当前 queued 状态的任务数量；``exclude_media_types`` 里的媒体类型不计。"""
        stmt = (
            select(func.count())
            .select_from(Task)
            .where(
                Task.project_name == project_name, Task.status == "queued", Task.media_type.not_in(exclude_media_types)
            )
        )
        result = await self.session.execute(self._scope_query(stmt, Task))
        return result.scalar_one()

    async def cancel_all_queued(
        self, project_name: str, *, exclude_media_types: Collection[str] = ()
    ) -> dict[str, Any]:
        """取消项目中所有 queued 任务；``exclude_media_types`` 里的媒体类型不取消。"""
        queued_result = await self.session.execute(
            self._scope_query(
                select(Task.task_id).where(
                    Task.project_name == project_name,
                    Task.status == "queued",
                    Task.media_type.not_in(exclude_media_types),
                ),
                Task,
            )
        )
        task_ids = queued_result.scalars().all()
        if not task_ids:
            return {"cancelled_count": 0, "skipped_running_count": 0}

        now = utc_now()
        stmt = (
            update(Task)
            .where(Task.task_id.in_(task_ids), Task.status == "queued")
            .values(
                status="cancelled",
                cancelled_by="user",
                finished_at=now,
                updated_at=now,
            )
            .returning(Task)
        )
        cancelled = (await self.session.scalars(stmt)).all()
        for updated_task in cancelled:
            self._record_terminal_event(updated_task, "cancelled")

        skipped = 0
        if len(cancelled) < len(task_ids):
            skipped = (
                await self.session.scalar(
                    select(func.count()).select_from(Task).where(Task.task_id.in_(task_ids), Task.status == "running")
                )
                or 0
            )
        await self.session.commit()
        return {"cancelled_count": len(cancelled), "skipped_running_count": skipped}

    async def get(self, task_id: str) -> dict[str, Any] | None:
        stmt = select(Task).where(Task.task_id == task_id)
        stmt = self._scope_query(stmt, Task)
        result = await self.session.execute(stmt)
        task = result.scalar_one_or_none()
        return _task_to_dict(task) if task else None

    async def get_active_snapshot(
        self, *, project_name: str | None = None, user_id: str | None = None
    ) -> tuple[list[dict[str, Any]], bool]:
        latest_model = (
            select(ApiCall.model)
            .where(ApiCall.task_id == Task.task_id)
            .order_by(ApiCall.started_at.desc(), ApiCall.id.desc())
            .limit(1)
            .scalar_subquery()
        )
        stmt = select(Task, case((Task.status == "running", latest_model)))
        if user_id:
            stmt = stmt.where((Task.scope_kind != "global") | (Task.user_id == user_id))
        if project_name is None:
            stmt = stmt.where(Task.status.in_(ACTIVE_TASK_STATUSES)).order_by(Task.status, Task.queued_at, Task.task_id)
        else:
            active_statuses = [literal(status, literal_execute=True) for status in ACTIVE_TASK_STATUSES]
            stmt = stmt.where(Task.project_name == project_name, Task.status.in_(active_statuses)).order_by(
                Task.project_name, Task.user_id, Task.task_type, Task.resource_id, Task.task_id
            )
        rows = (await self.session.execute(self._scope_query(stmt.limit(ACTIVE_TASK_SNAPSHOT_LIMIT + 1), Task))).all()
        items = [{**_task_to_dict(task), "model": model} for task, model in rows[:ACTIVE_TASK_SNAPSHOT_LIMIT]]
        return items, len(rows) > ACTIVE_TASK_SNAPSHOT_LIMIT

    async def get_many(self, task_ids: list[str], *, project_name: str | None = None) -> dict[str, dict[str, Any]]:
        if not task_ids:
            return {}
        stmt = select(Task).where(Task.task_id.in_(task_ids))
        if project_name is not None:
            stmt = stmt.where(Task.project_name == project_name)
        rows = await self.session.execute(self._scope_query(stmt, Task))
        return {task.task_id: _task_to_dict(task) for task in rows.scalars()}

    async def list_tasks(
        self,
        *,
        project_name: str | None = None,
        scope_kind: str | None = None,
        user_id: str | None = None,
        status: str | None = None,
        task_type: str | None = None,
        resource_id: str | None = None,
        source: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        page = max(1, page)
        page_size = max(1, min(500, page_size))
        offset = (page - 1) * page_size

        filters = []
        if project_name:
            filters.append(Task.project_name == project_name)
        if scope_kind:
            filters.append(Task.scope_kind == scope_kind)
        if user_id:
            filters.append((Task.scope_kind != "global") | (Task.user_id == user_id))
        if status:
            filters.append(Task.status == status)
        if task_type:
            filters.append(Task.task_type == task_type)
        if resource_id is not None:
            filters.append(Task.resource_id == resource_id)
        if source:
            filters.append(Task.source == source)

        count_stmt = select(func.count()).select_from(Task).where(*filters)
        count_stmt = self._scope_query(count_stmt, Task)
        total = (await self.session.execute(count_stmt)).scalar() or 0

        items_stmt = (
            select(Task)
            .where(*filters)
            .order_by(Task.updated_at.desc(), Task.queued_at.desc(), Task.task_id.desc())
            .limit(page_size)
            .offset(offset)
        )
        items_stmt = self._scope_query(items_stmt, Task)
        result = await self.session.execute(items_stmt)
        items = [_task_to_dict(t) for t in result.scalars().all()]
        await self._attach_running_models(items)

        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    async def _attach_running_models(self, items: list[dict[str, Any]]) -> None:
        """给运行中任务补上实际调用的模型（取该任务最近一次调用记录）；其余任务的 model 为 None。

        排队中的任务还没发出调用，模型尚未解析，使用记录按模型筛选时据此把它们算作不匹配。
        """
        for item in items:
            item["model"] = None
        running = {item["task_id"]: item for item in items if item["status"] == "running"}
        if not running:
            return
        stmt = (
            select(ApiCall.task_id, ApiCall.model)
            .where(ApiCall.task_id.in_(running.keys()))
            .order_by(ApiCall.started_at.asc(), ApiCall.id.asc())
        )
        for task_id, model in (await self.session.execute(stmt)).all():
            running[task_id]["model"] = model

    async def get_stats(
        self, *, project_name: str | None = None, user_id: str | None = None, scope_kind: str | None = None
    ) -> dict[str, int]:
        filters = []
        if scope_kind:
            filters.append(Task.scope_kind == scope_kind)
        if user_id:
            filters.append((Task.scope_kind != "global") | (Task.user_id == user_id))
        if project_name:
            filters.append(Task.project_name == project_name)

        stmt = select(Task.status, func.count().label("cnt")).where(*filters).group_by(Task.status)
        stmt = self._scope_query(stmt, Task)
        result = await self.session.execute(stmt)

        stats = {
            "queued": 0,
            "running": 0,
            "succeeded": 0,
            "failed": 0,
            "cancelled": 0,
            "total": 0,
        }
        total = 0
        for row in result.all():
            s, cnt = row[0], row[1]
            if s in stats:
                stats[s] = cnt
            total += cnt
        stats["total"] = total
        return stats

    async def acquire_or_renew_lease(
        self,
        *,
        name: str,
        owner_id: str,
        ttl: float,
    ) -> bool:
        now = utc_now()
        lease_until = now + timedelta(seconds=max(1.0, float(ttl)))

        update_result = await self.session.execute(
            update(WorkerLease)
            .where(
                WorkerLease.name == name,
                (WorkerLease.owner_id == owner_id) | (WorkerLease.lease_until <= now),
            )
            .values(
                owner_id=owner_id,
                lease_until=lease_until,
                updated_at=now,
            )
        )
        if rowcount(update_result) > 0:
            await self.session.commit()
            return True

        lease = WorkerLease(
            name=name,
            owner_id=owner_id,
            lease_until=lease_until,
            updated_at=now,
        )
        self.session.add(lease)
        try:
            await self.session.commit()
            return True
        except IntegrityError:
            await self.session.rollback()
            return False

    async def release_lease(self, *, name: str, owner_id: str) -> None:
        await self.session.execute(
            sa_delete(WorkerLease).where(
                WorkerLease.name == name,
                WorkerLease.owner_id == owner_id,
            )
        )
        await self.session.commit()

    async def is_worker_online(self, *, name: str = "default") -> bool:
        now = utc_now()
        result = await self.session.execute(select(WorkerLease.lease_until).where(WorkerLease.name == name))
        row = result.first()
        if not row:
            return False
        return as_utc(row[0]) > now
