"""市场条目浏览：启用源条目合并与排序、相对路径解析、定义原文抓取、icon 二次把关与进程内缓存。"""

from collections.abc import AsyncGenerator
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from typing import Any

import httpx2
import pytest
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from arcreel_market_core.market import build_skill_entry
from lib.db.models.market_source import MarketSource
from lib.db.repositories.market_source_repo import MarketSourceRepository
from lib.market import entries as market_entries
from lib.market.entries import (
    SNAPSHOT_CACHE_SIZE,
    MarketAssetFetchError,
    MarketAssetInvalidError,
    MarketEntryService,
    find_entry,
    merge_entries,
    snapshot_entries,
)
from tests.http_capture import capture_http

TEAM_URL = "https://raw.githubusercontent.com/someone/market/HEAD/arcreel-market.json"
TEAM_DIR = "https://raw.githubusercontent.com/someone/market/HEAD/"


def _entry(slug: str, name: str | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "type": "endpoint",
        "slug": slug,
        "path": f"endpoints/{slug}/definition.json",
        "name": name or slug,
        "author": "someone",
        "version": "1.0.0",
        "media_type": "video",
        **extra,
    }


def _source(source_id: int, *entries: dict[str, Any], enabled: bool = True, index_url: str = TEAM_URL) -> MarketSource:
    return MarketSource(
        id=source_id,
        kind="custom",
        display_name=f"源 {source_id}",
        address=f"someone/market-{source_id}",
        index_url=index_url,
        canonical_key=f"url:{index_url}#{source_id}",
        is_enabled=enabled,
        position=source_id,
        status="ok",
        cached_index={"schema_version": "1.0.0", "name": f"源 {source_id}", "entries": list(entries)},
    )


def _png(width: int = 32, height: int = 32) -> bytes:
    buffer = BytesIO()
    Image.new("RGBA", (width, height), (255, 0, 0, 255)).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture
