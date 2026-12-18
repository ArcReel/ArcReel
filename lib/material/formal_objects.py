"""正式提交与对象存储里的正式素材对象（见 ADR 0021）。

**正式提交入口** 是 :func:`formal_commit`：调用方在其中执行既有的正式写入编排（写正式文件、版本记录、产物清单），
入口按全局设置决定这次新写入的内容版本保存在本地还是对象存储。远端保存发生在版本管理器写版本记录之前
（:class:`ObjectContentStorage.persist`）：对象写入并经 HEAD 确认后才返回持久定位，失败时版本管理器与调用方
照旧回滚，旧版本、产物清单与正式文件不变。只有图片类资源写进对象存储，视频与音频照旧保存在本地。

**对象与归属**：对象 key 按内容摘要命名（:data:`FORMAL_PREFIX`，与中转副本的前缀分开），同一连接里同字节的内容
版本共用一个对象。``object_storage_formal_object`` 在上传前登记对象，``object_storage_formal_object_ref`` 记录
引用：进行中的提交占用（``pending``）与版本历史中的内容版本使用（``active``）。规则：

- 对象只要还有任何引用就不删除；
- 失败补偿只删除本次提交新建、结算后确认没有任何引用的对象，复用的对象一律不删；
- 删除失败保留定位与原因（``last_error``），由 :func:`sweep_formal_objects` 按退避重试；
- 结算（:meth:`ObjectContentStorage.settle`）在项目锁与版本锁内按项目此刻的版本历史与回收站判断引用，不以提交是否抛错为准；
  进程在提交中途退出时，下次启动由 :func:`recover_formal_commits` 补做结算。

**保留契约**（见 ADR 0021）：引用记在引用方名下，引用方是项目（项目名；整体删除后改挂墓碑名），
或拥有独立类型与 ID 的全局条目和任务。对象只要还有任何引用就保留，失去全部引用后由
:func:`collect_unreferenced_objects` 这一处统一转为待删除并删除；各生命周期只维护自己名下的引用：

- 项目：版本历史里的内容版本记 ``active``，项目回收站里仍可恢复的记 ``trashed``，由
  :func:`reconcile_project_references` 按项目此刻的状态重算；回收站彻底删除、清空、过期后调用
  :func:`reconcile_and_collect`，已删除项目彻底删除后调用 :func:`release_holder`。维护循环
  （:func:`retain_formal_objects`）定期对所有项目重算一遍兜底。
- 跨项目消费者：使用前 :func:`add_reference`，不再使用时 :func:`remove_reference`，整体消失时 :func:`release_holder`。
"""

import asyncio
import hashlib
import json
import logging
import os
import threading
import uuid
from collections.abc import AsyncGenerator, Callable, Collection, Generator, Iterable
from contextlib import AbstractContextManager, ExitStack, asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, Literal, cast

from sqlalchemy import case, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from lib.config.repository import SystemSettingRepository
from lib.db.base import utc_now
from lib.db.engine import AsyncSessionFactory
from lib.db.models.object_storage import FormalObject, FormalObjectRef, ObjectStorageConnection
from lib.db.repositories.object_storage_repo import ObjectStorageConnectionRepository
from lib.db.repositories.project_records import parse_deleted_project_name, purge_retired_project_records
from lib.infra.api_errors import BadGatewayError, ConflictError
from lib.infra.async_thread import EventLoopBridge, run_noninterruptible_async, run_sync_transaction
from lib.infra.content_digest import sha256_file
from lib.material.storage import (
    CONTENT_VERSION_ID,
    STORAGE,
    LocalLocator,
    LocalMaterialStorage,
    ObjectLocator,
    PersistedContent,
    normalize_media_extension,
    use_new_content_storage,
)
from lib.object_storage.client import IMAGE_CONTENT_TYPES, ObjectStorageClient, ObjectStorageError
from lib.object_storage.connection import config_from_connection
from lib.project.resource_paths import resource_extension

logger = logging.getLogger(__name__)

FORMAL_PREFIX = "arcreel-materials/"
MATERIAL_STORAGE_TARGET_SETTING = "material_storage_target"
NewContentTarget = Literal["local", "object_storage"]
INGEST_HOLDER_PREFIX = "ingest:"
TASK_HOLDER_PREFIX = "task:"
TRIAL_RUN_HOLDER_PREFIX = "trial_run:"
FREEZE_REF_PREFIX = "freeze:"
EXTERNAL_FETCH_HOLDER_PREFIXES: tuple[str, ...] = (
    INGEST_HOLDER_PREFIX,
    TASK_HOLDER_PREFIX,
    TRIAL_RUN_HOLDER_PREFIX,
)


type HolderKind = Literal["project", "deleted_project", "asset_library", "global_material", "task"]


@dataclass(frozen=True, slots=True)
class ObjectHolder:
    kind: HolderKind
    id: str

    def matches(self):
        return (FormalObjectRef.holder_kind == self.kind) & (FormalObjectRef.holder_id == self.id)


def project_holder(name: str) -> ObjectHolder:
    return ObjectHolder("project", name)


def deleted_project_holder(tombstone: str) -> ObjectHolder:
    return ObjectHolder("deleted_project", tombstone)


def asset_library_holder(asset_id: str) -> ObjectHolder:
    return ObjectHolder("asset_library", asset_id)


def global_material_holder(material_id: str) -> ObjectHolder:
    return ObjectHolder("global_material", material_id)


def task_holder(task_id: str) -> ObjectHolder:
    return ObjectHolder("task", task_id)


def _project_owner(name: str) -> ObjectHolder:
    return deleted_project_holder(name) if parse_deleted_project_name(name) else project_holder(name)


def relocation_key():
    """RemoteContentItem 的跨持有方显示键，不能用于写入引用。"""
    return case(
        (FormalObjectRef.holder_kind == "asset_library", "asset-library:" + FormalObjectRef.holder_id),
        (FormalObjectRef.holder_kind == "global_material", "global-material:" + FormalObjectRef.holder_id),
        else_=FormalObjectRef.holder_id,
    )


def is_external_fetch_holder(holder: str) -> bool:
    """判断引用方键是否属于外部取图持有方（素材入库、生成任务或端点试跑）。"""
    return holder.startswith(EXTERNAL_FETCH_HOLDER_PREFIXES)


def is_external_fetch_holder_expr(column: Any) -> Any:
    """SQLAlchemy 过滤表达式：命中 ``ingest:``、``task:`` 或 ``trial_run:`` 任一外部取图持有方。"""
    return or_(*(column.startswith(prefix) for prefix in EXTERNAL_FETCH_HOLDER_PREFIXES))


_RETRY_BASE = timedelta(minutes=5)
_RETRY_CAP = timedelta(hours=6)


class RemoteSaveFailedError(BadGatewayError):
    """对象存储没有确认保存，这次正式提交不发布新版本。"""

    def __init__(self, reason: str) -> None:
        super().__init__("material_remote_save_failed", reason=reason)


class ObjectStorageRequiredError(ConflictError):
    def __init__(self) -> None:
        super().__init__("material_storage_object_storage_missing")


class ObjectStorageRelocatingError(ConflictError):
    """当前对象存储连接正在收敛回本地，期间禁止发起新的远端写入与引用登记。"""

    def __init__(self) -> None:
        super().__init__("object_storage_relocating")


class ProjectRetiringError(ConflictError):
    """项目正在整体删除或被覆盖导入替换，这次提交不再把新图片保存为正式对象。"""

    def __init__(self) -> None:
        super().__init__("material_project_retiring")


_RETIRING_PROJECTS: dict[str, int] = {}
_RETIRING_GUARD = threading.Lock()


def _retiring_key(project_path: Path) -> str:
    return os.path.realpath(project_path)


