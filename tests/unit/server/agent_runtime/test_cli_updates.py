import asyncio
import ssl

import httpx2
import pytest
from packaging.version import Version

from lib.infra import httpx_shared
from server.agent_runtime import cli_proxy, cli_updates
from server.agent_runtime.cli_updates import CliUpdateChecker, CliUpdateInfo, compute_update_status, parse_cli_version


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2.1.355 (Claude Code)", "2.1.355"),
        ("codex-cli 0.179.0", "0.179.0"),
        ("rust-v0.180.0", "0.180.0"),
        ("agy 1.6.2", "1.6.2"),
        ("1.10.0", "1.10.0"),
    ],
)
def test_parse_cli_version(raw, expected):
    assert parse_cli_version(raw) == Version(expected)


@pytest.mark.parametrize(
    ("installed", "current", "info", "expected"),
    [
        (True, "2.1.355 (Claude Code)", CliUpdateInfo("2.1.357", None), "update_available"),
        (True, "codex-cli 0.179.0", CliUpdateInfo("rust-v0.180.0", None), "update_available"),
        (True, "agy 1.6.2", CliUpdateInfo("1.6.2", None), "up_to_date"),
        (True, "1.10.0", CliUpdateInfo("1.9.0", None), "up_to_date"),
        (True, None, CliUpdateInfo(None, None, "offline"), "check_failed"),
        (False, None, CliUpdateInfo(None, None, "offline"), "unknown"),
        (True, "1.0", None, "unknown"),
        (True, "1.0", CliUpdateInfo(None, None), "unknown"),
        (True, "1.0", CliUpdateInfo("invalid", None), "unknown"),
        (True, "unknown", CliUpdateInfo("1.0", None), "unknown"),
    ],
)
def test_update_status(installed, current, info, expected):
    assert compute_update_status(installed=installed, current_version=current, update_info=info) == expected


async def test_cache_expiration_force_and_isolated_failures():
    now = 1000
    calls = []

    async def fetch(kind, proxy_prefix):
        calls.append(kind)
        if kind == "pi":
            raise OSError("offline")
        return "1.2.3"

    checker = CliUpdateChecker(fetcher=fetch, clock=lambda: now, ttl_seconds=120)
    first = await checker.check_engines(["codex", "pi"])
    assert first["pi"].error
    assert first["pi"].latest_version is None
    assert first["codex"].latest_version == "1.2.3"
    assert first["codex"].checked_at == "1970-01-01T00:16:40+00:00"
    now += 59
    assert await checker.check_engines(["codex", "pi"]) == first
    assert len(calls) == 2
    now += 1
    assert checker.get_cached("pi") is None
    assert checker.get_cached("codex") == first["codex"]
    await checker.check_engines(["pi", "codex"])
    assert calls.count("pi") == 2
    assert calls.count("codex") == 1
    now += 60
    assert checker.get_cached("codex") is None
    await checker.check_engines(["codex"])
    await checker.check_engines(["codex"], force=True)
    assert calls.count("codex") == 3


async def test_concurrent_checks_share_fetches_and_survive_one_cancelled_caller():
    calls = []
    started = asyncio.Event()
    release = asyncio.Event()

    async def fetch(kind, proxy_prefix):
        calls.append(kind)
        if set(calls) == {"pi", "acp"}:
            started.set()
        await release.wait()
        return "1.0.0"

    checker = CliUpdateChecker(fetcher=fetch)
    first = asyncio.create_task(checker.check_engines(["pi"], force=True))
    second = asyncio.create_task(checker.check_engines(["pi", "pi", "acp"], force=True))
    await asyncio.wait_for(started.wait(), 2)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    release.set()
    result = await second
    assert sorted(calls) == ["acp", "pi"]
    assert {kind: info.latest_version for kind, info in result.items()} == {"pi": "1.0.0", "acp": "1.0.0"}


