from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, Float, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from lib.db.base import Base, TimestampMixin


class GlobalMaterial(TimestampMixin, Base):
    __tablename__ = "global_materials"
    __table_args__ = (
        Index("ix_global_materials_media_type_created_at", "media_type", "created_at"),
        Index("ix_global_materials_favorite_created_at", "favorite", "created_at"),
        Index("ix_global_materials_source_kind", "source_kind"),
        Index("idx_global_materials_created_id", "created_at", "id"),
        Index("idx_global_materials_updated_id", "updated_at", "id"),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True)
    media_type: Mapped[str] = mapped_column(String, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    favorite: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    relative_path: Mapped[str] = mapped_column(Text, nullable=False)
    extension: Mapped[str] = mapped_column(String, nullable=False)
    content_version_id: Mapped[str] = mapped_column(String, nullable=False)
    content_digest: Mapped[str] = mapped_column(String, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    storage: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    has_audio: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    loudness_lufs: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_kind: Mapped[str] = mapped_column(String, nullable=False)
    source_detail: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    generation_params: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    created_by_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
