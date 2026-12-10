"""Portable SQLite/PostgreSQL LLM Wiki memory search and rebuild integration tests."""

import asyncio
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.exc import StatementError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lib.agent.agent_memory_search import (
    search_memory_index,
    sync_memory_search_index,
    sync_project_memory_search_best_effort,
    sync_user_memory_search_best_effort,
)
from lib.agent.agent_memory_store import (
    LEGACY_INDEX_FILENAME,
    WIKI_INDEX_FILENAME,
    WIKI_LOG_FILENAME,
    AgentMemoryStore,
    extract_wiki_links,
)
from lib.db import async_session_factory
from lib.db.models.agent_memory_search import AgentMemorySearchDoc
from lib.project import project_trash


async def test_search_indexes_normal_and_nul_pages(tmp_path: Path, async_session: AsyncSession) -> None:
    store = AgentMemoryStore(tmp_path / "memory")
    raw = (
        b'---\nname: "Front\\0Title"\ndescription: "Front\\0Description"\ntype: project\n---\n# Note\nprivate\x00entry'
    )
    store.write("note.md", raw)
    store.write("other.md", b"ordinary entry")
    assert (
        await sync_memory_search_index(async_session, scope_kind="user", scope_key="test", directory=store.directory)
        == 2
    )
    result = await search_memory_index(
        async_session, scope_kind="user", scope_key="test", directory=store.directory, query="entry"
    )
    assert {hit.filename for hit in result.hits} == {"note.md", "other.md"}
    note = next(hit for hit in result.hits if hit.filename == "note.md")
    assert "\x00" not in note.snippet + note.title + (note.description or "")
    assert store.read("note.md") == raw


def test_wiki_links_and_legacy_memory_md_compatibility(tmp_path: Path) -> None:
    store = AgentMemoryStore(tmp_path / "memory")
    store.write(LEGACY_INDEX_FILENAME, b"- [Tone](tone.md)\n")
    store.write(
        "tone.md",
        b"---\nname: Tone\ndescription: Short punchy lines\ntype: feedback\n---\nSee [[visual-style]] and [[pacing.md|Pacing]].\n",
    )

    overview = store.overview()
    assert overview["index"]["exists"] is True
    assert overview["index"]["filename"] == LEGACY_INDEX_FILENAME
    assert overview["files"][0]["links"] == ["visual-style", "pacing"]
    assert extract_wiki_links("[[alpha]] [[Alpha]] [[beta#sec|Beta]]") == ["alpha", "beta"]

    store.write(WIKI_INDEX_FILENAME, "- [[tone]] — Short punchy lines\n".encode())
    store.append(WIKI_LOG_FILENAME, b"- 2026-12-07 Ingest: added tone.md\n")
    store.append(WIKI_LOG_FILENAME, b"- 2026-12-07 Lint: verified links\n")

    upgraded = store.overview()
    assert upgraded["index"]["filename"] == WIKI_INDEX_FILENAME
    assert upgraded["log"]["exists"] is True
    assert upgraded["log"]["line_count"] == 2
    assert {item["name"] for item in upgraded["files"]} == {LEGACY_INDEX_FILENAME, "tone.md"}


