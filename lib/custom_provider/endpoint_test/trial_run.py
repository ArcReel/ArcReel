"""测试连接：真实提交一次生成并轮询到终态，会产生费用。

视频与图像两类端点共用这一条路径：差别只在构造哪种生成请求、记哪种 ``call_type``、产物落成哪个
文件名，而「提交、轮询、取件、记账、写盘、取消」这六件事与产的是图还是片无关。

跑的是生产那一条路——同一个 backend 类、同一个 ``poll_with_retry``（视频侧全局
``video_poll_timeout_seconds``、连续失败预算、退避与 ``Retry-After``）、同一个下载路径。只有承载
不同：进程内 asyncio 任务，不走 tasks/worker 队列，产物不进项目也不进资产库。这样「测试连接通过」
才等价于「这个模型行真的能用」，而不是等价于「另一条只在测试里存在的路径能用」。

终态写盘（``DataRootLayout.trial_runs_dir/{id}/``）后从内存移除。写盘失败时保留进程内副本，
两者均在 24 小时后过期。取消停的是本地轮询，记账按失败结算——远端叫不叫得停由 backend 自己在
它的取消路径上决定，与结算无关：钱可能已经花了，账本不能因为用户点了取消就假装没发生。
"""

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import shutil
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from sqlalchemy.exc import SQLAlchemyError

from arcreel_market_core.endpoint_definition import definition_media_type
from arcreel_market_core.video_backend_contract import (
    ProviderResponseStage,
    VideoCapabilities,
    VideoCapabilityError,
    VideoGenerationRequest,
)
from lib.backends.backend_runtime import on_poll_started
from lib.backends.connectivity import ConnectivityErrorCode, classify_probe_exception, safe_error_summary
from lib.backends.container_sniff import CONTAINER_HEAD_BYTES, sniff_container
from lib.backends.external_image_inputs import external_image_lease_context
from lib.backends.gemini_shared import VertexCredentialsError
from lib.backends.image_backends.base import (
    ImageCapabilityError,
    ImageGenerationRequest,
    ReferenceImage,
)
from lib.backends.image_capabilities import gate_image_request
from lib.backends.input_limits import reference_image_sources
from lib.backends.providers import CALL_TYPE_IMAGE, CALL_TYPE_VIDEO, CallPurpose
from lib.backends.video_backends.registry import backend_metered_usage
from lib.backends.video_capabilities import billed_audio_for_request
from lib.backends.video_frame_slots import (
    resolve_first_frame_aspect_ratio,
    resolve_video_capabilities,
    snapshot_request_capabilities,
    video_request_conditions,
)
from lib.billing.ledger import Ledger
from lib.capabilities.kernel import CapabilitySnapshot
from lib.catalog.errors import ModelNotInCatalogError
from lib.custom_provider.comfyui.failures import ComfyuiError
from lib.custom_provider.declarative_backend import DeclarativeRuntimeError, DeclarativeVideoBackend
from lib.custom_provider.declarative_image_backend import DeclarativeImageBackend
from lib.db.base import DEFAULT_USER_ID
from lib.db.engine import AsyncSessionFactory
from lib.db.repositories.usage_repo import bound_provider_response
from lib.generation.failure_facts import observe_failure
from lib.generation.task_failure import FAILURE_CODE_KEYS, encode_failure
from lib.infra.api_errors import ApiError
from lib.infra.async_thread import run_noninterruptible_async, run_noninterruptible_sync, run_sync_transaction
from lib.infra.data_root_layout import DataRootLayout
from lib.infra.logging_utils import redact_diagnostic_text, redact_url_credentials, sanitize_diagnostic_payload
from lib.telemetry.client import telemetry

from .check import STAGES, check_response, stage_report_payload
from .inputs import EndpointTestCredentials, EndpointTestParameters
from .modes import TESTABLE_KINDS, EndpointTestMode, supports_test_mode

logger = logging.getLogger(__name__)

TRIAL_RUN_TTL_SECONDS = 24 * 3600

MAX_POLL_RESPONSES = 20

MAX_CONCURRENT_TRIAL_RUNS_PER_USER = 3

TRIAL_RUN_STAGES = ("submit", "poll", "result", "artifact")

_RESULT_FILE = "result.json"

_ARTIFACT_FILE_BY_MEDIA_TYPE: Mapping[str, str] = {"video": "artifact.mp4", "image": "artifact.png"}

_RUN_ID_PATTERN = re.compile(r"[0-9a-f]{32}")


class TrialRunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class TrialRunBusyError(Exception):
    """该用户达到测试连接并发上限，或同一目标已有测试连接在跑。"""

    def __init__(
        self,
        user_id: str,
        *,
        reason: Literal["target_busy", "limit_reached"] = "limit_reached",
        limit: int = MAX_CONCURRENT_TRIAL_RUNS_PER_USER,
    ) -> None:
        super().__init__(user_id)
        self.user_id = user_id
        self.reason = reason
        self.limit = limit


