"""Portable SQLite/PostgreSQL search index table derived from Markdown LLM Wiki memory files."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from lib.db.base import Base


class AgentMemorySearchDoc(Base):
    """Derived searchable snapshot of one Markdown memory page (rebuildable from disk at any time)."""

    __tablename__ = "agent_memory_search_docs"

    scope_kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    scope_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    filename: Mapped[str] = mapped_column(String(128), primary_key=True)
    mtime_ns: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    title: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    memory_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    wiki_links_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    body_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    search_blob: Mapped[str] = mapped_column(Text, nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (Index("ix_agent_memory_search_docs_scope", "scope_kind", "scope_key"),)
