from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from lib.agent.agent_memory_search import search_memory_index, sync_memory_search_index
from lib.agent.agent_memory_store import AgentMemoryStore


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
