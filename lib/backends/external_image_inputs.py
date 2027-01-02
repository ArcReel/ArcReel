"""内置与声明式调用通道共享的外部图片 URL 输入准备与租约编排（见 ADR 0028）。

位于 ``lib.backends`` 层，供所有内置图片/视频调用通道与 ``lib.custom_provider`` 共用；
通过 :func:`install_external_image_supply_adapter` 与 ``lib.material`` 解耦，满足
``pyproject.toml`` ``[tool.importlinter]`` 分层契约。
"""

import asyncio
import copy
import logging
import uuid
from collections.abc import AsyncGenerator, Callable, Generator, Sequence, Set
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Literal, Protocol, Self

from lib.backends.http_status_errors import ProviderRejectedError, provider_http_status_code
from lib.db.engine import AsyncSessionFactory
from lib.infra.async_thread import run_noninterruptible_async

logger = logging.getLogger(__name__)

ExternalImageHolderKind = Literal["ingest", "task", "trial_run"]
ExternalImageLeaseOutcome = Literal["rejected", "settled", "ambiguous"]

IMAGE_URL_INPUT_SLOTS: frozenset[str] = frozenset({"start_image", "end_image", "reference_images"})

_DEFINITE_GRPC_REJECTION_CODES: frozenset[str] = frozenset(
    {
        "INVALID_ARGUMENT",
        "UNAUTHENTICATED",
        "PERMISSION_DENIED",
        "NOT_FOUND",
        "FAILED_PRECONDITION",
        "OUT_OF_RANGE",
        "UNIMPLEMENTED",
        "RESOURCE_EXHAUSTED",
        "ALREADY_EXISTS",
    }
)


def slot_uses_image_url(
    slot: str, *, prefer_image_url: bool, url_slots: Set[str], required_url_slots: Set[str]
) -> bool:
    return slot in required_url_slots or (prefer_image_url and slot in url_slots)


_image_metadata_lookup: Callable[[Path], tuple[str, int | None] | None] | None = None


def install_external_image_metadata_lookup(lookup: Callable[[Path], tuple[str, int | None] | None]) -> None:
    global _image_metadata_lookup
    _image_metadata_lookup = lookup


def external_image_extension_and_size(path: Path) -> tuple[str, int | None]:
    metadata = _image_metadata_lookup(path) if _image_metadata_lookup else None
    if metadata is None:
        return path.suffix.lower(), None
    extension, size = metadata
    return (extension or path.suffix).lower(), size


class ExternalImageSupplyAdapter(Protocol):
    """外部图片 URL 供给边界适配器，由 ``lib.material.external_image_supply`` 登记实现。"""

    async def ensure_ready(self, session_factory: AsyncSessionFactory) -> None: ...

    async def issue_url_for_path(
        self,
        session_factory: AsyncSessionFactory,
        *,
        path: Path,
        holder_kind: ExternalImageHolderKind,
        holder_id: str,
        data_root: Path | None,
    ) -> tuple[str, str]:
        """为图片路径签发外部 URL，返回 ``(url, lease_id)``；远端正式对象直签做到 ``GET=0, PUT=0``。"""
        ...

    async def mark_outcome(
        self,
        session_factory: AsyncSessionFactory,
        *,
        lease_ids: Sequence[str],
        outcome: ExternalImageLeaseOutcome,
    ) -> None: ...


_supply_adapter: ExternalImageSupplyAdapter | None = None


def install_external_image_supply_adapter(adapter: ExternalImageSupplyAdapter) -> None:
    """登记外部图片 URL 供给适配器（由 ``lib.material.external_image_supply`` 模块加载时调用）。"""
    global _supply_adapter
    _supply_adapter = adapter


def require_external_image_supply_adapter() -> ExternalImageSupplyAdapter:
    if _supply_adapter is None:
        raise RuntimeError(
            "external image supply adapter not installed: lib.material.external_image_supply was never imported"
        )
    return _supply_adapter


@dataclass(frozen=True)
class ExternalImageLeaseContext:
    """外部图片 URL 租约的调用上下文（如试跑 ``trial_run:<id>`` 或测试指定 ``session_factory``）。"""

    holder_kind: ExternalImageHolderKind
    holder_id: str
    session_factory: AsyncSessionFactory | None = None
    data_root: Path | None = None


