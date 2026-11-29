"""供应商取图用的中转副本：写进用户对象存储、签发有时效的下载地址，并在保留期结束后清理。

中转副本与正式素材对象分开管理：对象 key 都在 :data:`RELAY_PREFIX` 下，清理只按
``object_storage_relay_object`` 里的记录进行，不扫描、不前缀删除，所以不会作用于正式对象。

保留期按入库任务判断（见 ``docs/adr/0111``）。供应商不承诺入库时长，CreateAsset 返回素材 ID 时取图可能还没
发生，因此：

- 入库任务有了定论（可用或失败）后，副本至少保留 :data:`RELAY_MIN_RETENTION` 再删；
- 任务一直没有定论（处理中、结果不确定、已解除但仍在处理）时，保留到下载地址过期再加
  :data:`RELAY_EXPIRED_GRACE`，此后供应商已无法再用这个地址取图；
- 从未签发下载地址的副本（写入失败或进程在写入中途退出）在 :data:`RELAY_UNSIGNED_GRACE` 后清理。

删除失败按指数退避重试，原因记在记录上；连接离开桶时按用户选择删除或放弃，记录一并清除。
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lib.db.base import utc_now
from lib.db.models.asset_library import ProviderAssetLink
from lib.db.models.external_image_lease import ExternalImageLease
from lib.db.models.object_storage import ObjectStorageConnection, RelayObject
from lib.db.repositories.object_storage_repo import ObjectStorageConnectionRepository
from lib.material.formal_objects import connection_change_lock
from lib.object_storage.client import ObjectStorageClient, ObjectStorageError
from lib.object_storage.connection import config_from_connection

logger = logging.getLogger(__name__)

RELAY_PREFIX = "arcreel-relay/"
RELAY_URL_TTL = timedelta(hours=24)
RELAY_MIN_RETENTION = timedelta(hours=1)
RELAY_EXPIRED_GRACE = timedelta(hours=1)
RELAY_UNSIGNED_GRACE = timedelta(minutes=30)

_RETRY_BASE = timedelta(minutes=5)
_RETRY_CAP = timedelta(hours=6)
_SETTLED_STATES = frozenset({"active", "failed"})


def relay_object_key(suffix: str, *, now: datetime | None = None) -> str:
    """新中转副本的对象 key：按日期分目录，文件名随机，不带项目或资源名。"""
    day = (now or utc_now()).strftime("%Y%m%d")
    return f"{RELAY_PREFIX}{day}/{uuid.uuid4().hex}{suffix.lower()}"


def _retry_delay(attempts: int) -> timedelta:
    return min(_RETRY_BASE * (2 ** min(max(attempts - 1, 0), 16)), _RETRY_CAP)


def _aware(value: datetime) -> datetime:
    """SQLite 读回的时间不带时区，按 UTC 补上。"""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def relay_deletable_at(relay: RelayObject, link: ProviderAssetLink | None) -> datetime:
    """中转副本最早可以删除的时间。"""
    created = _aware(relay.created_at)
    if relay.url_expires_at is None:
        return created + RELAY_UNSIGNED_GRACE
    return signed_content_retained_until(created, _aware(relay.url_expires_at), link)


def signed_content_retained_until(
    signed_at: datetime, url_expires_at: datetime, link: ProviderAssetLink | None
) -> datetime:
    """签发给入库任务 ``link`` 的内容（中转副本，或直接签名的正式对象）至少保留到的时间。

    任务有了定论后自 ``signed_at`` 起至少保留 :data:`RELAY_MIN_RETENTION`；没有定论或任务记录已不在时保留到
    下载地址过期再加 :data:`RELAY_EXPIRED_GRACE`。
    """
    expired = url_expires_at + RELAY_EXPIRED_GRACE
    if link is None:
        return expired
    if link.state in _SETTLED_STATES:
        settled = _aware(link.settled_at) if link.settled_at else signed_at
        return min(max(signed_at + RELAY_MIN_RETENTION, settled), expired)
    return expired


async def record_relay_object(
    session_factory: async_sessionmaker[AsyncSession],
    connection: ObjectStorageConnection,
    object_key: str,
    *,
    link_id: int | None,
) -> int:
    """在写入对象之前登记中转副本，写入中途失败也能找回定位。"""
    async with session_factory() as session:
        relay = RelayObject(
            connection_id=connection.id,
            endpoint=connection.endpoint,
            bucket=connection.bucket,
            object_key=object_key,
            link_id=link_id,
            state="retained",
            delete_attempts=0,
        )
        session.add(relay)
        await session.commit()
        return relay.id


async def mark_relay_signed(
    session_factory: async_sessionmaker[AsyncSession], relay_id: int, expires_at: datetime
) -> None:
    async with session_factory() as session:
        relay = await session.get(RelayObject, relay_id)
        if relay is not None:
            relay.url_expires_at = expires_at
            await session.commit()


def _same_connection(relay: RelayObject, connection: ObjectStorageConnection | None) -> bool:
    return (
        connection is not None
        and connection.id == relay.connection_id
        and connection.endpoint == relay.endpoint
        and connection.bucket == relay.bucket
    )


def external_lease_deletable_at(
    lease: ExternalImageLease,
    link: ProviderAssetLink | None = None,
) -> datetime:
    """统一外部取图租约的最早可清理时间（沿用 ADR 0111 / ADR 0131 保留口径）。"""
    created = _aware(lease.created_at)
    if lease.signed_at is None or lease.expires_at is None:
        return created + RELAY_UNSIGNED_GRACE
    signed_at = _aware(lease.signed_at)
    expires_at = _aware(lease.expires_at)
    expired = expires_at + RELAY_EXPIRED_GRACE
    if lease.outcome in ("rejected", "settled"):
        outcome_time = _aware(lease.outcome_at) if lease.outcome_at else signed_at
        return min(max(signed_at + RELAY_MIN_RETENTION, outcome_time), expired)
    if lease.outcome == "ambiguous":
        return expired
    if lease.holder_kind == "ingest" and link is not None and link.state in _SETTLED_STATES:
        settled = _aware(link.settled_at) if link.settled_at else signed_at
        return min(max(signed_at + RELAY_MIN_RETENTION, settled), expired)
    return expired


def _relay_deletable_at_with_lease(
    relay: RelayObject,
    link: ProviderAssetLink | None,
    lease: ExternalImageLease | None,
) -> datetime:
    if lease is None:
        return relay_deletable_at(relay, link)
    return external_lease_deletable_at(lease, link)


async def _lease_for_relay(session: AsyncSession, relay_id: int) -> ExternalImageLease | None:
    stmt = (
        select(ExternalImageLease)
        .where(
            ExternalImageLease.relay_object_id == relay_id,
            ExternalImageLease.state.in_(("preparing", "active")),
        )
        .order_by(ExternalImageLease.id.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def _has_other_active_s3_lease(session: AsyncSession, relay: RelayObject) -> bool:
    stmt = (
        select(func.count())
        .select_from(ExternalImageLease)
        .where(
            ExternalImageLease.mode == "s3_relay",
            ExternalImageLease.connection_id == relay.connection_id,
            ExternalImageLease.bucket == relay.bucket,
            ExternalImageLease.object_key == relay.object_key,
            ExternalImageLease.state.in_(("preparing", "active")),
            (ExternalImageLease.relay_object_id.is_(None)) | (ExternalImageLease.relay_object_id != relay.id),
        )
    )
    return int((await session.execute(stmt)).scalar_one()) > 0


async def sweep_relay_objects(session_factory: async_sessionmaker[AsyncSession], *, now: datetime | None = None) -> int:
    """删除保留期已过的中转副本，返回本轮删除的数量。失败的记下原因，按退避时间重试。

    连接锁按对象持有，与连接处置和入库上传串行，慢桶不会让等待连接锁的一方排到整轮结束。
    删除前再次复核关联租约与其他同对象活跃租约，防止早先扫描误删新签发对象。
    """
    now = now or utc_now()
    deleted = 0
    for relay_id in await _due_relay_ids(session_factory, now):
        async with connection_change_lock(), session_factory() as session:
            relay = await session.get(RelayObject, relay_id)
            if relay is None or relay.state != "retained":
                continue
            lease = await _lease_for_relay(session, relay.id)
            link = await session.get(ProviderAssetLink, relay.link_id) if relay.link_id is not None else None
            if _relay_deletable_at_with_lease(relay, link, lease) > now:
                continue
            if await _has_other_active_s3_lease(session, relay):
                continue
            connection = await ObjectStorageConnectionRepository(session).get()
            if connection is None or not _same_connection(relay, connection):
                if lease is not None:
                    lease.state = "abandoned"
                    lease.cleaned_at = now
                    lease.updated_at = now
                await session.delete(relay)
            elif connection.relocating and connection.relocate_delete_remote is False:
                continue
            else:
                removed = await _delete_relay(relay, connection, now)
                if lease is not None:
                    lease.cleanup_attempts = relay.delete_attempts
                    lease.last_error = relay.last_error
                    lease.next_attempt_at = relay.next_attempt_at
                    lease.updated_at = now
                    if removed:
                        lease.state = "cleaned"
                        lease.cleaned_at = now
                deleted += int(removed)
            await session.commit()
    return deleted


async def _due_relay_ids(session_factory: async_sessionmaker[AsyncSession], now: datetime) -> list[int]:
    async with connection_change_lock(), session_factory() as session:
        stmt = select(RelayObject).where(RelayObject.state == "retained").order_by(RelayObject.id)
        due: list[int] = []
        for relay in (await session.execute(stmt)).scalars():
            if relay.next_attempt_at is not None and _aware(relay.next_attempt_at) > now:
                continue
            link = await session.get(ProviderAssetLink, relay.link_id) if relay.link_id is not None else None
            lease = await _lease_for_relay(session, relay.id)
            if _relay_deletable_at_with_lease(relay, link, lease) <= now:
                due.append(relay.id)
        return due


async def _delete_relay(relay: RelayObject, connection: ObjectStorageConnection, now: datetime) -> bool:
    """删除一个到期的中转副本并更新记录；返回是否已删除，调用方负责提交。"""
    relay.delete_attempts += 1
    try:
        await ObjectStorageClient(config_from_connection(connection)).delete(relay.object_key)
    except ObjectStorageError as exc:
        if exc.kind != "not_found":
            relay.last_error = f"{exc.kind}:{exc.code}"[:128]
            relay.next_attempt_at = now + _retry_delay(relay.delete_attempts)
            logger.info("中转副本删除失败，稍后重试 relay=%s reason=%s", relay.id, relay.last_error)
            return False
    relay.state = "deleted"
    relay.deleted_at = now
    relay.last_error = None
    return True


__all__ = [
    "RELAY_EXPIRED_GRACE",
    "RELAY_MIN_RETENTION",
    "RELAY_PREFIX",
    "RELAY_UNSIGNED_GRACE",
    "RELAY_URL_TTL",
    "mark_relay_signed",
    "record_relay_object",
    "relay_deletable_at",
    "relay_object_key",
    "signed_content_retained_until",
    "sweep_relay_objects",
]
