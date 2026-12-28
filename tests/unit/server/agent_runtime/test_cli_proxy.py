from server.agent_runtime.cli_proxy import (
    merge_no_proxy,
    normalize_cli_proxy_url,
    resolve_cli_proxy_env,
    should_bypass_proxy,
)


def test_normalize_cli_proxy_url_handles_bare_hosts_and_socks_remote_dns() -> None:
    assert normalize_cli_proxy_url("127.0.0.1:7890") == "http://127.0.0.1:7890"
    assert normalize_cli_proxy_url("socks5://127.0.0.1:7890") == "socks5h://127.0.0.1:7890"
    assert normalize_cli_proxy_url("socks://127.0.0.1:1080") == "socks5h://127.0.0.1:1080"
    assert normalize_cli_proxy_url("socks4://proxy.internal:1080") is None
    assert normalize_cli_proxy_url("") is None
    assert normalize_cli_proxy_url("ftp://127.0.0.1:21") is None
    assert normalize_cli_proxy_url("http://127.0.0.1:99999") is None


def test_merge_no_proxy_keeps_loopback_and_deduplicates_tokens() -> None:
    assert merge_no_proxy("*.local, localhost; 192.168.0.0/16, 127.0.0.1") == (
        "127.0.0.1,localhost,::1,*.local,192.168.0.0/16"
    )
    assert should_bypass_proxy("api.github.com", "127.0.0.1,api.github.com") is True
    assert should_bypass_proxy("api.github.com", "*.github.com") is True
    assert should_bypass_proxy("registry.npmjs.org", "127.0.0.1,api.github.com") is False


def test_resolve_cli_proxy_env_prefers_explicit_arcreel_cli_proxy() -> None:
    env, from_system = resolve_cli_proxy_env(
        {"ARCREEL_CLI_PROXY": "socks5://127.0.0.1:7890", "NO_PROXY": "corp.internal"},
        system_proxies=lambda: {"https": "http://127.0.0.1:9999"},
        probe=lambda _host, _port: False,
    )
    assert from_system is False
    assert env["https_proxy"] == "socks5h://127.0.0.1:7890"
    assert env["HTTPS_PROXY"] == "socks5h://127.0.0.1:7890"
    assert env["all_proxy"] == "socks5h://127.0.0.1:7890"
    assert env["NO_PROXY"] == "127.0.0.1,localhost,::1,corp.internal"


def test_resolve_cli_proxy_env_reads_live_system_proxy_and_skips_dead_loopback_ports() -> None:
    alive_env, from_system = resolve_cli_proxy_env(
        {"NO_PROXY": "127.0.0.1,localhost,::1"},
        system_proxies=lambda: {"https": "127.0.0.1:7890", "socks": "127.0.0.1:7891", "no": "*.local"},
        probe=lambda _host, port: port == 7890,
    )
    assert from_system is True
    assert alive_env["https_proxy"] == "http://127.0.0.1:7890"
    assert "all_proxy" not in alive_env
    assert alive_env["no_proxy"] == "127.0.0.1,localhost,::1,*.local"

    dead_env, dead_from_system = resolve_cli_proxy_env(
        {},
        system_proxies=lambda: {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"},
        probe=lambda _host, _port: False,
    )
    assert dead_env == {}
    assert dead_from_system is False

    macos_socks_env, macos_from_system = resolve_cli_proxy_env(
        {},
        system_proxies=lambda: {"socks": "http://127.0.0.1:1080"},
        probe=lambda _host, port: port == 1080,
    )
    assert macos_from_system is True
    assert macos_socks_env["all_proxy"] == "socks5h://127.0.0.1:1080"
    assert macos_socks_env["https_proxy"] == "socks5h://127.0.0.1:1080"


def test_default_os_proxy_reader_is_not_short_circuited_by_no_proxy_env(monkeypatch) -> None:
    import urllib.request

    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost,::1")
    for key in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "ARCREEL_CLI_PROXY",
    ):
        monkeypatch.delenv(key, raising=False)
    attr = "getproxies_registry" if hasattr(urllib.request, "getproxies_registry") else "getproxies_macosx_sysconf"
    monkeypatch.setattr(urllib.request, attr, lambda: {"https": "http://proxy.corp.example:8080"}, raising=False)
    env, from_system = resolve_cli_proxy_env(probe=lambda _host, _port: True)
    assert from_system is True
    assert env["https_proxy"] == "http://proxy.corp.example:8080"
    assert env["NO_PROXY"] == "127.0.0.1,localhost,::1"
