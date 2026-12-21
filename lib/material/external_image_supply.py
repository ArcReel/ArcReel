"""统一外部图片 URL 供给服务与泛化外部取图租约生命周期（见 ADR 0028）。

屏蔽对象存储直签、对象存储中转与实例公网单文件回源三种实现细节，同时服务于：
- 供应商素材库入库（``ingest:``）
- 模型生成任务（``task:``）
- 端点真实试跑（``trial_run:``）

供给优先级与硬边界：
1. 实例已配置对象存储连接时优先签发限时预签名 GET URL；已在桶中的正式对象直接签发原图地址（零回源下载 GET=0、
   零二次上传 PUT=0）并登记正式对象保护引用；本地图片上传临时中转副本后签发。对象存储处于收敛阻断或发生访问故障时
   直接报错，绝不静默降级至实例公网回源。
2. 未配置对象存储且管理员在设置页显式配置了「实例公网访问地址」时，将冻结字节写入数据根下独立受管目录
   ``external_image_relay/``，签发绑定租约标识、内容摘要、用途与到期时间的单文件高熵随机凭证链接（数据库仅存
   SHA-256 摘要，不存明文 token），跨服务重启与整项目删除存活。
3. 两者均未配置时在准入前与签发前明确报错阻断。明确不引入第三方图床。
"""

import asyncio
import hashlib
import hmac
import logging
import os
import re
import secrets
import stat
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

import httpx2
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from lib.config.repository import SystemSettingRepository
from lib.db.base import utc_now
from lib.db.engine import AsyncSessionFactory
from lib.db.models.asset_library import ProviderAssetLink
from lib.db.models.external_image_lease import ExternalImageLease
from lib.db.models.object_storage import FormalObject, FormalObjectRef, ObjectStorageConnection, RelayObject
from lib.db.repositories.object_storage_repo import ObjectStorageConnectionRepository
from lib.infra.api_errors import ConflictError, UnprocessableError
from lib.infra.async_thread import run_noninterruptible_async, run_sync_transaction, settle_transaction
from lib.infra.data_root_layout import DataRootLayout
from lib.material.formal_objects import (
    EXTERNAL_FETCH_HOLDER_PREFIXES,
    INGEST_HOLDER_PREFIX,
    REF_ACTIVE,
    TASK_HOLDER_PREFIX,
    TRIAL_RUN_HOLDER_PREFIX,
    ObjectStorageRelocatingError,
    collect_unreferenced_objects,
    connection_change_lock,
    is_external_fetch_holder,
    is_external_fetch_holder_expr,
    object_key_lock,
    same_connection,
)
from lib.material.storage import ObjectLocator
from lib.object_storage.client import IMAGE_CONTENT_TYPES, ObjectStorageClient, run_storage_io
from lib.object_storage.connection import config_from_connection
from lib.object_storage.relay import (
    RELAY_URL_TTL,
    external_lease_deletable_at,
    relay_object_key,
    sweep_relay_objects,
)

logger = logging.getLogger(__name__)

HolderKind = Literal["ingest", "task", "trial_run"]
HOLDER_KINDS: tuple[HolderKind, ...] = ("ingest", "task", "trial_run")

LeaseMode = Literal["formal_object", "s3_relay", "public_relay"]
LeaseOutcome = Literal["rejected", "settled", "ambiguous"]
SupplyMode = Literal["object_storage", "public_relay", "none"]

PUBLIC_BASE_URL_SETTING = "external_image_public_base_url"
PUBLIC_RELAY_ROUTE_PREFIX = "/api/v1/external-image-relay"
PUBLIC_RELAY_PING_PATH = f"{PUBLIC_RELAY_ROUTE_PREFIX}/ping"

PURPOSE_BY_HOLDER_KIND: dict[HolderKind, str] = {
    "ingest": "provider_asset_ingest",
    "task": "generation_input",
    "trial_run": "endpoint_trial_run",
}
VALID_LEASE_PURPOSES: frozenset[str] = frozenset(PURPOSE_BY_HOLDER_KIND.values())

