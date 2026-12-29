import os
import urllib.request

import httpx2
import pytest

from tests.loopback_http import ScriptedReply, loopback_server

pytestmark = pytest.mark.local_port


@pytest.fixture(autouse=True)
def clear_proxy_env(monkeypatch: pytest.MonkeyPatch):
    for name in list(os.environ):
        if name.lower().endswith("_proxy"):
            monkeypatch.delenv(name)
    monkeypatch.delenv("REQUEST_METHOD", raising=False)


@pytest.mark.skipif(not hasattr(urllib.request, "getproxies_macosx_sysconf"), reason="macOS proxy discovery")
async def test_closed_loopback_port_ignores_macos_system_proxy(monkeypatch: pytest.MonkeyPatch):
    async with loopback_server([ScriptedReply(status=502)]) as proxy:
        monkeypatch.setattr(urllib.request, "_get_proxies", lambda: {"http": proxy.url("")})
        async with loopback_server([]) as closed:
            pass
        async with httpx2.AsyncClient() as client:
            with pytest.raises(httpx2.ConnectError):
                await client.get(closed.url("/"))
        assert not proxy.requests


@pytest.mark.parametrize("case", [str.upper, str.lower])
async def test_httpx_honors_explicit_proxy_env(monkeypatch: pytest.MonkeyPatch, case):
    async with (
        loopback_server([ScriptedReply(status=502), ScriptedReply(status=502)]) as proxy,
        loopback_server([ScriptedReply(status=200)]) as direct,
    ):
        monkeypatch.setenv(case("HTTP_PROXY"), proxy.url(""))
        monkeypatch.setenv(case("HTTPS_PROXY"), proxy.url(""))
        monkeypatch.setenv(case("NO_PROXY"), "127.0.0.1")
        async with httpx2.AsyncClient() as client:
            assert (await client.get("http://example.invalid/")).status_code == 502
            with pytest.raises(httpx2.ProxyError):
                await client.get("https://example.invalid/")
            assert (await client.get(direct.url("/"))).status_code == 200
