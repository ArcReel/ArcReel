"""统一外部图片取图租约 ORM model（覆盖对象存储直签、对象存储中转与实例公网单文件回源）。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from lib.db.base import Base, TimestampMixin
from lib.db.models.object_storage import MAX_BUCKET_LENGTH


class ExternalImageLease(TimestampMixin, Base):
    """一次外部图片 URL 签发的持久租约记录，统一服务 ``ingest:``、``task:`` 与 ``trial_run:``。

    ``mode`` 区分三种承载方式：
    - ``formal_object``：直接为当前对象存储桶中已存在的正式对象签发限时预签名 GET URL（零下载、零二次上传），
      同步在 ``object_storage_formal_object_ref`` 登记保护引用；
    - ``s3_relay``：将本地图片上传到当前对象存储桶受管中转前缀并签发预签名 GET URL，关联 ``relay_object_id``；
    - ``public_relay``：在未配置对象存储且管理员显式配置实例公网访问地址时，将冻结字节写入数据根独立受管目录
      ``external_image_relay/``，数据库仅保存高熵随机凭证的 SHA-256 摘要（``token_sha256``），不存明文 token，
      且 ``connection_id`` 为空，不受对象存储连接处置影响。

    ``state``：``preparing``（落盘/上传前预登记）、``active``（已签发有效）、``cleaned``（已清理/释放引用）、
    ``abandoned``（旧对象存储桶脱离时放弃）。
    ``outcome``：``rejected``（外部提交确定被拒）、``settled``（外部受理并到达终态）、``ambiguous``（提交结果不明）
    或 ``None``（尚在进行中或重启孤儿）。
    """

    __tablename__ = "external_image_lease"
    __table_args__ = (
        Index("uq_external_image_lease_lease_id", "lease_id", unique=True),
        Index("ix_external_image_lease_holder_key", "holder_key"),
        Index("ix_external_image_lease_state_next", "state", "next_attempt_at"),
        Index("ix_external_image_lease_connection", "connection_id", "state"),
        Index("ix_external_image_lease_relay_object", "relay_object_id"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    lease_id: Mapped[str] = mapped_column(String(64), nullable=False)
    holder_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    holder_id: Mapped[str] = mapped_column(String(128), nullable=False)
    holder_key: Mapped[str] = mapped_column(String(160), nullable=False)
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    content_version_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    content_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    file_ext: Mapped[str] = mapped_column(String(16), nullable=False)
    content_type: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    connection_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bucket: Mapped[str | None] = mapped_column(String(MAX_BUCKET_LENGTH), nullable=True)
    object_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    relay_object_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    local_relpath: Mapped[str | None] = mapped_column(String(128), nullable=True)
    token_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="preparing")
    signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    outcome: Mapped[str | None] = mapped_column(String(16), nullable=True)
    outcome_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cleanup_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(128), nullable=True)
    cleaned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