_ALLOWED_EXTENSIONS: frozenset[str] = frozenset(IMAGE_CONTENT_TYPES)
_PUBLIC_RELAY_FILENAME_RE = re.compile(r"^([0-9a-f]{32})\.(png|jpg|jpeg|webp)$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_RETRY_BASE = timedelta(minutes=5)
_RETRY_CAP = timedelta(hours=6)
_ACTIVE_LEASE_STATES = ("preparing", "active")
_MAX_PUBLIC_BASE_URL_LENGTH = 2048
_MAX_TOKEN_LENGTH = 256


class ExternalImageSupplyUnavailableError(UnprocessableError):
    """既未配置对象存储也未配置实例公网访问地址，无法签发外部图片取图 URL。"""

    def __init__(self) -> None:
        super().__init__("external_image_supply_unavailable")


class ExternalImageConnectionChangedError(ConflictError):
    """签发外部图片 URL 期间对象存储连接被更改或删除。"""

    def __init__(self) -> None:
        super().__init__("object_storage_connection_changed")


class ExternalImageContentMismatchError(UnprocessableError):
    """冻结图片字节与声明的 SHA-256 内容摘要不一致。"""

    def __init__(self) -> None:
        super().__init__("external_image_content_digest_mismatch")


class PublicBaseUrlInvalidError(UnprocessableError):
    """实例公网访问地址格式不合法。"""

    def __init__(self) -> None:
        super().__init__("public_base_url_invalid")


@dataclass(frozen=True)
class ExternalImageSupplyStatus:
    """当前实例外部图片 URL 供给就绪状态。"""

    available: bool
    mode: SupplyMode
    object_storage_configured: bool
    object_storage_relocating: bool
    public_base_url: str | None
    blocked_reason: Literal["object_storage_relocating", "unconfigured"] | None = None


@dataclass(frozen=True)
class FrozenImageSource:
    """不可变冻结图片输入描述。

    ``load_bytes`` 为惰性异步回调：仅当无法走对象存储正式对象直签时才调用，确保正式对象直签做到
    零回源下载（GET=0）、零二次上传（PUT=0）。
    """

    content_digest: str
    file_ext: str
    content_version_id: str | None = None
    formal_locator: ObjectLocator | None = None
    load_bytes: Callable[[], Awaitable[bytes]] | None = None
    inline_bytes: bytes | None = None


@dataclass(frozen=True)
class IssuedExternalImageUrl:
    """外部图片 URL 供给服务签发的结果。``url`` 含临时取图凭证，严禁落库或直接写入普通日志。"""

    lease_id: str
    holder_key: str
    mode: LeaseMode
    url: str
    expires_at: datetime
    content_digest: str
    size_bytes: int


@dataclass(frozen=True)
class PublicRelayPayload:
    """校验通过后供公网单文件回源路由返回的只读图片字节与媒体类型。"""

    lease_id: str
    data: bytes
    content_type: str
    content_digest: str
    size_bytes: int


@dataclass(frozen=True)
class ExternalLeaseSweepStats:
    """一轮外部取图租约清理统计。"""

    s3_relays_deleted: int = 0
    formal_refs_released: int = 0
    formal_objects_deleted: int = 0
    public_relays_deleted: int = 0


def format_holder_key(holder_kind: HolderKind, holder_id: str | int) -> str:
    """构造外部取图持有方键（``ingest:<id>`` / ``task:<id>`` / ``trial_run:<id>``）。"""
    if holder_kind not in HOLDER_KINDS:
        raise ValueError(f"unsupported holder_kind: {holder_kind!r}")
    raw_id = str(holder_id).strip()
    if not raw_id or any(ord(ch) <= 32 or ord(ch) == 127 for ch in raw_id):
        raise ValueError(f"invalid holder_id: {holder_id!r}")
    return f"{holder_kind}:{raw_id}"


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _retry_delay(attempts: int) -> timedelta:
    return min(_RETRY_BASE * (2 ** min(max(attempts - 1, 0), 16)), _RETRY_CAP)


def _normalize_file_ext(ext: str) -> str:
    normalized = ext.strip().lower()
    if not normalized.startswith("."):
        normalized = f".{normalized}"
    if normalized not in _ALLOWED_EXTENSIONS:
        raise ValueError(f"unsupported image extension: {ext!r}")
    return normalized


def _validate_digest(digest: str) -> str:
    normalized = digest.strip().lower()
    if not _SHA256_HEX_RE.fullmatch(normalized):
        raise ValueError(f"invalid sha256 content_digest: {digest!r}")
    return normalized


def normalize_public_base_url(raw: str) -> str:
    """严格校验并规范化管理员显式填写的实例公网访问地址。

    必须显式包含 ``http://`` 或 ``https://``，不允许凭证段（userinfo）、查询串、片段、控制字符或路径点段，
    绝不从入站请求 Host 自动推导。
    """
    trimmed = raw.strip()
    if (
        not trimmed
        or len(trimmed) > _MAX_PUBLIC_BASE_URL_LENGTH
        or any(ord(ch) <= 32 or ord(ch) == 127 for ch in trimmed)
    ):
        raise PublicBaseUrlInvalidError()
    try:
        parsed = urlsplit(trimmed)
        port = parsed.port
    except ValueError as exc:
        raise PublicBaseUrlInvalidError() from exc
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise PublicBaseUrlInvalidError()
    if not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise PublicBaseUrlInvalidError()
    if parsed.query or parsed.fragment:
        raise PublicBaseUrlInvalidError()
    if "\\" in parsed.path:
        raise PublicBaseUrlInvalidError()
    segments = [seg for seg in parsed.path.split("/") if seg]
    if any(seg in (".", "..") or unquote(seg) in (".", "..") for seg in segments):
        raise PublicBaseUrlInvalidError()
    hostname = parsed.hostname.lower()
    host = f"[{hostname}]" if ":" in hostname else hostname
    netloc = f"{host}:{port}" if port is not None else host
    path = f"/{'/'.join(segments)}" if segments else ""
    normalized = f"{scheme}://{netloc}{path}"
    if len(normalized) > _MAX_PUBLIC_BASE_URL_LENGTH:
        raise PublicBaseUrlInvalidError()
    try:
        httpx2.URL(normalized)
    except httpx2.InvalidURL as exc:
        raise PublicBaseUrlInvalidError() from exc
    return normalized


def normalize_optional_public_base_url(raw: str | None) -> str | None:
    if raw is None or not raw.strip():
        return None
    return normalize_public_base_url(raw)


async def get_public_base_url(session: AsyncSession) -> str | None:
    """读取已保存的实例公网访问地址；未配置或非法时返回 ``None``。"""
    raw = (await SystemSettingRepository(session).get(PUBLIC_BASE_URL_SETTING, "")).strip()
    if not raw:
        return None
    try:
        return normalize_public_base_url(raw)
    except PublicBaseUrlInvalidError:
        return None


async def set_public_base_url(session: AsyncSession, raw_url: str | None) -> str | None:
    """保存或清空实例公网访问地址（不提交事务）。"""
    normalized = normalize_optional_public_base_url(raw_url)
    repo = SystemSettingRepository(session)
    if normalized is None:
        await repo.delete(PUBLIC_BASE_URL_SETTING)
        return None
    await repo.set(PUBLIC_BASE_URL_SETTING, normalized)
    return normalized


async def active_public_relay_lease_count(session: AsyncSession, *, now: datetime | None = None) -> int:
    """当前仍在有效期内的实例公网回源租约数量。"""
    now = now or utc_now()
    stmt = (
        select(func.count())
        .select_from(ExternalImageLease)
        .where(
            ExternalImageLease.mode == "public_relay",
            ExternalImageLease.state == "active",
            ExternalImageLease.expires_at.is_not(None),
            ExternalImageLease.expires_at > now,
        )
    )
    return int((await session.execute(stmt)).scalar_one())


async def get_external_image_supply_status(session: AsyncSession) -> ExternalImageSupplyStatus:
    """判定当前实例外部图片 URL 供给来源与就绪状态。

    已配置对象存储时始终以对象存储为唯一选择：对象存储收敛阻断期间不回退至公网回源。
    """
    conn = await ObjectStorageConnectionRepository(session).get()
    public_url = await get_public_base_url(session)
    if conn is not None:
        if conn.relocating:
            return ExternalImageSupplyStatus(
                available=False,
                mode="object_storage",
                object_storage_configured=True,
                object_storage_relocating=True,
                public_base_url=public_url,
                blocked_reason="object_storage_relocating",
            )
        return ExternalImageSupplyStatus(
            available=True,
            mode="object_storage",
            object_storage_configured=True,
            object_storage_relocating=False,
            public_base_url=public_url,
        )
    if public_url is not None:
        return ExternalImageSupplyStatus(
            available=True,
            mode="public_relay",
            object_storage_configured=False,
            object_storage_relocating=False,
            public_base_url=public_url,
        )
    return ExternalImageSupplyStatus(
        available=False,
        mode="none",
        object_storage_configured=False,
        object_storage_relocating=False,
        public_base_url=None,
        blocked_reason="unconfigured",
    )


async def ensure_external_image_supply_ready(session: AsyncSession) -> ExternalImageSupplyStatus:
    """准入校验：外部图片 URL 供给不可用时按具体原因抛出领域异常。"""
    status = await get_external_image_supply_status(session)
    if status.available:
        return status
    if status.blocked_reason == "object_storage_relocating":
        raise ObjectStorageRelocatingError()
    raise ExternalImageSupplyUnavailableError()


def _resolve_relay_dir(data_root: Path | None) -> Path:
    return (
        DataRootLayout(data_root).external_image_relay_dir
        if data_root is not None
        else DataRootLayout.current().external_image_relay_dir
    )


def _write_frozen_relay_file(relay_dir: Path, filename: str, data: bytes) -> None:
    """原子落盘公网回源冻结副本（0600 权限 + fsync + replace），避免半写文件或符号链接。"""
    relay_dir.mkdir(parents=True, exist_ok=True)
    if relay_dir.is_symlink():
        raise OSError(f"external_image_relay_dir must not be a symlink: {relay_dir}")
    target = relay_dir / filename
    tmp = relay_dir / f".{filename}.{secrets.token_hex(4)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _read_frozen_relay_file(relay_dir: Path, filename: str) -> bytes | None:
    """安全只读受管目录下的单个冻结文件：拒绝符号链接并在打开后校验文件身份。"""
    if not _PUBLIC_RELAY_FILENAME_RE.fullmatch(filename):
        return None
    if not relay_dir.exists() or relay_dir.is_symlink() or not relay_dir.is_dir():
        return None
    target = relay_dir / filename
    try:
        lstat_info = os.lstat(target)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(lstat_info.st_mode) or not stat.S_ISREG(lstat_info.st_mode):
        return None
    resolved_dir = relay_dir.resolve()
    resolved_target = target.resolve()
    if resolved_target.parent != resolved_dir:
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags)
    except FileNotFoundError, OSError:
        return None
    try:
        fstat_info = os.fstat(fd)
        if not stat.S_ISREG(fstat_info.st_mode):
            return None
        if (fstat_info.st_dev, fstat_info.st_ino) != (lstat_info.st_dev, lstat_info.st_ino):
            return None
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            return handle.read()
    finally:
        if fd >= 0:
            os.close(fd)


