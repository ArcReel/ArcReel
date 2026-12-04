"""统一的图片执行冻结描述符、保护会话与按需字节物化（见 ``docs/adr/0117``、``docs/adr/0118``、``docs/adr/0131``）。

将「执行冻结」（确定不可变内容身份、摘要、存储定位并登记短期保护）与「本地字节物化」解耦：
- 远端正式对象在冻结阶段只登记 ``task:`` + ``freeze:`` 短期保护引用，不提前回源落盘；
  走外部图片 URL 或供应商素材引用时全程免回源（GET=0, PUT=0），即使冻结后源图片被删除或替换仍可读回同一冻结内容。
- 本地图片（及本地字节偏离远端记录摘要的图片）在冻结阶段复制到任务私有目录。
- 仅在实际需要内联字节或本地压缩的槽位上，由调用层按需经 :func:`materialize_frozen_image` 落盘并按摘要校验。
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import hmac
import logging
import os
import shutil
import threading
import uuid
from collections.abc import AsyncGenerator, Callable, Generator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from lib.db.engine import AsyncSessionFactory
from lib.infra.async_thread import EventLoopBridge, run_noninterruptible_async, run_sync_transaction
from lib.infra.content_digest import sha256_file_with_size
from lib.material.formal_objects import (
    TASK_HOLDER_PREFIX,
    AcquiredFreezeRef,
    ObjectStorageRelocatingError,
    acquire_freeze_reference,
    release_freeze_reference,
)
from lib.material.storage import ObjectLocator, normalize_media_extension
from lib.material.work_files import (
    MaterialConnectionUnavailableError,
    MaterialFetchFailedError,
    fetch_object_content,
    find_remote_work_file,
)
from lib.object_storage.client import IMAGE_CONTENT_TYPES

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class FrozenImageDescriptor:
    """一张已冻结图片的统一不可变描述符，同时承载本地副本与远端正式对象。"""

    handle_path: Path
    source_path: Path
    content_digest: str
    extension: str
    size_bytes: int | None = None
    content_version_id: str | None = None
    formal_locator: ObjectLocator | None = None
    local_path: Path | None = None
    freeze_ref: AcquiredFreezeRef | None = None

    @property
    def is_remote_backed(self) -> bool:
        return self.formal_locator is not None and self.local_path is None


def normalized_image_extension(recorded_ext: str | None, source: Path) -> str:
    """将记录的扩展名或来源后缀规范化为受支持的图片扩展名，回退到 ``.png``。"""
    for candidate in (recorded_ext, source.suffix):
        if not candidate:
            continue
        try:
            normalized = normalize_media_extension(candidate)
        except ValueError:
            continue
        if normalized in IMAGE_CONTENT_TYPES:
            return normalized
    return ".png"


class FreezeProtectionSession:
    """单次任务执行冻结的远端正式对象保护会话（支持从工作线程经 ``EventLoopBridge`` 同步登记）。"""

    def __init__(
        self,
        *,
        holder_key: str,
        bridge: EventLoopBridge,
        session_factory: AsyncSessionFactory | None = None,
    ) -> None:
        self.holder_key = holder_key
        self.bridge = bridge
        self.session_factory = session_factory
        self._lock = threading.Lock()
        self._acquired: list[AcquiredFreezeRef] = []

    async def acquire(
        self, locator: ObjectLocator
    ) -> AcquiredFreezeRef | Literal["connection_unavailable", "object_missing"]:
        result = await acquire_freeze_reference(locator, self.holder_key, session_factory=self.session_factory)
        if isinstance(result, AcquiredFreezeRef):
            with self._lock:
                self._acquired.append(result)
        return result

    def acquire_sync(
        self, locator: ObjectLocator
    ) -> AcquiredFreezeRef | Literal["connection_unavailable", "object_missing"]:
        result = self.bridge.run(
            acquire_freeze_reference(locator, self.holder_key, session_factory=self.session_factory)
        )
        if isinstance(result, AcquiredFreezeRef):
            with self._lock:
                self._acquired.append(result)
        return result

    def release_sync(self, ref: AcquiredFreezeRef) -> None:
        with self._lock:
            if ref not in self._acquired:
                return
            self._acquired.remove(ref)
        self.bridge.run(release_freeze_reference(ref, session_factory=self.session_factory))

    async def release_ref(self, ref: AcquiredFreezeRef) -> None:
        with self._lock:
            if ref not in self._acquired:
                return
            self._acquired.remove(ref)
        await release_freeze_reference(ref, session_factory=self.session_factory)

    async def release_all(self) -> None:
        with self._lock:
            remaining = list(self._acquired)
            self._acquired.clear()
        for ref in remaining:
            try:
                await release_freeze_reference(ref, session_factory=self.session_factory)
            except Exception:
                logger.warning(
                    "释放冻结正式对象保护引用失败 holder=%s ref=%s",
                    ref.holder_key,
                    ref.ref_id,
                    exc_info=True,
                )


_ACTIVE_FREEZE_SESSION: ContextVar[FreezeProtectionSession | None] = ContextVar(
    "active_freeze_protection_session",
    default=None,
)
_ACTIVE_FROZEN_DESCRIPTORS: ContextVar[Mapping[Path, FrozenImageDescriptor] | None] = ContextVar(
    "active_frozen_image_descriptors",
    default=None,
)


def active_freeze_protection_session() -> FreezeProtectionSession | None:
    return _ACTIVE_FREEZE_SESSION.get()


def format_freeze_holder_key(holder_id: str | None = None) -> str:
    raw = (holder_id or "").strip() or uuid.uuid4().hex
    return f"{TASK_HOLDER_PREFIX}{raw}"


@contextmanager
def bind_freeze_protection_session(session: FreezeProtectionSession) -> Generator[FreezeProtectionSession]:
    """在当前上下文中绑定已有保护会话（不接管其最终释放生命周期）。"""
    token = _ACTIVE_FREEZE_SESSION.set(session)
    try:
        yield session
    finally:
        _ACTIVE_FREEZE_SESSION.reset(token)


@asynccontextmanager
async def freeze_protection_scope(
    *,
    holder_id: str | None = None,
    session_factory: AsyncSessionFactory | None = None,
) -> AsyncGenerator[FreezeProtectionSession]:
    """为异步任务开启执行冻结保护作用域；退出（含取消与异常）时统一释放仍持有的冻结引用。"""
    session = FreezeProtectionSession(
        holder_key=format_freeze_holder_key(holder_id),
        bridge=EventLoopBridge.capture(),
        session_factory=session_factory,
    )
    token = _ACTIVE_FREEZE_SESSION.set(session)
    try:
        yield session
    finally:
        _ACTIVE_FREEZE_SESSION.reset(token)
        await run_noninterruptible_async(session.release_all())


@contextmanager
def frozen_image_descriptors(descriptors: Mapping[Path, FrozenImageDescriptor]) -> Generator[None]:
    """在本次供应商调用上下文绑定冻结图片描述符，供外部图片 URL 供给直接消费冻结身份。"""
    token = _ACTIVE_FROZEN_DESCRIPTORS.set(descriptors)
    try:
        yield
    finally:
        _ACTIVE_FROZEN_DESCRIPTORS.reset(token)


def lookup_frozen_image_descriptor(path: Path) -> FrozenImageDescriptor | None:
    descriptors = _ACTIVE_FROZEN_DESCRIPTORS.get()
    if not descriptors:
        return None
    direct = descriptors.get(path)
    if direct is not None:
        return direct
    return descriptors.get(Path(os.path.abspath(path)))


@dataclass(frozen=True, slots=True)
class FrozenImageObservation:
    """冻结单张图片时的观测证据，供同组冻结末尾复核是否发生并发漂移。"""

    descriptor: FrozenImageDescriptor
    resolved_local_path: Path | None
    remote_identity: tuple[str, str, ObjectLocator] | None


@dataclass(frozen=True, slots=True)
class InitialImageObservation:
    """组内冻结第一阶段对单张源图的只读观测，用于在复制/保护前锁定预期摘要。"""

    source_path: Path
    is_local_file: bool
    resolved_local_path: Path | None
    expected_digest: str
    local_size_bytes: int | None
    remote_content_version_id: str | None
    remote_digest: str | None
    remote_extension: str | None
    remote_locator: ObjectLocator | None


def inspect_image_source_sync(source: Path) -> InitialImageObservation:
    """第一阶段只读观测：记录本地字节摘要或已淘汰远端正式对象的不可变身份，不触发远端回源。"""
    remote = find_remote_work_file(source)
    work_file = remote[1] if remote is not None else None
    if source.is_file():
        resolved = source.resolve(strict=True)
        actual_digest, actual_size = sha256_file_with_size(source)
        return InitialImageObservation(
            source_path=source,
            is_local_file=True,
            resolved_local_path=resolved,
            expected_digest=actual_digest,
            local_size_bytes=actual_size,
            remote_content_version_id=work_file.content_version_id if work_file is not None else None,
            remote_digest=work_file.digest if work_file is not None else None,
            remote_extension=work_file.extension if work_file is not None else None,
            remote_locator=work_file.stored if work_file is not None else None,
        )
    if source.is_symlink() or source.exists() or work_file is None:
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(source))
    return InitialImageObservation(
        source_path=source,
        is_local_file=False,
        resolved_local_path=None,
        expected_digest=work_file.digest,
        local_size_bytes=None,
        remote_content_version_id=work_file.content_version_id,
        remote_digest=work_file.digest,
        remote_extension=work_file.extension,
        remote_locator=work_file.stored,
    )


def freeze_observed_image_sync(
    initial: InitialImageObservation,
    *,
    local_target: Callable[[Path], Path],
    session: FreezeProtectionSession | None = None,
) -> FrozenImageObservation:
    """第二阶段冻结：远端正式对象登记短期保护引用（不落盘字节），本地图片复制到 ``local_target``。"""
    active_session = session if session is not None else active_freeze_protection_session()
    source = initial.source_path

    if initial.is_local_file:
        if (
            initial.remote_locator is not None
            and initial.remote_digest is not None
            and initial.remote_content_version_id is not None
            and hmac.compare_digest(initial.remote_digest, initial.expected_digest)
            and active_session is not None
        ):
            try:
                acquired = active_session.acquire_sync(initial.remote_locator)
            except ObjectStorageRelocatingError:
                acquired = "connection_unavailable"
            if isinstance(acquired, AcquiredFreezeRef):
                descriptor = FrozenImageDescriptor(
                    handle_path=source,
                    source_path=source,
                    content_digest=initial.expected_digest,
                    extension=normalized_image_extension(initial.remote_extension, source),
                    size_bytes=initial.local_size_bytes,
                    content_version_id=initial.remote_content_version_id,
                    formal_locator=initial.remote_locator,
                    local_path=None,
                    freeze_ref=acquired,
                )
                return FrozenImageObservation(
                    descriptor=descriptor,
                    resolved_local_path=initial.resolved_local_path,
                    remote_identity=(
                        initial.remote_content_version_id,
                        initial.remote_digest,
                        initial.remote_locator,
                    ),
                )

        target = local_target(source)
        shutil.copyfile(source, target)
        copied_digest, copied_size = sha256_file_with_size(target)
        if not hmac.compare_digest(copied_digest, initial.expected_digest):
            raise OSError("reference images changed while they were frozen")
        content_version_id = (
            initial.remote_content_version_id
            if (initial.remote_digest is not None and hmac.compare_digest(initial.remote_digest, copied_digest))
            else None
        )
        descriptor = FrozenImageDescriptor(
            handle_path=target,
            source_path=source,
            content_digest=copied_digest,
            extension=normalized_image_extension(None, source),
            size_bytes=copied_size,
            content_version_id=content_version_id,
            formal_locator=None,
            local_path=target,
            freeze_ref=None,
        )
        return FrozenImageObservation(
            descriptor=descriptor,
            resolved_local_path=initial.resolved_local_path,
            remote_identity=None,
        )

    assert initial.remote_locator is not None
    assert initial.remote_content_version_id is not None
    assert initial.remote_digest is not None
    if active_session is None:
        raise MaterialFetchFailedError("freeze_session_required")
    acquired = active_session.acquire_sync(initial.remote_locator)
    if acquired == "connection_unavailable":
        raise MaterialConnectionUnavailableError()
    if acquired == "object_missing":
        raise MaterialFetchFailedError("not_found")
    descriptor = FrozenImageDescriptor(
        handle_path=source,
        source_path=source,
        content_digest=initial.remote_digest,
        extension=normalized_image_extension(initial.remote_extension, source),
        size_bytes=acquired.size_bytes,
        content_version_id=initial.remote_content_version_id,
        formal_locator=initial.remote_locator,
        local_path=None,
        freeze_ref=acquired,
    )
    return FrozenImageObservation(
        descriptor=descriptor,
        resolved_local_path=None,
        remote_identity=(initial.remote_content_version_id, initial.remote_digest, initial.remote_locator),
    )


def freeze_image_entry_sync(
    source: Path,
    *,
    local_target: Callable[[Path], Path],
    session: FreezeProtectionSession | None = None,
) -> FrozenImageObservation:
    """在工作线程里冻结单张图片（本地文件或远端正式对象），不触发远端回源下载。"""
    initial = inspect_image_source_sync(source)
    return freeze_observed_image_sync(initial, local_target=local_target, session=session)


def freeze_direct_images_sync(
    sources: Sequence[Path],
    *,
    session: FreezeProtectionSession | None = None,
) -> dict[Path, FrozenImageDescriptor]:
    """为无任务暂存目录的直调入口冻结图片描述符：远端正式对象登记短期保护，本地文件保持原路径不建副本。"""
    active_session = session if session is not None else active_freeze_protection_session()
    descriptors: dict[Path, FrozenImageDescriptor] = {}
    acquired_refs: list[AcquiredFreezeRef] = []
    try:
        for source in sources:
            if source in descriptors:
                continue
            initial = inspect_image_source_sync(source)
            if (
                initial.remote_locator is not None
                and initial.remote_content_version_id is not None
                and initial.remote_digest is not None
                and hmac.compare_digest(initial.remote_digest, initial.expected_digest)
                and (not initial.is_local_file or active_session is not None)
            ):
                if active_session is None:
                    raise MaterialFetchFailedError("freeze_session_required")
                try:
                    acquired = active_session.acquire_sync(initial.remote_locator)
                except ObjectStorageRelocatingError:
                    if initial.is_local_file:
                        acquired = "connection_unavailable"
                    else:
                        raise
                if isinstance(acquired, AcquiredFreezeRef):
                    acquired_refs.append(acquired)
                    descriptors[source] = FrozenImageDescriptor(
                        handle_path=source,
                        source_path=source,
                        content_digest=initial.expected_digest,
                        extension=normalized_image_extension(initial.remote_extension, source),
                        size_bytes=(
                            initial.local_size_bytes if initial.local_size_bytes is not None else acquired.size_bytes
                        ),
                        content_version_id=initial.remote_content_version_id,
                        formal_locator=initial.remote_locator,
                        local_path=None,
                        freeze_ref=acquired,
                    )
                    continue
                if not initial.is_local_file:
                    if acquired == "connection_unavailable":
                        raise MaterialConnectionUnavailableError()
                    raise MaterialFetchFailedError("not_found")
            descriptors[source] = FrozenImageDescriptor(
                handle_path=source,
                source_path=source,
                content_digest=initial.expected_digest,
                extension=normalized_image_extension(initial.remote_extension, source),
                size_bytes=initial.local_size_bytes,
                content_version_id=(
                    initial.remote_content_version_id
                    if initial.remote_digest is not None
                    and hmac.compare_digest(initial.remote_digest, initial.expected_digest)
                    else None
                ),
                formal_locator=None,
                local_path=source,
                freeze_ref=None,
            )
    except BaseException:
        if active_session is not None:
            for ref in acquired_refs:
                active_session.release_sync(ref)
        raise
    return descriptors


def verify_frozen_observation_unchanged_sync(observation: FrozenImageObservation) -> None:
    """同组图片冻结末尾复核：源图片在组内冻结窗口未发生替换或篡改。"""
    source = observation.descriptor.source_path
    expected_digest = observation.descriptor.content_digest
    if observation.remote_identity is not None:
        current_remote = find_remote_work_file(source)
        if current_remote is None:
            raise OSError("reference images changed while they were frozen")
        wf = current_remote[1]
        if (wf.content_version_id, wf.digest, wf.stored) != observation.remote_identity:
            raise OSError("reference images changed while they were frozen")
        if source.is_file():
            actual_digest, _ = sha256_file_with_size(source)
            if not hmac.compare_digest(actual_digest, expected_digest):
                raise OSError("reference images changed while they were frozen")
        return

    assert observation.resolved_local_path is not None
    if source.resolve(strict=True) != observation.resolved_local_path:
        raise OSError("reference images changed while they were frozen")
    actual_digest, _ = sha256_file_with_size(source)
    if not hmac.compare_digest(actual_digest, expected_digest):
        raise OSError("reference images changed while they were frozen")


def _read_matching_local_bytes(path: Path, expected_digest: str) -> bytes | None:
    if not path.is_file():
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if hmac.compare_digest(hashlib.sha256(data).hexdigest(), expected_digest):
        return data
    return None


async def load_frozen_image_bytes(
    descriptor: FrozenImageDescriptor,
    *,
    session_factory: AsyncSessionFactory | None = None,
) -> bytes:
    """按需读取冻结图片的不可变字节并校验摘要（仅在非直签或需要内联字节时调用）。"""
    if descriptor.local_path is not None:
        local_data = await asyncio.to_thread(
            _read_matching_local_bytes, descriptor.local_path, descriptor.content_digest
        )
        if local_data is not None:
            return local_data

    source_data = await asyncio.to_thread(_read_matching_local_bytes, descriptor.source_path, descriptor.content_digest)
    if source_data is not None:
        return source_data

    if descriptor.formal_locator is None:
        raise FileNotFoundError(descriptor.source_path)

    data = await fetch_object_content(descriptor.formal_locator, session_factory=session_factory)
    actual_digest = await asyncio.to_thread(lambda b: hashlib.sha256(b).hexdigest(), data)
    if not hmac.compare_digest(actual_digest, descriptor.content_digest):
        raise MaterialFetchFailedError("content_mismatch")
    return data


async def materialize_frozen_image(
    descriptor: FrozenImageDescriptor,
    target_dir: Path,
    *,
    index: int = 0,
    session_factory: AsyncSessionFactory | None = None,
) -> Path:
    """仅为实际需要内联字节或本地处理的槽位按需物化冻结图片到 ``target_dir``。"""
    if descriptor.local_path is not None and await asyncio.to_thread(descriptor.local_path.is_file):
        return descriptor.local_path

    data = await load_frozen_image_bytes(descriptor, session_factory=session_factory)
    filename = f"{index:04d}-{descriptor.source_path.stem}{descriptor.extension}"
    target = target_dir / filename

    def _write() -> Path:
        target_dir.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target

    return await run_sync_transaction(_write)


__all__ = [
    "FreezeProtectionSession",
    "FrozenImageDescriptor",
    "FrozenImageObservation",
    "InitialImageObservation",
    "active_freeze_protection_session",
    "bind_freeze_protection_session",
    "format_freeze_holder_key",
    "freeze_direct_images_sync",
    "freeze_image_entry_sync",
    "freeze_observed_image_sync",
    "freeze_protection_scope",
    "frozen_image_descriptors",
    "inspect_image_source_sync",
    "load_frozen_image_bytes",
    "lookup_frozen_image_descriptor",
    "materialize_frozen_image",
    "normalized_image_extension",
    "verify_frozen_observation_unchanged_sync",
]