_EXTERNAL_IMAGE_LEASE_CONTEXT: ContextVar[ExternalImageLeaseContext | None] = ContextVar(
    "external_image_lease_context",
    default=None,
)


@contextmanager
def external_image_lease_context(
    *,
    holder_kind: ExternalImageHolderKind,
    holder_id: str,
    session_factory: AsyncSessionFactory | None = None,
    data_root: Path | None = None,
) -> Generator[None]:
    """在当前异步上下文绑定外部图片 URL 租约持有方（如试跑 ``trial_run:<run_id>``）。"""
    token = _EXTERNAL_IMAGE_LEASE_CONTEXT.set(
        ExternalImageLeaseContext(
            holder_kind=holder_kind,
            holder_id=holder_id,
            session_factory=session_factory,
            data_root=data_root,
        )
    )
    try:
        yield
    finally:
        _EXTERNAL_IMAGE_LEASE_CONTEXT.reset(token)


def active_external_image_lease_context() -> ExternalImageLeaseContext | None:
    return _EXTERNAL_IMAGE_LEASE_CONTEXT.get()


def default_external_image_session_factory() -> AsyncSessionFactory:
    from lib.db import async_session_factory

    return async_session_factory


def resolve_external_image_session_factory(
    session_factory: AsyncSessionFactory | None = None,
) -> AsyncSessionFactory:
    active_ctx = active_external_image_lease_context()
    return (
        session_factory
        or (active_ctx.session_factory if active_ctx is not None else None)
        or default_external_image_session_factory()
    )


async def ensure_external_image_supply_ready_for_context(
    session_factory: AsyncSessionFactory | None = None,
) -> None:
    """校验当前实例外部图片 URL 供给是否已就绪（仅读状态，不签发租约或上传字节）。"""
    adapter = require_external_image_supply_adapter()
    await adapter.ensure_ready(resolve_external_image_session_factory(session_factory))


async def finalize_external_image_leases(
    lease_ids: Sequence[str],
    *,
    session_factory: AsyncSessionFactory | None,
    outcome: ExternalImageLeaseOutcome,
) -> None:
    """推进已签发的外部取图租约终态；清理记录失败不掩盖主流程结果。"""
    if not lease_ids or session_factory is None or _supply_adapter is None:
        return
    try:
        await run_noninterruptible_async(
            _supply_adapter.mark_outcome(
                session_factory,
                lease_ids=lease_ids,
                outcome=outcome,
            )
        )
    except Exception:
        logger.warning(
            "更新外部取图租约终态失败 outcome=%s lease_count=%d",
            outcome,
            len(lease_ids),
            exc_info=True,
        )


def is_definite_external_submit_rejection(exc: BaseException) -> bool:
    """判断提交阶段异常是否属于上游明确未受理（可安全按 ``rejected`` 立即清理租约）。

    兼容 httpx2、OpenAI 兼容 SDK（``status_code`` 属性）与 gRPC（如 ``xai_sdk`` 错误码），不引入第三方 SDK 依赖。
    """
    if isinstance(exc, asyncio.CancelledError):
        return False
    if isinstance(exc, ProviderRejectedError):
        return True
    status_code = provider_http_status_code(exc)
    if status_code is not None:
        return 400 <= status_code < 500 and status_code != 408
    code_fn = getattr(exc, "code", None)
    if callable(code_fn):
        try:
            grpc_code = code_fn()
            code_name = getattr(grpc_code, "name", None)
            if isinstance(code_name, str):
                return code_name in _DEFINITE_GRPC_REJECTION_CODES
        except (AttributeError, TypeError, ValueError, RuntimeError) as exc:
            logger.debug("ignoring non-gRPC code() failure during rejection check: %s", exc)
            return False
    return False