def _unlink_frozen_relay_file(relay_dir: Path, filename: str) -> bool:
    """删除受管目录下的单个冻结文件；文件不存在视为已清理。"""
    if not _PUBLIC_RELAY_FILENAME_RE.fullmatch(filename):
        return False
    if relay_dir.is_symlink():
        return False
    target = relay_dir / filename
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        return True
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return False
    target.unlink(missing_ok=True)
    return True


async def _remove_frozen_relay_file(relay_dir: Path, filename: str) -> None:
    await settle_transaction(run_storage_io(_unlink_frozen_relay_file, relay_dir, filename))


async def _load_verified_bytes(source: FrozenImageSource, expected_digest: str) -> bytes:
    if source.inline_bytes is not None:
        data = source.inline_bytes
    elif source.load_bytes is not None:
        data = await source.load_bytes()
    else:
        raise ValueError("FrozenImageSource requires inline_bytes or load_bytes when direct presign is unavailable")
    actual_digest = await asyncio.to_thread(lambda b: hashlib.sha256(b).hexdigest(), data)
    if not hmac.compare_digest(actual_digest, expected_digest):
        raise ExternalImageContentMismatchError()
    return data


def _formal_ref_version_id(holder_kind: HolderKind, content_version_id: str | None, lease_id: str) -> str:
    """入库任务沿用 ``content_version_id``（兼容既有入库引用契约）；生成与试跑按 ``lease_id`` 隔离多图租约。"""
    if holder_kind == "ingest" and content_version_id:
        return content_version_id
    return lease_id


async def _try_issue_formal_object(
    session_factory: AsyncSessionFactory,
    *,
    expected_conn: ObjectStorageConnection,
    source: FrozenImageSource,
    holder_kind: HolderKind,
    holder_id: str,
    holder_key: str,
    purpose: str,
    digest: str,
    file_ext: str,
    content_type: str,
    now: datetime | None,
    ttl: timedelta,
    pre_issue_check: Callable[[AsyncSession], Awaitable[None]] | None,
) -> IssuedExternalImageUrl | None:
    locator = source.formal_locator
    if locator is None or locator.connection_id != expected_conn.id or locator.bucket != expected_conn.bucket:
        return None

    prepared_at = now or utc_now()
    lease_id = uuid.uuid4().hex
    ref_version_id = _formal_ref_version_id(holder_kind, source.content_version_id, lease_id)

    async def _run() -> IssuedExternalImageUrl | None:
        async with connection_change_lock(), object_key_lock(locator.key):
            async with session_factory() as session:
                current = await ObjectStorageConnectionRepository(session).get()
                if current is None or (current.id, current.endpoint, current.bucket) != (
                    expected_conn.id,
                    expected_conn.endpoint,
                    expected_conn.bucket,
                ):
                    raise ExternalImageConnectionChangedError()
                if current.relocating:
                    raise ObjectStorageRelocatingError()
                if pre_issue_check is not None:
                    await pre_issue_check(session)
                row = (
                    await session.execute(
                        select(FormalObject).where(
                            FormalObject.connection_id == locator.connection_id,
                            FormalObject.bucket == locator.bucket,
                            FormalObject.object_key == locator.key,
                        )
                    )
                ).scalar_one_or_none()
                if row is None or row.state not in {"stored", "orphaned"} or not same_connection(row, current):
                    return None
                row.state = "stored"
                row.next_attempt_at = None
                existing_ref = (
                    await session.execute(
                        select(FormalObjectRef).where(
                            FormalObjectRef.object_id == row.id,
                            FormalObjectRef.holder_kind == "task",
                            FormalObjectRef.holder_id == holder_key.removeprefix(TASK_HOLDER_PREFIX),
                            FormalObjectRef.content_version_id == ref_version_id,
                            FormalObjectRef.state == REF_ACTIVE,
                        )
                    )
                ).scalar_one_or_none()
                if existing_ref is None:
                    session.add(
                        FormalObjectRef(
                            object_id=row.id,
                            holder_kind="task",
                            holder_id=holder_key.removeprefix(TASK_HOLDER_PREFIX),
                            content_version_id=ref_version_id,
                            state=REF_ACTIVE,
                            created_at=prepared_at,
                            updated_at=prepared_at,
                        )
                    )
                else:
                    existing_ref.updated_at = prepared_at
                lease = ExternalImageLease(
                    lease_id=lease_id,
                    holder_kind=holder_kind,
                    holder_id=holder_id,
                    holder_key=holder_key,
                    purpose=purpose,
                    mode="formal_object",
                    content_version_id=ref_version_id,
                    content_digest=digest,
                    file_ext=file_ext,
                    content_type=content_type,
                    size_bytes=row.size,
                    connection_id=current.id,
                    bucket=current.bucket,
                    object_key=locator.key,
                    state="preparing",
                    created_at=prepared_at,
                    updated_at=prepared_at,
                )
                session.add(lease)
                await session.commit()
                lease_pk = lease.id
                size_bytes = row.size
                config = config_from_connection(current)

            client = ObjectStorageClient(config)
            signed_at = now or utc_now()
            expires_at = signed_at + ttl
            url = await client.presign_get(locator.key, expires_seconds=int(ttl.total_seconds()))

            async with session_factory() as session:
                stored_lease = await session.get(ExternalImageLease, lease_pk)
                if stored_lease is not None:
                    stored_lease.state = "active"
                    stored_lease.signed_at = signed_at
                    stored_lease.expires_at = expires_at
                    stored_lease.updated_at = signed_at
                    await session.commit()

            return IssuedExternalImageUrl(
                lease_id=lease_id,
                holder_key=holder_key,
                mode="formal_object",
                url=url,
                expires_at=expires_at,
                content_digest=digest,
                size_bytes=size_bytes,
            )

    return await run_noninterruptible_async(_run())