def project_is_retiring(project_path: Path) -> bool:
    """``project_path`` 的项目此刻是否正在收尾。"""
    with _RETIRING_GUARD:
        return _RETIRING_PROJECTS.get(_retiring_key(project_path), 0) > 0


def formal_object_key(digest: str, suffix: str) -> str:
    """正式素材对象的 key：按内容摘要与规范化扩展名命名，不带项目或资源名。"""
    normalized_ext = normalize_media_extension(suffix)
    return f"{FORMAL_PREFIX}sha256/{digest[:2]}/{digest}{normalized_ext}"


def stores_extension_remotely(extension: str) -> bool:
    """该扩展名对应的媒体是否随全局设置保存到对象存储（仅图片格式）。"""
    try:
        return normalize_media_extension(extension) in IMAGE_CONTENT_TYPES
    except ValueError:
        return False


def stores_remotely(resource_type: str) -> bool:
    """该资源类型的新内容版本是否随全局设置保存到对象存储（只有图片）。"""
    try:
        return stores_extension_remotely(resource_extension(resource_type))
    except ValueError:
        return False


async def new_content_target(session: AsyncSession) -> NewContentTarget:
    value = await SystemSettingRepository(session).get(MATERIAL_STORAGE_TARGET_SETTING, "local")
    return "object_storage" if value == "object_storage" else "local"


async def set_new_content_target(session: AsyncSession, target: NewContentTarget) -> None:
    """改写新内容版本的保存位置（不提交）。只影响之后的正式提交，已有版本照旧按各自的定位读取。"""
    await SystemSettingRepository(session).set(MATERIAL_STORAGE_TARGET_SETTING, target)


def _default_session_factory() -> AsyncSessionFactory:
    from lib.db import async_session_factory

    return async_session_factory


def _retry_delay(attempts: int) -> timedelta:
    return min(_RETRY_BASE * (2 ** min(max(attempts - 1, 0), 16)), _RETRY_CAP)


_KEY_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}
_LIVE_ATTEMPTS: set[str] = set()
_LIVE_FREEZE_REFS: set[tuple[str, str]] = set()
_CONNECTION_LOCKS: dict[int, asyncio.Lock] = {}


def object_key_lock(key: str) -> asyncio.Lock:
    """同一对象的登记、复用与删除串行进行（仅支持单进程部署）。"""
    loop_key = (id(asyncio.get_running_loop()), key)
    lock = _KEY_LOCKS.get(loop_key)
    if lock is None:
        lock = _KEY_LOCKS[loop_key] = asyncio.Lock()
    return lock


def connection_change_lock() -> asyncio.Lock:
    """对象存储连接的变更与正式对象的登记共用的串行边界（仅支持单进程部署）。

    更换桶、Endpoint、区域与删除连接在锁内核对占用，处置待删除对象，再提交；
    正式提交登记对象时也持有它，并在锁内复核提交开始时取得的连接仍是当前连接；登记引用复活待删除对象时持有它，
    只复活仍在当前连接上的对象。锁序：连接锁在对象 key 锁之外。
    """
    loop_key = id(asyncio.get_running_loop())
    lock = _CONNECTION_LOCKS.get(loop_key)
    if lock is None:
        lock = _CONNECTION_LOCKS[loop_key] = asyncio.Lock()
    return lock


@dataclass(frozen=True)
class _ConnectionSnapshot:
    id: int
    kind: str
    region: str
    endpoint: str
    bucket: str
    client: ObjectStorageClient

    @classmethod
    def of(cls, connection: ObjectStorageConnection) -> _ConnectionSnapshot:
        return cls(
            id=connection.id,
            kind=connection.kind,
            region=connection.region,
            endpoint=connection.endpoint,
            bucket=connection.bucket,
            client=ObjectStorageClient(config_from_connection(connection)),
        )

    def is_current(self, connection: ObjectStorageConnection | None) -> bool:
        """``connection`` 仍是提交开始时取得的那条连接：没有换桶、Endpoint、区域或类型，也没有删除重建。"""
        return connection is not None and (
            connection.id,
            connection.kind,
            connection.region,
            connection.endpoint,
            connection.bucket,
        ) == (self.id, self.kind, self.region, self.endpoint, self.bucket)


def same_connection(row: FormalObject, connection: ObjectStorageConnection | None) -> bool:
    return (
        connection is not None
        and connection.id == row.connection_id
        and connection.endpoint == row.endpoint
        and connection.bucket == row.bucket
    )


class ObjectContentStorage:
    """把一次正式提交里新写入的图片内容版本保存到对象存储。

    :meth:`persist` 在版本管理器的工作线程里调用，:meth:`store` 由不经版本管理器写记录的调用方（归档导入）直接调用；
    两者经 :class:`EventLoopBridge` 在事件循环上登记对象与引用，在当前线程里同步上传。:meth:`settle` 在提交结束后
    （无论成败）于事件循环上调用一次。
    """

    def __init__(
        self,
        *,
        holder: ObjectHolder,
        connection: _ConnectionSnapshot,
        session_factory: AsyncSessionFactory,
        bridge: EventLoopBridge,
    ) -> None:
        self.holder = holder
        self.connection = connection
        self.session_factory = session_factory
        self.bridge = bridge
        self.attempt_id = uuid.uuid4().hex
        self._project_paths: set[Path] = set()
        _LIVE_ATTEMPTS.add(self.attempt_id)

    def persist(self, project_path: Path, resource_type: str, source: Path, slot: LocalLocator) -> PersistedContent:
        if stores_remotely(resource_type) and project_is_retiring(project_path):
            raise ProjectRetiringError()
        local = LocalMaterialStorage(project_path)
        digest = local.persist(source, slot)
        if not stores_remotely(resource_type):
            return PersistedContent(digest)
        self.track(project_path)
        return PersistedContent(digest, self.store(Path(project_path) / slot.path, digest))

    def persist_unversioned(
        self,
        project_path: Path,
        source: Path,
        target_rel: str,
        *,
        extension: str | None = None,
    ) -> PersistedContent:
        normalized_ext = normalize_media_extension(extension or PurePosixPath(target_rel).suffix)
        if stores_extension_remotely(normalized_ext) and project_is_retiring(project_path):
            raise ProjectRetiringError()
        digest = sha256_file(source)
        if not stores_extension_remotely(normalized_ext):
            return PersistedContent(digest)
        self.track(project_path)
        return PersistedContent(digest, self.store(source, digest, extension=normalized_ext))

    def track(self, project_path: Path) -> None:
        """结算时按 ``project_path`` 的版本历史与媒体存储定位表判断这次提交的对象是否被引用；路径届时不存在时跳过。"""
        self._project_paths.add(Path(project_path))

    def store(self, work_file: Path, digest: str, *, extension: str | None = None) -> ObjectLocator:
        """把本地已有、摘要为 ``digest`` 的图片保存为正式对象，确认后返回持久定位。

        不登记项目：调用方写好引用它的版本记录或媒体定位记录后，经 :meth:`track` 指明结算读取的项目。
        归档导入用它把暂存目录里的图片保存到目标实例，再安装到项目目录。
        """
        data = work_file.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise RemoteSaveFailedError("content_changed")
        normalized_ext = normalize_media_extension(extension or work_file.suffix)
        key = formal_object_key(digest, normalized_ext)
        needs_upload = self.bridge.run(self._begin(key, digest, len(data)))
        client = self.connection.client
        try:
            if not needs_upload and not _present(client, key, len(data)):
                needs_upload = True
            if needs_upload:
                client.put_bytes_sync(key, data, content_type=IMAGE_CONTENT_TYPES.get(normalized_ext))
                if not _present(client, key, len(data)):
                    raise RemoteSaveFailedError("not_confirmed")
        except ObjectStorageError as exc:
            raise RemoteSaveFailedError(exc.kind) from exc
        if needs_upload:
            self.bridge.run(self._confirm(key))
        return ObjectLocator(self.connection.id, self.connection.bucket, key)

    async def _begin(self, key: str, digest: str, size: int) -> bool:
        """登记对象与本次提交的占用，返回是否需要上传。对象已确认保存时复用，不再上传。

        在连接锁内复核提交开始时取得的连接仍是当前连接，过时的提交在上传前失败；登记之后连接上就有了
        正式对象，连接变更会被拒绝。
        """
        async with connection_change_lock(), object_key_lock(key), self.session_factory() as session:
            current = await ObjectStorageConnectionRepository(session).get()
            if not self.connection.is_current(current):
                raise RemoteSaveFailedError("connection_changed")
            if current is not None and current.relocating:
                raise ObjectStorageRelocatingError()
            row = await _object_row(session, self.connection.id, self.connection.bucket, key)
            needs_upload = row is None or row.state != "stored"
            if row is None:
                row = FormalObject(
                    connection_id=self.connection.id,
                    endpoint=self.connection.endpoint,
                    bucket=self.connection.bucket,
                    object_key=key,
                    content_digest=digest,
                    size=size,
                    state="uploading",
                    created_attempt=self.attempt_id,
                    delete_attempts=0,
                )
                session.add(row)
                await session.flush()
            elif needs_upload:
                row.state = "uploading"
                row.endpoint = self.connection.endpoint
                row.delete_attempts = 0
                row.created_attempt = self.attempt_id
                row.next_attempt_at = None
                row.last_error = None
                row.deleted_at = None
            session.add(
                FormalObjectRef(
                    object_id=row.id,
                    holder_kind=self.holder.kind,
                    holder_id=self.holder.id,
                    attempt_id=self.attempt_id,
                    state="pending",
                )
            )
            await session.commit()
            return needs_upload

    async def _confirm(self, key: str) -> None:
        """上传已经确认落在桶里：对象记为已保存。

        确认的是对象本身，不限于记录里的负责提交：同一内容的另一次提交可能在本次上传期间接手了失败补偿，它之后上传
        失败时，已确认的对象仍按已保存处理，可以入库取图，失去引用后照常回收。
        """
        async with self.session_factory() as session:
            row = await _object_row(session, self.connection.id, self.connection.bucket, key)
            if row is not None and row.state == "uploading":
                row.state = "stored"
                await session.commit()

    async def finish(self) -> None:
        """提交结束时结算一次；结算失败只记日志，由下次启动补做，不掩盖提交本身的结果。"""
        try:
            await run_noninterruptible_async(self.settle())
        except Exception:
            logger.warning("正式提交结算失败，下次启动时补做 attempt=%s", self.attempt_id, exc_info=True)
        finally:
            _LIVE_ATTEMPTS.discard(self.attempt_id)

    async def settle(self) -> None:
        """按项目此刻的状态结算本次提交：版本历史与回收站用到的对象转为项目持有的引用，其余占用撤下，再补偿删除。"""
        await _settle_attempt(self.session_factory, self.attempt_id, self._project_paths, connection=self.connection)