class UrlImageInputMixin:
    """内置图片/视频调用通道的外部图片 URL 输入偏好混入。

    各通道按类属性 ``URL_IMAGE_SLOTS`` 显式声明真实支持外部 URL 的图片槽位集合
    （``{"start_image", "end_image", "reference_images"}`` 的子集）；协议不支持外部 URL
    的通道显式声明为空集 ``frozenset()``。协议强制仅接受外部 URL（不接受内联 data URI）
    的槽位另以 ``REQUIRED_URL_IMAGE_SLOTS`` 声明，默认即走统一外部图片 URL 供给。
    其余槽位在未开启模型级 ``prefer_image_url`` 偏好时保持端点原有行为，绝不静默切换 Base64 为 URL。
    """

    URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = frozenset()
    REQUIRED_URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = frozenset()
    _prefer_image_url: bool = False

    @property
    def prefer_image_url(self) -> bool:
        return bool(getattr(self, "_prefer_image_url", False))

    def with_prefer_image_url(self, prefer_image_url: bool) -> Self:
        """返回应用了模型级图片 URL 偏好的浅拷贝副本，不改动原实例与缓存条目。"""
        clone = copy.copy(self)
        clone._prefer_image_url = bool(prefer_image_url)
        return clone

    def image_input_uses_url(self, slot: str) -> bool:
        """当前实例在指定图片槽位上是否走外部图片 URL（供编排层按槽位跳过内联压缩与准入判断）。"""
        return slot_uses_image_url(
            slot,
            prefer_image_url=self.prefer_image_url,
            url_slots=self.URL_IMAGE_SLOTS,
            required_url_slots=self.REQUIRED_URL_IMAGE_SLOTS,
        )

    def image_input_skips_inline_compression(self, slot: str) -> bool:
        """指定槽位是否全部走外部 URL 从而可安全跳过 8 MiB 内联压缩（内置通道每槽位仅单一编码）。"""
        return self.image_input_uses_url(slot)


class ExternalImageUrlSession:
    """单次提交的外部图片 URL 签发与租约收尾会话。

    用法：
    1. 在实际发送付费请求前（推迟签发）调用 :meth:`issue_url` 为走 URL 的槽位签发限时链接；
    2. 即将发送提交请求前调用 :meth:`mark_submitting`；
    3. 供应商明确受理提交后立即调用 :meth:`mark_submitted`（异步轮询通道若在轮询或持久化 job_id 阶段异常，
       租约将按 ``ambiguous`` 保留至过期后 1 小时，防止提前释放仍在执行的任务输入）；
    4. 同步生成已返回结果或异步轮询确认到达供应商终态后调用 :meth:`mark_settled`（正常退出 ``async with`` 亦视作 ``settled``）；
    5. 退出 ``async with`` 块时自动按 ``rejected`` / ``ambiguous`` / ``settled`` 推进租约清理。
    """

    def __init__(
        self,
        *,
        task_id: str | None = None,
        session_factory: AsyncSessionFactory | None = None,
        data_root: Path | None = None,
    ) -> None:
        self._task_id = task_id
        self._session_factory_override = session_factory
        self._data_root_override = data_root
        self._resolved_factory: AsyncSessionFactory | None = None
        self._resolved_data_root: Path | None = None
        self._holder_kind: ExternalImageHolderKind = "task"
        self._holder_id: str | None = None
        self._ready_checked = False
        self._lease_ids: list[str] = []
        self._submitting = False
        self._submitted = False
        self._settled = False
        self._ambiguous = False

    @property
    def lease_ids(self) -> tuple[str, ...]:
        return tuple(self._lease_ids)

    def mark_submitting(self) -> None:
        self._submitting = True

    def mark_submitted(self) -> None:
        self._submitted = True

    def mark_settled(self) -> None:
        self._settled = True

    def mark_ambiguous(self) -> None:
        self._ambiguous = True

    async def _ensure_ready(self) -> ExternalImageSupplyAdapter:
        adapter = require_external_image_supply_adapter()
        if not self._ready_checked:
            active_ctx = active_external_image_lease_context()
            self._resolved_factory = resolve_external_image_session_factory(self._session_factory_override)
            self._resolved_data_root = self._data_root_override or (
                active_ctx.data_root if active_ctx is not None else None
            )
            self._holder_kind = active_ctx.holder_kind if active_ctx is not None else "task"
            self._holder_id = active_ctx.holder_id if active_ctx is not None else (self._task_id or uuid.uuid4().hex)
            await adapter.ensure_ready(self._resolved_factory)
            self._ready_checked = True
        return adapter

    async def issue_url(self, path: Path) -> str:
        """校验供给就绪（首次调用）并签发单张图片的外部 URL；远端正式对象直签做到 GET=0, PUT=0。"""
        adapter = await self._ensure_ready()
        assert self._resolved_factory is not None
        assert self._holder_id is not None
        url, lease_id = await adapter.issue_url_for_path(
            self._resolved_factory,
            path=path,
            holder_kind=self._holder_kind,
            holder_id=self._holder_id,
            data_root=self._resolved_data_root,
        )
        self._lease_ids.append(lease_id)
        return url

    async def issue_urls(self, paths: Sequence[Path], *, max_concurrency: int = 16) -> list[str]:
        """并发签发多张图片的外部 URL，保持输入顺序并在失败或取消时记录全部已签发租约供收尾清理。"""
        target_paths = [Path(path) for path in paths]
        if not target_paths:
            return []
        if len(target_paths) == 1:
            return [await self.issue_url(target_paths[0])]

        adapter = await self._ensure_ready()
        assert self._resolved_factory is not None
        assert self._holder_id is not None
        factory = self._resolved_factory
        holder_kind = self._holder_kind
        holder_id = self._holder_id
        data_root = self._resolved_data_root

        limit = max(1, min(max_concurrency, len(target_paths)))
        semaphore = asyncio.Semaphore(limit)
        issued_slots: list[tuple[str, str] | None] = [None] * len(target_paths)

        async def _issue_one(index: int, path: Path) -> None:
            async with semaphore:
                url, lease_id = await adapter.issue_url_for_path(
                    factory,
                    path=path,
                    holder_kind=holder_kind,
                    holder_id=holder_id,
                    data_root=data_root,
                )
                issued_slots[index] = (url, lease_id)

        tasks = [asyncio.create_task(_issue_one(index, path)) for index, path in enumerate(target_paths)]
        first_error: BaseException | None = None
        try:
            pending = set(tasks)
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_EXCEPTION)
                for task in tasks:
                    if task not in done:
                        continue
                    exc = asyncio.CancelledError() if task.cancelled() else task.exception()
                    if exc is not None and first_error is None:
                        first_error = exc
                if first_error is not None:
                    break
        except BaseException as exc:
            first_error = exc
        finally:
            if first_error is not None:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await run_noninterruptible_async(asyncio.gather(*tasks, return_exceptions=True))
            for slot in issued_slots:
                if slot is not None:
                    self._lease_ids.append(slot[1])

        if first_error is not None:
            raise first_error
        return [slot[0] for slot in issued_slots if slot is not None]

    async def finalize(self, exc: BaseException | None) -> None:
        if not self._lease_ids:
            return
        outcome: ExternalImageLeaseOutcome
        if self._ambiguous:
            outcome = "ambiguous"
        elif exc is None or self._settled:
            outcome = "settled"
        elif self._submitted:
            outcome = "ambiguous"
        elif not self._submitting:
            outcome = "rejected"
        else:
            outcome = "rejected" if is_definite_external_submit_rejection(exc) else "ambiguous"
        await finalize_external_image_leases(
            self._lease_ids,
            session_factory=self._resolved_factory,
            outcome=outcome,
        )