async def _issue_s3_relay(
    session_factory: AsyncSessionFactory,
    *,
    expected_conn: ObjectStorageConnection,
    source: FrozenImageSource,
    holder_kind: HolderKind,
    holder_id: str,
    holder_key: str,
    purpose: str,
    digest: str,
    file_ext: str,
    content_type: str,
    now: datetime | None,
    ttl: timedelta,
    pre_issue_check: Callable[[AsyncSession], Awaitable[None]] | None,
) -> IssuedExternalImageUrl:
    prepared_at = now or utc_now()
    data = await _load_verified_bytes(source, digest)
    lease_id = uuid.uuid4().hex
    link_id = int(holder_id) if holder_kind == "ingest" and holder_id.isdigit() else None

    async def _run() -> IssuedExternalImageUrl:
        async with connection_change_lock():
            async with session_factory() as session:
                current = await ObjectStorageConnectionRepository(session).get()
                if current is None or (current.id, current.endpoint, current.bucket) != (
                    expected_conn.id,
                    expected_conn.endpoint,
                    expected_conn.bucket,
                ):
                    raise ExternalImageConnectionChangedError()
                if current.relocating:
                    raise ObjectStorageRelocatingError()
                if pre_issue_check is not None:
                    await pre_issue_check(session)
                key = relay_object_key(file_ext, now=prepared_at)
                relay = RelayObject(
                    connection_id=current.id,
                    endpoint=current.endpoint,
                    bucket=current.bucket,
                    object_key=key,
                    link_id=link_id,
                    state="retained",
                    delete_attempts=0,
                    created_at=prepared_at,
                    updated_at=prepared_at,
                )
                session.add(relay)
                await session.flush()
                lease = ExternalImageLease(
                    lease_id=lease_id,
                    holder_kind=holder_kind,
                    holder_id=holder_id,
                    holder_key=holder_key,
                    purpose=purpose,
                    mode="s3_relay",
                    content_version_id=source.content_version_id,
                    content_digest=digest,
                    file_ext=file_ext,
                    content_type=content_type,
                    size_bytes=len(data),
                    connection_id=current.id,
                    bucket=current.bucket,
                    object_key=key,
                    relay_object_id=relay.id,
                    state="preparing",
                    created_at=prepared_at,
                    updated_at=prepared_at,
                )
                session.add(lease)
                await session.commit()
                relay_pk = relay.id
                lease_pk = lease.id
                config = config_from_connection(current)

            client = ObjectStorageClient(config)
            await client.put_bytes(key, data, content_type=content_type)
            signed_at = now or utc_now()
            expires_at = signed_at + ttl
            url = await client.presign_get(key, expires_seconds=int(ttl.total_seconds()))

            async with session_factory() as session:
                stored_relay = await session.get(RelayObject, relay_pk)
                if stored_relay is not None:
                    stored_relay.url_expires_at = expires_at
                    stored_relay.updated_at = signed_at
                stored_lease = await session.get(ExternalImageLease, lease_pk)
                if stored_lease is not None:
                    stored_lease.state = "active"
                    stored_lease.signed_at = signed_at
                    stored_lease.expires_at = expires_at
                    stored_lease.updated_at = signed_at
                await session.commit()

            return IssuedExternalImageUrl(
                lease_id=lease_id,
                holder_key=holder_key,
                mode="s3_relay",
                url=url,
                expires_at=expires_at,
                content_digest=digest,
                size_bytes=len(data),
            )

    return await run_noninterruptible_async(_run())


