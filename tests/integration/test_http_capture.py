import asyncio

import httpx2
import pytest

from tests.http_capture import capture_http
from tests.loopback_http import ScriptedReply, loopback_server


@pytest.mark.local_port
async def test_pass_through_sends_only_the_registered_route_to_loopback():
    async with loopback_server([ScriptedReply(chunks=[b"a"]), ScriptedReply(chunks=[b"b"])]) as server:
        with capture_http(assert_all_called=True) as router:
            route = router.get(server.url("/allowed")).pass_through()
            async with httpx2.AsyncClient(trust_env=False) as client:
                with pytest.raises(AssertionError, match="Unmatched outbound request"):
                    await client.get(server.url("/blocked"))
                assert (await client.get(server.url("/allowed"))).content == b"a"
            with httpx2.Client(trust_env=False) as sync_client:
                assert (await asyncio.to_thread(sync_client.get, server.url("/allowed"))).content == b"b"

    assert [req.path for req in server.requests] == ["/allowed", "/allowed"]
    assert route.call_count == 2
