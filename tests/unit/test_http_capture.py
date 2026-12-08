import httpx2
import pytest

from tests.http_capture import capture_http, only_request


def test_unmatched_requests_fail_and_nested_capture_restores_outer_routes():
    url = "https://upstream.test/items"
    with httpx2.Client() as client, capture_http(assert_all_called=True) as outer:
        route = outer.get(url, params={"page": "2"}).respond(204)
        with capture_http(), pytest.raises(AssertionError, match="Unmatched outbound request"):
            client.get(url, params={"page": "2"})
        with pytest.raises(AssertionError, match="Unmatched outbound request"):
            client.get(url, params={"page": "1"})
        assert client.get(url, params={"page": "2"}).status_code == 204

    assert only_request(route).url.params["page"] == "2"


async def test_async_streaming_replies_are_read_chunk_by_chunk():
    async def chunks():
        yield b"one"
        yield b"two"

    async with httpx2.AsyncClient() as client:
        with capture_http(assert_all_called=True) as router:
            route = router.get("https://upstream.test/async").respond(content=chunks())
            router.get("https://upstream.test/sync").respond(content=[b"one", b"two"])
            for path in ("async", "sync"):
                async with client.stream("GET", f"https://upstream.test/{path}") as response:
                    response.raise_for_status()
                    assert [chunk async for chunk in response.aiter_raw()] == [b"one", b"two"]
    assert only_request(route) is router.calls[0].request