async def _issue_public_relay(
    session_factory: AsyncSessionFactory,
    *,
    source: FrozenImageSource,
    holder_kind: HolderKind,
    holder_id: str,
    holder_key: str,
    purpose: str,
    digest: str,
    file_ext: str,
    content_type: str,
    data_root: Path | None,
    now: datetime | None,
    ttl: timedelta,
    pre_issue_check: Callable[[AsyncSession], Awaitable[None]] | None,
) -> IssuedExternalImageUrl:
    prepared_at = now or utc_now()
    data = await _load_verified_bytes(source, digest)
    lease_id = uuid.uuid4().hex
    raw_token = secrets.token_urlsafe(32)
    token_sha256 = hashlib.sha256(raw_token.encode("ascii")).hexdigest()
    filename = f"{lease_id}{file_ext}"
    relay_dir = _resolve_relay_dir(data_root)

    async def _run() -> IssuedExternalImageUrl:
        async with session_factory() as session:
            if await ObjectStorageConnectionRepository(session).get() is not None:
                raise ExternalImageConnectionChangedError()
            public_base_url = await get_public_base_url(session)
            if public_base_url is None:
                raise ExternalImageSupplyUnavailableError()
            if pre_issue_check is not None:
                await pre_issue_check(session)
            lease = ExternalImageLease(
                lease_id=lease_id,
                holder_kind=holder_kind,
                holder_id=holder_id,
                holder_key=holder_key,
                purpose=purpose,
                mode="public_relay",
                content_version_id=source.content_version_id,
                content_digest=digest,
                file_ext=file_ext,
                content_type=content_type,
                size_bytes=len(data),
                connection_id=None,
                bucket=None,
                object_key=None,
                relay_object_id=None,
                local_relpath=filename,
                token_sha256=token_sha256,
                state="preparing",
                created_at=prepared_at,
                updated_at=prepared_at,
            )
            session.add(lease)
            await session.commit()
            lease_pk = lease.id

        try:
            await run_sync_transaction(_write_frozen_relay_file, relay_dir, filename, data)
        except BaseException:
            await _remove_frozen_relay_file(relay_dir, filename)
            async with session_factory() as session:
                failed_lease = await session.get(ExternalImageLease, lease_pk)
                if failed_lease is not None:
                    failed_lease.state = "cleaned"
                    failed_lease.cleaned_at = prepared_at
                    failed_lease.updated_at = prepared_at
                    await session.commit()
            raise

        async with connection_change_lock(), session_factory() as session:
            if await ObjectStorageConnectionRepository(session).get() is not None:
                await _remove_frozen_relay_file(relay_dir, filename)
                failed_lease = await session.get(ExternalImageLease, lease_pk)
                if failed_lease is not None:
                    failed_lease.state = "cleaned"
                    failed_lease.cleaned_at = prepared_at
                    failed_lease.updated_at = prepared_at
                    await session.commit()
                raise ExternalImageConnectionChangedError()
            current_public_base_url = await get_public_base_url(session)
            if current_public_base_url is None:
                await _remove_frozen_relay_file(relay_dir, filename)
                failed_lease = await session.get(ExternalImageLease, lease_pk)
                if failed_lease is not None:
                    failed_lease.state = "cleaned"
                    failed_lease.cleaned_at = prepared_at
                    failed_lease.updated_at = prepared_at
                    await session.commit()
                raise ExternalImageSupplyUnavailableError()
            stored_lease = await session.get(ExternalImageLease, lease_pk)
            if stored_lease is None or stored_lease.state != "preparing":
                await _remove_frozen_relay_file(relay_dir, filename)
                raise ExternalImageSupplyUnavailableError()
            signed_at = now or utc_now()
            expires_at = signed_at + ttl
            stored_lease.state = "active"
            stored_lease.signed_at = signed_at
            stored_lease.expires_at = expires_at
            stored_lease.updated_at = signed_at
            await session.commit()

        url = f"{current_public_base_url}{PUBLIC_RELAY_ROUTE_PREFIX}/{filename}?token={raw_token}"
        return IssuedExternalImageUrl(
            lease_id=lease_id,
            holder_key=holder_key,
            mode="public_relay",
            url=url,
            expires_at=expires_at,
            content_digest=digest,
            size_bytes=len(data),
        )

    return await run_noninterruptible_async(_run())


async def issue_external_image_url(
    session_factory: AsyncSessionFactory,
    *,
    source: FrozenImageSource,
    holder_kind: HolderKind,
    holder_id: str | int,
    purpose: str | None = None,
    data_root: Path | None = None,
    now: datetime | None = None,
    ttl: timedelta = RELAY_URL_TTL,
    pre_issue_check: Callable[[AsyncSession], Awaitable[None]] | None = None,
) -> IssuedExternalImageUrl:
    """为单张冻结图片签发外部取图 URL，并持久化对应租约。

    优先级：
    1. 已配置对象存储时走对象存储预签名（正式对象直签 GET=0/PUT=0，否则上传中转副本）；故障或收敛时直接报错，
       绝不静默降级到实例公网回源。
    2. 未配置对象存储且已显式配置实例公网访问地址时走单文件短时回源链接。
    3. 两者均未配置时抛出 :class:`ExternalImageSupplyUnavailableError`。
    """
    holder_key = format_holder_key(holder_kind, holder_id)
    raw_holder_id = str(holder_id).strip()
    resolved_purpose = purpose or PURPOSE_BY_HOLDER_KIND[holder_kind]
    if resolved_purpose not in VALID_LEASE_PURPOSES:
        raise ValueError(f"unsupported lease purpose: {resolved_purpose!r}")
    digest = _validate_digest(source.content_digest)
    file_ext = _normalize_file_ext(source.file_ext)
    content_type = IMAGE_CONTENT_TYPES[file_ext]

    async with session_factory() as session:
        connection = await ObjectStorageConnectionRepository(session).get()
        public_base_url = await get_public_base_url(session) if connection is None else None

    if connection is not None:
        if connection.relocating:
            raise ObjectStorageRelocatingError()
        formal_issued = await _try_issue_formal_object(
            session_factory,
            expected_conn=connection,
            source=source,
            holder_kind=holder_kind,
            holder_id=raw_holder_id,
            holder_key=holder_key,
            purpose=resolved_purpose,
            digest=digest,
            file_ext=file_ext,
            content_type=content_type,
            now=now,
            ttl=ttl,
            pre_issue_check=pre_issue_check,
        )
        if formal_issued is not None:
            return formal_issued
        return await _issue_s3_relay(
            session_factory,
            expected_conn=connection,
            source=source,
            holder_kind=holder_kind,
            holder_id=raw_holder_id,
            holder_key=holder_key,
            purpose=resolved_purpose,
            digest=digest,
            file_ext=file_ext,
            content_type=content_type,
            now=now,
            ttl=ttl,
            pre_issue_check=pre_issue_check,
        )

    if public_base_url is not None:
        return await _issue_public_relay(
            session_factory,
            source=source,
            holder_kind=holder_kind,
            holder_id=raw_holder_id,
            holder_key=holder_key,
            purpose=resolved_purpose,
            digest=digest,
            file_ext=file_ext,
            content_type=content_type,
            data_root=data_root,
            now=now,
            ttl=ttl,
            pre_issue_check=pre_issue_check,
        )

    raise ExternalImageSupplyUnavailableError()


