"""Portable SQLite & PostgreSQL full-text search index for dual-scope LLM Wiki memory.

Markdown files on disk remain the sole source of truth. The ``agent_memory_search_docs`` table is
a derived, rebuildable index that uses only ANSI-portable SQLAlchemy expressions (no SQLite FTS5
or database-specific extensions) and automatically reconciles against disk on search, write,
delete, clear, and project-trash restore.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import Select, and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from lib.agent.agent_memory_paths import project_memory_dir
from lib.agent.agent_memory_store import (
    AgentMemoryStore,
    expand_wiki_link_targets,
    extract_memory_title,
    extract_wiki_links,
    parse_memory_frontmatter,
)
from lib.db import async_session_factory
from lib.db.engine import AsyncSessionFactory
from lib.db.models.agent_memory_search import AgentMemorySearchDoc
from lib.generation.generation_admission import admission_file_lock

logger = logging.getLogger(__name__)

MemoryScopeKind = Literal["user", "project"]

_SNIPPET_MAX_CHARS = 220
_TOKEN_SPLIT_RE = re.compile(r"[\s,;:!?，。；：！？/\\|()\[\]{}<>\"'`]+")


@dataclass(frozen=True, slots=True)
class _DiskMemorySnapshot:
    filename: str
    mtime_ns: int
    size_bytes: int
    content_sha256: str
    title: str
    description: str
    memory_type: str | None
    wiki_links: tuple[str, ...]
    body_text: str
    search_blob: str
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class MemorySearchHit:
    filename: str
    title: str
    description: str | None
    memory_type: str | None
    score: float
    line: int
    snippet: str
    links: tuple[str, ...]
    modified_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "filename": self.filename,
            "title": self.title,
            "description": self.description,
            "memory_type": self.memory_type,
            "score": round(self.score, 4),
            "line": self.line,
            "snippet": self.snippet,
            "links": list(self.links),
            "modified_at": self.modified_at,
        }


@dataclass(frozen=True, slots=True)
class MemorySearchResult:
    query: str
    hits: tuple[MemorySearchHit, ...]
    indexed_files: int
    rebuilt: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "hits": [hit.to_dict() for hit in self.hits],
            "indexed_files": self.indexed_files,
            "rebuilt": self.rebuilt,
        }


def tokenize_query(query: str) -> list[str]:
    """Normalize a search query into unique lowercased terms preserving CJK phrases and ASCII words."""
    normalized = expand_wiki_link_targets(query).strip().lower()
    if not normalized:
        return []
    raw_terms = [part for part in _TOKEN_SPLIT_RE.split(normalized) if part]
    if not raw_terms:
        return [normalized]
    seen: set[str] = set()
    terms: list[str] = []
    for term in raw_terms:
        if term not in seen:
            seen.add(term)
            terms.append(term)
    return terms


def build_search_statement(
    scope_kind: MemoryScopeKind,
    scope_key: str,
    terms: Sequence[str],
    *,
    require_all: bool = True,
) -> Select[tuple[AgentMemorySearchDoc]]:
    """Build a portable SQLite/PostgreSQL SQLAlchemy select statement for memory search."""
    base_predicates = [
        AgentMemorySearchDoc.scope_kind == scope_kind,
        AgentMemorySearchDoc.scope_key == scope_key,
    ]
    clean_terms = [term.strip().lower() for term in terms if term.strip()]
    if clean_terms:
        term_clauses = [
            func.lower(AgentMemorySearchDoc.search_blob).contains(term, autoescape=True) for term in clean_terms
        ]
        base_predicates.append(and_(*term_clauses) if require_all else or_(*term_clauses))
    return select(AgentMemorySearchDoc).where(and_(*base_predicates))


def _snapshot_markdown_files(directory: Path) -> dict[str, _DiskMemorySnapshot]:
    store = AgentMemoryStore(directory)
    snapshots: dict[str, _DiskMemorySnapshot] = {}
    for path in store.visible_paths():
        try:
            st = path.stat()
            raw = path.read_bytes()
        except OSError:
            continue
        text = raw.decode("utf-8", errors="replace").replace("\x00", "\ufffd")
        frontmatter = parse_memory_frontmatter(raw)
        title = extract_memory_title(path.name, text, frontmatter).replace("\x00", "\ufffd")
        description = (frontmatter.get("description") or "").replace("\x00", "\ufffd") if frontmatter else ""
        memory_type = frontmatter.get("type") if frontmatter else None
        wiki_links = tuple(extract_wiki_links(text))
        digest = hashlib.sha256(raw).hexdigest()
        search_blob = "\n".join(
            part
            for part in (
                path.name,
                title,
                description,
                " ".join(wiki_links),
                text,
            )
            if part
        ).lower()
        snapshots[path.name] = _DiskMemorySnapshot(
            filename=path.name,
            mtime_ns=st.st_mtime_ns,
            size_bytes=st.st_size,
            content_sha256=digest,
            title=title[:255],
            description=description,
            memory_type=memory_type,
            wiki_links=wiki_links,
            body_text=text,
            search_blob=search_blob,
            updated_at=datetime.fromtimestamp(st.st_mtime, UTC),
        )
    return snapshots


async def sync_memory_search_index(
    session: AsyncSession,
    *,
    scope_kind: MemoryScopeKind,
    scope_key: str,
    directory: Path,
    force_rebuild: bool = False,
) -> int:
    """Reconcile ``agent_memory_search_docs`` rows for one scope against its Markdown files on disk."""
    async with admission_file_lock("agent-memory-search", scope_kind, scope_key):
        snapshots = await asyncio.to_thread(_snapshot_markdown_files, directory)
        return await _reconcile_snapshots(session, scope_kind, scope_key, snapshots, force_rebuild=force_rebuild)


async def _reconcile_snapshots(
    session: AsyncSession,
    scope_kind: MemoryScopeKind,
    scope_key: str,
    snapshots: dict[str, _DiskMemorySnapshot],
    *,
    force_rebuild: bool,
) -> int:
    if force_rebuild:
        await session.execute(
            delete(AgentMemorySearchDoc).where(
                and_(
                    AgentMemorySearchDoc.scope_kind == scope_kind,
                    AgentMemorySearchDoc.scope_key == scope_key,
                )
            )
        )
        for snap in snapshots.values():
            session.add(_doc_from_snapshot(scope_kind, scope_key, snap))
        await session.commit()
        return len(snapshots)

    existing_rows = (
        (
            await session.execute(
                select(AgentMemorySearchDoc).where(
                    and_(
                        AgentMemorySearchDoc.scope_kind == scope_kind,
                        AgentMemorySearchDoc.scope_key == scope_key,
                    )
                )
            )
        )
        .scalars()
        .all()
    )
    existing_by_name = {row.filename: row for row in existing_rows}

    dirty = False
    stale_names = set(existing_by_name) - set(snapshots)
    if stale_names:
        await session.execute(
            delete(AgentMemorySearchDoc).where(
                and_(
                    AgentMemorySearchDoc.scope_kind == scope_kind,
                    AgentMemorySearchDoc.scope_key == scope_key,
                    AgentMemorySearchDoc.filename.in_(sorted(stale_names)),
                )
            )
        )
        dirty = True

    for filename, snap in snapshots.items():
        row = existing_by_name.get(filename)
        if row is None:
            session.add(_doc_from_snapshot(scope_kind, scope_key, snap))
            dirty = True
            continue
        if (
            row.content_sha256 != snap.content_sha256
            or row.mtime_ns != snap.mtime_ns
            or row.size_bytes != snap.size_bytes
        ):
            row.mtime_ns = snap.mtime_ns
            row.size_bytes = snap.size_bytes
            row.content_sha256 = snap.content_sha256
            row.title = snap.title
            row.description = snap.description
            row.memory_type = snap.memory_type
            row.wiki_links_json = json.dumps(list(snap.wiki_links), ensure_ascii=False)
            row.body_text = snap.body_text
            row.search_blob = snap.search_blob
            row.updated_at = snap.updated_at
            dirty = True

    if dirty:
        await session.commit()
    return len(snapshots)


def _doc_from_snapshot(
    scope_kind: MemoryScopeKind,
    scope_key: str,
    snap: _DiskMemorySnapshot,
) -> AgentMemorySearchDoc:
    return AgentMemorySearchDoc(
        scope_kind=scope_kind,
        scope_key=scope_key,
        filename=snap.filename,
        mtime_ns=snap.mtime_ns,
        size_bytes=snap.size_bytes,
        content_sha256=snap.content_sha256,
        title=snap.title,
        description=snap.description,
        memory_type=snap.memory_type,
        wiki_links_json=json.dumps(list(snap.wiki_links), ensure_ascii=False),
        body_text=snap.body_text,
        search_blob=snap.search_blob,
        updated_at=snap.updated_at,
    )


def _score_and_excerpt(doc: AgentMemorySearchDoc, phrase: str, terms: Sequence[str]) -> MemorySearchHit:
    filename_lower = doc.filename.lower()
    title_lower = doc.title.lower()
    desc_lower = doc.description.lower()
    body_lower = doc.body_text.lower()
    links_raw = _parse_links_json(doc.wiki_links_json)
    links_lower = " ".join(links_raw).lower()

    score = 0.0
    if phrase and phrase in doc.search_blob:
        score += 4.0
    if phrase and (phrase in filename_lower or phrase in title_lower):
        score += 3.0

    matched_terms = 0
    for term in terms:
        term_hits = 0
        if term in filename_lower:
            score += 3.0
            term_hits += 1
        if term in title_lower:
            score += 3.0
            term_hits += 1
        if term in desc_lower:
            score += 2.0
            term_hits += 1
        if term in links_lower:
            score += 1.5
            term_hits += 1
        body_count = body_lower.count(term)
        if body_count:
            score += min(body_count, 10) * 0.5
            term_hits += 1
        if term_hits:
            matched_terms += 1

    if terms:
        score += (matched_terms / len(terms)) * 2.0

    line_no, snippet = _extract_snippet(doc.body_text, phrase, terms)
    updated_at = doc.updated_at
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=UTC)
    return MemorySearchHit(
        filename=doc.filename,
        title=doc.title or doc.filename,
        description=doc.description or None,
        memory_type=doc.memory_type,
        score=score,
        line=line_no,
        snippet=snippet,
        links=links_raw,
        modified_at=updated_at.astimezone(UTC).isoformat(),
    )


def _parse_links_json(raw: str) -> tuple[str, ...]:
    try:
        loaded = json.loads(raw)
        if isinstance(loaded, list):
            return tuple(str(item) for item in loaded if isinstance(item, str) and item)
    except ValueError:
        pass
    return ()


def _extract_snippet(body: str, phrase: str, terms: Sequence[str]) -> tuple[int, str]:
    lines = body.splitlines()
    if not lines:
        return 1, ""
    best_idx = 0
    best_hits = -1
    for idx, line in enumerate(lines):
        low = line.lower()
        hits = 0
        if phrase and phrase in low:
            hits += 10
        hits += sum(1 for term in terms if term in low)
        if hits > best_hits:
            best_hits = hits
            best_idx = idx
            if phrase and phrase in low:
                break
    excerpt = lines[best_idx].strip()
    if not excerpt:
        for line in lines:
            if line.strip():
                excerpt = line.strip()
                break
    if len(excerpt) > _SNIPPET_MAX_CHARS:
        excerpt = excerpt[: _SNIPPET_MAX_CHARS - 1] + "…"
    return best_idx + 1, excerpt


async def search_memory_index(
    session: AsyncSession,
    *,
    scope_kind: MemoryScopeKind,
    scope_key: str,
    directory: Path,
    query: str,
    limit: int = 20,
    rebuild: bool = False,
) -> MemorySearchResult:
    """Sync/rebuild the derived index from Markdown and return ranked matches."""
    indexed_files = await sync_memory_search_index(
        session,
        scope_kind=scope_kind,
        scope_key=scope_key,
        directory=directory,
        force_rebuild=rebuild,
    )
    cleaned_query = query.strip()
    terms = tokenize_query(cleaned_query)
    if not terms:
        return MemorySearchResult(query=cleaned_query, hits=(), indexed_files=indexed_files, rebuilt=rebuild)

    bounded_limit = max(1, min(int(limit), 100))
    rows = list(
        (await session.execute(build_search_statement(scope_kind, scope_key, terms, require_all=True))).scalars()
    )
    full_matches = {row.filename for row in rows}
    if len(terms) > 1 and len(rows) < bounded_limit:
        partial_rows = (
            await session.execute(build_search_statement(scope_kind, scope_key, terms, require_all=False))
        ).scalars()
        rows.extend(row for row in partial_rows if row.filename not in full_matches)

    phrase = cleaned_query.lower()
    hits = [_score_and_excerpt(row, phrase, terms) for row in rows]
    hits.sort(key=lambda item: (item.filename not in full_matches, -item.score, item.filename))
    return MemorySearchResult(
        query=cleaned_query,
        hits=tuple(hits[:bounded_limit]),
        indexed_files=indexed_files,
        rebuilt=rebuild,
    )


async def sync_scope_with_factory(
    *,
    scope_kind: MemoryScopeKind,
    scope_key: str,
    directory: Path,
    session_factory: AsyncSessionFactory | None = None,
    force_rebuild: bool = False,
) -> int:
    factory = session_factory or async_session_factory
    async with factory() as session:
        return await sync_memory_search_index(
            session,
            scope_kind=scope_kind,
            scope_key=scope_key,
            directory=directory,
            force_rebuild=force_rebuild,
        )


async def search_scope_with_factory(
    *,
    scope_kind: MemoryScopeKind,
    scope_key: str,
    directory: Path,
    query: str,
    limit: int = 20,
    rebuild: bool = False,
    session_factory: AsyncSessionFactory | None = None,
) -> MemorySearchResult:
    factory = session_factory or async_session_factory
    async with factory() as session:
        return await search_memory_index(
            session,
            scope_kind=scope_kind,
            scope_key=scope_key,
            directory=directory,
            query=query,
            limit=limit,
            rebuild=rebuild,
        )


async def sync_project_memory_search_best_effort(
    project_name: str,
    project_dir: Path,
    *,
    session_factory: AsyncSessionFactory | None = None,
) -> None:
    try:
        await sync_scope_with_factory(
            scope_kind="project",
            scope_key=project_name,
            directory=project_memory_dir(project_dir),
            session_factory=session_factory,
        )
    except Exception as exc:
        logger.warning("同步项目记忆检索索引失败 project=%s error=%s", project_name, type(exc).__name__)


async def sync_user_memory_search_best_effort(
    user_id: str,
    directory: Path,
    *,
    session_factory: AsyncSessionFactory | None = None,
) -> None:
    try:
        await sync_scope_with_factory(
            scope_kind="user",
            scope_key=user_id,
            directory=directory,
            session_factory=session_factory,
        )
    except Exception as exc:
        logger.warning("同步用户记忆检索索引失败 user_id=%s error=%s", user_id, type(exc).__name__)


__all__ = [
    "MemoryScopeKind",
    "MemorySearchHit",
    "MemorySearchResult",
    "build_search_statement",
    "search_memory_index",
    "search_scope_with_factory",
    "sync_memory_search_index",
    "sync_project_memory_search_best_effort",
    "sync_scope_with_factory",
    "sync_user_memory_search_best_effort",
    "tokenize_query",
]
