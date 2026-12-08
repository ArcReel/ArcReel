"""Portable SQLite/PostgreSQL search index table derived from Markdown LLM Wiki memory files."""

from datetime import datetime

from sqlalchemy import JSON, BigInteger, DateTime, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from lib.db.base import Base


class AgentMemorySearchDoc(Base):
    """Derived searchable snapshot of one Markdown memory page (rebuildable from disk at any time)."""

    __tablename__ = "agent_memory_search_docs"

    scope_kind: Mapped[str] = mapped_column(String, primary_key=True)
    scope_key: Mapped[str] = mapped_column(String, primary_key=True)
    filename: Mapped[str] = mapped_column(String, primary_key=True)
    mtime_ns: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content_sha256: Mapped[str] = mapped_column(String, nullable=False, default="")
    title: Mapped[str] = mapped_column(String, nullable=False, default="")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    memory_type: Mapped[str | None] = mapped_column(String, nullable=True)
    wiki_links_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list, server_default=text("'[]'"))
    body_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    search_blob: Mapped[str] = mapped_column(Text, nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (Index("ix_agent_memory_search_docs_scope", "scope_kind", "scope_key"),)