async def verify_and_read_public_relay(
    session: AsyncSession,
    *,
    filename: str,
    token: str | None,
    data_root: Path | None = None,
    now: datetime | None = None,
) -> tuple[Literal["ok", "disabled", "denied"], PublicRelayPayload | None]:
    """校验实例公网单文件回源凭证并读取冻结字节。

    完全独立于 ``AUTH_ENABLED``、登录 Cookie 与 ``verify_download_token``：即使关闭登录认证也必须严格核验
    高熵随机 token 摘要、租约标识、冻结内容摘要、用途与到期时间。
    """
    now = now or utc_now()
    if await get_public_base_url(session) is None:
        return "disabled", None
    match = _PUBLIC_RELAY_FILENAME_RE.fullmatch(filename)
    if match is None:
        return "denied", None
    if (
        not token
        or len(token) > _MAX_TOKEN_LENGTH
        or not token.isascii()
        or any(ord(ch) <= 32 or ord(ch) == 127 for ch in token)
    ):
        return "denied", None

    lease_id, ext_no_dot = match.group(1), match.group(2)
    expected_ext = f".{ext_no_dot}"
    provided_sha256 = hashlib.sha256(token.encode("ascii")).hexdigest()

    lease = (
        await session.execute(select(ExternalImageLease).where(ExternalImageLease.lease_id == lease_id))
    ).scalar_one_or_none()
    if lease is None:
        return "denied", None
    if (
        lease.mode != "public_relay"
        or lease.state != "active"
        or lease.purpose not in VALID_LEASE_PURPOSES
        or lease.file_ext != expected_ext
        or lease.local_relpath != filename
        or not lease.token_sha256
        or lease.expires_at is None
    ):
        return "denied", None
    if not hmac.compare_digest(provided_sha256, lease.token_sha256):
        return "denied", None
    if now >= _aware(lease.expires_at):
        return "denied", None

    relay_dir = _resolve_relay_dir(data_root)
    data = await asyncio.to_thread(_read_frozen_relay_file, relay_dir, filename)
    if data is None:
        return "denied", None
    actual_digest = await asyncio.to_thread(lambda b: hashlib.sha256(b).hexdigest(), data)
    if not hmac.compare_digest(actual_digest, lease.content_digest):
        logger.warning("公网回源冻结文件摘要不匹配，拒绝提供 lease_id=%s", lease.lease_id)
        return "denied", None

    content_type = (
        lease.content_type if lease.content_type in IMAGE_CONTENT_TYPES.values() else "application/octet-stream"
    )
    return "ok", PublicRelayPayload(
        lease_id=lease.lease_id,
        data=data,
        content_type=content_type,
        content_digest=lease.content_digest,
        size_bytes=len(data),
    )


async def mark_lease_outcome(
    session_factory: AsyncSessionFactory,
    *,
    outcome: LeaseOutcome,
    holder_key: str | None = None,
    lease_ids: Sequence[str] | None = None,
    now: datetime | None = None,
) -> int:
    """记录外部提交的结果状态，驱动租约保留期判定。

    - ``rejected`` / ``settled``：自签发满 1 小时后可清理；
    - ``ambiguous``：提交结果不明，保留至链接过期后 1 小时兜底清理。
    """
    if holder_key is None and not lease_ids:
        raise ValueError("mark_lease_outcome requires holder_key or lease_ids")
    now = now or utc_now()
    conditions: list[Any] = [ExternalImageLease.state.in_(_ACTIVE_LEASE_STATES)]
    if holder_key is not None:
        conditions.append(ExternalImageLease.holder_key == holder_key)
    if lease_ids:
        conditions.append(ExternalImageLease.lease_id.in_(list(lease_ids)))
    async with session_factory() as session:
        result = await session.execute(
            update(ExternalImageLease).where(*conditions).values(outcome=outcome, outcome_at=now, updated_at=now)
        )
        await session.commit()
        return int(getattr(result, "rowcount", 0) or 0)


def lease_deletable_at(lease: ExternalImageLease, link: ProviderAssetLink | None = None) -> datetime:
    """统一外部取图租约的最早可清理时间（见 ADR 0028）。"""
    return external_lease_deletable_at(lease, link)


async def _load_ingest_link(session: AsyncSession, lease: ExternalImageLease) -> ProviderAssetLink | None:
    if lease.holder_kind != "ingest" or not lease.holder_id.isdigit():
        return None
    return await session.get(ProviderAssetLink, int(lease.holder_id))


async def _sweep_public_relay_leases(
    session_factory: AsyncSessionFactory,
    *,
    relay_dir: Path,
    now: datetime,
) -> int:
    async with session_factory() as session:
        rows = list(
            (
                await session.execute(
                    select(ExternalImageLease)
                    .where(
                        ExternalImageLease.mode == "public_relay",
                        ExternalImageLease.state.in_(_ACTIVE_LEASE_STATES),
                    )
                    .order_by(ExternalImageLease.id)
                )
            ).scalars()
        )
        due_ids: list[int] = []
        for lease in rows:
            if lease.next_attempt_at is not None and _aware(lease.next_attempt_at) > now:
                continue
            link = await _load_ingest_link(session, lease)
            if lease_deletable_at(lease, link) <= now:
                due_ids.append(lease.id)

    deleted = 0
    for lease_pk in due_ids:
        async with connection_change_lock(), session_factory() as session:
            lease = await session.get(ExternalImageLease, lease_pk)
            if lease is None or lease.mode != "public_relay" or lease.state not in _ACTIVE_LEASE_STATES:
                continue
            link = await _load_ingest_link(session, lease)
            if lease_deletable_at(lease, link) > now:
                continue
            relpath = lease.local_relpath
            other_active = 0
            if relpath:
                other_active = int(
                    (
                        await session.execute(
                            select(func.count())
                            .select_from(ExternalImageLease)
                            .where(
                                ExternalImageLease.id != lease.id,
                                ExternalImageLease.mode == "public_relay",
                                ExternalImageLease.local_relpath == relpath,
                                ExternalImageLease.state.in_(_ACTIVE_LEASE_STATES),
                            )
                        )
                    ).scalar_one()
                )
            if relpath and other_active == 0:
                lease.cleanup_attempts += 1
                try:
                    await _remove_frozen_relay_file(relay_dir, relpath)
                except OSError as exc:
                    lease.last_error = f"os_error:{type(exc).__name__}"[:128]
                    lease.next_attempt_at = now + _retry_delay(lease.cleanup_attempts)
                    lease.updated_at = now
                    await session.commit()
                    continue
            lease.state = "cleaned"
            lease.cleaned_at = now
            lease.next_attempt_at = None
            lease.last_error = None
            lease.updated_at = now
            await session.commit()
            deleted += 1
    return deleted