@pytest.mark.parametrize(
    ("fallback", "system", "machine", "manifest"),
    [
        (False, "linux", "aarch64", "linux_arm64"),
        (True, "win32", "AMD64", "windows_amd64"),
        (False, "win32", "ARM64", "windows_arm64"),
    ],
)
async def test_upstream_releases(http_mock, monkeypatch, fallback, system, machine, manifest):
    monkeypatch.setattr(cli_updates.platform, "machine", lambda: machine)
    monkeypatch.setattr(cli_updates.sys, "platform", system)
    http_mock.get("https://downloads.claude.ai/claude-code-releases/latest").respond(text="2.1.357\n")
    http_mock.get(
        f"https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/{manifest}.json"
    ).respond(json={"version": "1.6.2"})
    codex = http_mock.get("https://releases.openai.com/codex/channels/latest")
    pi = http_mock.get("https://api.github.com/repos/earendil-works/pi/releases/latest")
    if fallback:
        codex.respond(503)
        http_mock.get("https://api.github.com/repos/openai/codex/releases/latest").respond(
            json={"tag_name": "rust-v0.180.0"}
        )
        pi.respond(json={"tag_name": "malformed"})
        http_mock.get("https://registry.npmjs.org/@earendil-works/pi-coding-agent/latest").respond(
            json={"version": "1.10.0"}
        )
    else:
        codex.respond(json={"tag_name": "rust-v0.180.0"})
        pi.respond(json={"tag_name": "v1.10.0"})

    monkeypatch.setattr(cli_updates, "resolve_cli_proxy_env", lambda: ({}, False))
    result = await CliUpdateChecker().check_engines(["claude_code", "codex", "acp", "pi"])
    assert {kind: info.latest_version for kind, info in result.items()} == {
        "claude_code": "2.1.357",
        "codex": "0.180.0",
        "acp": "1.6.2",
        "pi": "1.10.0",
    }
    assert len(http_mock.calls) == (6 if fallback else 4)
    assert all(call.request.headers["user-agent"] == "ArcReel" for call in http_mock.calls)


@pytest.fixture
def release_transport(monkeypatch):
    def install(respond):
        def transport(*, verify, trust_env, proxy=None, **kwargs):
            assert trust_env is False
            assert isinstance(verify, ssl.SSLContext)
            return httpx2.MockTransport(lambda request: respond(request, proxy.url.host if proxy else None))

        monkeypatch.setattr("httpx2._utils.getproxies", lambda: pytest.fail("unexpected proxy discovery"))
        monkeypatch.setattr("httpx2._client.AsyncHTTPTransport", transport)

    return install


@pytest.mark.parametrize(
    ("environ", "system_proxy", "expected_hosts", "version"),
    [
        ({}, "proxy.example", ["proxy.example", "downloads.claude.ai"], "1.2.3"),
        ({}, "127.0.0.1:7890", ["downloads.claude.ai"], "1.2.3"),
        ({"NO_PROXY": "claude.ai"}, "proxy.example", ["downloads.claude.ai"], "1.2.3"),
        ({"HTTPS_PROXY": "http://proxy.example", "NO_PROXY": "claude.ai"}, "", ["downloads.claude.ai"], "1.2.3"),
        (
            {"HTTPS_PROXY": "proxy.example", "NO_PROXY": "https://downloads.claude.ai"},
            "",
            ["downloads.claude.ai"],
            "1.2.3",
        ),
        ({"HTTPS_PROXY": "proxy.example", "NO_PROXY": "http://downloads.claude.ai"}, "", ["proxy.example"], None),
        ({"HTTPS_PROXY": "proxy.example", "NO_PROXY": "downloads.claude.ai:8443"}, "", ["proxy.example"], None),
        ({"HTTPS_PROXY": "proxy.example", "NO_PROXY": "*.claude.ai"}, "", ["downloads.claude.ai"], "1.2.3"),
        ({"HTTPS_PROXY": "invalid://proxy.example", "NO_PROXY": "*"}, "", ["downloads.claude.ai"], "1.2.3"),
        ({"ARCREEL_CLI_PROXY": "http://proxy.example"}, "", ["proxy.example"], None),
        ({"HTTPS_PROXY": "http://proxy.example"}, "", ["proxy.example"], None),
        ({"https_proxy": "proxy.example:8080", "HTTPS_PROXY": "http://other.example"}, "", ["proxy.example"], None),
        ({"ALL_PROXY": "http://proxy.example"}, "", ["proxy.example"], None),
        ({"HTTP_PROXY": "http://proxy.example"}, "", ["downloads.claude.ai"], "1.2.3"),
    ],
    ids=[
        "system-fallback",
        "dead-loopback",
        "system-bypass",
        "env-bypass",
        "matching-scheme",
        "other-scheme",
        "other-port",
        "wildcard-domain",
        "bypass-all",
        "cli-proxy",
        "https-proxy",
        "lowercase",
        "all-proxy",
        "http-only",
    ],
)
async def test_release_check_proxy_routes(
    monkeypatch, release_transport, environ, system_proxy, expected_hosts, version
):
    def resolve():
        return cli_proxy.resolve_cli_proxy_env(
            environ, system_proxies=lambda: {"https": system_proxy}, probe=lambda host, port: False
        )

    hosts = []

    def respond(request, proxy_host):
        hosts.append(proxy_host or request.url.host)
        if proxy_host:
            raise httpx2.ConnectTimeout("proxy timed out")
        return httpx2.Response(200, text="1.2.3")

    monkeypatch.setattr(cli_updates, "resolve_cli_proxy_env", resolve)
    monkeypatch.setenv("ARCREEL_CLI_PROXY", environ.get("ARCREEL_CLI_PROXY", ""))
    shared_transport = httpx2.MockTransport(lambda request: pytest.fail("unexpected shared client request"))
    async with httpx2.AsyncClient(transport=shared_transport) as shared:
        release_transport(respond)
        monkeypatch.setattr(httpx_shared, "_client", shared)
        result = await cli_updates._fetch_latest("claude_code")
    assert hosts == expected_hosts
    assert result == version


