"""市场源索引抓取的边界：只经 https、限时、限体积与嵌套、限重定向，ETag 与绕缓存，代理前缀。"""

import asyncio
import json
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any

import httpx2
import pytest

from arcreel_market_core import MAX_INDEX_BYTES
from arcreel_market_core.market.fetch import (
    FETCH_TIMEOUT_SECONDS,
    MAX_ETAG_LENGTH,
    MAX_JSON_DEPTH,
    MAX_REDIRECTS,
    MarketFetchError,
    MarketTransportError,
    SourceStatus,
    fetch_bytes,
    fetch_index,
    with_proxy_prefix,
)

INDEX_URL = "https://raw.githubusercontent.com/someone/market/HEAD/arcreel-market.json"
MIRROR_URL = "https://mirror.example.com/team/arcreel-market.json"


def _index(**overrides: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "schema_version": "1.0.0",
        "name": "团队市场",
        "entries": [
            {
                "type": "endpoint",
                "slug": "demo-video",
                "path": "endpoints/demo-video/definition.json",
                "name": "演示视频",
                "author": "someone",
                "version": "1.0.0",
                "media_type": "video",
            }
        ],
    }
    document.update(overrides)
    return document


@dataclass
class _Route:
    reply: httpx2.Response | BaseException
    requests: list[httpx2.Request] = field(default_factory=list)


class _MarketTransport:
    def __init__(self) -> None:
        self.routes: dict[httpx2.URL, _Route] = {}

    def get(self, url: str, reply: httpx2.Response | BaseException) -> _Route:
        route = _Route(reply)
        self.routes[httpx2.URL(url)] = route
        return route

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        assert request.method == "GET"
        assert request.url in self.routes, f"Unexpected GET {request.url}"
        route = self.routes[request.url]
        route.requests.append(request)
        if isinstance(route.reply, BaseException):
            raise route.reply
        return route.reply


@pytest.fixture
def http() -> _MarketTransport:
    return _MarketTransport()


@pytest.fixture
async def raw_client(http: _MarketTransport) -> AsyncGenerator[httpx2.AsyncClient]:
    async with httpx2.AsyncClient(timeout=5.0, transport=httpx2.MockTransport(http.handle)) as http_client:
        yield http_client


async def _fetch_error(raw_client: httpx2.AsyncClient, **kwargs: Any) -> MarketFetchError:
    with pytest.raises(MarketFetchError) as excinfo:
        await fetch_index(raw_client, INDEX_URL, **kwargs)
    return excinfo.value


async def test_fetch_returns_parsed_index_raw_document_and_etag(
    raw_client: httpx2.AsyncClient, http: _MarketTransport
) -> None:
    route = http.get(INDEX_URL, httpx2.Response(200, json=_index(), headers={"ETag": '"v1"'}))

    result = await fetch_index(raw_client, INDEX_URL)

    request = _only_request(route)
    assert "if-none-match" not in request.headers
    assert request.extensions["timeout"] == httpx2.Timeout(FETCH_TIMEOUT_SECONDS).as_dict()
    assert result.not_modified is False
    assert result.document == _index()
    assert result.index is not None
    assert [entry.slug for entry in result.index.entries] == ["demo-video"]
    assert result.etag == '"v1"'


async def test_etag_is_sent_as_if_none_match_and_304_reports_not_modified(
    raw_client: httpx2.AsyncClient, http: _MarketTransport
) -> None:
    route = http.get(INDEX_URL, httpx2.Response(304))

    result = await fetch_index(raw_client, INDEX_URL, etag='"v1"')

    assert _only_request(route).headers["if-none-match"] == '"v1"'
    assert result.not_modified is True
    assert result.document is None


async def test_oversized_etag_is_not_kept(raw_client: httpx2.AsyncClient, http: _MarketTransport) -> None:
    http.get(INDEX_URL, httpx2.Response(200, json=_index(), headers={"ETag": '"' + "x" * MAX_ETAG_LENGTH + '"'}))

    result = await fetch_index(raw_client, INDEX_URL)

    assert result.not_modified is False
    assert result.etag is None


@pytest.mark.parametrize("etag", [None, ""])
async def test_unexpected_304_without_etag_is_unreachable(
    raw_client: httpx2.AsyncClient, http: _MarketTransport, etag: str | None
) -> None:
    route = http.get(INDEX_URL, httpx2.Response(304))

    error = await _fetch_error(raw_client, etag=etag)

    assert "if-none-match" not in _only_request(route).headers
    assert error.status is SourceStatus.UNREACHABLE
    assert error.detail == "HTTP 304 without If-None-Match"


async def test_cache_bust_appends_timestamp_query_parameter(
    raw_client: httpx2.AsyncClient, http: _MarketTransport
) -> None:
    route = http.get(f"{INDEX_URL}?_ts=1789000000000", httpx2.Response(200, json=_index()))

    await fetch_index(raw_client, INDEX_URL, cache_bust=1789000000000)

    assert str(_only_request(route).url) == f"{INDEX_URL}?_ts=1789000000000"