async def test_search_rebuilds_and_tracks_manual_edits_and_project_trash_restore(
    tmp_path: Path, bound_db_factory
) -> None:
    project_dir = tmp_path / "demo"
    store = AgentMemoryStore.for_project(project_dir)
    store.write(WIKI_INDEX_FILENAME, "- [[visual-style]] — 水墨古风镜头规范\n".encode())
    store.write(
        "visual-style.md",
        (
            "---\nname: 视觉风格\ndescription: 水墨留白与低饱和青灰调\ntype: project\n---\n"
            "# 视觉风格\n\n采用水墨青灰调，关联 [[camera-rules]]。\n"
        ).encode(),
    )

    async with async_session_factory() as session:
        initial = await search_memory_index(
            session,
            scope_kind="project",
            scope_key="demo",
            directory=store.directory,
            query="水墨",
        )
        assert initial.indexed_files == 2
        assert [hit.filename for hit in initial.hits] == ["visual-style.md", WIKI_INDEX_FILENAME]
        assert initial.hits[0].links == ("camera-rules",)

        (store.directory / "visual-style.md").write_text(
            "---\nname: 视觉风格\ndescription: 赛博霓虹暗调\ntype: project\n---\n# 视觉风格\n\n改为赛博霓虹暗调。\n",
            encoding="utf-8",
        )
        after_manual = await search_memory_index(
            session,
            scope_kind="project",
            scope_key="demo",
            directory=store.directory,
            query="赛博霓虹",
        )
        assert [hit.filename for hit in after_manual.hits] == ["visual-style.md"]

        store.delete("visual-style.md")
        after_delete = await search_memory_index(
            session,
            scope_kind="project",
            scope_key="demo",
            directory=store.directory,
            query="赛博霓虹",
        )
        assert after_delete.hits == ()

        [record] = project_trash.list_records(project_dir)
        project_trash.restore(project_dir, record.id)

        after_restore = await search_memory_index(
            session,
            scope_kind="project",
            scope_key="demo",
            directory=store.directory,
            query="赛博霓虹",
        )
        assert [hit.filename for hit in after_restore.hits] == ["visual-style.md"]

        rebuilt_count = await sync_memory_search_index(
            session,
            scope_kind="project",
            scope_key="demo",
            directory=store.directory,
            force_rebuild=True,
        )
        assert rebuilt_count == 2
        rows = (
            (
                await session.execute(
                    select(AgentMemorySearchDoc).where(
                        AgentMemorySearchDoc.scope_kind == "project",
                        AgentMemorySearchDoc.scope_key == "demo",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert {row.filename for row in rows} == {WIKI_INDEX_FILENAME, "visual-style.md"}


@pytest.mark.parametrize("rebuild", [False, True])
async def test_concurrent_searches_index_new_file_once(
    tmp_path: Path, file_db_factory: async_sessionmaker[AsyncSession], rebuild: bool
) -> None:
    directory = tmp_path / "memory"
    AgentMemoryStore(directory).write("tone.md", b"# Tone\nKeep lines short.\n")
    start = asyncio.Barrier(2)

    async def search(force_rebuild: bool) -> list[str]:
        async with file_db_factory() as session:
            await session.connection()
            await start.wait()
            result = await search_memory_index(
                session,
                scope_kind="project",
                scope_key="demo",
                directory=directory,
                query="short",
                rebuild=force_rebuild,
            )
            return [hit.filename for hit in result.hits]

    assert await asyncio.gather(search(False), search(rebuild)) == [["tone.md"], ["tone.md"]]
    async with file_db_factory() as session:
        assert list(await session.scalars(select(AgentMemorySearchDoc.filename))) == ["tone.md"]


@pytest.mark.parametrize("kind", ["project", "user"])
async def test_index_failure_logs_omit_private_body(tmp_path, monkeypatch, caplog, kind):
    failure = StatementError("database error", "INSERT", {"body_text": "private note"}, ValueError())

    async def _fail(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr("lib.agent.agent_memory_search.sync_scope_with_factory", _fail)
    sync = sync_project_memory_search_best_effort if kind == "project" else sync_user_memory_search_best_effort
    await sync("demo", tmp_path)
    assert caplog.records
    assert "private note" not in caplog.text
    assert "StatementError" in caplog.text


async def test_wiki_query_resolves_anchored_target_and_preserves_plain_hash(tmp_path, bound_db_factory):
    store = AgentMemoryStore(tmp_path / "memory")
    store.write("alpha.md", b"see [[beta.md#sec|next]]")
    store.write("beta.md", b"topic")
    async with async_session_factory() as session:

        async def hits(query):
            result = await search_memory_index(
                session, scope_kind="user", scope_key="demo", directory=store.directory, query=query
            )
            return {hit.filename for hit in result.hits}

        assert await hits("[[beta.md#sec|next]]") == {"alpha.md", "beta.md"}
        assert await hits("beta.md#sec") == {"alpha.md"}


async def test_limit_preserves_full_match_priority(tmp_path, bound_db_factory):
    store = AgentMemoryStore(tmp_path / "memory")
    store.write("notes.md", b"beta and then alpha")
    store.write("alpha.md", b"# alpha")
    async with async_session_factory() as session:
        for limit in (1, 2):
            result = await search_memory_index(
                session, scope_kind="user", scope_key="demo", directory=store.directory, query="alpha beta", limit=limit
            )
            assert [hit.filename for hit in result.hits] == ["notes.md", "alpha.md"][:limit]