async def _sweep_formal_object_leases(
    session_factory: AsyncSessionFactory,
    *,
    now: datetime,
) -> tuple[int, int]:
    async with session_factory() as session:
        rows = list(
            (
                await session.execute(
                    select(ExternalImageLease)
                    .where(
                        ExternalImageLease.mode == "formal_object",
                        ExternalImageLease.state.in_(_ACTIVE_LEASE_STATES),
                    )
                    .order_by(ExternalImageLease.id)
                )
            ).scalars()
        )
        due_ids: list[int] = []
        for lease in rows:
            if lease.next_attempt_at is not None and _aware(lease.next_attempt_at) > now:
                continue
            link = await _load_ingest_link(session, lease)
            if lease_deletable_at(lease, link) <= now:
                due_ids.append(lease.id)

    refs_released = 0
    objects_deleted = 0
    for lease_pk in due_ids:
        async with session_factory() as session:
            preview = await session.get(ExternalImageLease, lease_pk)
            if preview is None or preview.mode != "formal_object" or preview.state not in _ACTIVE_LEASE_STATES:
                continue
            lock_key = preview.object_key

        collect_object_ids: list[int] = []
        if lock_key:
            async with connection_change_lock(), object_key_lock(lock_key), session_factory() as session:
                lease = await session.get(ExternalImageLease, lease_pk)
                if lease is None or lease.mode != "formal_object" or lease.state not in _ACTIVE_LEASE_STATES:
                    continue
                link = await _load_ingest_link(session, lease)
                if lease_deletable_at(lease, link) > now:
                    continue
                if lease.connection_id is not None and lease.bucket and lease.object_key:
                    holder_key = lease.holder_key
                    ref_cv_id = lease.content_version_id or lease.lease_id
                    other_active = int(
                        (
                            await session.execute(
                                select(func.count())
                                .select_from(ExternalImageLease)
                                .where(
                                    ExternalImageLease.id != lease.id,
                                    ExternalImageLease.mode == "formal_object",
                                    ExternalImageLease.holder_key == holder_key,
                                    ExternalImageLease.connection_id == lease.connection_id,
                                    ExternalImageLease.bucket == lease.bucket,
                                    ExternalImageLease.object_key == lease.object_key,
                                    ExternalImageLease.content_version_id == ref_cv_id,
                                    ExternalImageLease.state.in_(_ACTIVE_LEASE_STATES),
                                )
                            )
                        ).scalar_one()
                    )
                    if other_active == 0:
                        formal_row = (
                            await session.execute(
                                select(FormalObject).where(
                                    FormalObject.connection_id == lease.connection_id,
                                    FormalObject.bucket == lease.bucket,
                                    FormalObject.object_key == lease.object_key,
                                )
                            )
                        ).scalar_one_or_none()
                        if formal_row is not None:
                            refs = (
                                await session.execute(
                                    select(FormalObjectRef).where(
                                        FormalObjectRef.object_id == formal_row.id,
                                        FormalObjectRef.holder_kind == "task",
                                        FormalObjectRef.holder_id == holder_key.removeprefix(TASK_HOLDER_PREFIX),
                                        FormalObjectRef.content_version_id == ref_cv_id,
                                        FormalObjectRef.state == REF_ACTIVE,
                                    )
                                )
                            ).scalars()
                            for ref in refs:
                                await session.delete(ref)
                            collect_object_ids.append(formal_row.id)
                lease.state = "cleaned"
                lease.cleaned_at = now
                lease.next_attempt_at = None
                lease.last_error = None
                lease.updated_at = now
                await session.commit()
                refs_released += 1
        else:
            async with session_factory() as session:
                lease = await session.get(ExternalImageLease, lease_pk)
                if lease is None or lease.mode != "formal_object" or lease.state not in _ACTIVE_LEASE_STATES:
                    continue
                link = await _load_ingest_link(session, lease)
                if lease_deletable_at(lease, link) > now:
                    continue
                lease.state = "cleaned"
                lease.cleaned_at = now
                lease.next_attempt_at = None
                lease.last_error = None
                lease.updated_at = now
                await session.commit()
                refs_released += 1

        if collect_object_ids:
            objects_deleted += await collect_unreferenced_objects(collect_object_ids, session_factory)

    return refs_released, objects_deleted


async def _sweep_orphan_s3_relay_leases(
    session_factory: AsyncSessionFactory,
    *,
    now: datetime,
) -> None:
    """清理关联的 ``RelayObject`` 已被删除或缺失的 ``s3_relay`` 租约记录。"""
    async with session_factory() as session:
        rows = list(
            (
                await session.execute(
                    select(ExternalImageLease).where(
                        ExternalImageLease.mode == "s3_relay",
                        ExternalImageLease.state.in_(_ACTIVE_LEASE_STATES),
                    )
                )
            ).scalars()
        )
        changed = False
        for lease in rows:
            relay = await session.get(RelayObject, lease.relay_object_id) if lease.relay_object_id is not None else None
            if relay is None or relay.state == "deleted":
                lease.state = "cleaned"
                lease.cleaned_at = now
                lease.updated_at = now
                changed = True
        if changed:
            await session.commit()


async def sweep_external_image_leases(
    session_factory: AsyncSessionFactory,
    *,
    data_root: Path | None = None,
    now: datetime | None = None,
) -> ExternalLeaseSweepStats:
    """清理到期的全部外部取图租约（S3 中转副本、正式对象保护引用与公网回源冻结副本）。"""
    now = now or utc_now()
    s3_deleted = await sweep_relay_objects(session_factory, now=now)
    await _sweep_orphan_s3_relay_leases(session_factory, now=now)
    refs_released, objects_deleted = await _sweep_formal_object_leases(session_factory, now=now)
    public_deleted = await _sweep_public_relay_leases(
        session_factory,
        relay_dir=await asyncio.to_thread(_resolve_relay_dir, data_root),
        now=now,
    )
    return ExternalLeaseSweepStats(
        s3_relays_deleted=s3_deleted,
        formal_refs_released=refs_released,
        formal_objects_deleted=objects_deleted,
        public_relays_deleted=public_deleted,
    )


_MIME_TO_IMAGE_EXT: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}