async def test_proxy_prefix_is_prepended_to_raw_github_addresses(
    raw_client: httpx2.AsyncClient, http: _MarketTransport
) -> None:
    proxied = f"https://proxy.example.net/{INDEX_URL}"
    route = http.get(proxied, httpx2.Response(200, json=_index()))

    await fetch_index(raw_client, INDEX_URL, proxy_prefix="https://proxy.example.net/")

    assert str(_only_request(route).url) == proxied


def test_proxy_prefix_leaves_other_hosts_untouched() -> None:
    assert with_proxy_prefix(MIRROR_URL, "https://proxy.example.net") == MIRROR_URL
    assert with_proxy_prefix(INDEX_URL, "") == INDEX_URL
    assert with_proxy_prefix(INDEX_URL, "https://proxy.example.net") == f"https://proxy.example.net/{INDEX_URL}"


async def test_timeout_is_unreachable(raw_client: httpx2.AsyncClient, http: _MarketTransport) -> None:
    http.get(INDEX_URL, httpx2.ReadTimeout("timed out"))

    error = await _fetch_error(raw_client)

    assert error.status is SourceStatus.UNREACHABLE
    assert "timed out" in error.detail


async def test_body_that_keeps_trickling_past_the_deadline_is_a_transport_error(
    raw_client: httpx2.AsyncClient,
    http: _MarketTransport,
) -> None:
    first_chunk_sent = asyncio.Event()
    never = asyncio.Event()

    async def trickle() -> AsyncGenerator[bytes]:
        yield b"{"
        first_chunk_sent.set()
        await never.wait()
        yield b"}"

    http.get(INDEX_URL, httpx2.Response(200, content=trickle()))

    with pytest.raises(MarketTransportError) as excinfo:
        await fetch_bytes(raw_client, INDEX_URL, max_bytes=MAX_INDEX_BYTES, deadline_seconds=0)

    assert first_chunk_sent.is_set()
    assert str(excinfo.value) == "request timed out after 0s"


async def test_connection_lost_while_reading_body_is_unreachable(
    raw_client: httpx2.AsyncClient, http: _MarketTransport
) -> None:
    async def broken() -> AsyncGenerator[bytes]:
        yield b"{"
        raise httpx2.ReadError("connection reset")

    http.get(INDEX_URL, httpx2.Response(200, content=broken()))

    error = await _fetch_error(raw_client)

    assert error.status is SourceStatus.UNREACHABLE
    assert error.detail == "request failed: ReadError"


async def test_url_with_control_character_is_unreachable(raw_client: httpx2.AsyncClient) -> None:
    with pytest.raises(MarketFetchError) as excinfo:
        await fetch_index(raw_client, "https://mirror.example.com/team\n/arcreel-market.json")

    assert excinfo.value.status is SourceStatus.UNREACHABLE
    assert excinfo.value.detail.startswith("invalid URL: ")


async def test_http_error_status_is_unreachable(raw_client: httpx2.AsyncClient, http: _MarketTransport) -> None:
    http.get(INDEX_URL, httpx2.Response(404))

    error = await _fetch_error(raw_client)

    assert error.status is SourceStatus.UNREACHABLE
    assert error.detail == "HTTP 404"


async def test_oversized_response_is_invalid_index(raw_client: httpx2.AsyncClient, http: _MarketTransport) -> None:
    http.get(INDEX_URL, httpx2.Response(200, headers={"Content-Length": str(MAX_INDEX_BYTES + 1)}, json=_index()))

    error = await _fetch_error(raw_client)

    assert error.status is SourceStatus.INVALID_INDEX
    assert str(MAX_INDEX_BYTES) in error.detail


async def test_oversized_streamed_response_without_length_is_invalid_index(
    raw_client: httpx2.AsyncClient, http: _MarketTransport
) -> None:
    async def chunks() -> AsyncGenerator[bytes]:
        yield json.dumps(_index()).encode()
        yield b" " * MAX_INDEX_BYTES
        pytest.fail("continued reading after exceeding the byte limit")

    http.get(INDEX_URL, httpx2.Response(200, content=chunks()))

    error = await _fetch_error(raw_client)

    assert error.status is SourceStatus.INVALID_INDEX
    assert str(MAX_INDEX_BYTES) in error.detail


async def test_excessive_json_nesting_is_invalid_index(raw_client: httpx2.AsyncClient, http: _MarketTransport) -> None:
    nested: Any = "leaf"
    for _ in range(MAX_JSON_DEPTH + 1):
        nested = [nested]
    http.get(INDEX_URL, httpx2.Response(200, json=_index(extra=nested)))

    error = await _fetch_error(raw_client)

    assert error.status is SourceStatus.INVALID_INDEX
    assert "nest" in error.detail


async def test_non_json_body_is_invalid_index(raw_client: httpx2.AsyncClient, http: _MarketTransport) -> None:
    http.get(INDEX_URL, httpx2.Response(200, text="<html>not found</html>"))

    error = await _fetch_error(raw_client)

    assert error.status is SourceStatus.INVALID_INDEX