_ambiguity_callbacks: ContextVar[tuple[Callable[[], None], ...]] = ContextVar(
    "submit_attempt_ambiguity_callbacks", default=()
)


@contextmanager
def on_submit_attempt_ambiguous(callback: Callable[[], None]) -> Generator[None]:
    token = _ambiguity_callbacks.set((*_ambiguity_callbacks.get(), callback))
    try:
        yield
    finally:
        _ambiguity_callbacks.reset(token)


def note_external_submit_attempt_failure(exc: BaseException, callback: Callable[[], None] | None = None) -> None:
    if not is_definite_external_submit_rejection(exc):
        for registered in _ambiguity_callbacks.get():
            registered()
        if callback is not None:
            callback()


@asynccontextmanager
async def external_image_url_session(
    *,
    task_id: str | None = None,
    session_factory: AsyncSessionFactory | None = None,
    data_root: Path | None = None,
) -> AsyncGenerator[ExternalImageUrlSession]:
    """为单次提交建立外部图片 URL 租约会话。"""
    session = ExternalImageUrlSession(
        task_id=task_id,
        session_factory=session_factory,
        data_root=data_root,
    )

    def mark_if_submitting() -> None:
        if session._submitting and not session._submitted:
            session.mark_ambiguous()

    caught: BaseException | None = None
    try:
        with on_submit_attempt_ambiguous(mark_if_submitting):
            yield session
    except BaseException as exc:
        caught = exc
        raise
    finally:
        await session.finalize(caught)