@dataclass(frozen=True)
class TrialRunTarget:
    """一次测试连接的目标：记账身份 + backend 构造方式。

    内联定义与模型行两条入口在这里汇合成同一个值对象，之后的记账、轮询、写盘与取消对两者完全
    一致——「内置与自定义同一资源、同一结果体、同一记账」就是这个汇合点的直接结果。
    ``definition`` 在目标是声明式端点（内联定义，或模型行挂着自定义 / 内置声明式端点）时才有，
    它决定结果体里能不能给出渲染后的请求与逐阶段提取；Python 实现的端点两段为空。
    """

    provider: str
    model: str
    build_backend: Callable[[], Awaitable[Any]]
    definition: Mapping[str, Any] | None = None
    media_type: str = "video"
    gate_capabilities: bool = True
    snapshot: CapabilitySnapshot | None = None
    dedup_key: tuple[str, ...] | None = None
    base_url: str | None = field(default=None, repr=False)


def inline_endpoint_dedup_key(definition: Mapping[str, Any], base_url: str, provider: str) -> tuple[str, ...]:
    """为内联端点定义构造稳定防重键：按定义本体与目标基址去重，不受单次参数里的模型名变动影响。"""
    digest = hashlib.sha256(
        json.dumps(definition, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    scope = base_url.strip().rstrip("/") or provider
    return ("inline", digest, scope)


def _as_float(value: object) -> float | None:
    """读盘字段按声明类型收口：坏值抛出后由 ``get`` 归入受控失败路径（读接口 404，不是 500）。"""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise TypeError(f"不是数值：{value!r}")
    return float(value)


def _as_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise TypeError(f"不是整数：{value!r}")
    return int(value)


def _as_str(value: object) -> str | None:
    if value is None or isinstance(value, str):
        return value
    raise TypeError(f"不是字符串：{value!r}")


@dataclass
class TrialRun:
    """一次测试连接的完整结果体。运行中只有前几个字段有值。"""

    id: str
    status: TrialRunStatus
    provider: str
    model: str
    created_at: float
    media_type: str = "video"
    finished_at: float | None = None
    api_call_id: int | None = None
    provider_job_id: str | None = None
    request: dict[str, Any] | None = None
    submit_response: object | None = None
    poll_responses: list[object] = field(default_factory=list)
    result_response: object | None = None
    extractions: dict[str, Any] = field(default_factory=dict)
    video_url: str | None = None
    duration_seconds: int | None = None
    error: str | None = None
    diagnostic_error_code: ConnectivityErrorCode | None = None
    has_artifact: bool = False

    def to_payload(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status.value,
            "provider": self.provider,
            "model": self.model,
            "media_type": self.media_type,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "api_call_id": self.api_call_id,
            "provider_job_id": self.provider_job_id,
            "stages": self.stage_states(),
            "request": self.request,
            "submit_response": self.submit_response,
            "poll_responses": self.poll_responses,
            "result_response": self.result_response,
            "extractions": self.extractions,
            "video_url": self.video_url,
            "duration_seconds": self.duration_seconds,
            "error": self.error,
            "diagnostic_error_code": self.diagnostic_error_code,
            "has_artifact": self.has_artifact,
        }

    def stage_states(self) -> dict[str, str]:
        """四段状态点：到达过的段 ``done``，没到达的段终态上是 ``skipped``、运行中是 ``pending``。

        不猜「失败落在哪一段」。提交被拒时留痕里已经有一条提交响应，按「第一个没到达的段」标红
        会把错指到轮询上；哪一段失败由 ``error`` 的失败码自己说。

        由 ``to_payload`` 现算而不是存字段：四段的依据全在同一个结果体上，存一份只会多出一处
        可能与它不一致的副本，读盘回来的老结果也能照当前口径重算。
        """
        reached = {
            "submit": self.submit_response is not None,
            "poll": bool(self.poll_responses),
            "result": self.result_response is not None,
            "artifact": self.has_artifact,
        }
        settled = self.status in (TrialRunStatus.SUCCEEDED, TrialRunStatus.FAILED)
        return {
            stage: "done" if reached[stage] else ("skipped" if settled else "pending") for stage in TRIAL_RUN_STAGES
        }

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> TrialRun:
        return cls(
            id=str(payload["id"]),
            status=TrialRunStatus(payload["status"]),
            provider=str(payload.get("provider", "")),
            model=str(payload.get("model", "")),
            media_type=str(payload.get("media_type") or "video"),
            created_at=_as_float(payload.get("created_at")) or 0.0,
            finished_at=_as_float(payload.get("finished_at")),
            api_call_id=_as_int(payload.get("api_call_id")),
            provider_job_id=_as_str(payload.get("provider_job_id")),
            request=payload.get("request"),
            submit_response=payload.get("submit_response"),
            poll_responses=list(payload.get("poll_responses") or []),
            result_response=payload.get("result_response"),
            extractions=dict(payload.get("extractions") or {}),
            video_url=_as_str(payload.get("video_url")),
            duration_seconds=_as_int(payload.get("duration_seconds")),
            error=_as_str(payload.get("error")),
            diagnostic_error_code=payload.get("diagnostic_error_code"),
            has_artifact=bool(payload.get("has_artifact")),
        )


class _ResponseCapture:
    """按运行时标记的阶段收供应商响应，每条按账本诊断列的 64 KiB 上限收口。"""

    def __init__(self) -> None:
        self.poll_started = False
        self.submit: object | None = None
        self.polls: deque[object] = deque(maxlen=MAX_POLL_RESPONSES)
        self.result: object | None = None

    def mark_poll_started(self) -> None:
        self.poll_started = True

    def add(self, stage: ProviderResponseStage, body: object) -> None:
        bounded = bound_provider_response(body)
        if stage == "submit":
            self.submit = bounded
        elif stage == "poll":
            self.polls.append(bounded)
        else:
            self.result = bounded


class TrialRunManager:
    """进程内测试连接的登记处：并发闸、后台任务、终态写盘与 TTL 清理。"""

    def __init__(
        self,
        *,
        root: Path | None = None,
        ledger: Ledger | None = None,
        read_poll_timeout: Callable[[], Awaitable[int]] | None = None,
        session_factory: AsyncSessionFactory | None = None,
        data_root: Path | None = None,
        max_concurrent_per_user: int = MAX_CONCURRENT_TRIAL_RUNS_PER_USER,
    ) -> None:
        if max_concurrent_per_user < 1:
            raise ValueError("max_concurrent_per_user must be >= 1")
        self._root = root
        self._ledger = ledger or Ledger()
        self._read_poll_timeout = read_poll_timeout
        self._session_factory = session_factory or getattr(self._ledger, "_session_factory", None)
        self._data_root = data_root
        self._max_concurrent_per_user = max_concurrent_per_user
        self._runs: dict[str, TrialRun] = {}
        self._unsaved: dict[str, TrialRun] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._owners: dict[str, str] = {}
        self._targets: dict[str, tuple[str, ...]] = {}
        self._staging: dict[str, Path] = {}
        self._response_writes: dict[str, set[asyncio.Task[None]]] = {}
        self._cancels: dict[str, asyncio.Task[bool]] = {}
        self._settling: set[str] = set()

    @property
    def root(self) -> Path:
        root = self._root or DataRootLayout.current().trial_runs_dir
        root.mkdir(parents=True, exist_ok=True)
        return root

    def purge_expired(self, *, now: float | None = None) -> int:
        """清掉过了 TTL 的结果目录，返回清理条数。进程启动与每次新建各扫一遍。"""
        return self._purge_expired(frozenset(self._runs), now if now is not None else time.time())

    def _purge_expired(self, active: Collection[str], moment: float) -> int:
        """``purge_expired`` 的扫描本体。在跑的 run 由调用方在事件循环上取快照传入，供线程里调用。"""
        removed = 0
        for entry in self.root.iterdir():
            if not entry.is_dir() or entry.name in active:
                continue
            try:
                if not _expired(entry, moment):
                    continue
                _remove_tree(entry)
                self._unsaved.pop(entry.name, None)
            except OSError:
                logger.warning("测试连接结果目录清理失败：%s", entry.name, exc_info=True)
                continue
            removed += 1
        return removed

    def _expired(self, run_id: str) -> bool:
        """结果是否过了 TTL。清理与读取共用这一条判定。

        清理只在进程启动与每次新建时扫，读接口自己判：一台长时间没有新 run 的服务器上，
        「24 小时后结果不可读」不能取决于恰好有没有人再发一次测试连接。
        """
        try:
            return _expired(self.root / run_id, time.time())
        except OSError:
            return False

    async def start(
        self,
        target: TrialRunTarget,
        parameters: EndpointTestParameters,
        *,
        user_id: str = DEFAULT_USER_ID,
        assets: Mapping[str, Path | list[Path] | None] | None = None,
        asset_sources: Mapping[Path, Path] | None = None,
        staging: Path | None = None,
        request_preview: dict[str, Any] | None = None,
    ) -> TrialRun:
        """派发一次测试连接。同一用户同一目标已有在跑的 run 或达到并发上限时拒绝。

        Raises:
            TrialRunBusyError: 同一目标已有测试连接在跑，或该用户已达最大并发数。
        """
        target_key = target.dedup_key or (target.provider, target.model, target.media_type)
        user_run_ids = [rid for rid, owner in self._owners.items() if owner == user_id]
        if any(self._targets.get(rid) == target_key for rid in user_run_ids):
            raise TrialRunBusyError(user_id, reason="target_busy", limit=self._max_concurrent_per_user)
        if len(user_run_ids) >= self._max_concurrent_per_user:
            raise TrialRunBusyError(user_id, reason="limit_reached", limit=self._max_concurrent_per_user)
        run_id = uuid.uuid4().hex
        run = TrialRun(
            id=run_id,
            status=TrialRunStatus.QUEUED,
            provider=target.provider,
            model=target.model,
            media_type=target.media_type,
            created_at=time.time(),
            request=request_preview,
        )
        self._runs[run_id] = run
        self._owners[run_id] = user_id
        self._targets[run_id] = target_key
        if staging is not None:
            self._staging[run_id] = staging
        try:
            run_dir = await run_sync_transaction(self._prepare_run_dir, run_id, frozenset(self._runs))
            with reference_image_sources(asset_sources or {}):
                task = asyncio.create_task(self._execute(run, run_dir, target, parameters, assets or {}))
        except BaseException:
            await run_sync_transaction(self._discard, run_id, self._release(run_id))
            raise
        self._tasks[run_id] = task
        task.add_done_callback(lambda _task: self._tasks.pop(run_id, None))
        return run

    def get(self, run_id: str) -> TrialRun | None:
        """读取进行中的 run，或 TTL 内已落盘及写盘失败的终态。"""
        if (active := self._runs.get(run_id)) is not None:
            return active
        if _RUN_ID_PATTERN.fullmatch(run_id) is None:
            return None
        if self._expired(run_id):
            return None
        if (unsaved := self._unsaved.get(run_id)) is not None:
            return unsaved
        path = self.root / run_id / _RESULT_FILE
        try:
            return TrialRun.from_payload(json.loads(path.read_text(encoding="utf-8")))
        except OSError, KeyError, TypeError, ValueError:
            return None

    async def wait(self, run_id: str) -> TrialRun | None:
        """等一次 run 停下并返回它的终态。已经终态或不存在的 run 立即返回。

        产品路径靠 ``GET`` 轮询，不靠这里；它服务的是「必须等这一笔跑完」的场合——进程关停前
        排空、以及测试。
        """
        task = self._tasks.get(run_id)
        if task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        return await asyncio.to_thread(self.get, run_id)

    def artifact_path(self, run_id: str) -> Path | None:
        """这次 run 落盘的产物；两类各有自己的文件名，读接口不必先读一遍结果体才知道找哪个。"""
        if _RUN_ID_PATTERN.fullmatch(run_id) is None:
            return None
        if self._expired(run_id):
            return None
        for name in _ARTIFACT_FILE_BY_MEDIA_TYPE.values():
            path = self.root / run_id / name
            if path.is_file():
                return path
        return None

    async def cancel(self, run_id: str) -> bool:
        """停本地轮询并按取消结算。

        远端叫不叫得停不在这一层：backend 的生成路径自己接住这次取消（ComfyUI 据 ``prompt_id``
        叫停一次），而停不下来的通道远端任务照跑、钱照花，故结算一律按取消走。

        已拿到结局（供应商成功返回，或已判定失败）的 run 拒绝晚到的取消、返回 False：账本已按
        结局结算，此时再删目录只会丢掉一笔已经计费的结果。

        排空、结算与名额/暂存目录清理交由受管理的后台取消任务完成并用 ``asyncio.shield`` 等待：
        即使调用方提前取消，取消错误照常向调用方传播，后台任务仍会完成收尾，不会留下孤儿名额或暂存目录。
        """
        existing = self._cancels.get(run_id)
        if existing is not None:
            return await asyncio.shield(existing)
        task = self._tasks.get(run_id)
        run = self._runs.get(run_id)
        if task is None or run is None or run_id in self._settling:
            return False
        cancel_task = asyncio.create_task(self._cancel_run(run_id, task, run))
        self._cancels[run_id] = cancel_task
        cancel_task.add_done_callback(self._on_cancel_done(run_id))
        return await asyncio.shield(cancel_task)

    def _on_cancel_done(self, run_id: str) -> Callable[[asyncio.Task[bool]], None]:
        def _done(done_task: asyncio.Task[bool]) -> None:
            if self._cancels.get(run_id) is done_task:
                self._cancels.pop(run_id, None)
            if not done_task.cancelled():
                exc = done_task.exception()
                if exc is not None:
                    logger.debug("background trial run cancel failed run_id=%s: %s", run_id, exc)

        return _done

    async def _cancel_run(self, run_id: str, task: asyncio.Task[None], run: TrialRun) -> bool:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        if run.status in (TrialRunStatus.SUCCEEDED, TrialRunStatus.FAILED):
            return False
        try:
            for write in list(self._response_writes.get(run_id, ())):
                try:
                    await write
                except (SQLAlchemyError, OSError, asyncio.CancelledError, RuntimeError, ValueError) as exc:
                    logger.debug("ignoring cancelled trial run response write failure run_id=%s: %s", run_id, exc)
            if run.api_call_id is not None:
                await self._ledger.resume_cancelled(call_id=run.api_call_id)
        finally:
            await run_noninterruptible_sync(self._discard, run_id, self._release(run_id))
        return True

    async def _execute(
        self,
        run: TrialRun,
        run_dir: Path,
        target: TrialRunTarget,
        parameters: EndpointTestParameters,
        assets: Mapping[str, Path | list[Path] | None],
    ) -> None:
        capture = _ResponseCapture()
        run.status = TrialRunStatus.RUNNING
        try:
            poll_timeout = await self._poll_timeout()
            backend = await target.build_backend()
            is_video = target.media_type == "video"
            if is_video and target.snapshot is not None:
                conditions = video_request_conditions(
                    resolution=parameters.resolution,
                    has_first_frame=_single(assets.get("start_image")) is not None,
                    has_last_frame=_single(assets.get("end_image")) is not None,
                    has_reference_images=bool(assets.get("reference_images")),
                    has_reference_audio=bool(assets.get("reference_audio_files")),
                )
                video_caps = snapshot_request_capabilities(target.snapshot, conditions, model=target.model)
            else:
                video_caps = resolve_video_capabilities(backend, resolution=parameters.resolution) if is_video else None
            if target.gate_capabilities:
                if video_caps is None:
                    refs = assets.get("reference_images")
                    paths = refs if isinstance(refs, list) else []
                    await gate_image_request(
                        backend,
                        provider_id=target.provider,
                        reference_count=len(paths),
                        reference_paths=paths,
                        snapshot=target.snapshot,
                    )
                else:
                    await _gate_trial_video_request(video_caps, target, parameters, assets)
            request_aspect_ratio = resolve_first_frame_aspect_ratio(
                caps=video_caps,
                aspect_ratio=parameters.aspect_ratio,
                has_first_frame=_single(assets.get("start_image")) is not None,
            )
            billed_audio = (
                billed_audio_for_request(
                    target.provider,
                    video_caps,
                    "r2v" if assets.get("reference_images") else "i2v",
                    parameters.generate_audio,
                )
                if is_video
                else None
            )
            async with self._ledger.record(
                project_name=None,
                scope_kind="endpoint_trial",
                call_type=CALL_TYPE_VIDEO if is_video else CALL_TYPE_IMAGE,
                model=target.model,
                provider=target.provider,
                prompt=parameters.prompt,
                resolution=parameters.resolution,
                duration_seconds=parameters.duration_seconds if is_video else None,
                aspect_ratio=parameters.aspect_ratio,
                generate_audio=billed_audio if is_video else False,
                purpose=CallPurpose.ENDPOINT_TRIAL,
            ) as call:
                run.api_call_id = call.call_id
                on_response = self._response_writer(run, capture, call.call_id)
                request = (
                    self._video_request(
                        run_dir,
                        parameters,
                        assets,
                        poll_timeout,
                        aspect_ratio=request_aspect_ratio,
                        video_capabilities=video_caps,
                        billed_audio=billed_audio,
                        on_provider_response=on_response,
                    )
                    if is_video
                    else self._image_request(
                        run_dir, parameters, assets, aspect_ratio=request_aspect_ratio, on_provider_response=on_response
                    )
                )
                with (
                    external_image_lease_context(
                        holder_kind="trial_run",
                        holder_id=run.id,
                        session_factory=self._session_factory,
                        data_root=self._data_root,
                    ),
                    on_poll_started.set(capture.mark_poll_started),
                ):
                    result = await backend.generate(request)
                self._settling.add(run.id)
                usage = (
                    backend_metered_usage(backend, request, result)
                    if isinstance(request, VideoGenerationRequest)
                    else None
                )
                call.success(result, usage=usage)
                run.provider_job_id = getattr(result, "task_id", None)
                raw_url = getattr(result, "video_uri", None) or getattr(result, "image_uri", None)
                run.video_url = redact_url_credentials(raw_url) if isinstance(raw_url, str) else raw_url
                run.duration_seconds = getattr(result, "duration_seconds", None)
                run.has_artifact = await run_noninterruptible_sync(_artifact_file(run_dir, target.media_type).is_file)
            await run_noninterruptible_async(self._finish(run, run_dir, target, capture, TrialRunStatus.SUCCEEDED))
        except Exception as exc:
            if (
                isinstance(
                    exc,
                    DeclarativeRuntimeError
                    | ComfyuiError
                    | VideoCapabilityError
                    | ImageCapabilityError
                    | ModelNotInCatalogError
                    | VertexCredentialsError,
                )
                and exc.code in FAILURE_CODE_KEYS
            ):
                run.error = encode_failure(exc.code, **exc.params)
            elif isinstance(exc, ApiError) and exc.key in FAILURE_CODE_KEYS:
                run.error = encode_failure(exc.key, **exc.params)
            else:
                run.error = safe_error_summary(exc)
            run.diagnostic_error_code = _trial_diagnostic_code(exc)
            self._settling.add(run.id)
            await run_noninterruptible_async(
                self._finish(run, run_dir, target, capture, TrialRunStatus.FAILED, cause=exc)
            )

    def _response_writer(
        self, run: TrialRun, capture: _ResponseCapture, call_id: int
    ) -> Callable[[ProviderResponseStage, object], Awaitable[None]]:
        """供应商响应的诊断回调：并进结果体并写进账本的诊断列。两种请求形状共用这一个。"""

        async def on_provider_response(stage: ProviderResponseStage, body: object) -> None:
            body = sanitize_diagnostic_payload(body, redact_text=redact_diagnostic_text)
            capture.add(stage, body)
            _merge_capture(run, capture)
            write = asyncio.ensure_future(self._ledger.record_provider_response(call_id=call_id, body=body))
            writes = self._response_writes.setdefault(run.id, set())
            writes.add(write)
            write.add_done_callback(writes.discard)
            await asyncio.shield(write)

        return on_provider_response

    def _video_request(
        self,
        run_dir: Path,
        parameters: EndpointTestParameters,
        assets: Mapping[str, Path | list[Path] | None],
        poll_timeout: int,
        *,
        aspect_ratio: str,
        video_capabilities: VideoCapabilities | None,
        billed_audio: bool | None,
        on_provider_response: Callable[[ProviderResponseStage, object], Awaitable[None]],
    ) -> VideoGenerationRequest:
        reference_images = assets.get("reference_images")
        reference_audio = assets.get("reference_audio_files")
        return VideoGenerationRequest(
            prompt=parameters.prompt,
            output_path=_artifact_file(run_dir, "video"),
            aspect_ratio=aspect_ratio,
            duration_seconds=parameters.duration_seconds,
            resolution=parameters.resolution,
            start_image=_single(assets.get("start_image")),
            end_image=_single(assets.get("end_image")),
            reference_images=list(reference_images) if isinstance(reference_images, list) else None,
            reference_audio_files=list(reference_audio) if isinstance(reference_audio, list) else None,
            generate_audio=parameters.generate_audio,
            poll_timeout_seconds=poll_timeout,
            on_provider_response=on_provider_response,
            video_capabilities=video_capabilities,
            billed_audio=billed_audio,
        )

    def _image_request(
        self,
        run_dir: Path,
        parameters: EndpointTestParameters,
        assets: Mapping[str, Path | list[Path] | None],
        *,
        aspect_ratio: str,
        on_provider_response: Callable[[ProviderResponseStage, object], Awaitable[None]],
    ) -> ImageGenerationRequest:
        """图像端点这一笔的请求。

        首尾帧与参考音频落不进这个形状：图像端点没有这几个语义键（见 ``comfyui.bindings``），
        界面也不为它渲这几个格子。轮询上限同样不在请求里——图像通道用自己的定值
        （``comfyui_image_backend.IMAGE_POLL_TIMEOUT_SECONDS``），不读视频那个设置项。
        """
        reference_images = assets.get("reference_images")
        return ImageGenerationRequest(
            prompt=parameters.prompt,
            output_path=_artifact_file(run_dir, "image"),
            reference_images=[
                ReferenceImage(path=str(path))
                for path in (reference_images if isinstance(reference_images, list) else [])
            ],
            aspect_ratio=aspect_ratio,
            image_size=parameters.resolution,
            on_provider_response=on_provider_response,
        )

    async def _poll_timeout(self) -> int:
        if self._read_poll_timeout is not None:
            return await self._read_poll_timeout()
        from lib.config.service import read_video_poll_timeout_seconds

        return await read_video_poll_timeout_seconds()

    async def _finish(
        self,
        run: TrialRun,
        run_dir: Path,
        target: TrialRunTarget,
        capture: _ResponseCapture,
        status: TrialRunStatus,
        *,
        cause: Exception | None = None,
    ) -> None:
        """终态标记、写盘、让出名额。调用方用 ``run_noninterruptible_async`` 把它整段收进不可中断区间：
        取消落在中间会留下「内存里已终态、盘上没有结果」的 run。

        写盘期间内存里的 ``run.status`` 保持 ``RUNNING``，等结果文件落盘并同步让出名额后，
        外部 ``GET`` 才会从盘上读到终态，避免批量测试在名额尚未释放的窗口里收到 409。
        """
        finished_at = time.time()
        _merge_capture(run, capture)
        if run.provider_job_id is None:
            run.provider_job_id = _submitted_prompt_id(capture.submit)
        extractions = _stage_reports(target.definition, capture)
        settled = replace(run, status=status, finished_at=finished_at, extractions=extractions)
        payload = json.dumps(settled.to_payload(), ensure_ascii=False, default=str)
        written = await run_sync_transaction(_settle_files, run_dir / _RESULT_FILE, payload, self._staging.get(run.id))
        if not written:
            # 结果已经计费。只保留终态，不占用运行名额，目录不可读时也要按时淘汰。
            self._unsaved[run.id] = settled
            asyncio.get_running_loop().call_later(TRIAL_RUN_TTL_SECONDS, self._unsaved.pop, run.id, None)
        run.status = status
        run.finished_at = finished_at
        run.extractions = extractions
        self._release(run.id)
        if not telemetry.enabled:
            return
        with contextlib.suppress(Exception):
            endpoint_kind = "custom" if target.provider.startswith("custom-") else "builtin"
            if target.definition is not None:
                kind = target.definition.get("kind")
                endpoint_kind = kind if isinstance(kind, str) and kind in TESTABLE_KINDS else "custom"
            failure = None
            if status == TrialRunStatus.FAILED:
                submitted = bool(capture.poll_started or capture.polls or capture.result is not None)
                failure = observe_failure(cause, message=run.error, submitted=submitted)
            telemetry.provider_tested(
                "trial_gen",
                status == TrialRunStatus.SUCCEEDED,
                run.diagnostic_error_code,
                round((finished_at - run.created_at) * 1000),
                provider=run.provider,
                url=target.base_url,
                model=target.model,
                endpoint_kind=endpoint_kind,
                media_type=target.media_type if target.media_type in ("image", "video") else None,
                failure=failure,
            )

    async def shutdown(self) -> None:
        """进程关停：停掉所有在跑的 run 并按取消结算。

        任务随事件循环消亡时没有进程会回来翻账，故由关停方走取消那条路径：先停任务（记账括号
        据此结算 cancelled），再兜底翻掉没结算成的 pending 行。

        单条 run 结算失败（如库已不可用）不中断这趟排空：异常穿透出去会让后面的 run 一条都
        不停，关停流程里排在本步之后的关 HTTP 客户端与关库也一起跳过。

        已在收尾的 run 拒绝取消，关停等它写完结果：之后关库，收尾段里的记账写入就没处落。
        """
        for run_id in list(self._tasks):
            task = self._tasks.get(run_id)
            try:
                if not await self.cancel(run_id) and task is not None:
                    await asyncio.wait([task])
            except Exception:
                logger.warning("关停时结算测试连接失败：%s", run_id, exc_info=True)
        for run_id, cancel_task in list(self._cancels.items()):
            try:
                await asyncio.shield(cancel_task)
            except Exception:
                logger.warning("关停时等待取消结算失败：%s", run_id, exc_info=True)

    def _release(self, run_id: str) -> Path | None:
        """让出用户的并发名额，交回素材临时目录由调用方删——素材用完即丢，不留在盘上。"""
        self._runs.pop(run_id, None)
        self._owners.pop(run_id, None)
        self._targets.pop(run_id, None)
        self._response_writes.pop(run_id, None)
        self._settling.discard(run_id)
        return self._staging.pop(run_id, None)

    def _prepare_run_dir(self, run_id: str, active: Collection[str]) -> Path:
        """新建前扫一遍过期目录，再建这次 run 的结果目录。线程里跑。"""
        self._purge_expired(active, time.time())
        run_dir = self.root / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        return run_dir

    def _discard(self, run_id: str, staging: Path | None) -> None:
        """删掉一次没跑到终态的 run 在盘上的素材临时目录与结果目录。线程里跑。"""
        if staging is not None:
            _remove_tree(staging)
        _remove_tree(self.root / run_id)


def _artifact_file(run_dir: Path, media_type: str) -> Path:
    return run_dir / _ARTIFACT_FILE_BY_MEDIA_TYPE[media_type]


def _settle_files(result_file: Path, payload: str, staging: Path | None) -> bool:
    """终态落盘：写结果体并删掉素材临时目录。线程里跑。"""
    try:
        result_file.write_text(payload, encoding="utf-8")
    except OSError:
        logger.warning("测试连接结果写盘失败 run_id=%s", result_file.parent.name, exc_info=True)
        return False
    finally:
        if staging is not None:
            _remove_tree(staging)
    return True


async def _gate_trial_video_request(
    caps: VideoCapabilities,
    target: TrialRunTarget,
    parameters: EndpointTestParameters,
    assets: Mapping[str, Path | list[Path] | None],
) -> None:
    """提交前跑生产那道视频能力闸，``caps`` 是按本次请求档位解析好的能力。"""
    from lib.backends.video_frame_slots import gate_video_request, plan_frame_slots
    from lib.speech.audio_utils import probe_reference_audio_total_seconds

    reference_images = assets.get("reference_images")
    reference_audio = assets.get("reference_audio_files")
    audio_files = list(reference_audio) if isinstance(reference_audio, list) else None
    total_seconds = (
        await probe_reference_audio_total_seconds(audio_files)
        if audio_files and caps.max_reference_audio_total_seconds is not None
        else None
    )
    images = list(reference_images) if isinstance(reference_images, list) else None
    end_image = _single(assets.get("end_image"))
    slot_plan = plan_frame_slots(
        start_image=_single(assets.get("start_image")),
        end_image=end_image,
        reference_images=images,
    )
    gate_video_request(
        caps=caps,
        provider=target.provider,
        model=target.model,
        prompt=parameters.prompt,
        has_image=bool(slot_plan.specs),
        has_first_frame=slot_plan.start_index is not None,
        end_image=end_image,
        reference_images=images,
        reference_audio_files=audio_files,
        reference_audio_total_seconds=total_seconds,
    )


def declarative_target(
    definition: Mapping[str, Any],
    credentials: EndpointTestCredentials,
    parameters: EndpointTestParameters,
    *,
    provider: str | None = None,
) -> TrialRunTarget:
    """内联定义的目标：按定义声明的媒体类型直接构造声明式视频或图片 backend。

    ``provider`` 缺省取 ``base_url`` 的 host——内联凭证没有供应商身份，而账本必须落一个能让用户
    日后认出这笔钱花在哪里的值。三节 URL 都写死绝对地址的定义没有 base_url 可取，退而取提交
    地址的 host：那正是这笔钱实际打给谁。
    """
    label = provider or provider_from_base_url(credentials.base_url) or _definition_host(definition)
    media_type = definition_media_type(definition)
    backend_class = DeclarativeImageBackend if media_type == "image" else DeclarativeVideoBackend

    async def build() -> DeclarativeVideoBackend | DeclarativeImageBackend:
        return backend_class(
            api_key=credentials.api_key,
            base_url=credentials.base_url,
            model=parameters.model,
            definition=definition,
            provider=label,
        )

    return TrialRunTarget(
        provider=label,
        model=parameters.model,
        build_backend=build,
        definition=definition,
        media_type=media_type,
        dedup_key=inline_endpoint_dedup_key(definition, credentials.base_url, label),
        base_url=credentials.base_url or definition.get("submit", {}).get("url"),
    )


def artifact_media_type(path: Path) -> str:
    """一份落盘产物的 MIME，按文件头判。

    不按扩展名：产物名是本层按 ``media_type`` 起的，而真实容器由供应商那一侧的导出设置决定，
    同族里换一个（mp4 / mov）名字不会跟着变。认不出的字节给通用二进制类型，让读侧自己去认——
    声明一个错的 MIME 会让浏览器按那个类型去解，比不声明更难排查。
    """
    try:
        with open(path, "rb") as handle:
            head = handle.read(CONTAINER_HEAD_BYTES)
    except OSError:
        return "application/octet-stream"
    return sniff_container(head) or "application/octet-stream"


def provider_from_base_url(base_url: str) -> str:
    return urlsplit(base_url).hostname or base_url


def _definition_host(definition: Mapping[str, Any]) -> str:
    return urlsplit(str(definition.get("submit", {}).get("url", ""))).hostname or ""


def _single(value: Path | list[Path] | None) -> Path | None:
    return value if isinstance(value, Path) else None


def _merge_capture(run: TrialRun, capture: _ResponseCapture) -> None:
    """把这一刻收到的供应商响应并进结果体。"""
    run.submit_response = capture.submit
    run.poll_responses = list(capture.polls)
    run.result_response = capture.result


def _submitted_prompt_id(submit: object) -> str | None:
    """失败在提交之后时，从提交响应里捡回供应商的 id。

    只认 ``prompt_id`` 这一个键（ComfyUI 的提交响应只有它）：声明式端点的 id 键随定义而变，
    那一侧由 ``result.task_id`` 给出，在这里猜键名只会把某个同名的无关字段当成 job id。
    """
    if isinstance(submit, Mapping):
        prompt_id = str(submit.get("prompt_id") or "").strip()
        return prompt_id or None
    return None


def _stage_reports(definition: Mapping[str, Any] | None, capture: _ResponseCapture) -> dict[str, Any]:
    """按运行时阶段生成逐节提取报告。没有可读的取值路径时返回空。

    闸门与「验证响应」同一条：逐阶段提取就是那个模式的机器，这种 kind 答不上「响应这样回我时
    我读成了什么」，这里也就没有可报的——ComfyUI 端点的产物提取是固定代码，不是可配路径。
    """
    if definition is None or not supports_test_mode(str(definition.get("kind", "")), EndpointTestMode.CHECK_RESPONSE):
        return {}
    polls = list(capture.polls)
    bodies: dict[str, object] = {}
    if capture.submit is not None:
        bodies["submit"] = capture.submit
    if polls:
        bodies["poll"] = polls[-1]
    if capture.result is not None:
        bodies["result"] = capture.result
    reports: dict[str, Any] = {}
    for stage in STAGES:
        body = bodies.get(stage)
        if body is None:
            continue
        try:
            reports[stage] = stage_report_payload(check_response(definition, stage, body))
        except Exception:
            logger.debug("测试连接的 %s 节提取报告生成失败", stage, exc_info=True)
    return reports


def _trial_diagnostic_code(exc: BaseException) -> ConnectivityErrorCode:
    """将试跑异常归类为与凭证连通性一致的 ``ConnectivityErrorCode``。"""
    if isinstance(exc, VertexCredentialsError):
        return "invalid_config"
    if isinstance(exc, VideoCapabilityError | ImageCapabilityError | ModelNotInCatalogError):
        return "unsupported"
    err_code, _ = classify_probe_exception(exc, operation=None, _t=lambda key, **_kw: key)
    if err_code == "unknown" and isinstance(exc, ComfyuiError | DeclarativeRuntimeError) and exc.__cause__:
        err_code, _ = classify_probe_exception(exc.__cause__, operation=None, _t=lambda key, **_kw: key)
    return err_code


def _expired(entry: Path, now: float) -> bool:
    return now - entry.stat().st_mtime > TRIAL_RUN_TTL_SECONDS


def _remove_tree(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


_manager: TrialRunManager | None = None


def trial_run_manager() -> TrialRunManager:
    """进程内唯一的登记处。首次取用时扫一遍过期目录（重启中断的 run 没有结果文件，一并清掉）。"""
    global _manager
    if _manager is None:
        _manager = TrialRunManager()
        _manager.purge_expired()
    return _manager


async def shutdown_trial_runs() -> None:
    """进程关停入口：登记处从未被取用时不为关停凭空建一台。"""
    if _manager is not None:
        await _manager.shutdown()