@pytest.mark.parametrize(
    "body",
    [
        b'{"schema_version": "1.0.0", "name": "m", "entries": [], "x": NaN}',
        b'{"schema_version": "1.0.0", "name": "m", "entries": [], "x": -Infinity}',
        b'{"schema_version": "1.0.0", "name": "m", "entries": [], "x": ' + b"9" * 5000 + b"}",
    ],
    ids=["nan", "infinity", "huge-integer"],
)
async def test_non_standard_json_numbers_are_invalid_index(
    raw_client: httpx2.AsyncClient, http: _MarketTransport, body: bytes
) -> None:
    http.get(INDEX_URL, httpx2.Response(200, content=body))

    error = await _fetch_error(raw_client)

    assert error.status is SourceStatus.INVALID_INDEX


async def test_one_invalid_entry_invalidates_the_whole_index(
    raw_client: httpx2.AsyncClient, http: _MarketTransport
) -> None:
    document = _index()
    document["entries"].append({**document["entries"][0], "slug": "Bad Slug"})
    http.get(INDEX_URL, httpx2.Response(200, json=document))

    error = await _fetch_error(raw_client)

    assert error.status is SourceStatus.INVALID_INDEX
    assert "slug_invalid" in error.detail


async def test_unknown_entry_type_does_not_invalidate_the_index(
    raw_client: httpx2.AsyncClient, http: _MarketTransport
) -> None:
    document = _index()
    document["entries"].append({"type": "prompt-template", "whatever": 1})
    http.get(INDEX_URL, httpx2.Response(200, json=document))

    result = await fetch_index(raw_client, INDEX_URL)

    assert result.index is not None
    assert len(result.index.entries) == 1


async def test_higher_major_schema_version_is_unsupported_schema(
    raw_client: httpx2.AsyncClient, http: _MarketTransport
) -> None:
    http.get(INDEX_URL, httpx2.Response(200, json={"schema_version": "2.0.0", "shape": "changed"}))

    error = await _fetch_error(raw_client)

    assert error.status is SourceStatus.UNSUPPORTED_SCHEMA


async def test_https_redirects_are_followed(raw_client: httpx2.AsyncClient, http: _MarketTransport) -> None:
    http.get(INDEX_URL, httpx2.Response(302, headers={"Location": MIRROR_URL}))
    target = http.get(MIRROR_URL, httpx2.Response(200, json=_index()))

    result = await fetch_index(raw_client, INDEX_URL)

    assert len(target.requests) == 1
    assert result.document == _index()


async def test_redirect_to_raw_github_is_also_sent_through_proxy(
    raw_client: httpx2.AsyncClient, http: _MarketTransport
) -> None:
    proxied = f"https://proxy.example.net/{INDEX_URL}"
    http.get(MIRROR_URL, httpx2.Response(302, headers={"Location": INDEX_URL}))
    target = http.get(proxied, httpx2.Response(200, json=_index()))

    result = await fetch_index(raw_client, MIRROR_URL, proxy_prefix="https://proxy.example.net")

    assert len(target.requests) == 1
    assert result.document == _index()


async def test_redirect_to_plain_http_is_unreachable(raw_client: httpx2.AsyncClient, http: _MarketTransport) -> None:
    http.get(
        INDEX_URL, httpx2.Response(301, headers={"Location": "http://mirror.example.com/team/arcreel-market.json"})
    )
    plain = http.get("http://mirror.example.com/team/arcreel-market.json", httpx2.Response(200, json=_index()))

    error = await _fetch_error(raw_client)

    assert len(plain.requests) == 0
    assert error.status is SourceStatus.UNREACHABLE
    assert "https" in error.detail


async def test_redirect_chain_longer_than_limit_is_unreachable(
    raw_client: httpx2.AsyncClient, http: _MarketTransport
) -> None:
    hops = [f"https://mirror.example.com/hop/{n}/arcreel-market.json" for n in range(MAX_REDIRECTS + 1)]
    http.get(INDEX_URL, httpx2.Response(302, headers={"Location": hops[0]}))
    for current, following in pairwise(hops):
        http.get(current, httpx2.Response(302, headers={"Location": following}))
    last = http.get(hops[-1], httpx2.Response(200, json=_index()))

    error = await _fetch_error(raw_client)

    assert len(last.requests) == 0
    assert error.status is SourceStatus.UNREACHABLE
    assert "redirect" in error.detail


async def test_redirect_chain_at_limit_is_followed(raw_client: httpx2.AsyncClient, http: _MarketTransport) -> None:
    hops = [f"https://mirror.example.com/hop/{n}/arcreel-market.json" for n in range(MAX_REDIRECTS)]
    http.get(INDEX_URL, httpx2.Response(302, headers={"Location": hops[0]}))
    for current, following in pairwise(hops):
        http.get(current, httpx2.Response(302, headers={"Location": following}))
    http.get(hops[-1], httpx2.Response(200, content=json.dumps(_index()).encode()))

    result = await fetch_index(raw_client, INDEX_URL)

    assert result.document == _index()


def _only_request(route: _Route) -> httpx2.Request:
    """断言该路由恰好收到一次请求并返回它。"""
    assert len(route.requests) == 1, f"期望 1 次请求，实际 {len(route.requests)} 次"
    return route.requests[0]