def _resolve_local_image_ext(path: Path, data: bytes) -> str:
    from lib.backends.data_uri import image_mime_from_bytes

    mime = image_mime_from_bytes(data)
    if mime is not None and mime in _MIME_TO_IMAGE_EXT:
        return _MIME_TO_IMAGE_EXT[mime]
    suffix = path.suffix.lower()
    if suffix in IMAGE_CONTENT_TYPES:
        return suffix
    return ".png"


def _build_local_frozen_source_from_bytes(path: Path, data: bytes, digest: str) -> FrozenImageSource:
    return FrozenImageSource(
        content_digest=digest,
        file_ext=_resolve_local_image_ext(path, data),
        inline_bytes=data,
    )


def _build_local_frozen_source(path: Path) -> FrozenImageSource:
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    return _build_local_frozen_source_from_bytes(path, data, digest)


async def _load_remote_or_local_bytes(
    locator: ObjectLocator,
    path: Path,
    session_factory: AsyncSessionFactory,
) -> bytes:
    from lib.material.work_files import fetch_object_content

    if await asyncio.to_thread(path.is_file):
        return await asyncio.to_thread(path.read_bytes)
    return await fetch_object_content(locator, session_factory=session_factory)


def _resolve_frozen_source_sync(
    path: Path,
    session_factory: AsyncSessionFactory,
) -> FrozenImageSource:
    from lib.backends.input_limits import reference_image_source_path
    from lib.material.frozen_images import load_frozen_image_bytes, lookup_frozen_image_descriptor
    from lib.material.storage import normalize_media_extension
    from lib.material.work_files import find_remote_work_file

    descriptor = lookup_frozen_image_descriptor(path)
    if descriptor is not None:
        return FrozenImageSource(
            content_digest=descriptor.content_digest,
            file_ext=descriptor.extension,
            content_version_id=descriptor.content_version_id,
            formal_locator=descriptor.formal_locator,
            load_bytes=lambda d=descriptor: load_frozen_image_bytes(d, session_factory=session_factory),
        )

    direct = find_remote_work_file(path)
    if direct is not None:
        _project_path, work_file = direct
        ext = work_file.extension or Path(work_file.path).suffix.lower()
        file_ext = normalize_media_extension(ext) if ext in IMAGE_CONTENT_TYPES else ".png"
        return FrozenImageSource(
            content_digest=work_file.digest,
            file_ext=file_ext,
            content_version_id=work_file.content_version_id,
            formal_locator=work_file.stored,
            load_bytes=lambda loc=work_file.stored, p=path: _load_remote_or_local_bytes(loc, p, session_factory),
        )

    original = reference_image_source_path(path)
    if original != path and path.is_file():
        data = path.read_bytes()
        frozen_digest = hashlib.sha256(data).hexdigest()
        remote = find_remote_work_file(original)
        if remote is not None:
            _project_path, work_file = remote
            if hmac.compare_digest(work_file.digest, frozen_digest):
                ext = work_file.extension or Path(work_file.path).suffix.lower()
                file_ext = normalize_media_extension(ext) if ext in IMAGE_CONTENT_TYPES else ".png"
                return FrozenImageSource(
                    content_digest=frozen_digest,
                    file_ext=file_ext,
                    content_version_id=work_file.content_version_id,
                    formal_locator=work_file.stored,
                    inline_bytes=data,
                )
        return _build_local_frozen_source_from_bytes(path, data, frozen_digest)

    return _build_local_frozen_source(path)


async def resolve_frozen_image_source_for_path(
    path: Path,
    *,
    session_factory: AsyncSessionFactory,
) -> FrozenImageSource:
    """将图片路径解析为 :class:`FrozenImageSource`；远端正式对象不读本地字节，直签满足 ``GET=0, PUT=0``。"""
    return await asyncio.to_thread(_resolve_frozen_source_sync, path, session_factory)


class _DeclarativeExternalImageSupplyAdapter:
    async def ensure_ready(self, session_factory: AsyncSessionFactory) -> None:
        async with session_factory() as session:
            await ensure_external_image_supply_ready(session)

    async def issue_url_for_path(
        self,
        session_factory: AsyncSessionFactory,
        *,
        path: Path,
        holder_kind: HolderKind,
        holder_id: str,
        data_root: Path | None,
    ) -> tuple[str, str]:
        source = await resolve_frozen_image_source_for_path(path, session_factory=session_factory)
        issued = await issue_external_image_url(
            session_factory,
            source=source,
            holder_kind=holder_kind,
            holder_id=holder_id,
            data_root=data_root,
        )
        return issued.url, issued.lease_id

    async def mark_outcome(
        self,
        session_factory: AsyncSessionFactory,
        *,
        lease_ids: Sequence[str],
        outcome: LeaseOutcome,
    ) -> None:
        await mark_lease_outcome(session_factory, lease_ids=lease_ids, outcome=outcome)


def _register_declarative_supply_adapter() -> None:
    from lib.backends.external_image_inputs import install_external_image_supply_adapter

    install_external_image_supply_adapter(_DeclarativeExternalImageSupplyAdapter())


_register_declarative_supply_adapter()


__all__ = [
    "EXTERNAL_FETCH_HOLDER_PREFIXES",
    "HOLDER_KINDS",
    "INGEST_HOLDER_PREFIX",
    "PUBLIC_BASE_URL_SETTING",
    "PUBLIC_RELAY_PING_PATH",
    "PUBLIC_RELAY_ROUTE_PREFIX",
    "PURPOSE_BY_HOLDER_KIND",
    "TASK_HOLDER_PREFIX",
    "TRIAL_RUN_HOLDER_PREFIX",
    "VALID_LEASE_PURPOSES",
    "ExternalImageConnectionChangedError",
    "ExternalImageContentMismatchError",
    "ExternalImageSupplyStatus",
    "ExternalImageSupplyUnavailableError",
    "ExternalLeaseSweepStats",
    "FrozenImageSource",
    "HolderKind",
    "IssuedExternalImageUrl",
    "LeaseMode",
    "LeaseOutcome",
    "PublicBaseUrlInvalidError",
    "PublicRelayPayload",
    "SupplyMode",
    "active_public_relay_lease_count",
    "ensure_external_image_supply_ready",
    "format_holder_key",
    "get_external_image_supply_status",
    "get_public_base_url",
    "is_external_fetch_holder",
    "is_external_fetch_holder_expr",
    "issue_external_image_url",
    "lease_deletable_at",
    "mark_lease_outcome",
    "normalize_optional_public_base_url",
    "normalize_public_base_url",
    "set_public_base_url",
    "sweep_external_image_leases",
    "verify_and_read_public_relay",
]
