"""视频任务续跑：按已持久化的 provider job 接续，不重新提交供应商任务。

续跑由重启自愈（``lib.generation.restart_recovery``）派发：进程重启后接续被打断的视频任务，
或用户对产物下载失败的任务发起「重试下载」。续跑执行器由应用装配处注入。
"""

import asyncio
import logging
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from arcreel_market_core.video_backend_contract import ResumeEndpointChangedError, ResumeExpiredError
from lib.billing.ledger import Ledger
from lib.db.repositories.project_records import is_deleted_project_name
from lib.generation.media_generator import cleanup_staged_video_output
from lib.generation.task_failure import encode_failure
from lib.generation.task_failure_encoding import encode_task_failure_message
from lib.infra.async_thread import run_noninterruptible_async, run_sync_transaction
from lib.material.formal_objects import has_live_freeze_references
from lib.material.frozen_images import format_freeze_holder_key
from lib.project.project_manager import get_project_manager
from lib.project.task_project_claim import TaskProjectClaim, claim_task_project
from lib.script.reference_video.execution_checkpoint import (
    FreeVideoSubmissionCheckpoint,
    VideoResumeState,
    classify_video_resume_state,
    cleanup_staged_provider_media_async,
    free_staging_path,
    load_task_video_checkpoint,
    project_free_staging_path,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from lib.generation.generation_queue import GenerationQueue
    from lib.generation.task_writes import TaskWrites

    ProviderProjection = Callable[[dict[str, Any]], Awaitable[str]]

logger = logging.getLogger(__name__)


class ResumeExecutor(Protocol):
    """续跑执行器：按 ``job_id`` 接续供应商任务并完成产物落盘，返回任务结果。"""

    def __call__(self, task: dict[str, Any], *, job_id: str) -> Awaitable[dict[str, Any]]: ...


def video_resume_failure(state: VideoResumeState) -> tuple[str, str]:
    """不可续跑检查点的任务失败信封与调用结算原因。"""
    if state is VideoResumeState.NO_CHECKPOINT_NO_JOB:
        code = "restart_lost_no_job_id"
    elif state is VideoResumeState.CHECKPOINT_WITHOUT_JOB:
        code = "restart_lost_checkpoint_no_job_id"
    else:
        detail = "missing, malformed, or mismatched video submission checkpoint"
        return encode_failure("execution_identity_unrecoverable", detail=detail), detail
    return encode_failure(code), code


def _task_may_hold_remote_freeze_refs(task: dict[str, Any]) -> bool:
    task_id = task.get("task_id")
    if isinstance(task_id, str) and task_id and has_live_freeze_references(format_freeze_holder_key(task_id)):
        return True
    raw_checkpoint = task.get("execution_checkpoint_json")
    if not isinstance(raw_checkpoint, dict) or not raw_checkpoint:
        return False
    try:
        checkpoint = load_task_video_checkpoint(task)
    except (ValueError, KeyError, TypeError) as exc:
        logger.debug("invalid video checkpoint for task_id=%s: %s", task.get("task_id"), exc)
        return False
    return not isinstance(checkpoint, FreeVideoSubmissionCheckpoint) and any(
        item.storage is not None for item in checkpoint.media
    )


def _staging_project_path(name: str) -> Path | None:
    manager = get_project_manager()
    if is_deleted_project_name(name):
        from lib.project.deleted_projects import find_directory

        return find_directory(manager.layout, name)
    return manager.resolve_live_project_path(name)


def _remove_free_staging(task: dict[str, Any]) -> None:
    if task.get("scope_kind") == "global":
        stage = free_staging_path(task)
    else:
        root = _staging_project_path(task["project_name"])
        if root is None:
            return
        stage = project_free_staging_path(root, task["task_id"])
    shutil.rmtree(stage, ignore_errors=True)


async def cleanup_video_staging(task: dict[str, Any]) -> None:
    """清理在常规收尾流程之外终止的视频或自由图片任务暂存。"""

    from lib.material.formal_objects import release_task_freeze_references

    kind = task.get("task_type")
    if kind not in ("video", "reference_video", "free_video", "free_image"):
        return
    try:
        if kind in ("free_video", "free_image"):
            try:
                await asyncio.to_thread(_remove_free_staging, task)
            finally:
                if kind == "free_video":
                    await release_task_freeze_references(format_freeze_holder_key(task["task_id"]))
            return
        project_path = await asyncio.to_thread(_staging_project_path, task["project_name"])
        if project_path is None:
            if _task_may_hold_remote_freeze_refs(task):
                await release_task_freeze_references(format_freeze_holder_key(task["task_id"]))
            return
    except Exception:
        logger.warning("staging cleanup failed task_id=%s", task.get("task_id"), exc_info=True)
        return

    resource_id = task.get("resource_id")
    if resource_id is not None:
        try:
            resource_type = "reference_videos" if task["task_type"] == "reference_video" else "videos"
            await asyncio.to_thread(
                cleanup_staged_video_output,
                project_path,
                resource_type,
                str(resource_id),
                task["task_id"],
            )
        except Exception:
            logger.warning("video formal output cleanup failed task_id=%s", task.get("task_id"), exc_info=True)

    try:
        await cleanup_staged_provider_media_async(
            project_path,
            task["task_id"],
            release_remote=_task_may_hold_remote_freeze_refs(task),
        )
    except Exception:
        logger.warning("video provider media cleanup failed task_id=%s", task.get("task_id"), exc_info=True)


async def fail_task_of_deleted_project(writes: TaskWrites, task: dict[str, Any]) -> bool:
    """执行期间项目被删除的任务以 ``project_deleted_during_task`` 失败，并清掉按旧名补建出的空目录。

    当墓碑名任务在写入前已改挂回活动项目时，不写失败、不删暂存并返回 ``False``。
    """

    task_id = task["task_id"]
    project_name = task.get("project_name")
    tombstoned = isinstance(project_name, str) and is_deleted_project_name(project_name)
    logger.warning("任务 %s 执行期间项目 %s 已删除，放弃落盘", task_id, project_name)
    affected = await run_noninterruptible_async(
        writes.failed(
            task_id,
            encode_failure("project_deleted_during_task"),
            expected_project_name=project_name if tombstoned else None,
        )
    )
    if tombstoned:
        if affected == 0 and await writes.running_project_changed(task_id, project_name):
            return False
        await cleanup_video_staging(task)
        return True
    try:
        await run_sync_transaction(lambda: get_project_manager().remove_project_directory_residue(task["project_name"]))
    except Exception:
        logger.warning("已删除项目的残余目录清理失败 task_id=%s", task_id, exc_info=True)
    return True


class VideoResumeRunner:
    """把一个续跑任务跑到终态，并结算它那条 pending 的调用行。"""

    def __init__(
        self,
        *,
        queue: GenerationQueue,
        writes: TaskWrites,
        resume_executor: ResumeExecutor,
        provider_projection: ProviderProjection,
    ) -> None:
        self._queue = queue
        self._writes = writes
        self._resume_executor = resume_executor
        self._provider_projection = provider_projection

    async def run(self, task: dict[str, Any]) -> None:
        """重启自愈入口：直接调续跑执行器，绕过常规执行流水线。

        视频生成任务在 worker 开始时按最新状态物化，并在 provider 提交前写入不可变
        execution checkpoint。重启后只从 checkpoint 构造固定的解析请求，不从当前项目
        配置或 enqueue payload 重算执行身份。

        续跑与常规执行一样在任务对项目的认领下进行，项目在续跑期间被删除时任务以
        ``project_deleted_during_task`` 失败。项目在重启前已删除时，任务挂在墓碑名下、解析不出
        项目目录，同样以这个失败码收口。
        """
        project_name = task.get("project_name")
        if isinstance(project_name, str) and is_deleted_project_name(project_name):
            await fail_task_of_deleted_project(self._writes, task)
            await run_noninterruptible_async(
                self.settle_unresumable_call(task, failure="project deleted before resume")
            )
            return
        with claim_task_project(task["task_id"], project_name) as claim:
            await self._run_claimed(task, claim)

    async def _run_claimed(self, task: dict[str, Any], claim: TaskProjectClaim) -> None:
        task_id = task["task_id"]
        task_type = task.get("task_type", "unknown")

        checkpoint = None
        if task_type in ("video", "reference_video", "free_video"):
            state, checkpoint = classify_video_resume_state(task)
            if state is not VideoResumeState.READY:
                failure, detail = video_resume_failure(state)
                await run_noninterruptible_async(self._writes.failed(task_id, failure))
                await run_noninterruptible_async(self.settle_unresumable_call(task, failure=detail))
                await cleanup_video_staging(task)
                return

        job_id = task.get("provider_job_id") or ""
        if not job_id:
            await run_noninterruptible_async(
                self._writes.failed(task_id, encode_failure("restart_lost_resume_no_job_id"))
            )
            await run_noninterruptible_async(self.settle_unresumable_call(task, failure="missing provider job id"))
            await cleanup_video_staging(task)
            return

        provider_id = checkpoint.provider_id if checkpoint is not None else await self._provider_projection(task)
        logger.info(
            "重启自愈处理任务 %s (type=%s, provider=%s, job=%s)",
            task_id,
            task_type,
            provider_id,
            job_id,
        )

        async def _execute_with_video_cleanup() -> dict[str, Any]:
            try:
                from lib.generation.generation_queue import claimed_media_task

                with claimed_media_task.set(task):
                    return await self._resume_executor(task, job_id=job_id)
            finally:
                if checkpoint is not None:
                    await run_noninterruptible_async(cleanup_video_staging(task))

        try:
            result = await _execute_with_video_cleanup()
        except asyncio.CancelledError:
            await run_noninterruptible_async(self._queue.mark_task_interrupted(task_id))
            await run_noninterruptible_async(self.settle_unresumable_call(task, cancelled=True))
            raise
        except NotImplementedError as exc:
            logger.warning("resume 不支持 task %s: %s", task_id, exc)
            await run_noninterruptible_async(
                self._writes.failed(task_id, encode_failure("resume_unsupported_detail", detail=str(exc)), cause=exc)
            )
            await run_noninterruptible_async(self.settle_unresumable_call(task, failure=exc))
            return
        except ResumeEndpointChangedError as exc:
            logger.warning("resume endpoint 已变更 task %s: %s", task_id, exc)
            await run_noninterruptible_async(
                self._writes.failed(
                    task_id, encode_failure("resume_endpoint_changed_detail", detail=str(exc)), cause=exc
                )
            )
            await run_noninterruptible_async(self.settle_unresumable_call(task, failure=exc))
            return
        except ResumeExpiredError as exc:
            logger.warning("resume 已过期 task %s: %s", task_id, exc)
            await run_noninterruptible_async(
                self._writes.failed(task_id, encode_failure("resume_expired_detail", detail=str(exc)), cause=exc)
            )
            await run_noninterruptible_async(self.settle_unresumable_call(task, failure=exc))
            return
        except Exception as exc:
            if claim.revoked:
                await fail_task_of_deleted_project(self._writes, task)
            else:
                logger.exception("resume 失败 %s (type=%s, provider=%s)", task_id, task_type, provider_id)
                await run_noninterruptible_async(
                    self._writes.failed(task_id, encode_task_failure_message(exc), cause=exc)
                )
            await run_noninterruptible_async(self.settle_unresumable_call(task, failure=exc))
            return

        written = await run_noninterruptible_async(self._writes.succeeded(task_id, result, claim=claim))
        if written is None:
            await fail_task_of_deleted_project(self._writes, task)
            return
        logger.info("重启自愈完成 %s", task_id)

    def _ledger(self) -> Ledger:
        """续跑侧的记账入口：与队列共用同一处 session factory，不另接全局引擎。

        任务行与它的调用行必须落在同一个库里——队列注入了别的 session factory（测试库、
        独立 schema）时，记账若仍走全局引擎，会翻错库里的行，还会跨事件循环持有连接。
        """
        return Ledger(session_factory=self._queue.session_factory)

    async def settle_unresumable_call(
        self, task: dict[str, Any], *, cancelled: bool = False, failure: BaseException | str | None = None
    ) -> None:
        """把无法继续的 pending ApiCall 按任务终态结算为 failed / cancelled（零费用）。

        续跑路径不开新的记账括号——账是提交时记的。派发侧终态失败若只翻任务不结算调用，
        那条 pending 会永久留在用量报表里；重试下载尤其明显：它刚把调用重开成 pending。

        ``failure`` 是把这次续跑判死的那个异常，由调用方从自己的 except 分支传下来：任务侧
        的失败编码是任务的，调用行的失败原文与机器码只能从这里落。派发前判死时没有异常对象，
        改传一段失败原文。取消出口不传——已取消的行没有失败原因可写。
        """
        task_id = task.get("task_id")
        if not isinstance(task_id, str) or not task_id:
            return

        call_id: int | None = None
        try:
            ledger = self._ledger()
            call_id = await ledger.pending_call_id_for_task(task_id)
            if call_id is None:
                return
            if cancelled:
                await ledger.resume_cancelled(call_id=call_id)
            else:
                await ledger.resume_failed(call_id=call_id, failure=failure)
        except Exception:
            logger.warning("pending ApiCall 结算失败 task_id=%s call_id=%s", task_id, call_id, exc_info=True)