@pytest.mark.parametrize("no_proxy", ["localhost, downloads.claude.ai", " * ", "localhost, * ,example.org"])
async def test_release_check_trims_no_proxy_entries(monkeypatch, release_transport, no_proxy):
    # Supply raw entries so the resolver's own normalization cannot mask a routing error.
    env = {"HTTPS_PROXY": "http://proxy.example", "NO_PROXY": no_proxy}
    monkeypatch.setattr(cli_updates, "resolve_cli_proxy_env", lambda: (env, False))

    def respond(request, proxy_host):
        assert proxy_host is None
        return httpx2.Response(200, text="1.2.3")

    release_transport(respond)
    assert await cli_updates._fetch_latest("claude_code") == "1.2.3"


@pytest.mark.parametrize(
    ("no_proxy", "target"),
    [
        ("cdn.example", "https://cdn.example/latest"),
        ("downloads.claude.ai:8443", "https://downloads.claude.ai:8443/latest"),
    ],
)
async def test_release_redirect_bypasses_proxy(monkeypatch, release_transport, no_proxy, target):
    env = {"HTTPS_PROXY": "http://proxy.example", "NO_PROXY": no_proxy}
    monkeypatch.setattr(cli_updates, "resolve_cli_proxy_env", lambda: cli_proxy.resolve_cli_proxy_env(env))
    routes = []

    def respond(request, proxy_host):
        routes.append((str(request.url), proxy_host))
        if len(routes) == 1:
            return httpx2.Response(302, headers={"Location": target})
        return httpx2.Response(200, text="1.2.3")

    release_transport(respond)
    assert await cli_updates._fetch_latest("claude_code") == "1.2.3"
    assert routes == [("https://downloads.claude.ai/claude-code-releases/latest", "proxy.example"), (target, None)]


async def test_hanging_system_proxy_leaves_time_for_direct_codex_retry(monkeypatch, release_transport):
    monkeypatch.setattr(cli_updates, "_TIMEOUT", 0.1)
    monkeypatch.setattr(cli_updates, "resolve_cli_proxy_env", lambda: ({"https_proxy": "http://proxy.example"}, True))
    hosts = []

    async def respond(request, proxy_host):
        hosts.append(proxy_host or request.url.host)
        if proxy_host:
            await asyncio.Event().wait()
        return httpx2.Response(200, json={"tag_name": "rust-v1.2.3"})

    release_transport(respond)
    result = await CliUpdateChecker().check_engines(["codex"], proxy_prefix="https://mirror.example")
    assert result["codex"].latest_version == "1.2.3"
    assert hosts == ["proxy.example", "proxy.example", "releases.openai.com"]


async def test_slow_primary_leaves_time_for_proxied_github_fallback(http_mock, monkeypatch):
    monkeypatch.setattr(cli_updates, "_TIMEOUT", 0.1)

    async def stall(request):
        await asyncio.Event().wait()

    http_mock.get("https://releases.openai.com/codex/channels/latest").mock(side_effect=stall)
    http_mock.get("https://proxy.example/https://api.github.com/repos/openai/codex/releases/latest").respond(
        json={"tag_name": "rust-v1.2.3"}
    )
    monkeypatch.setattr(cli_updates, "resolve_cli_proxy_env", lambda: ({}, False))
    result = await CliUpdateChecker().check_engines(["codex"], proxy_prefix="https://proxy.example/")
    assert result["codex"].latest_version == "1.2.3"


async def test_proxy_change_does_not_join_old_check_or_publish_its_late_result():
    started = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def fetch(kind, proxy_prefix):
        calls.append(proxy_prefix)
        if proxy_prefix == "https://old.example":
            started.set()
            await release.wait()
            return None
        return "1.2.3"

    checker = CliUpdateChecker(fetcher=fetch)
    old = asyncio.create_task(checker.check_engines(["pi"], proxy_prefix="https://old.example"))
    await asyncio.wait_for(started.wait(), 2)
    try:
        current = await asyncio.wait_for(
            checker.check_engines(["pi"], force=True, proxy_prefix="https://new.example"), 2
        )
    finally:
        release.set()
        await old
    assert current["pi"].latest_version == "1.2.3"
    assert checker.get_cached("pi", proxy_prefix="https://new.example") == current["pi"]
    assert checker.get_cached("pi") is None
    assert await checker.check_engines(["pi"], proxy_prefix="https://new.example/") == current
    await checker.check_engines(["pi"])
    assert calls == ["https://old.example", "https://new.example", ""]