def market_sessions(db_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(db_engine, expire_on_commit=False)


@pytest.fixture
async def asset_http() -> AsyncGenerator[httpx2.AsyncClient]:
    async with httpx2.AsyncClient() as client:
        yield client


@pytest.fixture
def entry_service(
    market_sessions: async_sessionmaker[AsyncSession], asset_http: httpx2.AsyncClient
) -> MarketEntryService:
    return MarketEntryService(market_sessions, http_client=lambda: asset_http, icon_cache_size=2)


async def _store(market_sessions: async_sessionmaker[AsyncSession], *sources: MarketSource) -> None:
    async with market_sessions() as session:
        for source in sources:
            await MarketSourceRepository(session).add(source)
        await session.commit()


def test_merge_keeps_source_order_sorts_by_name_and_skips_disabled_and_unknown_types() -> None:
    first = _source(1, _entry("zeta", "Zeta"), _entry("alpha", "alpha"), {"type": "prompt-template", "slug": "x"})
    disabled = _source(2, _entry("hidden"), enabled=False)
    third = _source(3, _entry("alpha", "Alpha"))
    never_fetched = _source(4)
    never_fetched.cached_index = None

    merged = merge_entries([first, disabled, third, never_fetched])

    assert [(item.source.id, item.entry.slug) for item in merged] == [(1, "alpha"), (1, "zeta"), (3, "alpha")]


def test_duplicate_slug_in_one_source_keeps_only_the_first_entry() -> None:
    source = _source(1, _entry("demo", "Beta"), _entry("demo", "Alpha"))

    [merged] = merge_entries([source])

    assert merged.entry.name == "Beta"
    found = find_entry(source, "demo")
    assert found is not None
    assert found.name == "Beta"


def test_merge_skips_snapshot_that_no_longer_parses() -> None:
    broken = _source(1)
    broken.cached_index = {"schema_version": "1.0.0", "name": "坏快照", "entries": [{"type": "endpoint"}]}

    assert merge_entries([broken, _source(2, _entry("ok"))])[0].source.id == 2


async def test_skill_icon_must_match_the_manifest_before_caching(entry_service, market_sessions):
    icon = b'<svg viewBox="0 0 8 8"></svg>'
    entry = build_skill_entry("demo", {"SKILL.md": b"---\nname: demo\ndescription: Demo\n---", "icon.svg": icon})
    await _store(market_sessions, _source(1, entry))
    with capture_http() as http:
        route = http.get(f"{TEAM_DIR}skills/demo/icon.svg").respond(content=icon + b" ")
        with pytest.raises(MarketAssetInvalidError, match="SHA-256"):
            await entry_service.fetch_icon(1, "demo")
        route.respond(content=icon)
        assert (await entry_service.fetch_icon(1, "demo")).content == icon


async def test_icon_is_served_with_media_type_and_cached_per_version(
    entry_service: MarketEntryService, market_sessions: async_sessionmaker[AsyncSession]
) -> None:
    await _store(market_sessions, _source(1, _entry("demo", icon="endpoints/demo/icon.png")))
    png = _png()

    with capture_http() as http:
        route = http.get(f"{TEAM_DIR}endpoints/demo/icon.png").respond(content=png)
        first = await entry_service.fetch_icon(1, "demo")
        second = await entry_service.fetch_icon(1, "demo")
        assert route.call_count == 1

        async with market_sessions() as session:
            source = await MarketSourceRepository(session).get(1)
            assert source is not None
            source.cached_index = {
                "schema_version": "1.0.0",
                "name": "源 1",
                "entries": [_entry("demo", icon="endpoints/demo/icon.png", version="1.1.0")],
            }
            await session.commit()
        await entry_service.fetch_icon(1, "demo")
        assert route.call_count == 2

    assert first.content == png
    assert first.media_type == "image/png"
    assert second == first


async def test_icon_cache_evicts_least_recently_used(
    entry_service: MarketEntryService, market_sessions: async_sessionmaker[AsyncSession]
) -> None:
    icons = [_entry(slug, icon=f"endpoints/{slug}/icon.png") for slug in ("a", "b", "c")]
    await _store(market_sessions, _source(1, *icons))

    with capture_http() as http:
        route = http.get(url__regex=rf"^{TEAM_DIR}endpoints/[abc]/icon\.png$").respond(content=_png())
        for slug in ("a", "b", "a", "c", "a", "b"):
            await entry_service.fetch_icon(1, slug)

    fetched = [str(call.request.url).removeprefix(TEAM_DIR) for call in route.calls]
    assert fetched == ["endpoints/a/icon.png", "endpoints/b/icon.png", "endpoints/c/icon.png", "endpoints/b/icon.png"]


async def test_oversized_icon_is_not_fetched_beyond_limit(
    entry_service: MarketEntryService, market_sessions: async_sessionmaker[AsyncSession]
) -> None:
    await _store(market_sessions, _source(1, _entry("demo", icon="endpoints/demo/icon.png")))

    with capture_http() as http:
        http.get(f"{TEAM_DIR}endpoints/demo/icon.png").respond(content=b"\0" * (64 * 1024 + 1))
        with pytest.raises(MarketAssetFetchError, match="exceeds 65536 bytes"):
            await entry_service.fetch_icon(1, "demo")


@pytest.mark.parametrize(
    ("icon", "body"),
    [
        ("endpoints/demo/icon.png", b"<svg xmlns='http://www.w3.org/2000/svg' width='8' height='8'/>"),
        ("endpoints/demo/icon.svg", b"<svg xmlns='http://www.w3.org/2000/svg' width='8' height='4'/>"),
    ],
)
async def test_icon_failing_inspection_is_rejected_and_not_cached(
    entry_service: MarketEntryService, market_sessions: async_sessionmaker[AsyncSession], icon: str, body: bytes
) -> None:
    await _store(market_sessions, _source(1, _entry("demo", icon=icon)))

    with capture_http() as http:
        route = http.get(f"{TEAM_DIR}{icon}").respond(content=body)
        for _ in range(2):
            with pytest.raises(MarketAssetInvalidError, match="icon rejected"):
                await entry_service.fetch_icon(1, "demo")

    assert route.call_count == 2


async def test_icon_with_unsupported_extension_is_rejected_without_fetching(
    entry_service: MarketEntryService, market_sessions: async_sessionmaker[AsyncSession]
) -> None:
    source = _source(1, _entry("demo", icon="endpoints/demo/icon.png"))
    await _store(market_sessions, source)
    async with market_sessions() as session:
        stored = await MarketSourceRepository(session).get(1)
        assert stored is not None
        stored.cached_index = {
            "schema_version": "1.0.0",
            "name": "源 1",
            "entries": [_entry("demo", icon="endpoints/demo/icon.gif")],
        }
        await session.commit()

    with capture_http() as http:
        with pytest.raises(MarketAssetInvalidError, match="extension"):
            await entry_service.fetch_icon(1, "demo")
        assert http.calls.call_count == 0


def test_snapshot_cache_reuses_parsed_index_and_never_returns_stale_data(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0
    real_parse = market_entries.parse_index

    def counting_parse(document: object):
        nonlocal calls
        calls += 1
        return real_parse(document)

    monkeypatch.setattr(market_entries, "parse_index", counting_parse)

    source = _source(101, _entry("alpha-cache", "Alpha"), _entry("beta-cache", "Beta"))
    source.etag = '"etag-fixed"'
    first = snapshot_entries(source)
    assert calls == 1
    assert [e.slug for e in first] == ["alpha-cache", "beta-cache"]

    # Fresh dict with reordered keys and identical content reuses the cached snapshot.
    assert source.cached_index is not None
    reordered = _source(102)
    reordered.etag = '"etag-other"'
    reordered.cached_index = {
        "entries": [dict(reversed(list(entry.items()))) for entry in source.cached_index["entries"]],
        "name": source.cached_index["name"],
        "schema_version": source.cached_index["schema_version"],
    }
    assert snapshot_entries(reordered) == first
    assert find_entry(reordered, "beta-cache") == first[1]
    assert [item.entry for item in merge_entries([reordered])] == list(first)
    assert calls == 1

    # In-place mutation without changing etag or dict identity invalidates immediately.
    assert source.cached_index is not None
    source.cached_index["entries"][0]["version"] = "2.0.0"
    updated = find_entry(source, "alpha-cache")
    assert updated is not None
    assert updated.version == "2.0.0"
    assert calls == 2

    # Corrupt snapshot returns empty and is also cached; empty/None/unserializable stay safe.
    source.cached_index = {"schema_version": "1.0.0", "name": "corrupt-cache", "entries": [{"type": "endpoint"}]}
    assert snapshot_entries(source) == ()
    assert find_entry(source, "alpha-cache") is None
    assert merge_entries([source]) == []
    assert calls == 3
    assert snapshot_entries(source) == ()
    assert calls == 3

    source.cached_index = {"schema_version": "1.0.0", "name": "empty-cache", "entries": []}
    assert snapshot_entries(source) == ()
    assert find_entry(source, "alpha-cache") is None

    source.cached_index = None
    assert snapshot_entries(source) == ()
    assert find_entry(source, "alpha-cache") is None

    source.cached_index = {"schema_version": "1.0.0", "name": "non-json", "entries": [object()]}
    assert snapshot_entries(source) == ()


def test_snapshot_cache_is_bounded_lru_and_thread_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0
    real_parse = market_entries.parse_index

    def counting_parse(document: object):
        nonlocal calls
        calls += 1
        return real_parse(document)

    monkeypatch.setattr(market_entries, "parse_index", counting_parse)

    sources = [_source(200 + i, _entry(f"lru-slug-{i}", f"Entry {i}")) for i in range(SNAPSHOT_CACHE_SIZE + 4)]
    for i, src in enumerate(sources):
        assert find_entry(src, f"lru-slug-{i}") is not None
    assert len(market_entries._snapshot_cache) <= SNAPSHOT_CACHE_SIZE

    calls_before = calls
    # Most recent entry is still cached; oldest was evicted.
    assert find_entry(sources[-1], f"lru-slug-{len(sources) - 1}") is not None
    assert calls == calls_before
    assert find_entry(sources[0], "lru-slug-0") is not None
    assert calls == calls_before + 1

    # Concurrent multi-threaded lookups across distinct and shared sources remain consistent.
    def worker(idx: int) -> tuple[str | None, int]:
        src = sources[idx % len(sources)]
        slug = f"lru-slug-{idx % len(sources)}"
        found = find_entry(src, slug)
        merged = merge_entries([src])
        return (found.slug if found else None), len(merged)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(64)))
    assert all(slug == f"lru-slug-{i % len(sources)}" and count == 1 for i, (slug, count) in enumerate(results))