def _present(client: ObjectStorageClient, key: str, size: int) -> bool:
    try:
        return client.head_sync(key).size == size
    except ObjectStorageError as exc:
        if exc.kind == "not_found":
            return False
        raise


def iter_version_records(data: object) -> Iterable[tuple[str, str, dict[str, Any]]]:
    """遍历 versions.json 内容里的每条版本记录。"""
    if not isinstance(data, dict):
        return
    for resource_type, bucket in data.items():
        if not isinstance(bucket, dict):
            continue
        for resource_id, history in bucket.items():
            records = history.get("versions") if isinstance(history, dict) else None
            for record in records if isinstance(records, list) else ():
                if isinstance(record, dict):
                    yield resource_type, resource_id, record


async def _object_row(session: AsyncSession, connection_id: int, bucket: str, key: str) -> FormalObject | None:
    stmt = select(FormalObject).where(
        FormalObject.connection_id == connection_id, FormalObject.bucket == bucket, FormalObject.object_key == key
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def _ref_count(session: AsyncSession, object_id: int) -> int:
    stmt = select(func.count()).select_from(FormalObjectRef).where(FormalObjectRef.object_id == object_id)
    return int((await session.execute(stmt)).scalar_one())


async def _settle_attempt(
    session_factory: AsyncSessionFactory,
    attempt_id: str,
    project_paths: Iterable[Path],
    *,
    connection: _ConnectionSnapshot | None,
) -> None:
    """结算一次正式提交：在 ``project_paths`` 的项目锁与版本锁内读取版本历史与回收站，并在锁内把占用改成项目
        持有的引用；读结构与改写引用之间不会插入删除进回收站之类的迁移。之后本次用到或新建的对象已无引用时回收：未确认
    保存的是失败补偿，已保存的按统一回收规则处理，与对象由哪次提交新建无关。

        目录已不在（项目已删除或被替换）的路径跳过。回收站记录读不出时抛错，占用原样保留，下次启动补做。
    """
    paths = sorted({Path(path) for path in project_paths})
    bridge = EventLoopBridge.capture()

    def _locked() -> list[int]:
        with ExitStack() as stack:
            uses: _Uses = {}
            for project_path in paths:
                data = _enter_project(stack, project_path)
                if data is None:
                    continue
                _add_active_rows(uses, data)
                _add_media_locator_uses(project_path, uses)
                _trash_uses(project_path, uses)
            return bridge.run(_resolve_pending(session_factory, attempt_id, uses))

    candidates = await run_sync_transaction(_locked)
    await _collect_unreferenced(
        session_factory, candidates, frozenset({"uploading", "stored"}), connection.client if connection else None
    )


def _enter_project(stack: ExitStack, project_path: Path):
    """在 ``stack`` 里取项目锁与版本锁并返回版本历史；目录不在或项目已在任务执行期间删除时返回 ``None``。"""
    from lib.artifacts.formal_write import project_metadata_lock
    from lib.artifacts.version_manager import VersionManager
    from lib.project.task_project_claim import ProjectDeletedDuringTaskError

    if not project_path.is_dir():
        return None
    try:
        stack.enter_context(project_metadata_lock(project_path))
    except FileNotFoundError, ProjectDeletedDuringTaskError:
        return None
    return stack.enter_context(VersionManager(project_path).locked_rows(remote_only=True))


async def _resolve_pending(session_factory: AsyncSessionFactory, attempt_id: str, uses: _Uses) -> list[int]:
    """把本次提交的占用改成 ``uses`` 里对应的持有引用（记在占用的引用方名下），撤下占用；返回需要补偿复核的对象 ID。"""
    async with session_factory() as session:
        pending = list(
            (await session.execute(select(FormalObjectRef).where(FormalObjectRef.attempt_id == attempt_id))).scalars()
        )
        object_ids = {ref.object_id for ref in pending}
        objects = {
            row.id: row
            for row in (
                await session.execute(
                    select(FormalObject).where(
                        (FormalObject.id.in_(object_ids)) | (FormalObject.created_attempt == attempt_id)
                    )
                )
            ).scalars()
        }
        for ref in pending:
            row = objects.get(ref.object_id)
            held = uses.get((row.connection_id, row.bucket, row.object_key), set()) if row else set()
            for content_version_id, state in held:
                await _ensure_ref(
                    session,
                    ref.object_id,
                    ObjectHolder(cast(HolderKind, ref.holder_kind), ref.holder_id),
                    content_version_id,
                    state,
                )
            await session.delete(ref)
        await session.commit()
        return list(objects)


async def _ensure_ref(
    session: AsyncSession, object_id: int, holder: ObjectHolder, content_version_id: str, state: str = "active"
) -> None:
    stmt = select(FormalObjectRef.id).where(
        FormalObjectRef.object_id == object_id,
        holder.matches(),
        FormalObjectRef.content_version_id == content_version_id,
        FormalObjectRef.state == state,
    )
    if (await session.execute(stmt)).first() is None:
        session.add(
            FormalObjectRef(
                object_id=object_id,
                holder_kind=holder.kind,
                holder_id=holder.id,
                content_version_id=content_version_id,
                state=state,
            )
        )
        await session.flush()


async def _collect_unreferenced(
    session_factory: AsyncSessionFactory,
    object_ids: Iterable[int],
    states: frozenset[str],
    client: ObjectStorageClient | None,
) -> int:
    """统一回收规则的唯一实现：``object_ids`` 中处于 ``states``、已没有任何引用的对象转为待删除并立即尝试删除，
    返回删除的数量。仍有任何引用（含进行中提交的占用）的对象保留。"""
    deleted = 0
    for object_id in sorted(set(object_ids)):
        async with session_factory() as session:
            row = await session.get(FormalObject, object_id)
            if row is None:
                continue
            key = row.object_key
        async with connection_change_lock(), object_key_lock(key), session_factory() as session:
            row = await session.get(FormalObject, object_id)
            if row is None or row.state not in states or await _ref_count(session, object_id):
                continue
            row.state = "orphaned"
            row.next_attempt_at = utc_now()
            await session.commit()
            current = await ObjectStorageConnectionRepository(session).get()
            deleted += await _delete_orphan(session, row, current, client)
            await session.commit()
    return deleted


async def _delete_orphan(
    session: AsyncSession,
    row: FormalObject,
    current: ObjectStorageConnection | None,
    client: ObjectStorageClient | None,
    *,
    now: datetime | None = None,
) -> bool:
    """删除一个待删除对象；调用方持有该对象的 key 锁并负责提交。返回是否已删除。

    记录的连接、Endpoint 或桶与当前连接不符时无法履行删除：清除记录，不向当前桶按同名 key 删除。
    """
    now = now or utc_now()
    if not same_connection(row, current):
        await session.delete(row)
        return False
    if current is not None and current.relocating and current.relocate_delete_remote is False:
        return False
    row.delete_attempts += 1
    if client is None:
        assert current is not None
        client = ObjectStorageClient(config_from_connection(current))
    try:
        await client.delete(row.object_key)
    except ObjectStorageError as exc:
        if exc.kind != "not_found":
            row.last_error = f"{exc.kind}:{exc.code}"[:128]
            row.next_attempt_at = now + _retry_delay(row.delete_attempts)
            logger.info("正式素材对象删除失败，稍后重试 object=%s reason=%s", row.id, row.last_error)
            return False
    row.state = "deleted"
    row.deleted_at = now
    row.next_attempt_at = None
    row.last_error = None
    return True


async def sweep_formal_objects(
    session_factory: AsyncSessionFactory | None = None, *, now: datetime | None = None
) -> int:
    """重试删除到期的待删除对象，返回本轮删除的数量。删除前再次确认没有任何引用，有引用时恢复为已保存。"""
    session_factory = session_factory or _default_session_factory()
    now = now or utc_now()
    async with session_factory() as session:
        stmt = select(FormalObject.id, FormalObject.object_key, FormalObject.next_attempt_at).where(
            FormalObject.state == "orphaned"
        )
        candidates = [
            (object_id, key)
            for object_id, key, next_at in (await session.execute(stmt)).all()
            if next_at is None or _aware(next_at) <= now
        ]
    deleted = 0
    for object_id, key in candidates:
        async with connection_change_lock(), object_key_lock(key), session_factory() as session:
            row = await session.get(FormalObject, object_id)
            if row is None or row.state != "orphaned":
                continue
            current = await ObjectStorageConnectionRepository(session).get()
            if not await _ref_count(session, object_id):
                deleted += await _delete_orphan(session, row, current, None, now=now)
            elif same_connection(row, current):
                row.state = "stored"
                row.next_attempt_at = None
            await session.commit()
    return deleted


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def recover_formal_commits(
    session_factory: AsyncSessionFactory | None = None,
    *,
    project_path_of: Callable[[str], Path] | None = None,
    running: Collection[str] | None = None,
) -> int:
    """启动时结算上一个进程未结算的正式提交，返回结算的提交数。只在应用启动时调用（单进程部署）。

    补做在后台进行，应用这时已经接受请求：``running``（缺省为本进程进行中的提交）不是中断的提交，跳过，
    由它们自己结束时结算。
    """
    session_factory = session_factory or _default_session_factory()
    project_path_of = project_path_of or _default_project_path
    async with session_factory() as session:
        rows = (
            await session.execute(
                select(
                    FormalObjectRef.attempt_id,
                    case((FormalObjectRef.holder_kind == "project", FormalObjectRef.holder_id)),
                )
                .where(FormalObjectRef.state == "pending", FormalObjectRef.attempt_id.is_not(None))
                .distinct()
            )
        ).all()
        stale_uploads = (
            await session.execute(
                select(FormalObject.created_attempt).where(
                    FormalObject.state == "uploading", FormalObject.created_attempt.is_not(None)
                )
            )
        ).scalars()
        attempts: dict[str, str | None] = {str(attempt_id): project for attempt_id, project in rows}
        for attempt_id in stale_uploads:
            if attempt_id is not None:
                attempts.setdefault(attempt_id, None)
        for attempt_id in set(_LIVE_ATTEMPTS if running is None else running):
            attempts.pop(attempt_id, None)
    for attempt_id, project_name in attempts.items():
        paths = await asyncio.to_thread(_project_paths_of, project_path_of, project_name) if project_name else []
        await _settle_attempt(session_factory, attempt_id, paths, connection=None)
    await recover_stale_freeze_references(session_factory)
    return len(attempts)


def _project_paths_of(project_path_of: Callable[[str], Path], project_name: str) -> list[Path]:
    """引用方是项目时它的目录；不是项目（带冒号的键）或项目已不在时为空。"""
    try:
        return [project_path_of(project_name)]
    except FileNotFoundError, ValueError:
        return []


def _default_project_path(project_name: str) -> Path:
    from lib.project.project_manager import get_project_manager

    return get_project_manager().get_project_path(project_name)


REF_PENDING = "pending"
REF_ACTIVE = "active"
REF_TRASHED = "trashed"
_HELD_STATES = frozenset({REF_ACTIVE, REF_TRASHED})

_VERSIONS_FILE = "versions/versions.json"
type _Uses = dict[tuple[int, str, str], set[tuple[str, str]]]


def _add_active_rows(uses: _Uses, rows) -> None:
    for _kind, _name, _current, record in rows:
        _add_use(uses, record, REF_ACTIVE)


def _add_media_locator_uses(project_path: Path, uses: _Uses) -> None:
    from lib.artifacts.sqlite_history import SQLiteHistory
    from lib.material.materials import read_index

    # The journal normally writes both records together. Retain the object even if a
    # damaged local locator table has lost a row that is still owned by the index.
    for item in read_index(project_path):
        if item.storage:
            _add_use(uses, item.locator().to_record(), REF_ACTIVE)
    store = SQLiteHistory(project_path)
    if not store.is_enabled():
        return
    for locator in store.list_media_locators(remote_only=True):
        if locator.stored is not None:
            uses.setdefault((locator.stored.connection_id, locator.stored.bucket, locator.stored.key), set()).add(
                (locator.content_id, REF_ACTIVE)
            )


def _add_uses(uses: _Uses, data: object, state: str) -> None:
    for _resource_type, _resource_id, record in iter_version_records(data):
        _add_use(uses, record, state)


def _add_use(uses: _Uses, record: object, state: str) -> None:
    if not isinstance(record, dict):
        return
    locator = ObjectLocator.from_record(record.get(STORAGE))
    content_version_id = record.get(CONTENT_VERSION_ID)
    if locator is not None and isinstance(content_version_id, str):
        uses.setdefault((locator.connection_id, locator.bucket, locator.key), set()).add((content_version_id, state))


def _trash_uses(project_path: Path, uses: _Uses) -> None:
    """项目回收站里仍可恢复的远端内容版本：删除的历史版本，以及结构删除记录快照里的版本历史。

    结构快照收的是删除前整份版本历史，其中也有删除后仍留在项目里的版本；多算只会让对象多保留到记录清除，
    不会少算。快照读不出时抛错，调用方放弃这次重算，不据此撤下引用。
    """
    from lib.material.storage import MediaLocator
    from lib.project import project_trash

    for record in project_trash.list_records(project_path):
        if record.object.get("kind") == "project_material":
            _add_use(uses, record.object.get("material"), REF_TRASHED)
        for raw_locator in record.media_locators:
            media_locator = MediaLocator.from_record(raw_locator)
            if media_locator is not None and media_locator.stored is not None:
                uses.setdefault(
                    (media_locator.stored.connection_id, media_locator.stored.bucket, media_locator.stored.key),
                    set(),
                ).add((media_locator.content_id, REF_TRASHED))
        if record.object.get("kind") == project_trash.SCRIPT_OVERWRITE_KIND and _VERSIONS_FILE in record.files:
            with project_trash.open_record_file(project_path, record.id, _VERSIONS_FILE)[0] as handle:
                _add_uses(uses, json.load(handle), REF_TRASHED)
        if record.download_only:
            continue
        if record.object.get("kind") == "version":
            _add_use(uses, record.object.get("metadata"), REF_TRASHED)
        if record.has_snapshot:
            snapshot = (
                project_trash.trash_dir(project_path) / record.id / project_trash.SNAPSHOT_DIRNAME / _VERSIONS_FILE
            )
            if snapshot.is_file():
                _add_uses(uses, json.loads(snapshot.read_text(encoding="utf-8")), REF_TRASHED)


async def _replace_holder_uses(
    session_factory: AsyncSessionFactory,
    holder: ObjectHolder,
    uses: _Uses,
    states: frozenset[str],
    *,
    purge_retired_project: bool = False,
) -> set[int]:
    """把引用方 ``holder`` 在 ``states`` 里的引用改成恰好是 ``uses``，返回被撤下引用的对象 ID。不删除对象。

    ``uses`` 里没有登记的对象（例如另一个实例保存的）不建引用。
    """
    async with session_factory() as session:
        rows = (
            await session.execute(
                select(FormalObject.id, FormalObject.connection_id, FormalObject.bucket, FormalObject.object_key)
            )
        ).all()
        objects = {(cid, bucket, key): object_id for object_id, cid, bucket, key in rows}
        wanted = {
            (objects[locator], content_version_id, state)
            for locator, items in uses.items()
            if locator in objects
            for content_version_id, state in items
            if state in states
        }
        existing = list(
            (
                await session.execute(
                    select(FormalObjectRef).where(holder.matches(), FormalObjectRef.state.in_(states))
                )
            ).scalars()
        )
        have: set[tuple[int, str | None, str]] = set()
        released: set[int] = set()
        for ref in existing:
            identity = (ref.object_id, ref.content_version_id, ref.state)
            if identity in wanted and identity not in have:
                have.add(identity)
            else:
                released.add(ref.object_id)
                await session.delete(ref)
        for object_id, content_version_id, state in wanted - have:
            session.add(
                FormalObjectRef(
                    object_id=object_id,
                    holder_kind=holder.kind,
                    holder_id=holder.id,
                    content_version_id=content_version_id,
                    state=state,
                )
            )
        if purge_retired_project:
            await purge_retired_project_records(session, holder.id)
        await session.commit()
        return released


async def reconcile_project_references(
    project_name: str,
    project_path: Path,
    session_factory: AsyncSessionFactory | None = None,
) -> set[int]:
    """按项目此刻的版本历史与项目回收站重算它持有的引用，返回被撤下引用的对象 ID。不删除对象。

    版本历史里的远端内容版本记为 ``active``，回收站里仍可恢复的记为 ``trashed``。读取与改写引用都在项目锁与
    版本锁内进行，与删除、恢复、正式提交互不交错：不会在内容版本从版本历史搬进回收站的途中撤下它的引用。
    项目目录不在时抛错，不撤下任何引用。失去全部引用的对象经 :func:`collect_unreferenced_objects` 回收，
    或直接调用 :func:`reconcile_and_collect`。
    """
    from lib.artifacts.formal_write import project_metadata_lock
    from lib.artifacts.version_manager import VersionManager
    from lib.project.project_migration_failure import assert_project_dir_schema_compatible

    session_factory = session_factory or _default_session_factory()
    bridge = EventLoopBridge.capture()
    project_path = Path(project_path)

    def _locked() -> set[int]:
        if not (project_path / "project.json").is_file():
            raise FileNotFoundError(project_path)
        assert_project_dir_schema_compatible(project_path, project_name=project_name)
        with project_metadata_lock(project_path), VersionManager(project_path).locked_rows(remote_only=True) as data:
            uses: _Uses = {}
            _add_active_rows(uses, data)
            _add_media_locator_uses(project_path, uses)
            _trash_uses(project_path, uses)
            return bridge.run(_replace_holder_uses(session_factory, _project_owner(project_name), uses, _HELD_STATES))

    return await run_sync_transaction(_locked)


@asynccontextmanager
async def retiring_project_references(
    session: AsyncSession, project_name: str, project_path: Path
) -> AsyncGenerator[None]:
    """项目整体删除或被覆盖导入替换的收尾期间：进入时在收尾事务 ``session`` 里补齐项目此刻实际持有的引用（不提交），
    整段期间这个目录上的新远端保存在上传前失败（:class:`ProjectRetiringError`），退出时解除。

    先登记收尾、再在项目锁与版本锁内读取版本历史与回收站：读取之前发布的版本都在读到的状态里，之后的发布
    都会失败，补登的引用因此覆盖墓碑里的全部远端版本。按项目名补登缺少的 ``active`` / ``trashed`` 引用，不撤下
    任何引用；调用方随后在同一事务里把这些引用改挂墓碑名。已发布、尚未结算的提交只有占用，占用留在项目名下给
    之后的提交结算（覆盖导入新图片的占用由此记到新项目名下），旧项目用到的对象由补登的引用随墓碑保留。
    目录不在时不补登；回收站记录读不出时只按版本历史补登，不阻止收尾。
    """
    bridge = EventLoopBridge.capture()
    project_path = Path(project_path)
    key = _retiring_key(project_path)

    def _locked() -> None:
        with ExitStack() as stack:
            data = _enter_project(stack, project_path)
            if data is None:
                return
            uses: _Uses = {}
            _add_active_rows(uses, data)
            _add_media_locator_uses(project_path, uses)
            try:
                _trash_uses(project_path, uses)
            except Exception:
                logger.warning(
                    "收尾项目时读不出回收站记录，只按版本历史补登引用 project=%s", project_name, exc_info=True
                )
            bridge.run(_add_holder_uses(session, project_holder(project_name), uses))

    with _RETIRING_GUARD:
        _RETIRING_PROJECTS[key] = _RETIRING_PROJECTS.get(key, 0) + 1
    try:
        await run_sync_transaction(_locked)
        yield
    finally:
        with _RETIRING_GUARD:
            remaining = _RETIRING_PROJECTS.get(key, 0) - 1
            if remaining > 0:
                _RETIRING_PROJECTS[key] = remaining
            else:
                _RETIRING_PROJECTS.pop(key, None)


async def _add_holder_uses(session: AsyncSession, holder: ObjectHolder, uses: _Uses) -> None:
    if not uses:
        return
    rows = (
        await session.execute(
            select(FormalObject.id, FormalObject.connection_id, FormalObject.bucket, FormalObject.object_key).where(
                FormalObject.object_key.in_({key for _cid, _bucket, key in uses})
            )
        )
    ).all()
    for object_id, connection_id, bucket, key in rows:
        for content_version_id, state in uses.get((connection_id, bucket, key), ()):
            await _ensure_ref(session, object_id, holder, content_version_id, state)


async def collect_unreferenced_objects(
    object_ids: Iterable[int], session_factory: AsyncSessionFactory | None = None
) -> int:
    """统一回收规则：``object_ids`` 中已没有任何引用的已保存对象转为待删除并立即尝试删除，返回删除的数量。

    仍有任何引用（含进行中提交的占用）的对象保留；删除失败记下原因，由 :func:`sweep_formal_objects` 退避重试；
    上传未确认的对象归它的正式提交补偿，这里不碰。
    """
    session_factory = session_factory or _default_session_factory()
    return await _collect_unreferenced(session_factory, object_ids, frozenset({"stored"}), None)


async def reconcile_and_collect(
    project_name: str,
    project_path: Path,
    session_factory: AsyncSessionFactory | None = None,
) -> int:
    """重算项目持有的引用（:func:`reconcile_project_references`），再回收因此失去全部引用的对象；返回删除的数量。

    项目回收站彻底删除、清空或过期清理之后调用。
    """
    released = await reconcile_project_references(project_name, project_path, session_factory)
    return await collect_unreferenced_objects(released, session_factory)


async def add_reference(
    locator: ObjectLocator,
    holder: ObjectHolder,
    content_version_id: str,
    session_factory: AsyncSessionFactory | None = None,
) -> bool:
    """为引用方 ``holder`` 的内容版本登记它使用 ``locator`` 指向的对象，返回对象是否已登记且未删除。

    供跨项目复用同一对象的操作在写入目标版本记录前调用：对象有了引用才不会被补偿删除或回收。
    """
    session_factory = session_factory or _default_session_factory()
    async with connection_change_lock(), object_key_lock(locator.key), session_factory() as session:
        row = await _object_row(session, locator.connection_id, locator.bucket, locator.key)
        if row is None or row.state not in {"stored", "orphaned"}:
            return False
        current = await ObjectStorageConnectionRepository(session).get()
        if not same_connection(row, current):
            return False
        if current is not None and current.relocating:
            raise ObjectStorageRelocatingError()
        row.state = "stored"
        row.next_attempt_at = None
        await _ensure_ref(session, row.id, holder, content_version_id)
        await session.commit()
        return True


async def remove_reference(
    locator: ObjectLocator,
    holder: ObjectHolder,
    content_version_id: str,
    session_factory: AsyncSessionFactory | None = None,
) -> int:
    """撤下引用方 ``holder`` 的内容版本对 ``locator`` 的 ``active`` 引用，并回收因此失去全部引用的对象；返回删除的数量。"""
    session_factory = session_factory or _default_session_factory()
    async with session_factory() as session:
        row = await _object_row(session, locator.connection_id, locator.bucket, locator.key)
        if row is None:
            return 0
        refs = (
            await session.execute(
                select(FormalObjectRef).where(
                    FormalObjectRef.object_id == row.id,
                    holder.matches(),
                    FormalObjectRef.content_version_id == content_version_id,
                    FormalObjectRef.state == REF_ACTIVE,
                )
            )
        ).scalars()
        for ref in refs:
            await session.delete(ref)
        await session.commit()
        object_id = row.id
    return await collect_unreferenced_objects([object_id], session_factory)


@dataclass(frozen=True, slots=True)
class AcquiredFreezeRef:
    """一次任务执行冻结登记的短期正式对象保护引用。"""

    locator: ObjectLocator
    holder_key: str
    ref_id: str
    size_bytes: int


async def acquire_freeze_reference(
    locator: ObjectLocator,
    holder_key: str,
    *,
    session_factory: AsyncSessionFactory | None = None,
) -> AcquiredFreezeRef | Literal["connection_unavailable", "object_missing"]:
    """为任务执行冻结登记短期正式对象保护引用（``task:`` 持有方 + ``freeze:`` 前缀）。

    保护引用阻止回收删除对象，但不阻止连接收敛或删除（与 ``ExternalImageLease`` 同属 ``task:`` 持有方）；
    连接处于收敛态时抛出 :class:`ObjectStorageRelocatingError`。
    """
    if not holder_key.startswith(TASK_HOLDER_PREFIX):
        raise ValueError(f"freeze protection holder must start with {TASK_HOLDER_PREFIX!r}: {holder_key!r}")
    session_factory = session_factory or _default_session_factory()
    ref_id = f"{FREEZE_REF_PREFIX}{uuid.uuid4().hex}"
    live_key = (holder_key, ref_id)
    _LIVE_FREEZE_REFS.add(live_key)
    try:
        async with connection_change_lock(), object_key_lock(locator.key), session_factory() as session:
            current = await ObjectStorageConnectionRepository(session).get()
            if current is None or current.id != locator.connection_id or current.bucket != locator.bucket:
                _LIVE_FREEZE_REFS.discard(live_key)
                return "connection_unavailable"
            if current.relocating:
                _LIVE_FREEZE_REFS.discard(live_key)
                raise ObjectStorageRelocatingError()
            row = await _object_row(session, locator.connection_id, locator.bucket, locator.key)
            if row is None or row.state not in {"stored", "orphaned"} or not same_connection(row, current):
                _LIVE_FREEZE_REFS.discard(live_key)
                return "object_missing"
            row.state = "stored"
            row.next_attempt_at = None
            await _ensure_ref(
                session, row.id, task_holder(holder_key.removeprefix(TASK_HOLDER_PREFIX)), ref_id, REF_ACTIVE
            )
            size_bytes = int(row.size)
            await session.commit()
            return AcquiredFreezeRef(locator=locator, holder_key=holder_key, ref_id=ref_id, size_bytes=size_bytes)
    except BaseException:
        _LIVE_FREEZE_REFS.discard(live_key)
        raise


async def release_freeze_reference(
    ref: AcquiredFreezeRef,
    *,
    session_factory: AsyncSessionFactory | None = None,
) -> int:
    """释放单条任务执行冻结保护引用，并回收因此失去全部引用的正式对象。"""
    try:
        return await run_noninterruptible_async(
            remove_reference(
                ref.locator,
                task_holder(ref.holder_key.removeprefix(TASK_HOLDER_PREFIX)),
                ref.ref_id,
                session_factory=session_factory,
            )
        )
    finally:
        _LIVE_FREEZE_REFS.discard((ref.holder_key, ref.ref_id))


def has_live_freeze_references(holder_key: str) -> bool:
    """判断本进程是否仍登记了 ``holder_key`` 名下的活动执行冻结保护引用。"""
    return any(holder == holder_key for holder, _ in _LIVE_FREEZE_REFS)


async def release_task_freeze_references(
    holder_key: str,
    *,
    session_factory: AsyncSessionFactory | None = None,
) -> int:
    """释放 ``holder_key`` 名下全部执行冻结保护引用（``freeze:`` 前缀），保留已签发的外部取图租约引用。"""
    if not holder_key.startswith(TASK_HOLDER_PREFIX):
        raise ValueError(f"freeze protection holder must start with {TASK_HOLDER_PREFIX!r}: {holder_key!r}")
    try:
        session_factory = session_factory or _default_session_factory()
        released_objects: set[int] = set()
        async with session_factory() as session:
            refs = list(
                (
                    await session.execute(
                        select(FormalObjectRef).where(
                            task_holder(holder_key.removeprefix(TASK_HOLDER_PREFIX)).matches(),
                            FormalObjectRef.state == REF_ACTIVE,
                            FormalObjectRef.content_version_id.startswith(FREEZE_REF_PREFIX),
                        )
                    )
                ).scalars()
            )
            for ref in refs:
                released_objects.add(ref.object_id)
                await session.delete(ref)
            if refs:
                await session.commit()
    finally:
        for key in [entry for entry in _LIVE_FREEZE_REFS if entry[0] == holder_key]:
            _LIVE_FREEZE_REFS.discard(key)
    if not released_objects:
        return 0
    return await collect_unreferenced_objects(released_objects, session_factory)


async def recover_stale_freeze_references(
    session_factory: AsyncSessionFactory | None = None,
    *,
    active: Collection[tuple[str, str]] | None = None,
) -> int:
    """回收不属于当前存活进程的遗留执行冻结保护引用（单进程部署，与 ``recover_formal_commits`` 同口径）。"""
    session_factory = session_factory or _default_session_factory()
    released_objects: set[int] = set()
    async with session_factory() as session:
        refs = list(
            (
                await session.execute(
                    select(FormalObjectRef).where(
                        FormalObjectRef.holder_kind == "task",
                        FormalObjectRef.state == REF_ACTIVE,
                        FormalObjectRef.content_version_id.startswith(FREEZE_REF_PREFIX),
                    )
                )
            ).scalars()
        )
        changed = False
        live = _LIVE_FREEZE_REFS if active is None else active
        for ref in refs:
            if (
                ref.content_version_id is not None
                and (TASK_HOLDER_PREFIX + ref.holder_id, ref.content_version_id) in live
            ):
                continue
            released_objects.add(ref.object_id)
            await session.delete(ref)
            changed = True
        if changed:
            await session.commit()
    if not released_objects:
        return 0
    return await collect_unreferenced_objects(released_objects, session_factory)


async def release_holder(holder: ObjectHolder, session_factory: AsyncSessionFactory | None = None) -> int:
    """引用方 ``holder`` 不复存在（如已删除项目被彻底删除）：撤下它的全部引用并回收失去全部引用的对象；返回删除的数量。

    进行中提交的占用不撤，由该提交结算。
    """
    session_factory = session_factory or _default_session_factory()
    released = await _replace_holder_uses(
        session_factory, holder, {}, _HELD_STATES, purge_retired_project=holder.kind == "deleted_project"
    )
    return await collect_unreferenced_objects(released, session_factory)


_TOMBSTONE_GRACE = timedelta(days=1)


async def reconcile_global_references(session_factory: AsyncSessionFactory) -> set[int]:
    """按条目重读全局引用。未结算的上传由正式提交负责，不在这里撤下。"""
    from lib.db.models.asset import Asset, AssetDerivative
    from lib.db.models.material import GlobalMaterial
    from lib.material.global_library import GlobalImage, library_entry_lock

    # 先批量比较，只对不一致的条目在写锁内重读，避免为每个正常条目遍历全部正式对象。
    expected: dict[ObjectHolder, set[tuple[int, str, str]]] = {}
    actual: dict[ObjectHolder, list[tuple[int, str | None, str]]] = {}
    async with session_factory() as session:
        refs = await session.scalars(
            select(FormalObjectRef).where(
                FormalObjectRef.holder_kind.in_(("asset_library", "global_material")),
                FormalObjectRef.state.in_(_HELD_STATES),
            )
        )
        for ref in refs:
            holder = ObjectHolder(cast(HolderKind, ref.holder_kind), ref.holder_id)
            actual.setdefault(holder, []).append((ref.object_id, ref.content_version_id, ref.state))
        objects = {
            (cid, bucket, key): oid
            for oid, cid, bucket, key in await session.execute(
                select(FormalObject.id, FormalObject.connection_id, FormalObject.bucket, FormalObject.object_key)
            )
        }
        for factory, owner, cv, storage in (
            (asset_library_holder, Asset.id, Asset.image_content_id, Asset.image_storage),
            (
                asset_library_holder,
                AssetDerivative.asset_id,
                AssetDerivative.image_content_id,
                AssetDerivative.image_storage,
            ),
            (global_material_holder, GlobalMaterial.id, GlobalMaterial.content_version_id, GlobalMaterial.storage),
        ):
            for row_id, version, raw in await session.execute(select(owner, cv, storage).where(storage.is_not(None))):
                locator = ObjectLocator.from_record(raw)
                if locator is None or not version:
                    continue
                oid = objects.get((locator.connection_id, locator.bucket, locator.key))
                if oid is not None:
                    holder = factory(row_id)
                    expected.setdefault(holder, set()).add((oid, version, REF_ACTIVE))
    holders = {
        holder
        for holder in actual.keys() | expected.keys()
        if len(actual.get(holder, [])) != len(expected.get(holder, set()))
        or set(actual.get(holder, [])) != expected.get(holder, set())
    }
    released = set()
    for holder in holders:
        async with library_entry_lock(holder.id):
            uses: _Uses = {}
            async with session_factory() as session:
                if await session.scalar(
                    select(FormalObjectRef.id).where(holder.matches(), FormalObjectRef.state == REF_PENDING).limit(1)
                ):
                    continue
                rows: list[Asset | AssetDerivative | GlobalMaterial] = []
                if holder.kind == "asset_library":
                    rows.extend(await session.scalars(select(Asset).where(Asset.id == holder.id)))
                    rows.extend(
                        await session.scalars(select(AssetDerivative).where(AssetDerivative.asset_id == holder.id))
                    )
                else:
                    rows.extend(await session.scalars(select(GlobalMaterial).where(GlobalMaterial.id == holder.id)))
                for row in rows:
                    image = GlobalImage.of(row)
                    if image and image.stored and image.content_id:
                        _add_use(
                            uses, {STORAGE: image.stored.to_record(), CONTENT_VERSION_ID: image.content_id}, REF_ACTIVE
                        )
            released.update(await _replace_holder_uses(session_factory, holder, uses, _HELD_STATES))
    return released


async def retain_formal_objects(
    projects_dir: Path,
    deleted_projects_dir: Path | None = None,
    session_factory: AsyncSessionFactory | None = None,
    *,
    now: datetime | None = None,
) -> int:
    """维护循环的保留校正：逐个项目重算引用并回收，再撤下早已彻底删除的已删除项目的引用；返回删除的数量。

    单个项目失败只记日志，不影响其余项目。
    """
    from lib.infra.data_root_layout import list_project_dirs
    from lib.project.project_schema import project_dir_has_supported_schema
    from lib.project.project_trash import RETENTION

    session_factory = session_factory or _default_session_factory()
    released = await reconcile_global_references(session_factory)
    deleted = await collect_unreferenced_objects(released, session_factory)
    for project_dir in await asyncio.to_thread(list_project_dirs, Path(projects_dir)):
        if not await asyncio.to_thread(project_dir_has_supported_schema, project_dir):
            continue
        try:
            deleted += await reconcile_and_collect(project_dir.name, project_dir, session_factory)
        except Exception:
            logger.warning("重算项目的正式对象引用失败 project=%s", project_dir.name, exc_info=True)
    deleted += await recover_stale_freeze_references(session_factory)
    if deleted_projects_dir is None:
        return deleted
    cutoff = (now or utc_now()) - RETENTION - _TOMBSTONE_GRACE
    async with session_factory() as session:
        holders = (
            await session.execute(
                select(FormalObjectRef.holder_id)
                .where(FormalObjectRef.holder_kind == "deleted_project", FormalObjectRef.state.in_(_HELD_STATES))
                .distinct()
            )
        ).scalars()
        expired = [
            holder
            for holder in holders
            if (parsed := parse_deleted_project_name(holder)) is not None and parsed[1] <= cutoff
        ]
    for holder in expired:
        if not await asyncio.to_thread((Path(deleted_projects_dir) / holder).exists):
            deleted += await release_holder(deleted_project_holder(holder), session_factory)
    return deleted


async def in_flight_upload_count(session: AsyncSession, connection_id: int) -> int:
    """连接上尚未结算的上传或待结算提交占用数量。"""
    pending_ref = exists().where(
        FormalObjectRef.object_id == FormalObject.id,
        FormalObjectRef.state == REF_PENDING,
    )
    stmt = (
        select(func.count())
        .select_from(FormalObject)
        .where(
            FormalObject.connection_id == connection_id,
            (FormalObject.state == "uploading") | ((FormalObject.state != "deleted") & pending_ref),
        )
    )
    return int((await session.execute(stmt)).scalar_one())


async def holding_object_count(session: AsyncSession, connection_id: int) -> int:
    """上传未确认，或尚未删除且有非外部取图引用的对象继续保护连接；调用方持有连接锁。"""
    protected_ref = exists().where(
        FormalObjectRef.object_id == FormalObject.id,
        (FormalObjectRef.holder_kind != "task") | (FormalObjectRef.state == REF_PENDING),
    )
    stmt = (
        select(func.count())
        .select_from(FormalObject)
        .where(
            FormalObject.connection_id == connection_id,
            (FormalObject.state == "uploading") | ((FormalObject.state != "deleted") & protected_ref),
        )
    )
    return int((await session.execute(stmt)).scalar_one())


async def stored_object_keys(session: AsyncSession, locators: Iterable[ObjectLocator]) -> set[ObjectLocator]:
    """``locators`` 中远端已确认保存的那些；本地工作文件只在这种情况下可以清理。"""
    wanted = set(locators)
    if not wanted:
        return set()
    stmt = select(FormalObject.connection_id, FormalObject.bucket, FormalObject.object_key).where(
        FormalObject.state == "stored", FormalObject.object_key.in_({loc.key for loc in wanted})
    )
    return {ObjectLocator(cid, bucket, key) for cid, bucket, key in (await session.execute(stmt)).all()} & wanted


async def formal_object_sizes(
    locators: Iterable[ObjectLocator], *, session_factory: AsyncSessionFactory | None = None
) -> dict[ObjectLocator, int]:
    """``locators`` 中已登记对象的字节数（不论状态，不访问对象存储）；没有登记的定位不出现。"""
    wanted = set(locators)
    if not wanted:
        return {}
    stmt = select(FormalObject.connection_id, FormalObject.bucket, FormalObject.object_key, FormalObject.size).where(
        FormalObject.object_key.in_({loc.key for loc in wanted})
    )
    async with (session_factory or _default_session_factory())() as session:
        rows = (await session.execute(stmt)).all()
    sizes = {ObjectLocator(cid, bucket, key): size for cid, bucket, key, size in rows}
    return {locator: sizes[locator] for locator in wanted if locator in sizes}


async def _open_formal_commit(
    project_name: str | ObjectHolder,
    *,
    session_factory: AsyncSessionFactory | None,
    target: NewContentTarget | None,
) -> ObjectContentStorage | None:
    session_factory = session_factory or _default_session_factory()
    async with session_factory() as session:
        resolved = target or await new_content_target(session)
        connection = await ObjectStorageConnectionRepository(session).get() if resolved == "object_storage" else None
    if resolved == "local":
        return None
    if connection is None:
        raise ObjectStorageRequiredError()
    if connection.relocating:
        raise ObjectStorageRelocatingError()
    return ObjectContentStorage(
        holder=project_holder(project_name) if isinstance(project_name, str) else project_name,
        connection=_ConnectionSnapshot.of(connection),
        session_factory=session_factory,
        bridge=EventLoopBridge.capture(),
    )


@asynccontextmanager
async def formal_commit(
    project_name: str | ObjectHolder,
    *,
    session_factory: AsyncSessionFactory | None = None,
    target: NewContentTarget | None = None,
) -> AsyncGenerator[ObjectContentStorage | None]:
    """正式提交入口：这段上下文里写入的新图片内容版本按 ``target``（缺省取全局设置）保存。

    本地时不改变任何行为，产出 ``None``。对象存储时进入前确认连接存在，产出这次提交的
    :class:`ObjectContentStorage`；退出时（无论成败、含取消）结算一次，结算失败只记日志，不掩盖提交本身的结果。
    在上下文里调用的同步正式写入须经 ``asyncio.to_thread`` 一类会复制上下文变量的方式进入工作线程。

    Raises:
        ObjectStorageRequiredError: 目标是对象存储而实例没有配置连接。
    """
    storage = await _open_formal_commit(project_name, session_factory=session_factory, target=target)
    if storage is None:
        yield None
        return
    try:
        with use_new_content_storage(storage):
            yield storage
    finally:
        await storage.finish()


def formal_commit_on(
    bridge: EventLoopBridge, session_factory: AsyncSessionFactory | None = None
) -> Callable[[str], AbstractContextManager[ObjectContentStorage | None]]:
    """给工作线程里的同步流程用的正式提交：进出 ``with`` 块时投回 ``bridge`` 的事件循环，块本身留在调用线程。

    与 :func:`formal_commit` 同样按全局设置选择保存位置、退出时结算，但不设置新内容版本的上下文变量：
    块内经产出的 :meth:`ObjectContentStorage.store` 显式保存，再用 :meth:`ObjectContentStorage.track`
    指明结算读取的项目。归档导入在确定目标项目名之后使用。
    """

    @contextmanager
    def _commit(project_name: str) -> Generator[ObjectContentStorage | None]:
        storage = bridge.run(_open_formal_commit(project_name, session_factory=session_factory, target=None))
        if storage is None:
            yield None
            return
        try:
            yield storage
        finally:
            bridge.run(storage.finish())

    return _commit


__all__ = [
    "EXTERNAL_FETCH_HOLDER_PREFIXES",
    "FORMAL_PREFIX",
    "FREEZE_REF_PREFIX",
    "INGEST_HOLDER_PREFIX",
    "MATERIAL_STORAGE_TARGET_SETTING",
    "REF_ACTIVE",
    "REF_PENDING",
    "REF_TRASHED",
    "TASK_HOLDER_PREFIX",
    "TRIAL_RUN_HOLDER_PREFIX",
    "AcquiredFreezeRef",
    "HolderKind",
    "NewContentTarget",
    "ObjectContentStorage",
    "ObjectHolder",
    "ObjectStorageRelocatingError",
    "ObjectStorageRequiredError",
    "ProjectRetiringError",
    "RemoteSaveFailedError",
    "acquire_freeze_reference",
    "add_reference",
    "asset_library_holder",
    "collect_unreferenced_objects",
    "connection_change_lock",
    "deleted_project_holder",
    "formal_commit",
    "formal_commit_on",
    "formal_object_key",
    "formal_object_sizes",
    "global_material_holder",
    "has_live_freeze_references",
    "holding_object_count",
    "in_flight_upload_count",
    "is_external_fetch_holder",
    "is_external_fetch_holder_expr",
    "iter_version_records",
    "new_content_target",
    "object_key_lock",
    "project_holder",
    "project_is_retiring",
    "reconcile_and_collect",
    "reconcile_global_references",
    "reconcile_project_references",
    "recover_formal_commits",
    "recover_stale_freeze_references",
    "release_freeze_reference",
    "release_holder",
    "release_task_freeze_references",
    "relocation_key",
    "remove_reference",
    "retain_formal_objects",
    "retiring_project_references",
    "same_connection",
    "set_new_content_target",
    "stored_object_keys",
    "stores_extension_remotely",
    "stores_remotely",
    "sweep_formal_objects",
    "task_holder",
]