async def test_fetch_icon_reuses_snapshot_cache_and_picks_up_db_edit_without_etag_change(
    entry_service: MarketEntryService,
    market_sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source(1, _entry("cached-icon", icon="endpoints/cached-icon/icon.png"))
    source.etag = '"constant-etag"'
    await _store(market_sessions, source)
    png = _png()

    calls = 0
    real_parse = market_entries.parse_index

    def counting_parse(document: object):
        nonlocal calls
        calls += 1
        return real_parse(document)

    monkeypatch.setattr(market_entries, "parse_index", counting_parse)

    with capture_http() as http:
        route = http.get(f"{TEAM_DIR}endpoints/cached-icon/icon.png").respond(content=png)
        for _ in range(5):
            assert (await entry_service.fetch_icon(1, "cached-icon")).content == png
        assert route.call_count == 1
        assert calls == 1

        # Update cached_index in DB without changing etag or fetched_at.
        async with market_sessions() as session:
            stored = await MarketSourceRepository(session).get(1)
            assert stored is not None
            stored.cached_index = {
                "schema_version": "1.0.0",
                "name": "源 1",
                "entries": [_entry("cached-icon", icon="endpoints/cached-icon/icon.png", version="2.0.0")],
            }
            await session.commit()

        assert (await entry_service.fetch_icon(1, "cached-icon")).content == png
        assert route.call_count == 2
        assert calls == 2
